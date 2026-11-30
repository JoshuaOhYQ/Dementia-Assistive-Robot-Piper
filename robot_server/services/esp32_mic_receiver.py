"""
PIPER - receive the INMP441 microphone from the ESP32 over Wi-Fi/TCP.

The ESP32 (esp32/esp32_mic_stream) connects to this PC as a TCP client
and streams raw audio: 16 kHz, mono, signed 16-bit little-endian PCM,
with no header.

This module is the transport only. A background thread accepts the
connection and cuts the byte stream into 512-sample float32 blocks
(-1..1) - the same format the local sounddevice microphone produces,
so whisper_service can read from either one.

Speech detection lives in whisper_service, which uses the Silero VAD
bundled with faster-whisper (no torch needed).

Run directly for a standalone microphone test:

    python services/esp32_mic_receiver.py              # live level meter
    python services/esp32_mic_receiver.py --transcribe # + Whisper text
"""

import argparse
import queue
import socket
import sys
import threading
import time
from pathlib import Path

import numpy as np

# When run directly (python services/esp32_mic_receiver.py), Python only
# searches services/, so add the project root to find config.py
if __name__ == "__main__" and __package__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import ESP32_MIC_PORT
from services import mdns_service


SAMPLE_RATE = 16000
BLOCK_SIZE = 512                        # samples per block (32 ms)
BYTES_PER_BLOCK = BLOCK_SIZE * 2        # int16 = 2 bytes
MAX_BUFFERED_SECONDS = 30               # drop oldest audio beyond this

_blocks = queue.Queue(
    maxsize=int(MAX_BUFFERED_SECONDS * SAMPLE_RATE / BLOCK_SIZE)
)
_connected = threading.Event()
_listening = threading.Event()
_port_failed = threading.Event()
_start_lock = threading.Lock()
_started = False


def _local_ip():
    """Best guess at this PC's LAN IP (no packets are actually sent)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def server_address():
    """The ip:port the ESP32 sketch must be configured to connect to."""
    return f"{_local_ip()}:{ESP32_MIC_PORT}"


def _push(block):
    """Queue a block, discarding the oldest one if the queue is full."""
    while True:
        try:
            _blocks.put_nowait(block)
            return
        except queue.Full:
            try:
                _blocks.get_nowait()
            except queue.Empty:
                pass


def _handle_client(conn, addr):
    print(f"[ESP32 MIC] Connected: {addr[0]}:{addr[1]}")
    _connected.set()
    pending = bytearray()

    try:
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        # Detect a dead Wi-Fi link instead of waiting forever. Generous,
        # because the ESP32 stops sending microphone audio while it is
        # playing a reply through the speaker.
        conn.settimeout(45.0)

        while True:
            data = conn.recv(4096)
            if not data:
                break

            pending.extend(data)

            while len(pending) >= BYTES_PER_BLOCK:
                raw = bytes(pending[:BYTES_PER_BLOCK])
                del pending[:BYTES_PER_BLOCK]
                block = (
                    np.frombuffer(raw, dtype="<i2").astype(np.float32)
                    / 32768.0
                )
                _push(block)

    except (socket.timeout, OSError) as e:
        print(f"[ESP32 MIC] Connection error: {e}")

    finally:
        _connected.clear()
        conn.close()
        print("[ESP32 MIC] Disconnected. Waiting for ESP32 to reconnect...")


def _server():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        # On Windows SO_REUSEADDR lets a second process bind the SAME port
        # instead of failing, so two receivers would silently fight over
        # the ESP32. SO_EXCLUSIVEADDRUSE gives the expected error instead.
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            server.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

        try:
            server.bind(("0.0.0.0", ESP32_MIC_PORT))
        except OSError as e:
            print(
                f"\n[ESP32 MIC] Cannot listen on port {ESP32_MIC_PORT}: {e}\n"
                "            Another program is already using it - most "
                "likely a second\n"
                "            copy of this receiver. Close it and try again, "
                "or set\n"
                "            ESP32_MIC_PORT to a different port in .env.\n"
            )
            _port_failed.set()
            return

        server.listen(1)
        _listening.set()

        print(
            f"[ESP32 MIC] Listening on {server_address()} "
            "(the ESP32 finds this via mDNS; else set SERVER_IP_FALLBACK)"
        )

        # Let the ESP32 find this PC by name instead of a fixed IP
        mdns_service.advertise(ESP32_MIC_PORT)

        # One ESP32 at a time; a reconnect replaces the old link
        while True:
            conn, addr = server.accept()
            _handle_client(conn, addr)


def start():
    """
    Start the TCP receiver in the background (safe to call repeatedly).

    Returns True once the port is open, False if it could not be bound.
    """
    global _started

    with _start_lock:
        if not _started:
            threading.Thread(target=_server, daemon=True).start()
            _started = True

    # Wait briefly so callers see the "listening" or error message first
    while not (_listening.is_set() or _port_failed.is_set()):
        time.sleep(0.01)

    return _listening.is_set()


def is_connected():
    return _connected.is_set()


def flush():
    """Throw away buffered audio, e.g. audio captured while Piper spoke."""
    while True:
        try:
            _blocks.get_nowait()
        except queue.Empty:
            return


def read_block(timeout=None):
    """
    Return the next 512-sample float32 block, or None if no audio
    arrived within `timeout` seconds.
    """
    try:
        return _blocks.get(timeout=timeout)
    except queue.Empty:
        return None


# ==============================
# Standalone microphone test
# ==============================

def _meter(transcribe=False):
    start()
    print("Speak near the INMP441. Ctrl+C to stop.\n")

    if transcribe:
        # Imported here so the plain meter starts without loading Whisper
        from services.whisper_service import listen

    while True:
        if transcribe and is_connected():
            text = listen()
            if text:
                print(f'   heard: "{text}"')
            continue

        # Average ~0.25 s of audio per meter update
        levels = []
        deadline = time.monotonic() + 0.25

        while time.monotonic() < deadline:
            block = read_block(timeout=0.25)
            if block is not None:
                levels.append(float(np.sqrt(np.mean(block ** 2))))

        if not levels:
            print("\rNo audio (ESP32 not connected)".ljust(60),
                  end="", flush=True)
            continue

        rms = max(levels)
        bar = "#" * min(40, int(rms * 400))
        print(f"\rLevel {rms:.4f} |{bar:<40}|", end="", flush=True)


def main():
    parser = argparse.ArgumentParser(
        description="Receive ESP32 microphone audio over Wi-Fi/TCP"
    )
    parser.add_argument(
        "--transcribe",
        action="store_true",
        help="also run Whisper on each phrase and print the text"
    )
    args = parser.parse_args()

    try:
        _meter(transcribe=args.transcribe)
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    # Run through the package copy of this module, not this __main__
    # copy. whisper_service imports services.esp32_mic_receiver; if the
    # meter used __main__'s server and queue, --transcribe would start a
    # second server on the same port and read from an empty queue.
    from services import esp32_mic_receiver

    esp32_mic_receiver.main()
