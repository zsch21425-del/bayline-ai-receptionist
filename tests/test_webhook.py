"""Webhook signature verification (good / bad / stale) and the /xai/webhook endpoint."""
import base64
import json
import time
import unittest

from aiohttp.test_utils import AioHTTPTestCase

from agent.config import Config
from agent.server import State, make_app
from agent.webhook import (SignatureError, caller_id_from_sip_headers, sign_xai_webhook, twilio_signature,
                           verify_twilio, verify_xai_webhook)
from tests.helpers import FakeRest, FakeWS, StoreBooking, fake_connect, make_store

SECRET = "whsec_" + base64.b64encode(b"test-only-signing-key-0123456789").decode()
OTHER = "whsec_" + base64.b64encode(b"some-other-signing-key-987654321").decode()


def signed(body: bytes, secret=SECRET, ts=None, msg_id="msg_test_0001"):
    ts = int(time.time()) if ts is None else ts
    return {"webhook-id": msg_id, "webhook-timestamp": str(ts),
            "webhook-signature": sign_xai_webhook(secret, msg_id, ts, body)}


class XaiSignature(unittest.TestCase):
    BODY = b'{"type":"realtime.call.incoming","data":{"call_id":"call_abc12345"}}'

    def test_good(self):
        verify_xai_webhook(SECRET, signed(self.BODY), self.BODY)

    def test_good_among_several_signatures(self):
        h = signed(self.BODY)
        h["webhook-signature"] = sign_xai_webhook(OTHER, h["webhook-id"], h["webhook-timestamp"], self.BODY) + " " + h["webhook-signature"]
        verify_xai_webhook(SECRET, h, self.BODY)

    def test_bad_signature_wrong_secret(self):
        with self.assertRaisesRegex(SignatureError, "mismatch"):
            verify_xai_webhook(SECRET, signed(self.BODY, OTHER), self.BODY)

    def test_bad_tampered_body(self):
        with self.assertRaisesRegex(SignatureError, "mismatch"):
            verify_xai_webhook(SECRET, signed(self.BODY), self.BODY.replace(b"abc", b"xyz"))

    def test_stale_and_future_timestamps(self):
        for ts in (int(time.time()) - 301, int(time.time()) + 301):
            with self.assertRaisesRegex(SignatureError, "tolerance"):
                verify_xai_webhook(SECRET, signed(self.BODY, ts=ts), self.BODY)
        verify_xai_webhook(SECRET, signed(self.BODY, ts=int(time.time()) - 299), self.BODY)

    def test_missing_headers_bad_timestamp_no_secret(self):
        with self.assertRaisesRegex(SignatureError, "missing"):
            verify_xai_webhook(SECRET, {}, self.BODY)
        h = signed(self.BODY)
        h["webhook-timestamp"] = "soon"
        with self.assertRaisesRegex(SignatureError, "bad timestamp"):
            verify_xai_webhook(SECRET, h, self.BODY)
        with self.assertRaisesRegex(SignatureError, "no signing secret"):
            verify_xai_webhook("", signed(self.BODY), self.BODY)

    def test_signature_version_must_be_v1(self):
        h = signed(self.BODY)
        h["webhook-signature"] = h["webhook-signature"].replace("v1,", "v2,")
        with self.assertRaises(SignatureError):
            verify_xai_webhook(SECRET, h, self.BODY)


class TwilioSignature(unittest.TestCase):
    def test_good_and_bad(self):
        url, params = "https://example.com/twilio/voice", {"CallSid": "CA123", "From": "+15005550006"}
        sig = twilio_signature("test-token", url, params)
        self.assertTrue(verify_twilio("test-token", url, params, sig))
        self.assertFalse(verify_twilio("test-token", url, {**params, "From": "+15005550007"}, sig))
        self.assertFalse(verify_twilio("other-token", url, params, sig))
        self.assertFalse(verify_twilio("", url, params, sig))
        self.assertFalse(verify_twilio("test-token", url, params, None))

    def test_known_vector(self):
        # Computed independently: base64(HMAC-SHA1(token, url + "a1" + "b2"))
        import hashlib
        import hmac
        want = base64.b64encode(hmac.new(b"tok", b"https://example.com/xa1b2", hashlib.sha1).digest()).decode()
        self.assertEqual(twilio_signature("tok", "https://example.com/x", {"b": "2", "a": "1"}), want)


class CallerId(unittest.TestCase):
    def test_from_header(self):
        self.assertEqual(caller_id_from_sip_headers([{"name": "From", "value": "<sip:+15005550006@sip.example.com>;tag=1"}]),
                         "+15005550006")
        self.assertEqual(caller_id_from_sip_headers([{"name": "from", "value": "sip:5005550006@x"}]), "+15005550006")
        self.assertIsNone(caller_id_from_sip_headers([{"name": "From", "value": "sip:anonymous@x"}]))
        self.assertIsNone(caller_id_from_sip_headers([]))


class WebhookEndpoint(AioHTTPTestCase):
    async def get_application(self):
        self.ws, self.rest = FakeWS(), FakeRest()
        self.rest.ws = self.ws
        self.reports = []

        async def reporter(r):
            self.reports.append(r)

        cfg = Config(xai_api_key="test-key", xai_webhook_secret=SECRET, speech_seconds_per_word=0)
        self.state = State(cfg, booking=StoreBooking(make_store()), rest=self.rest, connect=fake_connect(self.ws),
                           reporter=reporter)
        return make_app(self.state)

    def body(self, call_id="call_abc12345"):
        return json.dumps({"type": "realtime.call.incoming", "data": {
            "call_id": call_id, "sip_headers": [{"name": "From", "value": "<sip:+15005550006@example.com>"}]}}).encode()

    async def test_health(self):
        r = await self.client.get("/health")
        self.assertEqual((r.status, await r.text()), (200, "ok"))

    async def test_bad_signature_is_rejected_and_no_call_joins(self):
        b = self.body()
        r = await self.client.post("/xai/webhook", data=b, headers=signed(b, OTHER))
        self.assertEqual(r.status, 401)
        self.assertEqual(self.ws.sent, [])
        self.assertEqual(self.state.active, {})

    async def test_stale_is_rejected(self):
        b = self.body()
        r = await self.client.post("/xai/webhook", data=b, headers=signed(b, ts=int(time.time()) - 3600))
        self.assertEqual(r.status, 401)

    async def test_good_joins_the_call_once(self):
        b = self.body()
        h = signed(b)
        r = await self.client.post("/xai/webhook", data=b, headers=h)
        self.assertEqual((r.status, await r.text()), (200, "ok"))
        r2 = await self.client.post("/xai/webhook", data=b, headers=h)
        self.assertEqual(await r2.text(), "duplicate")
        task = self.state.active["call_abc12345"]
        for _ in range(100):
            if self.ws.of_type("session.update"):
                break
            await __import__("asyncio").sleep(0.01)
        self.assertIn("call_id=call_abc12345", self.ws.url)
        self.assertEqual(self.ws.headers, {"Authorization": "Bearer test-key"})
        upd = self.ws.of_type("session.update")[0]["session"]
        self.assertIn("5-0-0-5-5-5-0-0-0-6", upd["instructions"])          # caller ID line
        self.assertEqual({t["name"] for t in upd["tools"]}, {"find_times", "book_service", "transfer_to_manager", "end_call"})
        await self.ws.close()
        await task
        self.assertEqual(len(self.reports), 1)

    async def test_bad_call_id_and_other_events(self):
        b = self.body("x")
        r = await self.client.post("/xai/webhook", data=b, headers=signed(b, msg_id="m2"))
        self.assertEqual(r.status, 400)
        b = json.dumps({"type": "something.else"}).encode()
        r = await self.client.post("/xai/webhook", data=b, headers=signed(b, msg_id="m3"))
        self.assertEqual(await r.text(), "ignored")

    async def test_concurrency_cap_declines(self):
        self.state.cfg.max_concurrent_calls = 0
        b = self.body("call_cap_000001")
        r = await self.client.post("/xai/webhook", data=b, headers=signed(b, msg_id="m4"))
        self.assertEqual(await r.text(), "busy")
        await __import__("asyncio").sleep(0.05)
        self.assertEqual(self.rest.hangups, ["call_cap_000001"])


if __name__ == "__main__":
    unittest.main()
