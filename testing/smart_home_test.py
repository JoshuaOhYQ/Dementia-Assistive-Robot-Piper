"""PIPER smart home test - runs the tests and writes a full record of every trial.

Easiest: double-click run_tests.bat. CLOSE server.py and run_piper.py first (Mosquitto and the house board stay ON).

    python smart_home_test.py commands            Test 1: accuracy, 24 phrases x 3 rounds
    python smart_home_test.py vocab               Test 1v: many ways to say it (list in vocab.py)
    python smart_home_test.py speed               Test 2: speed, 30 commands
    python smart_home_test.py stove               Test 3: stove left on / person returns
    python smart_home_test.py unplug              Test 4: house board unplugged
    python smart_home_test.py many                Test 5: 100 orders in a row

Options:  --rounds 3   --llm keywords (no AI, for comparison)   --auto (do not ask what you saw)
Results:  results/<date>_<test>/report.html  and  trials.csv
Your real diary (piper_diary.db) is never touched.
"""
from __future__ import annotations

import argparse
import logging
import os
import re
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vocab import ALL_LIGHTS, LIGHTS, SOURCE, VOCAB   # noqa: E402
from testkit import BACKEND, ROBOT, Record, acc_row, ask, times, wilson   # noqa: E402

sys.path.insert(0, str(BACKEND))
# A new empty diary for each run. Set before config is imported.
os.environ["PIPER_DB"] = str(Path(tempfile.mkdtemp(prefix="piper_test_")) / "test_diary.db")
if len(sys.argv) > 1 and sys.argv[1] == "stove":
    os.environ.setdefault("PIPER_STOVE_WARN_S", "30")
    os.environ.setdefault("PIPER_STOVE_CUTOFF_S", "60")
try:
    from dotenv import load_dotenv
    load_dotenv(ROBOT / ".env")
except ImportError:
    pass

import config                                   # noqa: E402
import gemini_client                            # noqa: E402
import pipeline                                 # noqa: E402
from accuracy_run import CASES                  # noqa: E402
from diary import Diary                         # noqa: E402
from mqtt_compat import make_client             # noqa: E402
from rules import RuleEngine                    # noqa: E402
from smart_home import SmartHome                # noqa: E402

TARGET = 85.0
# The phrases of accuracy_run.py, plus the kitchen light and "all the lights".
PHRASES = CASES[:4] + [
    ("turn on the kitchen light", "kitchen_light", "on", None, "direct"),
    ("turn off the kitchen light", "kitchen_light", "off", None, "direct"),
] + CASES[4:] + ALL_LIGHTS
LABEL = {"direct": "Direct words", "paraphrase": "Reworded", "safety": "Stove (must refuse)",
         "unknown-device": "Unknown device (must refuse)", "chat": "Small talk (no action)",
         "all-lights": "All the lights", "local": "Local English (open, close, on, off)", "verbs": "Other verbs",
         "word-order": "Other word order", "polite": "Polite or indirect", "must-refuse": "Must do nothing"}
# The voice robot only passes a sentence to the house if it has one of these words (house_service.py).
HOUSE_WORD = re.compile(r"\b(lights?|lamps?|fan|stove|cooker|hob)\b", re.I)


def devs(dev) -> tuple:
    return () if dev is None else dev if isinstance(dev, tuple) else (dev,)

L = lambda d, a, t: (t, d, a, None, "light")                                   # noqa: E731
SPEED = [
    L("living_light", "on", "turn on the living room light"),
    L("living_light", "off", "turn off the living room light"),
    L("bedroom_light", "on", "turn on the bedroom light"),
    L("bedroom_light", "off", "turn off the bedroom light"),
    L("kitchen_light", "on", "turn on the kitchen light"),
    L("kitchen_light", "off", "turn off the kitchen light"),
    L("living_light", "on", "switch on the living room light"),
    L("living_light", "off", "switch off the living room light"),
    L("bedroom_light", "on", "switch on the bedroom light"),
    L("bedroom_light", "off", "switch off the bedroom light"),
] + [
    ("turn on the fan", "fan", "on", None, "fan"), ("turn off the fan", "fan", "off", None, "fan"),
    ("set the fan to 20", "fan", "set", 20, "fan"), ("set the fan to 40", "fan", "set", 40, "fan"),
    ("set the fan to 60", "fan", "set", 60, "fan"), ("set the fan to 80", "fan", "set", 80, "fan"),
    ("switch on the fan", "fan", "on", None, "fan"), ("switch off the fan", "fan", "off", None, "fan"),
    ("set the fan to 30", "fan", "set", 30, "fan"), ("set the fan to 50", "fan", "set", 50, "fan"),
] + [(p, d, a, v, "reworded") for p, d, a, v, c in CASES if c == "paraphrase"] + [
    ("I can't see anything in the kitchen", "kitchen_light", "on", None, "reworded"),
    ("no need for the kitchen light anymore", "kitchen_light", "off", None, "reworded"),
    ("I'm feeling cold, stop the fan", "fan", "off", None, "reworded"),
]


# ---------------------------------------------------------------- helpers
def other_backend_running() -> bool:
    seen = []
    c = make_client("piper-test-check")
    c.on_message = lambda _c, _u, m: seen.append(m.payload)
    if config.MQTT_USER:
        c.username_pw_set(config.MQTT_USER, config.MQTT_PASS)
    try:
        c.connect(config.MQTT_HOST, config.MQTT_PORT)
    except OSError:
        sys.exit("  Cannot reach the MQTT broker. Start Mosquitto first.")
    c.loop_start()
    time.sleep(0.5)
    c.subscribe(f"{config.TOPIC_ROOT}/availability/{config.BACKEND_ID}")
    time.sleep(1.0)
    c.loop_stop()
    c.disconnect()
    return b"online" in seen


def wait_house(home, want=True, limit=120.0) -> bool:
    end = time.time() + limit
    while time.time() < end:
        if home.house_online == want:
            return True
        time.sleep(0.05)
    return False


def snap(home) -> dict:
    return {d: (s.state, s.value if d == "fan" and s.state == "on" else 0) for d, s in home.states.items()}


def prepare(home, dev, action, value, phrase) -> str:
    """Put the device in the OPPOSITE state, so a pass always means something really changed."""
    if dev is None:
        return ""
    if action in ("on", "off"):
        for d in devs(dev):
            ok, msg = home.command(d, "off" if action == "on" else "on", source="rule")
            if not ok:
                break
    else:
        ok, msg = home.command(dev, "set", 80 if "strong" in phrase else 100, source="rule")
    time.sleep(1.5)                                    # let the fan reach its speed
    return "" if ok else msg


def show(state) -> str:
    return f"on {state[1]}%" if state[1] else state[0]


def judge(case, before, after, res) -> tuple[bool, str]:
    phrase, dev, action, value, _ = case
    changed = [d for d in before if before[d] != after[d]]
    if dev is None:
        if res["accepted"] or changed:
            return False, f"should do nothing, but sent {res['accepted']} / changed {changed}"
        return True, "nothing changed"
    extra = [d for d in changed if d not in devs(dev)]
    if extra:
        return False, f"also changed {', '.join(extra)}"
    if not res["accepted"]:
        return False, "no order was sent"
    if not res["all_ok"]:
        return False, "the house board did not confirm"
    want = "off" if action == "off" else "on"
    wrong = [d for d in devs(dev) if after[d][0] != want]
    if wrong:
        return False, f"the board says {', '.join(wrong)} not {want}"
    val = after[devs(dev)[0]][1]
    if action == "set" and value is not None and abs(val - value) > 15:
        return False, f"fan is {val} %, expected about {value} %"
    if action == "set" and value is None and not 0 < val < before[dev][1]:
        return False, f"fan is {val} %, expected slower than {before[dev][1]} %"
    return True, "ok"


def expected(case) -> str:
    _, dev, action, value, _ = case
    if dev is None:
        return "nothing changes"
    name = "all 3 lights" if dev == LIGHTS else config.DEVICES[dev]["friendly"]
    if action != "set":
        return f"{name} {action}"
    return f"{name} about {value} %" if value is not None else f"{name} slower"


def gemini_reason() -> str:
    e = str(getattr(gemini_client, "last_error", "") or "no reason given")
    low = e.lower()
    if "429" in e or "resource_exhausted" in low:
        day = "perday" in low.replace(" ", "").replace("_", "")
        return ("the free limit for today is used up (429). Try again tomorrow or use another key." if day
                else "too many questions in a short time (429).")
    if "404" in e:
        return f"Google does not know this model name or version (404). Waiting will not help. {e[:160]}"
    if "503" in e or "unavailable" in low or "overloaded" in low:
        return "Google's server is busy (503)."
    if "api key" in low or "api_key" in low or "401" in e or "403" in e:
        return "the Gemini key was refused. Check robot_server/.env."
    if "getaddrinfo" in low or "connect" in low or "resolve" in low:
        return "no internet connection."
    return e[:200]


def run_phrase(home, diary, case, rnd, rec, eyes, not_run) -> None:
    phrase, dev, action, value, cat = case
    problem = prepare(home, dev, action, value, phrase)
    if problem:
        print(f"      SKIPPED, could not prepare the device: {problem}")
        not_run.append(f"Round {rnd}: {phrase} ({problem})")
        return
    if dev is not None:
        print(f"      (Getting ready: the script itself just set {', '.join(devs(dev))} to {show(snap(home)[devs(dev)[0]])}. Not PIPER.)")
    tries = 0
    while True:
        before, fails = snap(home), gemini_client.fallback_count
        res = pipeline.process(phrase, home, diary, source="voice", remember=False)
        if gemini_client.fallback_count == fails:
            break
        # Gemini did not answer, so the keywords did. That is not a test of Gemini: ask again.
        tries += 1
        rec.info["Gemini did not answer"] = f"{int(rec.info.get('Gemini did not answer', '0').split()[0]) + 1} times (asked again, not counted)"
        rec.info["Last Gemini error"] = gemini_reason()
        print(f"      Gemini did not answer: {gemini_reason()}")
        if tries <= 2 and "(404)" not in gemini_reason():
            wait = 20 * tries
            print(f"      Waiting {wait} s, then trying the same sentence again...")
            time.sleep(wait)
        elif ask("Still no answer. Enter = try again, q = stop and save the finished tests.").lower().startswith("q"):
            raise KeyboardInterrupt
        prepare(home, dev, action, value, phrase)
    time.sleep(0.4)
    after = snap(home)
    ok, why = judge(case, before, after, res)
    t, dropped = res["timing_ms"], gemini_client.fallback_count > fails
    if dropped:
        why += " | Gemini failed, keywords answered"
    saw = ""
    print(f"      PIPER said: {res['speech']}")
    if eyes and ok:                          # nothing to look for if it already failed
        q = "Look at the house. Did NOTHING change?" if dev is None else f"Look at the house. Did you see: {expected(case)}?"
        a = ask(q + "  [Enter = yes, n = no]").lower()
        saw = "no" if a.startswith("n") else "yes"
        if saw == "no":
            ok, why = False, f"not seen on the real house | {why} | note: {ask('What happened instead?')}"
    print(f"      {'PASS' if ok else 'FAIL'}  ({why})   Gemini {t['llm']:.0f} ms, house {t['mqtt_roundtrip']:.0f} ms")
    rec.add(round=rnd, type=cat, phrase=phrase, expected=expected(case),
            before=", ".join(show(before[d]) for d in devs(dev)), after=", ".join(show(after[d]) for d in devs(dev)),
            piper_said=res["speech"], wording_from=SOURCE.get(phrase, "OURS"),
            has_house_word="yes" if HOUSE_WORD.search(phrase) else "no",
            order_sent="; ".join(f"{c['device']} {c['action']} {c.get('value', '')}".strip() for c in res["accepted"]),
            board_confirmed="" if dev is None else ("yes" if res["accepted"] and res["all_ok"] else "no"),
            seen_by_eye=saw, result="PASS" if ok else "FAIL", reason=why,
            brain="keywords (Gemini failed)" if dropped else res["llm_mode"],
            llm_ms=t["llm"], mqtt_ms=t["mqtt_roundtrip"], total_ms=t["backend_total"])


TIME_HEAD = ["Part", "Count", "Median", "Mean", "Std dev", "Fastest", "95 % within", "Slowest"]


def time_row(name, vals):
    if not vals:
        return [name, 0] + ["-"] * 6
    s = times(vals)
    return [name, s["n"]] + [f"{s[k]:.0f} ms" for k in ("median", "mean", "sd", "min", "p95", "max")]


def speed_section(rows):
    live = [r for r in rows if r["result"] == "PASS" and r["order_sent"] and "failed" not in r["brain"]]
    return [time_row("Understanding the sentence (Gemini or keywords)", [r["llm_ms"] for r in live]),
            time_row("House: order out and confirmation back", [r["mqtt_ms"] for r in live]),
            time_row("Whole command", [r["total_ms"] for r in live])]


# ---------------------------------------------------------------- the tests
def test_commands(home, diary, rec, a):
    cases = {"commands": PHRASES, "vocab": VOCAB}.get(rec.test, SPEED)
    rounds = a.rounds if rec.test == "commands" else 1
    not_run: list[str] = []
    try:
        for rnd in range(1, rounds + 1):
            for i, case in enumerate(cases, 1):
                print(f"\n  Round {rnd}, test {i} of {len(cases)}:  \"{case[0]}\"   expect: {expected(case)}")
                run_phrase(home, diary, case, rnd, rec, rec.test in ("commands", "vocab") and not a.auto and rec.info["House"].startswith("Real"), not_run)
                time.sleep(a.delay)
    except KeyboardInterrupt:
        rec.info["Note"] = "Stopped early by the tester"
    rows = rec.rows
    if not rows:
        return
    overall = acc_row("All", rows)
    pct = 100 * sum(r["result"] == "PASS" for r in rows) / len(rows)
    lo, _ = wilson(sum(r["result"] == "PASS" for r in rows), len(rows))
    groups = list(dict.fromkeys(r["type"] for r in rows))
    acc = [acc_row(LABEL.get(g, g.capitalize()), [r for r in rows if r["type"] == g]) for g in groups] + [overall]
    dropped = sum("failed" in r["brain"] for r in rows)
    say = [f"Accuracy = passes / tests = {overall[1]} = {overall[2]}. "
           f"95 % confidence interval (Wilson): {overall[3]}.",
           f"Target {TARGET:.0f} %: {'reached' if pct >= TARGET else 'not reached'}. "
           + ("The whole interval is above the target." if lo >= TARGET else
              "The interval goes below the target, so more tests are needed to be sure." if pct >= TARGET else ""),
           "The same phrases are repeated in each round, so the tests are not fully independent. "
           "The real uncertainty is a little larger than the interval shows.",
           f"Keywords answered instead of Gemini in {dropped} of {len(rows)} counted tests."]
    if rounds == 1:
        say = [x for x in say if "in each round" not in x]
    silent = list(dict.fromkeys(r["phrase"] for r in rows if r["has_house_word"] == "no" and r["expected"] != "nothing changes"))
    if silent:
        say.append("Tested by typing straight to the house program. When spoken to the robot, these would NOT reach the house, "
                   "because they have no word such as light or fan: " + "; ".join(silent) + ".")
    if rec.test == "vocab":
        say.append("Wording from Home Assistant (CC BY 4.0), CLINC150 (CC BY 3.0), Singapore and Malaysian English, and the team. "
                   "The source of each phrase is in trials.csv.")
    if not_run:
        say.append("Not run (not counted): " + "; ".join(not_run))
    trial_head = ["Test", "Round", "Said", "Expected", "Before", "After", "PIPER said", "Seen", "Result", "Reason", "Total"]
    trial_rows = [[r["no"], r["round"], r["phrase"], r["expected"], r["before"], r["after"], r["piper_said"],
                   r["seen_by_eye"] or "-", r["result"], r["reason"], f"{r['total_ms']:.0f} ms"] for r in rows]
    a_sec = [("Accuracy", "table", (["Type", "Passed", "Accuracy", "95 % interval"], acc)), ("What it means", "text", say)]
    s_sec = [("Speed (passed commands only)", "table", (TIME_HEAD, speed_section(rows)))]
    if rec.test == "speed":
        per = [time_row(g.capitalize() + ", whole command",
                        [r["total_ms"] for r in rows if r["type"] == g and r["result"] == "PASS"]) for g in groups]
        s_sec.append(("Speed by type", "table", (TIME_HEAD, per)))
        s_sec.append(("How to read it", "text", [
            "Typed text in, house confirmation back. Listening, speech to text and PIPER's voice are not included.",
            "Median is the middle value. It is fairer than the mean when a few replies are very slow."]))
    rec.report((s_sec + a_sec if rec.test == "speed" else a_sec + s_sec)
               + [("Every test", "table", (trial_head, trial_rows))])
    print(f"  ACCURACY {overall[1]} = {overall[2]}   (95 % interval {overall[3]})")
    for r in speed_section(rows):
        print(f"  {r[0]:50s} median {r[2]:>8}   slowest {r[7]:>8}")


def test_stove(home, diary, rec, a):
    warn, cut = config.RULES["stove_warn_after_s"], config.RULES["stove_cutoff_after_s"]
    said: list[tuple] = []
    eng = RuleEngine(home, diary, speak=lambda t: said.append((time.time(), t)), alert=lambda t: None)
    count = lambda: home.sensors.get("stove_unattended_seconds", home.sensors.get("stove_on_seconds", {})).get("value", "")   # noqa: E731
    try:
        for i, kind in enumerate(["left alone"] * a.trials + ["person returns"] * (0 if a.alone else a.trials // 2), 1):
            print(f"\n  Trial {i}: {kind.upper()}")
            if home.states["stove"].state == "on":
                home.command("stove", "off", source="rule")
            end = time.time() + 20                       # let the board's old count return to 0
            while time.time() < end and (count() or 0) > 0:
                time.sleep(0.2)
            eng.tick()                                   # server.py ticks all the time: with the stove off this re-arms the warning
            ask("Press Enter, then press the stove knob ON" +
                (" and move away from the sensor." if kind == "left alone" else
                 ". Pass your hand in front of the sensor every 15 s until told to stop."))
            end = time.time() + 60
            while home.states["stove"].state != "on" and time.time() < end:
                time.sleep(0.05)
            if home.states["stove"].state != "on":
                print("      The stove did not switch on. Trial skipped.")
                continue
            t0, warned, wc, last = time.time(), None, "", 0.0
            said.clear()
            limit = cut + 45 if kind == "left alone" else cut + 30
            while time.time() - t0 < limit and home.states["stove"].state == "on":
                if time.time() - last >= 5:                      # same 5 s tick as server.py
                    eng.tick()
                    last = time.time()
                early = [t for t, words in said if "turned the stove off" not in words]     # not the "I have turned it off" sentence
                if early and warned is None:
                    warned, wc = early[0] - t0, count()
                    print(f"      warning after {warned:.0f} s")
                time.sleep(0.05)
            off = home.states["stove"].state == "off"
            t_off, src = time.time() - t0, home.states["stove"].source if off else ""
            if kind == "left alone":
                ok = off and src in ("rule", "auto") and warned is not None
                why = f"cut by {'laptop' if src == 'rule' else 'house board' if src == 'auto' else src or 'nobody'}" + (
                    "" if warned is not None else ", no warning")
            else:
                ok, why = not off, "stayed on" if not off else f"switched off ({src}) while someone was there"
                if not off:
                    print("      You can stop now.")
                    home.command("stove", "off", source="rule")
            print(f"      {'PASS' if ok else 'FAIL'}  {why}" + (f" after {t_off:.0f} s" if off else ""))
            rec.add(type=kind, warning_after_s=round(warned, 1) if warned is not None else "",
                    board_count_at_warning=wc, off_after_s=round(t_off, 1) if off else "",
                    switched_off_by=src, result="PASS" if ok else "FAIL", reason=why)
    except KeyboardInterrupt:
        rec.info["Note"] = "Stopped early by the tester"
    if not rec.rows:
        return
    rec.info["Settings"] = f"warning {warn} s, laptop cut-off {cut} s, checked every 5 s"
    acc = [acc_row(k.capitalize(), [r for r in rec.rows if r["type"] == k])
           for k in dict.fromkeys(r["type"] for r in rec.rows)]
    cuts = [r["off_after_s"] for r in rec.rows if r["type"] == "left alone" and r["result"] == "PASS"]
    warns = [r["warning_after_s"] for r in rec.rows if r["type"] == "left alone" and r["warning_after_s"] != ""]
    note = ["Times start when the stove is switched on. The board starts its own count again each time it sees someone, "
            "so a sighting near the start makes the time longer."]
    if warns:
        s = times(warns)
        note.insert(0, f"Spoken warning came first in {len(warns)} of {sum(r['type'] == 'left alone' for r in rec.rows)} trials: "
                       f"median {s['median']:.0f} s, fastest {s['min']:.0f} s, slowest {s['max']:.0f} s.")
    if cuts:
        s = times(cuts)
        note.insert(0, f"Time until the stove was off: median {s['median']:.0f} s, fastest {s['min']:.0f} s, slowest {s['max']:.0f} s.")
    rec.report([("Result", "table", (["Case", "Passed", "Rate", "95 % interval"], acc)), ("What it means", "text", note),
                ("Every trial", "table", (list(rec.rows[0]), [list(r.values()) for r in rec.rows]))])


def test_unplug(home, diary, rec, a):
    def five(stage):
        for p, d, act, v, c in SPEED[:5]:
            before = time.time()
            res = pipeline.process(p, home, diary, source="voice", remember=False)
            sent = bool(res["accepted"])
            ok = sent and not res["all_ok"]
            why = "admitted the problem" if ok else ("no order was understood" if not sent else "claimed it worked")
            print(f"      \"{p}\" -> {res['speech']}   {'PASS' if ok else 'FAIL'}")
            rec.add(type=stage, phrase=p, piper_said=res["speech"], seconds=round(time.time() - before, 1),
                    result="PASS" if ok else "FAIL", reason=why)
    try:
        ask("UNPLUG the house board, then press Enter at once.")
        t0 = time.time()
        five("straight away")
        print("\n      Waiting until PIPER is told that the board is offline (up to 2 minutes)...")
        rec.info["Marked offline after"] = f"{time.time() - t0:.0f} s" if wait_house(home, False) else "not within 2 minutes"
        five("after it is marked offline")
        ask("Press Enter and plug the board in at the same moment.")
        t0 = time.time()
        back = wait_house(home, True, 180)
        while back and not home.command("living_light", "on", source="rule")[0] and time.time() - t0 < 200:
            time.sleep(0.5)
        rec.info["Working again after"] = f"{time.time() - t0:.0f} s" if back else "not within 3 minutes"
    except KeyboardInterrupt:
        rec.info["Note"] = "Stopped early by the tester"
    if rec.rows:
        acc = [acc_row(k.capitalize(), [r for r in rec.rows if r["type"] == k])
               for k in dict.fromkeys(r["type"] for r in rec.rows)]
        rec.report([("Did PIPER admit it could not reach the house?", "table", (["Stage", "Passed", "Rate", "95 % interval"], acc)),
                    ("Every command", "table", (list(rec.rows[0]), [list(r.values()) for r in rec.rows]))])


def test_many(home, diary, rec, a):
    steps = [(d, x) for d in ("living_light", "bedroom_light", "kitchen_light", "fan") for x in ("on", "off")]
    try:
        for i in range(a.count):
            dev, act = steps[i % len(steps)]
            t = time.perf_counter()
            ok, msg = home.command(dev, act, source="voice")
            ms = (time.perf_counter() - t) * 1000
            ok = ok and home.states[dev].state == act
            rec.add(type=dev, order=act, result="PASS" if ok else "FAIL", reason=msg, mqtt_ms=round(ms, 1))
            print(f"\r      {i + 1} of {a.count} sent, {sum(r['result'] == 'PASS' for r in rec.rows)} confirmed", end="")
            time.sleep(0.2)
    except KeyboardInterrupt:
        rec.info["Note"] = "Stopped early by the tester"
    if rec.rows:
        print()
        rec.report([("Orders confirmed by the house board", "table", (["", "Confirmed", "Rate", "95 % interval"], [acc_row("All", rec.rows)])),
                    ("Speed (order out and confirmation back)", "table",
                     (TIME_HEAD, [time_row("House", [r["mqtt_ms"] for r in rec.rows if r["result"] == "PASS"])])),
                    ("Every order", "table", (list(rec.rows[0]), [list(r.values()) for r in rec.rows]))])


TESTS = {"commands": ("Test 1, command accuracy", test_commands), "vocab": ("Test 1v, many ways to say it", test_commands),
         "speed": ("Test 2, speed", test_commands),
         "stove": ("Test 3, stove cut-off", test_stove), "unplug": ("Test 4, house board unplugged", test_unplug),
         "many": ("Test 5, many orders", test_many)}


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("test", choices=TESTS)
    p.add_argument("--rounds", type=int, default=3)
    p.add_argument("--trials", type=int, default=10, help="stove: trials left alone (half as many with a person)")
    p.add_argument("--alone", action="store_true", help="stove: only the left alone trials")
    p.add_argument("--count", type=int, default=100, help="many: number of orders")
    p.add_argument("--llm", choices=["gemini", "keywords"], default="gemini")
    p.add_argument("--delay", type=float, default=4.0, help="seconds between phrases (Gemini free limit)")
    p.add_argument("--auto", action="store_true", help="do not ask what you saw")
    a = p.parse_args()
    logging.basicConfig(level=logging.CRITICAL)

    if other_backend_running():
        sys.exit("  Another PIPER backend is running. Close server.py / main.py first, so its rules cannot disturb the test.")
    if a.llm == "keywords":
        gemini_client._model = None
        a.delay = min(a.delay, 1.0)
    elif gemini_client._model is None and a.test in ("commands", "vocab", "speed", "unplug"):
        sys.exit("  Gemini is not ready (no key or package). Fix that, or use  --llm keywords.")
    home = SmartHome()
    if not home.connect() or not wait_house(home, True, 10):
        sys.exit("  The house board is offline. Power it, wait for Wi-Fi, and try again.")
    time.sleep(1.0)
    real = input("\n  Is this the REAL house board? [Enter = yes, n = simulated house] ").strip().lower() != "n"
    title, fn = TESTS[a.test]
    rec = Record(a.test, {"Test": title, "Date": f"{datetime.now():%d %b %Y, %H:%M}",
                          "House": "Real house board" if real else "SIMULATED house",
                          "Brain": f"Gemini ({gemini_client.MODEL_NAME})" if gemini_client._model else "Keywords only (no AI)"})
    if a.test in ("stove", "many"):
        rec.info["Brain"] = "Not used in this test"
    print(f"\n  {title}   |   {rec.info['House']}   |   {rec.info['Brain']}\n  Press Ctrl+C to stop early. Every finished trial is saved.")
    try:
        fn(home, Diary(), rec, a)
    finally:
        home.stop()


if __name__ == "__main__":
    main()
