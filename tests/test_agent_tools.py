"""Receptionist tool logic through the Grok SIP transport with a fake realtime session (no network)."""
import asyncio
import json
import unittest
from datetime import date

from agent import dates as D
from agent.config import Config
from agent.session import CallSession, build_instructions
from agent.transports.grok_sip import GrokSipTransport
from booking import slots as S
from tests.helpers import NOW, FakeRest, FakeWS, StoreBooking, fake_connect, find_slot, make_store, wait_until

TARGET = "tel:+15005550006"


class Call:
    """A running call: push model events, read the tool outputs we sent back."""

    def __init__(self, refer_status=200, caller_id="+15005550006", transfer_target=TARGET, **cfg):
        self.store = make_store()
        self.booking = StoreBooking(self.store)
        self.ws, self.rest = FakeWS(), FakeRest(refer_status)
        self.rest.ws = self.ws
        self.reports = []
        self.cfg = Config(speech_seconds_per_word=0, transfer_target=transfer_target, **cfg)

        async def reporter(r):
            self.reports.append(r)

        self.sess = CallSession(self.cfg, self.booking, GrokSipTransport("call_test_0001", "k", self.rest,
                                                                       fake_connect(self.ws)),
                                caller_id=caller_id, call_id="call_test_0001", now_fn=lambda: NOW, reporter=reporter)
        self.n = 0

    async def __aenter__(self):
        self.task = asyncio.create_task(self.sess.run())
        await wait_until(lambda: self.ws.of_type("session.update"))
        return self

    async def __aexit__(self, *exc):
        if not self.task.done():
            await self.ws.close()
            await asyncio.wait_for(self.task, 5)

    async def tool(self, name, **args) -> dict:
        self.n += 1
        before = len(self.ws.tool_outputs())
        self.ws.push({"type": "response.function_call_arguments.done", "name": name, "call_id": f"fc{self.n}",
                      "arguments": json.dumps(args)})
        await wait_until(lambda: len(self.ws.tool_outputs()) > before)
        return self.ws.tool_outputs()[-1]


class SessionSetup(unittest.IsolatedAsyncioTestCase):
    async def test_session_update_then_greeting(self):
        async with Call() as c:
            first, second = c.ws.sent[0], c.ws.sent[1]
            self.assertEqual(first["type"], "session.update")
            s = first["session"]
            self.assertEqual(s["voice"], "ara")
            self.assertEqual(s["turn_detection"]["idle_timeout_ms"], 15000)
            self.assertIn("Today is Monday, January 4th, 2027", s["instructions"])
            self.assertIn("Sun Jan 10 = 2027-01-10 (closed)", s["instructions"])
            self.assertEqual(second["type"], "response.create")
            self.assertIn("AI assistant", second["response"]["instructions"])   # discloses it's an AI up front

    def test_prompt_rules(self):
        p = build_instructions(Config(), None, NOW)
        self.assertNotIn("{{", p)
        self.assertIn("never claim to be a person", p)
        self.assertIn("caller ID isn't available", p)
        self.assertIn("Check with `find_times` BEFORE taking a name", p)
        self.assertIn("call `transfer_to_manager` IMMEDIATELY", p)


class FindTimes(unittest.IsolatedAsyncioTestCase):
    async def test_open_exact(self):
        async with Call() as c:
            d, t = find_slot(c.store, "open", date(2027, 1, 6))
            out = await c.tool("find_times", service="Oil & Filter Change", date=d, time=t)
            self.assertEqual(out["status"], "open")
            self.assertEqual(out["slot"], {"say": D.slot_words({"date": d, "time": t}), "date": d, "time": t})
            # the result is followed by response.create so the model speaks
            self.assertEqual(c.ws.sent[-1]["type"], "response.create")

    async def test_taken_offers_nearest_three(self):
        async with Call() as c:
            d, t = find_slot(c.store, "taken", date(2027, 1, 6))
            out = await c.tool("find_times", service="Brake Inspection", date=d, time=t)
            self.assertEqual(out["status"], "taken")
            self.assertEqual(len(out["options"]), 3)
            self.assertTrue(out["say_options"])
            self.assertIn("already booked", out["next"])

    async def test_sunday_is_never_offered_and_words_resolve(self):
        async with Call() as c:
            out = await c.tool("find_times", service="oil", date="Sunday", time="10 am")
            self.assertEqual(out["status"], "outside_hours")
            self.assertIn("closed on Sundays", out["reason"])
            for o in out["options"]:
                self.assertNotEqual(date.fromisoformat(o["date"]).weekday(), 6)
            self.assertEqual(c.booking.calls[-1][2:], ("2027-01-10", "10:00 AM"))
            out = await c.tool("find_times", service="oil", date="soonest")
            self.assertEqual(out["status"], "soonest")
            self.assertTrue(all(o["date"] + o["time"] >= "2027-01-04" for o in out["options"]))
            # not before an hour from now (8:00 -> 9:00)
            first = out["options"][0]
            self.assertFalse(first["date"] == "2027-01-04" and S.parse_time_min(first["time"]) < 540)

    async def test_need_info_and_too_far(self):
        async with Call() as c:
            out = await c.tool("find_times", service="", date="")
            self.assertEqual(out["status"], "need_info")
            self.assertIn("what's going on", out["missing"])
            out = await c.tool("find_times", service="oil", date="2027-06-01")
            self.assertEqual(out["status"], "none")
            self.assertIn("twelve weeks", out["next"])
            self.assertEqual(c.booking.calls, [])


class BookService(unittest.IsolatedAsyncioTestCase):
    async def test_refuses_a_time_find_times_did_not_return(self):
        async with Call() as c:
            d, t = find_slot(c.store, "open", date(2027, 1, 6))
            out = await c.tool("book_service", service="oil", date=d, time=t, first_name="Sam", last_name="Rivera")
            self.assertEqual(out["status"], "check_first")
            self.assertFalse([x for x in c.booking.calls if x[0] == "book"])
            self.assertEqual(c.store.bookings, [])

    async def test_check_then_book_then_report(self):
        async with Call() as c:
            d, t = find_slot(c.store, "taken", date(2027, 1, 6))
            opts = (await c.tool("find_times", service="Brake Inspection", date=d, time=t))["options"]
            out = await c.tool("book_service", service="Brake Inspection", problem="squeals", date=opts[0]["date"],
                               time=opts[0]["time"], first_name="Sam", last_name="Rivera",
                               vehicle={"year": "2017", "make": "Honda", "model": "Civic"})
            self.assertEqual(out["status"], "booked")
            ref = c.store.bookings[-1]["ref"]
            self.assertEqual(out["confirmation_code"], D.spell_ref(ref))
            self.assertEqual(c.store.bookings[-1]["customer"]["phone"], "5005550006")   # caller ID
            c.ws.push({"type": "response.function_call_arguments.done", "name": "end_call", "call_id": "end",
                       "arguments": "{}"})
            await asyncio.wait_for(c.task, 5)
        self.assertEqual(c.rest.hangups, ["call_test_0001"])
        r = c.reports[0]
        self.assertTrue(r["booked"])
        self.assertIn(f"confirmation {ref}", r["text"])
        self.assertIn("Vehicle: 2017 Honda Civic", r["text"])
        self.assertIn("Ended: assistant ended the call", r["text"])

    async def test_time_only_uses_the_offered_day(self):
        async with Call() as c:
            out = await c.tool("find_times", service="oil", date="2027-01-12")
            pick = out["options"][0]
            out = await c.tool("book_service", service="oil", date="", time=pick["time"].lower().replace(" ", ""),
                               first_name="Sam", last_name="Rivera", phone="555-555-0142")
            self.assertEqual(out["status"], "booked")
            self.assertEqual(c.store.bookings[-1]["date"], pick["date"])

    async def test_slot_taken_between_check_and_book(self):
        async with Call() as c:
            out = await c.tool("find_times", service="oil", date="2027-01-12")
            pick = out["options"][0]
            m = S.parse_time_min(pick["time"])
            c.store.book({"services": ["oil"], "slot": f"{pick['date']}T{m // 60:02d}:{m % 60:02d}"},
                         {"first_name": "Other", "last_name": "Caller", "phone": "5555550100"})
            out = await c.tool("book_service", service="oil", date=pick["date"], time=pick["time"],
                               first_name="Sam", last_name="Rivera")
            self.assertEqual(out["status"], "taken")
            self.assertIn("just filled up", out["next"])
            self.assertNotIn(pick["time"], [o["time"] for o in out["options"] if o["date"] == pick["date"]])
            new = out["options"][0]
            out = await c.tool("book_service", service="oil", date=new["date"], time=new["time"],
                               first_name="Sam", last_name="Rivera")
            self.assertEqual(out["status"], "booked")

    async def test_need_info(self):
        async with Call(caller_id=None) as c:
            out = await c.tool("find_times", service="oil", date="2027-01-12")
            pick = out["options"][0]
            out = await c.tool("book_service", service="oil", date=pick["date"], time=pick["time"], first_name="Sam",
                               last_name="", email="sam at example")
            self.assertEqual(out["status"], "need_info")
            for w in ("last name", "phone", "email"):
                self.assertIn(w, out["missing"])

    async def test_outside_hours_never_reaches_the_scheduler(self):
        async with Call() as c:
            out = await c.tool("book_service", service="oil", date="2027-01-09", time="4:00 PM",
                               first_name="Sam", last_name="Rivera")
            self.assertEqual(out["status"], "outside_hours")
            self.assertIn("2:45 PM", out["reason"])
            self.assertEqual(c.booking.calls, [])


class TransferAndEnd(unittest.IsolatedAsyncioTestCase):
    async def test_transfer_connected(self):
        async with Call() as c:
            c.ws.push({"type": "response.output_audio_transcript.done",
                       "transcript": "Sure, I'll get a manager for you. I'm also sending the manager a summary."})
            c.ws.push({"type": "response.function_call_arguments.done", "name": "transfer_to_manager", "call_id": "t1",
                       "arguments": json.dumps({"reason": "Unhappy with last repair", "caller_name": "Sam",
                                                "mood": "upset"})})
            await asyncio.wait_for(c.task, 5)
        self.assertEqual(c.rest.refers, [("call_test_0001", TARGET)])
        self.assertEqual(c.ws.tool_outputs(), [])          # nothing sent after a good transfer
        text = c.reports[0]["text"]
        self.assertIn("transferred to a manager", text)
        self.assertIn("connected (reason: Unhappy with last repair)", text)
        self.assertIn("Caller mood: upset", text)

    async def test_transfer_failed_takes_a_message(self):
        async with Call(refer_status=504) as c:
            out = await c.tool("transfer_to_manager", reason="wants a person")
            self.assertEqual(out["status"], "failed")
            self.assertIn("take a message", out["detail"])

    async def test_no_transfer_target_configured(self):
        async with Call(transfer_target="") as c:
            out = await c.tool("transfer_to_manager", reason="wants a person")
            self.assertEqual(out["status"], "failed")
            self.assertEqual(c.rest.refers, [])

    async def test_idle_twice_says_goodbye_and_hangs_up(self):
        async with Call() as c:
            c.ws.push({"type": "input_audio_buffer.timeout_triggered"})
            c.ws.push({"type": "input_audio_buffer.speech_started"})
            c.ws.push({"type": "input_audio_buffer.timeout_triggered"})
            await asyncio.sleep(0.05)
            self.assertEqual(c.rest.hangups, [])
            c.ws.push({"type": "input_audio_buffer.timeout_triggered"})
            await asyncio.wait_for(c.task, 5)
        self.assertEqual(c.rest.hangups, ["call_test_0001"])
        forced = [m for m in c.ws.of_type("conversation.item.create") if m["item"]["type"] == "force_message"]
        self.assertEqual(len(forced), 1)

    async def test_time_limit(self):
        async with Call(max_call_seconds=20) as c:
            await asyncio.wait_for(c.task, 5)
        self.assertIn("Ended: time limit", c.reports[0]["text"])

    async def test_transcript_in_report(self):
        async with Call() as c:
            c.ws.push({"type": "conversation.item.input_audio_transcription.completed", "transcript": "Hi, my brakes squeal."})
            c.ws.push({"type": "response.output_audio_transcript.done", "transcript": "I can help with that."})
            await asyncio.sleep(0.05)
        self.assertIn("Caller: Hi, my brakes squeal.\nAssistant: I can help with that.", c.reports[0]["text"])

    async def test_unknown_tool(self):
        async with Call() as c:
            out = await c.tool("launch_rocket")
            self.assertEqual(out["status"], "error")


class Dates(unittest.TestCase):
    TODAY = date(2027, 1, 4)   # Monday

    def test_resolve_date(self):
        R = lambda s: D.resolve_date(s, self.TODAY).isoformat()  # noqa: E731
        self.assertEqual(R("2027-01-05"), "2027-01-05")
        self.assertEqual(R("tomorrow"), "2027-01-05")
        self.assertEqual(R("Monday"), "2027-01-11")           # never today itself
        self.assertEqual(R("next Tuesday"), "2027-01-05")
        self.assertEqual(R("Tuesday next week"), "2027-01-12")
        self.assertEqual(R("Jan 15th"), "2027-01-15")
        self.assertEqual(R("Friday, January 22nd"), "2027-01-22")
        self.assertEqual(R("1/3"), "2028-01-03")              # passed -> next year
        self.assertEqual(R("in 2 weeks"), "2027-01-18")
        self.assertIsNone(D.resolve_date("whenever-ish", self.TODAY))

    def test_normalize_time(self):
        for raw, want in [("10:30 AM", "10:30 AM"), ("10:30am", "10:30 AM"), ("2 pm", "2:00 PM"),
                          ("noon", "12:00 PM"), ("10:30", "10:30 AM"), ("4:45", "4:45 PM"), ("14:15", "2:15 PM")]:
            self.assertEqual(D.normalize_time(raw), want, raw)
        self.assertIsNone(D.normalize_time("later"))

    def test_words(self):
        self.assertEqual(D.day_words("2027-01-05"), "Tuesday, January 5th")
        self.assertEqual(D.options_words([{"date": "2027-01-05", "time": "9:15 AM"}, {"date": "2027-01-05", "time": "9:30 AM"}]),
                         "9:15 AM or 9:30 AM on Tuesday, January 5th")
        self.assertEqual(D.spell_ref("BAC-7F3A2C"), "B-A-C, 7-F-3-A-2-C")


if __name__ == "__main__":
    unittest.main()
