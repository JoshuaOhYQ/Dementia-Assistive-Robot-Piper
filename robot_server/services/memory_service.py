"""Connects the voice chat to PIPER's SQL memory database.

The database code is NOT copied here. It is loaded from the GitHub repo
(Dementia-Assistive-Robot-Piper/piper-smart-home/backend), so the voice chat,
main.py and server.py all read and write the same file: piper_diary.db.

What the voice chat gets from it:

  1. Questions about the past are answered from the diary, never by Gemini:
       "did I take my medicine today?"  -> "Yes, you took it at 08:15 ..."
       "did I leave the stove on?"      -> what the diary recorded
  2. "I have taken my medicine" is written in the diary with the time.
     Unsure sentences ("I think I took it", "did I take it?") are NOT written.
  3. Every exchange is saved (conversation table), so a caregiver can read
     today's conversation and repeated questions with memory_admin.py.
  4. Gemini is given the caregiver's facts and, after a restart, the last few
     lines of the conversation, so it carries on instead of starting over.

If the repo folder can't be found, this prints one warning and the robot
works exactly as before, without memory.
"""
from __future__ import annotations

import importlib.util
import re
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from config import PIPER_BACKEND_DIR
from services import notes_service

_lock = threading.Lock()
_loaded = False
_error = ""
diary = None          # backend Diary (events table)
memory = None         # backend Memory (conversation + facts tables)
_diary_query = None
_clock = None
SESSION_GAP_S = 600
PROMPT_TURNS = 20     # lines of past conversation given to Gemini


def _load_backend():
    """Import diary.py, memory.py and diary_query.py from the backend folder.

    Both projects have a file called config.py. The backend modules must see
    the BACKEND's config (device list, database path), and this program must
    keep seeing its own, so the backend config is swapped in only while those
    modules are imported.
    """
    global _loaded, _error, diary, memory, _diary_query, _clock, SESSION_GAP_S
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
            memory.forget_older_than()            # privacy: same 30-day limit as the backend
            _diary_query, _clock = query_module, diary_module.clock
            SESSION_GAP_S = memory_module.SESSION_GAP_S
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


def describe_memory() -> str:
    if available():
        return f"on ({diary.path})"
    return f"off - {_error}"


# ---------------------------------------------------------------------------
# 1 + 2. Diary questions and "I have taken my medicine"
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
    if not available() or not user_text.strip():
        return
    try:
        memory.record(user_text, {"speech": reply, **(detail or {})})
    except Exception as e:                        # noqa: BLE001  never stop the voice chat
        print(f"[memory] could not save: {e}")


# ---------------------------------------------------------------------------
# 4. What Gemini is told at the start of a conversation
# ---------------------------------------------------------------------------

def prompt_block() -> str:
    """Extra system-prompt text: saved notes, caregiver facts, and the last lines
    of this conversation (e.g. after a restart) or of earlier ones."""
    lines = notes_service.prompt_lines()
    if not available():
        return "\n\nMemory:\n" + "\n".join(lines)
    facts = memory.facts()
    if facts:
        lines.append("What the family has told you about the user (true, use it warmly):")
        lines += [f"- {k.replace('_', ' ')}: {v}" for k, v in facts]
    recent = memory.recent(turns=PROMPT_TURNS)
    if recent:
        lines.append("The conversation you were just having (carry on from it):")
        for ts, speaker, said in recent:
            who = "User" if speaker == "person" else "You"
            lines.append(f"- {datetime.fromtimestamp(ts).strftime('%H:%M')} {who}: {said}")
    else:
        with memory._lock:
            earlier = memory._conn.execute(
                "SELECT ts, speaker, text FROM conversation ORDER BY id DESC LIMIT ?",
                (PROMPT_TURNS,)).fetchall()
        if earlier:
            lines.append("Your earlier conversations (over now; mention only if relevant):")
            for ts, speaker, said in reversed(earlier):
                who = "User" if speaker == "person" else "You"
                lines.append(f"- {datetime.fromtimestamp(ts).strftime('%d %b %H:%M')} {who}: {said}")
    lines.append(
        "Whether the user took medicine or switched something on or off is checked "
        "by the robot's own notes, never by you. If asked and you have no answer, "
        "say you will check your notes, and never guess.")
    return "\n\nMemory:\n" + "\n".join(lines)
