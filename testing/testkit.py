"""Shared by smart_home_test.py and memory_test.py: statistics and the written record."""
from __future__ import annotations

import csv
import html
import math
import statistics
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "piper-smart-home" / "backend"
ROBOT = ROOT / "robot_server"
RESULTS = Path(__file__).resolve().parent / "results"


def ask(q: str) -> str:
    return input(f"      {q} ").strip()


# ---------------------------------------------------------------- statistics
def wilson(k: int, n: int) -> tuple[float, float]:
    """95 % confidence interval for k passes out of n (Wilson score method)."""
    if not n:
        return 0.0, 100.0
    z, p = 1.96, k / n
    d = 1 + z * z / n
    mid = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, 100 * (mid - half)), min(100.0, 100 * (mid + half))


def times(v: list[float]) -> dict:
    v = sorted(v)
    return {"n": len(v), "median": statistics.median(v), "mean": statistics.mean(v),
            "sd": statistics.stdev(v) if len(v) > 1 else 0.0, "min": v[0],
            "p95": v[max(0, math.ceil(0.95 * len(v)) - 1)], "max": v[-1]}


# ---------------------------------------------------------------- the record
class Record:
    def __init__(self, test: str, info: dict):
        self.test, self.info, self.rows = test, info, []
        self.dir = RESULTS / f"{datetime.now():%Y-%m-%d_%H%M%S}_{test}"
        self.dir.mkdir(parents=True)

    def add(self, **row):
        self.rows.append({"no": len(self.rows) + 1, "time": f"{datetime.now():%H:%M:%S}", **row})
        with open(self.dir / "trials.csv", "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(self.rows[0]))      # saved after every trial
            w.writeheader()
            w.writerows(self.rows)

    def report(self, sections: list[tuple]):
        e = lambda x: html.escape(str(x))                              # noqa: E731

        def table(head, rows):
            body = "".join("<tr>" + "".join(
                f'<td class="{str(c).split()[0].lower() if str(c).split()[:1] in (["PASS"], ["FAIL"]) else ""}">{e(c)}</td>'
                for c in r) + "</tr>" for r in rows)
            return ("<table><tr>" + "".join(f"<th>{e(h)}</th>" for h in head) + f"</tr>{body}</table>")

        out = [f"<h1>PIPER: {e(self.info['Test'])}</h1>", table(["Setup", ""], self.info.items())]
        for title, kind, data in sections:
            out.append(f"<h2>{e(title)}</h2>")
            out.append(table(*data) if kind == "table" else
                       "".join(f"<p>{e(p)}</p>" for p in data))
        page = ("<!doctype html><meta charset=utf-8><title>PIPER test</title><style>"
                "body{font:15px/1.5 Segoe UI,Arial,sans-serif;max-width:1050px;margin:32px auto;padding:0 16px;color:#1b1b1b}"
                "table{border-collapse:collapse;margin:8px 0 20px;width:100%}th,td{border:1px solid #ccc;padding:5px 8px;"
                "text-align:left;vertical-align:top}th{background:#f1f1ee}.pass{background:#d9f0da}.fail{background:#f6d3d3}"
                "tr{break-inside:avoid}</style>" + "".join(out))
        (self.dir / "report.html").write_text(page, encoding="utf-8")
        print(f"\n  Saved: {self.dir}\n         report.html (open in a browser)   trials.csv (open in Excel)\n")


def acc_row(name, rows):
    k, n = sum(r["result"] == "PASS" for r in rows), len(rows)
    lo, hi = wilson(k, n)
    return [name, f"{k} of {n}", f"{100 * k / n:.1f} %", f"{lo:.1f} to {hi:.1f} %"]
