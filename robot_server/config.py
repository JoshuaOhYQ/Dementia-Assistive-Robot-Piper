import os
from dotenv import load_dotenv

load_dotenv()

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-flash-lite-latest")

# Speech-to-text model (faster-whisper): tiny, base, small, medium, or
# an English-only variant like base.en / small.en. Bigger = more
# accurate but slower on the CPU.
WHISPER_MODEL = os.getenv("WHISPER_MODEL", "base.en")

# Speech to text: "gemini" (more accurate; sends each phrase's audio to Google,
# with Whisper as the backup) or "whisper" (audio stays on this laptop)
STT_ENGINE = os.getenv("STT_ENGINE", "gemini").strip().lower()

# Seconds to wait for Gemini before using Whisper's text instead
GEMINI_STT_TIMEOUT = float(os.getenv("GEMINI_STT_TIMEOUT", "3"))

# Microphone: "esp32" (INMP441 over Wi-Fi/TCP) or "local" (PC mic)
MIC_SOURCE = os.getenv("MIC_SOURCE", "esp32").lower()

# Name this PC announces over mDNS; the ESP32 finds it as <name>.local.
# Must match SERVER_HOSTNAME in the ESP32 sketch.
MDNS_HOSTNAME = os.getenv("MDNS_HOSTNAME", "piper-server")

# TCP port the ESP32 connects to (Flask already uses 5000)
ESP32_MIC_PORT = int(os.getenv("ESP32_MIC_PORT", "5001"))

# Speaker: "esp32" (MAX98357A amp on the robot), "local" (PC speaker), or
# "both" (PC speaker as well, because a silent amp cannot be detected)
SPEAKER_SOURCE = os.getenv("SPEAKER_SOURCE", "esp32").lower()

# TCP port the ESP32 fetches speech audio from
ESP32_SPEAKER_PORT = int(os.getenv("ESP32_SPEAKER_PORT", "5002"))


def _optional_float(name):
    value = os.getenv(name, "").strip()
    return float(value) if value else None


# ==============================
# Microphone noise filter (services/noise_filter.py)
# ==============================

# Removes hum, fan rumble and the mic's DC offset below this frequency (0 = off)
MIC_HIGHPASS_HZ = float(os.getenv("MIC_HIGHPASS_HZ", "100"))

# A phrase must be this many dB louder than the room to be used (0 = off)
MIN_SNR_DB = float(os.getenv("MIN_SNR_DB", "3"))

# Share of a phrase that must be speech, not noise (0 = off)
MIN_SPEECH_RATIO = float(os.getenv("MIN_SPEECH_RATIO", "0.1"))

# Only listen to people close to the robot: minimum speech loudness in dBFS.
# Leave blank (off) until you have run mic_range_test.py, which prints the value.
MIN_LEVEL_DBFS = _optional_float("MIN_LEVEL_DBFS")

# ==============================
# Whisper (the model is chosen by WHISPER_MODEL above)
# ==============================

# Words Whisper should expect. Add family names, places and medicines.
WHISPER_VOCAB = os.getenv(
    "WHISPER_VOCAB",
    "Hey Jarvis, medicine, tablets, doctor, appointment, weather, "
    "breakfast, lunch, dinner, lah, already or not, can or not",
)

# ==============================
# Wake word
# ==============================

# "openwakeword": a wake-word model listens for WAKE_MODEL before anything
#                 is transcribed (faster, ignores the TV better)
# "text":         Whisper transcribes everything and looks for "Hey Jarvis"
WAKE_ENGINE = os.getenv("WAKE_ENGINE", "openwakeword").strip().lower()

# Pre-trained phrase (hey_jarvis, hey_mycroft, alexa, hey_rhasspy) or the
# path to your own trained model, e.g. models/hey_piper.onnx
WAKE_MODEL = os.getenv("WAKE_MODEL", "hey_jarvis").strip()

# Score (0-1) needed to wake. Lower = wakes more easily, but more false wakes
WAKE_THRESHOLD = float(os.getenv("WAKE_THRESHOLD", "0.5"))

# ==============================
# SQL memory database (services/memory_service.py)
# ==============================

# The backend folder of the GitHub repo. Its piper_diary.db is shared with
# main.py / server.py. Change it in .env if the repo is somewhere else.
PIPER_BACKEND_DIR = os.getenv(
    "PIPER_BACKEND_DIR",
    r"C:\Users\steff\OneDrive\Documents\GitHub"
    r"\Dementia-Assistive-Robot-Piper\piper-smart-home\backend",
)
