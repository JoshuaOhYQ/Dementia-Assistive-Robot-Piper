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
        return [p for t, p, _ in self.home.client.sent if t == "piper/cmd/fall01"]

    def test_fall_lights_on_stove_off_diary_question(self):
        self.event()
        self.assertEqual({c for c in self.home.commands},
                         {("living_light", "on", "rule"), ("bedroom_light", "on", "rule"),
                          ("kitchen_light", "on", "rule"), ("stove", "off", "rule")})
        self.assertIn("Are you okay", self.fall.take_question()["text"])
        self.assertIsNone(self.fall.take_question())            # asked once
        rows = self.diary.events_in("alert", "today")
        self.assertTrue(any("sudden drop" in r[2] for r in rows))

    def test_event_and_status_are_one_alert(self):
        self.event()
        self.fall.take_question()
        n = len(self.home.commands)
        self.status(True, "fall", "sudden_drop")
        self.assertEqual(len(self.home.commands), n)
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
        self.assertIn(("stove", "off", "rule"), self.home.commands)

    def test_okay_after_a_check_clears_it(self):
        self.event(level="check")
        r = self.fall.answer("yes I'm fine")
        self.assertEqual(self.sent(), [{"action": "user_ok"}])
        self.assertFalse(r["again"])

    def test_okay_after_a_real_fall_does_not_cancel_the_alert(self):
        self.event()
        self.fall.answer("I'm okay")
        self.assertEqual([p["action"] for p in self.sent()], ["notify"])
        self.assertTrue(self.fall.active)

    def test_help_tells_the_family(self):
        self.event(level="check")
        r = self.fall.answer('my "leg" hurts, help')
        self.assertIn("HELP", self.sent()[0]["text"])
        self.assertNotIn('"', self.sent()[0]["text"])           # the board can't read escapes
        self.assertIn("Stay where you are", r["say"])

    def test_silence_asks_again_then_tells_the_family(self):
        self.event()
        self.assertTrue(self.fall.answer("")["again"])
        r = self.fall.answer("")
        self.assertFalse(r["again"])
        self.assertIn("NO ANSWER", self.sent()[0]["text"])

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
        for text, want in {
            "I'm okay": "ok", "yes": "ok", "I am fine, thank you": "ok", "no problem": "ok",
            "I don't need help": "ok",
            "no": "help", "I'm not okay": "help", "I can't get up": "help",
            "I\u2019m not okay": "help", "I can\u2019t move": "help",
            "my hip is painful": "help", "yes but my arm hurts": "help",
            "it hurts, no problem though pain": "help",
            "tolong": "help", "": "silence", "what": "unclear",
        }.items():
            self.assertEqual(classify(text), want, text)


if __name__ == "__main__":
    unittest.main()
