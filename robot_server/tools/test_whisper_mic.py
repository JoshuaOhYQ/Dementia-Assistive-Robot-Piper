"""
Test Whisper with your voice on the laptop microphone - no ESP32 needed.

Uses the robot's real listening code (services/whisper_service.py): the
same speech detection, noise filter and Whisper settings, but on this
laptop's microphone.

    python tools\test_whisper_mic.py                          # speak, see what Whisper heard
    python tools\test_whisper_mic.py --model small.en         # try another model
    python tools\test_whisper_mic.py --expect "Hey Jarvis, what time is it?"
    python tools\test_whisper_mic.py --save my_voice          # keep each phrase as a .wav
    python tools\test_whisper_mic.py --vad                    # watch speech detection live

Saved phrases can be run again later with test_whisper_file.py.
Press Ctrl+C to stop.
"""
import sys as _sys, pathlib as _pl  # run from the robot_server folder's code
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1]))

import argparse
import os
import time
import wave
from pathlib import Path

import numpy as np

from test_whisper_file import word_accuracy


def wake_phrase_in(text):
    """True if the current wake phrase ("Hey Jarvis", or "Hey" in text mode) is in text."""
    from config import WAKE_ENGINE
    from services import whisper_service as ws
    if WAKE_ENGINE == "openwakeword":
        from services.wake_word_service import wake_phrase
        return all(w in text.lower() for w in wake_phrase().lower().split())
    return ws.extract_wake_word_command(text) is not None

SERVER_DIR = Path(__file__).resolve().parents[1]


def save_wav(audio, path, sample_rate):
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm.tobytes())


def main():
    ap = argparse.ArgumentParser(description="Run Whisper on the laptop microphone")
    ap.add_argument("--model", help="Whisper model to try, e.g. base.en, small.en")
    ap.add_argument("--expect", help="the sentence you will say, to score the words")
    ap.add_argument("--save", metavar="FOLDER",
                    help="save each phrase as a .wav in this folder (inside robot_server)")
    ap.add_argument("--vad", action="store_true",
                    help="show the live speech probability (0-1) while listening")
    args = ap.parse_args()

    # Laptop mic whatever .env says. Must be set before config.py is read.
    os.environ["MIC_SOURCE"] = "local"
    if args.model:
        os.environ["WHISPER_MODEL"] = args.model

    from config import WHISPER_MODEL
    from services import whisper_service as ws

    ws.DEBUG_VAD = args.vad
    print(f"Microphone: {ws.describe_mic()}")
    if args.vad:
        print(f"Speech starts at {ws.START_PROB}, continues above {ws.CONTINUE_PROB}")
    print(f"Loading Whisper '{WHISPER_MODEL}'...")
    t0 = time.perf_counter()
    ws._load_model()
    print(f"Loaded in {time.perf_counter() - t0:.1f} s")

    save_dir = SERVER_DIR / args.save if args.save else None
    if args.expect:
        print(f'Say: "{args.expect}"')
    print("Speak when ready. Ctrl+C to stop.\n")

    count = 0
    scores = []
    try:
        while True:
            audio, stats = ws.record_utterance(start_timeout=60)
            if audio is None:
                continue

            count += 1
            print(
                f"   {stats['seconds']} s of audio, {stats['level_dbfs']} dBFS, "
                f"{stats['snr_db']} dB above room, {stats['speech_ratio']:.0%} speech"
            )
            if not stats["accepted"]:
                print(f"   the robot would ignore this: {stats['reason']}")

            if save_dir:
                path = save_dir / f"phrase_{time.strftime('%H%M%S')}.wav"
                save_wav(audio, path, ws.SAMPLE_RATE)
                print(f"   saved {path.relative_to(SERVER_DIR)}")

            t0 = time.perf_counter()
            text = ws.transcribe_audio(audio)
            took = time.perf_counter() - t0

            print(f'   heard: "{text}"')
            line = f"   {took:.2f} s, confidence {ws.last_confidence:.2f}"
            if wake_phrase_in(text):
                line += ", wake word heard"
            if args.expect:
                score = word_accuracy(args.expect, text)
                scores.append(score)
                line += f", {score:.0%} of words right"
            print(line + "\n")

    except KeyboardInterrupt:
        print()
        if scores:
            print(f"{count} phrase(s), average {sum(scores) / len(scores):.0%} of words right")
        print("Stopped.")


if __name__ == "__main__":
    main()
