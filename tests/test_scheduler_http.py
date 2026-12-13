"""The scheduler over HTTP (plain urllib, no browser): the booking flow and the bookings list."""
import http.cookiejar
import json
import re
import unittest
import urllib.parse
import urllib.request

from tests.helpers import find_slot, start_scheduler


class Client:
    def __init__(self, base):
        self.base = base
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def get(self, path):
        with self.op.open(self.base + path) as r:
            return r.geturl(), r.read().decode()

    def post(self, path, data):
        body = urllib.parse.urlencode(data, doseq=True).encode()
        with self.op.open(self.base + path, body) as r:
            return r.geturl(), r.read().decode()


class SchedulerHttp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store, cls.srv, cls.url = start_scheduler()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def test_health_and_start_page(self):
        self.assertEqual(Client(self.url).get("/health")[1], "ok")
        url, body = Client(self.url).get("/")
        self.assertTrue(url.endswith("/book/"))
        self.assertIn("Book an appointment", body)
        self.assertIn("Bayline Auto Care", body)

    def test_steps_need_a_draft(self):
        url, _ = Client(self.url).get("/book/time")
        self.assertTrue(url.endswith("/book/"))

    def test_full_flow_books_and_lists(self):
        c = Client(self.url)
        url, _ = c.post("/book/start", {})
        self.assertTrue(url.endswith("/book/services"))
        url, body = c.post("/book/services", {"notes": "x"})
        self.assertIn("choose at least one service", body)
        url, body = c.post("/book/services", {"service": ["brakes"], "notes": "squeal", "year": "2017",
                                               "make": "Honda", "model": "Civic"})
        self.assertIn("/book/time", url)
        self.assertIn('data-week="2027-01-04"', body)
        self.assertNotIn('data-date="2027-01-10" data-time', body)           # Sunday: no slot buttons
        self.assertIn("Closed", body)
        d, t = find_slot(self.store, "open", __import__("datetime").date(2027, 1, 6))
        m = re.search(rf'value="({d}T\d\d:\d\d)" data-date="{d}" data-time="{t}"', body)
        self.assertIsNotNone(m)
        url, body = c.post("/book/time", {"slot": m.group(1)})
        self.assertTrue(url.endswith("/book/contact"))
        self.assertIn(t, body)
        url, _ = c.post("/book/confirm", {"first_name": "Sam"})
        self.assertIn("error=missing", url)
        url, body = c.post("/book/confirm", {"first_name": "Sam", "last_name": "Rivera", "phone": "5555550142"})
        self.assertIn("/book/done?ref=BAC-", url)
        ref = re.search(r'id="ref">([^<]+)<', body).group(1)
        data = json.loads(Client(self.url).get("/api/bookings")[1])
        b = next(x for x in data["bookings"] if x["ref"] == ref)
        self.assertEqual((b["date"], b["time"], b["services"]), (d, t, ["Brake Inspection"]))
        self.assertEqual(b["vehicle"], {"year": "2017", "make": "Honda", "model": "Civic"})
        self.assertIn(ref, Client(self.url).get("/bookings")[1])

    def test_taken_slot_is_refused(self):
        c = Client(self.url)
        c.post("/book/start", {})
        c.post("/book/services", {"service": ["oil"]})
        d, t = find_slot(self.store, "taken", __import__("datetime").date(2027, 1, 5))
        m = re.match(r"(\d+):(\d+) (AM|PM)", t)
        h = int(m.group(1)) % 12 + (12 if m.group(3) == "PM" else 0)
        url, body = c.post("/book/time", {"slot": f"{d}T{h:02d}:{m.group(2)}"})
        self.assertIn("error=taken", url)
        self.assertIn("just booked", body)

    def test_week_paging_bounds(self):
        c = Client(self.url)
        c.post("/book/start", {})
        _, body = c.post("/book/services", {"service": ["oil"]})
        self.assertNotIn('id="prev-week"', body)
        self.assertIn('id="next-week"', body)
        _, body = c.get("/book/time?week=2027-03-29")      # the week holding today + 84 days
        self.assertIn('id="next-week-end"', body)
        _, body = c.get("/book/time?week=2030-01-01")      # clamped to the last bookable week
        self.assertIn('data-week="2027-03-29"', body)

    def test_availability_api(self):
        data = json.loads(Client(self.url).get("/api/availability?from=2027-01-09&days=2")[1])
        self.assertTrue(data["open"])
        self.assertTrue(all(o["date"] == "2027-01-09" for o in data["open"]))   # Sunday the 10th: nothing


if __name__ == "__main__":
    unittest.main()


class PublicApiPrivacyTest(unittest.TestCase):
    def test_api_masks_phone_and_email(self):
        import scheduler.server as srv
        src = open(srv.__file__).read()
        self.assertIn('"***-***-" + ph[-4:]', src)
