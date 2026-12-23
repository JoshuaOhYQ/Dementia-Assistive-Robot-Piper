
from collections import deque
from contextlib import contextmanager
from functools import lru_cache
import re
import time

import numpy as np
import sounddevice as sd
from faster_whisper import WhisperModel

from config import (
    STT_ENGINE,
    WAKE_ENGINE,
    MIC_HIGHPASS_HZ,
    MIC_SOURCE,
    MIN_LEVEL_DBFS,
    MIN_SNR_DB,
    MIN_SPEECH_RATIO,
    WHISPER_MODEL,
    WHISPER_VOCAB,
)
from services import esp32_mic_receiver as esp32_mic
from services.noise_filter import (
    HighPass, NoiseFloor, StreamingVAD, judge, level_db
)


# Text wake word "Hey Jarvis", used when WAKE_ENGINE=text in .env (with
# openwakeword, the wake-word model listens for it instead). It is also
# used to strip the phrase if Whisper writes it down. Whisper may hear
# "Hey" as Hi/Hay/Hei and "Jarvis" as Jarvis/Jervis/Javis/Jarvi, so those
# count too. "Hey" alone, or "Jarvis" alone, does not wake the robot.
_NAME = r"(?:jarvis|jarvi|jervis|jarves|javis|jarbis|jarvas)"
_WAKE_WORD = re.compile(
    rf"\b(?:he+y+|ha+y+|hei|hi+)\b[\s,.-]+{_NAME}\b[,.!?;:]*",
    flags=re.IGNORECASE,
)

_TRIM = " \t,.-!?;:"


def extract_wake_word_command(text: str) -> str | None:
    """
    Look for the wake word anywhere in `text`.

    Returns None when the wake word is absent, otherwise the rest of
    the sentence with the wake word removed. The wake word may come
    first ("Hey Jarvis, what's the time?"), last ("What's the time,
    hey Jarvis?") or in the middle ("Um, hey Jarvis, what's the time?") - the
    words on both sides of it are kept either way, so a question is
    never thrown away just because the wake word came late.
    """
    if _WAKE_WORD.search(text) is None:
        return None

    # Cut every occurrence out, so "Hey Jarvis, hey Jarvis, what's the time?"
    # doesn't leave a stray "hey jarvis" at the front of the command
    command = _WAKE_WORD.sub(" ", text)

    return re.sub(r"\s+", " ", command).strip(_TRIM)


@lru_cache(maxsize=1)
def _load_model():
    return WhisperModel(
        WHISPER_MODEL,
        device="cpu",
        compute_type="int8"
    )


# Text Whisper tends to invent from noise or silence
_PHANTOMS = {
    "thank you", "thanks for watching", "thank you for watching",
    "you", "bye", "so", "okay", "uh", "um", "hmm", "the end",
    "please subscribe", "subscribe",
}

# Confidence of the last transcription (0-1), for printing and tests
last_confidence = 0.0


def _wake_hotword():
    """The wake phrase Whisper should expect, e.g. "Hey Jarvis"."""
    if WAKE_ENGINE == "openwakeword":
        from services.wake_word_service import wake_phrase
        return wake_phrase()
    return "Hey Jarvis"


def transcribe_audio(audio):
    """
    Speech to text. `audio` is a float32 array at 16 kHz or a file path.
    Returns "" when nothing trustworthy was heard.
    """
    global last_confidence

    segments, info = _load_model().transcribe(
        audio,
        language="en",
        beam_size=5,
        vad_filter=True,
        # Our own detector already picked out the phrase; Whisper's second
        # pass only has to drop silence, so let it keep soft speech
        vad_parameters=dict(
            threshold=0.3,
            min_silence_duration_ms=1000,
            speech_pad_ms=400,
        ),
        # Nudge Whisper towards spelling the wake word correctly
        hotwords=_wake_hotword(),
        # Words Whisper should expect (names, medicines, Malaysian English)
        initial_prompt=f"A person talking to Piper, a home companion robot. "
                       f"Words: {WHISPER_VOCAB}.",
        # Each phrase on its own: one misheard phrase can't spoil the next
        condition_on_previous_text=False,
    )

    kept = []
    confidences = []
    for segment in segments:
        # Whisper itself thinks this part is not speech
        if segment.no_speech_prob > 0.6 and segment.avg_logprob < -1.0:
            continue
        # Same words repeated over and over: a known Whisper failure
        if segment.compression_ratio > 2.4:
            continue
        kept.append(segment.text.strip())
        confidences.append(float(np.exp(segment.avg_logprob)))

    text = " ".join(kept).strip()
    plain = re.sub(r"[^a-z' ]", "", text.lower()).strip()

    if not plain or (plain in _PHANTOMS and info.duration < 2.0):
        last_confidence = 0.0
        return ""

    last_confidence = float(np.mean(confidences))
    return text


SAMPLE_RATE = 16000
BLOCK_SIZE = 512              # Silero VAD frame: 512 samples = 32 ms
START_TIMEOUT = 5.0           # give up if nobody starts talking
END_SILENCE = 2.0             # pause length that marks end of sentence;
                              # long enough to stop and think mid-sentence
STREAM_GAP_TOLERANCE = 2.0    # ESP32 audio may stall this long (Wi-Fi
                              # hiccup) before the recording is cut off
MAX_DURATION = 30.0           # hard cap on one utterance
PRE_ROLL_SECONDS = 0.5        # keep audio just before speech starts
START_PROB = 0.4              # speech probability needed to start
                              # (0.5 missed quiet or distant voices)
CONTINUE_PROB = 0.25          # lower bar while already talking
DEBUG_VAD = False             # print speech probabilities live

# Noise handling (services/noise_filter.py); kept between listen() calls
# so the room-noise estimate keeps improving
_highpass = HighPass(MIC_HIGHPASS_HZ)
_room = NoiseFloor(block_size=BLOCK_SIZE)

# Measurements of the last phrase, for mic_range_test.py
last_stats = None


_vad = None


def _speech_prob(block):
    """
    Speech probability (0-1) for `block`, using Silero VAD. The model keeps
    its memory between blocks (see StreamingVAD), so call _vad.reset()
    whenever the audio stream is interrupted.
    """
    global _vad
    if _vad is None:
        _vad = StreamingVAD()
    return _vad(block)


def _reset_vad():
    global _vad
    if _vad is None:
        _vad = StreamingVAD()
    _vad.reset()


def describe_mic():
    """One line naming the microphone actually in use, for startup output."""
    if MIC_SOURCE == "esp32":
        return (
            "ESP32 / INMP441 over Wi-Fi, listening on "
            f"{esp32_mic.server_address()}"
        )

    try:
        name = sd.query_devices(sd.default.device[0])["name"]
    except Exception:
        name = "default input"

    return f"this laptop's microphone ({name})"


_warned_esp32 = False


@contextmanager
def _open_mic(flush=True):
    """
    Yield a function that returns the next 512-sample float32 block
    (or None if no audio is available yet), from the microphone
    chosen by MIC_SOURCE in config.py.

    flush=False keeps audio that is already waiting, e.g. the command
    spoken straight after the wake word.
    """
    if MIC_SOURCE == "esp32":
        esp32_mic.start()
        # Drop audio buffered while we were busy (e.g. Piper talking)
        if flush:
            esp32_mic.flush()

        global _warned_esp32
        if esp32_mic.is_connected():
            _warned_esp32 = False
        elif not _warned_esp32:
            # Print once, not on every 5-second retry
            print(
                "Waiting for ESP32 microphone to connect to "
                f"{esp32_mic.server_address()} ..."
            )
            _warned_esp32 = True

        yield lambda: esp32_mic.read_block(timeout=0.2)

    else:
        with sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="float32",
            blocksize=BLOCK_SIZE
        ) as stream:
            yield lambda: stream.read(BLOCK_SIZE)[0].flatten()


def record_utterance(start_timeout=START_TIMEOUT, flush=True):
    """
    Record from the microphone until the user stops talking.

    Uses a neural voice-activity detector (Silero, bundled with
    faster-whisper), so quiet word endings and soft syllables
    still count as speech, unlike a plain loudness threshold.
    The audio is high-pass filtered first, and the room noise is
    measured while nobody is talking.

    Returns (audio, stats): audio is a 1-D float32 array, or None if
    no speech started within start_timeout. stats (or None) holds the
    phrase's loudness, how far it is above the room noise, the share
    that is speech, and whether it passed the noise check
    ("accepted", "reason").
    """
    block_seconds = BLOCK_SIZE / SAMPLE_RATE
    pre_roll_blocks = int(PRE_ROLL_SECONDS / block_seconds)
    end_silence_blocks = int(END_SILENCE / block_seconds)
    max_blocks = int(MAX_DURATION / block_seconds)

    pre_roll = deque(maxlen=pre_roll_blocks)
    recorded = []
    probs = []                    # per recorded block, after the pre-roll
    levels = []
    noise_at_start = None
    speaking = False
    silent_blocks = 0
    gap_started = None            # when the audio stream last stalled

    with _open_mic(flush) as read_block:
        # The buffered audio was just flushed, so start the detector afresh
        _reset_vad()

        # Wall-clock timeout, so it still works while the ESP32
        # is disconnected and no audio blocks are arriving
        start_time = time.monotonic()

        while True:
            block = read_block()

            if block is None:
                # No audio arrived (ESP32 offline or Wi-Fi hiccup).
                # A short stall mid-sentence is normal over Wi-Fi, so
                # wait it out instead of cutting the speaker off.
                if speaking:
                    if gap_started is None:
                        gap_started = time.monotonic()
                    elif time.monotonic() - gap_started >= STREAM_GAP_TOLERANCE:
                        print("Microphone stream stopped mid-sentence.")
                        break
                    continue
                if time.monotonic() - start_time >= start_timeout:
                    return None, None
                continue

            gap_started = None
            block = _highpass(block)
            level = level_db(block)
            prob = _speech_prob(block)

            if DEBUG_VAD:
                print(f"\rspeech prob: {prob:.2f}  ", end="", flush=True)

            if not speaking:
                pre_roll.append(block)
                if prob >= START_PROB:
                    speaking = True
                    noise_at_start = _room.dbfs
                    recorded.extend(pre_roll)
                    probs.append(prob)
                    levels.append(level)
                    print("Listening...")
                else:
                    if prob < CONTINUE_PROB:
                        _room.add(level)          # nobody talking: room noise
                    if time.monotonic() - start_time >= start_timeout:
                        return None, None
                continue

            recorded.append(block)
            probs.append(prob)
            levels.append(level)

            if prob >= CONTINUE_PROB:
                silent_blocks = 0
            else:
                silent_blocks += 1

            if silent_blocks >= end_silence_blocks:
                print("End of speech detected.")
                # Drop most of the trailing silence (keep ~0.3 s so the
                # last word isn't clipped): Whisper tends to invent
                # words in long silent stretches.
                keep_tail = int(0.3 / block_seconds)
                trim = silent_blocks - keep_tail
                if trim > 0:
                    del recorded[-trim:]
                    del probs[-trim:]
                    del levels[-trim:]
                break

            if len(recorded) >= max_blocks:
                print("Max recording length reached.")
                break

    if not speaking:
        # The stream stopped before anyone spoke
        return None, None

    stats = judge(
        levels, probs, noise_at_start,
        # A block counts as speech at the same bar that keeps a recording
        # going; START_PROB here made soft syllables count as noise
        speech_prob=CONTINUE_PROB,
        min_snr_db=MIN_SNR_DB,
        min_speech_ratio=MIN_SPEECH_RATIO,
        min_level_dbfs=MIN_LEVEL_DBFS,
    )
    stats["seconds"] = round(len(recorded) * block_seconds, 1)
    return np.concatenate(recorded), stats


def _record_utterance(flush=True, start_timeout=START_TIMEOUT):
    """Audio of the next phrase that passes the noise check, or None."""
    global last_stats

    audio, stats = record_utterance(start_timeout, flush=flush)
    last_stats = stats

    if audio is None:
        return None

    if not stats["accepted"]:
        # The numbers, so the limits in config.py can be tuned from them
        print(
            f"Ignored sound: {stats['reason']}. "
            f"[level {stats['level_dbfs']} dBFS, room {stats['noise_dbfs']} dBFS, "
            f"{stats['snr_db']} dB above room, {stats['speech_ratio']:.0%} speech, "
            f"{stats['seconds']} s]"
        )
        return None

    return audio


def measure_room_noise(seconds=5.0):
    """
    Listen for `seconds` while nobody talks and return the room noise
    in dBFS (None if no audio arrived). Used by mic_range_test.py.
    """
    with _open_mic() as read_block:
        _reset_vad()
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            block = read_block()
            if block is None:
                continue
            block = _highpass(block)
            if _speech_prob(block) < CONTINUE_PROB:
                _room.add(level_db(block))
    return _room.dbfs


_wake = None


def wait_for_wake_word(interrupt=None):
    """
    Listen until the wake-word model (openWakeWord) hears WAKE_MODEL.
    Nothing is transcribed while waiting. Returns once it is heard; the
    audio after it stays buffered, so call listen(flush=False) next to
    catch a command said in the same breath ("Hey Jarvis, what time is it?").
    Returns None instead if interrupt() becomes true (a reminder is due).
    """
    global _wake
    if _wake is None:
        from services.wake_word_service import WakeWord
        _wake = WakeWord()

    with _open_mic(flush=True) as read_block:
        _wake.reset()
        while True:
            if interrupt is not None and interrupt():
                return None
            block = read_block()
            if block is None:
                continue
            if _wake(block):
                score = _wake.last_score
                _wake.reset()
                return score


def warm_up():
    """Get speech to text ready, so the first phrase isn't slow."""
    _load_model()
    if STT_ENGINE == "gemini" and WAKE_ENGINE == "openwakeword":
        from services import gemini_stt_service
        gemini_stt_service.warm_up()


def listen(flush=True, start_timeout=START_TIMEOUT):
    print("Recording speech...")
    audio = _record_utterance(flush, start_timeout)

    if audio is None:
        print("Recognized: No speech detected.")
        return ""

    # With WAKE_ENGINE=text everything heard is transcribed, even before the
    # wake word, so it must stay on this laptop
    if STT_ENGINE == "gemini" and WAKE_ENGINE == "openwakeword":
        from services import gemini_stt_service
        print("Processing speech with Gemini...")
        text, heard_by = gemini_stt_service.transcribe(audio, transcribe_audio)
    else:
        print("Processing speech locally...")
        text, heard_by = transcribe_audio(audio), "Whisper"

    if text:
        if heard_by == "Whisper":
            heard_by += f", confidence {last_confidence:.2f}"
        print(f"Recognized: {text}  ({heard_by})")
    else:
        print("Recognized: No speech detected.")
    return text
