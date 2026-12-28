import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

# Caregiver page settings (PIN, sign-in key) live in their own private file,
# written by the caregiver page itself. Git ignores it (.env.*).
CAREGIVER_ENV = Path(__file__).resolve().parent / ".env.caregiver"
load_dotenv(CAREGIVER_ENV)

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

# Makes speech clearer on the robot's small speaker: cuts the bass it can't play
# (which only muddies the sound) and lifts the 2-5 kHz range that carries the
# consonants. SPEAKER_CLARITY is that lift in dB: 0 = send the voice unchanged,
# 6 = normal, 9 = stronger if it is still muffled, 3 if it sounds sharp.
SPEAKER_CLARITY = float(os.getenv("SPEAKER_CLARITY", "6"))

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

# The backend folder of this repo. Its piper_diary.db holds everything PIPER
# remembers and is shared with main.py / server.py. Only set PIPER_BACKEND_DIR
# in .env if robot_server is moved out of the repo.
# Smart house: sentences about lights / fan / stove go to the house backend
# (piper-smart-home/backend/server.py). HOUSE_LINK=off keeps them in the chat.
HOUSE_URL = os.getenv("HOUSE_URL", "http://127.0.0.1:5000").rstrip("/")
HOUSE_LINK = os.getenv("HOUSE_LINK", "on").strip().lower() not in ("off", "0", "no", "false")

PIPER_BACKEND_DIR = os.getenv(
    "PIPER_BACKEND_DIR",
    str(Path(__file__).resolve().parent.parent / "piper-smart-home" / "backend"),
)

# How much RECENT past conversation Gemini is given word-for-word whenever a
# new chat starts (restart, 10 min of quiet, new note, error). About 4
# characters per token. Everything is kept in the database for good either
# way (MEMORY_KEEP_DAYS); this is only how much of it is sent raw. Once the
# saved conversation since the last summary grows past this, the older part
# is condensed into a short running summary (see memory_service.py) instead
# of being sent raw or dropped, so Piper still remembers it without paying
# to re-send the whole transcript every time a chat resets.
MEMORY_PROMPT_CHARS = int(os.getenv("MEMORY_PROMPT_CHARS", "16000"))

# ==============================
# Spoken reminders (services/reminder_service.py)
# ==============================

# PIPER says each item on the caregiver's schedule aloud when it is due.
# REMINDERS=off in .env turns this off.
REMINDERS = os.getenv("REMINDERS", "on").strip().lower() not in ("off", "0", "no", "false")

# ==============================
# Caregiver page (caregiver_page.py)
# ==============================

# Runs on its own at Windows sign-in (install_caregiver_page.bat), so it works
# while PIPER is off; PIPER also starts it if it is not running yet.
# CAREGIVER_PIN (in .env.caregiver, changeable on the page) is asked for on
# every device; without one, only this laptop can open the page.
# CAREGIVER_PAGE=off stops PIPER from starting it.
CAREGIVER_PAGE = os.getenv("CAREGIVER_PAGE", "off").strip().lower() not in ("off", "0", "no", "false")
CAREGIVER_PORT = int(os.getenv("CAREGIVER_PORT", "5050"))
CAREGIVER_PIN = os.getenv("CAREGIVER_PIN", "").strip()
CAREGIVER_SECRET = os.getenv("CAREGIVER_SECRET", "").strip()   # keeps devices signed in across restarts

# ==============================
# Caregiver website on Firebase (services/cloud_sync.py)
# ==============================

# Service-account key downloaded from the Firebase console (Project settings >
# Service accounts > Generate new private key). Keep it secret; Git ignores it.
FIREBASE_KEY = os.getenv("FIREBASE_KEY", str(Path(__file__).resolve().parent / "firebase-key.json"))
