"""Transport: Twilio Elastic SIP Trunking -> xAI Grok Voice realtime (speech-to-speech).

Call path: caller -> Twilio number -> Elastic SIP trunk (origination URI sip:+1NUMBER@sip.voice.x.ai)
-> xAI answers and POSTs a signed `realtime.call.incoming` webhook to us (agent/server.py) -> we join
wss://api.x.ai/v1/realtime?call_id=... and drive the session. Transfer = REST refer (Twilio's trunk
must allow call transfer), hang up = REST hangup.

The websocket `connect` and the REST client are injectable, so tests run with fakes and no network.
"""
from __future__ import annotations

import json
import logging
from typing import AsyncIterator

from .base import Event, SessionSetup, Transport

log = logging.getLogger("agent.grok_sip")

XAI_API = "https://api.x.ai"
XAI_REALTIME = "wss://api.x.ai/v1/realtime"


class XaiRest:
    """The two REST calls a SIP session needs. Uses an aiohttp.ClientSession."""

    def __init__(self, http, api_key: str):
        self.http, self.key = http, api_key

    def _h(self):
        return {"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"}

    async def refer(self, call_id: str, target: str) -> tuple[int, str]:
        import aiohttp
        try:
            async with self.http.post(f"{XAI_API}/v1/realtime/calls/{call_id}/refer", headers=self._h(),
                                      json={"target_uri": target}, timeout=aiohttp.ClientTimeout(total=90)) as r:
                return r.status, (await r.text())[:200]
        except Exception as e:  # noqa: BLE001
            return 599, type(e).__name__

    async def hangup(self, call_id: str) -> int:
        import aiohttp
        try:
            async with self.http.post(f"{XAI_API}/v1/realtime/calls/{call_id}/hangup", headers=self._h(),
                                      timeout=aiohttp.ClientTimeout(total=15)) as r:
                return r.status
        except Exception as e:  # noqa: BLE001
            log.warning("hangup failed: %s", type(e).__name__)
            return 0


def session_update(setup: SessionSetup) -> dict:
    return {"type": "session.update", "session": {
        "voice": setup.voice,
        "instructions": setup.instructions,
        "turn_detection": {"type": "server_vad", "idle_timeout_ms": setup.idle_timeout_ms},
        "tools": setup.tools,
        "audio": {"input": {"transcription": {"language_hint": "en", "keyterms": setup.keyterms}}},
    }}


def greeting_event(text: str) -> dict:
    # The greeting is its own first response (xAI prompting guide), not scripted inside the prompt.
    return {"type": "response.create",
            "response": {"instructions": f"Say exactly this, then stop and listen: \"{text}\""}}


def map_event(ev: dict) -> Event | None:
    t = ev.get("type", "")
    if t == "response.output_audio_transcript.done" and ev.get("transcript"):
        return Event("assistant_text", text=ev["transcript"])
    if t == "conversation.item.input_audio_transcription.completed" and ev.get("transcript"):
        return Event("caller_text", text=ev["transcript"])
    if t == "input_audio_buffer.speech_started":
        return Event("speech_started")
    if t == "input_audio_buffer.timeout_triggered":
        return Event("idle")
    if t == "response.function_call_arguments.done":
        return Event("tool_call", name=ev.get("name", ""), call_id=ev.get("call_id", ""),
                     arguments=ev.get("arguments") or "{}")
    if t == "error":
        err = ev.get("error") or {}
        return Event("error", text=f"{err.get('code') or err.get('type')}: {(err.get('message') or '')[:200]}")
    return None


class GrokSipTransport(Transport):
    name = "grok_sip"

    def __init__(self, call_id: str, api_key: str, rest, connect=None):
        self.call_id, self.key, self.rest = call_id, api_key, rest
        self._connect = connect
        self.ws = None
        self._closed = False

    async def start(self, setup: SessionSetup) -> None:
        connect = self._connect
        if connect is None:
            import websockets
            connect = websockets.connect
        self.ws = await connect(f"{XAI_REALTIME}?call_id={self.call_id}",
                                additional_headers={"Authorization": f"Bearer {self.key}"},
                                max_size=None, open_timeout=15)
        await self._send(session_update(setup))
        await self._send(greeting_event(setup.greeting))

    async def _send(self, obj: dict):
        if self.ws is not None and not self._closed:
            await self.ws.send(json.dumps(obj))

    async def events(self) -> AsyncIterator[Event]:
        try:
            async for raw in self.ws:
                if isinstance(raw, bytes):
                    continue
                try:
                    ev = map_event(json.loads(raw))
                except ValueError:
                    continue
                if ev:
                    yield ev
        except Exception as e:  # noqa: BLE001
            yield Event("error", text=f"websocket: {type(e).__name__}")
        yield Event("closed")

    async def send_tool_result(self, call_id: str, result: dict) -> None:
        await self._send({"type": "conversation.item.create", "item": {
            "type": "function_call_output", "call_id": call_id, "output": json.dumps(result)}})
        await self._send({"type": "response.create"})

    async def say(self, text: str) -> None:
        await self._send({"type": "response.cancel"})
        await self._send({"type": "conversation.item.create", "item": {
            "type": "force_message", "role": "assistant", "interruptible": False,
            "content": [{"type": "output_text", "text": text}]}})

    async def hangup(self, reason: str) -> None:
        if self._closed:
            return
        status = await self.rest.hangup(self.call_id)
        log.info("call %s hangup (%s) -> %s", self.call_id, reason, status)
        self._closed = True
        if self.ws is not None:
            await self.ws.close()

    async def transfer(self, target: str, context: dict | None = None) -> tuple[bool, str]:
        status, detail = await self.rest.refer(self.call_id, target)
        log.info("call %s refer -> %s", self.call_id, status)
        return status == 200, f"HTTP {status}"
