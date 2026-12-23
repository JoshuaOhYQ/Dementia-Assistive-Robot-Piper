"""PIPER backend — what the whole robot does when the fall board raises an alert.

The fall ESP32 (fall01) detects the fall and sends the family's Telegram message
BY ITSELF, so the alert still goes out if this program, the broker or the laptop
is down. This module adds what only the whole system can do:

    fall   -> all lights on, stove off, diary row, PIPER asks "Are you okay?"
    check  -> (a gentle "sat on the floor for long" alert) PIPER only asks

and passes the person's answer back to the fall board:

    alert   answer           what happens
    -----   --------------   --------------------------------------------------
    check   "I'm fine"       alert cleared (board sends ALL CLEAR)
    fall    "I'm fine"       alert STAYS: the family is told the answer. Someone
                             who has just fallen may be hurt and not know it, so
                             only standing up or the family can end a real fall.
    any     asks for help    family told, in the person's own words
    any     silence, twice   family told nobody answered

MQTT (piper/...): sensor/fall01 (retained status), event/fall01, availability/fall01
in; cmd/fall01 out ({"action": "user_ok"} and {"action": "notify", "text": ...}).
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time

import config

log = logging.getLogger("piper.fall")

ASK_FALL = ("I think you may have fallen. Stay where you are, I am letting your "
            "family know. Are you okay?")
ASK_CHECK = "I can see you are on the floor. Are you okay?"
ASK_AGAIN = "I didn't hear you clearly. Are you okay?"
MAX_ASKS = 2
QUESTION_FRESH_S = 120      # a question nobody collected in 2 min is not asked late

REASONS = {
    "sudden_drop": "a sudden drop",
    "sudden_drop_sitting": "a sudden drop to sitting",
    "descent_then_still": "a fall, then lying still",
    "descent_then_on_floor": "a fall, then staying on the floor",
    "long_lie": "lying still on the floor",
    "floor_too_long": "a long time on the floor",
    "lost_from_view_on_floor": "lost from view on the floor",
    "sat_after_drop_not_up": "sitting on the floor after a drop",
    "sat_after_drop_still": "sitting still on the floor after a drop",
    "sitting_on_floor_too_long": "sitting on the floor for a long time",
}

# Checked in this order. When in doubt the answer counts as "help": calling the
# family for nothing is a small mistake, missing a real injury is not.
_HELP = re.compile(r"\b(help|hurts?|hurting|pain\w*|ache|aching|can'?t|cannot|can not|fell|"
                   r"fallen|ambulance|doctor|stuck|dizzy|bleed\w*|blood|broken?|"
                   r"not (?:ok|okay|fine|good|well|really|alright|all right)|no|nope|sakit|tolong)\b", re.I)
_OK = re.compile(r"\b(ok|okay|fine|good|great|alright|all right|well|yes|yeah|yep|ya|"
                 r"no problem|nothing wrong)\b", re.I)


def classify(text: str) -> str:
    """'ok' | 'help' | 'unclear' | 'silence'"""
    t = (text or "").replace("\u2019", "'").strip()
    if not t:
        return "silence"
    if re.search(r"\b(no problem|nothing wrong|don'?t need (?:any )?help)\b", t, re.I) \
            and not re.search(r"\b(hurt|pain|can'?t|cannot)\b", t, re.I):
        return "ok"
    if _HELP.search(t):
        return "help"
    if _OK.search(t):
        return "ok"
    return "unclear"


class FallMonitor:
    def __init__(self, home, diary, speak=None):
        self.home = home
        self.diary = diary
        self.speak = speak or (lambda text: log.info("SPEAK: %s", text))
        self.online = False
        self.active = False
        self.level = ""             # "fall" | "check"
        self.reason = ""
        self.since = 0.0
        self.status: dict = {}      # last retained status from the board
        self._question: dict | None = None      # waiting to be collected by the robot
        self._asks = 0
        self._id = 0
        self._lock = threading.RLock()

    # -- from MQTT (called on the MQTT thread: must never wait here) --------

    def on_message(self, kind: str, name: str, data):
        if name != config.FALL_NODE:
            return
        with self._lock:
            if kind == "availability":
                self.online = data == "online"
                log.info("fall board is %s", "ONLINE" if self.online else "OFFLINE")
                # An alert raised while the link was down is in the retained status.
                if self.online and self.status.get("alert"):
                    self._start(self.status)
            elif not isinstance(data, dict):
                return
            elif kind == "sensor":
                self.status = data
                if data.get("alert"):
                    if self.online:         # not an old message from a dead board
                        self._start(data)
                elif self.active:
                    self._end(str(data.get("reason", "")))
            elif kind == "event":
                if data.get("event") == "fall":
                    self._start(data)
                elif data.get("event") in ("recovered", "cleared"):
                    self._end(str(data.get("reason", "")))

    def _start(self, data: dict):
        level = "check" if data.get("level") == "check" else "fall"
        if self.active and not (self.level == "check" and level == "fall"):
            return                          # same alert again (event + status)
        self.active, self.level = True, level
        self.reason = str(data.get("reason", ""))
        self.since = time.time()
        self._asks = 0
        self._ask(ASK_FALL if level == "fall" else ASK_CHECK)
        log.warning("%s from the fall board (%s)", level.upper(), self.reason)
        threading.Thread(target=self._respond, args=(level, self.reason), daemon=True).start()

    def _end(self, reason: str):
        if not self.active:
            return
        was = self.level
        self.active, self.level, self._question = False, "", None
        log.info("fall alert ended (%s)", reason)
        try:
            self.diary.log("fall alert", {"recovered": "ended, got up again",
                                          "user_ok": "ended, said they are okay",
                                          "manual": "ended, cleared by the family"}.get(reason, "ended"),
                           source="fall01", kind="note")
        except Exception:                                   # noqa: BLE001
            log.exception("diary")
        if was == "fall" and reason == "recovered":
            self.speak("I can see you are up again. Please sit down and rest for a while.")

    def _respond(self, level: str, reason: str):
        what = REASONS.get(reason, "a possible fall")
        try:
            self.diary.log("fall sensor", f"warning for {what}", source="fall01", kind="alert")
        except Exception:                                   # noqa: BLE001
            log.exception("diary")
        if level != "fall":
            return
        for dev, st in list(self.home.states.items()):
            try:
                if dev.endswith("_light"):
                    self.home.command(dev, "on", source="rule", wait=False)
                elif dev == "stove" and st.state != "off":
                    ok, _ = self.home.command("stove", "off", source="rule")
                    if ok:
                        self.diary.log("stove", "cut off automatically after a fall",
                                       source="rule", kind="alert")
            except Exception:                               # noqa: BLE001
                log.exception("could not switch %s after the fall", dev)

    # -- to and from the robot's voice ---------------------------------------

    def _ask(self, text: str):
        self._id += 1
        self._asks += 1
        self._question = {"id": self._id, "text": text, "level": self.level, "ts": time.time()}

    def take_question(self) -> dict | None:
        """Hand the question to the voice chat, once."""
        with self._lock:
            q, self._question = self._question, None
            if q and self.active and time.time() - q["ts"] < QUESTION_FRESH_S:
                return {"id": q["id"], "text": q["text"], "level": q["level"]}
            return None

    def answer(self, text: str) -> dict:
        """The person's reply -> {"say": what PIPER says now, "again": listen again?}"""
        meaning = classify(text)
        with self._lock:
            if not self.active:             # they stood up while PIPER was talking
                return {"say": "", "again": False, "meaning": meaning}
            level = self.level
            if meaning in ("unclear", "silence") and self._asks < MAX_ASKS:
                self._asks += 1
                return {"say": ASK_AGAIN, "again": True, "meaning": meaning}
        log.warning("answer to 'are you okay?': %r -> %s", text, meaning)

        if meaning == "ok" and level == "check":
            self._send({"action": "user_ok"})       # the board clears it and tells the family
            say = "I'm glad to hear that. Take your time getting up."
        elif meaning == "ok":
            self.notify(f"PIPER asked if they are okay. They answered: \"{text}\". "
                        "The alert stays on until they stand up or you clear it.")
            say = ("I'm glad you can talk to me. Please don't rush to get up. "
                   "I am still asking your family to check on you.")
        elif meaning == "help":
            self.notify(f"PIPER asked if they are okay. They need HELP. They said: \"{text}\".")
            say = "Stay where you are. I am asking your family to come and help you."
        else:
            self.notify("PIPER asked twice if they are okay and got "
                        + ("NO ANSWER." if meaning == "silence"
                           else f"no clear answer. It heard: \"{text}\"."))
            say = "Stay where you are. I am asking your family to come and check on you."
        try:
            self.diary.log("fall answer", {"ok": "said they are okay", "help": "asked for help",
                                           "silence": "did not answer"}.get(meaning, "answer was not clear"),
                           source="voice", kind="note")
        except Exception:                                   # noqa: BLE001
            log.exception("diary")
        return {"say": say, "again": False, "meaning": meaning}

    # -- Telegram, through the fall board (it holds the bot token) -----------

    def notify(self, text: str) -> bool:
        """Send the family a Telegram message. False if the fall board is offline."""
        # The board reads JSON very simply: no escapes, about 400 bytes of text.
        clean = re.sub(r"\s+", " ", text.replace('"', "'").replace("\\", "/")).strip()
        clean = clean.encode("utf-8")[:400].decode("utf-8", "ignore")
        return self._send({"action": "notify", "text": clean})

    def _send(self, payload: dict) -> bool:
        if not self.online or not self.home.client.is_connected():
            log.error("fall board offline, NOT sent: %s", payload)
            return False
        self.home.client.publish(f"{config.TOPIC_ROOT}/cmd/{config.FALL_NODE}",
                                 json.dumps(payload, ensure_ascii=False), qos=1, retain=False)
        return True

    def snapshot(self) -> dict:
        with self._lock:
            return {"online": self.online, "active": self.active, "level": self.level,
                    "reason": self.reason if self.active else "",
                    "sensor_ok": self.status.get("sensor_ok")}
