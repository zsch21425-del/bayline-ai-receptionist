"""Real headless Chromium: move / cancel on the website like a person, live steps with blurred
screenshots, and one whole story end to end over Agent Connect:

  call (fake ConversationRelay socket -> Agent Connect -> scripted LLM -> real browser -> real scheduler)
  -> booked + text sent -> text reply "can I move it to Friday?" -> moved on the website
  -> the customer calls back, is greeted by name, cancels.
"""
import asyncio
import unittest
from datetime import date

from booking import slots as S
from booking.driver import BookingDriver
from tests.helpers import (CALLER, Brain, browser_available, find_slot, receptionist, say, start_scheduler, tool,
                           wait_until)
from tests.test_agent_connect import Call, slot_value

SAM = {"first_name": "Sam", "last_name": "Rivera", "phone": "5555550142"}
NB = "2027-01-04T09:00"


@unittest.skipUnless(browser_available(), "no Playwright Chromium installed")
class ManageInBrowser(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.store, cls.srv, cls.url = start_scheduler()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    async def asyncSetUp(self):
        self.d = await BookingDriver(self.url).start()
        self.steps = []

        async def on_step(s):
            self.steps.append(s)
        self.d.on_step = on_step

    async def asyncTearDown(self):
        await self.d.close()

    def booked(self, d0):
        d, t = find_slot(self.store, "open", d0)
        return self.store.book({"services": ["brakes"], "slot": slot_value(d, t)}, SAM)

    async def test_move_exact_time_like_a_person(self):
        b = self.booked(date(2027, 1, 6))
        nd, nt = find_slot(self.store, "open", date(2027, 1, 14))
        r = await self.d.move(b["ref"], "5555550142", nd, nt, not_before=NB)
        self.assertEqual(r["status"], "moved", r)
        self.assertEqual(r["slot"], {"date": nd, "time": nt})
        self.assertEqual((b["date"], b["time"]), (nd, nt))
        self.assertEqual(r["ref"], b["ref"])
        texts = [s["text"] for s in self.steps]
        self.assertIn("Opened the shop's \"Change or cancel\" page", texts)
        self.assertTrue(any(t.startswith("Found appointment") for t in texts))
        self.assertEqual(self.steps[-1]["kind"], "done")
        shots = [s["image"] for s in self.steps if s["image"]]
        self.assertTrue(shots and all(i[:2] == b"\xff\xd8" for i in shots))      # JPEG screenshots

    async def test_move_to_a_taken_time_offers_nearest_and_changes_nothing(self):
        b = self.booked(date(2027, 1, 7))
        before = (b["date"], b["time"])
        td, tt = find_slot(self.store, "taken", date(2027, 1, 15))
        r = await self.d.move(b["ref"], "5555550142", td, tt, not_before=NB)
        self.assertEqual(r["status"], "taken", r)
        self.assertEqual(len(r["options"]), 3)
        for o in r["options"]:
            self.assertTrue(S.check_hours(o["date"], o["time"])[0])
        self.assertEqual((b["date"], b["time"]), before)

    async def test_cancel_and_wrong_phone(self):
        b = self.booked(date(2027, 1, 8))
        self.assertEqual((await self.d.cancel(b["ref"], "5555550177"))["status"], "not_found")
        r = await self.d.cancel(b["ref"], "5555550142")
        self.assertEqual(r["status"], "cancelled", r)
        self.assertEqual(b["status"], "cancelled")

    async def test_private_fields_are_blurred_in_live_screenshots(self):
        d, t = find_slot(self.store, "open", date(2027, 1, 12))
        page_css = []
        orig = self.d._step

        async def spy(page, text, kind="step", shot=True):
            await orig(page, text, kind, shot)
            if "/book/contact" in page.url or "/book/done" in page.url:
                page_css.append(await page.evaluate(
                    "() => getComputedStyle(document.querySelector('[data-private]')).filter"))
        self.d._step = spy
        r = await self.d.book("oil change", d, t, SAM, not_before=NB)
        self.assertEqual(r["status"], "booked")
        self.assertTrue(page_css and all("blur" in c for c in page_css), page_css)


@unittest.skipUnless(browser_available(), "no Playwright Chromium installed")
class StoryEndToEnd(unittest.IsolatedAsyncioTestCase):
    async def test_call_book_text_move_call_back_cancel(self):
        store, srv, url = start_scheduler()
        driver = await BookingDriver(url).start()
        try:
            d, t = find_slot(store, "open", date(2027, 1, 7))
            fd, ft = find_slot(store, "open", date(2027, 1, 8))
            brain = Brain([
                ("thursday", [say("One moment while I check the schedule."),
                              tool("find_times", service="Brake Inspection", date=d, time=t,
                                   problem="Brakes squeal")]),
                ("book it", [tool("book_service", service="Brake Inspection", date=d, time=t, first_name="Sam",
                                  last_name="Rivera", problem="Brakes squeal")]),
                ("friday", [tool("find_times", service="Brake Inspection", date=fd, time=ft)]),
                ("yes move", [tool("move_booking", date=fd, time=ft)]),
                ("cancel", [tool("cancel_booking")]),
            ])
            rx = receptionist(store=store, booking=driver, brain=brain)
            async with Call(rx) as c:
                r = await c.turn("my brakes squeal, can I come in thursday", timeout=40)
                self.assertIn("is open", r)
                r = await c.turn("great, book it", timeout=40)
                self.assertIn("confirmation code is B-A-C", r)
            ref = next(b["ref"] for b in store.bookings)
            self.assertEqual(rx.sms.sent[0][0], CALLER)
            self.assertIn(ref, rx.sms.sent[0][1])
            types = [e["type"] for e in rx.live.events]
            self.assertIn("booked", types)
            self.assertTrue(any(e["type"] == "step" and e.get("img") for e in rx.live.events))
            shot = next(e["img"] for e in rx.live.events if e.get("img")).rsplit("/", 1)[1]
            self.assertEqual(rx.live.shots[shot][:2], b"\xff\xd8")

            # the customer texts back
            reply = await rx.text_reply(CALLER, "can I move it to friday?")
            self.assertIn("is open", reply)
            reply = await rx.text_reply(CALLER, "yes move it")
            self.assertIn("moved", reply)
            b = store.by_ref(ref)
            self.assertEqual((b["date"], b["time"]), (fd, ft))
            self.assertIn("moved to", rx.sms.sent[-1][1])

            # and calls back: recognized, cancels the (only) booking on the website
            from tac.models.voice import TwiMLRequest
            opts = await rx.inbound_twiml(TwiMLRequest.from_form({"From": CALLER, "CallSid": "CA0002"}))
            self.assertIn("Hi Sam", opts.welcome_greeting)
            async with Call(rx, call_sid="CA0002") as c:
                r = await c.turn("yes, please cancel it", timeout=40)
                self.assertIn("cancelled", r)
            await wait_until(lambda: store.by_ref(ref)["status"] == "cancelled", 5)
            self.assertIn("is cancelled", rx.sms.sent[-1][1])
        finally:
            await driver.close()
            srv.shutdown()
            srv.server_close()
            await asyncio.sleep(0)
