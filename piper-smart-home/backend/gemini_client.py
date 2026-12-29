"""PIPER backend — Gemini wrapper with an offline fallback.

If GEMINI_API_KEY is set and google-genai (or the older google-generativeai) is installed, real Gemini is
used. Otherwise a small rule-based stub stands in, so the whole MQTT pipeline
can be developed, demoed and marked without an API key or an internet
connection. The stub returns exactly the same JSON shape as the real model,
which is the point of having a strict contract in the first place.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time

import config

log = logging.getLogger("piper.gemini")

API_KEY = os.getenv("GEMINI_API_KEY", "")
MODEL_NAME = os.getenv("GEMINI_MODEL", "gemini-flash-lite-latest")  # same default as robot_server

_model = None
# How many times a live Gemini call failed and the stub answered instead.
# Test runs check this, so a dead model or key can't quietly pass as "gemini".
fallback_count = 0
last_error = ""

class _NewSdkModel:
    """google-genai (the current SDK, also used by robot_server)."""

    def __init__(self, api_key: str, model: str):
        from google import genai
        from google.genai import types
        # v1beta: google-genai 3.0 changed its default to v1, which does not have the
        # '-latest' model names (404). robot_server already asks for v1beta.
        self._client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})
        self._types = types
        self._name = model

    def ask(self, system_prompt: str, user_text: str) -> str:
        resp = self._client.models.generate_content(
            model=self._name,
            contents=[system_prompt, f"The person said: {user_text}"],
            config=self._types.GenerateContentConfig(
                response_mime_type="application/json", temperature=0.4),
        )
        if not resp.text:
            raise RuntimeError("Gemini sent an empty reply")
        return resp.text


class _OldSdkModel:
    """google-generativeai (old SDK), only if the new one is missing."""

    def __init__(self, api_key: str, model: str):
        import google.generativeai as genai
        genai.configure(api_key=api_key)
        self._m = genai.GenerativeModel(model)

    def ask(self, system_prompt: str, user_text: str) -> str:
        resp = self._m.generate_content(
            [system_prompt, f"The person said: {user_text}"],
            generation_config={"response_mime_type": "application/json",
                               "temperature": 0.4},
        )
        return resp.text


if API_KEY:
    for _sdk in (_NewSdkModel, _OldSdkModel):
        try:
            _model = _sdk(API_KEY, MODEL_NAME)
            log.info("using Gemini model %s (%s)", MODEL_NAME, _sdk.__name__)
            break
        except Exception as e:                  # noqa: BLE001
            log.warning("Gemini via %s unavailable (%s)", _sdk.__name__, e)
    if _model is None:
        log.warning("Gemini unavailable — falling back to the offline stub")


def ask(system_prompt: str, user_text: str) -> str:
    """Return the model's raw text. Falls back to the stub on any failure."""
    global fallback_count, last_error
    if _model is not None:
        try:
            try:
                return _model.ask(system_prompt, user_text)
            except Exception as e:              # noqa: BLE001
                # "503 high demand" / "429" are usually gone a second later
                # (seen 4 times in one chat_eval run, 17 Dec). Try once more.
                if not any(k in str(e) for k in ("503", "UNAVAILABLE", "429", "overloaded")):
                    raise
                log.warning("Gemini busy (%s) — trying again", str(e)[:80])
                time.sleep(1.5)
                return _model.ask(system_prompt, user_text)
        except Exception as e:                  # noqa: BLE001
            fallback_count += 1
            last_error = str(e)[:300]
            log.error("Gemini call failed (%s) — using offline stub", e)
    return _offline_stub(user_text)


# ---------------------------------------------------------------------------
# Offline stub — keyword intent matching. Not clever; only needs to be honest.
# ---------------------------------------------------------------------------

_ON_WORDS = ("turn on", "switch on", "on the", "put on", "light up", "open the light")
_OFF_WORDS = ("turn off", "switch off", "off the", "shut off", "close the light")


# Also "turn the fan off", "switch all the lights on"
_ON_RE = re.compile(r"\b(?:turn|switch|put)\b.{0,30}\bon\b")
_OFF_RE = re.compile(r"\b(?:turn|switch|shut|put)\b.{0,30}\boff\b")
_ALL_LIGHTS = re.compile(r"\b(?:all|every|both)\b.{0,12}\b(?:lights?|lamps?)\b")


def _match_device(text: str) -> str | None:
    text = text.lower()
    best, best_len = None, 0
    for dev_id, d in config.DEVICES.items():
        for alias in d["aliases"] + [dev_id.replace("_", " ")]:
            if alias in text and len(alias) > best_len:
                best, best_len = dev_id, len(alias)
    return best


def _offline_stub(user_text: str) -> str:
    t = user_text.lower().strip()

    # Questions about the past: same "query" contract as the real model.
    import diary_query                      # imported here to keep start-up light
    q = diary_query.from_keywords(t)
    if q:
        return json.dumps({"speech": "Let me check my notes.", "commands": [], "query": q})

    on = any(w in t for w in _ON_WORDS) or bool(_ON_RE.search(t))
    off = any(w in t for w in _OFF_WORDS) or bool(_OFF_RE.search(t))
    if _ALL_LIGHTS.search(t) and on != off:
        action = "on" if on else "off"
        return json.dumps({
            "speech": f"Okay, turning all the lights {action}.",
            "commands": [{"device": d, "action": action}
                         for d in config.DEVICES if d.endswith("_light")],
        })

    device = _match_device(t)
    if device and not config.DEVICES[device].get("voice_control", True):
        # e.g. the stove: never a command, on or off.
        return json.dumps({
            "speech": ("I'm not able to control the stove. "
                       "Please use the knob on the stove yourself."),
            "commands": [],
        })

    # fan speed: "set the fan to 60"
    m = re.search(r"\b(\d{1,3})\s*(?:percent|%)?\b", t)
    if device == "fan" and m and any(w in t for w in ("set", "speed", "to")):
        return json.dumps({
            "speech": f"Setting the fan to {int(m.group(1))} percent.",
            "commands": [{"device": "fan", "action": "set", "value": int(m.group(1))}],
        })

    if device and off and not on:
        return json.dumps({
            "speech": f"Okay, turning the {config.DEVICES[device]['friendly']} off.",
            "commands": [{"device": device, "action": "off"}],
        })

    if device and on and not off:
        if not config.DEVICES[device]["allow_on"]:
            return json.dumps({
                "speech": ("I'm not able to switch the stove on for you. "
                           "If you'd like to cook, please turn it on yourself and "
                           "I'll remind you about it later."),
                "commands": [],
            })
        return json.dumps({
            "speech": f"Okay, turning the {config.DEVICES[device]['friendly']} on.",
            "commands": [{"device": device, "action": "on"}],
        })

    if "medicine" in t or "pill" in t or "tablet" in t:
        return json.dumps({"speech": "Good, I've written down that you took your medicine.",
                           "commands": [],
                           "log": {"event": "medicine", "value": "taken"}})

    return json.dumps({
        "speech": "I'm not quite sure what you'd like me to do. Could you say that again?",
        "commands": [],
    })
