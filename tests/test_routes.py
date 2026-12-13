"""The FastAPI app (Agent Connect's TACFastAPIServer + our routes) over HTTP, with real Twilio signatures."""
import asyncio
import json
import time
import unittest
import xml.etree.ElementTree as ET

from fastapi.testclient import TestClient
from twilio.request_validator import RequestValidator

from agent.agent_connect import make_app
from agent.live import LiveBus, mask_text
from tests.helpers import CALLER, SHOP_NUMBER, Brain, find_slot, receptionist, say, tool

TOKEN = "test-token"
BASE = "http://testserver"


def signed(path: str, params: dict, token: str = TOKEN) -> dict:
    return {"X-Twilio-Signature": RequestValidator(token).compute_signature(BASE + path, params)}


def voice_form(call_sid="CA0101", frm=CALLER):
    return {"CallSid": call_sid, "From": frm, "To": SHOP_NUMBER, "AccountSid": "ACtest", "Direction": "inbound",
            "CallStatus": "ringing"}


class Routes(unittest.TestCase):
    def setUp(self):
        self.rx = receptionist(admin_token="admin-secret-test")
        self.server, self.app = make_app(self.rx)
        self.c = TestClient(self.app)

    def post(self, path, params, headers=None):
        return self.c.post(path, data=params, headers=headers if headers is not None else signed(path, params))

    def test_health(self):
        self.assertEqual(self.c.get("/health").text, "ok")

    def test_every_twilio_route_needs_a_valid_signature(self):
        for path in ("/twilio/voice", "/twilio/handoff", "/twilio/whisper", "/twilio/dial-result", "/twilio/sms",
                     "/conversation-relay-callback"):
            p = voice_form()
            self.assertEqual(self.post(path, p, headers={}).status_code, 403, path)
            self.assertEqual(self.post(path, p, headers=signed(path, p, "wrong-token")).status_code, 403, path)

    def test_voice_returns_agent_connect_conversation_relay_twiml(self):
        r = self.post("/twilio/voice", voice_form())
        self.assertEqual(r.status_code, 200)
        root = ET.fromstring(r.text)
        conn = root.find("Connect")
        self.assertEqual(conn.get("action"), "https://bayline.example.com/twilio/handoff")
        cr = conn.find("ConversationRelay")
        self.assertEqual(cr.get("url"), "wss://bayline.example.com/ws")
        self.assertIn("AI assistant", cr.get("welcomeGreeting"))
        self.assertEqual(cr.get("interruptible"), "speech")
        self.assertEqual(cr.get("welcomeGreetingInterruptible"), "any")
        self.assertEqual(cr.get("ignoreBackchannel"), "true")
        self.assertEqual(cr.get("dtmfDetection"), "true")
        self.assertIn("Bayline", cr.get("hints"))
        self.assertEqual(self.rx.live.events[0]["type"], "call_start")
        self.assertEqual(self.rx.live.events[0]["caller"], "(•••) •••-0142")      # masked on the live screen

    def test_voice_options_from_env(self):
        rx = receptionist(cr_tts_provider="ElevenLabs", cr_voice="test-voice-id", cr_transcription_provider="Deepgram")
        _, app = make_app(rx)
        r = TestClient(app).post("/twilio/voice", data=voice_form(), headers=signed("/twilio/voice", voice_form()))
        cr = ET.fromstring(r.text).find("Connect/ConversationRelay")
        self.assertEqual((cr.get("ttsProvider"), cr.get("voice"), cr.get("transcriptionProvider")),
                         ("ElevenLabs", "test-voice-id", "Deepgram"))

    def test_rate_limit_and_blocklist(self):
        for i in range(4):
            self.assertIn("<ConversationRelay", self.post("/twilio/voice", voice_form(f"CA02{i}")).text)
            self.rx.guard.call_ended("")
        r = self.post("/twilio/voice", voice_form("CA0299"))
        self.assertIn("<Hangup/>", r.text)
        self.assertNotIn("ConversationRelay", r.text)
        rx = receptionist(blocked_numbers="+15555550142")
        _, app = make_app(rx)
        r = TestClient(app).post("/twilio/voice", data=voice_form(), headers=signed("/twilio/voice", voice_form()))
        self.assertIn("<Hangup/>", r.text)

    def test_whisper_and_dial_result_routes(self):
        h = self.rx.handoffs.create(department="sales", number="+15555550111", caller=CALLER, caller_name="Sam",
                                    reason="Trade-in question", mood="calm", done=[], note="", call_sid="CA9")
        r = self.post(f"/twilio/whisper?h={h.id}", {"CallSid": "CA9b"})
        self.assertIn("<Say>", r.text)
        self.assertIn("Trade-in question", r.text)
        r = self.post(f"/twilio/dial-result?h={h.id}", {"CallSid": "CA9", "DialCallStatus": "completed"})
        self.assertIn("<Hangup/>", r.text)
        r = self.post("/twilio/handoff", {"CallSid": "CA9", "AccountSid": "ACtest", "CallStatus": "in-progress",
                                          "From": CALLER, "To": SHOP_NUMBER, "Direction": "inbound",
                                          "HandoffData": json.dumps({"reason": "transfer", "handoff": h.id})})
        self.assertIn("<Dial", r.text)
        self.assertIn("+15555550111", r.text)

    def test_inbound_text_is_answered_by_the_same_agent(self):
        d, t = find_slot(self.rx.store, "open", __import__("datetime").date(2027, 1, 8))
        self.rx.llm.script = Brain([("friday", [tool("find_times", service="Oil & Filter Change", date=d, time=t)])])
        p = {"From": CALLER, "To": SHOP_NUMBER, "Body": "Do you have Friday for an oil change?", "MessageSid": "SM1"}
        r = self.post("/twilio/sms", p)
        self.assertEqual(r.status_code, 200)
        self.assertIn("<Response", r.text)
        deadline = time.time() + 5
        while not self.rx.sms.sent and time.time() < deadline:
            time.sleep(0.02)
        to, body = self.rx.sms.sent[-1]
        self.assertEqual(to, CALLER)
        self.assertIn("is open", body)
        self.assertEqual(self.rx.llm.requests[-1]["tools"],
                         ["find_times", "book_service", "move_booking", "cancel_booking", "take_message"])
        self.assertIn("TEXT MESSAGES", self.rx.llm.requests[-1]["messages"][0]["content"])

    def test_sms_disabled_or_stop_does_nothing(self):
        rx = receptionist(sms_enabled=False)
        _, app = make_app(rx)
        p = {"From": CALLER, "Body": "move it", "To": SHOP_NUMBER}
        TestClient(app).post("/twilio/sms", data=p, headers=signed("/twilio/sms", p))
        p2 = {"From": CALLER, "Body": "STOP", "To": SHOP_NUMBER}
        self.post("/twilio/sms", p2)
        time.sleep(0.1)
        self.assertEqual(rx.sms.sent, [])
        self.assertEqual(self.rx.sms.sent, [])

    def test_callback_needs_admin_token_and_a_known_customer(self):
        self.assertEqual(self.c.post("/api/callback", json={"ref": "BAC-12345"}).status_code, 403)
        hdr = {"Authorization": "Bearer admin-secret-test"}
        self.assertEqual(self.c.post("/api/callback", json={"ref": "BAC-12345"}, headers=hdr).json()["status"],
                         "not_found")
        self.rx.memory.remember_booking(CALLER, "Sam", "Rivera", {"ref": "BAC-12345", "date": "2027-01-07",
                                                                   "time": "10:30 AM", "service": "Brake Inspection",
                                                                   "status": "confirmed"})
        r = self.c.post("/api/callback", json={"ref": "BAC-12345"}, headers=hdr).json()
        self.assertEqual(r["status"], "calling")
        created = self.rx.vc._twilio_client.created_calls[-1]
        self.assertEqual((created["to"], created["from_"]), (CALLER, SHOP_NUMBER))
        self.assertIn("<ConversationRelay", created["twiml"])
        self.assertIn("calling about your brake inspection on Thursday", created["twiml"])
        self.c.post("/api/callback", json={"ref": "BAC-12345"}, headers=hdr)
        r3 = self.c.post("/api/callback", json={"ref": "BAC-12345"}, headers=hdr).json()
        self.assertIn(r3["status"], ("rate_limited", "busy"))                    # 2 per number per day
        page = self.c.get("/admin?k=admin-secret-test").text
        self.assertIn("BAC-12345", page)
        self.assertIn("(•••) •••-0142", page)
        self.assertNotIn("5555550142", page)

    def test_live_page_and_token(self):
        r = self.c.get("/live")
        self.assertEqual(r.status_code, 200)
        self.assertIn("EventSource", r.text)
        self.assertIn("Bayline Auto Care", r.text)
        rx = receptionist(live_token="judge-view")
        _, app = make_app(rx)
        c = TestClient(app)
        self.assertEqual(c.get("/live").status_code, 403)
        self.assertEqual(c.get("/live/events").status_code, 403)
        self.assertIn('"?k=judge-view"', c.get("/live?k=judge-view").text)
        self.assertEqual(TestClient(make_app(receptionist(live_enabled=False))[1]).get("/live").status_code, 404)

    def test_signed_websocket_runs_a_turn(self):
        self.rx.llm.script = Brain([("hello", [say("Hi there!")])])
        url = "ws://testserver/ws"
        sig = RequestValidator(TOKEN).compute_signature(url, {})
        with self.c.websocket_connect("/ws", headers={"x-twilio-signature": sig}) as ws:
            ws.send_json({"type": "setup", "callSid": "CA0303", "from": CALLER, "to": SHOP_NUMBER,
                          "direction": "inbound"})
            ws.send_json({"type": "prompt", "voicePrompt": "hello", "last": True})
            got = [ws.receive_json(), ws.receive_json()]
        self.assertEqual(got[0], {"type": "text", "token": "Hi there!", "last": False})
        self.assertEqual(got[1], {"type": "text", "token": "", "last": True})

    def test_unsigned_websocket_is_refused(self):
        from starlette.websockets import WebSocketDisconnect
        with self.assertRaises(WebSocketDisconnect):
            with self.c.websocket_connect("/ws") as ws:
                ws.receive_json()


class LiveStream(unittest.IsolatedAsyncioTestCase):
    async def test_sse_replays_the_current_call_then_streams(self):
        bus = LiveBus()
        bus.publish("line", role="assistant", text="old call")
        bus.publish("call_start", caller=CALLER, direction="inbound")
        bus.publish("line", role="caller", text="call me at 555 555 0142 or sam@example.com")
        gen = bus.stream(heartbeat=0.05)
        first = json.loads((await gen.__anext__()).split("data: ", 1)[1])
        self.assertEqual(first["type"], "call_start")                       # replay starts at the current call
        second = json.loads((await gen.__anext__()).split("data: ", 1)[1])
        self.assertEqual(second["text"], "call me at •••-0142 or •••@•••")
        bus.publish("step", text="Opened the booking page", image=b"\xff\xd8jpeg")
        live = json.loads((await gen.__anext__()).split("data: ", 1)[1])
        self.assertTrue(live["img"].startswith("/live/shot/"))
        self.assertEqual(await gen.__anext__(), ": keep-alive\n\n")
        await gen.aclose()
        self.assertEqual(bus.subs, set())

    def test_mask_text(self):
        self.assertEqual(mask_text("+1 (555) 555-0142"), "•••-0142")
        self.assertEqual(mask_text("5-5-5-5-5-5-0-1-4-2"), "•••-0142")
        self.assertEqual(mask_text("code B-A-C, 1-2-3-4-5 at 10:30 on 2027-01-07"),
                         "code B-A-C, 1-2-3-4-5 at 10:30 on 2027-01-07")


if __name__ == "__main__":
    unittest.main()
