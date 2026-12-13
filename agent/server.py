"""The receptionist web service.

  GET  /health          -> ok
  POST /xai/webhook     signed `realtime.call.incoming` from xAI (grok_sip transport): verify, join call
  POST /twilio/voice    Twilio voice webhook -> ConversationRelay TwiML (Phase 2; needs TWILIO_AUTH_TOKEN)
  GET  /twilio/relay    ConversationRelay websocket (Phase 2; needs a TurnEngine)
  POST /twilio/handoff  <Connect action> after the relay ends: <Dial> a manager or <Hangup/>

Run:  python -m agent.server     (reads .env-style settings from the environment; see .env.example)
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time

from aiohttp import web

from .config import Config
from .report import make_reporter
from .session import CallSession
from .transports import conversation_relay as CR
from .transports.grok_sip import GrokSipTransport, XaiRest
from .webhook import SignatureError, caller_id_from_sip_headers, verify_twilio, verify_xai_webhook

log = logging.getLogger("agent.server")


class State:
    def __init__(self, cfg: Config, booking=None, rest=None, connect=None, engine_factory=None, reporter=None):
        self.cfg = cfg
        self.booking = booking            # BookingDriver (or a fake in tests)
        self.rest = rest                  # XaiRest (or a fake)
        self.connect = connect            # websocket connect (or a fake)
        self.engine_factory = engine_factory or (lambda: CR.NotConfiguredEngine())
        self.reporter = reporter or make_reporter(cfg)
        self.active: dict[str, asyncio.Task] = {}
        self.seen: dict[str, float] = {}
        self.http = None


STATE = web.AppKey("state", State)


def _busy(st: State) -> bool:
    st.active = {k: t for k, t in st.active.items() if not t.done()}
    return len(st.active) >= st.cfg.max_concurrent_calls


async def health(_req):
    return web.Response(text="ok")


async def xai_webhook(req: web.Request):
    st: State = req.app[STATE]
    body = await req.read()
    try:
        verify_xai_webhook(st.cfg.xai_webhook_secret, req.headers, body, tolerance=st.cfg.webhook_tolerance_seconds)
    except SignatureError as e:
        log.warning("webhook rejected: %s", e)
        return web.Response(status=401, text="invalid signature")
    now = time.time()
    st.seen = {k: v for k, v in st.seen.items() if now - v < 3600}
    msg_id = req.headers["webhook-id"]
    if msg_id in st.seen:
        return web.Response(text="duplicate")
    st.seen[msg_id] = now
    try:
        event = json.loads(body)
    except ValueError:
        return web.Response(status=400, text="bad json")
    if event.get("type") != "realtime.call.incoming":
        return web.Response(text="ignored")
    data = event.get("data") or {}
    call_id = str(data.get("call_id") or "")
    if not re.fullmatch(r"[A-Za-z0-9_\-]{8,80}", call_id):
        return web.Response(status=400, text="bad call_id")
    if not st.cfg.xai_api_key:
        return web.Response(status=503, text="not configured")
    if _busy(st):
        log.warning("call %s declined: at the concurrency cap", call_id)
        asyncio.create_task(st.rest.hangup(call_id))
        return web.Response(text="busy")
    caller = caller_id_from_sip_headers(data.get("sip_headers"))
    transport = GrokSipTransport(call_id, st.cfg.xai_api_key, st.rest, connect=st.connect)
    sess = CallSession(st.cfg, st.booking, transport, caller_id=caller, call_id=call_id, reporter=st.reporter)
    st.active[call_id] = asyncio.create_task(sess.run())
    log.info("call %s incoming (caller id %s)", call_id, "present" if caller else "missing")
    return web.Response(text="ok")


def _public_url(st: State, req: web.Request) -> str:
    base = st.cfg.public_base_url.rstrip("/")
    return (base + req.path_qs) if base else str(req.url)


async def twilio_voice(req: web.Request):
    st: State = req.app[STATE]
    params = dict(await req.post())
    if not verify_twilio(st.cfg.twilio_auth_token, _public_url(st, req), params, req.headers.get("X-Twilio-Signature")):
        return web.Response(status=403, text="invalid signature")
    base = st.cfg.public_base_url.rstrip("/")
    ws_url = re.sub(r"^http", "ws", base) + "/twilio/relay"
    return web.Response(text=CR.twiml(ws_url, st.cfg.greeting, action_url=base + "/twilio/handoff"),
                        content_type="text/xml")


async def twilio_handoff(req: web.Request):
    st: State = req.app[STATE]
    params = dict(await req.post())
    if not verify_twilio(st.cfg.twilio_auth_token, _public_url(st, req), params, req.headers.get("X-Twilio-Signature")):
        return web.Response(status=403, text="invalid signature")
    return web.Response(text=CR.handoff_twiml(params.get("HandoffData", "")), content_type="text/xml")


async def twilio_relay(req: web.Request):
    st: State = req.app[STATE]
    ws = web.WebSocketResponse()
    await ws.prepare(req)
    if _busy(st):
        await ws.send_str(json.dumps({"type": "end", "handoffData": json.dumps({"reason": "busy"})}))
        await ws.close()
        return ws
    transport = CR.ConversationRelayTransport(ws, st.engine_factory())
    sess = CallSession(st.cfg, st.booking, transport, call_id="relay", reporter=st.reporter)
    task = asyncio.create_task(sess.run())
    st.active[f"relay-{id(task)}"] = task
    try:
        await task
    except NotImplementedError:
        pass
    return ws


def make_app(state: State) -> web.Application:
    app = web.Application(client_max_size=256 * 1024)
    app[STATE] = state
    app.router.add_get("/health", health)
    app.router.add_post("/xai/webhook", xai_webhook)
    app.router.add_post("/twilio/voice", twilio_voice)
    app.router.add_post("/twilio/handoff", twilio_handoff)
    app.router.add_get("/twilio/relay", twilio_relay)
    return app


def main():
    import aiohttp

    from booking.driver import BookingDriver

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    cfg = Config.from_env()
    driver = BookingDriver(cfg.scheduler_url, screenshots_dir=cfg.booking_screenshots_dir or None)
    state = State(cfg, booking=driver)

    async def startup(app):
        state.http = aiohttp.ClientSession()
        state.rest = XaiRest(state.http, cfg.xai_api_key)
        await driver.start()
        log.info("receptionist up: transport=%s scheduler=%s webhook secret %s", cfg.transport, cfg.scheduler_url,
                 "set" if cfg.xai_webhook_secret else "MISSING")

    async def cleanup(app):
        await driver.close()
        await state.http.close()

    app = make_app(state)
    app.on_startup.append(startup)
    app.on_cleanup.append(cleanup)
    web.run_app(app, host=cfg.host, port=cfg.port, access_log=None)


if __name__ == "__main__":
    main()
