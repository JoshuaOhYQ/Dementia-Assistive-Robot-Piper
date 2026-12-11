"""Type to Piper and read the reply: a quick check of the memory link.

    python try_memory_chat.py          # throwaway database (safe)
    python try_memory_chat.py --real   # the real piper_diary.db

The text goes through the same path as the voice chat (diary, then local
commands, then Gemini), just without the mic and speaker. Needs GEMINI_API_KEY
in .env for normal chat. Delete this file when you're done.

Commands:
    /prompt        show the memory part of Gemini's system prompt
    /log           show today's saved conversation
    /facts         list caregiver facts
    /fact k = v    add a caregiver fact, e.g.  /fact daughter = Mei, visits Sundays
    /new           start a new Gemini chat (it re-reads memory)
    /quit          exit
"""
import os
import sys
import tempfile
from pathlib import Path

REAL = "--real" in sys.argv
if not REAL:
    TMP = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    os.environ["PIPER_DB"] = str(Path(TMP.name) / "try_memory_chat.db")
    os.environ["PIPER_NOTES_DB"] = str(Path(TMP.name) / "try_notes.db")

from chatbot import gemini_service as gs  # noqa: E402
from services import memory_service as ms  # noqa: E402


def show(rows, empty="(nothing yet)"):
    print("\n".join(rows) if rows else empty)


def main():
    print(f"Memory: {ms.describe_memory()}")
    if not ms.available():
        return
    print("Throwaway database." if not REAL else "REAL database: what you type is saved.")
    print("Type a message, or /prompt /log /facts /fact k = v /new /quit\n")

    while True:
        try:
            text = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not text:
            continue
        if text == "/quit":
            break
        if text == "/prompt":
            show([ms.prompt_block().strip()], "(empty: no facts and no recent conversation)")
        elif text == "/log":
            show([f"{r[1]:>6}: {r[2]}" for r in ms.memory.transcript()])
        elif text == "/facts":
            show([f"{k}: {v}" for k, v in ms.memory.facts()])
        elif text.startswith("/fact "):
            key, _, value = text[6:].partition("=")
            if not value.strip():
                print("Use: /fact key = value")
                continue
            ms.memory.set_fact(key.strip(), value.strip())
            gs.chat = None          # so Gemini hears about it on the next message
            print("Saved. Gemini will see it on your next message.")
        elif text == "/new":
            gs.chat = None
            print("New chat: Gemini will re-read memory on your next message.")
        else:
            print("Piper: ", end="", flush=True)
            for piece in gs.stream_gemini(text):
                print(piece, end="", flush=True)
            print()
        print()

    if not REAL:
        conn = getattr(ms.diary, "_conn", None)
        if conn is not None:
            conn.close()        # Windows can't delete an open database file
        TMP.cleanup()


if __name__ == "__main__":
    main()
