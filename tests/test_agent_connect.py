"""The receptionist on Twilio Agent Connect (real `tac` VoiceChannel + ConversationRelay provider).

A fake ConversationRelay websocket sends setup / prompt / interrupt / dtmf exactly as Twilio does; a
scripted LLM makes the tool calls; bookings go to a real scheduler Store. Nothing leaves the machine.
"""
import asyncio
import json
import unittest
from datetime import date

from agent import departments as DEP
from tests.helpers import (CALLER, REPORTS, Brain, FakeRelayWS, find_slot, receptionist, say, tool, wait_until)


def open_on(store, d):
    return find_slot(store, "open", d)


def slot_value(d: str, t: str) -> str:
    """('2027-01-07', '10:30 AM') -> the scheduler's slot value '2027-01-07T10:30'."""
    from booking import slots as S
    from scheduler import rules as R
    return f"{d}T{R.hhmm(S.parse_time_min(t))}"


class Call:
    """One call: the websocket task running Agent Connect's handle_websocket."""

    def __init__(self, rx, call_sid="CA0001", caller=CALLER, direction="inbound"):
        self.rx, self.ws = rx, FakeRelayWS()
        self.call_sid, self.caller, self.direction = call_sid, caller, direction

    async def __aenter__(self):
        self.task = asyncio.create_task(self.rx.vc.handle_websocket(self.ws))
        self.ws.setup(self.call_sid, self.caller, direction=self.direction)
        await asyncio.sleep(0)
        return self

    async def __aexit__(self, *exc):
        self.ws.hang_up()
        await asyncio.wait_for(self.task, 10)
        await asyncio.sleep(0.05)

    async def turn(self, text, n_more=1, timeout=5):
        want = self.ws.finals() + n_more
        self.ws.say(text)
        await wait_until(lambda: self.ws.finals() >= want, timeout)
        return self.ws.replies()[-1] if self.ws.replies() else ""


class Booking(unittest.IsolatedAsyncioTestCase):
    async def test_streams_tokens_then_last_and_books_with_a_text(self):
        rx = receptionist()
        d, t = open_on(rx.store, date(2027, 1, 7))
        brain = Brain([
            ("brakes", [say("One moment "), say("while I check the schedule."),
                        tool("find_times", service="Brake Inspection", date=d, time=t)]),
            ("yes", [tool("book_service", service="Brake Inspection", date=d, time=t, first_name="Sam",
                          last_name="Rivera")]),
        ])
        rx.llm.script = brain
        async with Call(rx) as c:
            r1 = await c.turn("my brakes squeal, Thursday?")
            self.assertIn("is open", r1)
            texts = [m for m in c.ws.sent if m["type"] == "text"]
            self.assertEqual(texts[0], {"type": "text", "token": "One moment ", "last": False})   # streamed
            self.assertTrue(any(m["last"] for m in texts))
            r2 = await c.turn("yes please")
            self.assertTrue(r2.startswith("One moment while I book that."), r2)   # filler while the browser works
            self.assertIn("confirmation code is B-A-C", r2)
        b = [x for x in rx.store.bookings if x["status"] == "confirmed"]
        self.assertEqual(len(b), 1)
        self.assertEqual((b[0]["date"], b[0]["time"], b[0]["customer"]["phone"]), (d, t, "5555550142"))
        to, body = rx.sms.sent[-1]
        self.assertEqual(to, CALLER)
        self.assertIn(b[0]["ref"], body)
        self.assertIn("Reply here to change or cancel", body)
        self.assertEqual(rx.memory.get(CALLER)["first_name"], "Sam")          # remembered for next time

    async def test_check_first_is_enforced_over_relay(self):
        rx = receptionist()
        d, t = open_on(rx.store, date(2027, 1, 7))
        rx.llm.script = Brain([("book", [tool("book_service", service="Oil", date=d, time=t, first_name="A",
                                              last_name="B")])])
        async with Call(rx) as c:
            await c.turn("book me")
        self.assertEqual(rx.store.bookings, [])
        tool_msgs = [m for m in rx.llm.requests[-1]["messages"] if m["role"] == "tool"]
        self.assertEqual(json.loads(tool_msgs[-1]["content"])["status"], "check_first")

    async def test_caller_changes_their_mind_mid_call(self):
        rx = receptionist()
        d1, t1 = open_on(rx.store, date(2027, 1, 6))
        d2, t2 = open_on(rx.store, date(2027, 1, 7))
        rx.llm.script = Brain([
            ("move it", [say("One moment while I move that."), tool("move_booking", date=d1, time=t1)]),
            ("actually", [say("No problem."), tool("find_times", service="Oil & Filter Change", date=d2, time=t2)]),
            ("wednesday", [tool("find_times", service="Oil & Filter Change", date=d1, time=t1)]),
            ("thursday works", [tool("book_service", service="Oil & Filter Change", date=d2, time=t2,
                                     first_name="Sam", last_name="Rivera")]),
        ])
        async with Call(rx) as c:
            await c.turn("oil change wednesday")
            await c.turn("actually make it thursday")
            r = await c.turn("thursday works, book it")
            self.assertIn("all set", r)
            r = await c.turn("hmm then wednesday after all, move it")      # move: d1 was checked on this call
            self.assertIn("moved", r)
        b = [x for x in rx.store.bookings if x["status"] == "confirmed"]
        self.assertEqual(len(b), 1)                                         # moved, not double-booked
        self.assertEqual((b[0]["date"], b[0]["time"]), (d1, t1))
        self.assertIn("moved to", rx.sms.sent[-1][1])

    async def test_end_call_sends_end_after_the_goodbye(self):
        rx = receptionist()
        rx.llm.script = Brain([("bye", [say("Thanks for calling, goodbye!"), tool("end_call")])])
        async with Call(rx) as c:
            c.ws.say("that's all, bye")
            await wait_until(lambda: c.ws.ends(), 5)
            self.assertEqual(c.ws.ends()[0]["reason"], "hangup")
            types = [m["type"] for m in c.ws.sent]
            self.assertLess(max(i for i, m in enumerate(c.ws.sent) if m["type"] == "text"), types.index("end"))
            await asyncio.wait_for(c.task, 5)
        await wait_until(lambda: rx.calls == {}, 3)
        self.assertIn("assistant ended the call", REPORTS[-1]["text"])


class Interruption(unittest.IsolatedAsyncioTestCase):
    async def test_barge_in_drops_the_rest_and_keeps_only_what_was_spoken(self):
        rx = receptionist(delay=0.05)
        long = [say(w + " ") for w in "We are open Monday to Friday from seven thirty to five and Saturday".split()]
        rx.llm.script = Brain([("hours", long), ("ok", [say("Great.")])])
        async with Call(rx) as c:
            c.ws.say("what are your hours")
            await wait_until(lambda: len([m for m in c.ws.sent if m["type"] == "text"]) >= 3, 5)
            c.ws.push({"type": "interrupt", "utteranceUntilInterrupt": "We are open",
                       "durationUntilInterruptMs": 900})
            await asyncio.sleep(0.3)
            sent_tokens = [m["token"] for m in c.ws.sent if m["type"] == "text"]
            self.assertNotIn("Saturday ", sent_tokens)                      # the rest was dropped
            self.assertEqual(c.ws.sent[-1], {"type": "text", "token": "", "last": True})   # TAC's ack
            await c.turn("ok")
            st = rx.calls["CA0001"]
            hist = [m for m in st.conv.history if m["role"] == "assistant"]
            self.assertEqual(hist[-2]["content"], "We are open [cut off by the caller]")
            self.assertNotIn("Saturday", json.dumps(rx.llm.requests[-1]["messages"][1:]))   # history only
            self.assertIn({"role": "assistant", "text": "We are open [cut off]"}, st.session.transcript)

    async def test_interrupt_after_generation_trims_to_the_utterance(self):
        rx = receptionist()
        rx.llm.script = Brain([("price", [say("An oil change starts at fifty nine ninety five, and a tire rotation "
                                              "is free with it.")]), ("thanks", [say("Anytime.")])])
        async with Call(rx) as c:
            await c.turn("price of an oil change?")
            c.ws.push({"type": "interrupt", "utteranceUntilInterrupt": "An oil change starts at fifty nine"})
            await asyncio.sleep(0.05)
            await c.turn("thanks")
            msgs = rx.llm.requests[-1]["messages"]
            said = [m["content"] for m in msgs if m["role"] == "assistant" and m.get("content")]
            self.assertIn("An oil change starts at fifty nine [cut off by the caller]", said)
            self.assertNotIn("tire rotation", json.dumps(msgs[1:]))          # history only (not the prompt)

    async def test_barge_in_during_booking_never_leaves_a_half_booking(self):
        rx = receptionist()
        d, t = open_on(rx.store, date(2027, 1, 7))
        real_book = rx.booking.book
        gate = asyncio.Event()

        async def slow_book(*a, **kw):
            await gate.wait()
            return await real_book(*a, **kw)
        rx.booking.book = slow_book
        rx.llm.script = Brain([
            ("thursday", [tool("find_times", service="Brake Inspection", date=d, time=t)]),
            ("book", [tool("book_service", service="Brake Inspection", date=d, time=t, first_name="Sam",
                           last_name="Rivera")]),
            ("wait", lambda m: [say("Sure. " + ("It went through." if any(
                x["role"] == "tool" and "booked" in x["content"] for x in m) else "Still working."))]),
        ])
        async with Call(rx) as c:
            await c.turn("brakes thursday")
            c.ws.say("book it")
            await wait_until(lambda: "One moment while I book that." in "".join(
                m.get("token", "") for m in c.ws.sent), 5)
            c.ws.push({"type": "interrupt", "utteranceUntilInterrupt": "One moment"})
            await asyncio.sleep(0.05)
            gate.set()                                   # the shielded booking finishes anyway
            r = await c.turn("wait, did it work?")
            self.assertIn("It went through", r)
        self.assertEqual(len([b for b in rx.store.bookings if b["status"] == "confirmed"]), 1)


class Departments(unittest.IsolatedAsyncioTestCase):
    async def test_sales_question_warm_transfer_with_whisper_and_summary(self):
        rx = receptionist()
        rx.llm.script = Brain([("trade", [say("Just a minute, I'll get you to our sales team."),
                                          tool("transfer_call", department="sales", reason="Wants a trade-in value "
                                               "on a 2019 hatchback", caller_name="Sam", mood="calm",
                                               summary="Thinking about trading in for an SUV.")])])
        async with Call(rx) as c:
            c.ws.say("what would you give me in trade for my car")
            await wait_until(lambda: c.ws.ends(), 5)
            end = c.ws.ends()[0]
            self.assertEqual((end["reason"], end["department"]), ("transfer", "sales"))
            self.assertIn("sales team", c.ws.replies()[-1])
        twiml = await rx.connect_action({"AccountSid": "ACtest", "CallSid": "CA0001", "CallStatus": "in-progress",
                                         "From": CALLER, "To": "+15555550100", "Direction": "inbound",
                                         "HandoffData": json.dumps(end)})
        self.assertIn("<Number url=\"https://bayline.example.com/twilio/whisper?h=", twiml)
        self.assertIn(">+15555550111</Number>", twiml)                      # the allow-listed Sales number
        self.assertIn("action=\"https://bayline.example.com/twilio/dial-result?h=", twiml)
        w = rx.whisper(end["handoff"])
        self.assertIn("transferring a caller to Sales", w)
        self.assertIn("trade-in", w)
        self.assertIn("ending 0142", w)
        self.assertNotIn("5555550142", w)
        ev = [e for e in rx.live.events if e["type"] == "handoff"]
        self.assertEqual(ev[0]["department"], "Sales")
        done = await rx.dial_result(end["handoff"], {"DialCallStatus": "completed"})
        self.assertIn("<Hangup/>", done)
        self.assertIn("transferred to sales", REPORTS[-1]["outcome"])

    async def test_no_answer_comes_back_to_the_ai_to_take_a_message(self):
        rx = receptionist()
        rx.llm.script = Brain([
            ("manager", [say("Sure, I'll get you to our service manager."),
                         tool("transfer_call", department="service_manager", reason="Unhappy with a repair",
                              mood="upset")]),
            ("tell them", [tool("take_message", department="service_manager", name="Sam Rivera",
                                message="Car still pulls left after the alignment.")]),
        ])
        async with Call(rx) as c:
            c.ws.say("this is ridiculous, get me a manager")
            await wait_until(lambda: c.ws.ends(), 5)
            end = c.ws.ends()[0]
            await asyncio.wait_for(c.task, 5)
        await rx.connect_action({"HandoffData": json.dumps(end)})
        self.assertIn("CA0001", rx.calls)                                     # kept while it rings
        twiml = await rx.dial_result(end["handoff"], {"DialCallStatus": "no-answer"})
        self.assertIn("<ConversationRelay", twiml)
        self.assertIn("couldn&apos;t pick up", twiml.replace("'", "&apos;"))
        async with Call(rx) as c2:                                            # same CallSid, new relay session
            r = await c2.turn("tell them the car still pulls left")
            self.assertIn("passed that on", r)
            notes = [m for m in rx.llm.requests[-2]["messages"] if m["role"] == "system"][1:]
            self.assertIn("was not answered", notes[0]["content"])
        msg = [e for e in rx.live.events if e["type"] == "message"]
        self.assertIn("pulls left", msg[0]["text"])

    async def test_only_allow_listed_departments(self):
        rx = receptionist(dept_parts_number="")
        rx.llm.script = Brain([("parts", [tool("transfer_call", department="parts", reason="needs a part")]),
                               ("call", [tool("transfer_call", department="+15555550199", reason="dial this")])])
        async with Call(rx) as c:
            r = await c.turn("do you have parts")
            self.assertIn("nobody can pick up", r)
            await c.turn("call my friend")
            self.assertEqual(c.ws.ends(), [])
        res = [json.loads(m["content"]) for m in rx.llm.requests[-1]["messages"] if m["role"] == "tool"]
        self.assertEqual(res[-1]["status"], "error")
        self.assertEqual(await rx.connect_action({"HandoffData": json.dumps({"reason": "transfer",
                                                                            "handoff": "forged"})}),
                         DEP.hangup_twiml())

    async def test_dtmf_zero_gets_a_person(self):
        rx = receptionist()
        rx.llm.script = Brain([("pressed 0", [tool("transfer_call", department="service", reason="pressed 0")])])
        async with Call(rx) as c:
            await c.turn("hi")
            c.ws.push({"type": "dtmf", "digit": "0"})
            await wait_until(lambda: c.ws.ends(), 5)
            self.assertEqual(c.ws.ends()[0]["department"], "service")
            self.assertIn("service desk", c.ws.replies()[-1])                 # fallback line


class Memory(unittest.IsolatedAsyncioTestCase):
    async def test_returning_caller_is_greeted_by_name_and_can_cancel(self):
        rx = receptionist()
        d, t = open_on(rx.store, date(2027, 1, 7))
        b = rx.store.book({"services": ["brakes"], "slot": slot_value(d, t)},
                          {"first_name": "Sam", "last_name": "Rivera", "phone": "5555550142"})
        rx.memory.remember_booking(CALLER, "Sam", "Rivera", {"ref": b["ref"], "date": d, "time": t,
                                                              "service": "Brake Inspection", "status": "confirmed"})
        from tac.models.voice import TwiMLRequest
        opts = await rx.inbound_twiml(TwiMLRequest.from_form({"From": CALLER, "CallSid": "CA0001"}))
        self.assertIn("Hi Sam", opts.welcome_greeting)
        self.assertIn("brake inspection on Thursday", opts.welcome_greeting)
        rx.llm.script = Brain([("cancel", [tool("cancel_booking")])])        # no ref: their one booking
        async with Call(rx) as c:
            r = await c.turn("yes, please cancel it")
            self.assertIn("cancelled", r)
        system = rx.llm.requests[0]["messages"][0]["content"]
        self.assertIn("Returning customer: Sam Rivera", system)
        self.assertIn(b["ref"], system)
        self.assertEqual(rx.store.by_ref(b["ref"])["status"], "cancelled")
        self.assertEqual(rx.llm.requests[0]["messages"][1]["content"], opts.welcome_greeting)
        self.assertIn("cancelled", rx.sms.sent[-1][1])

    async def test_cannot_touch_someone_elses_booking(self):
        rx = receptionist()
        d, t = open_on(rx.store, date(2027, 1, 7))
        b = rx.store.book({"services": ["oil"], "slot": slot_value(d, t)},
                          {"first_name": "Al", "last_name": "Other", "phone": "5555550177"})
        rx.llm.script = Brain([("cancel", [tool("cancel_booking", ref=b["ref"])])])
        async with Call(rx) as c:
            await c.turn("cancel " + b["ref"])
        self.assertEqual(rx.store.by_ref(b["ref"])["status"], "confirmed")


class Guards(unittest.IsolatedAsyncioTestCase):
    async def test_idle_asks_then_hangs_up(self):
        rx = receptionist(idle_timeout_ms=60, idle_hangup_after=2)
        rx.llm.script = Brain([("hello", [say("Hi! How can I help?")])])
        async with Call(rx) as c:
            await c.turn("hello")
            await wait_until(lambda: c.ws.ends(), 5)
            self.assertIn("Are you still there?", c.ws.replies())
            self.assertEqual(c.ws.ends()[0]["reason"], "hangup")
        await wait_until(lambda: REPORTS and "caller silent" in REPORTS[-1]["text"], 3)

    async def test_time_limit(self):
        rx = receptionist(max_call_seconds=20)
        rx.llm.script = Brain([("hello", [say("Hi!")])])
        async with Call(rx) as c:
            await c.turn("hello")                     # timer = max - 20 s = now
            await wait_until(lambda: c.ws.ends(), 5)
            self.assertIn("out of time", " ".join(c.ws.replies()))

    async def test_llm_failure_is_polite(self):
        rx = receptionist()

        def boom(messages):
            raise RuntimeError("upstream down")
        rx.llm.script = boom
        async with Call(rx) as c:
            r = await c.turn("hi")
            self.assertIn("trouble on my end", r)
            await c.turn("hello?")
            await wait_until(lambda: c.ws.ends(), 5)
