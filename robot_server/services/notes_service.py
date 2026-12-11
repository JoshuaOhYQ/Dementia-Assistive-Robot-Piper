"""PIPER's long-term notes: things people have told it to remember.

Saved in robot_server/memory_data/piper_notes.db, so they survive restarts.
Look at, add or delete them with memory_notes.py.

  "remember that my daughter is Mei"  -> saved, and Piper confirms it
  "I have two pets"                   -> saved quietly
  "what is my medicine schedule?"     -> read back word for word, never by
                                         Gemini, so a dose can't be made up

Notes are what somebody SAID, not checked facts: speech recognition can
mishear, so Piper always says it "was told" a medicine schedule.
"""

import os
import re
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parent.parent / "memory_data" / "piper_notes.db"
MAX_IN_PROMPT = 40
MAX_TEXT = 300

version = 0            # goes up when Gemini's chat must be restarted to see a note
_lock = threading.Lock()


def _path():
    return Path(os.getenv("PIPER_NOTES_DB") or DEFAULT_DB)


def _connect():
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5)
    conn.execute("CREATE TABLE IF NOT EXISTS notes ("
                 "id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, "
                 "kind TEXT NOT NULL, text TEXT NOT NULL, norm TEXT NOT NULL UNIQUE)")
    return closing(conn)


def add(text):
    """Save a note. Saying the same thing again only updates its date."""
    text = re.sub(r"\s+", " ", text).strip(" ,.?!:;")[:MAX_TEXT]
    if not text:
        raise ValueError("a note needs some text")
    kind = "medicine" if _MED.search(text) else "note"
    norm = re.sub(r"[^a-z0-9]+", " ", text.lower()).strip() or text
    with _lock, _connect() as conn, conn:
        conn.execute("INSERT INTO notes (ts, kind, text, norm) VALUES (?,?,?,?) "
                     "ON CONFLICT(norm) DO UPDATE SET ts=excluded.ts",
                     (int(time.time()), kind, text, norm))
    return text, kind


def all_notes():
    """[(id, time, kind, text)], oldest first."""
    with _lock, _connect() as conn:
        return conn.execute("SELECT id, ts, kind, text FROM notes ORDER BY ts, id").fetchall()


def delete(note_id):
    with _lock, _connect() as conn, conn:
        return conn.execute("DELETE FROM notes WHERE id=?", (note_id,)).rowcount > 0


# ---------------------------------------------------------------------------
# Understanding what was said
# ---------------------------------------------------------------------------

_MED = re.compile(r"\b(?:medicines?|medications?|pills?|tablets?|dos(?:e|es|age)|insulin)\b", re.I)
_TAKEN = re.compile(r"\b(?:took|taken|did i|have i|already)\b", re.I)

# "remember that ...", "can you record down ...", "don't forget my ..."
_SAVE = re.compile(
    r"\b(?:remember (?=that\b|this\b|my\b|the\b|i\b|i'm\b|we\b|our\b)"
    r"|don'?t forget (?=that\b|my\b|the\b|i\b|i'm\b|our\b)"
    r"|(?:record|note|write|jot)(?: (?:it|this|that))? down\b"
    r"|(?:make|take) a note\b(?: of)?"
    r"|(?:record|save) (?=that\b|my\b|the\b|our\b))"
    r"[\s,:]*(?:(?:that|this)\b[\s,:]*)?(?P<what>.+)", re.I)
# "do you remember my name?", "I don't remember the ..." are not requests to save
_NOT_SAVE = re.compile(
    r"\b(?:do you|did you|do i|i|we|don'?t|didn'?t|can'?t|cannot|couldn'?t|not|to|"
    r"what|if you|what you)\s+(?:still\s+|even\s+|always\s+|really\s+)?"
    r"(?:remember|record|note|save|write)\b", re.I)

_PERSONAL = re.compile(
    r"^(?:(?:yes|yeah|well|oh|actually|so|and|okay|ok|no|hey piper|piper)[\s,]+)*"
    r"(?:i have (?:a|an|one|two|three|four|five|six|seven|eight|nine|ten|\d+|no|many)\b"
    r"|i (?:really )?(?:like|love|enjoy|hate|dislike|prefer)\b"
    r"|i (?:live|lived|grew up|worked|used to)\b|i was (?:born|a|an)\b"
    r"|i(?:'m| am) (?:allergic|afraid|married|\d+)\b"
    r"|my (?:\w+ ){1,4}(?:is|are|was|were|lives?|likes?|loves?|named|called)\b"
    r"|(?:please )?call me\b)", re.I)
_PASSING = re.compile(
    r"\b(?:question|idea|problem|headache|pain|hurts?|minute|moment|today|now|"
    r"tonight|this|that|it|you)\b", re.I)

_MED_QUESTION = re.compile(
    r"\b(?:when|what|which|how (?:many|much|often)|schedule|remind me|tell me|do i)\b", re.I)


def reply_for(text):
    """What to say if `text` asks to save or read back notes, otherwise None.

    Also quietly saves personal statements such as "I have two pets".
    """
    global version

    save = _SAVE.search(text)
    if save and not _NOT_SAVE.search(text):
        what = save.group("what")
        # "remember that I took my medicine" belongs in the diary, not here:
        # read back later it would sound like an instruction
        taken = _MED.search(what) and _TAKEN.search(what)
        if len(what.split()) >= 2 and not taken:
            try:
                saved, kind = add(what)
            except sqlite3.Error as e:
                print(f"[notes] could not save: {e}")
                return "Sorry, I could not save that."
            version += 1
            print(f"[notes] saved: {saved}")
            reply = f"I have saved this: {saved}."
            if kind == "medicine":
                reply += " Please ask your family to check that I heard it correctly."
            return reply

    if _MED.search(text) and _MED_QUESTION.search(text) and not _TAKEN.search(text):
        if re.search(r"\b(?:schedule|when|what time|how (?:many times|often)|"
                     r"what (?:medicines?|medications?|pills?|tablets?)|which)\b", text, re.I):
            return medicine_reply()

    if (_PERSONAL.search(text) and "?" not in text
            and not _MED.search(text) and not _PASSING.search(text)):
        try:
            print(f"[notes] saved: {add(text)[0]}")
        except sqlite3.Error as e:
            print(f"[notes] could not save: {e}")
    return None


def medicine_reply():
    notes = [n for n in all_notes() if n[2] == "medicine"]
    if not notes:
        return ("I do not have a medicine schedule saved. "
                "Please check with your family or your doctor.")
    told = " ".join(f"On {datetime.fromtimestamp(ts).strftime('%d %B').lstrip('0')}, "
                    f"I was told: {text}." for _, ts, _, text in notes[-5:])
    return f"{told} Please check the label or ask your family to be sure."


def prompt_lines():
    """Lines for Gemini's system prompt."""
    lines = [
        "You cannot save notes, set alarms or give reminders yourself. Never say you "
        "have noted, saved or will remind the user of something. If they want something "
        "saved, ask them to say: remember that, followed by what to remember."]
    notes = all_notes()[-MAX_IN_PROMPT:]
    if notes:
        lines.append("Things you were told in the past (if two disagree, the later is "
                     "newer). Use them when relevant. Never work out or change anything "
                     "about medicine: repeat it exactly, say you were told it, and "
                     "suggest checking with family:")
        lines += [f"- {datetime.fromtimestamp(ts):%d %b %Y}: {text}" for _, ts, _, text in notes]
    return lines
