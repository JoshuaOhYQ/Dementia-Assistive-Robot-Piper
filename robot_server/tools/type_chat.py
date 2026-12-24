"""
Talk to PIPER by typing - no microphone, no speaker, no ESP32.

Same brain as the voice robot: Gemini, the memory database (piper_diary.db),
notes, the caregiver schedule, the local commands and the smart house
(lights / fan / stove go to server.py, like the voice robot). Only Whisper (ears)
and Piper TTS (voice) are left out, so a wrong answer here is a memory or
Gemini problem, not a hearing problem.

    cd robot_server
    python tools\type_chat.py

Type 'quit' or press Ctrl+C to stop. Everything is saved like a real chat.
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import threading                                       # noqa: E402
import time                                            # noqa: E402

from chatbot.gemini_service import ask_gemini          # noqa: E402
from services import house_service                     # noqa: E402
from services.memory_service import describe_memory    # noqa: E402

print("Memory :", describe_memory())
print("House  :", house_service.describe())
print("Type to PIPER. 'quit' to stop.\n")


fall_open = False       # the next typed line answers "Do you need help?"


def _announce():
    """Print what the house wants PIPER to say (stove warning, cut-off)."""
    while True:
        if house_service.waiting():
            question = house_service.take_fall()
            if question:
                global fall_open
                fall_open = True
                print(f"\n[PIPER asks after a FALL alert]: {question['text']}\nYou  : ", end="", flush=True)
            for line in house_service.take():
                print(f"\n[PIPER says by itself]: {line}\nYou  : ", end="", flush=True)
        time.sleep(1)


threading.Thread(target=_announce, daemon=True).start()
while True:
    try:
        text = input("You  : ").strip()
    except (EOFError, KeyboardInterrupt):
        break
    if not text:
        continue
    if text.lower() in ("quit", "exit"):
        break
    if fall_open:
        say, fall_open = house_service.answer_fall(text)
        print("PIPER:", say or "(the alert has already ended)", "\n")
        continue
    print("PIPER:", ask_gemini(text), "\n")
