"""The booking driver in a real headless Chromium against the local scheduler (offline).

Also one end-to-end call: a fake realtime model asks for times and books through the real browser.
Skips (loudly) if no Playwright Chromium is installed: `python -m playwright install chromium`.
"""
import asyncio
import json
import unittest
from datetime import date

from agent.config import Config
from agent.session import CallSession
from agent.transports.grok_sip import GrokSipTransport
from booking import slots as S
from booking.driver import BookingDriver
from tests.helpers import (FakeRest, FakeWS, NOW, browser_available, fake_connect, find_slot, open_slots,
                           start_scheduler, wait_until)

CUSTOMER = {"first_name": "Sam", "last_name": "Rivera", "phone": "5555550142", "email": "sam@example.com"}
NB = "2027-01-04T09:00"     # now (8:00) + 1 h


@unittest.skipUnless(browser_available(), "no Playwright Chromium installed")
class DriverInBrowser(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.store, cls.srv, cls.url = start_scheduler()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    async def asyncSetUp(self):
        self.d = await BookingDriver(self.url).start()

    async def asyncTearDown(self):
        await self.d.close()

    async def test_exact_open_slot(self):
        d, t = find_slot(self.store, "open", date(2027, 1, 6))
        r = await self.d.find_times("brake inspection", d, t, not_before=NB)
        self.assertEqual(r["status"], "exact", r)
        self.assertEqual(r["options"], [{"date": d, "time": t}])
        self.assertEqual(r["service"], "Brake Inspection")

    async def test_taken_slot_gives_three_nearest_matching_the_schedule(self):
        d, t = find_slot(self.store, "taken", date(2027, 1, 6))
        r = await self.d.find_times("oil change", d, t, not_before=NB)
        self.assertEqual(r["status"], "taken", r)
        want = S.pick_slot(open_slots(self.store, d, 28), d, t, NB)["options"]
        self.assertEqual(r["options"], want)
        self.assertEqual(len(r["options"]), 3)

    async def test_sunday_and_late_saturday_are_never_offered(self):
        r = await self.d.find_times("check engine light", "2027-01-10", "10:00 AM", not_before=NB)   # Sunday
        self.assertEqual(r["status"], "outside_hours")
        self.assertTrue(r["options"])
        for o in r["options"]:
            self.assertTrue(S.check_hours(o["date"], o["time"])[0], o)
            self.assertNotEqual(date.fromisoformat(o["date"]).weekday(), 6)
        r = await self.d.find_times("ac not blowing cold", "2027-01-09", "4:00 PM", not_before=NB)
        self.assertEqual(r["status"], "outside_hours")
        self.assertTrue(all(S.parse_time_min(o["time"]) <= 14 * 60 + 45 for o in r["options"]))
        self.assertEqual(r["service"], "A/C Check & Recharge")

    async def test_soonest_from_a_sunday_and_morning_filter(self):
        r = await self.d.find_times("oil change", "2027-01-10", not_before=NB)
        self.assertEqual(r["status"], "soonest")
        self.assertEqual(r["options"], S.filter_times(open_slots(self.store, "2027-01-10", 21), "2027-01-10",
                                                      not_before=NB))
        r = await self.d.find_times("oil change", "2027-01-11", part="afternoon", not_before=NB)
        self.assertTrue(all(S.parse_time_min(o["time"]) >= 720 for o in r["options"]))

    async def test_pages_forward_through_weeks(self):
        d, t = find_slot(self.store, "open", date(2027, 2, 16))           # six weeks out
        r = await self.d.find_times("tire rotation", d, t, not_before=NB)
        self.assertEqual((r["status"], r["options"][0]), ("exact", {"date": d, "time": t}))

    async def test_book_really_confirms_then_slot_is_taken(self):
        d, t = find_slot(self.store, "open", date(2027, 1, 12))
        b = await self.d.book("brake inspection", d, t, CUSTOMER, problem="squeal when braking",
                              vehicle={"year": "2017", "make": "Honda", "model": "Civic"}, not_before=NB)
        self.assertEqual(b["status"], "booked", b)
        self.assertEqual(b["slot"], {"date": d, "time": t})
        saved = next(x for x in self.store.bookings if x["ref"] == b["ref"])
        self.assertEqual((saved["date"], saved["time"], saved["services"]), (d, t, ["Brake Inspection"]))
        self.assertEqual(saved["customer"]["phone"], "5555550142")
        self.assertEqual(saved["notes"], "squeal when braking")
        again = await self.d.book("brake inspection", d, t, CUSTOMER, not_before=NB)
        self.assertEqual(again["status"], "taken")
        self.assertNotIn({"date": d, "time": t}, again["options"])
        self.assertEqual(len(again["options"]), 3)

    async def test_book_outside_hours_does_not_book(self):
        n = len(self.store.bookings)
        r = await self.d.book("oil", "2027-01-09", "3:30 PM", CUSTOMER, not_before=NB)
        self.assertEqual(r["status"], "outside_hours")
        self.assertEqual(len(self.store.bookings), n)

    async def test_general_request_when_nothing_matches(self):
        d, t = find_slot(self.store, "open", date(2027, 1, 13))
        r = await self.d.find_times("window tint", d, t, not_before=NB)
        self.assertEqual(r["service"], "General Repair Request")

    async def test_second_concurrent_job_is_busy(self):
        a, b = await asyncio.gather(self.d.find_times("oil", "2027-01-11", not_before=NB),
                                    self.d.find_times("oil", "2027-01-11", not_before=NB))
        self.assertEqual(sorted([a["status"], b["status"]]), ["busy", "soonest"])


@unittest.skipUnless(browser_available(), "no Playwright Chromium installed")
class EndToEndCall(unittest.IsolatedAsyncioTestCase):
    """Fake realtime model -> receptionist session -> real browser -> real scheduler."""

    async def test_call_checks_then_books_on_the_scheduler(self):
        store, srv, url = start_scheduler()
        driver = await BookingDriver(url).start()
        ws, rest = FakeWS(), FakeRest()
        reports = []

        async def reporter(r):
            reports.append(r)

        cfg = Config(speech_seconds_per_word=0, transfer_target="tel:+15005550006")
        sess = CallSession(cfg, driver, GrokSipTransport("call_e2e_0001", "test-key", rest, fake_connect(ws)),
                           caller_id="+15005550006", call_id="call_e2e_0001", now_fn=lambda: NOW, reporter=reporter)
        task = asyncio.create_task(sess.run())
        try:
            await wait_until(lambda: ws.of_type("session.update"))
            d, t = find_slot(store, "taken", date(2027, 1, 7))
            ws.push({"type": "conversation.item.input_audio_transcription.completed",
                     "transcript": f"My brakes squeal. Can I come in {d} at {t}?"})
            ws.push({"type": "response.function_call_arguments.done", "name": "find_times", "call_id": "fc1",
                     "arguments": json.dumps({"service": "Brake Inspection", "problem": "brakes squeal",
                                              "date": d, "time": t})})
            await wait_until(lambda: len(ws.tool_outputs()) == 1, 30)
            out = ws.tool_outputs()[0]
            self.assertEqual(out["status"], "taken")
            pick = out["options"][1]
            ws.push({"type": "response.function_call_arguments.done", "name": "book_service", "call_id": "fc2",
                     "arguments": json.dumps({"service": "Brake Inspection", "problem": "brakes squeal",
                                              "date": pick["date"], "time": pick["time"], "first_name": "Sam",
                                              "last_name": "Rivera", "phone": "",
                                              "vehicle": {"year": "2017", "make": "Honda", "model": "Civic"}})})
            await wait_until(lambda: len(ws.tool_outputs()) == 2, 30)
            booked = ws.tool_outputs()[1]
            self.assertEqual(booked["status"], "booked", booked)
            saved = store.bookings[-1]
            self.assertEqual((saved["date"], saved["time"]), (pick["date"], pick["time"]))
            self.assertEqual(saved["customer"]["phone"], "5005550006")       # from caller ID
            self.assertEqual(booked["confirmation_code"].replace("-", "").replace(", ", ""),
                             saved["ref"].replace("-", ""))
            ws.push({"type": "response.function_call_arguments.done", "name": "end_call", "call_id": "fc3",
                     "arguments": "{}"})
            await asyncio.wait_for(task, 10)
            self.assertEqual(rest.hangups, ["call_e2e_0001"])
            self.assertTrue(reports and reports[0]["booked"])
            self.assertIn(saved["ref"], reports[0]["text"])
        finally:
            if not task.done():
                task.cancel()
            await driver.close()
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
