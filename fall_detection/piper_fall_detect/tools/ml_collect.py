"""
PIPER fall sensor - record labelled thermal frames for the AI posture model.

Usage (laptop connected to the sensor's Wi-Fi):
    python ml_collect.py --label standing
    python ml_collect.py --label sitting
    python ml_collect.py --label fallen
    python ml_collect.py --label empty

Each run waits 5 s (get into position), then records for 60 s.
Files go to ../data/<label>_<date-time>.csv
Do 3 recordings of each label, moving to different spots between them.
Needs firmware 3.3.0+ (each frame carries the sensor's body outline).
After the sensor starts, leave the room for 1 minute first so it learns the empty room.
"""
import argparse
import os
import sys
import time
import urllib.request
from datetime import datetime

LABELS = ["standing", "sitting", "fallen", "empty"]
HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "..", "data")


def get_frame(host, since):
    url = f"http://{host}/frame?since={since}"
    with urllib.request.urlopen(url, timeout=3) as r:
        if r.status == 204:
            return None
        return r.read().decode().strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True, choices=LABELS)
    ap.add_argument("--host", default="192.168.4.1", help="sensor IP (default: its own Wi-Fi)")
    ap.add_argument("--seconds", type=int, default=60)
    ap.add_argument("--wait", type=int, default=5, help="seconds to get into position")
    a = ap.parse_args()

    os.makedirs(DATA, exist_ok=True)
    try:
        get_frame(a.host, -1)
    except Exception as e:
        sys.exit(f"Cannot reach the sensor at {a.host}: {e}\n"
                 f"Is the laptop connected to the sensor's Wi-Fi (Fall_Detection-fall01)?")

    tips = {"standing": "stand, walk slowly, turn around, wave your arms",
            "sitting": "sit on the floor; lean back, cross legs, change spots",
            "fallen": "lie on the mat; on your back, side, front, curled up",
            "empty": "leave the room (nobody in view)"}
    print(f"\nRecording '{a.label}': {tips[a.label]}")
    for s in range(a.wait, 0, -1):
        print(f"  starting in {s}...", end="\r", flush=True)
        time.sleep(1)

    name = os.path.join(DATA, f"{a.label}_{datetime.now():%Y%m%d_%H%M%S}.csv")
    n, since, t_end = 0, -1, time.time() + a.seconds
    with open(name, "w") as f:
        while time.time() < t_end:
            try:
                line = get_frame(a.host, since)
            except Exception:
                time.sleep(0.2)
                continue
            if line:
                parts = line.split(",")
                if len(parts) == 2 + 768 + 1 and len(parts[-1]) == 768:
                    since = int(parts[0])
                    f.write(line + "\n")
                    n += 1
            print(f"  recording... {int(t_end - time.time()):3d} s left, {n} frames", end="\r", flush=True)
            time.sleep(0.05)
    print(f"\nSaved {n} frames to {os.path.relpath(name)}")
    if n == 0:
        print("No frames with a body outline - is the sensor running firmware 3.3.0 or newer?")
    if n < 50:
        print("WARNING: very few frames. Check the dashboard shows the live image, then record again.")


if __name__ == "__main__":
    main()
