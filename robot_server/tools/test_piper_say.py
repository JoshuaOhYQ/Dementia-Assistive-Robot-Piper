"""
Test Piper on the laptop speaker - no ESP32 needed.

Uses the robot's real text-to-speech code (services/piper_service.py):
the same voice and the same text clean-up, played on this laptop.

    python tools\test_piper_say.py                       # type sentences, Enter to hear them
    python tools\test_piper_say.py "Good morning, did you sleep well?"
    python tools\test_piper_say.py --save hello.wav "Hello there"

Type 'quit' or press Ctrl+C to stop.
"""
import sys as _sys, pathlib as _pl  # run from the robot_server folder's code
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1]))

import argparse
import os
import time

# Play on this laptop, whatever .env says. Must be set before
# piper_service reads config.py.
os.environ["SPEAKER_SOURCE"] = "local"

from playsound3 import playsound            # noqa: E402
from services import piper_service as ps     # noqa: E402

DEFAULT_FILE = os.path.join(ps.SERVER_DIR, "test_piper_say.wav")


def say(text, filename):
    cleaned = ps.prepare_for_speech(text)
    if not cleaned:
        print("   (nothing left to say after clean-up)")
        return
    if cleaned != text.strip():
        print(f"   after clean-up: \"{cleaned}\"")

    t0 = time.perf_counter()
    ps.generate_audio(cleaned, filename)
    made = time.perf_counter() - t0

    import wave
    with wave.open(filename) as w:
        seconds = w.getnframes() / w.getframerate()

    print(f"   made {seconds:.1f} s of speech in {made:.2f} s - playing...")
    playsound(filename)


def main():
    ap = argparse.ArgumentParser(description="Hear Piper say a sentence on the laptop")
    ap.add_argument("text", nargs="*", help="what to say (leave out to type sentences)")
    ap.add_argument("--save", default=DEFAULT_FILE, help="where to save the audio")
    args = ap.parse_args()

    if args.text:
        say(" ".join(args.text), args.save)
        return

    print("Type a sentence and press Enter. 'quit' to stop.")
    while True:
        try:
            text = input("\nSay: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if text.lower() in {"quit", "exit"}:
            break
        if text:
            say(text, args.save)


if __name__ == "__main__":
    main()
