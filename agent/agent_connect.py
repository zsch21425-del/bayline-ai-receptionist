"""The receptionist on Twilio Agent Connect (`twilio-agent-connect`, import `tac`) in ConversationRelay mode.

Twilio does speech-to-text, text-to-speech and turn-taking; Agent Connect runs the ConversationRelay
websocket, the session lifecycle and interrupt handling; our LLM does the thinking and calls the tools.

Routes (FastAPI, served by tac.server.TACFastAPIServer):
  POST /twilio/voice          number's voice webhook: anti-abuse check, then Agent Connect's TwiML
                              (<Connect action=/twilio/handoff><ConversationRelay url=wss://.../ws ...>)
  WS   /ws                    ConversationRelay websocket (Agent Connect's VoiceChannel)
  POST /twilio/handoff        <Connect action>: after the relay ends -> <Dial> a department (warm) or <Hangup/>
  POST /twilio/whisper        what the person answering hears before the caller is connected
  POST /twilio/dial-result    <Dial action>: answered -> done; no answer -> back to the AI to take a message
  POST /twilio/sms            Twilio Messaging webhook: a text reply ("can I move it to Friday?")
  POST /api/callback          outbound "confirm your appointment" call via Agent Connect (ADMIN_TOKEN)
  GET  /admin                 a small page to trigger a callback (ADMIN_TOKEN)
  GET  /live, /live/events    the "watch it book" screen (agent/live.py)
  GET  /health
Every Twilio-facing route checks X-Twilio-Signature (Agent Connect's own dependency).
"""
from __future__ import annotations

import os

os.environ.setdefault("TAC_ANALYTICS_DISABLED", "true")   # no SDK usage telemetry unless you opt in

import asyncio  # noqa: E402
import json  # noqa: E402
import logging  # noqa: E402
import secrets  # noqa: E402
import time  # noqa: E402
from dataclasses import dataclass, field  # noqa: E402
from pathlib import Path  # noqa: E402

from fastapi import Request  # noqa: E402  (module level: FastAPI resolves route annotations here)
from tac import TAC, TACConfig  # noqa: E402
from tac.channels.voice import (ConversationRelayProviderConfig, DtmfEvent, TwiMLRequest,  # noqa: E402
                                VoiceChannel, VoiceTwiMLOptionsConversationRelay)
from tac.models.handoff import PendingHandoffData  # noqa: E402
from tac.models.outbound import InitiateVoiceConversationOptions  # noqa: E402
from tac.models.session import ConversationSession  # noqa: E402
from tac.models.voice import InterruptMessage  # noqa: E402

from . import dates as D  # noqa: E402
from . import departments as DEP  # noqa: E402
from . import tools as T  # noqa: E402
from .config import Config  # noqa: E402
from .conversation import Conversation  # noqa: E402
from .guard import BUSY_LINE, Guard  # noqa: E402
from .live import LiveBus  # noqa: E402
from .memory import CustomerMemory, phone_key  # noqa: E402
from .session import CallSession, caller_line, shop_now  # noqa: E402
from .sms import SMS_PROMPT_SUFFIX, NullSms, confirmation_text  # noqa: E402
from .transports.base import Event, Transport  # noqa: E402

log = logging.getLogger("agent.agent_connect")
PROMPT = (Path(__file__).resolve().parent / "prompt_relay.md").read_text()
HINTS = "Bayline,Bayline Auto Care,brake inspection,oil change,check engine,alignment,A/C,BAC,sales,parts,manager"
STILL_THERE = "Are you still there?"
SMS_THREAD_SECONDS = 1800


def build_instructions(cfg: Config, caller: str | None, memory_block: str, now, extra: str = "") -> str:
    return (PROMPT.replace("{{SHOP_NAME}}", cfg.shop_name)
            .replace("{{TODAY_BLOCK}}", D.today_block(now.date()))
            .replace("{{MEMORY_BLOCK}}", memory_block)
            .replace("{{CALLER_LINE}}", caller_line(caller)) + extra)


class RelayTransport(Transport):
    """What CallSession needs (say / hangup / transfer), done through Agent Connect's VoiceChannel.

    Hang-up and transfer set `ConversationSession.pending_handoff_data` (a ConversationRelay `end`
    message with handoffData); Agent Connect sends it right after the reply in flight is delivered,
    so the caller hears the goodbye / "just a minute" line first. Twilio then calls <Connect action>.
    """
    name = "agent_connect"
    plays_out = True

    def __init__(self, rx: "Receptionist", call_sid: str):
        self.rx, self.call_sid = rx, call_sid
        self.session: ConversationSession | None = None
        self.conv: Conversation | None = None
        self.transferring: DEP.Handoff | None = None
        self.ended = False

    async def start(self, setup):            # Agent Connect owns the session; nothing to open
        return None

    async def events(self):                  # events arrive through TAC callbacks instead
        if False:
            yield

    async def send_tool_result(self, call_id, result):
        return None

    async def say(self, text: str) -> None:
        if self.session is None or self.ended:
            return
        if self.conv is not None:
            self.conv.add_spoken(text)
        await self.rx.vc.send_response(self.session.conversation_id, text)

    def _set_end(self, data: dict):
        if self.session is not None:
            self.session.pending_handoff_data = PendingHandoffData(handoff_data=json.dumps(data))

    async def _flush(self):
        """Send a pending `end` now (no reply in flight to carry it)."""
        s = self.session
        if s is None or s.pending_handoff_data is None:
            return
        ws = self.rx.vc.get_websocket(s.conversation_id)
        if ws is not None:
            try:
                await ws.send_text(s.pending_handoff_data.model_dump_json(by_alias=True))
            except Exception:  # noqa: BLE001
                pass
        s.pending_handoff_data = None

    async def hangup(self, reason: str) -> None:
        self.ended = True
        self._set_end({"reason": "hangup", "detail": reason[:60]})
        if self.conv is None or not self.conv.replying:
            await self._flush()

    async def transfer(self, target: str, context: dict | None = None) -> tuple[bool, str]:
        h = (context or {}).get("handoff")
        if h is None or self.session is None:
            return False, "no handoff record"
        self.transferring = h
        self._set_end({"reason": "transfer", "handoff": h.id, "department": h.department})
        if self.conv is None or not self.conv.replying:
            await self._flush()
        return True, "warm transfer pending"


class TextTransport(Transport):
    """Text messages: nothing to hang up or transfer."""
    name = "sms"
    plays_out = True

    async def start(self, setup):
        return None

    async def events(self):
        if False:
            yield

    async def send_tool_result(self, call_id, result):
        return None

    async def say(self, text):
        return None

    async def hangup(self, reason):
        return None

    async def transfer(self, target, context=None):
        return False, "can't transfer a text"


@dataclass
class CallState:
    call_sid: str
    caller: str
    direction: str
    session: CallSession
    transport: RelayTransport
    conv: Conversation
    idle: asyncio.Task | None = None
    awaiting_dial: bool = False
    finished: bool = False


@dataclass
class SmsThread:
    session: CallSession
    conv: Conversation
    last: float = field(default_factory=time.time)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class Receptionist:
    def __init__(self, cfg: Config, booking, llm, *, live: LiveBus | None = None, memory: CustomerMemory | None = None,
                 sms=None, guard: Guard | None = None, reporter=None, now_fn=None, twilio_client=None):
        self.cfg, self.booking, self.llm = cfg, booking, llm
        self.live = live or LiveBus()
        self.memory = memory or CustomerMemory(cfg.memory_dir or None)
        self.sms = sms or NullSms()
        self.guard = guard or Guard(cfg)
        self.reporter = reporter
        self.now_fn = now_fn or (lambda: shop_now(cfg))
        self.handoffs = DEP.HandoffStore()
        self.calls: dict[str, CallState] = {}
        self.greetings: dict[str, str] = {}
        self.outbound: dict[str, dict] = {}
        self.sms_threads: dict[str, SmsThread] = {}
        self.tasks: set[asyncio.Task] = set()
        self.tac, self.vc = self._build_tac()
        if twilio_client is not None:
            self.vc._twilio_client = twilio_client
        if hasattr(booking, "on_step"):
            booking.on_step = self._on_step

    # ---- Agent Connect setup ----------------------------------------------------------------
    def _build_tac(self) -> tuple[TAC, VoiceChannel]:
        cfg = self.cfg
        tac = TAC(TACConfig(
            account_sid=cfg.twilio_account_sid or "ACnot-configured",
            # unset = a random token, so every signed route (incl. Agent Connect's /ws) fails closed
            auth_token=cfg.twilio_auth_token or secrets.token_hex(16),
            api_key=cfg.twilio_api_key or "SKnot-configured",
            api_secret=cfg.twilio_api_secret or "not-configured",
            phone_number=cfg.twilio_phone_number or "+15555550100",
            voice_public_domain=cfg.public_host or "localhost",
            conversation_configuration_id=cfg.twilio_conversation_configuration_id or None,
            log_level=os.environ.get("TWILIO_LOG_LEVEL", "WARNING"),
        ))
        use_twilio_memory = cfg.memory_backend == "twilio" and tac.is_orchestrator_enabled()
        vc = VoiceChannel(tac, ConversationRelayProviderConfig(
            memory_mode="once" if use_twilio_memory else "never",
            default_twiml_options=self.twiml_defaults()))
        tac.on_message_ready(self.on_message_ready)
        tac.on_interrupt(self.on_interrupt)
        vc.on_call_ended(self.on_call_ended)
        vc.on_dtmf(self.on_dtmf)
        vc.on_inbound_call_twiml(self.inbound_twiml)
        return tac, vc

    def twiml_defaults(self) -> VoiceTwiMLOptionsConversationRelay:
        """ConversationRelay options for every call. (No welcome_greeting here: it's per call.)"""
        cfg = self.cfg
        kw = dict(action_url=cfg.url("/twilio/handoff"), language=cfg.cr_language,
                  interruptible=cfg.cr_interruptible or "speech", welcome_greeting_interruptible="any",
                  ignore_backchannel=cfg.cr_ignore_backchannel, dtmf_detection=True, hints=HINTS)
        for k in ("tts_provider", "voice", "transcription_provider", "speech_model"):
            v = getattr(cfg, f"cr_{k}")
            if v:
                kw[k] = v
        return VoiceTwiMLOptionsConversationRelay(**kw)

    async def inbound_twiml(self, req: TwiMLRequest) -> VoiceTwiMLOptionsConversationRelay:
        greet = self.memory.greeting(req.from_number, self.now_fn().date(), self.cfg.shop_name, self.cfg.greeting)
        if req.call_sid:
            self.greetings[req.call_sid] = greet
        return VoiceTwiMLOptionsConversationRelay(welcome_greeting=greet)

    def _spawn(self, coro):
        t = asyncio.ensure_future(coro)
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        return t

    # ---- live screen ----------------------------------------------------------------------
    def pub(self, type_: str, **data):
        if self.cfg.live_enabled:
            self.live.publish(type_, **data)

    async def _on_step(self, step: dict):
        self.pub("step", text=step.get("text", ""), kind=step.get("kind", "step"), image=step.get("image"))

    # ---- one call ---------------------------------------------------------------------------
    def _new_state(self, session: ConversationSession, memory_response=None) -> CallState:
        call_sid = session.call_sid or session.conversation_id
        caller = session.author_info.address if session.author_info else ""
        out = self.outbound.get(call_sid)
        now = self.now_fn()
        block = self.memory.prompt_block(caller, now.date())
        if out:
            block += (f"\nYou called THEM (an outbound callback) to {out['purpose']}. You already said: "
                      f"\"{out['greeting']}\" Help them confirm, move or cancel it.")
        extra = ""
        if memory_response is not None and self.cfg.memory_backend == "twilio":
            from tac.adapters.prompt_builder import MemoryPromptBuilder
            extra = "\n\n" + (MemoryPromptBuilder.build(memory_response, session, None) or "")
        transport = RelayTransport(self, call_sid)
        st_ref: dict = {}
        sess = CallSession(self.cfg, self.booking, transport, caller_id=caller, call_id=call_sid,
                           now_fn=self.now_fn, reporter=self.reporter, notify=self._notifier(st_ref),
                           handoffs=self.handoffs, known_bookings=self.memory.upcoming(caller, now.date()))
        greeting = self.greetings.pop(call_sid, "") or (out or {}).get("greeting", "") or self.cfg.greeting
        conv = Conversation(sess, self.llm, build_instructions(self.cfg, caller, block, now, extra), T.RELAY_TOOLS,
                            greeting=greeting, publish=lambda role, text, **kw: self.pub("line", role=role, text=text))
        transport.conv = conv
        st = CallState(call_sid=call_sid, caller=caller, direction="outbound" if out else "inbound",
                       session=sess, transport=transport, conv=conv)
        st_ref["st"] = st
        self.calls[call_sid] = st
        self.guard.active_calls.add(call_sid)
        sess.start_timer()
        return st

    async def on_message_ready(self, text: str, session: ConversationSession, memory_response=None):
        if session.channel == "SMS":          # orchestrated mode: Agent Connect's SMS channel
            addr = session.author_info.address if session.author_info else ""
            return await self.text_reply(addr, text)
        call_sid = session.call_sid or session.conversation_id
        st = self.calls.get(call_sid) or self._new_state(session, memory_response)
        st.transport.session = session
        st.transport.ended = False
        st.awaiting_dial = False
        self._cancel_idle(st)
        try:
            await self.vc.send_response(session.conversation_id, st.conv.reply(text))
        finally:
            if not st.session.closing and st.transport.transferring is None:
                self._arm_idle(st)
        return None

    def on_interrupt(self, session: ConversationSession, msg: InterruptMessage):
        st = self.calls.get(session.call_sid or session.conversation_id)
        if st is not None:
            st.session.idle_count = 0
            st.conv.on_interrupt(msg.utterance_until_interrupt)

    async def on_dtmf(self, ev: DtmfEvent):
        if ev.session is None or ev.conversation_id is None:
            return
        st = self.calls.get(ev.session.call_sid or ev.conversation_id)
        if st is None:
            return
        note = ("[The caller pressed 0 on the keypad: they want a person. Transfer them to the service desk.]"
                if ev.digit == "0" else f"[The caller pressed {ev.digit} on the keypad.]")

        async def go():
            await self.vc.send_response(ev.conversation_id, st.conv.reply(note))
        self._spawn(go())

    # idle: ConversationRelay has no idle event, so we time silence ourselves
    def _cancel_idle(self, st: CallState):
        if st.idle is not None and not st.idle.done():
            st.idle.cancel()
        st.idle = None

    def _arm_idle(self, st: CallState):
        self._cancel_idle(st)
        st.idle = asyncio.ensure_future(self._idle(st))

    async def _idle(self, st: CallState):
        try:
            while not st.session.closing:
                await asyncio.sleep(self.cfg.idle_timeout_ms / 1000)
                if st.conv.replying or st.session.inflight or st.transport.transferring:
                    continue
                await st.session.handle(Event("idle"))
                if st.session.idle_count < self.cfg.idle_hangup_after:
                    await st.transport.say(STILL_THERE)
                else:
                    return
        except asyncio.CancelledError:
            pass

    async def on_call_ended(self, session: ConversationSession):
        st = self.calls.get(session.call_sid or session.conversation_id)
        if st is None:
            return
        self._cancel_idle(st)
        if st.transport.transferring is not None and st.transport.transferring.result == "pending":
            st.awaiting_dial = True        # the caller is being dialed through; we may get them back

            async def sweep():             # never heard back from <Dial action>: close it out
                await asyncio.sleep(900)
                if st.awaiting_dial:
                    await self._finish(st)
            self._spawn(sweep())
            return
        await self._finish(st)

    async def _finish(self, st: CallState):
        if st.finished:
            return
        st.finished = True
        self._cancel_idle(st)
        report = await st.session.finish()
        self.memory.note_contact(st.caller, "call", summary=f"{time.strftime('%b %d')}: {report['outcome']}")
        self.pub("call_end", outcome=report["outcome"])
        self.guard.call_ended(st.call_sid)
        self.calls.pop(st.call_sid, None)
        self.outbound.pop(st.call_sid, None)

    # ---- what the tools trigger: memory, live screen, texts ---------------------------------
    def _notifier(self, ref: dict):
        async def notify(kind: str, **d):
            st = ref.get("st")
            sess = st.session if st else ref.get("session")
            await self.on_tool_event(kind, sess, **d)
        return notify

    async def on_tool_event(self, kind: str, sess: CallSession, **d):
        if kind in ("booked", "moved", "cancelled"):
            b = d["booking"]
            cust = d.get("customer") or {}
            phone = phone_key(cust.get("phone")) or phone_key(sess.caller_id)
            if kind == "booked":
                self.memory.remember_booking(phone, cust.get("first_name", ""), cust.get("last_name", ""), b)
            else:
                self.memory.update_booking(b["ref"], date=b["date"], time=b["time"], status=b["status"])
            when = D.slot_words(b) if b.get("date") else ""
            old = d.get("old") or {}
            self.pub(kind, when=when, service=b.get("service", ""), ref=b["ref"],
                     old=D.slot_words(old) if old.get("date") else "")
            await self.text(phone, confirmation_text(self.cfg.shop_name, kind, b))
        elif kind == "handoff":
            h: DEP.Handoff = d["handoff"]
            self.pub("handoff", department=h.label, summary=h.summary(), status="calling")
            if self.cfg.dept_notify_sms:
                await self.text(h.number, f"{self.cfg.shop_name} AI transfer to {h.label}: {h.summary()}", to_staff=True)
        elif kind == "message":
            m = d["message"]
            label = DEP.SHORT.get(m["department"], "Service")
            text = f"{m['name'] or 'Caller'}: {m['message']}"
            self.pub("message", department=label, text=text)
            number = DEP.directory(self.cfg).get(m["department"])
            if number and self.cfg.dept_notify_sms:
                await self.text(number, f"{self.cfg.shop_name} message for {label} from {m['name'] or 'a caller'} "
                                        f"(callback ends {DEP.last4(m['callback'])}): {m['message']}", to_staff=True)

    async def text(self, to: str, body: str, to_staff: bool = False) -> bool:
        """Send a text (SMS_ENABLED) and show it on the live screen. Never raises."""
        if not phone_key(to):
            return False
        sent = False
        if self.cfg.sms_enabled and (to_staff or self.guard.allow_sms(to)):
            try:
                await self.sms.send(phone_key(to), body)
                sent = True
            except Exception as e:  # noqa: BLE001
                log.warning("text failed: %s", type(e).__name__)
        if not to_staff:
            self.pub("sms", direction="out", to=to, text=body if sent else f"(SMS off in this demo) {body}")
        return sent

    # ---- text messages (inbound replies) ------------------------------------------------------
    async def text_reply(self, phone: str, body: str) -> str:
        key = phone_key(phone)
        now = time.time()
        self.sms_threads = {k: v for k, v in self.sms_threads.items() if now - v.last < SMS_THREAD_SECONDS}
        th = self.sms_threads.get(key)
        if th is None:
            ref: dict = {}
            today = self.now_fn()
            sess = CallSession(self.cfg, self.booking, TextTransport(), caller_id=key, call_id=f"sms-{key[-4:]}",
                               now_fn=self.now_fn, notify=self._notifier(ref), handoffs=None,
                               known_bookings=self.memory.upcoming(key, today.date()), channel="sms")
            ref["session"] = sess
            instr = build_instructions(self.cfg, key, self.memory.prompt_block(key, today.date()), today,
                                       SMS_PROMPT_SUFFIX.replace("{{CALLER}}", DEP.mask_phone(key)))
            conv = Conversation(sess, self.llm, instr, T.SMS_TOOLS, speak_fillers=False,
                                publish=lambda role, text, **kw: None)
            th = self.sms_threads[key] = SmsThread(sess, conv)
        th.last = now
        async with th.lock:
            self.pub("sms", direction="in", from_=key, text=body[:300])
            reply = await th.conv.collect(body[:600])
        self.memory.note_contact(key, "text")
        return reply or "Sorry, I didn't catch that. Could you text it again?"

    async def handle_inbound_sms(self, phone: str, body: str):
        try:
            reply = await self.text_reply(phone, body)
            await self.text(phone, reply)
        except Exception as e:  # noqa: BLE001
            log.error("sms reply failed: %s", type(e).__name__)

    # ---- outbound callback --------------------------------------------------------------------
    async def callback(self, ref: str) -> dict:
        """Call a customer about their booking ("confirm or move it?"). Only known customers, rate-limited."""
        from .session import norm_ref
        ref = norm_ref(ref)
        rec, booking = None, None
        for r in self.memory.data.values():
            for b in r.get("bookings", []):
                if b["ref"] == ref and b.get("status") == "confirmed":
                    rec, booking = r, b
        if booking is None:
            return {"status": "not_found"}
        if len({c for c in self.guard.active_calls}) >= self.cfg.max_concurrent_calls:
            return {"status": "busy"}
        if not self.guard.allow_callback(rec["phone"]):
            return {"status": "rate_limited"}
        first = rec.get("first_name") or "there"
        greeting = (f"Hi {first}, this is Ava, the AI assistant at {self.cfg.shop_name}, calling about your "
                    f"{booking['service'].lower()} on {D.day_words(booking['date'])} at {booking['time']}. "
                    "Is that time still good for you, or would you like to move it?")
        res = await self.vc.initiate_outbound_conversation(InitiateVoiceConversationOptions(
            to=rec["phone"], twiml_options=VoiceTwiMLOptionsConversationRelay(welcome_greeting=greeting)))
        self.outbound[res.call_sid] = {"ref": ref, "greeting": greeting,
                                       "purpose": f"confirm their {booking['service']} ({ref})"}
        self.guard.active_calls.add(res.call_sid)
        self.pub("call_start", caller=rec["phone"], direction="outbound")
        self.pub("line", role="assistant", text=greeting)
        return {"status": "calling", "call_sid": res.call_sid}

    # ---- the <Connect action> / <Dial> legs -----------------------------------------------------
    async def connect_action(self, form: dict) -> str:
        try:
            await self.vc.handle_twilio_provider_callback(form)
        except Exception:  # noqa: BLE001
            pass
        try:
            data = json.loads(form.get("HandoffData") or "{}")
        except ValueError:
            data = {}
        h = self.handoffs.get(str(data.get("handoff", ""))) if data.get("reason") == "transfer" else None
        if h is None or h.number not in DEP.directory(self.cfg).values():   # allow-list, always
            return DEP.hangup_twiml()
        st = self.calls.get(h.call_sid)
        if st is not None:
            st.awaiting_dial = True
        return DEP.dial_twiml(h, self.cfg)

    def whisper(self, hid: str) -> str:
        h = self.handoffs.get(hid)
        if h is None:
            return DEP.whisper_twiml(f"{self.cfg.shop_name} transfer.")
        self.pub("handoff", department=h.label, summary=h.summary(), status="Answered: hearing the summary")
        return DEP.whisper_twiml(h.whisper_text(self.cfg.shop_name))

    async def dial_result(self, hid: str, form: dict) -> str:
        h = self.handoffs.get(hid)
        status = (form.get("DialCallStatus") or "").lower()
        st = self.calls.get(h.call_sid) if h else None
        if h is None:
            return DEP.hangup_twiml()
        if status in ("completed", "answered"):
            h.result = "connected"
            self.pub("handoff", department=h.label, summary=h.summary(), status="Connected: the caller is talking to a person")
            if st is not None:
                st.session.transfer_info["result"] = "connected"
                await self._finish(st)
            return DEP.hangup_twiml()
        if status == "canceled" or (form.get("CallStatus") or "").lower() == "completed":
            h.result = "caller hung up"            # the caller left while it was ringing
            if st is not None:
                st.session.transfer_info["result"] = "caller hung up during the transfer"
                await self._finish(st)
            return DEP.hangup_twiml()
        h.result = status or "no-answer"
        self.pub("handoff", department=h.label, summary=h.summary(), status=f"No answer ({h.result}): back to the AI")
        if st is None or st.finished:
            return DEP.say_hangup_twiml("Sorry, nobody could pick up. The shop will call you back. Goodbye.")
        st.session.transfer_info["result"] = f"no answer ({h.result})"
        st.session.ended_by = "caller hung up"
        st.transport.transferring = None
        line = (f"Sorry, {DEP.DEPARTMENTS[h.department]} couldn't pick up right now. I can take a message and have "
                "them call you back. What should I tell them?")
        st.conv.add_note(f"[The transfer to {h.label} was not answered ({h.result}). The caller is back with you. "
                         "Take a message: name, best number (the one they're calling from is fine), what it's about; "
                         "call take_message; then offer a callback.]")
        st.conv.add_spoken(line)
        return await self.vc.handle_incoming_call(None, host_twiml_options=VoiceTwiMLOptionsConversationRelay(
            welcome_greeting=line))


# ---- the FastAPI app ------------------------------------------------------------------------------
def make_app(rx: Receptionist, *, start_booking=None, stop_booking=None):
    """FastAPI app with Agent Connect's routes (TACFastAPIServer) plus ours. Returns (server, app)."""
    from contextlib import asynccontextmanager

    from fastapi import Depends, FastAPI, HTTPException
    from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
    from tac.server import TACFastAPIServer, TACServerConfig
    from tac.server.signature_validation import build_http_signature_dependency

    from .live import install_routes

    cfg = rx.cfg

    @asynccontextmanager
    async def lifespan(app):
        if start_booking:
            await start_booking()
        yield
        if stop_booking:
            await stop_booking()

    app = FastAPI(title=f"{cfg.shop_name} receptionist", lifespan=lifespan, docs_url=None, redoc_url=None,
                  openapi_url=None)
    server = TACFastAPIServer(tac=rx.tac, voice_channel=rx.vc, app=app,
                              config=TACServerConfig(host=cfg.host, port=cfg.port, twiml_path="/tac/twiml"))
    sig = Depends(build_http_signature_dependency(cfg.twilio_auth_token or secrets.token_hex(16)))
    xml = "application/xml"

    async def form_of(req: Request) -> dict:
        f = await req.form()
        return {k: v for k, v in f.items() if isinstance(v, str)}

    @app.get("/health")
    async def health():
        return PlainTextResponse("ok")

    @app.post("/twilio/voice", dependencies=[sig])
    async def voice(req: Request):
        form = await form_of(req)
        tr = TwiMLRequest.from_form(form)
        ok, why = rx.guard.allow_call(tr.from_number, "")
        if not ok:
            log.warning("call declined: %s", why)
            return Response(DEP.say_hangup_twiml(BUSY_LINE), media_type=xml)
        twiml = await rx.vc.handle_incoming_call(twiml_request=tr)
        rx.pub("call_start", caller=tr.from_number or "", direction="inbound")
        rx.pub("line", role="assistant", text=rx.greetings.get(tr.call_sid or "", cfg.greeting))
        return Response(twiml, media_type=xml)

    @app.post("/twilio/handoff", dependencies=[sig])
    async def handoff(req: Request):
        return Response(await rx.connect_action(await form_of(req)), media_type=xml)

    @app.post("/twilio/whisper", dependencies=[sig])
    async def whisper(req: Request):
        return Response(rx.whisper(req.query_params.get("h", "")), media_type=xml)

    @app.post("/twilio/dial-result", dependencies=[sig])
    async def dial_result(req: Request):
        return Response(await rx.dial_result(req.query_params.get("h", ""), await form_of(req)), media_type=xml)

    @app.post("/twilio/sms", dependencies=[sig])
    async def sms(req: Request):
        form = await form_of(req)
        frm, body = form.get("From", ""), (form.get("Body") or "").strip()
        empty = Response('<?xml version="1.0" encoding="UTF-8"?><Response/>', media_type=xml)
        if not cfg.sms_enabled or not body or not rx.guard.allow_sms(frm):
            return empty
        if body.upper() in ("STOP", "STOPALL", "UNSUBSCRIBE", "CANCEL ALL", "END", "QUIT", "HELP", "START"):
            return empty                      # Twilio's opt-out handling answers these itself
        rx._spawn(rx.handle_inbound_sms(frm, body))   # the booking browser can outlast Twilio's webhook timeout
        return empty

    def admin_ok(req: Request):
        tok = req.headers.get("authorization", "").removeprefix("Bearer ").strip() or req.query_params.get("k", "")
        if not cfg.admin_token or not secrets.compare_digest(tok, cfg.admin_token):
            raise HTTPException(403)

    @app.post("/api/callback")
    async def api_callback(req: Request):
        admin_ok(req)
        try:
            body = await req.json()
        except ValueError:
            body = {}
        return JSONResponse(await rx.callback(str((body or {}).get("ref", ""))))

    @app.get("/admin")
    async def admin(req: Request):
        admin_ok(req)
        rows = []
        today = rx.now_fn().date()
        for r in rx.memory.data.values():
            for b in rx.memory.upcoming(r["phone"], today):
                rows.append(f"<tr><td>{b['ref']}</td><td>{r['first_name']} {r['last_name'][:1]}.</td>"
                            f"<td>{DEP.mask_phone(r['phone'])}</td><td>{D.slot_words(b)}</td><td>{b['service']}</td>"
                            f"<td><button onclick=\"cb('{b['ref']}')\">Call to confirm</button></td></tr>")
        html = ("<!doctype html><meta name=viewport content='width=device-width,initial-scale=1'><title>Callbacks</title>"
                "<style>body{font:16px system-ui;margin:24px}td,th{padding:6px 10px;border-bottom:1px solid #ddd}</style>"
                "<h1>Upcoming bookings</h1><p>Agent Connect places an outbound ConversationRelay call.</p>"
                "<table><tr><th>Ref</th><th>Name</th><th>Phone</th><th>When</th><th>Service</th><th></th></tr>"
                + "".join(rows) + "</table><pre id=out></pre><script>async function cb(ref){const r=await fetch("
                "'/api/callback',{method:'POST',headers:{'Content-Type':'application/json','Authorization':'Bearer '+"
                "new URLSearchParams(location.search).get('k')},body:JSON.stringify({ref})});"
                "document.getElementById('out').textContent=JSON.stringify(await r.json());}</script>")
        return HTMLResponse(html)

    install_routes(app, cfg, rx.live)
    return server, app


def build(cfg: Config | None = None):
    """Production wiring from the environment."""
    from booking.driver import BookingDriver

    from .llm import OpenAICompatLLM
    from .report import make_reporter
    from .sms import TwilioSms

    cfg = cfg or Config.from_env()
    driver = BookingDriver(cfg.scheduler_url, screenshots_dir=cfg.booking_screenshots_dir or None)
    llm = OpenAICompatLLM(cfg.llm_base_url, cfg.llm_api_key, cfg.llm_model, temperature=cfg.llm_temperature,
                          max_tokens=cfg.llm_max_tokens)
    sms = None
    if cfg.sms_enabled and cfg.twilio_api_key:
        from twilio.rest import Client
        sms = TwilioSms(Client(cfg.twilio_api_key, cfg.twilio_api_secret, cfg.twilio_account_sid),
                        cfg.twilio_phone_number)
    rx = Receptionist(cfg, driver, llm, sms=sms, reporter=make_reporter(cfg))
    return make_app(rx, start_booking=driver.start, stop_booking=driver.close)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    cfg = Config.from_env()
    missing = [n for n in ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_API_KEY", "TWILIO_API_SECRET",
                           "TWILIO_PHONE_NUMBER", "PUBLIC_BASE_URL", "LLM_API_KEY") if not os.environ.get(n)]
    if missing:
        log.warning("not set (the line won't work until they are): %s", ", ".join(missing))
    server, _app = build(cfg)
    log.info("receptionist (Agent Connect + ConversationRelay) on %s:%s, public %s, sms %s", cfg.host, cfg.port,
             cfg.public_host or "-", "on" if cfg.sms_enabled else "off")
    server.start()


if __name__ == "__main__":
    main()
