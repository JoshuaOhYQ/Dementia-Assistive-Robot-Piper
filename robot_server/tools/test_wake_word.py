r"""
Check the wake-word model (openWakeWord) on its own.

Live, with the robot's ESP32 mic:
    python tools\test_wake_word.py
Say the wake phrase from different distances; it prints the score live
and "WAKE" each time it would wake. Ctrl+C to stop.

On saved recordings (no ESP32 needed):
    python tools\test_wake_word.py range_test
Prints each file's highest score, e.g. to check a TV recording never wakes it.

Close run_piper.py first (only one program can receive the ESP32 audio).
"""
import sys as _sys, pathlib as _pl  # run from the robot_server folder's code
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1]))

import sys
import time
import wave
from pathlib import Path

import numpy as np

from config import WAKE_MODEL, WAKE_THRESHOLD
from services.wake_word_service import WakeWord, wake_phrase


def score_file(ww, path):
    with wave.open(str(path)) as w:
        rate, ch = w.getframerate(), w.getnchannels()
        x = np.frombuffer(w.readframes(w.getnframes()), "<i2").reshape(-1, ch)[:, 0]
    if rate != 16000:
        from scipy.signal import resample_poly
        x = (resample_poly(x / 32768.0, 16000, rate).clip(-1, 1) * 32767).astype(np.int16)
    ww.reset()
    best, wakes = 0.0, 0
    for i in range(0, len(x) - 1280, 1280):
        woke = ww(x[i:i + 1280])
        best = max(best, ww.last_score)
        if woke:
            wakes += 1
            ww.reset()
    return best, wakes


def live(ww):
    from services import whisper_service as ws
    print(f'Say "{wake_phrase()}". Threshold {WAKE_THRESHOLD}. Ctrl+C to stop.\n')
    with ws._open_mic(flush=True) as read_block:
        ww.reset()
        last = 0.0
        while True:
            block = read_block()
            if block is None:
                continue
            woke = ww(block)
            if woke:
                print(f"\nWAKE  (score {ww.last_score:.2f})  {time.strftime('%H:%M:%S')}")
                ww.reset()
            elif time.time() - last > 0.2:
                last = time.time()
                bars = int(ww.last_score * 30)
                print(f"\rscore {ww.last_score:.2f} |{'#' * bars}{' ' * (30 - bars)}|", end="", flush=True)


def main():
    print(f"Loading wake-word model '{WAKE_MODEL}'...")
    ww = WakeWord()
    if len(sys.argv) > 1:
        files = []
        for p in map(Path, sys.argv[1:]):
            files += sorted(p.rglob("*.wav")) if p.is_dir() else [p]
        for f in files:
            best, wakes = score_file(ww, f)
            print(f"{f}: highest score {best:.2f}, would wake {wakes} time(s)")
        return
    try:
        live(ww)
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
