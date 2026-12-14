"""Checks the link between the voice chat and the SQL memory database.

    python tests\test_memory_link.py

No microphone, no ESP32 and no Gemini key needed: Gemini is replaced by a
fake. Uses a throwaway database, so the real piper_diary.db is not touched.
"""
import sys as _sys, pathlib as _pl  # run from the robot_server folder's code
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1]))
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

TMP = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["PIPER_DB"] = str(Path(TMP.name) / "memory_link_test.db")   # backend reads this


import config  # noqa: E402  (this robot_server's config)
from chatbot import gemini_service as gs  # noqa: E402
from services import memory_service as ms  # noqa: E402
from services import notes_service, reminder_service  # noqa: E402


class FakeChat:
    fail = False                      # set True to make Gemini "crash"

    def __init__(self, system):
        self.system, self.sent = system, []

    def send_message_stream(self, text):
        self.sent.append(text)
        if FakeChat.fail:
            raise ConnectionError("no internet")
        for piece in ("That sounds ", "lovely. Tell me more."):
            yield type("Chunk", (), {"text": piece})()


class FakeClient:
    def __init__(self):
        self.chats = self
        self.made = []

    def create(self, model, config):
        self.made.append(FakeChat(config["system_instruction"]))
        return self.made[-1]


class FakeExtractor:
    """Stands in for Gemini reading a sentence the rules can't."""

    def __init__(self, answer='{"took_medicine": false, "doses": []}'):
        self.models, self.answer, self.asked = self, answer, []

    def generate_content(self, model, contents, config):
        self.asked.append(contents)
        return type("Resp", (), {"text": self.answer})()


def doses():
    from datetime import datetime
    return [(datetime.fromtimestamp(r[0]).strftime("%H:%M"), r[2])
            for r in ms.diary.events_in("medication", "today")]


def say(text):
    return "".join(gs.stream_gemini(text))


class MemoryLink(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not ms.available():
            raise unittest.SkipTest(f"memory not loaded: {ms.describe_memory()}")

    def setUp(self):
        ms.diary._conn.execute("DELETE FROM events")
        ms.diary._conn.execute("DELETE FROM conversation")
        ms.diary._conn.execute("DELETE FROM facts")
        ms.diary._conn.execute("DELETE FROM notes")
        ms.diary._conn.execute("DELETE FROM schedule")
        ms.diary._conn.commit()
        FakeChat.fail = False
        gs.chat, gs.client, gs._last_used = None, FakeClient(), 0.0
        gs._unseen.clear()
        ms._pending_dose, ms._confirm, ms._reminded_at = None, None, 0
        ms._summary_client = FakeExtractor()             # never the real Gemini
        late = int(datetime.now().replace(hour=23, minute=0, second=0).timestamp())
        clock = patch.object(ms, "_now", return_value=late)   # "6 pm" is in the past
        clock.start()
        self.addCleanup(clock.stop)
        reminder_service._done.clear()
        self._key = gs.GEMINI_API_KEY
        gs.GEMINI_API_KEY = "test"

    def tearDown(self):
        gs.GEMINI_API_KEY = self._key

    def test_own_config_is_kept(self):
        self.assertIs(sys.modules["config"], config)
        self.assertTrue(hasattr(config, "WHISPER_MODEL"))

    def test_medicine_statement_is_logged_and_answered(self):
        reply = say("I have taken my medicine")
        self.assertIn("what time", reply.lower())
        self.assertIn("how many tablets", reply.lower())
        say("at 8am, one tablet")
        self.assertIn("Yes, you took your medicine at", say("did I take my medicine today?"))

    def test_medicine_statement_with_time_and_count_is_logged_immediately(self):
        say("I took one tablet at 8am")
        self.assertIn("Yes", say("did I take my medicine today?"))

    def test_no_note_is_not_a_yes(self):
        reply = say("did I take my medicine today?")
        self.assertNotIn("Yes", reply)

    def test_unsure_sentences_are_not_logged(self):
        for text in ("I think I took my medicine", "I took my medicine already or not",
                     "I haven't taken my tablets", "did I take my pills?"):
            self.assertFalse(ms.took_medicine_statement(text), text)
        self.assertTrue(ms.took_medicine_statement("I just took my blood pressure tablets"))

    def test_every_exchange_is_saved(self):
        say("I went to the market today")
        say("what time is it")
        rows = ms.memory.transcript()
        self.assertEqual([r[1] for r in rows], ["person", "piper", "person", "piper"])
        self.assertEqual(rows[1][2], "That sounds lovely. Tell me more.")
        self.assertIn("current time", rows[3][2])

    def test_gemini_gets_caregiver_facts(self):
        ms.memory.set_fact("daughter", "Mei, visits on Sundays")
        say("hello")
        self.assertIn("daughter: Mei, visits on Sundays", gs.client.made[0].system)

    def test_restart_carries_on_the_conversation(self):
        ms.memory.record("my grandson won his football match", {"speech": "How wonderful!"},
                         now=int(time.time()) - 60)
        say("he was so happy")
        self.assertIn("User: my grandson won his football match", gs.client.made[0].system)

    def test_new_chat_after_long_quiet(self):
        say("hello")
        gs._last_used -= ms.SESSION_GAP_S + 1
        say("hello again")
        self.assertEqual(len(gs.client.made), 2)

    def test_everything_said_survives_any_reset(self):
        say("I had two coffees today")
        for i in range(40):                              # a long chat after it
            say(f"tell me something nice number {i}")
        gs.chat = None                                   # any reset
        say("how many coffees have I had?")
        self.assertIn("User: I had two coffees today", gs.client.made[-1].system)
        self.assertIn("Now (the conversation is still going on):", gs.client.made[-1].system)

    def test_old_days_are_given_after_a_restart(self):
        ms.memory.record("my grandson won his football match", {"speech": "How wonderful!"},
                         now=int(time.time()) - 3 * 86400)
        say("hello")
        system = gs.client.made[0].system
        self.assertIn("User: my grandson won his football match", system)
        self.assertNotIn("Now (the conversation", system)

    def test_sorry_replies_are_saved_too(self):
        FakeChat.fail = True
        reply = say("what is your favourite song")
        rows = ms.memory.transcript()
        self.assertEqual([r[2] for r in rows], ["what is your favourite song", reply])
        self.assertIn("Sorry", reply)

    def test_empty_reply_is_retried_not_just_apologised_for(self):
        # What happened on 14 Dec: Gemini streamed nothing at all for "how
        # many cups of coffee did I have yesterday?" - no exception, just no
        # text - and PIPER said sorry on the first try instead of retrying.
        calls = []

        def empty_once(chat, text):
            calls.append(text)
            if len(calls) == 1:
                return
            yield type("Chunk", (), {"text": "You had two cups of coffee yesterday."})()
        original, FakeChat.send_message_stream = FakeChat.send_message_stream, empty_once
        try:
            reply = say("how many cups of coffee did I have yesterday")
        finally:
            FakeChat.send_message_stream = original
        self.assertEqual(reply, "You had two cups of coffee yesterday.")
        self.assertEqual(len(calls), 2)

    def test_two_empty_replies_in_a_row_still_get_a_sorry(self):
        def always_empty(chat, text):
            return
            yield                          # pragma: no cover (makes this a generator)
        original, FakeChat.send_message_stream = FakeChat.send_message_stream, always_empty
        try:
            reply = say("what is your favourite song")
        finally:
            FakeChat.send_message_stream = original
        self.assertIn("Sorry", reply)

    def test_each_exchange_saved_once(self):
        say("I took one tablet at 8am")
        gs.ask_gemini("what is the date today")
        self.assertEqual(len(ms.memory.transcript()), 4)

    def test_notes_are_in_the_shared_database(self):
        reply = say("remember that I have two pets, one fish and one dog")
        self.assertIn("I have saved this", reply)
        rows = ms.diary._conn.execute("SELECT kind, text FROM notes").fetchall()
        self.assertEqual(rows, [("note", "I have two pets, one fish and one dog")])
        say("hello")                                     # new chat sees the note
        self.assertIn("I have two pets, one fish and one dog", gs.client.made[-1].system)

    # -------------------------------------------------------- conversation

    def test_answer_is_followed_up_and_the_chat_continues(self):
        say("I took one tablet at 8am")
        reply = say("Have I taken my medicine?")
        self.assertEqual(reply, "Yes, you took your medicine at 8 this morning. "
                                "That sounds lovely. Tell me more.")
        self.assertIn("Yes, you took your medicine", gs.client.made[-1].sent[-1])

    def test_unsafe_follow_up_is_left_out(self):
        say("I took one tablet at 8am")
        gs.chat, gs.client = None, FakeClient()

        def bad(chat, text):
            yield type("Chunk", (), {"text": "You should take 2 tablets now."})()
        original, FakeChat.send_message_stream = FakeChat.send_message_stream, bad
        try:
            reply = say("Have I taken my medicine?")
        finally:
            FakeChat.send_message_stream = original
        self.assertEqual(reply, "Yes, you took your medicine at 8 this morning.")

    def test_gemini_failing_does_not_spoil_the_answer(self):
        say("I took one tablet at 8am")
        gs.chat = None
        FakeChat.fail = True
        self.assertEqual(say("Have I taken my medicine?"),
                         "Yes, you took your medicine at 8 this morning.")

    def test_no_follow_up_when_not_confirmed(self):
        self.assertIn("check your pill box", say("Have I taken my medicine?"))
        self.assertEqual(gs.client.made, [])

    def test_local_answers_reach_the_open_chat(self):
        say("hello")
        say("what time is it")
        say("thank you")
        self.assertIn("The current time is", gs.client.made[-1].sent[-1])

    def test_feelings_are_not_taken_as_a_dose_answer(self):
        say("I have taken my medicine")
        reply = say("I'm feeling a little tired")
        self.assertEqual(reply, "That sounds lovely. Tell me more.")
        self.assertIsNone(ms._pending_dose)
        self.assertEqual(ms.diary.events_in("medication", "today"), [])

    def test_clock_time_is_not_a_tablet_count(self):
        say("I have taken my medicine")
        self.assertEqual(say("at 8:30"), "How many tablets did you take?")
        self.assertEqual(ms.diary.events_in("medication", "today"), [])

    def test_unsure_answer_is_not_written_down(self):
        say("I have taken my medicine")
        self.assertIn("won't write it down", say("I don't know"))
        self.assertEqual(ms.diary.events_in("medication", "today"), [])

    def test_passing_feelings_are_not_saved_as_notes(self):
        for text in ("I'm feeling a little tired", "I am very sad today", "I have a headache",
                     "My knee hurts a lot", "I didn\u2019t sleep well", "Since this morning",
                     "I've been coughing all night", "I feel much better now"):
            say(text)
        self.assertEqual(notes_service.all_notes(), [])
        self.assertEqual(len(ms.memory.transcript()), 16)      # still in the conversation

    def test_lasting_facts_and_requests_are_still_saved(self):
        for text in ("I am allergic to peanuts", "I like to feel the sun every morning",
                     "My daughter is a nurse", "remember that my knee hurts when it rains"):
            say(text)
        self.assertEqual(len(notes_service.all_notes()), 4)

    # ---------------------------------------------------- reporting doses

    def test_two_doses_in_one_sentence(self):
        reply = say("I took one at 12.30 pm and one at 6 pm.")
        self.assertEqual(reply, "I've noted your medicine: one tablet at 12:30 PM and "
                                "one tablet at 6 PM. Is that right?")
        self.assertEqual(doses(), [("12:30", "taken"), ("18:00", "taken")])
        self.assertEqual(notes_service.all_notes(), [])

    def test_each_dose_keeps_its_own_count(self):
        say("I took two tablets at 8am and another at 8pm")
        self.assertEqual(doses(), [("08:00", "taken (2 tablets)"), ("20:00", "taken")])

    def test_twice_asks_for_both_times(self):
        self.assertIn("What times", say("I took my tablets twice today"))
        self.assertEqual(say("8 am"), "And what time was the other one?")
        self.assertEqual(say("6 pm"), "How many tablets did you take?")
        say("one each")
        self.assertEqual(doses(), [("08:00", "taken"), ("18:00", "taken")])

    def test_morning_and_night_are_not_given_made_up_times(self):
        self.assertIn("What times", say("I took one this morning and another at night"))
        self.assertEqual(doses(), [])
        say("8 am and 9 pm, one each")
        self.assertEqual(doses(), [("08:00", "taken"), ("21:00", "taken")])

    def test_no_removes_a_wrong_record(self):
        say("I took one tablet at 8am")
        reply = say("No, it was one at 9am")
        self.assertIn("one tablet at 9 AM", reply)
        self.assertEqual(doses(), [("09:00", "taken")])

    def test_yes_keeps_it_and_repeating_does_not_double_it(self):
        say("I took one tablet at 8am")
        self.assertIn("thank you for checking", say("yes"))
        say("I took one tablet at 8am")
        self.assertEqual(len(doses()), 1)

    def test_a_time_later_today_is_not_recorded(self):
        with patch.object(ms, "_now", return_value=int(
                datetime.now().replace(hour=14, minute=0).timestamp())):
            self.assertIn("It is not 6 PM yet", say("I took one tablet at 6 pm"))
        self.assertEqual(doses(), [])

    def test_gemini_reads_wording_the_rules_cannot(self):
        ms._summary_client = FakeExtractor(
            '{"took_medicine": true, "doses": [{"time": "08:30", "tablets": 2}]}')
        reply = say("I had two of my pills at half past eight")
        self.assertIn("2 tablets at 8:30 AM. Is that right?", reply)

    def test_gemini_cannot_add_a_time_nobody_said(self):
        ms._summary_client = FakeExtractor(
            '{"took_medicine": true, "doses": [{"time": "14:00", "tablets": 3}]}')
        self.assertIn("What time", say("I had two of my pills at half past eight"))
        self.assertEqual(doses(), [])

    # ----------------------------------------------------------- reminders

    def test_reminder_is_spoken_once(self):
        from datetime import datetime
        ms.memory.save_schedule_item("medicine", "Metformin", "8pm", dose="500 mg")
        now = datetime.now().replace(hour=20, minute=1, second=0)
        lines = reminder_service.take(now)
        self.assertEqual(len(lines), 1)
        self.assertIn("It's 8 PM. It's time for your medicine: Metformin, 500 mg.", lines[0])
        self.assertEqual(reminder_service.take(now), [])
        self.assertEqual(ms.memory.transcript()[-1][2], lines[0][:300])

    def test_old_reminders_are_skipped(self):
        from datetime import datetime
        ms.memory.save_schedule_item("medicine", "Metformin", "8pm")
        self.assertEqual(reminder_service.take(datetime.now().replace(hour=21, minute=0)), [])

    def test_reminder_mentions_a_dose_already_noted(self):
        from datetime import datetime
        now = datetime.now().replace(hour=20, minute=0, second=0, microsecond=0)
        ms.diary.log("medicine", "taken", kind="medication", ts=int(now.timestamp()) - 900)
        ms.memory.save_schedule_item("medicine", "Metformin", "8pm")
        self.assertIn("you took medicine at 7:45 PM", reminder_service.take(now)[0])

    def test_taken_it_after_a_reminder(self):
        ms.medicine_reminder_given()
        self.assertEqual(say("I've taken it"), "What time and how many tablets did you take?")
        say("just now, one")
        self.assertEqual(len(ms.diary.events_in("medication", "today")), 1)

    # ---------------------------------------------------------- schedule

    def test_medicine_question_reads_the_caregivers_schedule(self):
        ms.memory.save_schedule_item("medicine", "Metformin", "8am, 8pm", dose="500 mg",
                                     instructions="after food")
        reply = say("when do I take my medicine?")
        self.assertIn("Metformin, 500 mg at 8 AM and 8 PM, after food", reply)
        self.assertIn("Your next one is Metformin", reply)
        self.assertTrue(reply.startswith("Your family gave me"))   # database first

    def test_changed_schedule_replaces_the_old_timing(self):
        ms.memory.save_schedule_item("medicine", "Metformin", "8am, 8pm")
        ms.memory.save_schedule_item("medicine", "Metformin", "9am")
        reply = say("what is my medicine schedule")
        self.assertIn("Metformin at 9 AM", reply)
        self.assertNotIn("8 PM", reply)

    def test_schedule_beats_what_was_said_by_voice(self):
        say("remember that I take my medicine three times a day")
        ms.memory.save_schedule_item("medicine", "Metformin", "8am")
        reply = say("what time do I take my pills")
        self.assertIn("Your family gave me this medicine schedule", reply)
        self.assertNotIn("three times", reply)
        self.assertIn("check with them which one is right",
                      say("remember that my medicine is at noon"))

    def test_newer_voice_medicine_note_replaces_older(self):
        say("remember that I take my medicine three times a day")
        say("remember that my medicine is now only twice a day")
        self.assertEqual([n[3] for n in notes_service.all_notes()],
                         ["my medicine is now only twice a day"])
        self.assertIn("twice a day", say("how often do I take my medicine?"))

    def test_todays_schedule(self):
        from datetime import datetime
        ms.memory.save_schedule_item("medicine", "Metformin", "8am, 8pm")
        ms.memory.save_schedule_item("activity", "Walk with Mei", "5pm")
        reply = notes_service.schedule_reply(now=datetime(2026, 12, 11, 12, 0))
        self.assertEqual(reply, "Still to come today: 5 PM, Walk with Mei. 8 PM, Metformin.")
        late = notes_service.schedule_reply(now=datetime(2026, 12, 11, 22, 0))
        self.assertIn("Tomorrow starts with Metformin at 8 AM", late)
        self.assertIsNotNone(notes_service._SCHEDULE_QUESTION.search("what do I have today"))

    def test_gemini_gets_the_schedule_and_reloads_after_a_change(self):
        say("hello")
        ms.memory.save_schedule_item("activity", "Physiotherapy", "3pm", days="Tue")
        say("hello again")                               # caregiver changed it: new chat
        self.assertEqual(len(gs.client.made), 2)
        self.assertIn("Activity: Physiotherapy at 3 PM on Tuesday", gs.client.made[1].system)
        say("and again")                                 # nothing changed: same chat
        self.assertEqual(len(gs.client.made), 2)

    def test_appointments(self):
        from datetime import datetime, timedelta
        now = datetime(2026, 12, 11, 20, 0)
        ms.memory.save_schedule_item("medicine", "Metformin", "8am")
        ms.memory.save_schedule_item("activity", "Eye doctor", "10:30am", date="2026-12-12",
                                     instructions="bring your glasses")
        ms.memory.save_schedule_item("activity", "Physiotherapy", "3pm", date="2026-12-14")
        self.assertEqual(notes_service.tomorrow_reply(now),
                         "Tomorrow: 8 AM, Metformin. 10:30 AM, Eye doctor, bring your glasses.")
        self.assertEqual(notes_service.next_event_reply(now),
                         "Your next appointment is Eye doctor, tomorrow at 10:30 AM, "
                         "bring your glasses.")
        late = datetime(2026, 12, 12, 11, 0)
        self.assertIn("Physiotherapy, Monday 14 December at 3 PM",
                      notes_service.next_event_reply(late))
        for q in ("what do I have tomorrow", "anything on tomorrow?",
                  "when is my next appointment", "do I have any appointments"):
            self.assertIsNotNone(notes_service._TOMORROW_QUESTION.search(q)
                                 or notes_service._NEXT_EVENT_QUESTION.search(q), q)
        self.assertIsNone(notes_service._TOMORROW_QUESTION.search("what's the weather tomorrow"))

    def test_appointment_not_listed_as_daily_medicine(self):
        ms.memory.save_schedule_item("medicine", "Flu jab", "10am", date="2026-12-20")
        self.assertIn("do not have a medicine schedule", say("when do I take my medicine"))

    def test_gemini_is_told_the_date_and_upcoming_events(self):
        from datetime import datetime, timedelta
        soon = (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%d")
        ms.memory.save_schedule_item("activity", "Dentist", "9am", date=soon)
        ms.memory.save_schedule_item("activity", "Old visit", "9am", date="2020-01-01")
        say("hello")
        system = gs.client.made[-1].system
        self.assertIn(f"Today is {datetime.now():%A}", system)
        self.assertIn(f"- {soon}", system)
        self.assertIn("Dentist", system)
        self.assertNotIn("Old visit", system)

    def test_edits_from_another_program_reach_piper(self):
        """The caregiver page runs as its own program. A change it saves while
        PIPER is running (or off) must be picked up on PIPER's next sentence."""
        import subprocess
        say("hello")                                     # PIPER's chat is open
        code = (
            "import sys, os; sys.path.insert(0, os.environ['BACKEND']); "
            "from diary import Diary; from memory import Memory; "
            "Memory.for_diary(Diary()).save_schedule_item('activity', 'Dentist', '9am', "
            "date='2026-12-20')")
        env = dict(os.environ, BACKEND=config.PIPER_BACKEND_DIR)
        subprocess.run([sys.executable, "-c", code], env=env, check=True, cwd=TMP.name)
        say("what's new?")
        self.assertEqual(len(gs.client.made), 2)         # chat restarted with the change
        self.assertIn("Dentist", "".join(i["name"] for i in ms.memory.schedule()))

    def test_no_schedule_means_no_made_up_answer(self):
        self.assertIn("do not have a medicine schedule", say("what time is my medicine"))
        self.assertIsNone(notes_service.schedule_reply())

    def test_repeats_are_counted_for_the_caregiver(self):
        for _ in range(3):
            say("what time is it")
        self.assertEqual(ms.memory.repeats_today()[0][0], 3)


def tearDownModule():
    # Windows can't delete a database file that is still open, so close the
    # SQLite connection(s) before the temp folder is removed.
    for owner in (ms.diary, ms.memory):
        conn = getattr(owner, "_conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
    TMP.cleanup()


if __name__ == "__main__":
    unittest.main(verbosity=1)
