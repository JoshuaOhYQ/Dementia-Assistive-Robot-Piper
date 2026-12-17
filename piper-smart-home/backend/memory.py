"""PIPER backend — conversational memory (SQLite, same file as the diary).

The diary (diary.py) records what HAPPENED in the house. This file records what
was SAID, so PIPER can follow a conversation instead of treating every sentence
as the first one.

  Table 1  conversation   one row per thing said, by the person or by PIPER
  Table 2  facts          things a caregiver has told PIPER about the person
                          ("daughter" -> "Mei, visits on Sundays")
  Table 3  notes          things the person asked PIPER to remember, by voice
                          ("remember that I have two pets"). Written by
                          robot_server/services/notes_service.py. A newer note
                          on the same subject REPLACES the older one, and a
                          newer medicine note replaces all older medicine notes.
  Table 4  schedule       the person's schedule, set by a caregiver on the
                          caregiver page: medicines (name, dose, times, days,
                          instructions) and activities. An item either repeats
                          (every day / chosen weekdays) or happens on ONE date
                          (an appointment: date = "2026-12-14"). Saving a
                          repeating item with the same name, or an event with
                          the same name on the same date, replaces the old one,
                          so a changed schedule never leaves the old timing.

What goes into the Gemini prompt (context()):

  * the last few turns of THIS conversation, so "and the fan too" or "what about
    yesterday?" make sense. A conversation ends after 10 minutes of silence;
    the next sentence starts a fresh one.
  * the caregiver facts, so PIPER can say "Mei usually visits on Sundays".
  * how many times today the person has asked the same thing, so PIPER answers
    the sixth time as patiently as the first and never says "you already asked".

Safety choices (the same ideas as the diary):

  * The conversation is NOT a record of facts. "Did I take my medicine?" is
    always answered from the diary, never from what was said earlier; the prompt
    says so, and pipeline.py's keyword safety net still applies.
  * Nothing the person says becomes a fact by itself. People with dementia may
    say things that are not true; only a caregiver adds facts (memory_admin.py).
  * Conversation is kept for good by default (MEMORY_KEEP_DAYS = 0). Set a
    number of days in config.py to delete older lines for privacy. The diary
    keeps its own rows either way.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from datetime import datetime, timedelta

import config

SESSION_GAP_S = int(getattr(config, "MEMORY_SESSION_GAP_S", 600))   # 10 min quiet = new conversation
CONTEXT_TURNS = int(getattr(config, "MEMORY_CONTEXT_TURNS", 6))     # person + PIPER lines in the prompt
KEEP_DAYS = int(getattr(config, "MEMORY_KEEP_DAYS", 0))          # 0 = keep for good
MAX_TEXT = 300

# Entry points whose sentences are test inputs, not a real conversation.
# Kept out of memory so one test case can't change the answer to the next.
NOT_REMEMBERED = {"eval", "accuracy"}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversation (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    ts       INTEGER NOT NULL,
    session  INTEGER NOT NULL,           -- ts of the first line of that conversation
    speaker  TEXT    NOT NULL,           -- 'person' or 'piper'
    text     TEXT    NOT NULL,
    norm     TEXT,                       -- person lines only: lowercased, for repeat counting
    route    TEXT,                       -- piper lines only: command | query | chat
    detail   TEXT                        -- piper lines only: JSON (commands, query, refusals)
);
CREATE INDEX IF NOT EXISTS idx_conv_ts      ON conversation(ts);
CREATE INDEX IF NOT EXISTS idx_conv_session ON conversation(session);
CREATE INDEX IF NOT EXISTS idx_conv_norm    ON conversation(norm, ts);

CREATE TABLE IF NOT EXISTS notes (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    ts       INTEGER NOT NULL,           -- last time it was said
    kind     TEXT    NOT NULL,           -- 'medicine' or 'note'
    text     TEXT    NOT NULL,
    norm     TEXT    NOT NULL UNIQUE     -- lowercased: saying it again only updates ts
);

CREATE TABLE IF NOT EXISTS schedule (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    kind         TEXT    NOT NULL,       -- 'medicine' or 'activity'
    name         TEXT    NOT NULL,       -- "Metformin", "Morning walk"
    dose         TEXT    NOT NULL DEFAULT '',   -- "500 mg, 1 tablet"
    times        TEXT    NOT NULL,       -- "08:00,20:00" (24-hour)
    days         TEXT    NOT NULL DEFAULT 'daily',  -- 'daily' or "Mon,Wed,Fri"
    instructions TEXT    NOT NULL DEFAULT '',   -- "after food"
    updated      INTEGER NOT NULL,
    norm         TEXT    NOT NULL UNIQUE, -- kind + lowercased name (+ date for one-off events)
    date         TEXT                     -- 'YYYY-MM-DD' for a one-off event, NULL if it repeats
);

CREATE TABLE IF NOT EXISTS facts (
    key      TEXT PRIMARY KEY,           -- short label: "daughter", "doctor", "breakfast"
    value    TEXT NOT NULL,
    set_by   TEXT NOT NULL DEFAULT 'caregiver',
    updated  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS summary (
    id            INTEGER PRIMARY KEY CHECK (id = 1),
    covered_until INTEGER NOT NULL DEFAULT 0,  -- ts of the newest line folded in
    text          TEXT    NOT NULL DEFAULT ''
);
"""

DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_TIME = re.compile(r"^\s*(\d{1,2})(?:[:.]?(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?\s*$", re.I)
_STOP = set("""a an the and or but of to in on at for with my our your his her their its
i me we you he she they it is are was were be been am have has had do does did
that this these those there here now then just so very really also too not no
one two three four five six seven eight nine ten many some any all every times
time day days today yesterday tomorrow morning afternoon evening night""".split())


def parse_time(text: str) -> str:
    """'8', '8am', '8:30 pm', '2030' -> 'HH:MM'. Raises ValueError if unclear."""
    m = _TIME.match(text or "")
    if not m:
        raise ValueError(f"not a time: {text!r}")
    hour, minute, half = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").lower()
    if half.startswith("p") and hour < 12:
        hour += 12
    if half.startswith("a") and hour == 12:
        hour = 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59) or (half and hour > 23):
        raise ValueError(f"not a time: {text!r}")
    return f"{hour:02d}:{minute:02d}"


def spoken_time(hhmm: str) -> str:
    """'08:00' -> '8 AM', '20:30' -> '8:30 PM' (how PIPER says it)."""
    hour, minute = map(int, hhmm.split(":"))
    suffix = "AM" if hour < 12 else "PM"
    hour = hour % 12 or 12
    return f"{hour}:{minute:02d} {suffix}" if minute else f"{hour} {suffix}"


def subject_words(text: str) -> set:
    """Content words of a note, used to spot a newer note on the same subject.
    'I have two pets, one fish, one dog' -> {'pet', 'fish', 'dog'}"""
    words = re.findall(r"[a-z]+", (text or "").lower())
    return {w[:-1] if w.endswith("s") and len(w) > 3 else w
            for w in words if w not in _STOP and len(w) > 2}


_FILLER = re.compile(r"\b(piper|please|hey|hi|um+|uh+|ah+|lah|leh|ya|okay|ok)\b")


def normalise(text: str) -> str:
    """'Piper, did I take my MEDICINE today??' -> 'did i take my medicine today'."""
    t = re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower())
    t = _FILLER.sub(" ", t)
    return re.sub(r"\s+", " ", t).strip()


class Memory:
    """Conversation memory. Use for_diary(diary) so it shares the diary's
    database connection and lock: one file, no 'database is locked' errors
    when MQTT, rules and Flask threads write at the same moment."""

    def __init__(self, conn: sqlite3.Connection, lock: threading.Lock):
        self._conn, self._lock = conn, lock
        with self._lock:
            self._conn.executescript(_SCHEMA)
            columns = {r[1] for r in self._conn.execute("PRAGMA table_info(schedule)")}
            if "date" not in columns:              # database made before one-off events existed
                self._conn.execute("ALTER TABLE schedule ADD COLUMN date TEXT")
            if "cloud_id" not in columns:          # Firebase copy of this item (cloud_sync.py)
                self._conn.execute("ALTER TABLE schedule ADD COLUMN cloud_id TEXT")
            if "cloud_id" not in {r[1] for r in self._conn.execute("PRAGMA table_info(notes)")}:
                self._conn.execute("ALTER TABLE notes ADD COLUMN cloud_id TEXT")
            self._conn.execute("CREATE TABLE IF NOT EXISTS cloud_known (cloud_id TEXT PRIMARY KEY)")
            self._conn.commit()

    @classmethod
    def for_diary(cls, diary) -> "Memory":
        mem = getattr(diary, "_memory", None)
        if mem is None:
            mem = cls(diary._conn, diary._lock)
            diary._memory = mem
        return mem

    # ---------------------------------------------------------------- writing

    def record(self, person_text: str, result: dict, now: int | None = None) -> None:
        """Store one exchange: what the person said and what PIPER answered."""
        now = int(time.time()) if now is None else int(now)
        heard = (person_text or "").strip()[:MAX_TEXT]
        said = str(result.get("speech", "")).strip()[:MAX_TEXT]
        if not heard:
            return
        route = "command" if result.get("accepted") else "query" if result.get("query") else "chat"
        detail = {k: result[k] for k in ("accepted", "rejected", "query") if result.get(k)}
        with self._lock:
            session = self._session_for(now)
            self._conn.execute(
                "INSERT INTO conversation (ts, session, speaker, text, norm) VALUES (?,?,?,?,?)",
                (now, session, "person", heard, normalise(heard)))
            self._conn.execute(
                "INSERT INTO conversation (ts, session, speaker, text, route, detail) "
                "VALUES (?,?,?,?,?,?)",
                (now, session, "piper", said, route, json.dumps(detail) if detail else None))
            self._conn.commit()

    def record_piper(self, said: str, now: int | None = None) -> None:
        """Store something PIPER said without being asked (a reminder)."""
        now = int(time.time()) if now is None else int(now)
        with self._lock:
            self._conn.execute(
                "INSERT INTO conversation (ts, session, speaker, text, route) VALUES (?,?,?,?,?)",
                (now, self._session_for(now), "piper", said.strip()[:MAX_TEXT], "chat"))
            self._conn.commit()

    def _session_for(self, now: int) -> int:
        row = self._conn.execute(
            "SELECT ts, session FROM conversation ORDER BY ts DESC, id DESC LIMIT 1").fetchone()
        if row and 0 <= now - row[0] <= SESSION_GAP_S:
            return row[1]
        return now

    # ---------------------------------------------------------------- reading

    def recent(self, now: int | None = None, turns: int = CONTEXT_TURNS) -> list[tuple]:
        """Last lines of the CURRENT conversation, oldest first: (ts, speaker, text).
        Empty if nothing was said in the last SESSION_GAP_S seconds."""
        now = int(time.time()) if now is None else int(now)
        with self._lock:
            last = self._conn.execute(
                "SELECT ts, session FROM conversation ORDER BY ts DESC, id DESC LIMIT 1").fetchone()
            if not last or now - last[0] > SESSION_GAP_S:
                return []
            rows = self._conn.execute(
                "SELECT ts, speaker, text FROM conversation WHERE session = ? "
                "ORDER BY ts DESC, id DESC LIMIT ?", (last[1], turns)).fetchall()
        return list(reversed(rows))

    def times_asked_today(self, text: str, now: int | None = None) -> int:
        """How many times today the person has already said this (same words)."""
        norm = normalise(text)
        if not norm:
            return 0
        now = datetime.fromtimestamp(int(time.time()) if now is None else int(now))
        midnight = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        with self._lock:
            return self._conn.execute(
                "SELECT COUNT(*) FROM conversation WHERE speaker='person' AND norm=? AND ts>=?",
                (norm, midnight)).fetchone()[0]

    def repeats_today(self, min_times: int = 2, now: int | None = None) -> list[tuple]:
        """[(times, latest wording)] for things said at least min_times today. For the caregiver."""
        now = datetime.fromtimestamp(int(time.time()) if now is None else int(now))
        midnight = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        with self._lock:
            return self._conn.execute(
                "SELECT COUNT(*) AS n, MAX(text) FROM conversation "
                "WHERE speaker='person' AND ts>=? AND norm<>'' GROUP BY norm "
                "HAVING n >= ? ORDER BY n DESC", (midnight, min_times)).fetchall()

    def transcript(self, day: str | None = None) -> list[tuple]:
        """Whole day, oldest first: (ts, speaker, text, route). day = 'YYYY-MM-DD', default today."""
        d = datetime.strptime(day, "%Y-%m-%d") if day else datetime.now()
        start = int(d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        end = int((datetime.fromtimestamp(start) + timedelta(days=1)).timestamp())
        with self._lock:
            return self._conn.execute(
                "SELECT ts, speaker, text, route FROM conversation WHERE ts>=? AND ts<? "
                "ORDER BY ts, id", (start, end)).fetchall()

    def history(self, max_chars: int = 12000, since: int = 0) -> list[tuple]:
        """As much saved conversation after `since` as fits in max_chars,
        newest kept, returned oldest first: (ts, session, speaker, text).
        This is what lets a new chat (after a restart, a long quiet or any
        reset) carry on with what was said before. `since` is normally the
        summary's covered_until (see summary()/set_summary()), so lines
        already folded into the running summary aren't sent twice."""
        out, used = [], 0
        with self._lock:
            rows = self._conn.execute(
                "SELECT ts, session, speaker, text FROM conversation "
                "WHERE ts >= ? ORDER BY id DESC", (since,))
            for row in rows:
                used += len(row[3]) + 20
                if used > max_chars:
                    break
                out.append(row)
        return list(reversed(out))

    def current_session(self, now: int | None = None) -> int | None:
        """Session id of the conversation going on now, or None after a long quiet."""
        now = int(time.time()) if now is None else int(now)
        with self._lock:
            row = self._conn.execute(
                "SELECT ts, session FROM conversation ORDER BY ts DESC, id DESC LIMIT 1").fetchone()
        return row[1] if row and now - row[0] <= SESSION_GAP_S else None

    # ------------------------------------------------------------------ notes

    def add_note(self, text: str, kind: str = "note", ts: int | None = None) -> str:
        """Save something the person asked PIPER to remember.

        Newer information wins: a medicine note replaces every older medicine
        note, and any other note replaces older notes on the same subject
        (most of their content words are the same: "I have two pets" is
        replaced by "I have three pets now"). Saying the exact same thing again
        only updates its time."""
        return self.add_note_replacing(text, kind, ts)[0]

    def add_note_replacing(self, text: str, kind: str = "note",
                           ts: int | None = None) -> tuple[str, list[str]]:
        """add_note(), also returning the texts of the notes it replaced."""
        text = re.sub(r"\s+", " ", text or "").strip(" ,.?!:;")[:MAX_TEXT]
        if not text:
            raise ValueError("a note needs some text")
        norm = re.sub(r"[^a-z0-9]+", " ", text.lower()).strip() or text
        ts = int(time.time()) if ts is None else int(ts)
        new_words = subject_words(text)
        replaced = []
        with self._lock:
            for note_id, old_ts, old_kind, old_text, old_norm in self._conn.execute(
                    "SELECT id, ts, kind, text, norm FROM notes").fetchall():
                if old_norm == norm or old_ts > ts:
                    continue                      # same note, or a newer one: keep
                old_words = subject_words(old_text)
                shared = len(new_words & old_words)
                same_subject = (kind == "medicine" and old_kind == "medicine") or (
                    shared and shared > 0.5 * min(len(new_words), len(old_words)))
                if same_subject:
                    self._conn.execute("DELETE FROM notes WHERE id=?", (note_id,))
                    replaced.append(old_text)
            self._conn.execute(
                "INSERT INTO notes (ts, kind, text, norm) VALUES (?,?,?,?) "
                "ON CONFLICT(norm) DO UPDATE SET ts=excluded.ts",
                (ts, kind, text, norm))
            self._conn.commit()
        return text, replaced

    def notes(self) -> list[tuple]:
        """[(id, ts, kind, text)], oldest first."""
        with self._lock:
            return self._conn.execute(
                "SELECT id, ts, kind, text FROM notes ORDER BY ts, id").fetchall()

    def delete_note(self, note_id: int) -> bool:
        with self._lock:
            n = self._conn.execute("DELETE FROM notes WHERE id=?", (note_id,)).rowcount
            self._conn.commit()
        return n > 0

    # --------------------------------------------------------------- schedule

    def save_schedule_item(self, kind: str, name: str, times, dose: str = "",
                           days="daily", instructions: str = "",
                           item_id: int | None = None, date: str | None = None) -> int:
        """Add or change one schedule item and return its id.

        times: "8am, 8pm" or ["08:00", "20:00"].  days: "daily" or ["Mon", "Thu"].
        date:  "2026-12-14" makes it a one-off event on that date (days ignored).
        Saving a repeating item with the same name, or an event with the same
        name on the same date (or editing either by id), REPLACES the old one."""
        kind = "medicine" if kind == "medicine" else "activity"
        name = re.sub(r"\s+", " ", name or "").strip()[:80]
        if not name:
            raise ValueError("please give a name")
        if isinstance(times, str):
            times = [t for t in re.split(r"[,;/]|\band\b", times) if t.strip()]
        times = sorted({parse_time(t) for t in times})
        if not times:
            raise ValueError("please give at least one time")
        date = (date or "").strip() or None
        if date:
            try:
                date = datetime.strptime(date, "%Y-%m-%d").strftime("%Y-%m-%d")
            except ValueError:
                raise ValueError(f"not a date: {date}") from None
            days_text = "once"
        else:
            if isinstance(days, str):
                days = [d for d in re.split(r"[,\s]+", days) if d]
            days = [d[:3].title() for d in days]
            if not days or "Dai" in days or set(days) >= set(DAYS):
                days_text = "daily"
            else:
                bad = [d for d in days if d not in DAYS]
                if bad:
                    raise ValueError(f"unknown day: {bad[0]}")
                days_text = ",".join(d for d in DAYS if d in days)
        norm = f"{kind}:{name.lower()}" + (f"@{date}" if date else "")
        row = (kind, name, dose.strip()[:80], ",".join(times), days_text,
               instructions.strip()[:120], int(time.time()), norm, date)
        with self._lock:
            if item_id is not None:
                clash = self._conn.execute(
                    "SELECT id FROM schedule WHERE norm=? AND id<>?", (norm, item_id)).fetchone()
                if clash:                          # renamed onto another item: that one goes
                    self._conn.execute("DELETE FROM schedule WHERE id=?", (clash[0],))
                n = self._conn.execute(
                    "UPDATE schedule SET kind=?, name=?, dose=?, times=?, days=?, "
                    "instructions=?, updated=?, norm=?, date=? WHERE id=?", row + (item_id,)).rowcount
                if not n:
                    raise ValueError("that schedule item no longer exists")
                new_id = item_id
            else:
                self._conn.execute(
                    "INSERT INTO schedule (kind, name, dose, times, days, instructions, "
                    "updated, norm, date) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(norm) DO UPDATE "
                    "SET dose=excluded.dose, times=excluded.times, days=excluded.days, "
                    "instructions=excluded.instructions, updated=excluded.updated, "
                    "name=excluded.name, date=excluded.date", row)
                new_id = self._conn.execute(
                    "SELECT id FROM schedule WHERE norm=?", (norm,)).fetchone()[0]
            self._conn.commit()
        return new_id

    def delete_schedule_item(self, item_id: int) -> bool:
        with self._lock:
            n = self._conn.execute("DELETE FROM schedule WHERE id=?", (item_id,)).rowcount
            self._conn.commit()
        return n > 0

    def schedule(self, kind: str | None = None) -> list[dict]:
        """All schedule items: repeating ones (medicines first, by first time of
        day), then one-off events by date and time."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, kind, name, dose, times, days, instructions, updated, date "
                "FROM schedule").fetchall()
        items = [dict(id=r[0], kind=r[1], name=r[2], dose=r[3], times=r[4].split(","),
                      days=r[5], instructions=r[6], updated=r[7], date=r[8]) for r in rows]
        if kind:
            items = [i for i in items if i["kind"] == kind]
        return sorted(items, key=lambda i: (bool(i["date"]), i["date"] or "",
                                            i["kind"] != "medicine", i["times"][0], i["name"]))

    def repeating(self, kind: str | None = None) -> list[dict]:
        return [i for i in self.schedule(kind) if not i["date"]]

    def events(self, start: str, end: str, kind: str | None = None) -> list[dict]:
        """One-off events from start to end ('YYYY-MM-DD', both included)."""
        return [i for i in self.schedule(kind) if i["date"] and start <= i["date"] <= end]

    def doses_on(self, day, kind: str | None = None) -> list[tuple]:
        """[(HH:MM, item)] for one day, repeating items and that day's events,
        in time order."""
        short, iso = DAYS[day.weekday()], day.strftime("%Y-%m-%d")
        out = [(t, i) for i in self.schedule(kind)
               if (i["date"] == iso if i["date"] else
                   i["days"] == "daily" or short in i["days"].split(","))
               for t in i["times"]]
        return sorted(out, key=lambda x: (x[0], x[1]["name"]))

    # ------------------------------------------------------------ cloud copy
    # The caregiver website (Firebase) is where the family edits the schedule
    # and notes. robot_server/services/cloud_sync.py keeps this file in step:
    # the schedule is a mirror of the cloud; notes go both ways.

    def replace_schedule_from_cloud(self, items: list[dict]) -> bool:
        """Make the schedule table an exact copy of the cloud's. Each item:
        id, kind, name, dose, times (list of HH:MM), days, date, instructions,
        updated (epoch seconds). Returns True if anything changed."""
        rows = sorted((str(i["id"]), "medicine" if i.get("kind") == "medicine" else "activity",
                       str(i.get("name", ""))[:80], str(i.get("dose", ""))[:80],
                       ",".join(sorted(parse_time(t) for t in i.get("times", []))),
                       "once" if i.get("date") else (i.get("days") or "daily"),
                       str(i.get("instructions", ""))[:120], int(i.get("updated") or 0),
                       i.get("date") or None) for i in items if i.get("name") and i.get("times"))
        with self._lock:
            now = sorted(self._conn.execute(
                "SELECT cloud_id, kind, name, dose, times, days, instructions, updated, date "
                "FROM schedule WHERE cloud_id IS NOT NULL").fetchall())
            local_only = self._conn.execute(
                "SELECT COUNT(*) FROM schedule WHERE cloud_id IS NULL").fetchone()[0]
            if now == rows and not local_only:
                return False
            self._conn.execute("DELETE FROM schedule")
            self._conn.executemany(
                "INSERT INTO schedule (cloud_id, kind, name, dose, times, days, instructions, "
                "updated, date, norm) VALUES (?,?,?,?,?,?,?,?,?,?)",
                [r + ("cloud:" + r[0],) for r in rows])
            self._conn.commit()
        return True

    def notes_for_sync(self) -> list[tuple]:
        """[(id, ts, kind, text, cloud_id)] for every local note."""
        with self._lock:
            return self._conn.execute(
                "SELECT id, ts, kind, text, cloud_id FROM notes ORDER BY ts, id").fetchall()

    def set_note_cloud_id(self, note_id: int, cloud_id: str) -> None:
        with self._lock:
            self._conn.execute("UPDATE notes SET cloud_id=? WHERE id=?", (cloud_id, note_id))
            self._conn.execute("INSERT OR IGNORE INTO cloud_known VALUES (?)", (cloud_id,))
            self._conn.commit()

    def add_note_from_cloud(self, cloud_id: str, text: str, kind: str, ts: int) -> None:
        """A note written on the website. No replacing here: the website
        already applied the newer-replaces-older rule."""
        text = re.sub(r"\s+", " ", text or "").strip()[:MAX_TEXT]
        if not text:
            return
        norm = re.sub(r"[^a-z0-9]+", " ", text.lower()).strip() or text
        with self._lock:
            self._conn.execute(
                "INSERT INTO notes (ts, kind, text, norm, cloud_id) VALUES (?,?,?,?,?) "
                "ON CONFLICT(norm) DO UPDATE SET cloud_id=excluded.cloud_id, ts=excluded.ts",
                (int(ts), "medicine" if kind == "medicine" else "note", text, norm, cloud_id))
            self._conn.execute("INSERT OR IGNORE INTO cloud_known VALUES (?)", (cloud_id,))
            self._conn.commit()

    def delete_note_by_cloud_id(self, cloud_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM notes WHERE cloud_id=?", (cloud_id,))
            self._conn.execute("DELETE FROM cloud_known WHERE cloud_id=?", (cloud_id,))
            self._conn.commit()

    def known_cloud_ids(self) -> set:
        with self._lock:
            return {r[0] for r in self._conn.execute("SELECT cloud_id FROM cloud_known")}

    def forget_cloud_id(self, cloud_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM cloud_known WHERE cloud_id=?", (cloud_id,))
            self._conn.commit()

    # ------------------------------------------------------------ start fresh

    def clear(self, conversation: bool = True, notes: bool = True,
              facts: bool = False, schedule: bool = False) -> dict:
        """Delete what PIPER remembers. The diary (events) is not touched."""
        done = {}
        with self._lock:
            for table, wanted in (("conversation", conversation), ("notes", notes),
                                  ("facts", facts), ("schedule", schedule)):
                if wanted:
                    done[table] = self._conn.execute(f"DELETE FROM {table}").rowcount
            self._conn.commit()
        return done

    def stamp(self) -> tuple:
        """Changes whenever the notes, facts or schedule change. PIPER compares
        it to restart Gemini's chat so it sees what the caregiver just saved."""
        with self._lock:
            return tuple(self._conn.execute(
                f"SELECT COUNT(*), COALESCE(MAX({col}), 0) FROM {table}").fetchone()
                for table, col in (("notes", "ts"), ("facts", "updated"),
                                   ("schedule", "updated")))

    # ------------------------------------------------------------------ facts

    def set_fact(self, key: str, value: str, set_by: str = "caregiver") -> None:
        key = normalise(key).replace(" ", "_")[:40]
        if not key or not value.strip():
            raise ValueError("a fact needs a key and a value")
        with self._lock:
            self._conn.execute(
                "INSERT INTO facts (key, value, set_by, updated) VALUES (?,?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, set_by=excluded.set_by, "
                "updated=excluded.updated", (key, value.strip()[:200], set_by, int(time.time())))
            self._conn.commit()

    def forget_fact(self, key: str) -> bool:
        with self._lock:
            n = self._conn.execute("DELETE FROM facts WHERE key=?",
                                   (normalise(key).replace(" ", "_"),)).rowcount
            self._conn.commit()
        return n > 0

    def facts(self) -> list[tuple]:
        with self._lock:
            return self._conn.execute("SELECT key, value FROM facts ORDER BY key").fetchall()

    # --------------------------------------------------------------- summary

    def summary(self) -> tuple[int, str]:
        """(covered_until, text): the running summary of older conversation,
        and the ts of the newest line already folded into it. (0, "") if
        nothing has been summarized yet."""
        with self._lock:
            row = self._conn.execute(
                "SELECT covered_until, text FROM summary WHERE id=1").fetchone()
        return row if row else (0, "")

    def set_summary(self, covered_until: int, text: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO summary (id, covered_until, text) VALUES (1, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET covered_until=excluded.covered_until, "
                "text=excluded.text", (int(covered_until), text.strip()[:4000]))
            self._conn.commit()

    # -------------------------------------------------------------- retention

    def forget_older_than(self, days: int = KEEP_DAYS, now: int | None = None) -> int:
        """Delete conversation lines older than `days` (0 = keep everything).
        Returns how many were removed."""
        if days <= 0:
            return 0
        now = int(time.time()) if now is None else int(now)
        with self._lock:
            n = self._conn.execute("DELETE FROM conversation WHERE ts < ?",
                                   (now - days * 86400,)).rowcount
            self._conn.commit()
        return n

    # ------------------------------------------------------- prompt fragment

    def context(self, text: str, now: int | None = None) -> list[str]:
        """Lines for the Gemini prompt (command_bridge.build_system_prompt)."""
        lines = []
        for key, value in self.facts():
            lines.append(f"FACT  {key.replace('_', ' ')}: {value}")
        for ts, speaker, said in self.recent(now):
            who = "Person" if speaker == "person" else "PIPER"
            lines.append(f"{datetime.fromtimestamp(ts).strftime('%H:%M')}  {who}: {said}")
        n = self.times_asked_today(text, now)
        if n:
            lines.append(f"NOTE  They have said these same words {n} time(s) earlier today.")
        return lines
