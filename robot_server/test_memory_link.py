"""Checks the link between the voice chat and the SQL memory database.

    python test_memory_link.py

No microphone, no ESP32 and no Gemini key needed: Gemini is replaced by a
fake. Uses a throwaway database, so the real piper_diary.db is not touched.
"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

TMP = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["PIPER_DB"] = str(Path(TMP.name) / "memory_link_test.db")   # backend reads this
os.environ["PIPER_NOTES_DB"] = str(Path(TMP.name) / "notes_test.db")

import config  # noqa: E402  (this robot_server's config)
from chatbot import gemini_service as gs  # noqa: E402
from services import memory_service as ms  # noqa: E402


class FakeChat:
    def __init__(self, system):
        self.system, self.sent = system, []

    def send_message_stream(self, text):
        self.sent.append(text)
        for piece in ("That sounds ", "lovely. Tell me more."):
            yield type("Chunk", (), {"text": piece})()


class FakeClient:
    def __init__(self):
        self.chats = self
        self.made = []

    def create(self, model, config):
        self.made.append(FakeChat(config["system_instruction"]))
        return self.made[-1]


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
        ms.diary._conn.commit()
        gs.chat, gs.client, gs._last_used = None, FakeClient(), 0.0
        self._key = gs.GEMINI_API_KEY
        gs.GEMINI_API_KEY = "test"

    def tearDown(self):
        gs.GEMINI_API_KEY = self._key

    def test_own_config_is_kept(self):
        self.assertIs(sys.modules["config"], config)
        self.assertTrue(hasattr(config, "WHISPER_MODEL"))

    def test_medicine_statement_is_logged_and_answered(self):
        reply = say("I have taken my medicine")
        self.assertIn("noted that you took your medicine", reply)
        self.assertIn("Yes", say("did I take my medicine today?"))
        self.assertEqual(gs.client.made, [])            # Gemini never asked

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
