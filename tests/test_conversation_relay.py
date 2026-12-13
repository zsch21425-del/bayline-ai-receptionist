"""ConversationRelay transport (Phase 2 stub): TwiML, message mapping, and the same session over it."""
import asyncio
import json
import unittest
import xml.etree.ElementTree as ET

from aiohttp.test_utils import AioHTTPTestCase

from agent.config import Config
from agent.server import State, make_app
from agent.session import CallSession
from agent.transports.conversation_relay import (ConversationRelayTransport, NotConfiguredEngine, Say, ToolCall,
                                                 handoff_twiml, twiml)
from agent.webhook import twilio_signature
from tests.helpers import NOW, StoreBooking, find_slot, make_store, wait_until


class FakeRelayWS:
    def __init__(self):
        self.sent, self.inbox, self.closed = [], asyncio.Queue(), False

    async def send_str(self, s):
        self.sent.append(json.loads(s))

    async def close(self):
        if not self.closed:
            self.closed = True
            await self.inbox.put(None)

    def push(self, m):
        self.inbox.put_nowait(json.dumps(m))

    def __aiter__(self):
        return self

    async def __anext__(self):
        x = await self.inbox.get()
        if x is None:
            raise StopAsyncIteration
        return x


class ScriptedEngine:
    """Stands in for the Phase 2 LLM: a fixed plan of tool calls and lines."""

    def __init__(self, store):
        self.store, self.setup, self.results = store, None, []

    async def start(self, setup):
        self.setup = setup

    async def user_turn(self, text):
        if "brake" in text:
            d, t = find_slot(self.store, "open", __import__("datetime").date(2027, 1, 6))
            self.want = {"date": d, "time": t}
            return [Say("One moment while I check the schedule."),
                    ToolCall("find_times", "c1", json.dumps({"service": "Brake Inspection", **self.want}))]
        if "yes" in text:
            return [ToolCall("book_service", "c2", json.dumps({"service": "Brake Inspection", **self.want,
                                                                "first_name": "Sam", "last_name": "Rivera",
                                                                "phone": "5555550142"}))]
        if "manager" in text:
            return [Say("Sure, I'll get a manager for you."), ToolCall("transfer_to_manager", "c3", '{"reason": "asked"}')]
        return [ToolCall("end_call", "c4", "{}")]

    async def tool_result(self, call_id, result):
        self.results.append((call_id, result))
        if result["status"] == "open":
            return [Say(f"{result['slot']['say']} is open. Want it?")]
        if result["status"] == "booked":
            return [Say(f"You're all set. Code {result['confirmation_code']}.")]
        return []


class TwiML(unittest.TestCase):
    def test_connect_conversation_relay(self):
        x = twiml("wss://example.com/twilio/relay", "Thanks for calling.", action_url="https://example.com/twilio/handoff")
        root = ET.fromstring(x)
        conn = root.find("Connect")
        self.assertEqual(conn.get("action"), "https://example.com/twilio/handoff")
        cr = conn.find("ConversationRelay")
        self.assertEqual(cr.get("url"), "wss://example.com/twilio/relay")
        self.assertEqual(cr.get("welcomeGreeting"), "Thanks for calling.")

    def test_greeting_is_escaped(self):
        root = ET.fromstring(twiml("wss://x", 'Say "hi" & <bye>'))
        self.assertEqual(root.find("Connect/ConversationRelay").get("welcomeGreeting"), 'Say "hi" & <bye>')

    def test_handoff(self):
        self.assertIn("<Number>+15005550006</Number>",
                      handoff_twiml(json.dumps({"reason": "transfer", "target": "tel:+15005550006"})))
        self.assertIn("<Hangup/>", handoff_twiml(json.dumps({"reason": "hangup"})))
        self.assertIn("<Hangup/>", handoff_twiml("not json"))
        self.assertIn("<Hangup/>", handoff_twiml(json.dumps({"reason": "transfer", "target": "javascript:x"})))


class RelaySession(unittest.IsolatedAsyncioTestCase):
    async def run_call(self, lines, transfer_target="tel:+15005550006"):
        store = make_store()
        ws, engine, reports = FakeRelayWS(), ScriptedEngine(store), []

        async def reporter(r):
            reports.append(r)

        cfg = Config(speech_seconds_per_word=0, transfer_target=transfer_target)
        sess = CallSession(cfg, StoreBooking(store), ConversationRelayTransport(ws, engine), call_id="relay",
                           now_fn=lambda: NOW, reporter=reporter)
        task = asyncio.create_task(sess.run())
        ws.push({"type": "setup", "callSid": "CA0001", "from": "+15005550006", "to": "+15005550007"})
        for line in lines:
            n = len(engine.results)
            ws.push({"type": "prompt", "voicePrompt": line, "last": True})
            if line != lines[-1]:
                await wait_until(lambda: len(engine.results) > n)
        await asyncio.wait_for(task, 5)
        return store, ws, engine, reports

    async def test_same_tools_book_over_relay(self):
        store, ws, engine, reports = await self.run_call(["my brakes squeal", "yes please", "no thanks, bye"])
        self.assertIn("find_times", {t["name"] for t in engine.setup.tools})
        self.assertEqual([r[1]["status"] for r in engine.results], ["open", "booked"])
        self.assertEqual(len(store.bookings), 1)
        texts = [m for m in ws.sent if m["type"] == "text"]
        self.assertTrue(any("You're all set" in m["token"] for m in texts))
        self.assertEqual(ws.sent[-1]["type"], "end")
        self.assertEqual(json.loads(ws.sent[-1]["handoffData"])["reason"], "hangup")
        self.assertTrue(reports[0]["booked"])
        self.assertIn("Transport: conversation_relay", reports[0]["text"])

    async def test_transfer_ends_relay_with_handoff(self):
        _, ws, _, reports = await self.run_call(["I want a manager"])
        end = ws.sent[-1]
        self.assertEqual(end["type"], "end")
        self.assertEqual(json.loads(end["handoffData"]), {"reason": "transfer", "target": "tel:+15005550006"})
        self.assertIn("transferred to a manager", reports[0]["text"])

    async def test_not_configured_engine_ends_the_call(self):
        ws, reports = FakeRelayWS(), []

        async def reporter(r):
            reports.append(r)

        sess = CallSession(Config(speech_seconds_per_word=0), StoreBooking(make_store()),
                           ConversationRelayTransport(ws, NotConfiguredEngine()), now_fn=lambda: NOW, reporter=reporter)
        await asyncio.wait_for(sess.run(), 5)
        self.assertEqual(ws.sent[-1]["type"], "end")
        self.assertEqual(len(reports), 1)


class TwilioRoutes(AioHTTPTestCase):
    async def get_application(self):
        self.cfg = Config(twilio_auth_token="test-token", public_base_url="https://rx.example.com")
        return make_app(State(self.cfg, booking=StoreBooking(make_store())))

    async def test_voice_webhook_requires_signature(self):
        params = {"CallSid": "CA0001", "From": "+15005550006"}
        r = await self.client.post("/twilio/voice", data=params)
        self.assertEqual(r.status, 403)
        sig = twilio_signature("test-token", "https://rx.example.com/twilio/voice", params)
        r = await self.client.post("/twilio/voice", data=params, headers={"X-Twilio-Signature": sig})
        self.assertEqual(r.status, 200)
        body = await r.text()
        self.assertIn('url="wss://rx.example.com/twilio/relay"', body)
        self.assertIn('action="https://rx.example.com/twilio/handoff"', body)

    async def test_handoff_dials(self):
        params = {"CallSid": "CA0001", "HandoffData": json.dumps({"reason": "transfer", "target": "tel:+15005550006"})}
        sig = twilio_signature("test-token", "https://rx.example.com/twilio/handoff", params)
        r = await self.client.post("/twilio/handoff", data=params, headers={"X-Twilio-Signature": sig})
        self.assertIn("<Dial><Number>+15005550006</Number></Dial>", await r.text())


if __name__ == "__main__":
    unittest.main()
