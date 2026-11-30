"""Tests for conversational memory. No broker, no ESP32, no Gemini needed.

    python test_memory.py

Every test uses its own throwaway database; your real piper_diary.db is never touched.
"""
from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import command_bridge  # noqa: E402
import gemini_client  # noqa: E402
import memory_admin  # noqa: E402
import pipeline  # noqa: E402
from diary import Diary  # noqa: E402
from memory import SESSION_GAP_S, Memory, normalise  # noqa: E402
from test_diary_query import FakeHome  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.tmp.name) / "memory_test.db")
        self.diary = Diary(self.path)
        self.mem = Memory.for_diary(self.diary)
        self.home = FakeHome()
        self.now = int(time.time())

    def tearDown(self):
        self.diary._conn.close()
        self.tmp.cleanup()

    def say(self, text, reply="Okay.", at=None, **extra):
        self.mem.record(text, {"speech": reply, **extra}, now=self.now if at is None else at)


class Storage(Base):
    def test_same_file_as_diary(self):
        self.say("hello")
        tables = {r[0] for r in self.diary._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({"events", "conversation", "facts"} <= tables)
        self.assertIs(Memory.for_diary(self.diary), self.mem)

    def test_both_sides_are_stored_with_the_route(self):
        self.say("turn on the fan", "The fan is on.",
                 accepted=[{"device": "fan", "action": "on"}])
        rows = self.mem.transcript()
        self.assertEqual([(r[1], r[2], r[3]) for r in rows],
                         [("person", "turn on the fan", None), ("piper", "The fan is on.", "command")])

    def test_reopening_the_file_keeps_memory(self):
        self.say("my daughter is coming")
        self.diary._conn.close()
        self.diary = Diary(self.path)
        self.mem = Memory.for_diary(self.diary)
        self.assertEqual(self.mem.transcript()[0][2], "my daughter is coming")

    def test_old_diary_file_still_opens(self):
        self.assertEqual(self.diary.events_in("note", "today"), [])


class Sessions(Base):
    def test_recent_is_the_current_conversation_only(self):
        self.say("good morning", at=self.now - 3 * SESSION_GAP_S)
        self.say("turn on the bedroom light", "The bedroom light is on.", at=self.now - 60)
        self.say("and the fan too", "The fan is on.", at=self.now - 30)
        self.assertEqual([r[2] for r in self.mem.recent(self.now)],
                         ["turn on the bedroom light", "The bedroom light is on.",
                          "and the fan too", "The fan is on."])

    def test_long_silence_starts_fresh(self):
        self.say("turn on the bedroom light", at=self.now - SESSION_GAP_S - 5)
        self.assertEqual(self.mem.recent(self.now), [])

    def test_only_last_turns_are_kept_in_context(self):
        for i in range(10):
            self.say(f"sentence {i}", at=self.now - 100 + i)
        self.assertEqual(len(self.mem.recent(self.now)), 6)
        self.assertEqual(self.mem.recent(self.now)[-1][2], "Okay.")


class Repeats(Base):
    def test_normalise(self):
        self.assertEqual(normalise("Piper, did I take my MEDICINE today??"),
                         "did i take my medicine today")

    def test_counts_same_question_today(self):
        for at in (self.now - 300, self.now - 200, self.now - 100):
            self.say("Did I take my medicine?", at=at)
        self.say("did i take my medicine", at=self.now - 86400 * 2)    # another day
        self.assertEqual(self.mem.times_asked_today("Piper, did I take my medicine", self.now), 3)
        self.assertEqual(self.mem.repeats_today(now=self.now)[0][0], 3)

    def test_context_mentions_repeat(self):
        self.say("did I take my medicine", at=self.now - 100)
        self.assertIn("1 time(s) earlier today", self.mem.context("did I take my medicine", self.now)[-1])


class Facts(Base):
    def test_set_update_forget(self):
        self.mem.set_fact("Daughter", "Mei")
        self.mem.set_fact("daughter", "Mei, visits on Sundays")
        self.assertEqual(self.mem.facts(), [("daughter", "Mei, visits on Sundays")])
        self.assertIn("FACT  daughter: Mei, visits on Sundays", self.mem.context("hi"))
        self.assertTrue(self.mem.forget_fact("daughter"))
        self.assertEqual(self.mem.facts(), [])

    def test_admin_tool(self):
        memory_admin.main(["--db", self.path, "set", "doctor", "Dr Lim, Klinik Kesihatan"])
        self.assertEqual(Memory.for_diary(Diary(self.path)).facts(),
                         [("doctor", "Dr Lim, Klinik Kesihatan")])


class Retention(Base):
    def test_forget_older_than(self):
        self.say("old", at=self.now - 40 * 86400)
        self.say("new", at=self.now - 60)
        self.assertEqual(self.mem.forget_older_than(30, now=self.now), 2)
        self.assertEqual([r[2] for r in self.mem.transcript()], ["new", "Okay."])

    def test_diary_rows_are_not_touched(self):
        self.diary.log("medicine", "taken", "conversation", ts=self.now - 40 * 86400)
        self.mem.forget_older_than(30, now=self.now)
        self.assertEqual(self.diary._conn.execute("SELECT COUNT(*) FROM events").fetchone()[0], 1)


class Prompt(Base):
    def test_prompt_has_memory_and_its_rules(self):
        p = command_bridge.build_system_prompt(self.home, [], ["10:00  Person: hello"])
        self.assertIn("10:00  Person: hello", p)
        self.assertIn("ALWAYS answered with \"query\"", p)
        self.assertIn("Never say \"you already asked\"", p)

    def test_prompt_without_memory_still_builds(self):
        self.assertIn("start of a new conversation", command_bridge.build_system_prompt(self.home))


class PipelineIntegration(Base):
    """Real pipeline with the offline stub (no API key needed); Gemini is spied on."""

    def setUp(self):
        super().setUp()
        self.prompts = []
        self._real_ask = gemini_client.ask
        gemini_client.ask = lambda prompt, text: (self.prompts.append(prompt), self._real_ask(prompt, text))[1]

    def tearDown(self):
        gemini_client.ask = self._real_ask
        super().tearDown()

    def test_second_sentence_sees_the_first(self):
        pipeline.process("set the fan to 60", self.home, self.diary, source="chat")
        r = pipeline.process("and make it a bit slower", self.home, self.diary, source="chat")
        self.assertIn("Person: set the fan to 60", self.prompts[-1])
        self.assertIn("memory", r["timing_ms"])
        self.assertEqual(len(self.mem.transcript()), 4)

    def test_test_runs_are_not_remembered(self):
        pipeline.process("set the fan to 60", self.home, self.diary, source="eval")
        pipeline.process("turn off the fan", self.home, self.diary, source="accuracy")
        self.assertEqual(self.mem.transcript(), [])
        self.assertIn("start of a new conversation", self.prompts[-1])

    def test_medicine_is_answered_from_the_diary_not_the_conversation(self):
        # Earlier the person CLAIMED they took it, but nothing was logged.
        self.say("I think I took my medicine", "Let me check.", at=int(time.time()) - 60)
        r = pipeline.process("did I take my medicine today?", self.home, self.diary, source="chat")
        self.assertIsNotNone(r["query"])
        self.assertNotIn("Yes", r["speech"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
