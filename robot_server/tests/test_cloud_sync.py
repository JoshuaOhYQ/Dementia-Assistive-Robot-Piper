"""Checks the sync between the caregiver website (Firebase) and PIPER's memory.

    python tests\test_cloud_sync.py

No internet or Firebase needed: Firestore is replaced by a fake. Uses a
throwaway database, so the real piper_diary.db is not touched.
"""
import sys as _sys, pathlib as _pl  # run from the robot_server folder's code
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1]))
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

TMP = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["PIPER_DB"] = str(Path(TMP.name) / "cloud_sync_test.db")

from services import cloud_sync, memory_service as ms, notes_service  # noqa: E402


class FakeCloud:
    def __init__(self):
        self.sched, self.note_docs, self.n, self.online = {}, {}, 0, True

    def _check(self):
        if not self.online:
            raise ConnectionError("no internet")

    def schedule(self):
        self._check()
        return [dict(v, id=k) for k, v in self.sched.items()]

    def notes(self):
        self._check()
        return [dict(v, id=k) for k, v in self.note_docs.items()]

    def add_note(self, text, kind, ts):
        self._check()
        self.n += 1
        self.note_docs[f"c{self.n}"] = {"text": text, "kind": kind, "ts": ts, "source": "voice"}
        return f"c{self.n}"

    def delete_note(self, cid):
        self._check()
        self.note_docs.pop(cid, None)

    def watch(self, on_change):
        pass


class Sync(unittest.TestCase):
    def setUp(self):
        self.assertTrue(ms.available())
        ms.memory.clear(conversation=True, notes=True, facts=True, schedule=True)
        ms.diary._conn.execute("DELETE FROM cloud_known")
        ms.diary._conn.commit()
        self.cloud = FakeCloud()
        self.mem = ms.memory

    def sync(self):
        return cloud_sync.sync_once(self.mem, self.cloud)

    def test_schedule_from_the_website_reaches_piper(self):
        when = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
        self.cloud.sched["m1"] = dict(kind="medicine", name="Metformin", dose="500 mg",
                                      times=["08:00", "20:00"], days="daily", date=None,
                                      instructions="after food", updated=when)
        self.cloud.sched["a1"] = dict(kind="activity", name="Eye doctor", times=["10:30"],
                                      days="once", date="2026-12-14", updated=when)
        self.assertTrue(self.sync()["schedule"])
        self.assertIn("Metformin, 500 mg at 8 AM and 8 PM, after food",
                      notes_service.medicine_reply(now=datetime(2026, 12, 11, 9)))
        self.assertIn("Eye doctor", notes_service.next_event_reply(now=datetime(2026, 12, 11, 9)))
        self.assertFalse(self.sync()["schedule"])           # nothing new: no reload

    def test_changed_and_deleted_on_the_website(self):
        self.cloud.sched["m1"] = dict(kind="medicine", name="Metformin", times=["08:00"], updated=1)
        self.sync()
        self.cloud.sched["m1"] = dict(kind="medicine", name="Metformin", times=["09:00"], updated=2)
        self.sync()
        self.assertEqual(self.mem.schedule()[0]["times"], ["09:00"])
        del self.cloud.sched["m1"]
        self.sync()
        self.assertEqual(self.mem.schedule(), [])

    def test_note_said_to_piper_goes_to_the_website(self):
        notes_service.add("remember my daughter is Mei")
        self.assertEqual(self.sync()["pushed"], 1)
        self.assertEqual([n["text"] for n in self.cloud.note_docs.values()],
                         ["remember my daughter is Mei"])
        self.assertEqual(self.sync()["pushed"], 0)          # not uploaded twice

    def test_note_typed_on_the_website_reaches_piper(self):
        self.cloud.note_docs["w1"] = {"text": "Mei visits on Sundays", "kind": "note", "ts": 1796990000}
        self.assertEqual(self.sync()["pulled"], 1)
        self.assertEqual([n[3] for n in self.mem.notes()], ["Mei visits on Sundays"])

    def test_deleting_on_either_side(self):
        self.cloud.note_docs["w1"] = {"text": "I like tea", "kind": "note", "ts": 1}
        self.sync()
        del self.cloud.note_docs["w1"]                      # deleted on the website
        self.assertEqual(self.sync()["deleted_here"], 1)
        self.assertEqual(self.mem.notes(), [])
        self.cloud.note_docs["w2"] = {"text": "I like coffee", "kind": "note", "ts": 1}
        self.sync()
        self.mem.delete_note(self.mem.notes()[0][0])        # deleted on the robot
        self.assertEqual(self.sync()["deleted_there"], 1)
        self.assertEqual(self.cloud.note_docs, {})

    def test_newer_note_replaces_older_everywhere(self):
        notes_service.add("I have two pets, one fish, one dog")
        self.sync()
        notes_service.add("I have three pets now, two cats and a dog")
        self.sync()
        self.assertEqual([n["text"] for n in self.cloud.note_docs.values()],
                         ["I have three pets now, two cats and a dog"])

    def test_offline_keeps_the_last_copy_and_catches_up(self):
        self.cloud.sched["m1"] = dict(kind="medicine", name="Metformin", times=["08:00"], updated=1)
        self.sync()
        self.cloud.online = False
        notes_service.add("remember the key is under the mat")
        with self.assertRaises(ConnectionError):
            self.sync()
        self.assertEqual(len(self.mem.schedule()), 1)       # PIPER still has the schedule
        self.cloud.sched["m1"] = dict(kind="medicine", name="Metformin", times=["09:00"], updated=2)
        self.cloud.online = True
        self.sync()
        self.assertEqual(self.mem.schedule()[0]["times"], ["09:00"])
        self.assertIn("remember the key is under the mat", [n["text"] for n in self.cloud.note_docs.values()])

    def test_no_key_file_means_off(self):
        self.assertTrue(cloud_sync.start(self.mem).startswith("off"))


def tearDownModule():
    conn = getattr(ms.diary, "_conn", None)
    if conn is not None:
        conn.close()
    TMP.cleanup()


if __name__ == "__main__":
    unittest.main(verbosity=1)
