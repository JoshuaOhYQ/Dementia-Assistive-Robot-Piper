"""Keeps PIPER's memory (piper_diary.db) in step with the caregiver website
on Firebase.

    Firestore "schedule"  -> copied into the schedule table (the website is
                             where the family edits it; PIPER only reads it)
    Firestore "notes"    <-> the notes table, both ways: notes typed on the
                             website reach PIPER, "remember that ..." said to
                             PIPER appears on the website, and deleting on
                             either side deletes on the other.

Conversation and the medicine diary stay on the laptop only.

When PIPER starts it syncs first (up to SYNC_TIMEOUT seconds), so anything
the family changed while PIPER or the laptop was off is there before it says
a word. While it runs, Firestore tells it about each change within seconds.
Without internet PIPER keeps working from its last copy and catches up when
the connection is back.

Needs firebase-admin and the service-account key file (see FIREBASE_KEY in
config.py). Without them this does nothing and PIPER works as before.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime
from pathlib import Path

from config import FIREBASE_KEY

SYNC_TIMEOUT = 10        # seconds to wait for the cloud at start-up
EVERY = 60               # full check this often, besides the live updates

_wake = threading.Event()
_started = False
status = "off"           # shown at start-up and on the caregiver page


def _epoch(value) -> int:
    if value is None:
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, datetime):
        return int(value.timestamp())
    return 0


class Firestore:
    """The few Firestore calls the sync needs (replaced by a fake in tests)."""

    def __init__(self, key_path: str | Path):
        import firebase_admin
        from firebase_admin import credentials, firestore

        app = firebase_admin._apps.get("[DEFAULT]") or firebase_admin.initialize_app(
            credentials.Certificate(str(key_path)))
        self._db = firestore.client(app)
        self._server_time = firestore.SERVER_TIMESTAMP

    def schedule(self) -> list[dict]:
        return [dict(d.to_dict(), id=d.id) for d in
                self._db.collection("schedule").stream(timeout=SYNC_TIMEOUT)]

    def notes(self) -> list[dict]:
        return [dict(d.to_dict(), id=d.id) for d in
                self._db.collection("notes").stream(timeout=SYNC_TIMEOUT)]

    def add_note(self, text: str, kind: str, ts: int) -> str:
        _, ref = self._db.collection("notes").add(
            {"text": text, "kind": kind, "ts": ts, "source": "voice",
             "created": self._server_time}, timeout=SYNC_TIMEOUT)
        return ref.id

    def delete_note(self, cloud_id: str) -> None:
        self._db.collection("notes").document(cloud_id).delete(timeout=SYNC_TIMEOUT)

    def watch(self, on_change) -> None:
        for name in ("schedule", "notes"):
            self._db.collection(name).on_snapshot(lambda *_: on_change())


def sync_once(memory, cloud) -> dict:
    """One full sync. Returns what changed, for the log."""
    done = {"schedule": False, "pushed": 0, "pulled": 0, "deleted_here": 0, "deleted_there": 0}

    items = [dict(i, updated=_epoch(i.get("updated"))) for i in cloud.schedule()]
    done["schedule"] = memory.replace_schedule_from_cloud(items)

    remote = {n["id"]: n for n in cloud.notes()}
    known = memory.known_cloud_ids()
    local = memory.notes_for_sync()
    here = {n[4] for n in local if n[4]}

    for cid in known - here:                   # deleted (or replaced) on the robot
        if cid in remote:
            cloud.delete_note(cid)
            remote.pop(cid)
            done["deleted_there"] += 1
        memory.forget_cloud_id(cid)
    for cid in (known & here) - set(remote):   # deleted on the website
        memory.delete_note_by_cloud_id(cid)
        done["deleted_here"] += 1
    for note_id, ts, kind, text, cid in local: # said to PIPER, not uploaded yet
        if not cid:
            memory.set_note_cloud_id(note_id, cloud.add_note(text, kind, ts))
            done["pushed"] += 1
    known = memory.known_cloud_ids()
    for cid, n in remote.items():              # typed on the website
        if cid not in known:
            memory.add_note_from_cloud(cid, n.get("text", ""), n.get("kind", "note"),
                                       _epoch(n.get("ts")) or int(time.time()))
            done["pulled"] += 1
    return done


def poke() -> None:
    """Something changed on the robot (a new note): sync soon."""
    _wake.set()


def start(memory, cloud=None) -> str:
    """Sync now (waiting up to SYNC_TIMEOUT s), then keep syncing in the
    background. Returns a line for PIPER's start-up output."""
    global _started, status
    if _started:
        return status
    if cloud is None:
        key = Path(FIREBASE_KEY)
        if not key.is_file():
            status = f"off (no key file at {key})"
            return status
        try:
            cloud = Firestore(key)
        except Exception as e:                  # noqa: BLE001 (missing package, bad key)
            status = f"off ({e})"
            return status
    _started = True

    first = threading.Event()

    def loop():
        global status
        watching = False
        while True:
            try:
                changed = sync_once(memory, cloud)
                status = f"on, last sync {datetime.now():%H:%M:%S}"
                if any(changed.values()):
                    print(f"[cloud] synced: {changed}", flush=True)
                if not watching:
                    cloud.watch(poke)
                    watching = True
            except Exception as e:              # noqa: BLE001 (offline: try again later)
                status = f"offline since {datetime.now():%H:%M} ({type(e).__name__}), using last copy"
                print(f"[cloud] {status}", flush=True)
            first.set()
            _wake.wait(EVERY)
            _wake.clear()
            time.sleep(1)                       # let a burst of edits arrive together

    threading.Thread(target=loop, daemon=True, name="cloud-sync").start()
    first.wait(SYNC_TIMEOUT)
    return status
