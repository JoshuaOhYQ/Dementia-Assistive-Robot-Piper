"""See or change what PIPER remembers.

    python memory_notes.py                              list everything
    python memory_notes.py add "my daughter is Mei"     add a note
    python memory_notes.py delete 3                     delete note number 3

Restart PIPER (or leave it quiet for 10 minutes) after a change.
"""

import sys
from datetime import datetime

from services import notes_service as notes


def main(args):
    if not args or args == ["list"]:
        rows = notes.all_notes()
        for note_id, ts, kind, text in rows:
            print(f"{note_id:>3}  {datetime.fromtimestamp(ts):%d %b %Y %H:%M}  [{kind}] {text}")
        if not rows:
            print("Nothing saved yet.")
    elif args[0] == "add" and len(args) > 1:
        print("Saved:", notes.add(" ".join(args[1:]))[0])
    elif args[0] == "delete" and len(args) == 2 and args[1].isdigit():
        print("Deleted." if notes.delete(int(args[1])) else "No note with that number.")
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
