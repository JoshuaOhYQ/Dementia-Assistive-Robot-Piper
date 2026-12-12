r"""
Test Whisper on saved recordings - no ESP32 or microphone needed.

Uses the robot's real speech-to-text code (services/whisper_service.py), so
the result is what the robot would hear from the same audio.

    python tools\test_whisper_file.py range_test
    python tools\test_whisper_file.py range_test\quiet_bedroom\2m_try1.wav
    python tools\test_whisper_file.py range_test --model small.en
    python tools\test_whisper_file.py range_test --expect "Hey Jarvis, what's the weather like today?"

--model     try another Whisper model on the same audio (default: WHISPER_MODEL in .env)
--expect    the sentence that was said: prints how many words Whisper got right
"""
import sys as _sys, pathlib as _pl  # run from the robot_server folder's code
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1]))

import argparse
import os
import re
import sys
import time
from pathlib import Path


def words(text):
    return re.sub(r"[^a-z0-9' ]", " ", text.lower()).split()


def word_accuracy(said, heard):
    """Share of the words said that Whisper got right (1 - word error rate)."""
    a, b = words(said), words(heard)
    prev = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] != b[j - 1]))
        prev = cur
    return max(0.0, 1 - prev[-1] / max(1, len(a)))


def find_wavs(paths):
    files = []
    for p in map(Path, paths):
        if p.is_dir():
            files += sorted(p.rglob("*.wav"))
        elif p.suffix.lower() == ".wav" and p.exists():
            files.append(p)
        else:
            print(f"Skipping {p}: not a .wav file or folder")
    return files


def main():
    ap = argparse.ArgumentParser(description="Run Whisper on saved .wav files")
    ap.add_argument("paths", nargs="+", help=".wav files or folders of them")
    ap.add_argument("--model", help="Whisper model to try, e.g. base.en, small.en")
    ap.add_argument("--expect", help="the sentence that was said, to score the words")
    args = ap.parse_args()

    # Must be set before whisper_service reads config.py
    if args.model:
        os.environ["WHISPER_MODEL"] = args.model

    from config import WAKE_ENGINE, WHISPER_MODEL
    from services import whisper_service as ws

    files = find_wavs(args.paths)
    if not files:
        sys.exit("No .wav files found.")

    print(f"Loading Whisper '{WHISPER_MODEL}'...")
    t0 = time.perf_counter()
    ws._load_model()
    print(f"Loaded in {time.perf_counter() - t0:.1f} s\n")

    scores, times = [], []
    for f in files:
        t0 = time.perf_counter()
        text = ws.transcribe_audio(str(f))
        took = time.perf_counter() - t0
        times.append(took)

        line = f"{f}\n   heard: \"{text}\"\n   {took:.2f} s, confidence {ws.last_confidence:.2f}"
        if args.expect:
            acc = word_accuracy(args.expect, text)
            scores.append(acc)
            line += f", {acc:.0%} of words right"
        if WAKE_ENGINE == "openwakeword":
            from services.wake_word_service import wake_phrase
            phrase = wake_phrase().lower()
            found = all(w in text.lower() for w in phrase.split())
        else:
            phrase, found = "hey", ws.extract_wake_word_command(text) is not None
        line += f", '{phrase}' in text" if found else f", no '{phrase}' in text"
        print(line + "\n")

    print(f"{len(files)} file(s) with '{WHISPER_MODEL}': "
          f"average {sum(times) / len(times):.2f} s each"
          + (f", {sum(scores) / len(scores):.0%} of words right" if scores else ""))


if __name__ == "__main__":
    main()
