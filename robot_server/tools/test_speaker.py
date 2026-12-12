"""
Speaker test - checks the robot's speaker path one step at a time,
so a silent speaker can be narrowed down to Wi-Fi, wiring or Piper.

    python tools\test_speaker.py            # ESP32 / MAX98357A speaker
    python tools\test_speaker.py --local    # this PC's speaker (sanity check)

Steps:
  1. Open the speaker port and wait for the ESP32 to connect.
  2. Play a 1 kHz beep (pure tone, no Piper involved).
  3. Play the same beep at Piper's sample rate (22050 Hz).
  4. Synthesize a sentence with Piper and play it.

Each step prints PASS/FAIL. The ESP32's Serial Monitor (115200 baud)
should print "[speaker] played ... s" for every clip it plays.
"""
import sys as _sys, pathlib as _pl  # run from the robot_server folder's code
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1]))

import argparse
import os
import sys
import tempfile
import time
import wave

import numpy as np

from config import ESP32_SPEAKER_PORT
from services import esp32_speaker_service as spk


VOICE_MODEL = "models/en_US-hfc_female-medium.onnx"
TEST_SENTENCE = "Hello! This is Piper. If you can hear me, the speaker works."
CONNECT_TIMEOUT = 30.0


def write_tone(path, rate, freq=1000.0, seconds=1.0, volume=0.3):
    """Write a 16-bit mono sine beep with short fades (no clicks)."""
    t = np.arange(int(rate * seconds)) / rate
    tone = np.sin(2 * np.pi * freq * t) * volume

    fade = int(rate * 0.02)
    ramp = np.linspace(0.0, 1.0, fade)
    tone[:fade] *= ramp
    tone[-fade:] *= ramp[::-1]

    pcm = (tone * 32767).astype("<i2")
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())


def write_piper(path):
    from piper import PiperVoice

    if not os.path.exists(VOICE_MODEL):
        raise FileNotFoundError(f"Piper model not found: {VOICE_MODEL}")

    voice = PiperVoice.load(VOICE_MODEL)
    with wave.open(path, "wb") as w:
        voice.synthesize_wav(TEST_SENTENCE, w)

    with wave.open(path, "rb") as w:
        frames, rate = w.getnframes(), w.getframerate()
        peak = np.abs(
            np.frombuffer(w.readframes(frames), dtype="<i2").astype(np.int32)
        ).max(initial=0).item()

    print(f"    Piper wrote {frames / rate:.2f} s at {rate} Hz, "
          f"peak level {100 * peak / 32768:.0f} %")
    if frames == 0 or peak == 0:
        raise RuntimeError("Piper produced silent / empty audio")


def play(path, local):
    """Play a WAV. Returns True if it was played (and acknowledged)."""
    if local:
        from playsound3 import playsound
        playsound(path)
        return True

    if not spk.is_connected():
        print("    ESP32 not connected (link dropped?)")
        return False

    start = time.monotonic()
    ok = spk.play_wav(path)
    if ok:
        print(f"    ESP32 acknowledged after {time.monotonic() - start:.2f} s")
    return ok


def ask_heard():
    try:
        answer = input("    Did you hear it? [y/n] ").strip().lower()
    except EOFError:
        return None
    return answer.startswith("y")


def step(name, make_wav, local, results):
    print(f"\n[{len(results) + 2}] {name}")
    path = os.path.join(tempfile.gettempdir(), "speaker_test.wav")

    try:
        make_wav(path)
    except Exception as e:
        print(f"    FAIL - could not create audio: {e}")
        results.append((name, False))
        return

    if not play(path, local):
        print("    FAIL - clip was not played / acknowledged")
        results.append((name, False))
        return

    heard = ask_heard()
    results.append((name, heard))
    if heard is False:
        print("    The ESP32 accepted the audio but nothing came out.")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    parser.add_argument("--local", action="store_true",
                        help="play on this PC instead of the ESP32")
    args = parser.parse_args()

    print("=========== SPEAKER TEST ===========")

    if args.local:
        print("[1] Using this PC's speaker.")
    else:
        print(f"[1] Opening speaker port {ESP32_SPEAKER_PORT} ...")
        if not spk.start():
            print("    FAIL - port is in use. Close run_piper.py / app.py "
                  "and try again.")
            sys.exit(1)

        print(f"    Waiting up to {CONNECT_TIMEOUT:.0f} s for the ESP32 at "
              f"{spk.server_address()}")
        print("    (Reset the ESP32 if it was already running.)")

        if not spk.wait_for_esp32(CONNECT_TIMEOUT):
            print("\n    FAIL - the ESP32 never connected. Check:")
            print("      - the ESP32 serial monitor shows 'Found piper-server.local'")
            print(f"        (if not, set SERVER_IP_FALLBACK in the sketch to "
                  f"{spk.server_address().split(':')[0]})")
            print(f"      - SPEAKER_PORT in the sketch is {ESP32_SPEAKER_PORT}")
            print("      - Windows Firewall allows Python on private networks")
            print("      - the ESP32 and this PC are on the same Wi-Fi")
            sys.exit(1)
        print("    PASS - ESP32 connected.")

    results = []
    step("1 kHz beep at 16000 Hz (no Piper)",
         lambda p: write_tone(p, 16000), args.local, results)
    step("1 kHz beep at 22050 Hz (Piper's rate)",
         lambda p: write_tone(p, 22050), args.local, results)
    step("Piper speech", write_piper, args.local, results)

    print("\n============ SUMMARY ============")
    for name, ok in results:
        label = {True: "PASS", False: "FAIL", None: "SENT"}[ok]
        print(f"  {label:4}  {name}")

    if not args.local and any(ok is False for _, ok in results[:2]):
        print("\nBeeps were sent but not heard -> hardware side. Check:")
        print("  - MAX98357A: VIN -> 5V, GND -> GND")
        print("  - BCLK -> G22, LRC -> G15, DIN -> G23 (match the sketch)")
        print("  - SD pin not tied to GND (leave it floating or to VIN)")
        print("  - speaker wired to the + / - screw terminal")
        print("  - Serial Monitor shows '[speaker] played ...' and no")
        print("    'Amplifier I2S begin FAILED'")
    elif results and results[0][1] and results[-1][1] is False:
        print("\nBeeps work but Piper doesn't -> Piper / audio file problem.")


if __name__ == "__main__":
    main()
