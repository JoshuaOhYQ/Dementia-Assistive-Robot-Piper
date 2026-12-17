"""
Runs run_piper.py and shows what PIPER is doing, in this window and in its
taskbar title. The full output still goes to the log file.

    python piper_status.py logs/piper.log        (start_piper.bat does this)
"""

import codecs
import ctypes
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))

STARTING = "STARTING UP..."
WAITING = "WAITING for the wake word"
LISTENING = "LISTENING - you can speak now"
HEARING = "HEARING you..."
THINKING = "THINKING..."
TALKING = "TALKING"
STOPPED = "STOPPED"


def show(text):
    print(f"[{time.strftime('%H:%M:%S')}] {text}", flush=True)


class Status:
    def __init__(self):
        self.state = None
        self.asleep = True
        self.in_speech = False
        self.in_error = False

    def set(self, state):
        if state == self.state:
            return
        self.state = state
        show(f"*** {state} ***")
        if os.name == "nt":
            ctypes.windll.kernel32.SetConsoleTitleW(f"PIPER - {state}")

    def line(self, line):
        """Update the status from one line of run_piper.py's output."""
        # Progress meters rewrite their line with \r: keep the last part
        line = line.rstrip("\r\n").split("\r")[-1].strip()
        line = re.sub(r"^speech prob: [\d.]+\s*", "", line)
        if not line:
            return

        if self.in_error:                       # show the whole traceback
            show(f"    {line}")
            return
        if line.startswith("Traceback"):
            self.in_error = True
            show("ERROR - Piper has crashed:")
            return

        if "TEXT SENT TO PIPER" in line:
            self.in_speech = True
            self.set(TALKING)
        elif self.in_speech:
            if line.startswith("====="):
                self.in_speech = False
            else:
                show(f"    Piper: {line}")
        elif line.startswith("Say ") and "start a conversation" in line:
            show(f"    {line}")
            self.set(WAITING)
        elif (line.startswith(("Waiting for wake word", "Wake word not detected"))
              or "to wake me up" in line):
            self.asleep = True
            self.set(WAITING)
        elif line.startswith(("Wake word heard", "Wake word detected")):
            self.asleep = False
            self.set(LISTENING)
        elif line.startswith("Recording speech"):
            self.set(WAITING if self.asleep else LISTENING)
        elif line == "Listening...":
            if not self.asleep:
                self.set(HEARING)
        elif line.startswith("Processing speech"):
            if not self.asleep:
                self.set(THINKING)
        elif line.startswith("Recognized:"):
            if not self.asleep and "No speech detected" not in line:
                show(f"    You:   {line[len('Recognized:'):].strip()}")
        elif line.startswith("Gemini:"):
            self.asleep = False
            self.set(THINKING)
        elif line.startswith(("[ESP32", "[PIPER", "Waiting for ESP32", "Microphone stream")):
            show(f"    {line}")


def run(command, log_path):
    status = Status()
    status.set(STARTING)
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
    child = subprocess.Popen(command, cwd=HERE, env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    decode = codecs.getincrementaldecoder("utf-8")("replace").decode
    pending = ""
    with open(log_path, "ab", buffering=0) as log:
        while True:
            try:
                chunk = os.read(child.stdout.fileno(), 65536)
                if not chunk:
                    break
                log.write(chunk)
                pending += decode(chunk)
                *lines, pending = pending.split("\n")
                for line in lines:
                    status.line(line)
                # The reply streams in without a newline, so don't wait for one
                if pending.startswith("Gemini:"):
                    status.line("Gemini:")
            except KeyboardInterrupt:
                continue                    # run_piper.py gets Ctrl+C too
    if pending:
        status.line(pending)
    code = child.wait()
    status.set(STOPPED)
    return code


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    script = sys.argv[2] if len(sys.argv) > 2 else "run_piper.py"
    sys.exit(run([sys.executable, "-u", script], sys.argv[1]))
