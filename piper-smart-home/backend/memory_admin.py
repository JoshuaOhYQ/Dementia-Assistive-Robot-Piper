"""Caregiver tool for PIPER's conversational memory. Works on the real piper_diary.db.

    python memory_admin.py facts                          list what PIPER knows
    python memory_admin.py set daughter "Mei, visits on Sundays"
    python memory_admin.py forget daughter
    python memory_admin.py today                          today's conversation
    python memory_admin.py today 2026-11-29               another day
    python memory_admin.py repeats                        questions asked 2+ times today
    python memory_admin.py purge 30                       delete conversation older than 30 days

Only facts added here go into PIPER's prompt as facts. Nothing the person says
becomes a fact by itself.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime

from diary import Diary
from memory import Memory


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("facts")
    s = sub.add_parser("set"); s.add_argument("key"); s.add_argument("value")
    f = sub.add_parser("forget"); f.add_argument("key")
    t = sub.add_parser("today"); t.add_argument("day", nargs="?")
    sub.add_parser("repeats")
    p = sub.add_parser("purge"); p.add_argument("days", type=int)
    ap.add_argument("--db", help="database file (default: config.DB_PATH)")
    args = ap.parse_args(argv)

    diary = Diary(args.db)
    mem = Memory.for_diary(diary)
    print(f"  database: {diary.path}\n")

    if args.cmd == "facts":
        rows = mem.facts()
        for key, value in rows:
            print(f"  {key.replace('_', ' '):18} {value}")
        if not rows:
            print('  (none yet)  e.g.  python memory_admin.py set daughter "Mei, visits on Sundays"')
    elif args.cmd == "set":
        mem.set_fact(args.key, args.value)
        print(f"  saved: {args.key} = {args.value}")
    elif args.cmd == "forget":
        print("  removed" if mem.forget_fact(args.key) else "  no such fact")
    elif args.cmd == "today":
        rows = mem.transcript(args.day)
        for ts, speaker, text, route in rows:
            who = "Person" if speaker == "person" else "PIPER "
            tag = f"   [{route}]" if route and route != "chat" else ""
            print(f"  {datetime.fromtimestamp(ts).strftime('%H:%M')}  {who}: {text}{tag}")
        if not rows:
            print("  (nothing said that day)")
    elif args.cmd == "repeats":
        rows = mem.repeats_today()
        for n, text in rows:
            print(f"  {n:3}x  {text}")
        if not rows:
            print("  nothing repeated today")
    elif args.cmd == "purge":
        print(f"  deleted {mem.forget_older_than(args.days)} lines")
    diary._conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
