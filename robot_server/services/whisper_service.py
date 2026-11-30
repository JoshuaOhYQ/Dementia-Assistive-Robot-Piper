
from collections import deque
from contextlib import contextmanager
from functools import lru_cache
import re
import time

import numpy as np
import sounddevice as sd
from faster_whisper import WhisperModel
from faster_whisper.vad import get_vad_model

from config import MIC_SOURCE
from services import esp32_mic_receiver as esp32_mic


# "Hey" is the wake word. Whisper often mishears a lone, short "Hey"
# as "Hi", "Hay" or "Hei", so those count too. "Piper" right after it
# is optional and may be misheard as Viper/Pipa/Peiper etc. "Piper"
# on its own (e.g. "A Piper.", where "Hey" got swallowed) also counts.
_NAME = r"(?:piper|pipa|piiper|peiper|viper|wiper)"
_WAKE_WORD = re.compile(
    rf"(?:\b(?:he+y+|ha+y+|hei|hi+)\b(?:[\s,.-]+{_NAME}\b)?"
    rf"|\b(?:a\s+)?{_NAME}\b)[,.!?;:]*",
    flags=re.IGNORECASE,
)

_TRIM = " \t,.-!?;:"


def extract_wake_word_command(text: str) -> str | None:
    """
    Look for the wake word anywhere in `text`.

    Returns None when the wake word is absent, otherwise the rest of
    the sentence with the wake word removed. The wake word may come
    first ("Hey Piper, what's the time?"), last ("What's the time,
    hey Piper?") or in the middle ("Um, hey, what's the time?") - the
    words on both sides of it are kept either way, so a question is
    never thrown away just because the wake word came late.
    """
    if _WAKE_WORD.search(text) is None:
        return None

    # Cut every occurrence out, so "Hey, hey Piper, what's the time?"
    # doesn't leave a stray "hey" at the front of the command
    command = _WAKE_WORD.sub(" ", text)

    return re.sub(r"\s+", " ", command).strip(_TRIM)


@lru_cache(maxsize=1)
def _load_model():
    return WhisperModel(
        "base",
        device="cpu",
        compute_type="int8"
    )


def transcribe_audio(audio):
    segments, _ = _load_model().transcribe(
        audio,
        language="en",
        beam_size=5,
        vad_filter=True,
        # Nudge Whisper towards spelling the wake word correctly
        hotwords="Hey Piper",
    )

    return " ".join(
        segment.text.strip()
        for segment in segments
    ).strip()


SAMPLE_RATE = 16000
BLOCK_SIZE = 512              # Silero VAD frame: 512 samples = 32 ms
START_TIMEOUT = 5.0           # give up if nobody starts talking
END_SILENCE = 3.0             # pause length that marks end of sentence;
                              # long enough to stop and think mid-sentence
STREAM_GAP_TOLERANCE = 2.0    # ESP32 audio may stall this long (Wi-Fi
                              # hiccup) before the recording is cut off
MAX_DURATION = 30.0           # hard cap on one utterance
PRE_ROLL_SECONDS = 0.5        # keep audio just before speech starts
START_PROB = 0.5              # speech probability needed to start
CONTINUE_PROB = 0.3           # lower bar while already talking
DEBUG_VAD = False             # print speech probabilities live


def _speech_prob(prev_block, block):
    """
    Speech probability (0-1) for `block`, using Silero VAD.
    The previous block is passed in so the model has context.
    """
    probs = get_vad_model()(np.concatenate([prev_block, block]))
    return float(probs[-1])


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
def _open_mic():
    """
    Yield a function that returns the next 512-sample float32 block
    (or None if no audio is available yet), from the microphone
    chosen by MIC_SOURCE in config.py.
    """
    if MIC_SOURCE == "esp32":
        esp32_mic.start()
        # Drop audio buffered while we were busy (e.g. Piper talking)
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


def _record_utterance():
    """
    Record from the microphone until the user stops talking.

    Uses a neural voice-activity detector (Silero, bundled with
    faster-whisper), so quiet word endings and soft syllables
    still count as speech, unlike a plain loudness threshold.

    Returns the audio as a 1-D float32 array, or None if
    no speech started within START_TIMEOUT.
    """
    block_seconds = BLOCK_SIZE / SAMPLE_RATE
    pre_roll_blocks = int(PRE_ROLL_SECONDS / block_seconds)
    end_silence_blocks = int(END_SILENCE / block_seconds)
    max_blocks = int(MAX_DURATION / block_seconds)

    pre_roll = deque(maxlen=pre_roll_blocks)
    recorded = []
    speaking = False
    silent_blocks = 0
    prev_block = np.zeros(BLOCK_SIZE, dtype="float32")
    gap_started = None            # when the audio stream last stalled

    with _open_mic() as read_block:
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
                if time.monotonic() - start_time >= START_TIMEOUT:
                    return None
                continue

            gap_started = None
            prob = _speech_prob(prev_block, block)
            prev_block = block

            if DEBUG_VAD:
                print(f"\rspeech prob: {prob:.2f}  ", end="", flush=True)

            if not speaking:
                pre_roll.append(block)
                if prob >= START_PROB:
                    speaking = True
                    recorded.extend(pre_roll)
                    print("Listening...")
                elif time.monotonic() - start_time >= START_TIMEOUT:
                    return None
                continue

            recorded.append(block)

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
                break

            if len(recorded) >= max_blocks:
                print("Max recording length reached.")
                break

    return np.concatenate(recorded)


def listen():
    print("Recording speech...")
    audio = _record_utterance()

    if audio is None:
        print("Recognized: No speech detected.")
        return ""

    print("Processing speech locally...")
    text = transcribe_audio(audio)
    print("Recognized:", text or "No speech detected.")
    return text
