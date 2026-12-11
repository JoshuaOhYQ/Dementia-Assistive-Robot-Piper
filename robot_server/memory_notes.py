"""See or change what PIPER remembers (all kept in piper_diary.db).

    python memory_notes.py                              list the notes
    python memory_notes.py add "my daughter is Mei"     add a note
    python memory_notes.py delete 3                     delete note number 3
    python memory_notes.py today                        today's conversation
    python memory_notes.py day 2026-12-10               another day's conversation

Restart PIPER (or leave it quiet for 10 minutes) after a change.
"""

import sys
from datetime import datetime

from services import memory_service
from services import notes_service as notes


def main(args):
    if not memory_service.available():
        print(f"Memory is {memory_service.describe_memory()}")
        return
    if not args or args == ["list"]:
        rows = notes.all_notes()
        for note_id, ts, kind, text in rows:
            print(f"{note_id:>3}  {datetime.fromtimestamp(ts):%d %b %Y %H:%M}  [{kind}] {text}")
        if not rows:
            print("No notes saved yet.")
    elif args[0] == "add" and len(args) > 1:
        print("Saved:", notes.add(" ".join(args[1:]))[0])
    elif args[0] == "delete" and len(args) == 2 and args[1].isdigit():
        print("Deleted." if notes.delete(int(args[1])) else "No note with that number.")
    elif args[0] == "today" or (args[0] == "day" and len(args) == 2):
        rows = memory_service.memory.transcript(args[1] if len(args) == 2 else None)
        for ts, speaker, text, _route in rows:
            who = "User " if speaker == "person" else "PIPER"
            print(f"{datetime.fromtimestamp(ts):%H:%M}  {who}: {text}")
        if not rows:
            print("Nothing was said that day.")
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
