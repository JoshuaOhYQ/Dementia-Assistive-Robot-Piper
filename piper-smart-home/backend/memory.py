"""PIPER backend — conversational memory (SQLite, same file as the diary).

The diary (diary.py) records what HAPPENED in the house. This file records what
was SAID, so PIPER can follow a conversation instead of treating every sentence
as the first one.

  Table 1  conversation   one row per thing said, by the person or by PIPER
  Table 2  facts          things a caregiver has told PIPER about the person
                          ("daughter" -> "Mei, visits on Sundays")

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
  * Old conversation is deleted after KEEP_DAYS (privacy, report section 2.5).
    The diary keeps its own rows.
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
KEEP_DAYS = int(getattr(config, "MEMORY_KEEP_DAYS", 30))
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

CREATE TABLE IF NOT EXISTS facts (
    key      TEXT PRIMARY KEY,           -- short label: "daughter", "doctor", "breakfast"
    value    TEXT NOT NULL,
    set_by   TEXT NOT NULL DEFAULT 'caregiver',
    updated  INTEGER NOT NULL
);
"""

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

    # -------------------------------------------------------------- retention

    def forget_older_than(self, days: int = KEEP_DAYS, now: int | None = None) -> int:
        """Delete conversation lines older than `days`. Returns how many were removed."""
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
