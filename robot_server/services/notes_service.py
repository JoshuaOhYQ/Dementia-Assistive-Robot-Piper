"""PIPER's long-term notes: things people have told it to remember.

Saved in the "notes" table of the shared memory database (piper_diary.db in
piper-smart-home/backend), next to the conversation, so everything PIPER
remembers is in one file and survives restarts.
Look at, add or delete them with memory_notes.py.

  "remember that my daughter is Mei"  -> saved, and Piper confirms it
  "I have two pets"                   -> saved quietly
  "what is my medicine schedule?"     -> read back word for word, never by
                                         Gemini, so a dose can't be made up
  "what do I have today?"             -> today's schedule, from the caregiver page
  "anything on tomorrow?"             -> tomorrow's schedule
  "when is my next appointment?"      -> the next one-off event (appointment)

Newer information wins: a note on the same subject replaces the older one,
and the schedule the caregiver typed on the caregiver page always comes
before anything said by voice.

Notes are what somebody SAID, not checked facts: speech recognition can
mishear, so Piper always says it "was told" a medicine schedule.
"""

import re
import sqlite3
import time
from datetime import datetime

MAX_IN_PROMPT = 40



def _memory():
    """The shared memory database, or None if it could not be loaded."""
    from services import memory_service      # here, not at the top: it imports this file
    return memory_service.memory if memory_service.available() else None


def add(text):
    """Save a note; older notes on the same subject are replaced.
    Returns (saved text, kind, [replaced texts])."""
    memory = _memory()
    if memory is None:
        raise sqlite3.OperationalError("memory database is off")
    kind = "medicine" if _MED.search(text) else "note"
    saved, replaced = memory.add_note_replacing(text, kind)
    from services import cloud_sync
    cloud_sync.poke()                          # show it on the caregiver website
    return saved, kind, replaced


def schedule():
    memory = _memory()
    return memory.schedule() if memory is not None else []


def all_notes():
    """[(id, time, kind, text)], oldest first."""
    memory = _memory()
    return memory.notes() if memory is not None else []


def delete(note_id):
    memory = _memory()
    return memory is not None and memory.delete_note(note_id)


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
    save = _SAVE.search(text)
    if save and not _NOT_SAVE.search(text):
        what = save.group("what")
        # "remember that I took my medicine" belongs in the diary, not here:
        # read back later it would sound like an instruction
        taken = _MED.search(what) and _TAKEN.search(what)
        if len(what.split()) >= 2 and not taken:
            try:
                saved, kind, replaced = add(what)
            except (sqlite3.Error, ValueError) as e:
                print(f"[notes] could not save: {e}")
                return "Sorry, I could not save that."
            print(f"[notes] saved: {saved}" + (f" (replaces: {replaced})" if replaced else ""))
            reply = (f"I have updated my notes: {saved}." if replaced
                     else f"I have saved this: {saved}.")
            if kind == "medicine":
                given = [i for i in schedule() if i["kind"] == "medicine" and not i["date"]]
                if given:
                    reply += (" Your family has also given me a medicine schedule. "
                              "Please check with them which one is right.")
                else:
                    reply += " Please ask your family to check that I heard it correctly."
            return reply

    if _MED.search(text) and _MED_QUESTION.search(text) and not _TAKEN.search(text):
        if re.search(r"\b(?:schedule|when|what time|how (?:many times|often)|next|"
                     r"what (?:medicines?|medications?|pills?|tablets?)|which)\b", text, re.I):
            return medicine_reply()

    if _TOMORROW_QUESTION.search(text):
        reply = tomorrow_reply()
        if reply:
            return reply

    if _NEXT_EVENT_QUESTION.search(text):
        reply = next_event_reply()
        if reply:
            return reply

    if _SCHEDULE_QUESTION.search(text):
        reply = schedule_reply()
        if reply:
            return reply

    if (_PERSONAL.search(text) and "?" not in text
            and not _MED.search(text) and not _PASSING.search(text)):
        try:
            saved, _, replaced = add(text)
            print(f"[notes] saved: {saved}" + (f" (replaces: {replaced})" if replaced else ""))
        except (sqlite3.Error, ValueError) as e:
            print(f"[notes] could not save: {e}")
    return None


_SCHEDULE_QUESTION = re.compile(
    r"\b(?:my (?:schedule|routine|plan|appointments?)"
    r"|what(?:'s| is) (?:on |my plan |planned )?(?:for )?today"
    r"|what (?:do|have) i (?:got |have )?(?:to do |on )?today"
    r"|what(?:'s| is) next|what do i do next|anything (?:on|planned) today)\b", re.I)


_TOMORROW_QUESTION = re.compile(
    r"\b(?:what (?:do|have) i (?:got |have )?(?:on |to do )?tomorrow"
    r"|what(?:'s| is) (?:on |happening |planned )?(?:for )?tomorrow"
    r"|(?:anything|any appointments?|plans?) (?:on |for )?tomorrow"
    r"|my (?:schedule|plan|appointments?) (?:for )?tomorrow)\b", re.I)
_NEXT_EVENT_QUESTION = re.compile(
    r"\b(?:when(?:'s| is) my (?:next )?(?:appointment|check-?up|doctor'?s? visit)"
    r"|(?:next|upcoming) (?:appointment|check-?up|event|outing)"
    r"|do i have (?:an?|any) appointments?)\b", re.I)


def spoken_date(iso, today=None):
    """'2026-12-14' -> 'today' / 'tomorrow' / 'Monday 14 December'."""
    from datetime import timedelta
    day = datetime.strptime(iso, "%Y-%m-%d")
    today = (today or datetime.now()).date()
    if day.date() == today:
        return "today"
    if day.date() == today + timedelta(days=1):
        return "tomorrow"
    return f"{day:%A} {day.day} {day:%B}"


def _times(item):
    from services import memory_service
    spoken = [memory_service.spoken_time(t) for t in item["times"]]
    when = spoken[0] if len(spoken) == 1 else ", ".join(spoken[:-1]) + " and " + spoken[-1]
    if item.get("date"):
        return f"{spoken_date(item['date'])} at {when}"
    days = "" if item["days"] == "daily" else " on " + ", ".join(
        _DAY_NAMES[d] for d in item["days"].split(","))
    return f"at {when}{days}"


_DAY_NAMES = {"Mon": "Monday", "Tue": "Tuesday", "Wed": "Wednesday", "Thu": "Thursday",
              "Fri": "Friday", "Sat": "Saturday", "Sun": "Sunday"}


def _describe(item):
    parts = [item["name"]]
    if item["dose"]:
        parts.append(item["dose"])
    text = ", ".join(parts) + " " + _times(item)
    if item["instructions"]:
        text += f", {item['instructions']}"
    return text


def _next(kind=None, now=None):
    """(HH:MM, item, is_tomorrow) of the next scheduled item, or None."""
    from datetime import timedelta
    memory = _memory()
    if memory is None:
        return None
    now = now or datetime.now()
    for offset in (0, 1):
        day = now + timedelta(days=offset)
        for hhmm, item in memory.doses_on(day, kind):
            if offset or hhmm > now.strftime("%H:%M"):
                return hhmm, item, bool(offset)
    return None


def medicine_reply(now=None):
    """Read the medicine schedule back exactly. The caregiver's schedule comes
    first; voice notes are only used when there is no schedule."""
    from services import memory_service
    given = [i for i in schedule() if i["kind"] == "medicine" and not i["date"]]
    if given:
        reply = "Your family gave me this medicine schedule. " + " ".join(
            f"{_describe(i)}." for i in given)
        nxt = _next("medicine", now)
        if nxt:
            hhmm, item, tomorrow = nxt
            reply += (f" Your next one is {item['name']} at "
                      f"{memory_service.spoken_time(hhmm)}{' tomorrow' if tomorrow else ''}.")
        return reply + " If anything looks different on the label, please ask your family."
    notes = [n for n in all_notes() if n[2] == "medicine"]
    if not notes:
        return ("I do not have a medicine schedule saved. "
                "Please check with your family or your doctor.")
    _, ts, _, text = notes[-1]
    return (f"On {datetime.fromtimestamp(ts).strftime('%d %B').lstrip('0')}, I was told: "
            f"{text}. Please check the label or ask your family to be sure.")


def schedule_reply(now=None):
    """Today's schedule, or None if the caregiver has not set one."""
    from services import memory_service
    memory = _memory()
    if memory is None or not memory.schedule():
        return None
    now = now or datetime.now()
    left = [(t, i) for t, i in memory.doses_on(now) if t > now.strftime("%H:%M")]
    if not left:
        nxt = _next(now=now)
        if not nxt:
            return "There is nothing on your schedule today."
        hhmm, item, _ = nxt
        return (f"There is nothing more on your schedule today. Tomorrow starts with "
                f"{item['name']} at {memory_service.spoken_time(hhmm)}.")
    said = [f"{memory_service.spoken_time(t)}, {i['name']}"
            + (f" {i['dose']}" if i["dose"] else "")
            + (f", {i['instructions']}" if i["instructions"] else "") for t, i in left[:6]]
    return "Still to come today: " + ". ".join(said) + "."


def _say_items(pairs):
    from services import memory_service
    return ". ".join(f"{memory_service.spoken_time(t)}, {i['name']}"
                     + (f" {i['dose']}" if i["dose"] else "")
                     + (f", {i['instructions']}" if i["instructions"] else "")
                     for t, i in pairs) + "."


def tomorrow_reply(now=None):
    """Tomorrow's schedule, or None if the caregiver has not set one."""
    from datetime import timedelta
    memory = _memory()
    if memory is None or not memory.schedule():
        return None
    pairs = memory.doses_on((now or datetime.now()) + timedelta(days=1))
    if not pairs:
        return "There is nothing on your schedule for tomorrow."
    return "Tomorrow: " + _say_items(pairs[:8])


def next_event_reply(now=None):
    """The next one-off event (appointment), or None if the caregiver set none."""
    from datetime import timedelta
    from services import memory_service
    memory = _memory()
    if memory is None:
        return None
    now = now or datetime.now()
    upcoming = [i for i in memory.events(now.strftime("%Y-%m-%d"),
                                         (now + timedelta(days=366)).strftime("%Y-%m-%d"))
                if i["date"] > now.strftime("%Y-%m-%d")
                or i["times"][-1] > now.strftime("%H:%M")]
    if not upcoming:
        return ("I do not have any appointments saved. "
                "Your family can add them on the caregiver page.")
    i = upcoming[0]
    reply = (f"Your next appointment is {i['name']}, {spoken_date(i['date'], now)} at "
             f"{memory_service.spoken_time(i['times'][0])}")
    if i["instructions"]:
        reply += f", {i['instructions']}"
    return reply + "."


def prompt_lines():
    """Lines for Gemini's system prompt."""
    lines = [
        "You cannot save notes, set alarms or give reminders yourself. Never say you "
        "have noted, saved or will remind the user of something. If they want something "
        "saved, ask them to say: remember that, followed by what to remember."]
    from datetime import timedelta
    today = datetime.now()
    lines.append(f"Today is {today:%A} {today.day} {today:%B %Y}.")
    items = schedule()
    repeating = [i for i in items if not i["date"]]
    soon = [i for i in items if i["date"] and today.strftime("%Y-%m-%d") <= i["date"]
            <= (today + timedelta(days=60)).strftime("%Y-%m-%d")][:30]
    if repeating or soon:
        lines.append("The user's schedule, set by their family. It is correct and up to "
                     "date. If the user remembers it differently, gently say what the "
                     "family's schedule says and suggest checking with them. Never change, "
                     "work out or add to medicine details:")
        lines += [f"- {'Medicine' if i['kind'] == 'medicine' else 'Activity'}: {_describe(i)}"
                  for i in repeating]
    if soon:
        lines.append("Appointments and other one-off events coming up:")
        lines += [f"- {i['date']} ({datetime.strptime(i['date'], '%Y-%m-%d'):%A}): {_describe(i)}"
                  for i in soon]
    notes = all_notes()[-MAX_IN_PROMPT:]
    if notes:
        lines.append("Things you were told in the past (newer ones already replace older "
                     "ones). Use them when relevant. Never work out or change anything "
                     "about medicine: repeat it exactly, say you were told it, and "
                     "suggest checking with family:")
        lines += [f"- {datetime.fromtimestamp(ts):%d %b %Y}: {text}" for _, ts, _, text in notes]
    return lines
