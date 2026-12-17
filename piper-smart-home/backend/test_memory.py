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
from datetime import datetime  # noqa: E402

from memory import SESSION_GAP_S, Memory, normalise, parse_time, spoken_time  # noqa: E402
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
        check = Diary(self.path)
        try:
            self.assertEqual(Memory.for_diary(check).facts(),
                             [("doctor", "Dr Lim, Klinik Kesihatan")])
        finally:
            check._conn.close()   # Windows cannot delete an open database


class History(Base):
    def test_history_spans_all_conversations(self):
        self.say("my grandson won his match", at=self.now - 3 * 86400)
        for i in range(30):
            self.say(f"chat {i}", at=self.now - 600 + i)
        texts = [r[3] for r in self.mem.history()]
        self.assertEqual(texts[0], "my grandson won his match")      # 3 days old, still there
        self.assertEqual(len(texts), 62)

    def test_history_keeps_newest_when_too_long(self):
        for i in range(50):
            self.say(f"sentence number {i}", at=self.now - 100 + i)
        texts = [r[3] for r in self.mem.history(max_chars=400)]
        self.assertEqual(texts[-2:], ["sentence number 49", "Okay."])
        self.assertNotIn("sentence number 0", texts)

    def test_current_session(self):
        self.say("hello", at=self.now - 30)
        self.assertEqual(self.mem.current_session(self.now), self.now - 30)
        self.assertIsNone(self.mem.current_session(self.now + SESSION_GAP_S + 60))


class Notes(Base):
    def test_add_update_delete(self):
        self.mem.add_note("I have two pets, one fish, one dog.")
        self.mem.add_note("i have two pets one fish one dog")        # same words: no copy
        self.mem.add_note("take medicine three times a day", kind="medicine")
        rows = self.mem.notes()
        self.assertEqual([(r[2], r[3]) for r in rows],
                         [("note", "I have two pets, one fish, one dog"),
                          ("medicine", "take medicine three times a day")])
        self.assertTrue(self.mem.delete_note(rows[0][0]))
        self.assertEqual(len(self.mem.notes()), 1)


class NewerReplacesOlder(Base):
    def test_same_subject_is_replaced(self):
        self.mem.add_note("I have two pets, one fish, one dog", ts=self.now - 100)
        self.mem.add_note("my daughter is Mei", ts=self.now - 90)
        text, gone = self.mem.add_note_replacing("I have three pets now, two cats and a dog")
        self.assertEqual(gone, ["I have two pets, one fish, one dog"])
        self.assertEqual([n[3] for n in self.mem.notes()],
                         ["my daughter is Mei", "I have three pets now, two cats and a dog"])

    def test_different_subjects_are_kept(self):
        self.mem.add_note("my daughter is Mei", ts=self.now - 100)
        self.mem.add_note("my daughter lives in Penang")
        self.mem.add_note("I like gardening")
        self.assertEqual(len(self.mem.notes()), 3)

    def test_newer_medicine_note_replaces_all_older(self):
        self.mem.add_note("medicine three times a day", kind="medicine", ts=self.now - 200)
        self.mem.add_note("blood pressure pill at night", kind="medicine", ts=self.now - 100)
        self.mem.add_note("my medicine is now only in the morning", kind="medicine")
        self.assertEqual([n[3] for n in self.mem.notes()],
                         ["my medicine is now only in the morning"])

    def test_an_older_note_never_replaces_a_newer_one(self):
        self.mem.add_note("I have three pets", ts=self.now)
        self.mem.add_note("I have two pets", ts=self.now - 500)     # e.g. moved in later
        self.assertIn("I have three pets", [n[3] for n in self.mem.notes()])


class Schedule(Base):
    def test_times(self):
        self.assertEqual([parse_time(t) for t in ("8", "8am", "8:30 pm", "20:30", "12am", "7.30")],
                         ["08:00", "08:00", "20:30", "20:30", "00:00", "07:30"])
        for bad in ("25:00", "8:75", "soon", ""):
            self.assertRaises(ValueError, parse_time, bad)
        self.assertEqual(spoken_time("20:30"), "8:30 PM")

    def test_saving_same_name_replaces_old_timing(self):
        self.mem.save_schedule_item("medicine", "Metformin", "8am, 8pm", dose="500 mg")
        self.mem.save_schedule_item("medicine", "metformin", "9am", dose="500 mg")
        items = self.mem.schedule()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["times"], ["09:00"])

    def test_edit_by_id_and_delete(self):
        i = self.mem.save_schedule_item("medicine", "Amlodipine", "8pm", days="Mon, Thu")
        self.mem.save_schedule_item("medicine", "Amlodipine 5mg", "9pm", item_id=i)
        self.assertEqual([(x["name"], x["times"], x["days"]) for x in self.mem.schedule()],
                         [("Amlodipine 5mg", ["21:00"], "daily")])
        self.assertTrue(self.mem.delete_schedule_item(i))
        self.assertEqual(self.mem.schedule(), [])

    def test_doses_on_a_day(self):
        self.mem.save_schedule_item("medicine", "Metformin", "8pm, 8am")
        self.mem.save_schedule_item("medicine", "Vitamin D", "9am", days="Sun")
        self.mem.save_schedule_item("activity", "Walk", "5pm")
        sunday, monday = datetime(2026, 12, 13), datetime(2026, 12, 14)
        self.assertEqual([(t, i["name"]) for t, i in self.mem.doses_on(sunday, "medicine")],
                         [("08:00", "Metformin"), ("09:00", "Vitamin D"), ("20:00", "Metformin")])
        self.assertEqual(len(self.mem.doses_on(monday)), 3)

    def test_one_off_events(self):
        self.mem.save_schedule_item("medicine", "Metformin", "8am")
        self.mem.save_schedule_item("activity", "Eye doctor", "10:30am", date="2026-12-14",
                                    instructions="Klinik Mata, bring glasses")
        self.mem.save_schedule_item("activity", "Physiotherapy", "3pm", date="2026-12-14")
        self.mem.save_schedule_item("activity", "Physiotherapy", "3pm", date="2026-12-21")
        monday, next_monday = datetime(2026, 12, 14), datetime(2026, 12, 21)
        self.assertEqual([(t, i["name"]) for t, i in self.mem.doses_on(monday)],
                         [("08:00", "Metformin"), ("10:30", "Eye doctor"), ("15:00", "Physiotherapy")])
        self.assertEqual(len(self.mem.doses_on(next_monday)), 2)
        self.assertEqual(len(self.mem.doses_on(datetime(2026, 12, 15))), 1)   # medicine only
        self.assertEqual([i["date"] for i in self.mem.events("2026-12-01", "2026-12-31")],
                         ["2026-12-14", "2026-12-14", "2026-12-21"])
        self.assertEqual(len(self.mem.repeating()), 1)

    def test_same_event_on_same_date_is_replaced(self):
        self.mem.save_schedule_item("activity", "Eye doctor", "10am", date="2026-12-14")
        self.mem.save_schedule_item("activity", "eye doctor", "11am", date="2026-12-14")
        self.assertEqual([i["times"] for i in self.mem.schedule()], [["11:00"]])

    def test_moving_an_event_to_another_date(self):
        i = self.mem.save_schedule_item("activity", "Eye doctor", "10am", date="2026-12-14")
        self.mem.save_schedule_item("activity", "Eye doctor", "10am", date="2026-12-18", item_id=i)
        self.assertEqual([x["date"] for x in self.mem.schedule()], ["2026-12-18"])

    def test_old_database_gets_the_date_column(self):
        import sqlite3, threading
        conn = sqlite3.connect(":memory:", check_same_thread=False)
        conn.execute("CREATE TABLE schedule (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, "
                     "name TEXT NOT NULL, dose TEXT NOT NULL DEFAULT '', times TEXT NOT NULL, "
                     "days TEXT NOT NULL DEFAULT 'daily', instructions TEXT NOT NULL DEFAULT '', "
                     "updated INTEGER NOT NULL, norm TEXT NOT NULL UNIQUE)")
        conn.execute("INSERT INTO schedule (kind, name, times, updated, norm) "
                     "VALUES ('medicine', 'Metformin', '08:00', 1, 'medicine:metformin')")
        mem = Memory(conn, threading.Lock())
        self.assertIsNone(mem.schedule()[0]["date"])
        mem.save_schedule_item("activity", "Dentist", "9am", date="2026-12-20")
        self.assertEqual(len(mem.schedule()), 2)

    def test_bad_input_is_refused(self):
        self.assertRaises(ValueError, self.mem.save_schedule_item, "activity", "X", "8am",
                          date="14/12/2026")
        self.assertRaises(ValueError, self.mem.save_schedule_item, "medicine", "", "8am")
        self.assertRaises(ValueError, self.mem.save_schedule_item, "medicine", "X", "")
        self.assertRaises(ValueError, self.mem.save_schedule_item, "medicine", "X", "8am", days="Funday")

    def test_stamp_changes_and_clear(self):
        before = self.mem.stamp()
        self.mem.save_schedule_item("medicine", "Metformin", "8am")
        self.assertNotEqual(self.mem.stamp(), before)
        self.say("hello")
        self.mem.add_note("I like tea")
        done = self.mem.clear()
        self.assertEqual(done, {"conversation": 2, "notes": 1})
        self.assertEqual(len(self.mem.schedule()), 1)          # schedule kept unless asked


class CloudCopy(Base):
    ITEM = dict(id="abc", kind="medicine", name="Metformin", dose="500 mg", times=["20:00", "08:00"],
                days="daily", date=None, instructions="after food", updated=1796990000)

    def test_schedule_mirrors_the_cloud(self):
        self.mem.save_schedule_item("activity", "Old local item", "9am")
        self.assertTrue(self.mem.replace_schedule_from_cloud([self.ITEM]))
        items = self.mem.schedule()
        self.assertEqual([(i["name"], i["times"]) for i in items], [("Metformin", ["08:00", "20:00"])])
        self.assertFalse(self.mem.replace_schedule_from_cloud([self.ITEM]))   # nothing new
        stamp = self.mem.stamp()
        self.assertTrue(self.mem.replace_schedule_from_cloud([dict(self.ITEM, times=["09:00"], updated=1796990100)]))
        self.assertNotEqual(self.mem.stamp(), stamp)
        self.assertTrue(self.mem.replace_schedule_from_cloud([]))
        self.assertEqual(self.mem.schedule(), [])

    def test_appointment_from_the_cloud(self):
        self.mem.replace_schedule_from_cloud([dict(self.ITEM, id="x", kind="activity", name="Dentist",
                                                   times=["09:00"], date="2026-12-20")])
        self.assertEqual(len(self.mem.doses_on(datetime(2026, 12, 20))), 1)

    def test_note_bookkeeping(self):
        self.mem.add_note("I like tea")
        nid = self.mem.notes_for_sync()[0][0]
        self.mem.set_note_cloud_id(nid, "n1")
        self.mem.add_note_from_cloud("n2", "Mei visits on Sundays", "note", self.now)
        self.assertEqual(self.mem.known_cloud_ids(), {"n1", "n2"})
        self.mem.delete_note_by_cloud_id("n2")
        self.assertEqual([n[3] for n in self.mem.notes()], ["I like tea"])

    def test_old_database_gets_cloud_columns(self):
        cols = {r[1] for r in self.diary._conn.execute("PRAGMA table_info(notes)")}
        self.assertIn("cloud_id", cols)


class Retention(Base):
    def test_forget_older_than(self):
        self.say("old", at=self.now - 40 * 86400)
        self.say("new", at=self.now - 60)
        self.assertEqual(self.mem.forget_older_than(30, now=self.now), 2)
        self.assertEqual([r[2] for r in self.mem.transcript()], ["new", "Okay."])

    def test_kept_for_good_by_default(self):
        self.say("very old", at=self.now - 400 * 86400)
        self.assertEqual(self.mem.forget_older_than(now=self.now), 0)
        self.assertEqual(self.mem.transcript(
            time.strftime("%Y-%m-%d", time.localtime(self.now - 400 * 86400)))[0][2], "very old")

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
