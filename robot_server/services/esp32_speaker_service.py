"""
PIPER - send Piper's speech to the speaker wired to the ESP32.

The ESP32 drives a MAX98357A I2S amplifier. It opens a second TCP
connection to this PC (separate from the microphone one) and plays
whatever audio arrives.

Wire format, one message per spoken clip:

    uint32  number of PCM bytes      (little-endian)
    uint32  sample rate in Hz        (little-endian)
    bytes   16-bit mono little-endian PCM

The ESP32 replies with a single 0x01 byte once the clip has finished
playing. That reply is what lets the robot wait for Piper to stop
talking before listening again, instead of recording its own voice.

Run directly for the full speaker test (same as test_speaker.py):

    python services/esp32_speaker_service.py
"""

import socket
import struct
import sys
import threading
import time
import wave
from pathlib import Path

import numpy as np

# When run directly (python services/esp32_speaker_service.py), Python
# only searches services/, so add the project root to find config.py
if __name__ == "__main__" and __package__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import ESP32_SPEAKER_PORT, SPEAKER_CLARITY
from services import mdns_service


ACK = b"\x01"
CONNECT_WAIT = 10.0       # how long the FIRST clip waits for the ESP32
RETRY_WAIT = 1.0          # later clips give up quickly and use the PC
ACK_EXTRA_SECONDS = 5.0   # grace on top of the clip length

_conn = None
_conn_lock = threading.Lock()
_connected = threading.Event()
_listening = threading.Event()
_port_failed = threading.Event()
_start_lock = threading.Lock()
_started = False
_waited_once = False


def _local_ip():
    """Best guess at this PC's LAN IP (no packets are actually sent)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def server_address():
    """The ip:port the ESP32 sketch connects to for speaker audio."""
    return f"{_local_ip()}:{ESP32_SPEAKER_PORT}"


def _set_conn(conn):
    global _conn

    with _conn_lock:
        old, _conn = _conn, conn

    if old is not None:
        try:
            old.close()
        except OSError:
            pass

    if conn is None:
        _connected.clear()
    else:
        _connected.set()


def _server():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        # See esp32_mic_receiver for why SO_REUSEADDR is wrong on Windows
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            server.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

        try:
            server.bind(("0.0.0.0", ESP32_SPEAKER_PORT))
        except OSError as e:
            print(
                f"\n[ESP32 SPEAKER] Cannot listen on port "
                f"{ESP32_SPEAKER_PORT}: {e}\n"
                "                Another program is using it. Close it, or "
                "set\n"
                "                ESP32_SPEAKER_PORT to a free port in .env.\n"
            )
            _port_failed.set()
            return

        server.listen(1)
        _listening.set()
        print(f"[ESP32 SPEAKER] Listening on {server_address()}")

        # Same name the mic receiver announces (only the first call counts),
        # so the ESP32 can find this PC even when only the speaker runs
        mdns_service.advertise(ESP32_SPEAKER_PORT)

        while True:
            conn, addr = server.accept()
            try:
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
            print(f"[ESP32 SPEAKER] Connected: {addr[0]}:{addr[1]}")
            # A reconnect replaces the previous link
            _set_conn(conn)


def start():
    """
    Start the speaker server in the background (safe to call repeatedly).

    Returns True once the port is open, False if it could not be bound.
    """
    global _started

    with _start_lock:
        if not _started:
            threading.Thread(target=_server, daemon=True).start()
            _started = True

    while not (_listening.is_set() or _port_failed.is_set()):
        time.sleep(0.01)

    return _listening.is_set()


def is_connected():
    return _connected.is_set()


def wait_for_esp32(timeout=CONNECT_WAIT):
    """Block until the ESP32 speaker connects. True if it did."""
    return _connected.wait(timeout)


def read_wav(path):
    """Return (pcm16 mono samples, sample rate) from a WAV file."""
    with wave.open(str(path), "rb") as w:
        rate = w.getframerate()
        channels = w.getnchannels()
        width = w.getsampwidth()
        raw = w.readframes(w.getnframes())

    if width != 2:
        raise ValueError(f"expected 16-bit audio, got {width * 8}-bit")

    samples = np.frombuffer(raw, dtype="<i2")

    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1).astype("<i2")

    return samples, rate


def _peak_eq(rate, freq, gain_db, q):
    """One equaliser band (RBJ biquad) as a scipy sos row."""
    a = 10 ** (gain_db / 40)
    w = 2 * np.pi * freq / rate
    alpha = np.sin(w) / (2 * q)
    b = [1 + alpha * a, -2 * np.cos(w), 1 - alpha * a]
    d = [1 + alpha / a, -2 * np.cos(w), 1 - alpha / a]
    return [[*(x / d[0] for x in b), 1.0, d[1] / d[0], d[2] / d[0]]]


def make_clearer(samples, rate, clarity_db=None):
    """Shape speech for a small speaker (see SPEAKER_CLARITY in config.py)."""
    clarity_db = SPEAKER_CLARITY if clarity_db is None else clarity_db
    if clarity_db <= 0 or len(samples) == 0:
        return samples
    from scipy.signal import butter, sosfilt

    x = samples.astype(np.float64) / 32768
    x = sosfilt(butter(2, 220, "highpass", fs=rate, output="sos"), x)
    x = sosfilt(_peak_eq(rate, 400, -clarity_db / 2, 1.0), x)     # "boxy" sound
    x = sosfilt(_peak_eq(rate, 3200, clarity_db, 0.7), x)         # consonants
    # Same peak as before, so it can never clip
    peak, before = np.abs(x).max(), np.abs(samples.astype(np.float64)).max() / 32768
    if peak > 0:
        x *= min(before, 0.98) / peak
    return (x * 32767).astype("<i2")


def play_wav(path):
    """
    Send a WAV file to the ESP32 and wait until it has finished playing.

    Returns True if the clip played, False if the ESP32 was not reachable
    (so the caller can fall back to the PC speaker).
    """
    global _waited_once

    start()

    # Be patient the first time, in case the ESP32 is still booting, but
    # don't stall every later sentence if it never turns up
    if not wait_for_esp32(CONNECT_WAIT if not _waited_once else RETRY_WAIT):
        if not _waited_once:
            print(
                "[ESP32 SPEAKER] No ESP32 connected to "
                f"{server_address()}."
            )
        _waited_once = True
        return False

    _waited_once = True

    try:
        samples, rate = read_wav(path)
        samples = make_clearer(samples, rate)
    except (OSError, ValueError) as e:
        print(f"[ESP32 SPEAKER] Cannot read {path}: {e}")
        return False

    payload = samples.tobytes()
    header = struct.pack("<II", len(payload), rate)
    seconds = len(samples) / rate if rate else 0.0

    with _conn_lock:
        conn = _conn

    if conn is None:
        return False

    try:
        conn.settimeout(seconds + ACK_EXTRA_SECONDS)
        conn.sendall(header + payload)

        # The ESP32 acknowledges only after the last sample has played
        reply = conn.recv(1)
        if reply != ACK:
            print("[ESP32 SPEAKER] ESP32 closed the connection mid-clip.")
            _set_conn(None)
            return False

    except (socket.timeout, OSError) as e:
        print(f"[ESP32 SPEAKER] Playback failed: {e}")
        _set_conn(None)
        return False

    return True


if __name__ == "__main__":
    # The test lives in test_speaker.py; it imports this module by its
    # package name, so this file's own server is never started twice.
    import test_speaker

    test_speaker.main()
