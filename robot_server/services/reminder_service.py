"""Spoken reminders for the caregiver's schedule.

"It's 8 PM. It's time for your medicine: Metformin, 500 mg, after food."

The words come only from the schedule and diary in the memory database, never
from Gemini. run_piper.py asks due() while it is waiting for speech, then
speaks the lines from take(). Each item is said once. If PIPER was busy or off,
it is still said up to LATE_S late, and after that it is skipped.
"""
import time
from datetime import datetime

from config import REMINDERS
from services import house_service, memory_service

LATE_S = 600            # how late a reminder may still be spoken
CHECK_EVERY_S = 15
RECENT_DOSE_S = 7200    # a medicine noted this recently is mentioned

_done = set()           # (date, HH:MM, name) already said
_checked = 0.0
_is_due = False


def _waiting(now):
    """[(HH:MM, item)] that should be said now and haven't been."""
    if not REMINDERS or not memory_service.available():
        return []
    out = []
    for hhmm, item in memory_service.memory.doses_on(now):
        hour, minute = map(int, hhmm.split(":"))
        late = (now - now.replace(hour=hour, minute=minute, second=0, microsecond=0)).total_seconds()
        if 0 <= late <= LATE_S and (now.date(), hhmm, item["name"]) not in _done:
            out.append((hhmm, item))
    return out


def due():
    """Cheap enough to call for every block of microphone audio."""
    global _checked, _is_due
    if house_service.waiting():          # e.g. the unattended-stove warning
        return True
    if time.monotonic() - _checked >= CHECK_EVERY_S:
        _checked = time.monotonic()
        try:
            _is_due = bool(_waiting(datetime.now()))
        except Exception as e:                    # noqa: BLE001  never stop the voice chat
            print(f"[reminders] could not check the schedule: {e}")
            _is_due = False
    return _is_due


def _named(item):
    return ", ".join(p for p in (item["name"], item["dose"], item["instructions"]) if p)


def take(now=None):
    """The reminders to speak now; they are marked as said."""
    global _is_due
    _is_due = False
    house = house_service.take()         # house safety lines go first
    for line in house:
        memory_service.remember_announcement(line)
    try:
        now = now or datetime.now()
        waiting = _waiting(now)
        lines = list(house)
        for hhmm in sorted({t for t, _ in waiting}):
            items = [i for t, i in waiting if t == hhmm]
            _done.update((now.date(), hhmm, i["name"]) for i in items)
            opening = f"It's {memory_service.spoken_time(hhmm)}."
            medicines = [_named(i) for i in items if i["kind"] == "medicine"]
            if medicines:
                line = f"{opening} It's time for your medicine: {'; and '.join(medicines)}."
                stamp = int(now.timestamp())
                taken = memory_service.diary.events_between(
                    "medication", stamp - RECENT_DOSE_S, stamp + 1)
                if taken:
                    at = memory_service.spoken_time(
                        datetime.fromtimestamp(taken[-1][0]).strftime("%H:%M"))
                    line += (f" I have a note that you took medicine at {at}. If that was "
                             "this one, please don't take it again.")
                else:
                    line += " If you have already taken it, please don't take it again."
                memory_service.medicine_reminder_given(stamp)
                lines.append(line)
            for item in items:
                if item["kind"] != "medicine":
                    lines.append(f"{opening} It's time for {_named(item)}.")
        for line in lines[len(house):]:
            memory_service.remember_announcement(line)
        return lines
    except Exception as e:                        # noqa: BLE001
        print(f"[reminders] could not remind: {e}")
        return house


def describe():
    if not REMINDERS:
        return "off (REMINDERS=off)"
    return "on" if memory_service.available() else "off - no memory database"
