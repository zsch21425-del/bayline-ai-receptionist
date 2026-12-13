"""Pure slot logic (rewritten from the receptionist's proven booking script, generic shop rules)."""
import unittest

from booking import slots as S


def sl(d, t):
    m = S.parse_time_min(t)
    return {"date": d, "min": m, "time": S.fmt_min(m)}


# Mon Jan 4 .. Wed Jan 6, 2027 (+ a closed Sunday entry the scheduler would never show)
GRID = [sl("2027-01-04", "8:00 AM"), sl("2027-01-04", "12:00 PM"), sl("2027-01-04", "1:15 PM"),
        sl("2027-01-05", "8:00 AM"), sl("2027-01-05", "1:00 PM"), sl("2027-01-05", "1:30 PM"),
        sl("2027-01-05", "2:30 PM"), sl("2027-01-06", "9:00 AM"), sl("2027-01-10", "9:00 AM")]


class TimeParsing(unittest.TestCase):
    def test_parse_time_min(self):
        self.assertEqual(S.parse_time_min("1:15 PM"), 795)
        self.assertEqual(S.parse_time_min("12:00 AM"), 0)
        self.assertEqual(S.parse_time_min("12:30 pm"), 750)
        self.assertEqual(S.parse_time_min("9 a.m."), 540)
        self.assertEqual(S.parse_time_min("13:15"), 795)
        self.assertEqual(S.parse_time_min("noon"), 720)
        self.assertIsNone(S.parse_time_min("soon"))

    def test_fmt_and_add_days(self):
        self.assertEqual(S.fmt_min(795), "1:15 PM")
        self.assertEqual(S.add_days("2026-12-25", 21), "2027-01-15")


class HoursRule(unittest.TestCase):
    def test_weekday_saturday_sunday_quarter_hours(self):
        H = lambda d, t: S.check_hours(d, t)[0]  # noqa: E731
        self.assertTrue(H("2027-01-05", "7:30 AM"))
        self.assertTrue(H("2027-01-05", "4:45 PM"))
        self.assertFalse(H("2027-01-05", "5:00 PM"))
        self.assertFalse(H("2027-01-05", "7:15 AM"))
        self.assertTrue(H("2027-01-09", "2:45 PM"))
        self.assertFalse(H("2027-01-09", "3:00 PM"))
        self.assertFalse(H("2027-01-10", "10:00 AM"))
        self.assertFalse(H("2027-01-05", "10:10 AM"))
        self.assertIn("Sunday", S.check_hours("2027-01-10", "10:00 AM")[1])
        self.assertIn("Saturday", S.check_hours("2027-01-09", "3:00 PM")[1])


class PickSlot(unittest.TestCase):
    def test_exact(self):
        r = S.pick_slot(GRID, "2027-01-04", "1:15 PM")
        self.assertEqual(r, {"ok": True, "slot": {"date": "2027-01-04", "time": "1:15 PM"}})

    def test_taken_returns_three_nearest_same_day_first_never_books(self):
        r = S.pick_slot(GRID, "2027-01-05", "1:15 PM")
        self.assertFalse(r["ok"])
        self.assertTrue(r["unavailable"])
        self.assertEqual([o["time"] for o in r["options"]], ["1:00 PM", "1:30 PM", "2:30 PM"])
        self.assertTrue(all(o["date"] == "2027-01-05" for o in r["options"]))

    def test_nearest_spills_to_later_days_never_earlier(self):
        r = S.pick_slot(GRID, "2027-01-06", "8:00 AM")
        self.assertEqual(r["options"], [{"date": "2027-01-06", "time": "9:00 AM"}])   # the Sunday entry is filtered
        r = S.pick_slot(GRID, "2027-01-04", "4:00 PM")
        self.assertEqual([(o["date"], o["time"]) for o in r["options"]],
                         [("2027-01-04", "8:00 AM"), ("2027-01-04", "12:00 PM"), ("2027-01-04", "1:15 PM")])

    def test_closed_day_options_start_on_a_later_open_day(self):
        r = S.pick_slot(GRID, "2027-01-03", "8:00 AM")       # Sunday
        self.assertTrue(r["outside_hours"])
        self.assertEqual(r["options"][0]["date"], "2027-01-04")
        self.assertTrue(all(o["date"] != "2027-01-10" for o in r["options"]))

    def test_nothing_on_or_after(self):
        r = S.pick_slot(GRID, "2027-01-07", "8:00 AM")
        self.assertFalse(r["ok"])
        self.assertEqual(r["options"], [])

    def test_not_before_hides_times_already_gone(self):
        r = S.pick_slot(GRID, "2027-01-04", "8:00 AM", not_before="2027-01-04T09:00")
        self.assertFalse(r["ok"])
        self.assertNotIn({"date": "2027-01-04", "time": "8:00 AM"}, r["options"])
        self.assertEqual(r["options"][:2], [{"date": "2027-01-04", "time": "12:00 PM"},
                                            {"date": "2027-01-04", "time": "1:15 PM"}])


class FilterTimes(unittest.TestCase):
    def test_soonest_three(self):
        self.assertEqual(S.filter_times(GRID, "2027-01-04"),
                         [{"date": "2027-01-04", "time": "8:00 AM"}, {"date": "2027-01-04", "time": "12:00 PM"},
                          {"date": "2027-01-04", "time": "1:15 PM"}])

    def test_part_after_n(self):
        self.assertEqual([o["date"] + " " + o["time"] for o in S.filter_times(GRID, "2027-01-04", part="morning")],
                         ["2027-01-04 8:00 AM", "2027-01-05 8:00 AM", "2027-01-06 9:00 AM"])
        self.assertEqual([o["time"] for o in S.filter_times(GRID, "2027-01-05", part="afternoon")],
                         ["1:00 PM", "1:30 PM", "2:30 PM"])
        self.assertEqual([o["date"] + " " + o["time"] for o in S.filter_times(GRID, "2027-01-04", after="1:00 PM")],
                         ["2027-01-04 1:15 PM", "2027-01-05 1:00 PM", "2027-01-05 1:30 PM"])
        self.assertEqual(len(S.filter_times(GRID, "2027-01-04", n=1)), 1)

    def test_hours_rule_window_dedupe_not_before(self):
        slots = [sl("2027-01-10", "9:00 AM"), sl("2027-01-09", "3:00 PM"), sl("2027-01-09", "2:45 PM"),
                 sl("2027-01-11", "7:00 AM"), sl("2027-01-11", "5:00 PM"), sl("2027-01-11", "4:45 PM"),
                 sl("2027-01-11", "4:45 PM"), sl("2027-03-01", "8:00 AM")]
        self.assertEqual([o["date"] + " " + o["time"] for o in S.filter_times(slots, "2027-01-08", until="2027-01-29")],
                         ["2027-01-09 2:45 PM", "2027-01-11 4:45 PM"])
        self.assertEqual(S.filter_times(slots, "2027-01-11", not_before="2027-01-11T17:00"),
                         [{"date": "2027-03-01", "time": "8:00 AM"}])
        self.assertEqual(S.filter_times([], "2027-01-04"), [])


class TimesAnswer(unittest.TestCase):
    def test_statuses(self):
        self.assertEqual(S.times_answer(GRID, "2027-01-04", "1:15 PM")["status"], "exact")
        self.assertEqual(S.times_answer(GRID, "2027-01-05", "1:15 PM")["status"], "taken")
        self.assertEqual(S.times_answer(GRID, "2027-01-09", "4:00 PM")["status"], "outside_hours")
        self.assertEqual(S.times_answer(GRID, "2027-01-07", "8:00 AM")["status"], "none")
        self.assertEqual(S.times_answer(GRID, "2027-01-04")["status"], "soonest")
        self.assertEqual(S.times_answer([], "2027-01-04")["status"], "none")


class MatchService(unittest.TestCase):
    LABELS = ["Oil & Filter Change", "Tire Rotation", "Brake Inspection", "Battery Test & Replacement",
              "Check Engine Light Diagnostic", "A/C Check & Recharge", "Alignment & Steering Check",
              "General Repair Request"]

    def test_prefix_substring_keywords(self):
        want = {"oil change": 0, "oil": 0, "tire rotation": 1, "rotate my tires": 1, "brake": 2, "Brake Inspection": 2,
                "squealing brakes": 2, "grinding noise when I brake": 2, "battery": 3, "car won't start": 3,
                "check engine light": 4, "Check engine light is on": 4, "running rough": 4, "knocking noise": 4,
                "it stalls": 4, "rough idle": 4, "weird noises": 4, "A/C not blowing cold": 5, "ac": 5,
                "air conditioning": 5, "shaking at highway speed": 6, "pulling to the right": 6,
                "general repair": 7, "window tint": -1, "": -1}
        for w, i in want.items():
            self.assertEqual(S.match_service(w, self.LABELS), i, w)


if __name__ == "__main__":
    unittest.main()
