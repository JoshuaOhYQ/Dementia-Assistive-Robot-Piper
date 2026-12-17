"""Checks the caregiver page without opening a browser.

    python tests\test_caregiver_page.py

Uses a throwaway database, so the real piper_diary.db is not touched.
"""
import sys as _sys, pathlib as _pl  # run from the robot_server folder's code
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1]))
import os
import tempfile
import unittest
from pathlib import Path

TMP = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["PIPER_DB"] = str(Path(TMP.name) / "caregiver_test.db")
os.environ["CAREGIVER_SECRET"] = "test-secret"          # so importing writes no settings file

import caregiver_page as cp  # noqa: E402

cp.CAREGIVER_ENV = Path(TMP.name) / ".env.caregiver"    # never touch the real settings file
from services import memory_service as ms  # noqa: E402


class CaregiverPage(unittest.TestCase):
    def setUp(self):
        self.assertTrue(ms.available(), ms.describe_memory())
        ms.memory.clear(conversation=True, notes=True, facts=True, schedule=True)
        cp.CAREGIVER_PIN = ""
        cp._failed.clear()
        cp.app.config["TESTING"] = True
        self.web = cp.app.test_client()
        self.web.get("/")
        with self.web.session_transaction() as s:
            self.token = s["token"]

    @staticmethod
    def remote():
        """A browser on another device, arriving over HTTPS through Tailscale Serve."""
        web = cp.app.test_client()
        web.environ_base.update(HTTP_TAILSCALE_USER_LOGIN="mei@example.com",
                                HTTP_X_FORWARDED_PROTO="https", HTTP_X_FORWARDED_FOR="100.101.1.2")
        return web

    def post(self, path, **form):
        return self.web.post(path, data={"token": self.token, **form})

    def test_empty_page_opens(self):
        page = self.web.get("/").get_data(as_text=True)
        self.assertIn("No repeating medicines or activities", page)
        self.assertIn("Nothing scheduled", page)
        self.assertIn('class="cal"', page)

    def test_one_date_medicine_is_read_back(self):
        """17 Dec: a medicine saved as "One date only" made PIPER say
        "I do not have a medicine schedule saved"."""
        from datetime import datetime, timedelta
        from services import notes_service
        today = datetime.now().strftime("%Y-%m-%d")
        old = (datetime.now() - timedelta(days=3)).strftime("%Y-%m-%d")
        later = (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%d")
        ms.memory.save_schedule_item("medicine", "Flu jab", "10am", date=later)
        ms.memory.save_schedule_item("medicine", "Panadol", "11:59pm", dose="1 tablet",
                                     instructions="after food", date=today)
        ms.memory.save_schedule_item("medicine", "Old antibiotic", "8am", date=old)
        reply = notes_service.reply_for("when do I take my medicine?")
        self.assertIn("Panadol", reply)
        self.assertIn("today", reply)
        self.assertNotIn("do not have", reply)
        self.assertNotIn("Old antibiotic", reply)      # past one-off dates are left out
        self.assertNotIn("Flu jab", reply)             # a later date is an appointment

    def test_add_and_show_a_medicine(self):
        r = self.post("/schedule", kind="medicine", name="Metformin", dose="500 mg",
                      times="8am, 8pm", instructions="after food")
        self.assertEqual(r.status_code, 302)
        page = self.web.get("/").get_data(as_text=True)
        self.assertIn("Metformin", page)
        self.assertIn("8 AM, 8 PM", page)
        self.assertIn("Every day", page)
        self.assertNotIn("Plan the month on the calendar", page)

    def test_changing_a_time_replaces_the_old_one(self):
        self.post("/schedule", kind="medicine", name="Metformin", times="8am, 8pm")
        item = ms.memory.schedule()[0]
        self.assertIn('value="8 AM, 8 PM"', self.web.get(f"/?edit={item['id']}").get_data(as_text=True))
        self.post("/schedule", id=item["id"], kind="medicine", name="Metformin", times="9am")
        self.assertEqual([i["times"] for i in ms.memory.schedule()], [["09:00"]])

    def test_some_days_only(self):
        self.post("/schedule", kind="activity", name="Physiotherapy", times="3pm",
                  days=["Tue", "Fri"])
        self.assertEqual(ms.memory.schedule()[0]["days"], "Tue,Fri")

    # ------------------------------------------------------------ calendar

    def test_one_off_appointment_shows_on_its_day(self):
        r = self.post("/schedule", kind="activity", name="Eye doctor", times="10:30am",
                      repeat="once", date="2026-12-14", instructions="bring glasses")
        self.assertIn("day=2026-12-14", r.headers["Location"])
        page = self.web.get("/?day=2026-12-14").get_data(as_text=True)
        self.assertIn('<span class="ev">10:30 AM Eye doctor</span>', page)
        self.assertIn("Monday 14 December 2026", page)
        self.assertIn("bring glasses", page)
        other = self.web.get("/?day=2026-12-15").get_data(as_text=True)
        self.assertIn("Nothing scheduled", other)

    def test_month_navigation(self):
        self.post("/schedule", kind="activity", name="New year lunch", times="1pm",
                  repeat="once", date="2027-01-01")
        page = self.web.get("/?month=2027-01").get_data(as_text=True)
        self.assertIn("January 2027", page)
        self.assertIn("?month=2026-12", page)                      # previous
        self.assertIn("?month=2027-02", page)                      # next
        self.assertIn("1 PM New year lunch", page)

    def test_repeating_activity_and_medicines_on_the_calendar(self):
        self.post("/schedule", kind="activity", name="Walk", times="5pm", days=["Sat"])
        self.post("/schedule", kind="medicine", name="Metformin", times="8am, 8pm")
        page = self.web.get("/?month=2026-12").get_data(as_text=True)
        self.assertIn('<span class="rt">5 PM Walk</span>', page)
        self.assertIn('<span class="md">2 meds</span>', page)

    def test_one_date_needs_a_date(self):
        r = self.post("/schedule", kind="activity", name="Dentist", times="9am", repeat="once")
        self.assertIn("pick+the+date", r.headers["Location"])
        self.assertEqual(ms.memory.schedule(), [])

    def test_editing_moves_an_appointment(self):
        self.post("/schedule", kind="activity", name="Dentist", times="9am",
                  repeat="once", date="2026-12-14")
        i = ms.memory.schedule()[0]
        page = self.web.get(f"/?edit={i['id']}").get_data(as_text=True)
        self.assertIn('value="once" checked', page)
        self.assertIn('value="2026-12-14"', page)
        self.post("/schedule", id=i["id"], kind="activity", name="Dentist", times="9am",
                  repeat="once", date="2026-12-18")
        self.assertEqual([x["date"] for x in ms.memory.schedule()], ["2026-12-18"])

    def test_bad_time_is_explained_not_saved(self):
        r = self.post("/schedule", kind="medicine", name="Metformin", times="after lunch")
        self.assertIn("error=Not+saved", r.headers["Location"])
        self.assertEqual(ms.memory.schedule(), [])

    def test_remove(self):
        self.post("/schedule", kind="medicine", name="Metformin", times="8am")
        self.post(f"/schedule/{ms.memory.schedule()[0]['id']}/delete")
        self.assertEqual(ms.memory.schedule(), [])

    def test_notes_add_replace_delete(self):
        self.post("/notes", text="She has two pets, a fish and a dog")
        r = self.post("/notes", text="She has three pets now, a fish, a dog and a cat")
        self.assertIn("replaced", r.headers["Location"])
        notes = ms.memory.notes()
        self.assertEqual(len(notes), 1)
        self.post(f"/notes/{notes[0][0]}/delete")
        self.assertEqual(ms.memory.notes(), [])

    def test_start_fresh_keeps_the_schedule(self):
        self.post("/schedule", kind="medicine", name="Metformin", times="8am")
        ms.memory.record("hello", {"speech": "Hi there"})
        ms.memory.add_note("I like tea")
        self.post("/start-fresh")                                 # not confirmed
        self.assertEqual(len(ms.memory.notes()), 1)
        self.post("/start-fresh", confirm="yes")
        self.assertEqual((ms.memory.notes(), ms.memory.transcript()), ([], []))
        self.assertEqual(len(ms.memory.schedule()), 1)

    def test_conversation_is_shown_and_escaped(self):
        ms.memory.record("<script>alert(1)</script>", {"speech": "Hello"})
        page = self.web.get("/").get_data(as_text=True)
        self.assertIn("&lt;script&gt;", page)
        self.assertNotIn("<script>alert", page)

    def test_post_without_token_is_refused(self):
        self.web.post("/schedule", data={"kind": "medicine", "name": "X", "times": "8am"})
        self.assertEqual(ms.memory.schedule(), [])

    def test_pin(self):
        cp.CAREGIVER_PIN = "2468"
        web = self.remote()
        self.assertIn("/login", web.get("/").headers["Location"])
        self.assertIn("not right", web.post("/login", data={"pin": "1111"}).get_data(as_text=True))
        web.post("/login", data={"pin": "2468"})
        self.assertEqual(web.get("/").status_code, 200)

    def test_wrong_pins_lock_the_device_for_a_minute(self):
        cp.CAREGIVER_PIN = "2468"
        web = self.remote()
        for _ in range(cp.MAX_TRIES):
            web.post("/login", data={"pin": "0000"})
        page = web.post("/login", data={"pin": "2468"}).get_data(as_text=True)
        self.assertIn("Too many wrong PINs", page)               # even the right PIN waits
        cp._failed.clear()
        self.assertEqual(web.post("/login", data={"pin": "2468"}).status_code, 302)

    def test_change_pin(self):
        cp.CAREGIVER_PIN = "2468"
        web = self.remote()
        web.post("/login", data={"pin": "2468"})
        web.get("/")
        with web.session_transaction() as s:
            token = s["token"]
        r = web.post("/settings/pin", data={"token": token, "new_pin": "12", "again": "12"})
        self.assertIn("4+to+8+digits", r.headers["Location"])
        r = web.post("/settings/pin", data={"token": token, "new_pin": "135790", "again": "135791"})
        self.assertIn("not+the+same", r.headers["Location"])
        web.post("/settings/pin", data={"token": token, "new_pin": "135790", "again": "135790"})
        self.assertEqual(cp.CAREGIVER_PIN, "135790")
        self.assertIn("CAREGIVER_PIN=135790", cp.CAREGIVER_ENV.read_text())
        fresh = self.remote()
        self.assertIn("not right", fresh.post("/login", data={"pin": "2468"}).get_data(as_text=True))
        self.assertEqual(fresh.post("/login", data={"pin": "135790"}).status_code, 302)

    def test_sign_out(self):
        cp.CAREGIVER_PIN = "2468"
        web = self.remote()
        web.post("/login", data={"pin": "2468"})
        page = web.get("/").get_data(as_text=True)
        self.assertIn("Sign out", page)
        with web.session_transaction() as s:
            token = s["token"]
        web.post("/logout", data={"token": token})
        self.assertIn("/login", web.get("/").headers["Location"])

    def test_settings_show_the_https_address(self):
        cp._ts_cache.update(at=cp.time.time(), url="https://laptop.tail1234.ts.net")
        self.assertIn("<code>https://laptop.tail1234.ts.net</code>", self.web.get("/").get_data(as_text=True))
        cp._ts_cache.update(at=0.0, url=None)

    # ------------------------------------------------------------ layouts

    PHONE = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0) Mobile/15E148"}

    def test_phone_gets_the_phone_layout(self):
        page = self.web.get("/", headers=self.PHONE).get_data(as_text=True)
        self.assertIn('class="tabs"', page)
        self.assertNotIn('class="cal"', page)                    # Today tab first
        laptop = self.web.get("/").get_data(as_text=True)
        self.assertNotIn('class="tabs"', laptop)

    def test_phone_tabs(self):
        self.post("/schedule", kind="activity", name="Dentist", times="9am",
                  repeat="once", date="2026-12-20")
        cal = self.web.get("/?tab=calendar&day=2026-12-20", headers=self.PHONE).get_data(as_text=True)
        self.assertIn('class="cal"', cal)
        self.assertIn("Dentist", cal)
        add = self.web.get("/?tab=add", headers=self.PHONE).get_data(as_text=True)
        self.assertIn('name="repeat" value="once"', add)
        more = self.web.get("/?tab=more", headers=self.PHONE).get_data(as_text=True)
        self.assertIn("Set PIN", more)
        self.assertIn("Secure address (HTTPS)", more)

    def test_phone_save_returns_to_the_calendar_tab(self):
        r = self.web.post("/schedule", headers=self.PHONE, data={
            "token": self.token, "tab": "calendar", "kind": "activity", "name": "Dentist",
            "times": "9am", "repeat": "once", "date": "2026-12-20"})
        self.assertIn("tab=calendar", r.headers["Location"])
        self.assertIn("day=2026-12-20", r.headers["Location"])

    def test_switch_layout(self):
        self.web.get("/view/laptop")
        self.assertNotIn('class="tabs"', self.web.get("/", headers=self.PHONE).get_data(as_text=True))
        self.web.get("/view/phone")
        self.assertIn('class="tabs"', self.web.get("/").get_data(as_text=True))

    def test_other_devices_need_a_pin(self):
        self.assertEqual(self.remote().get("/").status_code, 403)        # no PIN set yet
        cp.CAREGIVER_PIN = "2468"
        self.assertIn("/login", self.remote().get("/").headers["Location"])

    def test_laptop_itself_needs_no_pin(self):
        cp.CAREGIVER_PIN = "2468"
        self.assertEqual(cp.app.test_client().get("/").status_code, 200)

    def test_remote_cookie_is_https_only_and_headers_are_set(self):
        cp.CAREGIVER_PIN = "2468"
        r = self.remote().post("/login", data={"pin": "2468"})
        self.assertIn("Secure", r.headers.get("Set-Cookie", ""))
        self.assertIn("max-age", r.headers.get("Strict-Transport-Security", ""))
        self.assertEqual(r.headers["X-Frame-Options"], "DENY")

    def test_page_listens_only_on_the_laptop(self):
        self.assertEqual(cp._host(), "127.0.0.1")


def tearDownModule():
    conn = getattr(ms.diary, "_conn", None)
    if conn is not None:
        conn.close()            # Windows can't delete an open database file
    TMP.cleanup()


if __name__ == "__main__":
    unittest.main(verbosity=1)
