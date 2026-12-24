"""Link from the voice chat to the smart house (piper-smart-home/backend/server.py).

Anything about the lights, the fan or the stove ("turn on the bedroom light",
"is the stove still on?", "did I switch off the light?") is sent to the house
backend, which owns the MQTT link, the safety checks, the device diary and the
live state. Its sentence is spoken word for word. Everything else stays with
the normal Gemini chat.

The backend also has things to SAY on its own (the unattended-stove warning,
"I have turned the stove off for you"). take() collects them; run_piper.py
speaks them through the reminder path, between recordings.

After a fall alert the backend also has a QUESTION ("Do you need help?").
run_piper.py asks it, listens without a wake word, and sends the reply back
with answer_fall().

Needs server.py running:   cd piper-smart-home\\backend  ->  python server.py
"""
import re
import time

import requests

from config import HOUSE_LINK, HOUSE_URL

ASK_TIMEOUT_S = 12          # Gemini + MQTT confirmation (3 s) on the backend
POLL_EVERY_S = 3
POLL_OFFLINE_S = 15         # a refused connection takes ~2 s on Windows: ask less often

_DEVICE = re.compile(r"\b(lights?|lamps?|fan|stove|cooker|hob)\b", re.I)

UNREACHABLE = "Sorry, I can't reach the house controls at the moment."

_waiting = []               # announcements fetched but not yet spoken
_fall = None                # {"id", "text", "level"}: ask this now, or None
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
    global _polled, _warned_offline, _fall
    if not HOUSE_LINK:
        return False
    every = POLL_OFFLINE_S if _warned_offline else POLL_EVERY_S
    if not _waiting and _fall is None and time.monotonic() - _polled >= every:
        _polled = time.monotonic()
        try:
            r = requests.get(f"{HOUSE_URL}/api/announcements", timeout=2)
            news = r.json()
            _waiting.extend(news.get("say", []))
            _fall = news.get("fall") or None
            _warned_offline = False
        except (requests.RequestException, ValueError):
            if not _warned_offline:
                print(f"[house] no announcements: backend not reachable at {HOUSE_URL}")
                _warned_offline = True
    return bool(_waiting) or _fall is not None


def take_fall():
    """The fall question to ask now, once. None if there is none."""
    global _fall
    question, _fall = _fall, None
    return question


def answer_fall(text):
    """Send the person's reply. Returns (what to say, whether to listen again)."""
    try:
        r = requests.post(f"{HOUSE_URL}/api/fall/answer", json={"text": text or ""}, timeout=5)
        r.raise_for_status()
        reply = r.json()
        return reply.get("say", ""), bool(reply.get("again"))
    except (requests.RequestException, ValueError) as e:
        print(f"[house] could not send the fall answer ({type(e).__name__})")
        return "Please stay where you are and wait for help.", False


def take():
    lines = list(_waiting)
    _waiting.clear()
    return lines


def describe():
    if not HOUSE_LINK:
        return "off (HOUSE_LINK=off)"
    try:
        h = requests.get(f"{HOUSE_URL}/api/health", timeout=2).json()
        fall_on = (h.get("fall") or {}).get("online")
        return (f"{HOUSE_URL} - house {'ONLINE' if h.get('house_online') else 'offline'}, "
                f"fall sensor {'ONLINE' if fall_on else 'offline'}, "
                f"llm {h.get('llm')}, rules {h.get('rules')}")
    except (requests.RequestException, ValueError):
        return f"{HOUSE_URL} - NOT reachable (start piper-smart-home\\backend\\server.py)"
