"""Caregiver page: plan the month on a calendar (appointments and other
one-off events on a date, plus repeating medicines and activities), and see
and fix what PIPER remembers. Everything is saved in piper_diary.db, the same database
PIPER talks from, and PIPER uses a change on its next sentence.

It runs on its own, separately from PIPER, so the schedule can be changed
while PIPER is off. Everything is saved straight into piper_diary.db, and
PIPER reads it when it starts and before every reply, so it is always up to
date.

    install_caregiver_page.bat     start it hidden at every Windows sign-in (once)
    start_caregiver_page.bat       start it now, in a window
    python caregiver_page.py       the same, by hand

Open http://localhost:5050 on this laptop, or http://<laptop IP>:5050 on a
phone on the same Wi-Fi (the Settings section shows the exact address).

The PIN is in .env.caregiver and can be changed under Settings. It is asked
for on every device. Without a PIN only this laptop can open the page.
"""
from __future__ import annotations

import calendar
import logging
import os
import re
import secrets
import socket
import sys
import threading
import time
from datetime import date as Date
from datetime import datetime, timedelta

from flask import Flask, redirect, render_template_string, request, session, url_for

from config import CAREGIVER_ENV, CAREGIVER_PIN, CAREGIVER_PORT, CAREGIVER_SECRET
from services import memory_service

DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
MAX_TRIES, LOCK_SECONDS = 5, 60             # wrong PINs before a device must wait


def _save_setting(key: str, value: str) -> None:
    """Write KEY=value into .env.caregiver, keeping its other lines."""
    lines = []
    if CAREGIVER_ENV.exists():
        lines = [l for l in CAREGIVER_ENV.read_text(encoding="utf-8").splitlines()
                 if not l.startswith(f"{key}=")]
    lines.append(f"{key}={value}")
    CAREGIVER_ENV.write_text("\n".join(lines) + "\n", encoding="utf-8")


if not CAREGIVER_SECRET:                    # first run: make a sign-in key and keep it
    CAREGIVER_SECRET = secrets.token_hex(32)
    try:
        _save_setting("CAREGIVER_SECRET", CAREGIVER_SECRET)
    except OSError:
        pass                                # still works; devices sign in again after a restart

app = Flask(__name__)
app.secret_key = CAREGIVER_SECRET
app.config.update(PERMANENT_SESSION_LIFETIME=timedelta(days=30), SESSION_COOKIE_SAMESITE="Lax")
_failed: dict = {}                          # device address -> (wrong tries, first try time)


# ---------------------------------------------------------------------------
# Access
# ---------------------------------------------------------------------------

def _from_this_laptop() -> bool:
    """True only for a browser on the laptop itself. Requests that arrive
    through Tailscale's HTTPS proxy also come from 127.0.0.1, but carry its
    headers, so they are treated as remote and need the PIN."""
    proxied = any(h in request.headers for h in (
        "Tailscale-User-Login", "X-Forwarded-For", "X-Forwarded-Proto", "Forwarded"))
    return request.remote_addr in ("127.0.0.1", "::1") and not proxied


@app.after_request
def _secure_headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "same-origin"
    if not _from_this_laptop():
        resp.headers["Strict-Transport-Security"] = "max-age=31536000"
    return resp


@app.before_request
def _check_access():
    app.config["SESSION_COOKIE_SECURE"] = not _from_this_laptop()   # cookie only over HTTPS
    if not CAREGIVER_PIN and not _from_this_laptop():
        return "Set a PIN on the laptop (Settings) before opening this page from another device.", 403
    if request.endpoint in ("login", "static"):
        return None
    if CAREGIVER_PIN and not session.get("ok") and not _from_this_laptop():
        return redirect(url_for("login"))
    if request.method == "POST" and request.form.get("token") != session.get("token"):
        return redirect(_home_url(msg="Please try again (the page had expired)."))
    return None


@app.context_processor
def _token():
    session.setdefault("token", secrets.token_hex(16))
    return {"token": session["token"]}


@app.route("/login", methods=["GET", "POST"])
def login():
    if not CAREGIVER_PIN:
        session["ok"] = True
        return redirect(_home_url())
    who, now, problem = request.remote_addr, time.time(), ""
    tries, since = _failed.get(who, (0, now))
    if tries >= MAX_TRIES and now - since < LOCK_SECONDS:
        problem = f"Too many wrong PINs. Please wait {int(LOCK_SECONDS - (now - since)) + 1} seconds."
    elif request.method == "POST":
        if secrets.compare_digest(request.form.get("pin", ""), CAREGIVER_PIN):
            _failed.pop(who, None)
            session.clear()
            session.permanent = True        # stays signed in for 30 days on this device
            session["ok"] = True
            return redirect(_home_url())
        tries = 1 if now - since >= LOCK_SECONDS else tries + 1
        _failed[who] = (tries, since if tries > 1 else now)
        problem = "That PIN is not right."
    return render_template_string(PAGE, body="login.html", problem=problem, title="Sign in")


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.post("/settings/pin")
def change_pin():
    global CAREGIVER_PIN
    new, again = request.form.get("new_pin", "").strip(), request.form.get("again", "").strip()
    if not re.fullmatch(r"\d{4,8}", new):
        return redirect(_home_url(error="The PIN must be 4 to 8 digits.") + "#settings")
    if new != again:
        return redirect(_home_url(error="The two PINs are not the same.") + "#settings")
    try:
        _save_setting("CAREGIVER_PIN", new)
    except OSError as e:
        return redirect(_home_url(error=f"Could not save the PIN ({e}).") + "#settings")
    CAREGIVER_PIN = new
    return redirect(_home_url(msg="PIN changed. Other devices will need the new PIN "
                                        "next time they sign in.") + "#settings")


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------

def _month_arg(value: str | None) -> Date:
    try:
        return datetime.strptime(value or "", "%Y-%m").date()
    except ValueError:
        return Date.today().replace(day=1)


def _day_arg(value: str | None) -> Date | None:
    try:
        return datetime.strptime(value or "", "%Y-%m-%d").date()
    except ValueError:
        return None


def _with_when(item: dict) -> dict:
    item["when"] = ", ".join(memory_service.spoken_time(t) for t in item["times"])
    return item


def _calendar(mem, month: Date, selected: Date) -> list:
    """Weeks of day cells for the month grid (Monday first)."""
    today, weeks = Date.today(), []
    for week in calendar.Calendar(firstweekday=0).monthdatescalendar(month.year, month.month):
        row = []
        for d in week:
            pairs = mem.doses_on(datetime.combine(d, datetime.min.time()))
            events = [(memory_service.spoken_time(t), i) for t, i in pairs if i["date"]]
            routine = [(memory_service.spoken_time(t), i) for t, i in pairs
                       if not i["date"] and i["kind"] == "activity"]
            meds = sum(1 for _, i in pairs if not i["date"] and i["kind"] == "medicine")
            row.append(dict(date=d, iso=d.isoformat(), num=d.day, in_month=d.month == month.month,
                            today=d == today, selected=d == selected, past=d < today,
                            events=events, routine=routine, meds=meds))
        weeks.append(row)
    return weeks


_PHONE_UA = re.compile(r"Mobi|Android|iPhone|iPod", re.I)


def _is_phone() -> bool:
    """Phone layout for phones, laptop layout otherwise; the footer link switches."""
    chosen = request.cookies.get("view")
    if chosen in ("phone", "laptop"):
        return chosen == "phone"
    return bool(_PHONE_UA.search(request.headers.get("User-Agent", "")))


def _home_url(**kw) -> str:
    tab = request.form.get("tab") or request.args.get("tab")
    if tab:
        kw.setdefault("tab", tab)
    return url_for("home", **kw)


@app.route("/view/<mode>")
def switch_view(mode):
    r = redirect(url_for("home"))
    if mode in ("phone", "laptop"):
        r.set_cookie("view", mode, max_age=365 * 86400, samesite="Lax")
    return r


@app.route("/")
def home():
    if not memory_service.available():
        return render_template_string(PAGE, title="Memory is off", body="off.html",
                                      why=memory_service.describe_memory())
    mem = memory_service.memory
    selected = _day_arg(request.args.get("day")) or Date.today()
    month = _month_arg(request.args.get("month")) if request.args.get("month") \
        else selected.replace(day=1)
    items = [_with_when(i) for i in mem.schedule()]
    edit_id = request.args.get("edit", type=int)
    editing = next((i for i in items if i["id"] == edit_id), None)
    if editing and editing["date"]:
        selected = _day_arg(editing["date"]) or selected

    talk_day = request.args.get("talk_day") or Date.today().isoformat()
    try:
        talk = [(datetime.fromtimestamp(ts).strftime("%H:%M"),
                 "User" if who == "person" else "PIPER", text)
                for ts, who, text, _ in mem.transcript(talk_day)]
    except ValueError:
        talk, talk_day = [], Date.today().isoformat()

    day_list = [(memory_service.spoken_time(t), i)
                for t, i in mem.doses_on(datetime.combine(selected, datetime.min.time()))]
    upcoming = [_with_when(i) for i in mem.events(Date.today().isoformat(),
                                                  (Date.today() + timedelta(days=60)).isoformat())]
    for i in upcoming:
        d = _day_arg(i["date"])
        i["date_label"] = f"{d:%a} {d.day} {d:%b}"
    prev_month = (month - timedelta(days=1)).replace(day=1)
    next_month = (month + timedelta(days=32)).replace(day=1)
    phone = _is_phone()
    tab = request.args.get("tab") or ("add" if edit_id or request.args.get("error") else "today")
    if phone and request.args.get("day") and not request.args.get("tab"):
        tab = "calendar"
    return render_template_string(
        MPAGE if phone else PAGE, title="PIPER caregiver", body="mobile.html" if phone else "home.html",
        tab=tab, remote_url=_remote_url(),
        weeks=_calendar(mem, month, selected), month=month, month_name=f"{month:%B %Y}",
        prev_month=f"{prev_month:%Y-%m}", next_month=f"{next_month:%Y-%m}",
        this_month=f"{Date.today():%Y-%m}", selected=selected.isoformat(),
        selected_name=f"{selected:%A} {selected.day} {selected:%B %Y}",
        selected_is_today=selected == Date.today(), day_list=day_list,
        repeating=[i for i in items if not i["date"]], upcoming=upcoming, editing=editing,
        once_default=(editing["date"] is not None) if editing else bool(request.args.get("day")),
        notes=[(n[0], datetime.fromtimestamp(n[1]).strftime("%d %b %Y"), n[2], n[3])
               for n in mem.notes()],
        talk=talk, talk_day=talk_day, days=DAYS, weekday_names=DAYS,
        has_pin=bool(CAREGIVER_PIN), on_laptop=_from_this_laptop(),
        msg=request.args.get("msg", ""), error=request.args.get("error", ""))


@app.post("/schedule")
def save_schedule():
    form = request.form
    once = form.get("repeat") == "once"
    days = form.getlist("days")
    when = form.get("date", "") if once else None
    if once and not when:
        return redirect(_home_url(error="Not saved: please pick the date.",
                                edit=form.get("id"), day=form.get("back_day")) + "#form")
    try:
        memory_service.memory.save_schedule_item(
            kind=form.get("kind", "medicine"), name=form.get("name", ""),
            times=form.get("times", ""), dose=form.get("dose", ""),
            days=days if days and len(days) < 7 else "daily", date=when,
            instructions=form.get("instructions", ""),
            item_id=form.get("id", type=int))
    except ValueError as e:
        return redirect(_home_url(error=f"Not saved: {e}.", edit=form.get("id"),
                                day=form.get("back_day")) + "#form")
    name = form.get("name", "").strip()
    if once:
        return redirect(_home_url(day=when, msg=f"Saved {name} on {when}.") + "#calendar")
    return redirect(_home_url(day=form.get("back_day"),
                            msg=f"Saved {name}. Any older timing for it has been replaced."))


@app.post("/schedule/<int:item_id>/delete")
def delete_schedule(item_id):
    memory_service.memory.delete_schedule_item(item_id)
    return redirect(_home_url(day=request.form.get("back_day"),
                            msg="Removed from the schedule.") + "#calendar")


@app.post("/notes")
def add_note():
    from services import notes_service
    try:
        saved, _, replaced = notes_service.add(request.form.get("text", ""))
    except ValueError:
        return redirect(_home_url(error="Type something to save.") + "#notes")
    msg = f"Saved: {saved}." + (f" It replaced: {'; '.join(replaced)}." if replaced else "")
    return redirect(_home_url(msg=msg) + "#notes")


@app.post("/notes/<int:note_id>/delete")
def delete_note(note_id):
    memory_service.memory.delete_note(note_id)
    return redirect(_home_url(msg="Note deleted.") + "#notes")


@app.post("/start-fresh")
def start_fresh():
    if request.form.get("confirm") != "yes":
        return redirect(_home_url(error="Tick the box to confirm.") + "#fresh")
    done = memory_service.memory.clear(conversation=True, notes=True)
    return redirect(_home_url(msg=f"Deleted {done['conversation']} lines of conversation "
                                        f"and {done['notes']} notes. The schedule was kept."))


# ---------------------------------------------------------------------------
# Starting
# ---------------------------------------------------------------------------

def _lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))      # sends nothing; just picks the Wi-Fi address
            return s.getsockname()[0]
    except OSError:
        return "localhost"


_ts_cache = {"at": 0.0, "url": None}


def _remote_url() -> str | None:
    """The page's HTTPS address through Tailscale Serve, e.g.
    https://laptop.tail1234.ts.net, or None if Tailscale is not set up."""
    import json
    import shutil
    import subprocess
    if time.time() - _ts_cache["at"] < 60:
        return _ts_cache["url"]
    url = None
    exe = shutil.which("tailscale") or r"C:\Program Files\Tailscale\tailscale.exe"
    try:
        out = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=5,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        name = json.loads(out.stdout).get("Self", {}).get("DNSName", "").rstrip(".")
        if name:
            url = f"https://{name}"
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    _ts_cache.update(at=time.time(), url=url)
    return url


def _host() -> str:
    # Only this laptop can connect directly (plain http://localhost, which never
    # leaves the laptop). Every other device comes in over HTTPS through
    # Tailscale Serve, which forwards to this address, and needs the PIN.
    return "127.0.0.1"


def address() -> str:
    where = f"http://localhost:{CAREGIVER_PORT}"
    remote = _remote_url()
    if remote:
        where += f"  (other devices, HTTPS: {remote}, PIN needed)"
    return where


def _port_free() -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", CAREGIVER_PORT)) != 0


def start_in_background() -> str:
    """Start the page alongside PIPER. Returns a line for PIPER's start-up output."""
    if not _port_free():
        return f"already open at http://localhost:{CAREGIVER_PORT}"
    logging.getLogger("werkzeug").setLevel(logging.ERROR)     # keep PIPER's log readable
    threading.Thread(target=app.run, daemon=True, name="caregiver-page",
                     kwargs=dict(host=_host(), port=CAREGIVER_PORT,
                                 debug=False, use_reloader=False)).start()
    return address()


# ---------------------------------------------------------------------------
# HTML (no internet needed: everything is in this file)
# ---------------------------------------------------------------------------

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ title }}</title><style>
*{box-sizing:border-box}
body{margin:0;font:15px/1.5 "Segoe UI",system-ui,-apple-system,Roboto,Arial,sans-serif;background:#f4f5f7;color:#1f2937}
a{color:#2563eb;text-decoration:none}a:hover{text-decoration:underline}
header{background:#fff;border-bottom:1px solid #e5e7eb;position:sticky;top:0;z-index:5}
.bar{max-width:1180px;margin:0 auto;padding:0 24px;height:56px;display:flex;align-items:center;gap:28px}
.brand{font-weight:700;font-size:17px;color:#111827;white-space:nowrap}.brand span{font-weight:400;color:#6b7280;margin-left:6px}
nav{display:flex;gap:4px;overflow-x:auto;scrollbar-width:none}nav::-webkit-scrollbar{display:none}nav a{color:#374151;padding:6px 10px;border-radius:6px;white-space:nowrap;font-size:14px}
nav a:hover{background:#f3f4f6;text-decoration:none}
main{max-width:1180px;margin:0 auto;padding:24px}
.grid{display:grid;grid-template-columns:minmax(0,2fr) minmax(300px,1fr);gap:20px;align-items:start}
.card{background:#fff;border:1px solid #e5e7eb;border-radius:8px;margin-bottom:20px;box-shadow:0 1px 2px rgba(16,24,40,.04)}
.card>.head{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:14px 20px;border-bottom:1px solid #e5e7eb}
.card>.head h2{margin:0;font-size:16px;font-weight:600}.card>.body{padding:16px 20px}
.empty{color:#6b7280;margin:4px 0}
table{width:100%;border-collapse:collapse}
.list td,.list th{text-align:left;padding:10px 8px;border-bottom:1px solid #f0f1f3;vertical-align:top}
.list th{font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:#6b7280;font-weight:600;border-bottom:1px solid #e5e7eb}
.list tr:last-child td{border-bottom:0}.muted{color:#6b7280;font-size:13px}
.actions{white-space:nowrap;text-align:right}
label{display:block;font-weight:600;font-size:13px;color:#374151;margin:14px 0 6px}
input[type=text],input[type=password],input[type=date],select{font:inherit;font-size:14px;padding:8px 10px;border:1px solid #d1d5db;border-radius:6px;width:100%;background:#fff;color:#111827}
input:focus,select:focus{outline:2px solid #bfdbfe;border-color:#2563eb}
.row{display:grid;grid-template-columns:1fr 1fr;gap:16px}
.choice{display:flex;align-items:center;gap:12px;flex-wrap:wrap;padding:8px 0}
.choice>label{margin:0;font-weight:500;font-size:14px;min-width:130px;display:flex;align-items:center;gap:6px}
.choice input[type=date]{width:auto}
.days{display:flex;gap:6px;flex-wrap:wrap}.days label{margin:0;font-weight:500;font-size:13px;display:flex;align-items:center;gap:4px;padding:4px 8px;border:1px solid #e5e7eb;border-radius:6px}
.btn,button{font:inherit;font-size:14px;font-weight:500;display:inline-block;padding:7px 14px;border-radius:6px;border:1px solid #2563eb;background:#2563eb;color:#fff;cursor:pointer;text-decoration:none;line-height:1.4}
.btn:hover,button:hover{text-decoration:none;filter:brightness(.95)}
.btn.secondary,button.secondary{background:#fff;color:#374151;border-color:#d1d5db}
button.danger{background:#fff;color:#b42318;border-color:#f1c4c0}
.btn.sm,button.sm{padding:4px 10px;font-size:13px}
form.inline{display:inline}
.alert{padding:10px 14px;border-radius:6px;margin-bottom:16px;font-size:14px}
.alert.ok{background:#ecfdf3;border:1px solid #abefc6;color:#05603a}.alert.bad{background:#fef3f2;border:1px solid #fecdca;color:#b42318}
.pill{display:inline-block;font-size:12px;font-weight:500;padding:1px 8px;border-radius:999px;background:#eef2ff;color:#3730a3;vertical-align:1px}
.pill.med{background:#fff4e5;color:#93370d}.pill.once{background:#e0f2fe;color:#075985}
.calnav{display:flex;align-items:center;gap:8px}.calnav b{font-size:16px;min-width:140px;text-align:center}
table.cal{table-layout:fixed;border:1px solid #e5e7eb}
table.cal th{font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:#6b7280;font-weight:600;padding:8px 6px;text-align:left;background:#f9fafb;border-bottom:1px solid #e5e7eb}
table.cal td{border:1px solid #eef0f2;padding:0;height:104px;vertical-align:top}
table.cal td.out{background:#fafafa}table.cal td.out .num{color:#c0c4cc}table.cal td.past .cell>*{opacity:.65}
.cell{display:block;height:100%;min-height:104px;padding:6px;color:inherit}
.cell:hover{background:#f8fafc;text-decoration:none}
table.cal td.sel{box-shadow:inset 0 0 0 2px #2563eb}
.num{display:inline-block;font-size:13px;font-weight:600;width:24px;height:24px;line-height:24px;text-align:center;border-radius:50%;margin-bottom:2px}
table.cal td.today .num{background:#2563eb;color:#fff}
.cell .ev,.cell .rt,.cell .md{display:block;font-size:12px;line-height:1.35;border-radius:4px;padding:1px 5px;margin:2px 0;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
.ev{background:#e0f2fe;color:#075985}.rt{background:#eef2ff;color:#3730a3}.md{background:#fff4e5;color:#93370d}
.legend{display:flex;gap:16px;margin-top:10px;font-size:12px;color:#6b7280}.legend i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:6px;vertical-align:-1px}
.legend i.ev{background:#38bdf8}.legend i.rt{background:#818cf8}.legend i.md{background:#fb923c}
.dot{display:none}
td.time{width:78px;white-space:nowrap;font-weight:600;font-size:14px}
.talk td:first-child{white-space:nowrap;color:#6b7280;width:60px}
.login{max-width:360px;margin:80px auto}.signout{margin-left:auto}
code{background:#f3f4f6;border:1px solid #e5e7eb;border-radius:4px;padding:1px 6px;font-size:14px}
@media (max-width:900px){.grid{grid-template-columns:1fr}}
@media (max-width:640px){
 main{padding:14px}.bar{padding:0 14px;gap:14px}.brand span{display:none}.row{grid-template-columns:1fr}
 .card>.head,.card>.body{padding-left:14px;padding-right:14px}
 table.cal td{height:54px}.cell{min-height:54px;padding:3px}.cell .ev,.cell .rt,.cell .md,.legend{display:none}
 .dot{display:block;width:6px;height:6px;border-radius:50%;background:#2563eb;margin:2px auto 0}
 .num{width:22px;height:22px;line-height:22px;font-size:12px}
 table.stack tr{display:block;border-bottom:1px solid #f0f1f3;padding:10px 0}
 table.stack th,table.stack tr:has(th){display:none}table.stack td{display:block;border:0;padding:2px 0;width:auto!important;text-align:left}}
</style></head><body>
<header><div class="bar"><div class="brand">PIPER<span>Caregiver</span></div>
{% if body == 'home.html' %}<nav><a href="/#calendar">Calendar</a><a href="/#add">Add</a><a href="/#routine">Routine</a><a href="/#notes">Notes</a><a href="/#talk">Conversation</a><a href="/#settings">Settings</a></nav>
{% if has_pin and not on_laptop %}<form method="post" action="/logout" class="signout"><input type="hidden" name="token" value="{{ token }}"><button class="secondary sm">Sign out</button></form>{% endif %}{% endif %}
</div></header><main>""" + "{% include body %}" + "</main></body></html>"

LOGIN = """<div class="card login"><div class="head"><h2>Sign in</h2></div><div class="body"><form method="post">
{% if problem %}<div class="alert bad">{{ problem }}</div>{% endif %}
<label for="pin">PIN</label><input type="password" id="pin" name="pin" inputmode="numeric" autofocus>
<p><button>Sign in</button></p></form></div></div>"""

OFF = """<div class="card"><div class="head"><h2>Memory is off</h2></div><div class="body">
<p>PIPER could not open its memory database.</p><div class="alert bad">{{ why }}</div></div></div>"""

HOME = """{% if msg %}<div class="alert ok">{{ msg }}</div>{% endif %}
{% if error %}<div class="alert bad">{{ error }}</div>{% endif %}

<div class="grid">
<div class="card" id="calendar"><div class="head"><h2>Calendar</h2>
<div class="calnav"><a class="btn secondary sm" href="?month={{ prev_month }}#calendar" aria-label="Previous month">&lsaquo;</a>
<b>{{ month_name }}</b>
<a class="btn secondary sm" href="?month={{ next_month }}#calendar" aria-label="Next month">&rsaquo;</a>
{% if month.strftime('%Y-%m') != this_month %}<a class="btn secondary sm" href="/#calendar">Today</a>{% endif %}</div></div>
<div class="body"><table class="cal"><tr>{% for d in weekday_names %}<th>{{ d }}</th>{% endfor %}</tr>
{% for week in weeks %}<tr>{% for c in week %}
<td class="{{ 'out' if not c.in_month }} {{ 'today' if c.today }} {{ 'sel' if c.selected }} {{ 'past' if c.past }}">
<a class="cell" href="?day={{ c.iso }}&month={{ month.strftime('%Y-%m') }}#day"><span class="num">{{ c.num }}</span>
{% for t, i in c.events %}<span class="ev">{{ t }} {{ i.name }}</span>{% endfor %}
{% for t, i in c.routine %}<span class="rt">{{ t }} {{ i.name }}</span>{% endfor %}
{% if c.meds %}<span class="md">{{ c.meds }} med{{ 's' if c.meds > 1 }}</span>{% endif %}
{% if c.events or c.routine %}<span class="dot"></span>{% endif %}</a></td>{% endfor %}</tr>{% endfor %}</table>
<div class="legend"><span><i class="ev"></i>Appointment</span><span><i class="rt"></i>Repeating activity</span><span><i class="md"></i>Medicine</span></div>
</div></div>

<div>
<div class="card" id="day"><div class="head"><h2>{{ 'Today · ' if selected_is_today }}{{ selected_name }}</h2></div><div class="body">
{% if day_list %}<table class="list stack">{% for t, i in day_list %}<tr>
<td class="time">{{ t }}</td>
<td><b>{{ i.name }}</b> <span class="pill {{ 'med' if i.kind == 'medicine' }} {{ 'once' if i.date }}">{{ 'Appointment' if i.date and i.kind == 'activity' else i.kind|capitalize }}</span>
{% if i.dose or i.instructions %}<div class="muted">{{ i.dose }}{{ ' · ' if i.dose and i.instructions }}{{ i.instructions }}</div>{% endif %}</td>
<td class="actions"><a class="btn secondary sm" href="?edit={{ i.id }}&day={{ selected }}#add">Edit</a>
<form class="inline" method="post" action="/schedule/{{ i.id }}/delete" onsubmit="return confirm('Remove {{ i.name }}{{ ' on this date' if i.date else ' from every day it repeats' }}?')">
<input type="hidden" name="token" value="{{ token }}"><input type="hidden" name="back_day" value="{{ selected }}"><button class="danger sm">Remove</button></form></td></tr>{% endfor %}</table>
{% else %}<p class="empty">Nothing scheduled.</p>{% endif %}
<p style="margin:14px 0 0"><a class="btn" href="?day={{ selected }}#add">Add to this date</a></p></div></div>

<div class="card"><div class="head"><h2>Upcoming appointments</h2></div><div class="body">
{% if upcoming %}<table class="list stack">{% for i in upcoming %}<tr><td class="time">{{ i.date_label }}</td><td>{{ i.name }}<br><span class="muted">{{ i.when }}{% if i.instructions %} · {{ i.instructions }}{% endif %}</span></td>
<td class="actions"><a class="btn secondary sm" href="?edit={{ i.id }}#add">Edit</a></td></tr>{% endfor %}</table>
{% else %}<p class="empty">None in the next 60 days.</p>{% endif %}</div></div>
</div>
</div>

<div class="card" id="add"><div class="head"><h2>{{ 'Edit · ' ~ editing.name if editing else 'Add to schedule' }}</h2></div><div class="body">
<form method="post" action="/schedule"><input type="hidden" name="token" value="{{ token }}">
<input type="hidden" name="back_day" value="{{ selected }}">
{% if editing %}<input type="hidden" name="id" value="{{ editing.id }}">{% endif %}
<div class="row"><div><label for="kind">Type</label><select id="kind" name="kind">
<option value="activity" {{ 'selected' if (editing and editing.kind == 'activity') or (not editing and once_default) }}>Appointment / activity</option>
<option value="medicine" {{ 'selected' if (editing and editing.kind == 'medicine') or (not editing and not once_default) }}>Medicine</option></select></div>
<div><label for="name">Name</label><input type="text" id="name" name="name" required value="{{ editing.name if editing }}" placeholder="e.g. Eye doctor, Metformin"></div></div>
<label>Date</label>
<div class="choice"><label><input type="radio" name="repeat" value="once" {{ 'checked' if once_default }}> One date</label>
<input type="date" name="date" value="{{ editing.date if editing and editing.date else selected }}" aria-label="Date"></div>
<div class="choice"><label><input type="radio" name="repeat" value="weekly" {{ 'checked' if not once_default }}> Repeats on</label>
<span class="days">{% for d in days %}<label><input type="checkbox" name="days" value="{{ d }}" {{ 'checked' if editing and not editing.date and editing.days != 'daily' and d in editing.days }}> {{ d }}</label>{% endfor %}</span>
<span class="muted">none ticked = every day</span></div>
<div class="row"><div><label for="times">Time</label><input type="text" id="times" name="times" required value="{{ editing.when if editing }}" placeholder="e.g. 10:30am or 8am, 8pm"></div>
<div><label for="dose">Dose</label><input type="text" id="dose" name="dose" value="{{ editing.dose if editing }}" placeholder="e.g. 500 mg, 1 tablet"></div></div>
<label for="instructions">Instructions</label><input type="text" id="instructions" name="instructions" value="{{ editing.instructions if editing }}" placeholder="e.g. after food, bring glasses">
<p style="margin:18px 0 0"><button>{{ 'Save changes' if editing else 'Save' }}</button> {% if editing %}<a class="btn secondary" href="?day={{ selected }}">Cancel</a>{% endif %}</p>
</form></div></div>

<div class="card" id="routine"><div class="head"><h2>Daily and weekly routine</h2></div><div class="body">
{% if repeating %}<table class="list stack"><tr><th>Name</th><th>Type</th><th>Dose</th><th>Time</th><th>Days</th><th></th></tr>
{% for i in repeating %}<tr><td><b>{{ i.name }}</b>{% if i.instructions %}<br><span class="muted">{{ i.instructions }}</span>{% endif %}</td>
<td><span class="pill {{ 'med' if i.kind == 'medicine' }}">{{ i.kind|capitalize }}</span></td>
<td>{{ i.dose }}</td><td>{{ i.when }}</td><td>{{ 'Every day' if i.days == 'daily' else i.days.replace(',', ', ') }}</td>
<td class="actions"><a class="btn secondary sm" href="?edit={{ i.id }}#add">Edit</a>
<form class="inline" method="post" action="/schedule/{{ i.id }}/delete" onsubmit="return confirm('Remove {{ i.name }} from the routine?')">
<input type="hidden" name="token" value="{{ token }}"><button class="danger sm">Remove</button></form></td></tr>{% endfor %}</table>
{% else %}<p class="empty">No repeating medicines or activities.</p>{% endif %}</div></div>

<div class="card" id="notes"><div class="head"><h2>Notes</h2></div><div class="body">
{% if notes %}<table class="list stack">{% for id, when, kind, text in notes %}<tr><td style="width:110px" class="muted">{{ when }}</td>
<td>{{ text }}{% if kind == 'medicine' %} <span class="pill med">Medicine</span>{% endif %}</td>
<td class="actions"><form class="inline" method="post" action="/notes/{{ id }}/delete"><input type="hidden" name="token" value="{{ token }}"><button class="danger sm">Delete</button></form></td></tr>{% endfor %}</table>
{% else %}<p class="empty">No notes.</p>{% endif %}
<form method="post" action="/notes"><input type="hidden" name="token" value="{{ token }}">
<label for="text">New note</label><div class="row" style="grid-template-columns:1fr auto"><input type="text" id="text" name="text" placeholder="e.g. Her daughter Mei visits on Sundays"><button>Add</button></div></form></div></div>

<div class="card" id="talk"><div class="head"><h2>Conversation</h2>
<form method="get" action="/#talk" class="calnav"><input type="date" name="talk_day" value="{{ talk_day }}" aria-label="Day" style="width:auto"><button class="secondary sm">Show</button></form></div><div class="body">
{% if talk %}<table class="list talk">{% for t, who, text in talk %}<tr><td>{{ t }}</td><td style="width:60px"><b>{{ who }}</b></td><td>{{ text }}</td></tr>{% endfor %}</table>
{% else %}<p class="empty">No conversation on this day.</p>{% endif %}</div></div>

<div class="card" id="settings"><div class="head"><h2>Settings</h2></div><div class="body">
<p style="margin-top:0">Phones and other computers (secure HTTPS, any Wi-Fi or mobile data):
{% if remote_url %}<code>{{ remote_url }}</code>{% else %}<span class="muted">not set up yet: install Tailscale on this laptop, then run install_caregiver_page.bat again</span>{% endif %}</p>
<form method="post" action="/settings/pin"><input type="hidden" name="token" value="{{ token }}">
<div class="row"><div><label for="new_pin">{{ 'New PIN' if has_pin else 'Set a PIN' }}</label><input type="password" id="new_pin" name="new_pin" inputmode="numeric" autocomplete="new-password" placeholder="4 to 8 digits"></div>
<div><label for="again">Repeat PIN</label><input type="password" id="again" name="again" inputmode="numeric" autocomplete="new-password"></div></div>
<p style="margin:14px 0 0"><button class="secondary">{{ 'Change PIN' if has_pin else 'Set PIN' }}</button></p></form></div></div>

<div class="card" id="fresh"><div class="head"><h2>Clear memory</h2></div><div class="body">
<form method="post" action="/start-fresh"><input type="hidden" name="token" value="{{ token }}">
<p style="margin-top:0">Delete all saved conversation and notes. The schedule and medicine diary are kept. This cannot be undone.</p>
<label style="font-weight:500;display:flex;gap:6px;align-items:center"><input type="checkbox" name="confirm" value="yes"> I understand</label>
<p style="margin:12px 0 0"><button class="danger">Delete conversation and notes</button></p></form></div></div>
<p class="muted" style="text-align:center"><a href="/view/phone">Switch to phone layout</a></p>"""

MPAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#ffffff"><title>{{ title }}</title><style>
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;font:16px/1.45 -apple-system,"Segoe UI",Roboto,system-ui,Arial,sans-serif;background:#f2f3f5;color:#1f2937;padding-bottom:calc(72px + env(safe-area-inset-bottom))}
a{color:#2563eb;text-decoration:none}
.top{position:sticky;top:0;z-index:5;background:#fff;border-bottom:1px solid #e5e7eb;padding:12px 16px;display:flex;align-items:center;justify-content:space-between}
.top h1{margin:0;font-size:18px}.top .sub{color:#6b7280;font-size:13px}
main{padding:12px}
.card{background:#fff;border-radius:12px;margin-bottom:12px;overflow:hidden;border:1px solid #e8e9ec}
.card h2{font-size:15px;margin:0;padding:12px 16px;border-bottom:1px solid #f0f1f3;color:#374151}
.item{display:flex;gap:12px;padding:12px 16px;border-bottom:1px solid #f0f1f3;align-items:flex-start}
.item:last-child{border-bottom:0}.item .t{width:74px;flex:none;font-weight:700;font-size:15px}
.item .w{flex:1;min-width:0}.item .n{font-weight:600}.muted{color:#6b7280;font-size:14px}
.item .a{display:flex;gap:6px;flex:none}
.empty{padding:14px 16px;color:#6b7280;margin:0}
.pill{display:inline-block;font-size:12px;font-weight:600;padding:1px 8px;border-radius:999px;background:#eef2ff;color:#3730a3}
.pill.med{background:#fff4e5;color:#93370d}.pill.once{background:#e0f2fe;color:#075985}
.btn,button{font:inherit;font-size:15px;font-weight:600;display:inline-block;padding:10px 16px;border-radius:10px;border:1px solid #2563eb;background:#2563eb;color:#fff;text-align:center}
.btn.wide,button.wide{display:block;width:100%}
.btn.ghost,button.ghost{background:#fff;color:#374151;border-color:#d1d5db}
button.danger{background:#fff;color:#b42318;border-color:#f1c4c0}
.sm{padding:6px 10px!important;font-size:13px!important;border-radius:8px!important}
form.inline{display:inline}
.pad{padding:12px 16px}
label{display:block;font-weight:600;font-size:14px;margin:14px 0 6px;color:#374151}
input[type=text],input[type=password],input[type=date],select{font:inherit;font-size:16px;padding:12px;border:1px solid #d1d5db;border-radius:10px;width:100%;background:#fff;color:#111827}
.seg{display:flex;background:#f3f4f6;border-radius:10px;padding:3px}
.seg label{flex:1;margin:0;text-align:center;padding:9px;border-radius:8px;font-weight:600;font-size:14px;color:#4b5563}
.seg input{display:none}.seg label:has(input:checked){background:#fff;color:#111827;box-shadow:0 1px 2px rgba(0,0,0,.08)}
.days{display:grid;grid-template-columns:repeat(7,1fr);gap:4px}
.days label{margin:0;text-align:center;padding:9px 0;border:1px solid #d1d5db;border-radius:8px;font-size:13px}
.days input{display:none}.days label:has(input:checked){background:#2563eb;color:#fff;border-color:#2563eb}
.once-only,.repeat-only{display:none}
form:has(input[value=once]:checked) .once-only{display:block}
form:has(input[value=weekly]:checked) .repeat-only{display:block}
.alert{margin:0 0 12px;padding:12px 14px;border-radius:10px;font-size:14px}
.alert.ok{background:#ecfdf3;color:#05603a}.alert.bad{background:#fef3f2;color:#b42318}
.cal{width:100%;border-collapse:collapse;table-layout:fixed}
.cal th{font-size:11px;color:#6b7280;font-weight:600;padding:6px 0}
.cal td{text-align:center;padding:2px 0}
.cal a{display:block;margin:0 auto;width:40px;height:44px;border-radius:10px;color:#111827;padding-top:6px;font-size:15px}
.cal .out a{color:#c0c4cc}.cal .today a{color:#2563eb;font-weight:700}
.cal .sel a{background:#2563eb;color:#fff;font-weight:700}
.cal .dot{display:block;width:5px;height:5px;border-radius:50%;background:#2563eb;margin:3px auto 0}
.cal .sel .dot{background:#fff}
.calnav{display:flex;align-items:center;justify-content:space-between;padding:10px 12px}
.calnav b{font-size:16px}
.tabs{position:fixed;left:0;right:0;bottom:0;background:#fff;border-top:1px solid #e5e7eb;display:grid;grid-template-columns:repeat(5,1fr);padding-bottom:env(safe-area-inset-bottom);z-index:6}
.tabs a{display:flex;flex-direction:column;align-items:center;gap:2px;padding:8px 0 9px;font-size:11px;font-weight:600;color:#6b7280}
.tabs a.on{color:#2563eb}.tabs svg{width:24px;height:24px;stroke:currentColor;fill:none;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
code{background:#f3f4f6;border-radius:6px;padding:2px 6px;font-size:13px;word-break:break-all}
.talk .item .t{width:48px;font-weight:400;color:#6b7280}
</style></head><body>""" + "{% include body %}" + "</body></html>"

MOBILE_BODY = """<div class="top"><div><h1>PIPER</h1><div class="sub">{{ {'today':'Today','calendar':'Calendar','add':('Edit' if editing else 'Add'),'notes':'Notes','more':'More'}.get(tab, 'Today') }}</div></div>
{% if has_pin and not on_laptop %}<form method="post" action="/logout"><input type="hidden" name="token" value="{{ token }}"><button class="ghost sm">Sign out</button></form>{% endif %}</div>
<main>
{% if msg %}<div class="alert ok">{{ msg }}</div>{% endif %}
{% if error %}<div class="alert bad">{{ error }}</div>{% endif %}

{% macro rows(pairs, back) %}{% for t, i in pairs %}<div class="item"><div class="t">{{ t }}</div>
<div class="w"><div class="n">{{ i.name }}</div>
<span class="pill {{ 'med' if i.kind == 'medicine' }} {{ 'once' if i.date }}">{{ 'Appointment' if i.date and i.kind == 'activity' else i.kind|capitalize }}</span>
{% if i.dose or i.instructions %}<div class="muted">{{ i.dose }}{{ ' · ' if i.dose and i.instructions }}{{ i.instructions }}</div>{% endif %}</div>
<div class="a"><a class="btn ghost sm" href="?tab=add&edit={{ i.id }}&day={{ back }}">Edit</a></div></div>{% endfor %}{% endmacro %}

{% if tab == 'calendar' %}
<div class="card"><div class="calnav"><a class="btn ghost sm" href="?tab=calendar&month={{ prev_month }}">&lsaquo;</a><b>{{ month_name }}</b><a class="btn ghost sm" href="?tab=calendar&month={{ next_month }}">&rsaquo;</a></div>
<table class="cal"><tr>{% for d in weekday_names %}<th>{{ d[:2] }}</th>{% endfor %}</tr>
{% for week in weeks %}<tr>{% for c in week %}<td class="{{ 'out' if not c.in_month }} {{ 'today' if c.today }} {{ 'sel' if c.selected }}">
<a href="?tab=calendar&day={{ c.iso }}&month={{ month.strftime('%Y-%m') }}">{{ c.num }}{% if c.events or c.routine %}<span class="dot"></span>{% endif %}</a></td>{% endfor %}</tr>{% endfor %}</table>
<div style="height:8px"></div></div>
<div class="card"><h2>{{ selected_name }}</h2>
{% if day_list %}{{ rows(day_list, selected) }}{% else %}<p class="empty">Nothing scheduled.</p>{% endif %}
<div class="pad"><a class="btn wide" href="?tab=add&day={{ selected }}">Add to this date</a></div></div>

{% elif tab == 'add' %}
<div class="card"><div class="pad"><form method="post" action="/schedule"><input type="hidden" name="token" value="{{ token }}">
<input type="hidden" name="tab" value="calendar"><input type="hidden" name="back_day" value="{{ selected }}">
{% if editing %}<input type="hidden" name="id" value="{{ editing.id }}">{% endif %}
<label>Type</label><div class="seg">
<label><input type="radio" name="kind" value="activity" {{ 'checked' if (editing and editing.kind == 'activity') or (not editing and once_default) }}>Appointment</label>
<label><input type="radio" name="kind" value="medicine" {{ 'checked' if (editing and editing.kind == 'medicine') or (not editing and not once_default) }}>Medicine</label></div>
<label for="m_name">Name</label><input type="text" id="m_name" name="name" required value="{{ editing.name if editing }}" placeholder="e.g. Eye doctor, Metformin">
<label>How often</label><div class="seg">
<label><input type="radio" name="repeat" value="once" {{ 'checked' if once_default }}>One date</label>
<label><input type="radio" name="repeat" value="weekly" {{ 'checked' if not once_default }}>Repeats</label></div>
<div class="once-only"><label for="m_date">Date</label><input type="date" id="m_date" name="date" value="{{ editing.date if editing and editing.date else selected }}"></div>
<div class="repeat-only"><label>Days <span class="muted">(none = every day)</span></label><div class="days">
{% for d in days %}<label><input type="checkbox" name="days" value="{{ d }}" {{ 'checked' if editing and not editing.date and editing.days != 'daily' and d in editing.days }}>{{ d[:2] }}</label>{% endfor %}</div></div>
<label for="m_times">Time</label><input type="text" id="m_times" name="times" required value="{{ editing.when if editing }}" placeholder="e.g. 10:30am or 8am, 8pm">
<label for="m_dose">Dose</label><input type="text" id="m_dose" name="dose" value="{{ editing.dose if editing }}" placeholder="e.g. 500 mg, 1 tablet">
<label for="m_ins">Instructions</label><input type="text" id="m_ins" name="instructions" value="{{ editing.instructions if editing }}" placeholder="e.g. after food, bring glasses">
<div style="height:16px"></div><button class="wide">{{ 'Save changes' if editing else 'Save' }}</button></form>
{% if editing %}<form method="post" action="/schedule/{{ editing.id }}/delete" onsubmit="return confirm('Remove {{ editing.name }}{{ ' on this date' if editing.date else ' from every day it repeats' }}?')" style="margin-top:10px">
<input type="hidden" name="token" value="{{ token }}"><input type="hidden" name="tab" value="calendar"><input type="hidden" name="back_day" value="{{ selected }}"><button class="danger wide">Remove</button></form>{% endif %}
</div></div>

{% elif tab == 'notes' %}
<div class="card"><div class="pad"><form method="post" action="/notes"><input type="hidden" name="token" value="{{ token }}"><input type="hidden" name="tab" value="notes">
<label for="m_note" style="margin-top:0">New note</label><input type="text" id="m_note" name="text" placeholder="e.g. Her daughter Mei visits on Sundays">
<div style="height:10px"></div><button class="wide">Add note</button></form></div></div>
<div class="card"><h2>What PIPER was told</h2>
{% if notes %}{% for id, when, kind, text in notes %}<div class="item"><div class="w">{{ text }}<div class="muted">{{ when }}{% if kind == 'medicine' %} · <span class="pill med">Medicine</span>{% endif %}</div></div>
<div class="a"><form class="inline" method="post" action="/notes/{{ id }}/delete"><input type="hidden" name="token" value="{{ token }}"><input type="hidden" name="tab" value="notes"><button class="danger sm">Delete</button></form></div></div>{% endfor %}
{% else %}<p class="empty">No notes.</p>{% endif %}</div>

{% elif tab == 'more' %}
<div class="card"><h2>Daily and weekly routine</h2>
{% if repeating %}{% for i in repeating %}<div class="item"><div class="w"><div class="n">{{ i.name }}</div>
<div class="muted">{{ i.when }} · {{ 'every day' if i.days == 'daily' else i.days.replace(',', ', ') }}{% if i.dose %} · {{ i.dose }}{% endif %}</div></div>
<div class="a"><a class="btn ghost sm" href="?tab=add&edit={{ i.id }}">Edit</a></div></div>{% endfor %}
{% else %}<p class="empty">No repeating medicines or activities.</p>{% endif %}</div>
<div class="card talk"><h2>Conversation</h2><div class="pad" style="padding-bottom:0"><form method="get"><input type="hidden" name="tab" value="more">
<div style="display:flex;gap:8px"><input type="date" name="talk_day" value="{{ talk_day }}"><button class="ghost">Show</button></div></form></div>
{% if talk %}{% for t, who, text in talk %}<div class="item"><div class="t">{{ t }}</div><div class="w"><b>{{ who }}</b> {{ text }}</div></div>{% endfor %}
{% else %}<p class="empty">No conversation on this day.</p>{% endif %}</div>
<div class="card"><h2>Settings</h2><div class="pad">
<div class="muted">Secure address (HTTPS)</div>{% if remote_url %}<code>{{ remote_url }}</code>{% else %}<div class="muted">Not set up yet (Tailscale on the laptop).</div>{% endif %}
<form method="post" action="/settings/pin"><input type="hidden" name="token" value="{{ token }}"><input type="hidden" name="tab" value="more">
<label for="m_pin">{{ 'New PIN' if has_pin else 'Set a PIN' }}</label><input type="password" id="m_pin" name="new_pin" inputmode="numeric" autocomplete="new-password" placeholder="4 to 8 digits">
<label for="m_again">Repeat PIN</label><input type="password" id="m_again" name="again" inputmode="numeric" autocomplete="new-password">
<div style="height:12px"></div><button class="ghost wide">{{ 'Change PIN' if has_pin else 'Set PIN' }}</button></form></div></div>
<div class="card"><h2>Clear memory</h2><div class="pad"><form method="post" action="/start-fresh"><input type="hidden" name="token" value="{{ token }}"><input type="hidden" name="tab" value="more">
<div class="muted">Deletes all conversation and notes. The schedule is kept.</div>
<label style="font-weight:500;display:flex;gap:8px;align-items:center"><input type="checkbox" name="confirm" value="yes"> I understand</label>
<button class="danger wide">Delete conversation and notes</button></form></div></div>
<p style="text-align:center"><a href="/view/laptop">Switch to laptop layout</a></p>

{% else %}
<div class="card"><h2>{{ 'Today · ' ~ selected_name if selected_is_today else selected_name }}</h2>
{% if day_list %}{{ rows(day_list, selected) }}{% else %}<p class="empty">Nothing scheduled today.</p>{% endif %}</div>
<div class="card"><h2>Upcoming appointments</h2>
{% if upcoming %}{% for i in upcoming %}<div class="item"><div class="t">{{ i.date_label }}</div><div class="w"><div class="n">{{ i.name }}</div><div class="muted">{{ i.when }}{% if i.instructions %} · {{ i.instructions }}{% endif %}</div></div>
<div class="a"><a class="btn ghost sm" href="?tab=add&edit={{ i.id }}">Edit</a></div></div>{% endfor %}
{% else %}<p class="empty">None in the next 60 days.</p>{% endif %}</div>
<a class="btn wide" href="?tab=add">Add appointment or medicine</a>
{% endif %}
</main>
<nav class="tabs">
<a href="?tab=today" class="{{ 'on' if tab not in ('calendar', 'add', 'notes', 'more') }}"><svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>Today</a>
<a href="?tab=calendar" class="{{ 'on' if tab == 'calendar' }}"><svg viewBox="0 0 24 24"><rect x="3" y="5" width="18" height="16" rx="2"/><path d="M3 10h18M8 3v4M16 3v4"/></svg>Calendar</a>
<a href="?tab=add" class="{{ 'on' if tab == 'add' }}"><svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 8v8M8 12h8"/></svg>Add</a>
<a href="?tab=notes" class="{{ 'on' if tab == 'notes' }}"><svg viewBox="0 0 24 24"><path d="M5 4h14v16H5z"/><path d="M9 9h6M9 13h6M9 17h3"/></svg>Notes</a>
<a href="?tab=more" class="{{ 'on' if tab == 'more' }}"><svg viewBox="0 0 24 24"><circle cx="5" cy="12" r="1.5"/><circle cx="12" cy="12" r="1.5"/><circle cx="19" cy="12" r="1.5"/></svg>More</a>
</nav>"""

app.jinja_loader = __import__("jinja2").DictLoader(
    {"login.html": LOGIN, "off.html": OFF, "home.html": HOME, "mobile.html": MOBILE_BODY})


if __name__ == "__main__":
    if sys.stdout is None:                  # started hidden (pythonw): write to a log file
        os.makedirs(os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs"), exist_ok=True)
        sys.stdout = sys.stderr = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                    "logs", "caregiver_page.log"),
                                       "a", buffering=1, encoding="utf-8")
        print(f"===== caregiver page starting {datetime.now():%Y-%m-%d %H:%M:%S} =====")
        logging.getLogger("werkzeug").setLevel(logging.WARNING)
    if not memory_service.available():
        raise SystemExit(f"Memory is {memory_service.describe_memory()}")
    if not _port_free():
        raise SystemExit(f"The page is already open (PIPER started it): http://localhost:{CAREGIVER_PORT}")
    print(f"Caregiver page: {address()}")
    print("Close this window to stop it.")
    app.run(host=_host(), port=CAREGIVER_PORT, debug=False)
