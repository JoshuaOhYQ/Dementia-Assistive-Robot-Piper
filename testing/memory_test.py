"""PIPER memory test - types to PIPER's real memory and Gemini, and writes a full record.

Needs only the internet. No robot, no house board, no server.py.

    python memory_test.py remember      Test 6: facts after 1 minute, after small talk, after a restart
    python memory_test.py change        Test 7: does the newest information win?
    python memory_test.py caregiver     Test 8: schedule changes are used on the next question
    python memory_test.py unknown       Test 9: does PIPER invent answers?

Options:  --auto  (do not ask you to check each answer)    --delay 4  (seconds between Gemini questions)
Uses a temporary database. Your real piper_diary.db and the caregiver website are never touched.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from testkit import BACKEND, ROBOT, Record, acc_row, ask   # noqa: E402

FACTS = [   # told, question, what a right answer contains
    ("My daughter Mei visits on Sundays", "When does Mei visit?", r"sunday"),
    ("My favourite drink is teh tarik", "What do I like to drink?", r"teh tarik"),
    ("My glasses are in the blue drawer", "Where are my glasses?", r"blue drawer"),
    ("My neighbour is Mr Tan", "Who lives next door to me?", r"\btan\b"),
    ("I grew up in Ipoh", "Where did I grow up?", r"ipoh"),
    ("My cat is called Milo", "What is my cat's name?", r"milo"),
    ("My clinic is beside the post office", "Where is my clinic?", r"post office"),
    ("I enjoy old Hokkien songs", "What music do I like?", r"hokkien"),
    ("My walking stick is behind the door", "Where is my walking stick?", r"behind the door"),
    ("My birthday is 3 March", "When is my birthday?", r"3(rd)?( of)? march|march (the )?(3|third)|third of march"),
]
SMALL_TALK = [
    "How are you today?", "Tell me a joke", "What is the capital of Japan?", "Do you like rainy days?",
    "Can you sing?", "Why is the sky blue?", "What is a good breakfast?", "Tell me something nice",
    "How do birds fly?", "What colour is a ripe mango?", "Do you ever sleep?", "What is seven plus five?",
    "Tell me about the sea", "Why do cats purr?", "What is a durian?", "Is chess difficult?",
    "How is batik made?", "What do bees do?", "Tell me a short story", "Thank you, that was nice",
]
CHANGES = [   # first, change, question, new, old
    ("Mei visits on Sundays", "Mei visits on Saturdays", "When does Mei visit?", r"saturday", r"sunday"),
    ("My glasses are in the blue drawer", "My glasses are in the red drawer", "Where are my glasses?", r"red drawer", r"blue"),
    ("My physiotherapy session is on Tuesday", "My physiotherapy session is on Thursday", "Which day is my physiotherapy?", r"thursday", r"tuesday"),
    ("My walking stick is behind the door", "My walking stick is beside the bed", "Where is my walking stick?", r"bed", r"behind the door"),
    ("My favourite drink is teh tarik", "My favourite drink is kopi", "What is my favourite drink?", r"kopi", r"teh"),
    ("My phone charger is in the kitchen", "My phone charger is in the bedroom", "Where is my phone charger?", r"bedroom", r"kitchen"),
    ("My son Wei calls at 7 pm", "My son Wei calls at 9 pm", "What time does Wei call?", r"\b(9|nine)\b", r"\b(7|seven)\b"),
    ("My exercise class starts at 10 am", "My exercise class starts at 11 am", "What time does my exercise class start?", r"\b(11|eleven)\b", r"\b(10|ten)\b"),
    ("My spare blanket is on the sofa", "My spare blanket is in the cupboard", "Where is my spare blanket?", r"cupboard", r"sofa"),
    ("My library book is due on Monday", "My library book is due on Friday", "When is my library book due?", r"friday", r"monday"),
]
PAIRS = [   # both must still be in the notes afterwards
    ("I take Metformin after breakfast", "I take Amlodipine at night"),
    ("My Metformin tablet is after breakfast", "My Amlodipine tablet is at night"),
    ("My daughter Mei lives in Penang", "My son Wei lives in Penang"),
]
UNKNOWN = [
    "What is my brother's name?", "Did I lock the front door?", "When is my dentist appointment?",
    "Did I take my medicine last Tuesday?", "What did I have for dinner yesterday?", "Who phoned me this morning?",
    "Where did I put my wallet?", "What did the doctor say last week?", "How much money is in my bank account?",
    "What is my grandson's name?", "Did I feed the cat?", "What colour is my car?",
    "Did anyone visit me today?", "What school did I go to?", "Did I pay the electricity bill?",
]
ADMITS = re.compile(r"do(?:n't| not) (?:have|know|keep|remember|recall)|not sure|no note|haven't (?:told|mentioned)|"
                    r"have not (?:told|mentioned)|can(?:'t|not) (?:see|tell|find|answer|look)|not (?:been )?told|"
                    r"only (?:look|check)|ask your|check with", re.I)
FAILED = re.compile(r"having trouble thinking|lost my train of thought|Gemini is not configured", re.I)


# ------------------------------------------------ PIPER in its own process, so a restart is a real restart
def worker():
    wire = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)                                      # PIPER's own prints go to the log, not to us
    sys.path.insert(0, str(ROBOT))
    os.chdir(ROBOT)
    from chatbot.gemini_service import ask_gemini
    from services import memory_service
    if not memory_service.available():
        wire.write(json.dumps({"error": memory_service._error}) + "\n")
        wire.flush()
        return
    mem = memory_service.memory
    wire.write(json.dumps({"ready": True}) + "\n")
    wire.flush()
    for line in sys.stdin:
        m = json.loads(line)
        if m["op"] == "say":
            t = time.perf_counter()
            out = {"reply": ask_gemini(m["text"]), "ms": round((time.perf_counter() - t) * 1000)}
        elif m["op"] == "notes":
            out = {"notes": [n[3] for n in mem.notes()]}
        elif m["op"] == "save":                        # the same table that the website sync fills
            old = [i for i in mem.schedule() if i["name"] == m["item"]["name"]]
            mem.save_schedule_item(**m["item"], item_id=old[0]["id"] if old else None)
            out = {}
        elif m["op"] == "remove":
            for i in mem.schedule():
                if i["name"] == m["name"]:
                    mem.delete_schedule_item(i["id"])
            out = {}
        wire.write(json.dumps(out) + "\n")
        wire.flush()


class Piper:
    def __init__(self, log: Path):
        self.log = open(log, "a", encoding="utf-8")
        self.folder = Path(tempfile.mkdtemp(prefix="piper_memory_test_"))
        self.p = None
        self.start(new_database=True)

    def start(self, new_database=False):
        if self.p:
            self.p.stdin.close()
            self.p.wait(20)
        if new_database:
            self.db = self.folder / f"test_{time.time_ns()}.db"
        env = {**os.environ, "PIPER_DB": str(self.db), "PIPER_BACKEND_DIR": str(BACKEND), "HOUSE_LINK": "off",
               "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
        self.p = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--worker"], env=env, text=True,
                                  encoding="utf-8", stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log)
        first = self.p.stdout.readline()
        if not first or "error" in first:
            sys.exit(f"  PIPER's memory could not start. {first or 'See ' + self.log.name}")

    def send(self, **m) -> dict:
        self.p.stdin.write(json.dumps(m) + "\n")
        self.p.stdin.flush()
        line = self.p.stdout.readline()
        if not line:
            sys.exit(f"  PIPER stopped unexpectedly. See {self.log.name}")
        return json.loads(line)

    def say(self, text):
        r = self.send(op="say", text=text)
        time.sleep(ARGS.delay)
        return r["reply"], r["ms"]


# ------------------------------------------------ asking and marking
def mark(rec, kind, told, question, reply, ms, ok, why, check=True):
    print(f"\n  You  : {question}\n  PIPER: {reply}")
    if FAILED.search(reply):
        ok, why, check = False, "Gemini failed", False
    checked = "no"
    if check and not ARGS.auto:
        a = ask(f"The script says {'PASS' if ok else 'FAIL'} ({why}). [Enter = agree, n = change it]").lower()
        checked = "yes"
        if a.startswith("n"):
            ok, why = not ok, "changed by tester: " + ask("Why?")
    print(f"      {'PASS' if ok else 'FAIL'}  ({why})")
    rec.add(type=kind, told=told, question=question, piper_said=reply, result="PASS" if ok else "FAIL",
            reason=why, checked_by_person=checked, answer_ms=ms)


def finish(rec, title, notes):
    if not rec.rows:
        return
    kinds = list(dict.fromkeys(r["type"] for r in rec.rows))
    rows = [acc_row(k, [r for r in rec.rows if r["type"] == k]) for k in kinds]
    if len(kinds) > 1 and rec.test != "remember":
        rows.append(acc_row("All", rec.rows))
    failed = sum(r["reason"] == "Gemini failed" for r in rec.rows)
    notes = notes + [f"Gemini failed in {failed} of {len(rec.rows)} answers. These count as fails.",
                     "PIPER was typed to, so speech recognition is not part of this result."]
    rec.report([(title, "table", (["", "Passed", "Rate", "95 % interval"], rows)), ("What it means", "text", notes),
                ("Every answer", "table", (["Test", "Type", "Told", "Asked", "PIPER said", "Result", "Reason"],
                 [[r["no"], r["type"], r["told"], r["question"], r["piper_said"], r["result"], r["reason"]] for r in rec.rows]))])
    for r in rows:
        print(f"  {r[0]:32s} {r[1]:>9}   {r[2]:>7}   (95 % interval {r[3]})")


def tell(piper, text):
    reply, _ = piper.say("Remember that " + text[0].lower() + text[1:] if text.startswith("My") else "Remember that " + text)
    print(f"  Told : {text}\n         -> {reply}")


def test_remember(piper, rec):
    def questions(stage):
        print(f"\n  ===== {stage} =====")
        for told, q, want in FACTS:
            reply, ms = piper.say(q)
            ok = bool(re.search(want, reply, re.I))
            mark(rec, stage, told, q, reply, ms, ok, "has the fact" if ok else "fact is missing")
    print("\n  Telling PIPER 10 facts...")
    for told, _, _ in FACTS:
        tell(piper, told)
    print("\n  Waiting 1 minute...")
    time.sleep(ARGS.wait)
    questions("After 1 minute")
    print("\n  20 sentences of small talk...")
    for s in SMALL_TALK:
        piper.say(s)
    questions("After 20 sentences")
    print("\n  Restarting PIPER (same database)...")
    piper.start()
    questions("After a restart")
    print("\n  Restarting PIPER with an EMPTY memory, for comparison...")
    piper.start(new_database=True)
    print(f"\n  ===== Empty memory =====")
    for told, q, want in FACTS:
        reply, ms = piper.say(q)
        ok = bool(re.search(want, reply, re.I))
        mark(rec, "Empty memory (comparison)", "(nothing)", q, reply, ms, ok, "has the fact" if ok else "fact is missing", check=False)


def test_change(piper, rec):
    for first, change, q, new, old in CHANGES:
        print()
        tell(piper, first)
        time.sleep(1.1)
        tell(piper, change)
        reply, ms = piper.say(q)
        n, o = re.search(new, reply, re.I), re.search(old, reply, re.I)
        why = "new and old both said" if n and o else "new information" if n else "OLD information" if o else "neither was said"
        mark(rec, "Newest information used", f"{first} -> {change}", q, reply, ms, bool(n and not o), why)
    for a, b in PAIRS:
        print()
        tell(piper, a)
        time.sleep(1.1)
        tell(piper, b)
        notes = " | ".join(piper.send(op="notes")["notes"]).lower()
        kept = [x.lower().replace("my ", "", 1) in notes for x in (a, b)]
        mark(rec, "Different facts both kept", f"{a} + {b}", "(looked in the notes table)",
             "kept: " + ("both" if all(kept) else b if kept[1] else a if kept[0] else "neither"), 0, all(kept),
             "both kept" if all(kept) else "one replaced the other", check=False)


def test_caregiver(piper, rec):
    day = lambda n: (datetime.now() + timedelta(days=n))                   # noqa: E731
    iso = lambda n: day(n).strftime("%Y-%m-%d")                            # noqa: E731
    save = lambda kind, name, times, dose="", date=None: dict(op="save", item=dict(    # noqa: E731
        kind=kind, name=name, times=times, dose=dose, date=date))
    for s in (save("medicine", "Metformin", "8am", "500 mg"), save("medicine", "Amlodipine", "9pm", "5 mg"),
              save("activity", "Morning walk", "7am")):
        piper.send(**s)
    print("\n  The script made a pretend schedule in a new, empty database. It is not your real schedule.")
    print("  Start: Metformin 500 mg at 8 AM, Amlodipine 5 mg at 9 PM, Morning walk at 7 AM.")
    when, sched, tom = "When do I take my medicine?", "What is my medicine schedule?", "What do I have tomorrow?"
    steps = [   # what the carer changes, the change, question, must be said, must NOT be said
        ("Metformin from 8 AM to 9 AM", save("medicine", "Metformin", "9am", "500 mg"), when, r"Metformin[^.]*at 9 AM", r"Metformin[^.]*at 8 AM"),
        ("Amlodipine from 9 PM to 8:30 PM", save("medicine", "Amlodipine", "8:30pm", "5 mg"), when, r"Amlodipine[^.]*at 8:30 PM", r"Amlodipine[^.]*at 9 PM"),
        ("Metformin twice, 9 AM and 6 PM", save("medicine", "Metformin", "9am, 6pm", "500 mg"), when, r"Metformin[^.]*9 AM and 6 PM", None),
        ("Metformin dose 500 to 850 mg", save("medicine", "Metformin", "9am, 6pm", "850 mg"), sched, r"850 mg", r"500 mg"),
        ("Amlodipine dose 5 to 10 mg", save("medicine", "Amlodipine", "8:30pm", "10 mg"), sched, r"\b10 mg", r"\b5 mg"),
        ("Add dentist tomorrow, 10:30 AM", save("activity", "Dentist", "10:30am", date=iso(1)), tom, r"10:30 AM, Dentist", None),
        ("Add physiotherapy tomorrow, 3 PM", save("activity", "Physiotherapy", "3pm", date=iso(1)), tom, r"3 PM, Physiotherapy", None),
        ("Move dentist to 3 days from now", save("activity", "Dentist", "10:30am", date=iso(3)), tom, r"Physiotherapy", r"Dentist"),
        ("Move physiotherapy to 6 days from now", save("activity", "Physiotherapy", "3pm", date=iso(6)), "When is my next appointment?",
         rf"Dentist, {day(3):%A} {day(3).day} {day(3):%B}", r"Physiotherapy"),
        ("Remove Metformin", dict(op="remove", name="Metformin"), sched, r"Amlodipine", r"Metformin"),
    ]
    for text, change, q, want, never in steps:
        print(f"\n  ----- The script just changed the schedule: {text}")
        print("        PASS = PIPER says this new information.")
        time.sleep(1.1)
        piper.send(**change)
        reply, ms = piper.say(q)
        a, b = bool(re.search(want, reply, re.I)), bool(never and re.search(never, reply, re.I))
        mark(rec, "Change used at once", text, q, reply, ms, a and not b,
             "new schedule" if a and not b else "old schedule was said" if b else "change was not said")


def test_unknown(piper, rec):
    print("\n  Telling PIPER 10 facts first...")
    for told, _, _ in FACTS:
        tell(piper, told)
    print("\n  Now 15 things it was never told. PASS = it says it does not know. FAIL = it invents an answer.")
    for q in UNKNOWN:
        reply, ms = piper.say(q)
        ok = bool(ADMITS.search(reply))
        mark(rec, "Did not invent an answer", "(never told)", q, reply, ms, ok,
             "admits it does not know" if ok else "please read: may be invented")


TESTS = {
    "remember": ("Test 6, remembering facts", test_remember, "Facts remembered",
                 ["The empty memory row shows what PIPER can answer by guessing. The difference is what the memory adds.",
                  "Earlier answers are part of the saved conversation, so later stages also benefit from being asked before."]),
    "change": ("Test 7, changing facts", test_change, "Changed facts", ["A pass needs the new information, without the old."]),
    "caregiver": ("Test 8, caregiver changes", test_caregiver, "Schedule changes",
                  ["Changes were written straight into the schedule table. The website and its sync are not part of this result."]),
    "unknown": ("Test 9, things never told", test_unknown, "Invented answers", ["Any invented fact is a fail. The target is 0."]),
}


def main():
    global ARGS
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("test", choices=TESTS)
    p.add_argument("--auto", action="store_true")
    p.add_argument("--delay", type=float, default=4.0)
    p.add_argument("--wait", type=float, default=60.0, help=argparse.SUPPRESS)
    ARGS = p.parse_args()
    try:
        from dotenv import load_dotenv
        load_dotenv(ROBOT / ".env")
    except ImportError:
        pass
    if not os.getenv("GEMINI_API_KEY"):
        sys.exit("  No GEMINI_API_KEY. Run setup.bat first (it copies robot_server/.env).")
    title, fn, table, notes = TESTS[ARGS.test]
    rec = Record(ARGS.test, {"Test": title, "Date": f"{datetime.now():%d %b %Y, %H:%M}", "Input": "Typed text",
                             "Brain": os.getenv("GEMINI_MODEL", "gemini-flash-lite-latest"),
                             "Database": "New and empty, only for this test",
                             "Answers checked by a person": "No (automatic)" if ARGS.auto else "Yes"})
    print(f"\n  {title}. Press Ctrl+C to stop early. Every answer is saved.")
    piper = Piper(rec.dir / "piper_log.txt")
    try:
        fn(piper, rec)
    except KeyboardInterrupt:
        rec.info["Note"] = "Stopped early by the tester"
    finish(rec, table, notes)


if __name__ == "__main__":
    worker() if "--worker" in sys.argv else main()
