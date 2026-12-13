"""Transport (Phase 2 stub): Twilio ConversationRelay.

    Twilio number --voice webhook--> POST /twilio/voice  (we return TwiML below)
    <Response><Connect action="/twilio/handoff"><ConversationRelay url="wss://.../twilio/relay" .../></Connect></Response>
    Twilio runs speech-to-text and text-to-speech; our websocket gets the caller's words as text and
    sends back text to speak. Tool calling is OURS: a `TurnEngine` (an LLM of our choice) decides
    what to say and which of the same four tools to call. The receptionist logic (session.py) is shared.

What is real here: TwiML, the websocket message mapping (setup / prompt / interrupt / dtmf / error in;
text / end out), transfer + hang-up through `end` with handoffData, and the event plumbing, all
covered by tests with a scripted fake engine. What is a stub: `NotConfiguredEngine`. Phase 2 picks
an LLM (and its key) and implements `TurnEngine` with it. No paid API is called from this repo.

Message shapes follow Twilio's ConversationRelay docs (checked for Phase 1 from memory; re-verify
attribute names against the current docs before going to production).
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import AsyncIterator, Protocol
from xml.sax.saxutils import quoteattr

from .base import Event, SessionSetup, Transport


def twiml(ws_url: str, greeting: str, *, action_url: str = "", language: str = "en-US",
          tts_provider: str = "", voice: str = "") -> str:
    attrs = {"url": ws_url, "welcomeGreeting": greeting, "language": language, "interruptible": "any"}
    if tts_provider:
        attrs["ttsProvider"] = tts_provider
    if voice:
        attrs["voice"] = voice
    a = " ".join(f"{k}={quoteattr(v)}" for k, v in attrs.items())
    act = f" action={quoteattr(action_url)}" if action_url else ""
    return (f'<?xml version="1.0" encoding="UTF-8"?><Response><Connect{act}>'
            f"<ConversationRelay {a}/></Connect></Response>")


def handoff_twiml(handoff_data: str) -> str:
    """TwiML for the <Connect action> callback after the relay ends: dial the manager, or hang up."""
    try:
        d = json.loads(handoff_data or "{}")
    except ValueError:
        d = {}
    if d.get("reason") == "transfer" and str(d.get("target", "")).startswith(("tel:", "sip:")):
        target = d["target"]
        inner = (f"<Sip>{target}</Sip>" if target.startswith("sip:") else f"<Number>{target[4:]}</Number>")
        return f'<?xml version="1.0" encoding="UTF-8"?><Response><Dial>{inner}</Dial></Response>'
    return '<?xml version="1.0" encoding="UTF-8"?><Response><Hangup/></Response>'


@dataclass
class Say:
    text: str


@dataclass
class ToolCall:
    name: str
    call_id: str
    arguments: str


class TurnEngine(Protocol):
    """Our own LLM loop. Each method returns what to do next: Say(...) and/or ToolCall(...)."""

    async def start(self, setup: SessionSetup) -> None: ...
    async def user_turn(self, text: str) -> list: ...
    async def tool_result(self, call_id: str, result: dict) -> list: ...


class NotConfiguredEngine:
    """Phase 2: replace with a real LLM engine (OpenAI-compatible, Claude, Grok text, ...)."""

    async def start(self, setup: SessionSetup) -> None:
        raise NotImplementedError("ConversationRelay needs an LLM turn engine (Phase 2)")

    async def user_turn(self, text: str) -> list:
        raise NotImplementedError

    async def tool_result(self, call_id: str, result: dict) -> list:
        raise NotImplementedError


class ConversationRelayTransport(Transport):
    """`ws` needs: `await ws.send_str(str)` and `async for msg in ws` yielding str (or objects with .data)."""
    name = "conversation_relay"

    def __init__(self, ws, engine: TurnEngine):
        self.ws, self.engine = ws, engine
        self.q: asyncio.Queue[Event] = asyncio.Queue()
        self.meta: dict = {}
        self._ended = False
        self._reader: asyncio.Task | None = None

    async def start(self, setup: SessionSetup) -> None:
        await self.engine.start(setup)    # Twilio already speaks setup.greeting (welcomeGreeting)
        await self.q.put(Event("assistant_text", text=setup.greeting))
        self._reader = asyncio.create_task(self._read())

    async def _act(self, actions):
        for a in actions or []:
            if isinstance(a, Say):
                await self._send({"type": "text", "token": a.text, "last": True})
                await self.q.put(Event("assistant_text", text=a.text))
            elif isinstance(a, ToolCall):
                await self.q.put(Event("tool_call", name=a.name, call_id=a.call_id, arguments=a.arguments))

    async def _read(self):
        try:
            async for msg in self.ws:
                raw = msg if isinstance(msg, str) else getattr(msg, "data", None)
                if not isinstance(raw, str):
                    continue
                try:
                    m = json.loads(raw)
                except ValueError:
                    continue
                t = m.get("type")
                if t == "setup":
                    self.meta = {k: m.get(k) for k in ("callSid", "from", "to", "sessionId")}
                elif t == "prompt" and m.get("last", True) and m.get("voicePrompt"):
                    await self.q.put(Event("caller_text", text=m["voicePrompt"]))
                    await self._act(await self.engine.user_turn(m["voicePrompt"]))
                elif t == "interrupt":
                    await self.q.put(Event("speech_started"))
                elif t == "dtmf":
                    await self.q.put(Event("caller_text", text=f"[pressed {m.get('digit', '')}]"))
                elif t == "error":
                    await self.q.put(Event("error", text=str(m.get("description", ""))[:200]))
        except Exception as e:  # noqa: BLE001
            await self.q.put(Event("error", text=f"relay: {type(e).__name__}"))
        await self.q.put(Event("closed"))

    async def events(self) -> AsyncIterator[Event]:
        while True:
            ev = await self.q.get()
            yield ev
            if ev.kind == "closed":
                return

    async def _send(self, obj: dict):
        if not self._ended:
            await self.ws.send_str(json.dumps(obj))

    async def send_tool_result(self, call_id: str, result: dict) -> None:
        await self._act(await self.engine.tool_result(call_id, result))

    async def say(self, text: str) -> None:
        await self._send({"type": "text", "token": text, "last": True})

    async def hangup(self, reason: str) -> None:
        await self._send({"type": "end", "handoffData": json.dumps({"reason": "hangup", "detail": reason})})
        self._ended = True
        await self._close_ws()

    async def transfer(self, target: str) -> tuple[bool, str]:
        # Ends the relay; Twilio then requests the <Connect action> URL, which answers with <Dial>.
        await self._send({"type": "end", "handoffData": json.dumps({"reason": "transfer", "target": target})})
        self._ended = True
        await self._close_ws()
        return True, "handed off to <Connect action>"

    async def _close_ws(self):
        close = getattr(self.ws, "close", None)
        if close:
            try:
                await close()
            except Exception:  # noqa: BLE001
                pass
