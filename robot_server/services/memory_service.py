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
  2. "I have taken my medicine" is written in the diary with the time and the
     number of tablets, one row for each time said. PIPER then repeats what it
     wrote and asks "Is that right?"; "no" removes it again. Unsure sentences
     ("I think I took it", "did I take it?") are NOT written.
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
import json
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
    rf"(?:\w+\s+of\s+)?(?:my\s+|the\s+)?(?:\w+\s+){{0,2}}{_MED})\b",
    re.IGNORECASE)
_UNSURE = re.compile(
    r"\?|\b(?:think|maybe|might|not sure|forgot|forget|remember|did i|have i|"
    r"didn'?t|haven'?t|not yet|or not|should i|can i|need to|going to|will)\b",
    re.IGNORECASE)


# "I took one at 12.30": no word such as "tablet", but a number and then a time
_TOOK_COUNT = re.compile(
    r"\bi(?:'ve| have)?\s+(?:just\s+|already\s+)?(?:taken|took)\s+(?:only\s+)?"
    r"(?:one|two|three|four|five|six|\d)\s+(?:at|in the|this|just now|each)\b", re.I)

# "at 12:00 PM and 6:00 PM", "at 8am", "20:30" — a time the person actually
# said, so the diary isn't stamped with "now" when they are reporting an
# earlier dose. One combined pass (not two separate regexes checked one
# after the other) so a sentence mixing both styles, like "at 12:30 and one
# at 6:00 p.m.", doesn't lose the time that has no am/pm next to it.
_CLOCK = re.compile(
    r"\b(?P<h12>\d{1,2})(?:[:.](?P<m12>[0-5]\d))?\s*(?P<ap>a\.?m\.?|p\.?m\.?)\b"
    r"|\b(?P<h24>[01]?\d|2[0-3])[:.](?P<m24>[0-5]\d)\b", re.I)

# How many tablets/pills/doses were taken: "two tablets", "1 pill", "a tablet",
# "twice", "three times". Asked for explicitly so the diary never guesses it.
_NUMBER_WORDS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}
_DOSE_COUNT = re.compile(
    rf"\b(?:(\d+)|{'|'.join(_NUMBER_WORDS)})(?:\s+of\s+(?:my|the))?\s*{_MED}\b|\b(\d+|{'|'.join(_NUMBER_WORDS)}) each\b", re.I)


def _stated_dose_count(text: str) -> int | None:
    """How many tablets/pills/doses the text says were taken, or None if it
    doesn't say. "Twice" is how often, not how many (see _occasions)."""
    m = _DOSE_COUNT.search(text)
    if not m:
        return None
    if m.group(1):
        return int(m.group(1))
    if m.group(2):
        each = m.group(2).lower()
        return int(each) if each.isdigit() else _NUMBER_WORDS[each]
    word = m.group(0).split()[0].lower()
    return _NUMBER_WORDS.get(word)


# A bare number, for when we already know the reply is answering "how many
# tablets did you take?" (so "one", "one each" and "just one" all count,
# even without the word "tablet" or "times" next to it).
# "a" and "an" are left out: "I feel a bit tired" is not one tablet.
_BARE_COUNT = re.compile(
    rf"\b(?:(\d+)|{'|'.join(w for w in _NUMBER_WORDS if w not in ('a', 'an'))})\b", re.I)
_AT_HOUR = re.compile(r"\bat \w+(?: o'?clock)?", re.I)      # "at 8" is a time, not a count


def _stated_dose_count_loose(text: str) -> int | None:
    text = _CLOCK.sub(" ", text)                 # the 8 in "8:30" is not 8 tablets
    count = _stated_dose_count(text)
    if count is not None:
        return count
    text = _AT_HOUR.sub(" ", text)
    m = _BARE_COUNT.search(text)
    if not m or len(text.split()) > 5:           # only a short answer: "just one"
        return None
    return int(m.group(1)) if m.group(1) else _NUMBER_WORDS.get(m.group(0).lower())


# Waiting for the person to say what time and how many tablets they took, so
# a bare "I've taken my medicine" is never logged with a guessed time or
# quantity. One pending question at a time (a single user), cleared once
# it's answered or after it goes stale.
_pending_dose: dict | None = None
_confirm: dict | None = None      # rows just written, waiting for "is that right?"
_PENDING_TIMEOUT_S = 300

# The person can't or won't say: nothing is written down, and PIPER stops asking
_CANT_SAY = re.compile(
    r"\b(?:don'?t know|not sure|can'?t remember|cannot remember|don'?t remember|forgot|"
    r"never ?mind|didn'?t|did not|haven'?t|have not|not yet|maybe|think|might)\b", re.I)
# A short reply that was probably meant as an answer, so it is worth asking again
_ANSWER_LIKE = re.compile(
    rf"\d|\b(?:morning|afternoon|evening|night|breakfast|lunch|dinner|noon|o'?clock|ago|"
    rf"earlier|eleven|twelve|{_MED}|{'|'.join(w for w in _NUMBER_WORDS if w not in ('a', 'an'))})\b",
    re.I)

# Just after a medicine reminder, "I've taken it" means the medicine
_TOOK_IT = re.compile(
    r"\bi(?:'ve| have)?\s+(?:just\s+|already\s+)?(?:taken|took|had)\s+(?:it|them)\b", re.I)
_REMINDER_REPLY_S = 1800
_reminded_at = 0


def medicine_reminder_given(now: int | None = None) -> None:
    global _reminded_at
    _reminded_at = _now() if now is None else int(now)


def _answer_pending(text: str, now: int) -> tuple[str, dict] | None:
    """Handle what was said while waiting for the dose time or tablet count.
    None = it was about something else, so carry on the conversation."""
    global _pending_dose
    pending = _pending_dose
    if "?" in text or _diary_query.from_keywords(text):
        return None                      # a question: answer it, keep waiting
    if _CANT_SAY.search(text):
        _pending_dose = None
        return ("That's all right. I won't write it down unless you are sure. Please check "
                "your pill box or ask your family before taking any more."), {}

    day = pending["day_offset"]
    said = _parse_doses(text, now, day)
    if not said and _TIME_HINT.search(text) and re.search(r"half|quarter|past|o'?clock", text, re.I):
        said = _extract_doses(text, now, day)
    count = pending["count"]
    doses = list(pending["doses"])
    if said:
        doses += [d for d in said if d[0] not in [x[0] for x in doses]]
        count = count or _stated_dose_count_loose(text)          # "just now, one"
    else:
        number = _stated_dose_count_loose(text)
        if number:
            count = number
    if said or count != pending["count"]:
        return _next_step(doses, count, pending["occasions"], now, day)

    if not pending.get("asked_again") and len(text.split()) <= 8 and _ANSWER_LIKE.search(text):
        reply = _next_step(doses, count, pending["occasions"], now, day)
        if _pending_dose:
            _pending_dose["asked_again"] = True
        return reply
    _pending_dose = None                 # "I'm feeling tired": talk about that instead
    return None


_NO = re.compile(r"^\W*(?:no|nope|not (?:right|correct)|wrong|that(?:'s| is) (?:wrong|not right))\b", re.I)
_YES = re.compile(r"^\W*(?:yes|yeah|yep|yup|correct|right|that(?:'s| is) (?:right|correct))\b", re.I)


def _answer_confirm(text: str, now: int) -> tuple[str, dict] | None:
    """The reply to "Is that right?". Anything else keeps the record as it is."""
    global _confirm
    confirm, _confirm = _confirm, None
    if _NO.search(text):
        for row_id in confirm["ids"]:
            diary.delete(row_id)
        rest = _NO.sub("", text).strip(" ,.!")
        day = _day_offset(rest)
        doses = _parse_doses(rest, now, day)
        if doses:
            return _next_step(doses, None, len(doses), now, day)
        if _CANT_SAY.search(rest):
            return "All right, I have removed that. Nothing is written down.", {}
        reply, found = _next_step([], None, 1, now, 0)
        return "All right, I have removed that. " + reply, found
    if _YES.search(text) and len(text.split()) <= 5:
        return "Good, thank you for checking.", {"follow_up": True}
    return None


def _spoken_dose_time(ts: int, window: str) -> str:
    """08:00 today -> '8 this morning'; yesterday's stays '8 AM'."""
    said = spoken_time(_clock(ts))
    hour = datetime.fromtimestamp(ts).hour
    if window == "yesterday" or hour in (0, 12):
        return said
    part = "this morning" if hour < 12 else "this afternoon" if hour < 18 else "this evening"
    return f"{said[:-3]} {part}"


def _taken_answer(rows: list, window: str) -> str:
    """The spoken "yes", built only from diary rows."""
    times = [_spoken_dose_time(r[0], window) for r in rows]
    listed = times[0] if len(times) == 1 else ", ".join(times[:-1]) + " and " + times[-1]
    day = " yesterday" if window == "yesterday" else ""
    return f"Yes, you took your medicine at {listed}{day}."


def _day_offset(text: str, default: int = 0) -> int:
    """-1 if the text says "yesterday", else `default` (0 = today)."""
    return -1 if re.search(r"\byesterday\b", text, re.I) else default


def _stated_times(text: str, now: int, day_offset: int = 0) -> list[int]:
    """Unix timestamps for every clock time mentioned in `text`, on today's
    date unless the text says "yesterday" or `day_offset` says otherwise
    (used to keep a dose on the day it was first reported, across a
    follow-up that only adds the missing tablet count). [] if no time is
    mentioned."""
    from datetime import timedelta
    base = datetime.fromtimestamp(now) + timedelta(days=_day_offset(text, day_offset))

    out = []
    for m in _CLOCK.finditer(text):
        if m.group("ap"):
            hour = int(m.group("h12"))
            if not 1 <= hour <= 12:
                continue
            minute = int(m.group("m12") or 0)
            if m.group("ap").lower().startswith("p") and hour != 12:
                hour += 12
            elif m.group("ap").lower().startswith("a") and hour == 12:
                hour = 0
        else:
            hour, minute = int(m.group("h24")), int(m.group("m24"))
        out.append(base.replace(hour=hour, minute=minute, second=0, microsecond=0))
    return [int(d.timestamp()) for d in out]


def _now() -> int:
    return int(time.time())


_SEGMENT_COUNT = re.compile(
    rf"\b(another|\d+|{'|'.join(w for w in _NUMBER_WORDS if w not in ('a', 'an'))})\b"
    r"|\b(an?)(?= (?:tablet|pill|dose|capsule))", re.I)


def _segment_count(text: str) -> int | None:
    """The tablet count in the words leading up to one stated time."""
    found = _SEGMENT_COUNT.findall(_AT_HOUR.sub(" ", text))
    if not found:
        return None
    word = (found[-1][0] or found[-1][1]).lower()
    number = 1 if word == "another" else int(word) if word.isdigit() else _NUMBER_WORDS[word]
    return number if 1 <= number <= 10 else None


def _parse_doses(text: str, now: int, day_offset: int) -> list[list]:
    """[[timestamp, tablets or None]], one for every clock time in the text:
    "one at 12.30 pm and two at 6 pm" -> [[12:30, 1], [18:00, 2]]."""
    doses, start = [], 0
    for m in _CLOCK.finditer(text):
        stamps = _stated_times(m.group(0), now, _day_offset(text, day_offset))
        if stamps:
            doses.append([stamps[0], _segment_count(text[start:m.start()])])
            start = m.end()
    if not doses and re.search(r"\bjust now\b", text, re.I):
        doses = [[now, None]]
    overall = _stated_dose_count(_CLOCK.sub(" ", text))       # "two tablets", "one each"
    if len(doses) == 1 and overall is None:
        overall = _segment_count(text[start:]) if start else None
    for dose in doses:
        dose[1] = dose[1] or overall
    return doses


def _occasions(text: str) -> int:
    """How many separate times the person says they took it."""
    if re.search(r"\btwice\b|\btwo times\b", text, re.I):
        return 2
    if re.search(r"\bthree times\b|\bthrice\b", text, re.I):
        return 3
    if re.search(r"\banother\b", text, re.I):
        return 2
    parts = re.findall(r"\b(morning|afternoon|evening|night)\b", text, re.I)
    return max(1, len({p.lower() for p in parts}))


def _listed(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _tablets(count: int) -> str:
    return "one tablet" if count == 1 else f"{count} tablets"


def _log_medicine_taken(doses: list[list], now: int) -> tuple[str, dict]:
    """One diary row per time, then repeat it back to be checked. Which
    medicine it was is not recorded, so it is never assumed."""
    global _confirm
    new_ids = []
    for ts, count in doses:
        minute = ts - ts % 60
        if diary.events_between("medication", minute, minute + 60):
            continue                     # said again: don't count the dose twice
        value = "taken" if count == 1 else f"taken ({count} tablets)"
        new_ids.append(diary.log("medicine", value, source="conversation",
                                 kind="medication", ts=ts))
    said = _listed([f"{_tablets(count)} at {spoken_time(_clock(ts))}" for ts, count in doses])
    midnight = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
    if all(ts < midnight.timestamp() for ts, _ in doses):
        said += " yesterday"
    _confirm = {"ids": new_ids, "asked_at": now}
    return f"I've noted your medicine: {said}. Is that right?", {"log": "medicine taken"}


def _next_step(doses: list, count, occasions: int, now: int, day_offset: int):
    """Write the doses if nothing is missing, otherwise ask for what is."""
    global _pending_dose
    later = [ts for ts, _ in doses if ts > now + 300]
    doses = [[ts, n or count] for ts, n in doses if ts <= now + 300]
    _pending_dose = {"doses": doses, "count": count, "occasions": occasions,
                     "asked_at": now, "day_offset": day_offset}
    if later:
        return (f"It is not {spoken_time(_clock(later[0]))} yet today. "
                "What time did you take it?"), {}
    no_count = not count and (not doses or any(n is None for _, n in doses))
    if not doses:
        ask = "what times" if occasions > 1 else "what time"
        ask += " and how many tablets" if no_count else ""
        return f"{ask.capitalize()} did you take{' them' if occasions > 1 else ''}?", {}
    if len(doses) < occasions:
        return "And what time was the other one?", {}
    if no_count:
        return "How many tablets did you take?", {}
    _pending_dose = None
    return _log_medicine_taken(doses, now)


# Gemini reads wording the rules above can't, such as "half past eight". It only
# suggests: every time and count must be in the person's own words, and PIPER
# reads them back before the person relies on them.
EXTRACT_PROMPT = (
    "An elderly person said the sentence below. If it says they themselves have "
    "already taken medicine, answer with JSON like "
    '{{"took_medicine": true, "doses": [{{"time": "20:30", "tablets": 1}}]}} '
    "using 24-hour times. Use null for a time or a number of tablets they did not "
    "say. Never guess. If it is not about taking medicine, or they are unsure, "
    'answer {{"took_medicine": false, "doses": []}}.\n\nSentence: {text}')
_SPOKEN_HOUR = ("twelve", "one", "two", "three", "four", "five", "six", "seven",
                "eight", "nine", "ten", "eleven")


def _said_number(number: int, text: str) -> bool:
    words = [str(number)] + ([_SPOKEN_HOUR[number % 12]] if 0 < number <= 12 else [])
    return any(re.search(rf"(?<!\d){w}(?!\d)", text, re.I) for w in words)


def _said_hour(hour: int, text: str) -> bool:
    """The hour was said AS A TIME: the "two" in "two pills" doesn't count."""
    words = [str(hour)] + ([_SPOKEN_HOUR[hour % 12]] if 0 < hour <= 12 else [])
    return any(re.search(
        rf"\b(?:at|past|to|half|around|about)\s+{w}(?!\d|\s+(?:{_MED}|of)\b)\b"
        rf"|(?<![\d:.]){w}(?:[:.]\d\d)?\s*(?:o'?clock|a\.?m\b|p\.?m\b|thirty|fifteen|"
        rf"in the|this (?:morning|afternoon|evening))", text, re.I) for w in words)


def _extract_doses(text: str, now: int, day_offset: int) -> list[list]:
    """[[timestamp, tablets or None]] as understood by Gemini, or [] if none."""
    try:
        client = _get_summary_client()
        if client is None:
            return []
        from config import GEMINI_MODEL
        resp = client.models.generate_content(
            model=GEMINI_MODEL, contents=EXTRACT_PROMPT.format(text=json.dumps(text)),
            config={"max_output_tokens": 300, "temperature": 0,
                    "response_mime_type": "application/json"})
        found = json.loads(resp.text)
        if found.get("took_medicine") is not True:
            return []
        doses = []
        for dose in found["doses"][:4]:
            hour, minute = map(int, str(dose["time"]).split(":"))
            if not (0 <= hour <= 23 and 0 <= minute <= 59):
                return []
            if not (_said_hour(hour % 12 or 12, text) or _said_hour(hour, text)):
                return []                             # a time nobody said
            count = dose.get("tablets")
            if not (isinstance(count, int) and 1 <= count <= 10 and
                    (_said_number(count, text) or (count == 1 and re.search(r"\ban?\b", text)))):
                count = None
            ts = _stated_times(f"{hour:02d}:{minute:02d}", now, day_offset)[0]
            doses.append([ts, count])
        return doses
    except Exception as e:                        # noqa: BLE001  never stop the voice chat
        print(f"[memory] could not read the medicine times: {e}")
        return []


# Worth asking Gemini about: "I had ... pills ... half eight"
_MAYBE_TOOK = re.compile(
    r"\bi(?:'ve| have)?\s+(?:just\s+|already\s+)?(?:taken|took|had|swallowed|popped)\b", re.I)
_TIME_HINT = re.compile(
    rf"\d|\b(?:half|quarter|o'?clock|noon|midday|past|{'|'.join(_SPOKEN_HOUR)})\b", re.I)


def took_medicine_statement(text: str) -> bool:
    """True only for a plain, sure statement such as "I have taken my medicine"."""
    return bool(_TOOK.search(text) or _TOOK_COUNT.search(text)) and not _UNSURE.search(text)


def diary_reply(text: str) -> tuple[str, dict] | None:
    """Answer from the notes or diary, or log medicine taken. None = neither.

    detail["follow_up"] is set when Gemini may add a friendly sentence after
    the reply. It is never set when PIPER is asking something or could not
    confirm a dose: those must be the last thing the person hears."""
    if not available():
        noted = notes_service.reply_for(text)
        return (noted, {}) if noted else None

    global _pending_dose, _reminded_at
    now = _now()

    if _confirm and now - _confirm["asked_at"] <= _PENDING_TIMEOUT_S:
        answered = _answer_confirm(text, now)
        if answered:
            return answered

    # A reply to "what time / how many tablets did you take?" is an answer to
    # OUR question, not a new statement — check it before notes_service tries
    # to interpret or save it as something else ("I took one each" is not a
    # fact to remember, it's a dose count).
    if _pending_dose and now - _pending_dose["asked_at"] <= _PENDING_TIMEOUT_S:
        answered = _answer_pending(text, now)
        if answered:
            return answered

    took_it = (now - _reminded_at <= _REMINDER_REPLY_S
               and _TOOK_IT.search(text) and not _UNSURE.search(text))
    took = took_it or took_medicine_statement(text)
    day = _day_offset(text)
    doses = _parse_doses(text, now, day) if took else []

    if (not doses and _MAYBE_TOOK.search(text) and _TIME_HINT.search(text)
            and re.search(rf"\b(?:{_MED}|one|two|three)\b", text, re.I)
            and not _UNSURE.search(text)):
        doses = _extract_doses(text, now, day)
        took = took or bool(doses)

    if not took:                          # a dose report is never also a note
        noted = notes_service.reply_for(text)
        if noted:
            read_back = not noted.startswith(
                ("I have saved", "I have updated", "Sorry", "I do not have"))
            return noted, {"follow_up": True} if read_back else {}

    if took:
        _reminded_at = 0
        count = None if doses else _stated_dose_count(text)
        return _next_step(doses, count, _occasions(text), now, day)

    raw = _diary_query.from_keywords(text)
    if not raw:
        return None
    query, why = _diary_query.validate(raw)
    if query is None:
        return _diary_query.refusal_line(why), {"query": {"raw": raw}}
    if query["kind"] == "medication":
        rows = diary.events_in("medication", query["window"])
        if rows:
            return (_taken_answer(rows, query["window"]),
                    {"query": query, "follow_up": True})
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


def remember_announcement(said: str) -> None:
    """Save something PIPER said on its own, such as a reminder."""
    if not available():
        return
    try:
        memory.record_piper(said)
    except Exception as e:                        # noqa: BLE001  never stop the voice chat
        print(f"[memory] could not save: {e}")


# ---------------------------------------------------------------------------
# 3b. Condensing old conversation, so a new chat isn't re-sent forever
# ---------------------------------------------------------------------------
# Once the conversation since the last summary grows past MEMORY_PROMPT_CHARS,
# the older half of it is folded into one short running summary instead of
# being sent raw (expensive) or silently dropped (forgetful). This costs one
# small Gemini call, only when that threshold is crossed, not on every
# message or every new chat.

SUMMARY_PROMPT = (
    "You maintain one short running summary of a long-running conversation "
    "between an elderly user and their companion robot Piper, for Piper's "
    "own memory. Merge the EXISTING SUMMARY below with the NEW LINES that "
    "follow it into a single updated summary: a few short sentences or a "
    "short list of durable facts, preferences, people, routines, ongoing "
    "concerns and running jokes. Drop small talk and anything already "
    "superseded. Never include medicine, doses or schedule details: those "
    "are tracked elsewhere and must not be guessed here. Write plainly, no "
    "markdown. Keep it under 250 words.\n\n"
    "EXISTING SUMMARY:\n{old}\n\nNEW LINES:\n{lines}"
)
SUMMARY_MAX_OUTPUT_TOKENS = 400
_summary_client = None


def _get_summary_client():
    """A plain (non-chat) Gemini client just for summarizing, kept separate
    from gemini_service's chat session so the two don't interfere."""
    global _summary_client
    if _summary_client is None:
        from config import GEMINI_API_KEY
        if not GEMINI_API_KEY:
            return None
        from google import genai
        _summary_client = genai.Client(
            api_key=GEMINI_API_KEY, http_options={"api_version": "v1beta", "timeout": 15000})
    return _summary_client


def _update_summary() -> None:
    """Fold conversation older than the most recent chunk into the running
    summary, if there's now enough of it to be worth the one Gemini call."""
    covered_until, old_summary = memory.summary()
    rows = memory.history(max_chars=10 * MEMORY_PROMPT_CHARS, since=covered_until)
    if sum(len(r[3]) for r in rows) <= MEMORY_PROMPT_CHARS:
        return                                   # not enough new conversation yet

    keep_raw, kept_chars = [], 0
    while rows and kept_chars < MEMORY_PROMPT_CHARS // 2:
        row = rows.pop()
        kept_chars += len(row[3])
        keep_raw.append(row)
    if not rows:
        return                                   # nothing old enough left to fold in

    client = _get_summary_client()
    if client is None:
        return

    from config import GEMINI_MODEL
    lines = [f"{datetime.fromtimestamp(ts):%d %b %H:%M} "
             f"{'User' if speaker == 'person' else 'Piper'}: {said}"
             for ts, _, speaker, said in rows]
    try:
        resp = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=SUMMARY_PROMPT.format(old=old_summary or "(none yet)", lines="\n".join(lines)),
            config={"max_output_tokens": SUMMARY_MAX_OUTPUT_TOKENS, "temperature": 0.3})
        new_summary = (resp.text or "").strip()
    except Exception as e:                        # noqa: BLE001  never stop the voice chat
        print(f"[memory] could not update the conversation summary: {e}")
        return
    if new_summary:
        memory.set_summary(rows[-1][0], new_summary)
        print(f"[memory] summarized {len(rows)} older lines")


# ---------------------------------------------------------------------------
# 4. What Gemini is told whenever a new chat starts
# ---------------------------------------------------------------------------

def prompt_block() -> str:
    """Extra system-prompt text: saved notes, caregiver facts, a running
    summary of older conversation, and the recent conversation that fits in
    MEMORY_PROMPT_CHARS (newest kept)."""
    lines = notes_service.prompt_lines()
    if not available():
        return "\n\nMemory:\n" + "\n".join(lines)

    facts = memory.facts()
    if facts:
        lines.append("What the family has told you about the user (true, use it warmly):")
        lines += [f"- {k.replace('_', ' ')}: {v}" for k, v in facts]

    try:
        _update_summary()
    except sqlite3.Error as e:
        print(f"[memory] could not update the conversation summary: {e}")
    covered_until, summary_text = memory.summary()
    if summary_text:
        lines.append(
            "A short summary of earlier conversation, before the lines given below "
            "(not verbatim, but true to what was said):")
        lines.append(summary_text)

    history = memory.history(MEMORY_PROMPT_CHARS, since=covered_until)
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
