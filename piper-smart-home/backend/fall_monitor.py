"""PIPER backend — what the whole robot does when the fall board raises an alert.

The fall ESP32 (fall01) detects the fall and holds its Telegram message for a
moment while PIPER asks "Do you need help?":

    fall   -> diary row, then the question
    check  -> the same, for a gentle "sat on the floor for long" alert

A fall does not switch anything in the house (removed 24 Dec on request). The
unattended-stove cut-off in rules.py and on the house board is separate.

    answer                       Telegram
    --------------------------   --------------------------------------------
    "yes", "it hurts", ...       sent now, with the person's own words
    "no", "I'm fine"             NOT sent, alert cleared. If they stay lying
                                 still, the board alerts and PIPER asks again.
    no answer / unclear, twice   sent now
    stands up before answering   NOT sent

SAFETY: the board only WAITS for us, it never depends on us. It sends by itself
if the laptop is not connected, if the voice chat has not picked up the question
within 15 s, or if no decision arrives in time after that.

MQTT (piper/...): sensor/fall01 (retained status), event/fall01, availability/fall01
in; cmd/fall01 out, {"action": ...}:
    asking      the question is being asked, keep holding the message
    send_alert  send it now ("text": what the person said)
    user_ok     no help needed: do not send, clear the alert
    notify      send "text" to the family (stove cut-off)
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time

import config

log = logging.getLogger("piper.fall")

# The question must be one where "yes" means "send help": with "Are you okay?"
# a "no" would mean the opposite.
ASK_FALL = "I think you may have fallen. Do you need help?"
ASK_CHECK = "I can see you are on the floor. Do you need help?"
ASK_AGAIN = "I didn't hear you clearly. Do you need help? Please say yes or no."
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

# Answers to "Do you need help?". Order matters, and when in doubt it is never
# "ok": telling the family for nothing is a small mistake, missing an injury is not.
_NOT_HURT = re.compile(r"\b(?:not hurt(?:ing)?|(?:doesn'?t|don'?t|didn'?t) hurt|no pain|not in pain|"
                       r"nothing hurts|(?:don'?t|do not|no) need(?: any| your)?(?: help)?|no help|"
                       r"without help|no problem|nothing wrong)\b", re.I)
_BAD = re.compile(r"\b(?:hurts?|hurting|pain\w*|ache|aching|can'?t|cannot|can not|unable|ambulance|"
                  r"doctor|hospital|stuck|dizzy|bleed\w*|blood|broken?|"
                  r"not (?:ok|okay|fine|good|well|really|alright|all right|sure)|"
                  r"sakit|tolong|tak boleh)\b", re.I)
_YES = re.compile(r"\b(?:yes|yeah|yep|yup|ya|help|please|come|call)\b", re.I)
_NO = re.compile(r"\b(?:no|nope|nah|ok|okay|fine|good|alright|all right)\b", re.I)


def classify(text: str) -> str:
    """'help' | 'ok' (no help needed) | 'unclear' | 'silence'"""
    t = (text or "").replace("\u2019", "'").strip()
    if not t:
        return "silence"
    rest = _NOT_HURT.sub(" ", t)            # "no pain", "I don't need help"
    if _BAD.search(rest):
        return "help"                       # also "no, I can't get up"
    yes = bool(_YES.search(rest))
    no = bool(_NO.search(rest)) or rest != t
    if yes and no:
        return "unclear"                    # "yes, I'm fine": ask again
    return "help" if yes else "ok" if no else "unclear"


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
        self._note(self.reason)

    def _end(self, reason: str):
        if not self.active:
            return
        was = self.level
        self.active, self.level, self._question = False, "", None
        log.info("fall alert ended (%s)", reason)
        try:
            self.diary.log("fall alert", {"recovered": "ended, got up again",
                                          "user_ok": "ended, said no help was needed",
                                          "manual": "ended, cleared by the family"}.get(reason, "ended"),
                           source="fall01", kind="note")
        except Exception:                                   # noqa: BLE001
            log.exception("diary")
        if was == "fall" and reason == "recovered":
            self.speak("I can see you are up again. Please sit down and rest for a while.")

    def _note(self, reason: str):
        what = REASONS.get(reason, "a possible fall")
        try:
            self.diary.log("fall sensor", f"warning for {what}", source="fall01", kind="alert")
        except Exception:                                   # noqa: BLE001
            log.exception("diary")

    # -- to and from the robot's voice ---------------------------------------

    def _ask(self, text: str):
        self._id += 1
        self._asks += 1
        self._question = {"id": self._id, "text": text, "level": self.level, "ts": time.time()}

    def take_question(self) -> dict | None:
        """Hand the question to the voice chat, once."""
        with self._lock:
            q, self._question = self._question, None
            if not (q and self.active and time.time() - q["ts"] < QUESTION_FRESH_S):
                return None
        self._send({"action": "asking"})    # the board keeps holding its message
        return {"id": q["id"], "text": q["text"], "level": q["level"]}

    def answer(self, text: str) -> dict:
        """The person's reply -> {"say": what PIPER says now, "again": listen again?}"""
        meaning = classify(text)
        with self._lock:
            if not self.active:             # they stood up while PIPER was talking
                return {"say": "", "again": False, "meaning": meaning}
            again = meaning in ("unclear", "silence") and self._asks < MAX_ASKS
            if again:
                self._asks += 1
        if again:
            self._send({"action": "asking"})
            return {"say": ASK_AGAIN, "again": True, "meaning": meaning}
        log.warning("answer to 'do you need help?': %r -> %s", text, meaning)

        if meaning == "ok":
            self._send({"action": "user_ok"})
            say = "Okay. Take your time getting up. Say Hey Jarvis if you need me."
        else:
            words = {"help": f"They need HELP. They said: '{text}'.",
                     "silence": "PIPER asked twice if they need help. NO ANSWER.",
                     }.get(meaning, f"PIPER asked twice, no clear answer. It heard: '{text}'.")
            self._send({"action": "send_alert", "text": self._clean(words)})
            say = ("Stay where you are. I am asking your family to come and help you."
                   if meaning == "help" else
                   "Stay where you are. I am asking your family to come and check on you.")
        try:
            self.diary.log("fall answer", {"ok": "said no help was needed", "help": "asked for help",
                                           "silence": "did not answer"}.get(meaning, "answer was not clear"),
                           source="voice", kind="note")
        except Exception:                                   # noqa: BLE001
            log.exception("diary")
        return {"say": say, "again": False, "meaning": meaning}

    # -- Telegram, through the fall board (it holds the bot token) -----------

    def notify(self, text: str) -> bool:
        """Send the family a Telegram message. False if the fall board is offline."""
        return self._send({"action": "notify", "text": self._clean(text)})

    @staticmethod
    def _clean(text: str, limit: int = 300) -> str:
        """The board reads JSON very simply: no escapes, and a short text."""
        text = re.sub(r"\s+", " ", text.replace('"', "'").replace("\\", "/")).strip()
        return text.encode("utf-8")[:limit].decode("utf-8", "ignore")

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
