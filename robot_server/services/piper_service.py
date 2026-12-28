import wave
import re
import time
import threading
import queue
import os

from playsound3 import playsound
from piper import PiperVoice

from config import MIC_SOURCE, SPEAKER_SOURCE
from services import esp32_speaker_service


# ==========================
# Piper Configuration
# ==========================

# Paths are relative to robot_server/, so scripts work from any folder.
SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

VOICE_MODEL = os.path.join(SERVER_DIR, "models", "en_US-hfc_female-medium.onnx")

OUTPUT_FILE = os.path.join(SERVER_DIR, "response.wav")


# ==========================
# Load Piper Once
# ==========================

print("Loading Piper voice model...")

voice = PiperVoice.load(VOICE_MODEL)

print("Piper ready.")


# ==========================
# Text Cleaning
# ==========================

def prepare_for_speech(text):

    text = text.replace("\\", "")

    # Remove markdown
    text = re.sub(r"\*+", "", text)
    text = re.sub(r"`+", "", text)
    text = re.sub(r"_+", "", text)

    # Remove brackets
    text = re.sub(r"\([^)]*\)", "", text)
    text = re.sub(r"\[[^\]]*\]", "", text)

    # Remove emojis / non-ASCII characters
    text = re.sub(r"[^\x00-\x7F]+", "", text)

    # Remove extra spaces
    text = re.sub(r"\s+", " ", text)

    return text.strip()


# ==========================
# Sentence Splitting
# ==========================

def split_sentences(text, buffer=""):
    """
    Extract complete sentences from a streaming text buffer.

    Returns:
        sentences: list of complete sentences
        buffer: remaining incomplete text
    """

    buffer += text

    sentences = []

    # Find complete sentences ending with ., !, or ?
    pattern = r"(.+?[.!?])(?:\s+|$)"

    matches = re.findall(
        pattern,
        buffer
    )

    if matches:

        for sentence in matches:
            sentence = prepare_for_speech(sentence)

            if sentence:
                sentences.append(sentence)

        # Remove all complete sentences from buffer
        last_match = matches[-1]

        last_position = buffer.rfind(last_match)

        buffer = buffer[
            last_position + len(last_match):
        ]

    return sentences, buffer


# ==========================
# Generate Speech
# ==========================

def generate_audio(text, filename):

    text = prepare_for_speech(text)

    if not text:
        return None

    with wave.open(filename, "wb") as wav_file:

        voice.synthesize_wav(
            text,
            wav_file
        )

    return filename


# ==========================
# TTS Queue System
# ==========================

tts_queue = queue.Queue()

# When this PC talks, the robot's microphone hears it, and that audio arrives
# over Wi-Fi a moment late. Wait this long before listening again, so PIPER
# doesn't answer the end of its own sentence. (The robot's own speaker needs no
# wait here: the ESP32 pauses its microphone while it plays.)
ECHO_WAIT_S = 0.8
_played_here = False


# Open the speaker port straight away, so the ESP32 can connect while
# Piper is still loading instead of only when the first reply is spoken
if SPEAKER_SOURCE in ("esp32", "both"):
    esp32_speaker_service.start()


def describe_speaker():
    """One line naming the speaker in use, for startup output."""
    if SPEAKER_SOURCE == "esp32":
        return (
            "ESP32 / MAX98357A over Wi-Fi, serving on "
            f"{esp32_speaker_service.server_address()}"
        )

    if SPEAKER_SOURCE == "both":
        return (
            "this laptop's speaker + ESP32 over Wi-Fi, serving on "
            f"{esp32_speaker_service.server_address()}"
        )

    return "this laptop's speaker"


ROBOT_BACK_WAIT = 6.0     # the ESP32 retries a lost speaker link every 3 s
_robot_gone = False


def _play_on_robot(filename):
    """
    Robot speaker only: never this PC. After a Wi-Fi drop, wait for the robot
    to come back and say the sentence again. If it stays away, later sentences
    don't wait, so PIPER isn't stuck while the robot is off.
    """
    global _robot_gone
    if esp32_speaker_service.play_wav(filename):
        _robot_gone = False
        return
    if not _robot_gone and esp32_speaker_service.wait_for_esp32(ROBOT_BACK_WAIT):
        if esp32_speaker_service.play_wav(filename):
            return
    _robot_gone = True
    print("[PIPER] NOT SPOKEN: the robot's speaker is not connected "
          "(check the voice board's power and Wi-Fi).")


def _play(filename):
    """
    Play a finished WAV, on the robot's speaker or this PC.

    Returns only once the audio has actually finished, so the caller can
    start listening again without recording Piper's own voice.
    """
    if SPEAKER_SOURCE == "both":
        # The ESP32 reports "played" even if its amplifier is silent, so
        # don't rely on it: always play here too, and wait for both.
        robot = None
        if esp32_speaker_service.is_connected():
            robot = threading.Thread(
                target=esp32_speaker_service.play_wav,
                args=(filename,),
                daemon=True,
            )
            robot.start()
        try:
            playsound(filename)
        finally:
            if robot is not None:
                robot.join()
        return

    if SPEAKER_SOURCE == "esp32":
        _play_on_robot(filename)
        return

    global _played_here
    playsound(filename)
    _played_here = True


def tts_worker():

    while True:

        text = tts_queue.get()

        if text is None:
            tts_queue.task_done()
            break

        try:

            filename = generate_audio(
                text,
                OUTPUT_FILE
            )

            if filename:
                _play(filename)

        except Exception as e:

            print(
                f"[PIPER ERROR] {e}"
            )

        finally:

            tts_queue.task_done()


# ==========================
# Start TTS Thread
# ==========================

threading.Thread(
    target=tts_worker,
    daemon=True
).start()


# ==========================
# Main TTS Function
# ==========================

def text_to_speech(text):

    cleaned = prepare_for_speech(text)

    if not cleaned:
        return

    print(
        "\n========== TEXT SENT TO PIPER =========="
    )

    print(cleaned)

    print(
        "========================================\n"
    )

    tts_queue.put(cleaned)


# ==========================
# speak()
# ==========================

def speak(text):

    text_to_speech(text)


def wait_until_done():
    """Block until every queued sentence has been spoken."""

    global _played_here
    tts_queue.join()
    if _played_here:
        _played_here = False
        if MIC_SOURCE == "esp32":
            time.sleep(ECHO_WAIT_S)