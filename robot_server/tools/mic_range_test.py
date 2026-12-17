"""
PIPER - real-room microphone test: how far away, and in how much noise,
does the INMP441 still hear you, and does Whisper get the words right?

It uses exactly the same listening code as run_piper.py
(services/whisper_service.py), so the results match what the robot does.

    python tools\mic_range_test.py --condition "quiet bedroom"
    python tools\mic_range_test.py --condition "fan on"
    python tools\mic_range_test.py --condition "TV on"

Close run_piper.py first (only one program can receive the ESP32 audio).

What happens:
  1. Stay quiet for 5 s: it measures the room noise.
  2. At each distance it asks you to stand there, press Enter and say the
     test phrase once, at normal loudness, facing the robot.
  3. Each try is saved as a .wav in range_test/ and added to
     range_test_results.csv (the same file for every run, so you can compare
     rooms in Excel).
  4. At the end it prints a summary and the MIN_LEVEL_DBFS value to put in
     .env so PIPER only listens to people within --max-distance.

Measure distances from the microphone with a tape measure, with the ESP32
and mic fixed where they sit on the robot.
"""
import sys as _sys, pathlib as _pl  # run from the robot_server folder's code
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1]))

import argparse
import csv
import os
import re
import time
import wave
from datetime import datetime

import numpy as np

from config import MIC_SOURCE
from services import esp32_mic_receiver as esp32_mic
from services import whisper_service as ws

DEFAULT_PHRASE = "Hey Jarvis, what's the weather like today?"


def words(text):
    return re.sub(r"[^a-z0-9' ]", " ", text.lower()).split()


def word_accuracy(said, heard):
    """Share of the words said that Whisper got right (1 - word error rate)."""
    a, b = words(said), words(heard)
    d = np.zeros((len(a) + 1, len(b) + 1), dtype=int)
    d[:, 0] = range(len(a) + 1)
    d[0, :] = range(len(b) + 1)
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            d[i, j] = min(d[i - 1, j] + 1, d[i, j - 1] + 1,
                          d[i - 1, j - 1] + (a[i - 1] != b[j - 1]))
    return max(0.0, 1 - d[-1, -1] / max(1, len(a)))


def save_wav(path, audio):
    pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2")
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(ws.SAMPLE_RATE)
        w.writeframes(pcm.tobytes())


def wait_for_esp32():
    esp32_mic.start()
    if esp32_mic.is_connected():
        return
    print(f"Waiting for the ESP32 to connect to {esp32_mic.server_address()} ...")
    while not esp32_mic.is_connected():
        time.sleep(0.2)


def main():
    p = argparse.ArgumentParser(description="INMP441 distance / noise test")
    p.add_argument("--condition", required=True,
                   help='the room, e.g. "quiet bedroom", "fan on", "TV on"')
    p.add_argument("--distances", default="0.5,1,2,3,4", help="metres, comma separated")
    p.add_argument("--repeats", type=int, default=2, help="tries per distance")
    p.add_argument("--phrase", default=DEFAULT_PHRASE, help="what you will say each time")
    p.add_argument("--max-distance", type=float, default=2.0,
                   help="PIPER should listen to people up to this far away")
    p.add_argument("--listen-s", type=float, default=10,
                   help="seconds to wait for you to start speaking")
    p.add_argument("--no-words", action="store_true", help="skip Whisper (faster)")
    p.add_argument("--out", default="range_test")
    p.add_argument("--csv", default="range_test_results.csv")
    args = p.parse_args()

    print(f"Microphone: {ws.describe_mic()}")
    if MIC_SOURCE == "esp32":
        wait_for_esp32()

    if not args.no_words:
        print("Loading Whisper...")
        ws._load_model()

    print("\nStep 1: stay quiet for 5 seconds (leave any fan or TV as it is).")
    noise = ws.measure_room_noise(5.0)
    if noise is None:
        print("No audio arrived - check the ESP32 connection and try again.")
        return
    noise = round(noise, 1)
    print(f"   room noise: {noise:.1f} dBFS")

    folder = os.path.join(args.out, re.sub(r"[^A-Za-z0-9_-]+", "_", args.condition))
    os.makedirs(folder, exist_ok=True)
    new_file = not os.path.exists(args.csv)
    f = open(args.csv, "a", newline="")
    out = csv.writer(f)
    if new_file:
        out.writerow(["time", "condition", "distance_m", "try", "room_noise_dbfs",
                      "detected", "passes_noise_check", "reason", "speech_dbfs",
                      "above_noise_db", "speech_share", "seconds", "heard",
                      "confidence", "word_accuracy", "file"])

    results = []
    distances = [float(x) for x in args.distances.split(",")]
    print(f"\nStep 2: at each distance, press Enter, then say:\n   \"{args.phrase}\"\n")

    for dist in distances:
        for attempt in range(1, args.repeats + 1):
            input(f"[{dist:g} m, try {attempt}] Stand {dist:g} m from the mic, "
                  "press Enter, then speak... ")
            audio, stats = ws.record_utterance(start_timeout=args.listen_s)
            now = datetime.now().isoformat(timespec="seconds")
            row = {"distance": dist, "detected": audio is not None}

            if audio is None:
                print("   NOT DETECTED: no speech heard")
                out.writerow([now, args.condition, dist, attempt, noise, "no"] + [""] * 10)
            else:
                path = os.path.join(folder, f"{dist:g}m_try{attempt}.wav")
                save_wav(path, audio)
                heard, conf, acc = "", None, None
                if not args.no_words:
                    heard = ws.transcribe_audio(audio)
                    conf = ws.last_confidence
                    acc = word_accuracy(args.phrase, heard)

                check = "passes" if stats["accepted"] else f"would be IGNORED ({stats['reason']})"
                above = ("n/a" if stats["snr_db"] is None else f"{stats['snr_db']:.1f} dB")
                print(f"   heard {stats['seconds']:.1f} s at {stats['level_dbfs']:.1f} dBFS, "
                      f"{above} above the room, {stats['speech_ratio']:.0%} speech - {check}")
                if not args.no_words:
                    print(f"   Whisper: \"{heard}\"  ({acc:.0%} of words right, "
                          f"confidence {conf:.2f})")
                row.update(accepted=stats["accepted"], level=stats["level_dbfs"],
                           snr=stats["snr_db"], acc=acc)
                out.writerow([now, args.condition, dist, attempt, noise, "yes",
                              "yes" if stats["accepted"] else "no", stats["reason"],
                              stats["level_dbfs"], stats["snr_db"], stats["speech_ratio"],
                              stats["seconds"], heard,
                              "" if conf is None else round(conf, 2),
                              "" if acc is None else round(acc, 2), path])
            f.flush()
            results.append(row)
    f.close()

    print(f"\nSummary - {args.condition} (room noise {noise:.1f} dBFS)")
    header = f"{'distance':>9} {'heard':>7} {'speech dBFS':>12} {'above room':>11}"
    print(header + ("" if args.no_words else f" {'words right':>12}"))
    for dist in distances:
        rs = [r for r in results if r["distance"] == dist]
        ok = [r for r in rs if r.get("accepted")]
        lv = [r["level"] for r in rs if r.get("level") is not None]
        sn = [r["snr"] for r in rs if r.get("snr") is not None]
        ac = [r["acc"] for r in rs if r.get("acc") is not None]
        line = (f"{dist:>8g}m {len(ok):>3}/{len(rs):<3} "
                f"{np.mean(lv) if lv else float('nan'):>12.1f} "
                f"{np.mean(sn) if sn else float('nan'):>11.1f}")
        print(line + ("" if args.no_words or not ac else f" {np.mean(ac):>11.0%}"))

    near = [r["level"] for r in results
            if r.get("level") is not None and r["distance"] <= args.max_distance]
    far = [r["level"] for r in results
           if r.get("level") is not None and r["distance"] > args.max_distance]
    if near:
        limit = round(min(near) - 3)
        print(f"\nTo make PIPER ignore voices beyond {args.max_distance:g} m, add this "
              f"line to .env:\n   MIN_LEVEL_DBFS={limit}")
        if far and max(far) >= limit:
            print(f"   Note: a try beyond {args.max_distance:g} m reached {max(far):.1f} dBFS, "
                  "so it would still be heard. Loudness alone can't fully separate these "
                  "distances; repeat the test speaking at a steady volume.")
    print(f"\nSaved: {args.csv} and the recordings in {folder}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped.")
