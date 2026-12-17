r"""
Compare two ways of turning speech into text, on the same recordings:

  A. Whisper on this laptop (what the robot uses now)
  B. Gemini, given the audio directly ("idea 5")

    python tools\test_gemini_audio.py range_test
    python tools\test_gemini_audio.py range_test --expect "Hey Jarvis, what's the weather like today?"
    python tools\test_gemini_audio.py range_test\fan_on --csv my_results.csv

Needs GEMINI_API_KEY in .env (each file is one Gemini request).
--expect   the sentence that was said: scores how many words each got right
--delay    seconds between Gemini requests (default 4, to stay under the free limit)

Results are added to gemini_vs_whisper.csv so you can compare in Excel.
"""
import sys as _sys, pathlib as _pl  # run from the robot_server folder's code
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1]))

import argparse
import csv
import io
import os
import re
import sys
import time
import wave
from datetime import datetime
from pathlib import Path

GEMINI_PROMPT = (
    "Transcribe exactly what the person says in this recording. "
    "They are speaking to a home companion robot, possibly in Malaysian English. "
    "Write only the words they say, with normal punctuation. "
    "If there is no speech, write nothing."
)


def words(text):
    return re.sub(r"[^a-z0-9' ]", " ", text.lower()).split()


def word_accuracy(said, heard):
    """Share of the words said that were got right (1 - word error rate)."""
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


def as_wav_bytes(path):
    """The file as 16-bit WAV bytes (rewritten if it isn't already)."""
    with wave.open(str(path)) as w:
        if w.getsampwidth() == 2:
            return Path(path).read_bytes()
        rate, ch, frames = w.getframerate(), w.getnchannels(), w.readframes(w.getnframes())
    import numpy as np
    x = np.frombuffer(frames, dtype=f"<i{w.getsampwidth()}").astype(np.float32)
    x = x / float(2 ** (8 * w.getsampwidth() - 1))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as o:
        o.setnchannels(ch); o.setsampwidth(2); o.setframerate(rate)
        o.writeframes((x.clip(-1, 1) * 32767).astype("<i2").tobytes())
    return buf.getvalue()


def gemini_transcribe(client, model, path):
    from google.genai import types
    response = client.models.generate_content(
        model=model,
        contents=[types.Part.from_bytes(data=as_wav_bytes(path), mime_type="audio/wav"),
                  GEMINI_PROMPT],
        config=types.GenerateContentConfig(temperature=0),
    )
    return (response.text or "").strip()


def main():
    ap = argparse.ArgumentParser(description="Whisper vs Gemini speech-to-text")
    ap.add_argument("paths", nargs="+", help=".wav files or folders of them")
    ap.add_argument("--expect", help="the sentence that was said")
    ap.add_argument("--delay", type=float, default=4.0, help="seconds between Gemini calls")
    ap.add_argument("--csv", default="gemini_vs_whisper.csv")
    args = ap.parse_args()

    from config import GEMINI_API_KEY, GEMINI_MODEL, WHISPER_MODEL
    if not GEMINI_API_KEY:
        sys.exit("GEMINI_API_KEY is not set in .env")

    files = find_wavs(args.paths)
    if not files:
        sys.exit("No .wav files found.")

    from google import genai
    from services import whisper_service as ws

    client = genai.Client(api_key=GEMINI_API_KEY, http_options={"api_version": "v1beta"})
    print(f"A: Whisper '{WHISPER_MODEL}'   B: Gemini '{GEMINI_MODEL}'   ({len(files)} files)\n")
    ws._load_model()

    new_file = not os.path.exists(args.csv)
    out = open(args.csv, "a", newline="", encoding="utf-8")
    w = csv.writer(out)
    if new_file:
        w.writerow(["time", "file", "expected", "whisper_text", "whisper_s", "whisper_words_right",
                    "gemini_text", "gemini_s", "gemini_words_right", "gemini_error"])

    totals = {"w_acc": [], "g_acc": [], "w_s": [], "g_s": []}
    for n, f in enumerate(files):
        t0 = time.perf_counter()
        wtext = ws.transcribe_audio(str(f))
        w_s = time.perf_counter() - t0

        gtext, g_s, err = "", None, ""
        if n:
            time.sleep(args.delay)
        try:
            t0 = time.perf_counter()
            gtext = gemini_transcribe(client, GEMINI_MODEL, f)
            g_s = time.perf_counter() - t0
        except Exception as e:                        # rate limit, network, ...
            err = str(e).splitlines()[0][:150]

        w_acc = g_acc = None
        if args.expect:
            w_acc = word_accuracy(args.expect, wtext)
            if not err:
                g_acc = word_accuracy(args.expect, gtext)

        print(f"{f}")
        print(f"   Whisper ({w_s:.1f} s): \"{wtext}\"" + (f"  {w_acc:.0%} right" if w_acc is not None else ""))
        if err:
            print(f"   Gemini: FAILED - {err}")
        else:
            print(f"   Gemini  ({g_s:.1f} s): \"{gtext}\"" + (f"  {g_acc:.0%} right" if g_acc is not None else ""))
        print()

        totals["w_s"].append(w_s)
        if g_s is not None:
            totals["g_s"].append(g_s)
        if w_acc is not None:
            totals["w_acc"].append(w_acc)
        if g_acc is not None:
            totals["g_acc"].append(g_acc)
        w.writerow([datetime.now().isoformat(timespec="seconds"), str(f), args.expect or "",
                    wtext, round(w_s, 2), "" if w_acc is None else round(w_acc, 2),
                    gtext, "" if g_s is None else round(g_s, 2),
                    "" if g_acc is None else round(g_acc, 2), err])
        out.flush()
    out.close()

    avg = lambda v: sum(v) / len(v) if v else float("nan")
    print("Summary")
    print(f"   Whisper: {avg(totals['w_s']):.1f} s per file"
          + (f", {avg(totals['w_acc']):.0%} of words right" if totals["w_acc"] else ""))
    print(f"   Gemini : {avg(totals['g_s']):.1f} s per file"
          + (f", {avg(totals['g_acc']):.0%} of words right" if totals["g_acc"] else "")
          + (f"  ({len(files) - len(totals['g_s'])} failed)" if len(totals['g_s']) < len(files) else ""))
    print(f"   Saved to {args.csv}")


if __name__ == "__main__":
    main()
