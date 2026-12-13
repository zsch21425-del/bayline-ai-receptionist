"""The scheduler's "Change or cancel" pages and the store's reschedule/cancel (no browser)."""
import unittest
from datetime import date

from scheduler.store import BadSlot, SlotTaken
from tests.helpers import find_slot, make_store, start_scheduler
from tests.test_scheduler_http import Client

SAM = {"first_name": "Sam", "last_name": "Rivera", "phone": "(555) 555-0142"}


def value(d, t):
    from booking import slots as S
    from scheduler import rules as R
    return f"{d}T{R.hhmm(S.parse_time_min(t))}"


class StoreManage(unittest.TestCase):
    def test_find_needs_code_and_matching_phone(self):
        st = make_store()
        d, t = find_slot(st, "open", date(2027, 1, 6))
        b = st.book({"services": ["oil"], "slot": value(d, t)}, SAM)
        digits = b["ref"][4:]
        self.assertIs(st.find(b["ref"], "5555550142"), b)
        self.assertIs(st.find(digits, "+1 555 555 0142"), b)          # code without prefix, phone in E.164
        self.assertIs(st.find("bac" + digits, "555-555-0142"), b)
        self.assertIsNone(st.find(b["ref"], "5555550177"))             # someone else's phone
        self.assertIsNone(st.find("BAC-00000", "5555550142"))

    def test_reschedule_frees_the_old_slot_and_keeps_the_code(self):
        st = make_store()
        d1, t1 = find_slot(st, "open", date(2027, 1, 6))
        d2, t2 = find_slot(st, "open", date(2027, 1, 8))
        b = st.book({"services": ["oil"], "slot": value(d1, t1)}, SAM)
        st.reschedule(b["ref"], value(d2, t2))
        self.assertEqual((b["date"], b["time"], b["status"]), (d2, t2, "confirmed"))
        self.assertEqual(b["history"][0]["from"], value(d1, t1))
        from booking import slots as S
        self.assertEqual(st.slot_state(date.fromisoformat(d1), S.parse_time_min(t1)), "open")   # old slot freed
        dt, tt = find_slot(st, "taken", date(2027, 1, 8))
        with self.assertRaises(SlotTaken):
            st.reschedule(b["ref"], value(dt, tt))
        st.cancel(b["ref"])
        self.assertEqual(b["status"], "cancelled")
        with self.assertRaises(BadSlot):
            st.cancel(b["ref"])
        self.assertIsNone(st.find(b["ref"], "5555550142"))             # cancelled = not manageable


class ManageHttp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store, cls.srv, cls.url = start_scheduler()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def book(self, d0=date(2027, 1, 6)):
        d, t = find_slot(self.store, "open", d0)
        return self.store.book({"services": ["brakes"], "slot": value(d, t)}, SAM)

    def test_move_flow(self):
        b = self.book()
        c = Client(self.url)
        url, body = c.post("/book/manage", {"ref": b["ref"], "phone": "5555550142"})
        self.assertTrue(url.endswith("/book/manage/view"))
        self.assertIn('id="m-when"', body)
        self.assertIn("data-private", body)
        nd, nt = find_slot(self.store, "open", date(2027, 1, 13))
        url, body = c.get(f"/book/manage/time?week=2027-01-11")
        self.assertIn("Pick a new time", body)
        self.assertIn('action="/book/manage/time"', body)
        url, body = c.post("/book/manage/time", {"slot": value(nd, nt)})
        self.assertTrue(url.endswith("/book/manage/confirm"))
        self.assertIn('id="m-new"', body)
        url, body = c.post("/book/manage/confirm", {})
        self.assertIn("/book/done", url)
        self.assertIn("Your new time is set!", body)
        self.assertEqual((b["date"], b["time"]), (nd, nt))

    def test_cancel_flow_and_not_found(self):
        b = self.book(date(2027, 1, 7))
        c = Client(self.url)
        url, _ = c.post("/book/manage", {"ref": b["ref"], "phone": "5555550199"})
        self.assertIn("error=notfound", url)
        c.post("/book/manage", {"ref": b["ref"], "phone": "5555550142"})
        url, body = c.post("/book/manage/cancel", {})
        self.assertIn("/book/cancelled", url)
        self.assertIn(b["ref"], body)
        self.assertEqual(b["status"], "cancelled")
        url, _ = c.get("/book/manage/view")                       # session is gone with the booking
        self.assertTrue(url.endswith("/book/manage"))
        _, rows = Client(self.url).get("/bookings")
        self.assertIn('class="cancelled"', rows)

    def test_taken_slot_on_move_is_refused(self):
        b = self.book(date(2027, 1, 8))
        c = Client(self.url)
        c.post("/book/manage", {"ref": b["ref"], "phone": "5555550142"})
        td, tt = find_slot(self.store, "taken", date(2027, 1, 12))
        url, body = c.post("/book/manage/time", {"slot": value(td, tt)})
        self.assertIn("error=taken", url)
        self.assertIn("just booked", body)
