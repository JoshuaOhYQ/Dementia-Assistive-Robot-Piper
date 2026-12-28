"""Test 0: runs the automatic checks already in the project and records how many pass.

Needs the broker (Mosquitto) ON and the house board OFF: it uses a simulated house.
No robot and no internet needed.      python auto_tests.py
"""
import os
import re
import socket
import subprocess
import sys
import tempfile
from datetime import datetime

from testkit import BACKEND, ROBOT, Record

SUITES = [("Smart home: commands and stove rules", BACKEND, "test_smart_home.py"),
          ("Diary: what happened and when", BACKEND, "test_diary.py"),
          ("Diary: answering questions", BACKEND, "test_diary_query.py"),
          ("Memory database", BACKEND, "test_memory.py"),
          ("Memory joined to the voice chat", ROBOT, "tests/test_memory_link.py"),
          ("Copy to the caregiver website", ROBOT, "tests/test_cloud_sync.py"),
          ("Time and date questions", ROBOT, "tests/test_local_commands.py"),
          ("Fall alert steps", BACKEND, "test_fall_monitor.py")]

try:
    socket.create_connection(("localhost", 1883), 3).close()
except OSError:
    sys.exit("  The broker is not running. Type b in the menu to start it, then run test 0 again.")
print("  The house board must be OFF for this test. It uses a simulated house. Takes about 1 minute.\n")

rec = Record("automatic", {"Test": "Test 0, automatic checks", "Date": f"{datetime.now():%d %b %Y, %H:%M}",
                           "Type": "Software only (simulated house, no board, no internet)"})
folder = tempfile.mkdtemp(prefix="piper_auto_")
total = bad = 0
for i, (name, where, file) in enumerate(SUITES):
    env = {**os.environ, "PIPER_DB": os.path.join(folder, f"{i}.db"), "PYTHONUTF8": "1"}
    p = subprocess.run([sys.executable, file], cwd=where, env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    log = p.stdout + p.stderr
    (rec.dir / f"log_{i + 1}.txt").write_text(log, encoding="utf-8")
    m = re.search(r"Ran (\d+) tests?", log)
    n = int(m.group(1)) if m else 0
    failed = sum(int(x) for x in re.findall(r"(?:failures|errors)=(\d+)", log)) or (0 if p.returncode == 0 and n else max(n, 1))
    total, bad = total + n, bad + failed
    result = "PASS" if not failed else "FAIL"
    print(f"  {result}  {name:40s} {max(n - failed, 0)} of {n}")
    rec.add(group=name, checks=n, passed=max(n - failed, 0), result=result, file=file)
rec.report([("Automatic checks", "table", (["Group", "Checks", "Passed", "Result"],
             [[r["group"], r["checks"], r["passed"], r["result"]] for r in rec.rows] + [["All", total, max(total - bad, 0), "PASS" if not bad else "FAIL"]])),
            ("What it means", "text", ["These check the program's rules. They do not measure accuracy or speed in real use."])])
print(f"\n  All: {max(total - bad, 0)} of {total} passed")
