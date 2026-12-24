"""Tests for the fall response (fall_monitor.py). No broker, no boards needed.

    python test_fall_monitor.py
"""
import json
import tempfile
import time
import unittest
from pathlib import Path

from diary import Diary
from fall_monitor import FallMonitor, classify


class State:
    def __init__(self, state="off"):
        self.state = state


class Client:
    def __init__(self):
        self.sent = []

    def is_connected(self):
        return True

    def publish(self, topic, payload, qos=0, retain=False):
        self.sent.append((topic, json.loads(payload), retain))


class Home:
    def __init__(self):
        self.client = Client()
        self.states = {"living_light": State(), "bedroom_light": State(),
                       "kitchen_light": State(), "fan": State("on"), "stove": State("on")}
        self.commands = []

    def command(self, dev, action, value=None, source="voice", wait=True):
        self.commands.append((dev, action, source))
        self.states[dev].state = action
        return True, ""


class FallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.diary = Diary(str(Path(self.tmp.name) / "t.db"))
        self.home, self.spoken = Home(), []
        self.fall = FallMonitor(self.home, self.diary, speak=self.spoken.append)
        self.fall.on_message("availability", "fall01", "online")

    def tearDown(self):
        time.sleep(0.05)
        self.diary._conn.close()
        self.tmp.cleanup()

    def event(self, name="fall", level="fall", reason="sudden_drop"):
        self.fall.on_message("event", "fall01", {"event": name, "level": level, "reason": reason})
        time.sleep(0.1)                     # the lights are switched on their own thread

    def status(self, alert, level="", reason=""):
        self.fall.on_message("sensor", "fall01", {"alert": alert, "level": level, "reason": reason})
        time.sleep(0.1)

    def sent(self):
        """Decisions sent to the board ("asking" only keeps it waiting)."""
        return [p for t, p, _ in self.home.client.sent
                if t == "piper/cmd/fall01" and p["action"] != "asking"]

    def asking(self):
        return sum(p["action"] == "asking" for _, p, _ in self.home.client.sent)

    def test_fall_diary_and_question_but_no_house_commands(self):
        self.event()
        self.assertEqual(self.home.commands, [])                # lights and stove untouched
        self.assertIn("Do you need help", self.fall.take_question()["text"])
        self.assertIsNone(self.fall.take_question())            # asked once
        rows = self.diary.events_in("alert", "today")
        self.assertTrue(any("sudden drop" in r[2] for r in rows))

    def test_event_and_status_are_one_alert(self):
        self.event()
        self.fall.take_question()
        self.status(True, "fall", "sudden_drop")
        self.assertIsNone(self.fall.take_question())

    def test_alert_missed_while_offline_is_picked_up_from_the_status(self):
        self.status(True, "fall", "long_lie")
        self.assertTrue(self.fall.active)

    def test_old_alert_from_a_dead_board_is_ignored(self):
        fall = FallMonitor(self.home, self.diary)
        fall.on_message("sensor", "fall01", {"alert": True, "level": "fall"})
        fall.on_message("availability", "fall01", "offline")
        self.assertFalse(fall.active)

    def test_check_only_asks(self):
        self.event(level="check", reason="sitting_on_floor_too_long")
        self.assertEqual(self.home.commands, [])
        self.assertIsNotNone(self.fall.take_question())

    def test_check_becomes_a_real_fall(self):
        self.event(level="check")
        self.event(level="fall")
        self.assertEqual(self.fall.level, "fall")
        self.assertIn("fallen", self.fall.take_question()["text"])

    def test_no_help_needed_means_no_telegram(self):
        for level in ("fall", "check"):
            self.home.client.sent.clear()
            self.event(level=level)
            r = self.fall.answer("no")
            self.assertEqual(self.sent(), [{"action": "user_ok"}], level)
            self.assertFalse(r["again"])
            self.event("cleared", "", "user_ok")            # the board confirms
            self.assertFalse(self.fall.active)

    def test_yes_sends_the_telegram(self):
        self.event()
        r = self.fall.answer('yes, my "leg" hurts')
        self.assertEqual(self.sent()[0]["action"], "send_alert")
        self.assertIn("leg", self.sent()[0]["text"])
        self.assertNotIn('"', self.sent()[0]["text"])           # the board can't read escapes
        self.assertIn("Stay where you are", r["say"])

    def test_silence_asks_again_then_sends_the_telegram(self):
        self.event()
        self.fall.take_question()
        self.assertTrue(self.fall.answer("")["again"])
        self.assertEqual(self.sent(), [])                       # still waiting
        self.assertEqual(self.asking(), 2)                      # the board was told both times
        self.assertFalse(self.fall.answer("")["again"])
        self.assertEqual(self.sent()[0]["action"], "send_alert")
        self.assertIn("NO ANSWER", self.sent()[0]["text"])

    def test_unclear_twice_sends_the_telegram(self):
        self.event()
        self.fall.answer("banana")
        self.fall.answer("yes I'm fine")
        self.assertEqual(self.sent()[0]["action"], "send_alert")

    def test_board_is_told_when_the_question_is_picked_up(self):
        self.event()
        self.assertEqual(self.asking(), 0)      # voice chat not running: board sends by itself
        self.fall.take_question()
        self.assertEqual(self.asking(), 1)

    def test_getting_up_ends_it(self):
        self.event()
        self.event("recovered", "", "recovered")
        self.assertFalse(self.fall.active)
        self.assertIsNone(self.fall.take_question())
        self.assertEqual(self.fall.answer("I'm okay")["say"], "")
        self.event()                                             # a second fall works
        self.assertTrue(self.fall.active)

    def test_commands_are_never_retained(self):
        self.event()
        self.fall.answer("help me")
        self.assertTrue(all(not retain for _, _, retain in self.home.client.sent))

    def test_notify_reports_when_the_board_is_offline(self):
        self.fall.on_message("availability", "fall01", "offline")
        self.assertFalse(self.fall.notify("stove"))

    def test_what_the_answers_mean(self):
        for text, want in {     # answers to "Do you need help?"
            "yes": "help", "yes please": "help", "help": "help", "help me": "help",
            "call my daughter": "help", "tolong": "help", "my hip is painful": "help",
            "no": "ok", "no thank you": "ok", "No, I'm fine.": "ok", "I'm okay": "ok",
            "I don't need help": "ok", "no need": "ok", "no pain": "ok", "I'm not hurt": "ok",
            "I\u2019m fine, no help": "ok",
            # "no" together with anything bad is never "ok"
            "no, I can't get up": "help", "no my leg hurts": "help", "I'm not okay": "help",
            "I\u2019m not okay": "help", "no pain but I can\u2019t move": "help",
            "no, call an ambulance": "help", "I don't need help but it hurts": "help",
            "yes I'm fine": "unclear", "what": "unclear", "I don't know": "unclear",
            "": "silence",
        }.items():
            self.assertEqual(classify(text), want, text)


if __name__ == "__main__":
    unittest.main()
