// PIPER caregiver website. Data lives in Firestore; the laptop copies it into
// PIPER's memory (robot_server/services/cloud_sync.py).
import * as fb from "./fb.js";

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const DAY_NAMES = { Mon: "Monday", Tue: "Tuesday", Wed: "Wednesday", Thu: "Thursday", Fri: "Friday", Sat: "Saturday", Sun: "Sunday" };
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
const $ = (id) => document.getElementById(id);

const state = { user: null, role: null, schedule: [], notes: [], members: [],
  month: firstOfMonth(new Date()), day: iso(new Date()), editing: null, tab: "today" };

// ------------------------------------------------------------------ helpers

function h(tag, attrs = {}, ...kids) {           // builds elements; text is never parsed as HTML
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (v !== false && v != null) el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid instanceof Node ? kid : String(kid));
  return el;
}
function iso(d) { return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; }
function fromIso(s) { const [y, m, d] = s.split("-").map(Number); return new Date(y, m - 1, d); }
function firstOfMonth(d) { return new Date(d.getFullYear(), d.getMonth(), 1); }
function dayShort(d) { return DAYS[(d.getDay() + 6) % 7]; }
function longDate(s) { const d = fromIso(s); return `${DAY_NAMES[dayShort(d)]} ${d.getDate()} ${MONTHS[d.getMonth()]} ${d.getFullYear()}`; }
function shortDate(s) { const d = fromIso(s); return `${dayShort(d)} ${d.getDate()} ${MONTHS[d.getMonth()].slice(0, 3)}`; }

export function parseTime(text) {               // same rules as memory.parse_time on the laptop
  const m = String(text).trim().match(/^(\d{1,2})(?:[:.]?(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?$/i);
  if (!m) throw new Error(`"${text}" is not a time`);
  let hour = +m[1]; const minute = +(m[2] || 0); const half = (m[3] || "").toLowerCase();
  if (half.startsWith("p") && hour < 12) hour += 12;
  if (half.startsWith("a") && hour === 12) hour = 0;
  if (hour > 23 || minute > 59) throw new Error(`"${text}" is not a time`);
  return `${String(hour).padStart(2, "0")}:${String(minute).padStart(2, "0")}`;
}
export function spoken(hhmm) {
  let [hour, minute] = hhmm.split(":").map(Number);
  const suffix = hour < 12 ? "AM" : "PM"; hour = hour % 12 || 12;
  return minute ? `${hour}:${String(minute).padStart(2, "0")} ${suffix}` : `${hour} ${suffix}`;
}
const STOP = new Set(`a an the and or but of to in on at for with my our your his her their its i me we you he she they it is are was were be been am have has had do does did that this these those there here now then just so very really also too not no one two three four five six seven eight nine ten many some any all every times time day days today yesterday tomorrow morning afternoon evening night`.split(" "));
export function subjectWords(text) {           // same rule as memory.subject_words
  return new Set((String(text).toLowerCase().match(/[a-z]+/g) || [])
    .filter((w) => !STOP.has(w) && w.length > 2).map((w) => (w.endsWith("s") && w.length > 3 ? w.slice(0, -1) : w)));
}
const MED = /\b(?:medicines?|medications?|pills?|tablets?|dos(?:e|es|age)|insulin)\b/i;

function dosesOn(dayIso) {
  const short = dayShort(fromIso(dayIso)); const out = [];
  for (const i of state.schedule) {
    const on = i.date ? i.date === dayIso : i.days === "daily" || (i.days || "").split(",").includes(short);
    if (on) for (const t of i.times || []) out.push([t, i]);
  }
  return out.sort((a, b) => a[0].localeCompare(b[0]) || a[1].name.localeCompare(b[1].name));
}
const repeating = () => state.schedule.filter((i) => !i.date)
  .sort((a, b) => (a.kind !== "medicine") - (b.kind !== "medicine") || (a.times[0] || "").localeCompare(b.times[0] || ""));
function upcoming() {
  const today = iso(new Date()); const end = new Date(); end.setDate(end.getDate() + 60);
  return state.schedule.filter((i) => i.date && i.date >= today && i.date <= iso(end))
    .sort((a, b) => a.date.localeCompare(b.date) || a.times[0].localeCompare(b.times[0]));
}
function toast(text, bad = false) {
  const el = $("toast"); el.textContent = text; el.className = bad ? "show bad" : "show";
  clearTimeout(toast.t); toast.t = setTimeout(() => (el.className = ""), 4000);
}

// ------------------------------------------------------------------ rendering

function pill(i) {
  const label = i.date && i.kind === "activity" ? "Appointment" : i.kind === "medicine" ? "Medicine" : "Activity";
  return h("span", { class: `pill ${i.kind === "medicine" ? "med" : ""} ${i.date ? "once" : ""}` }, label);
}
function itemRow(time, i, withTime = false) {
  const extra = [withTime && i.times.map(spoken).join(", "), i.dose, i.instructions].filter(Boolean).join(" · ");
  return h("div", { class: "item" }, h("div", { class: withTime ? "t wide" : "t" }, time),
    h("div", { class: "w" }, h("div", { class: "n" }, i.name, " ", pill(i)), extra && h("div", { class: "muted" }, extra)),
    h("button", { class: "ghost sm", onclick: () => edit(i) }, "Edit"));
}
function renderCalendar() {
  const m = state.month; $("monthName").textContent = `${MONTHS[m.getMonth()]} ${m.getFullYear()}`;
  const start = new Date(m); start.setDate(1 - ((m.getDay() + 6) % 7));
  const table = h("table", { class: "cal" }, h("tr", {}, DAYS.map((d) => h("th", {}, d))));
  const today = iso(new Date()); const cur = new Date(start);
  for (let w = 0; w < 6; w++) {
    const row = h("tr");
    for (let d = 0; d < 7; d++) {
      const ds = iso(cur); const doses = dosesOn(ds);
      const events = doses.filter(([, i]) => i.date || i.kind === "activity");
      const meds = doses.filter(([, i]) => !i.date && i.kind === "medicine").length;
      const cls = [cur.getMonth() !== m.getMonth() && "out", ds === today && "today", ds === state.day && "sel", ds < today && "past"].filter(Boolean).join(" ");
      row.append(h("td", { class: cls }, h("button", { class: "cell", onclick: () => { state.day = ds; state.tab = state.tab === "today" ? "calendar" : state.tab; render(); } },
        h("span", { class: "num" }, cur.getDate()),
        events.map(([t, i]) => h("span", { class: i.date ? "ev" : "rt" }, `${spoken(t)} ${i.name}`)),
        meds ? h("span", { class: "md" }, `${meds} med${meds > 1 ? "s" : ""}`) : null,
        events.length ? h("span", { class: "dot" }) : null)));
      cur.setDate(cur.getDate() + 1);
    }
    table.append(row);
    if (cur.getMonth() !== m.getMonth() && w >= 3) break;
  }
  $("calendar").replaceChildren(table);
}
function renderDay() {
  const isToday = state.day === iso(new Date());
  $("dayTitle").textContent = (isToday ? "Today · " : "") + longDate(state.day);
  const rows = dosesOn(state.day).map(([t, i]) => itemRow(spoken(t), i));
  $("dayList").replaceChildren(...(rows.length ? rows : [h("p", { class: "empty" }, "Nothing scheduled.")]));
  const up = upcoming().map((i) => itemRow(shortDate(i.date), i, true));
  $("upcoming").replaceChildren(...(up.length ? up : [h("p", { class: "empty" }, "None in the next 60 days.")]));
}
function renderRoutine() {
  const rows = repeating().map((i) => h("div", { class: "item" },
    h("div", { class: "w" }, h("div", { class: "n" }, i.name, " ", pill(i)),
      h("div", { class: "muted" }, [i.times.map(spoken).join(", "), i.days === "daily" ? "every day" : i.days.replaceAll(",", ", "), i.dose, i.instructions].filter(Boolean).join(" · "))),
    h("button", { class: "ghost sm", onclick: () => edit(i) }, "Edit")));
  $("routine").replaceChildren(...(rows.length ? rows : [h("p", { class: "empty" }, "No repeating medicines or activities.")]));
}
function renderNotes() {
  const notes = [...state.notes].sort((a, b) => (a.ts || 0) - (b.ts || 0));
  const rows = notes.map((n) => h("div", { class: "item" },
    h("div", { class: "w" }, n.text, h("div", { class: "muted" },
      [n.ts ? new Date(n.ts * 1000).toLocaleDateString() : "", n.source === "voice" ? "said to PIPER" : "added here", n.kind === "medicine" ? "medicine" : ""].filter(Boolean).join(" · "))),
    h("button", { class: "danger sm", onclick: () => removeNote(n) }, "Delete")));
  $("notes").replaceChildren(...(rows.length ? rows : [h("p", { class: "empty" }, "No notes.")]));
}
function renderMembers() {
  $("familyCard").hidden = state.role !== "owner";
  if (state.role !== "owner") return;
  const rows = state.members.map((m) => h("div", { class: "item" },
    h("div", { class: "w" }, m.id, h("div", { class: "muted" }, m.role === "owner" ? "owner" : "family")),
    m.role === "owner" ? null : h("button", { class: "danger sm", onclick: () => removeMember(m.id) }, "Remove")));
  $("members").replaceChildren(...rows);
}
function renderForm() {
  const f = $("form"); const e = state.editing;
  $("formTitle").textContent = e ? `Edit · ${e.name}` : "Add to schedule";
  f.kind.value = e ? e.kind : "activity";
  f.name.value = e ? e.name : "";
  f.repeat.value = e ? (e.date ? "once" : "weekly") : "once";
  f.date.value = e && e.date ? e.date : state.day;
  for (const box of f.querySelectorAll("[name=days]")) box.checked = !!(e && !e.date && e.days !== "daily" && e.days.split(",").includes(box.value));
  f.times.value = e ? e.times.map(spoken).join(", ") : "";
  f.dose.value = e ? e.dose || "" : "";
  f.instructions.value = e ? e.instructions || "" : "";
  $("removeBtn").hidden = $("cancelBtn").hidden = !e;
}
function render() {
  document.body.dataset.tab = state.tab;
  for (const a of document.querySelectorAll(".tabs button")) a.classList.toggle("on", a.dataset.tab === state.tab);
  renderCalendar(); renderDay(); renderRoutine(); renderNotes(); renderMembers();
}

// ------------------------------------------------------------------ actions

function edit(i) { state.editing = i; renderForm(); state.tab = "add"; render(); $("form").scrollIntoView({ behavior: "smooth", block: "start" }); }

async function save(ev) {
  ev.preventDefault();
  const f = $("form");
  try {
    const name = f.name.value.trim().replace(/\s+/g, " ").slice(0, 80);
    if (!name) throw new Error("Please give a name.");
    const times = [...new Set(f.times.value.split(/[,;/]|\band\b/).map((t) => t.trim()).filter(Boolean).map(parseTime))].sort();
    if (!times.length) throw new Error("Please give at least one time.");
    const once = f.repeat.value === "once";
    if (once && !f.date.value) throw new Error("Please pick the date.");
    const ticked = [...f.querySelectorAll("[name=days]:checked")].map((b) => b.value);
    const data = { kind: f.kind.value === "medicine" ? "medicine" : "activity", name, times,
      date: once ? f.date.value : null, days: once ? "once" : ticked.length && ticked.length < 7 ? ticked.join(",") : "daily",
      dose: f.dose.value.trim().slice(0, 80), instructions: f.instructions.value.trim().slice(0, 120), updatedBy: state.user.email };
    // Same name (and same date, for a one-off) = the same item: replace it
    const key = (i) => `${i.kind}|${i.name.toLowerCase()}|${i.date || ""}`;
    const same = state.editing || state.schedule.find((i) => key(i) === key(data));
    if (same) await fb.update("schedule", same.id, data); else await fb.add("schedule", data);
    toast(same ? `Updated ${name}. The old timing is replaced.` : `Saved ${name}.`);
    state.editing = null; if (once) { state.day = data.date; state.month = firstOfMonth(fromIso(data.date)); }
    renderForm(); state.tab = "calendar"; render();
  } catch (e) { toast(e.message || String(e), true); }
}
async function removeItem() {
  const i = state.editing; if (!i) return;
  if (!confirm(`Remove ${i.name}${i.date ? " on " + shortDate(i.date) : " from every day it repeats"}?`)) return;
  await fb.remove("schedule", i.id); state.editing = null; renderForm(); toast("Removed."); state.tab = "calendar"; render();
}
async function addNote(ev) {
  ev.preventDefault();
  const text = $("noteText").value.trim().replace(/\s+/g, " ").replace(/^[,.?!:;]+|[,.?!:;]+$/g, "").slice(0, 300);
  if (!text) return;
  const kind = MED.test(text) ? "medicine" : "note"; const words = subjectWords(text);
  const replaced = state.notes.filter((n) => {           // newer replaces older (same rule as PIPER)
    if (kind === "medicine" && n.kind === "medicine") return true;
    const old = subjectWords(n.text); const shared = [...words].filter((w) => old.has(w)).length;
    return shared && shared > 0.5 * Math.min(words.size, old.size);
  });
  await Promise.all(replaced.map((n) => fb.remove("notes", n.id)));
  await fb.add("notes", { text, kind, ts: Math.floor(Date.now() / 1000), source: "website", by: state.user.email });
  $("noteText").value = "";
  toast(replaced.length ? `Saved. It replaced: ${replaced.map((n) => n.text).join("; ")}` : "Note saved.");
}
async function removeNote(n) { if (confirm(`Delete "${n.text}"?`)) await fb.remove("notes", n.id); }
async function addMember(ev) {
  ev.preventDefault();
  const email = $("memberEmail").value.trim().toLowerCase();
  if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) return toast("Type a Google account email.", true);
  await fb.addMember(email); $("memberEmail").value = ""; toast(`${email} can now sign in.`);
}
async function removeMember(email) { if (confirm(`Remove access for ${email}?`)) await fb.remove("members", email); }

// ------------------------------------------------------------------ start

function show(view) { for (const v of ["loading", "signin", "denied", "main"]) $(v).hidden = v !== view; }

async function start(user) {
  state.user = user;
  if (!user) return show("signin");
  const email = (user.email || "").toLowerCase();
  let me = await fb.member(email).catch(() => null);
  if (!me && !(await fb.hasOwner().catch(() => true))) {    // very first sign-in: becomes the owner
    await fb.becomeOwner(email, user.displayName); me = { role: "owner" };
  }
  if (!me) { $("deniedEmail").textContent = email; return show("denied"); }
  state.role = me.role; $("who").textContent = user.displayName || email;
  show("main"); renderForm(); render();
  const fail = (e) => toast(`Cannot reach the database: ${e.message}`, true);
  fb.watch("schedule", (items) => { state.schedule = items.filter((i) => i.name && i.times); render(); }, fail);
  fb.watch("notes", (items) => { state.notes = items; renderNotes(); }, fail);
  if (me.role === "owner") fb.watch("members", (items) => { state.members = items; renderMembers(); }, fail);
}

$("signinBtn").onclick = () => fb.signIn().catch((e) => toast(e.message, true));
for (const b of document.querySelectorAll("[data-signout]")) b.onclick = () => fb.signOut();
$("prev").onclick = () => { state.month = new Date(state.month.getFullYear(), state.month.getMonth() - 1, 1); renderCalendar(); };
$("next").onclick = () => { state.month = new Date(state.month.getFullYear(), state.month.getMonth() + 1, 1); renderCalendar(); };
$("todayBtn").onclick = () => { state.month = firstOfMonth(new Date()); state.day = iso(new Date()); render(); };
$("addHere").onclick = () => { state.editing = null; renderForm(); $("form").repeat.value = "once"; $("form").date.value = state.day; state.tab = "add"; render(); };
$("form").onsubmit = save;
$("removeBtn").onclick = removeItem;
$("cancelBtn").onclick = () => { state.editing = null; renderForm(); };
$("noteForm").onsubmit = addNote;
$("memberForm").onsubmit = addMember;
for (const b of document.querySelectorAll(".tabs button")) b.onclick = () => { state.tab = b.dataset.tab; render(); window.scrollTo(0, 0); };
fb.onUser((u) => start(u).catch((e) => { toast(e.message, true); show("signin"); }));
