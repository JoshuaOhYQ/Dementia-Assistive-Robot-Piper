"""Link from the voice chat to the smart house (piper-smart-home/backend/server.py).

Anything about the lights, the fan or the stove ("turn on the bedroom light",
"is the stove still on?", "did I switch off the light?") is sent to the house
backend, which owns the MQTT link, the safety checks, the device diary and the
live state. Its sentence is spoken word for word. Everything else stays with
the normal Gemini chat.

The backend also has things to SAY on its own (the unattended-stove warning,
"I have turned the stove off for you"). take() collects them; run_piper.py
speaks them through the reminder path, between recordings.

Needs server.py running:   cd piper-smart-home\\backend  ->  python server.py
"""
import re
import time

import requests

from config import HOUSE_LINK, HOUSE_URL

ASK_TIMEOUT_S = 12          # Gemini + MQTT confirmation (3 s) on the backend
POLL_EVERY_S = 3

_DEVICE = re.compile(r"\b(lights?|lamps?|fan|stove|cooker|hob)\b", re.I)

UNREACHABLE = "Sorry, I can't reach the house controls at the moment."

_waiting = []               # announcements fetched but not yet spoken
_polled = 0.0
_warned_offline = False


def is_house_sentence(text):
    return HOUSE_LINK and bool(text) and bool(_DEVICE.search(text))


def ask(text):
    """The backend's spoken reply for one sentence. Never raises."""
    try:
        r = requests.post(f"{HOUSE_URL}/api/utterance",
                          json={"text": text, "source": "robot", "remember": False},
                          timeout=ASK_TIMEOUT_S)
        r.raise_for_status()
        speech = (r.json().get("speech") or "").strip()
        return speech or UNREACHABLE
    except requests.RequestException as e:
        print(f"\n[house] backend not reachable at {HOUSE_URL} ({type(e).__name__}). "
              "Is server.py running?")
        return UNREACHABLE


def waiting():
    """True if the backend has something to say. Cheap: polls every few seconds."""
    global _polled, _warned_offline
    if not HOUSE_LINK:
        return False
    if not _waiting and time.monotonic() - _polled >= POLL_EVERY_S:
        _polled = time.monotonic()
        try:
            r = requests.get(f"{HOUSE_URL}/api/announcements", timeout=2)
            _waiting.extend(r.json().get("say", []))
            _warned_offline = False
        except (requests.RequestException, ValueError):
            if not _warned_offline:
                print(f"[house] no announcements: backend not reachable at {HOUSE_URL}")
                _warned_offline = True
    return bool(_waiting)


def take():
    lines = list(_waiting)
    _waiting.clear()
    return lines


def describe():
    if not HOUSE_LINK:
        return "off (HOUSE_LINK=off)"
    try:
        h = requests.get(f"{HOUSE_URL}/api/health", timeout=2).json()
        return (f"{HOUSE_URL} - house {'ONLINE' if h.get('house_online') else 'offline'}, "
                f"llm {h.get('llm')}, rules {h.get('rules')}")
    except (requests.RequestException, ValueError):
        return f"{HOUSE_URL} - NOT reachable (start piper-smart-home\\backend\\server.py)"
