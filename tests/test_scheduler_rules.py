import unittest
from datetime import date, datetime, timedelta

from booking import slots as S
from scheduler import rules as R
from scheduler.store import SlotTaken, Store
from tests.helpers import NOW, make_store

MON, SAT, SUN = date(2027, 1, 4), date(2027, 1, 9), date(2027, 1, 10)


class HoursRule(unittest.TestCase):
    def test_slot_grid_per_day(self):
        wk = R.day_start_mins(MON)
        self.assertEqual((wk[0], wk[-1], len(wk)), (450, 1005, 38))        # 7:30 .. 4:45
        sat = R.day_start_mins(SAT)
        self.assertEqual((sat[0], sat[-1], len(sat)), (450, 885, 30))       # 7:30 .. 2:45
        self.assertEqual(R.day_start_mins(SUN), [])

    def test_check_start(self):
        self.assertEqual(R.check_start(MON, 450), "")
        self.assertEqual(R.check_start(MON, 1005), "")
        self.assertIn("after the last start", R.check_start(MON, 1020))
        self.assertIn("before opening", R.check_start(MON, 435))
        self.assertIn("quarter hour", R.check_start(MON, 460))
        self.assertIn("after the last start", R.check_start(SAT, 900))
        self.assertEqual(R.check_start(SAT, 885), "")
        self.assertIn("Sunday", R.check_start(SUN, 600))

    def test_driver_hours_rule_matches_scheduler(self):
        for i in range(14):
            d = MON + timedelta(days=i)
            for m in range(6 * 60, 19 * 60, 5):
                self.assertEqual(S.check_hours(d.isoformat(), m)[0], R.check_start(d, m) == "", (d, m))

    def test_fmt_and_week(self):
        self.assertEqual(R.fmt_min(450), "7:30 AM")
        self.assertEqual(R.fmt_min(780), "1:00 PM")
        self.assertEqual(R.fmt_min(720), "12:00 PM")
        self.assertEqual(R.week_start(SUN), MON)


class SeededAvailability(unittest.TestCase):
    def test_stable_and_realistic(self):
        a = [R.seeded_taken(MON, m, "bayline") for m in R.day_start_mins(MON)]
        b = [R.seeded_taken(MON, m, "bayline") for m in R.day_start_mins(MON)]
        self.assertEqual(a, b)
        self.assertTrue(any(a) and not all(a))
        total = taken = 0
        for i in range(60):
            d = MON + timedelta(days=i)
            for m in R.day_start_mins(d):
                total += 1
                taken += R.seeded_taken(d, m, "bayline")
        self.assertTrue(0.3 < taken / total < 0.8, taken / total)

    def test_other_seed_differs_and_empty_seed_is_all_open(self):
        a = [R.seeded_taken(MON, m, "bayline") for m in R.day_start_mins(MON)]
        b = [R.seeded_taken(MON, m, "other") for m in R.day_start_mins(MON)]
        self.assertNotEqual(a, b)
        self.assertFalse(any(R.seeded_taken(MON, m, "") for m in R.day_start_mins(MON)))


class StoreStates(unittest.TestCase):
    def test_past_closed_window(self):
        st = make_store(seed="")
        self.assertEqual(st.slot_state(MON, 450), "past")          # 7:30 < now 8:00
        self.assertEqual(st.slot_state(MON, 480), "past")          # exactly now
        self.assertEqual(st.slot_state(MON, 495), "open")
        self.assertEqual(st.slot_state(SUN, 600), "closed")
        self.assertEqual(st.slot_state(MON + timedelta(days=R.BOOKING_WINDOW_DAYS), 600), "open")
        self.assertEqual(st.slot_state(MON + timedelta(days=R.BOOKING_WINDOW_DAYS + 1), 600), "closed")
        self.assertEqual(st.slot_state(MON - timedelta(days=1), 600), "closed")

    def test_book_takes_slot_and_persists(self):
        st = make_store(seed="")
        b = st.book({"services": ["brakes"], "slot": "2027-01-05T10:15"},
                    {"first_name": "Sam", "last_name": "Rivera", "phone": "5555550142"})
        self.assertTrue(b["ref"].startswith("BAC-"))
        self.assertEqual((b["date"], b["time"], b["services"]), ("2027-01-05", "10:15 AM", ["Brake Inspection"]))
        self.assertEqual(st.slot_state(date(2027, 1, 5), 615), "taken")
        with self.assertRaises(SlotTaken):
            st.book({"services": ["oil"], "slot": "2027-01-05T10:15"}, {"first_name": "A", "last_name": "B", "phone": "1"})
        again = Store(st.dir, "", lambda: NOW)
        self.assertEqual(len(again.bookings), 1)
        self.assertEqual(again.slot_state(date(2027, 1, 5), 615), "taken")

    def test_cannot_book_closed_or_past(self):
        st = make_store(seed="")
        for slot in ("2027-01-10T10:00", "2027-01-04T07:30", "2027-01-09T15:00", "2027-01-05T10:10"):
            with self.assertRaises(SlotTaken, msg=slot):
                st.book({"services": ["oil"], "slot": slot}, {"first_name": "A", "last_name": "B", "phone": "1"})

    def test_open_slots_skip_sunday(self):
        st = make_store()
        days = {o["date"] for o in st.open_slots(MON, 14)}
        self.assertNotIn("2027-01-10", days)
        self.assertNotIn("2027-01-17", days)
        self.assertTrue(all(datetime.fromisoformat(d).weekday() != 6 for d in days))


if __name__ == "__main__":
    unittest.main()
