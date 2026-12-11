"""Connects the voice chat to PIPER's SQL memory database.

Everything PIPER remembers is in ONE file: piper_diary.db in
piper-smart-home/backend. The database code is not copied here; it is loaded
from that folder, so the voice chat, main.py and server.py share it.

  events        what happened: medicine taken, lights, stove        (diary.py)
  conversation  every sentence the user said and every reply PIPER gave
  notes         "remember that ..." and things the user said about themselves
                (a newer note on the same subject replaces the older one)
  schedule      medicines and activities, set by a caregiver on the caregiver
                page (caregiver_page.py); saving an item again replaces it
  facts         things a caregiver added with memory_admin.py

What the voice chat gets from it:

  1. Questions about the past are answered from the diary, never by Gemini:
       "did I take my medicine today?"  -> "Yes, you took it at 08:15 ..."
  2. "I have taken my medicine" is written in the diary with the time.
     Unsure sentences ("I think I took it", "did I take it?") are NOT written.
  3. Every exchange is saved, including when Gemini fails and PIPER only
     says sorry. Nothing is deleted unless MEMORY_KEEP_DAYS is set in the
     backend's config.py.
  4. Whenever a new Gemini chat starts (program restart, 10 minutes of quiet,
     a new note, an error), Gemini is given the notes, the caregiver facts and
     ALL the saved conversation that fits in MEMORY_PROMPT_CHARS, newest kept.
     So a reset never makes PIPER forget what was said. A change on the
     caregiver page also starts a new chat, so Gemini sees it straight away.

If the database can't be loaded, this prints one warning and the robot works
as before, without memory.
"""
from __future__ import annotations

import importlib.util
import re
import sqlite3
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from config import MEMORY_PROMPT_CHARS, PIPER_BACKEND_DIR
from services import notes_service

_lock = threading.Lock()
_loaded = False
_error = ""
diary = None          # backend Diary (events table)
memory = None         # backend Memory (conversation, notes, facts tables)
_diary_query = None
_clock = None
spoken_time = None    # backend memory.spoken_time: '20:30' -> '8:30 PM'
SESSION_GAP_S = 600


def _load_backend():
    """Import diary.py, memory.py and diary_query.py from the backend folder.

    Both projects have a file called config.py. The backend modules must see
    the BACKEND's config (device list, database path), and this program must
    keep seeing its own, so the backend config is swapped in only while those
    modules are imported.
    """
    global _loaded, _error, diary, memory, _diary_query, _clock, SESSION_GAP_S, spoken_time
    with _lock:
        if _loaded:
            return memory is not None
        _loaded = True
        folder = Path(PIPER_BACKEND_DIR).expanduser()
        if not (folder / "memory.py").is_file():
            _error = (f"memory.py not found in {folder}. Set PIPER_BACKEND_DIR in .env "
                      "to the piper-smart-home/backend folder of the GitHub repo.")
            print(f"[memory] OFF: {_error}")
            return False

        own_config = sys.modules.get("config")
        sys.path.insert(0, str(folder))
        try:
            spec = importlib.util.spec_from_file_location("config", folder / "config.py")
            backend_config = importlib.util.module_from_spec(spec)
            sys.modules["config"] = backend_config
            spec.loader.exec_module(backend_config)

            import diary as diary_module          # noqa: E402 (backend)
            import diary_query as query_module    # noqa: E402 (backend)
            import memory as memory_module        # noqa: E402 (backend)

            diary = diary_module.Diary()
            memory = memory_module.Memory.for_diary(diary)
            memory.forget_older_than()            # does nothing unless MEMORY_KEEP_DAYS is set
            _diary_query, _clock = query_module, diary_module.clock
            SESSION_GAP_S = memory_module.SESSION_GAP_S
            spoken_time = memory_module.spoken_time
            print(f"[memory] ON: {diary.path}")
            return True
        except Exception as e:                    # noqa: BLE001
            _error = f"could not load the memory database ({e})"
            print(f"[memory] OFF: {_error}")
            diary = memory = None
            return False
        finally:
            sys.path.remove(str(folder))
            if own_config is not None:
                sys.modules["config"] = own_config
            else:
                sys.modules.pop("config", None)


def available() -> bool:
    return _load_backend()


def stamp():
    """Changes when notes, facts or the schedule change (see gemini_service)."""
    try:
        return memory.stamp() if available() else None
    except sqlite3.Error:
        return None


def describe_memory() -> str:
    if available():
        with memory._lock:
            lines = memory._conn.execute("SELECT COUNT(*) FROM conversation").fetchone()[0]
        return (f"on ({diary.path}, {lines} lines of conversation, {len(memory.notes())} "
                f"notes, {len(memory.schedule())} schedule items)")
    return f"off - {_error}"


# ---------------------------------------------------------------------------
# 1 + 2. Notes, diary questions and "I have taken my medicine"
# ---------------------------------------------------------------------------

_MED = r"(?:medicine|medication|medicines|pills?|tablets?|dose)"
_TOOK = re.compile(
    rf"\b(?:i(?:'ve| have)?\s+(?:just\s+|already\s+)?(?:taken|took|had|eaten|ate)\s+"
    rf"(?:my\s+|the\s+)?(?:\w+\s+){{0,2}}{_MED})\b",
    re.IGNORECASE)
_UNSURE = re.compile(
    r"\?|\b(?:think|maybe|might|not sure|forgot|forget|remember|did i|have i|"
    r"didn'?t|haven'?t|not yet|or not|should i|can i|need to|going to|will)\b",
    re.IGNORECASE)


def took_medicine_statement(text: str) -> bool:
    """True only for a plain, sure statement such as "I have taken my medicine"."""
    return bool(_TOOK.search(text)) and not _UNSURE.search(text)


def diary_reply(text: str) -> tuple[str, dict] | None:
    """Answer from the notes or diary, or log medicine taken. None = neither."""
    noted = notes_service.reply_for(text)
    if noted:
        return noted, {}

    if not available():
        return None

    if took_medicine_statement(text):
        now = int(time.time())
        diary.log("medicine", "taken", source="conversation", kind="medication", ts=now)
        return (f"Thank you. I've noted that you took your medicine at {_clock(now)}.",
                {"log": "medicine taken"})

    raw = _diary_query.from_keywords(text)
    if not raw:
        return None
    query, why = _diary_query.validate(raw)
    if query is None:
        return _diary_query.refusal_line(why), {"query": {"raw": raw}}
    return _diary_query.answer(diary, query), {"query": query}


# ---------------------------------------------------------------------------
# 3. Saving each exchange
# ---------------------------------------------------------------------------

def remember(user_text: str, reply: str, detail: dict | None = None) -> None:
    if not available() or not (user_text or "").strip():
        return
    try:
        memory.record(user_text, {"speech": reply, **(detail or {})})
    except Exception as e:                        # noqa: BLE001  never stop the voice chat
        print(f"[memory] could not save: {e}")


# ---------------------------------------------------------------------------
# 4. What Gemini is told whenever a new chat starts
# ---------------------------------------------------------------------------

def prompt_block() -> str:
    """Extra system-prompt text: saved notes, caregiver facts, and all the saved
    conversation that fits in MEMORY_PROMPT_CHARS (newest kept)."""
    lines = notes_service.prompt_lines()
    if not available():
        return "\n\nMemory:\n" + "\n".join(lines)

    facts = memory.facts()
    if facts:
        lines.append("What the family has told you about the user (true, use it warmly):")
        lines += [f"- {k.replace('_', ' ')}: {v}" for k, v in facts]

    history = memory.history(MEMORY_PROMPT_CHARS)
    if history:
        now_session = memory.current_session()
        lines.append(
            "Everything you and the user have said before, oldest first. Use it to "
            "remember what they told you and to carry on naturally; mention older "
            "things only when relevant. It is not a record of medicine or of "
            "switches, which are checked separately.")
        day = None
        for ts, session, speaker, said in history:
            when = datetime.fromtimestamp(ts)
            label = ("Now (the conversation is still going on):" if session == now_session
                     else when.strftime("%A %d %B %Y:"))
            if label != day:
                lines.append(label)
                day = label
            who = "User" if speaker == "person" else "You"
            lines.append(f"- {when:%H:%M} {who}: {said}")

    lines.append(
        "Whether the user took medicine or switched something on or off is checked "
        "by the robot's own notes, never by you. If asked and you have no answer, "
        "say you will check your notes, and never guess.")
    return "\n\nMemory:\n" + "\n".join(lines)
