"""One conversation with the LLM: streaming replies, tool calls, barge-in. Channel-agnostic.

`reply(text)` is an async generator of text tokens. On a voice call, Agent Connect streams them to
ConversationRelay as `{"type":"text","token":...,"last":false}` and closes with `last:true`; on a text
message the tokens are joined into one SMS.

Interruption (the caller talks over the agent):
  - Agent Connect cancels the in-flight reply task; the generator records only the text it had already
    produced, never the rest of the LLM's answer.
  - `on_interrupt(utterance_until_interrupt)` then trims the last assistant turn to what Twilio says was
    actually spoken, so the model's history (and the transcript) only keeps what the caller heard.
  - A tool already running (say, the browser halfway through booking) is NOT cancelled: it is shielded,
    keeps going, and its result is added to the history before the next turn. No half-made bookings.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import AsyncIterator

from .transports.base import Event

log = logging.getLogger("agent.conversation")

FILLERS = {
    "find_times": "One moment while I check the schedule.",
    "book_service": "One moment while I book that.",
    "move_booking": "One moment while I move that.",
    "cancel_booking": "One moment while I cancel that.",
}
GOODBYE = "Thanks for calling. Goodbye."
TRANSFER_LINE = "Just a minute, I'll get you to {label}."
CUT = " [cut off by the caller]"
TROUBLE = "Sorry, I'm having a little trouble on my end. Could you say that again?"
TROUBLE_END = "Sorry, I'm having trouble on my end right now. Someone from the shop will call you back. Goodbye."


class Conversation:
    MAX_ROUNDS = 6

    def __init__(self, session, llm, instructions: str, tools: list[dict], *, greeting: str = "",
                 publish=None, speak_fillers: bool = True):
        self.s, self.llm, self.instructions, self.tools = session, llm, instructions, tools
        self.publish = publish or (lambda role, text, **kw: None)
        self.speak_fillers = speak_fillers
        self.history: list[dict] = []
        self.unresolved: dict[str, asyncio.Task | None] = {}   # tool_call id -> running task (or not started)
        self.replying = False
        self.llm_errors = 0
        self.turns = 0
        if greeting:
            self.history.append({"role": "assistant", "content": greeting})
            self.s.transcript.append({"role": "assistant", "text": greeting})
            self.s.last_assistant = greeting

    def messages(self) -> list[dict]:
        return [{"role": "system", "content": self.instructions}] + self.history

    def add_note(self, text: str):
        """Something the model must know before the next turn (e.g. a transfer wasn't answered)."""
        self.history.append({"role": "system", "content": text})

    def add_spoken(self, text: str):
        """A line the system spoke for the agent (welcome greeting, idle check)."""
        self.history.append({"role": "assistant", "content": text})
        self._said(text)

    def _said(self, text: str):
        self.s.handle_sync(Event("assistant_text", text=text))
        self.publish("assistant", text)

    # ---- tools --------------------------------------------------------------------------
    async def _run_tool(self, call: dict):
        try:
            args = json.loads(call.get("arguments") or "{}")
        except ValueError:
            args = {}
        return await self.s.run_tool(call["name"], args if isinstance(args, dict) else {})

    def _tool_msg(self, call_id: str, result) -> dict:
        content = json.dumps(result if result is not None else {"status": "done"})
        return {"role": "tool", "tool_call_id": call_id, "content": content}

    async def settle(self):
        """Finish tools a barge-in left running; answer any call that never started."""
        for cid, task in list(self.unresolved.items()):
            if task is None:
                result = {"status": "skipped", "detail": "the caller interrupted before this ran"}
            else:
                try:
                    result = await task
                except Exception as e:  # noqa: BLE001
                    result = {"status": "failed", "detail": type(e).__name__}
            self.history.append(self._tool_msg(cid, result))
            self.unresolved.pop(cid, None)

    # ---- one turn -------------------------------------------------------------------------
    async def reply(self, text: str) -> AsyncIterator[str]:
        self.replying = True
        produced: list[str] = []
        in_llm = False
        try:
            await self.settle()
            if text:
                self.turns += 1
                self.history.append({"role": "user", "content": text})
                self.s.handle_sync(Event("caller_text", text=text))
                self.publish("caller", text)
            for _ in range(self.MAX_ROUNDS):
                produced, calls, in_llm = [], [], True
                try:
                    async for ev in self.llm.stream(self.messages(), self.tools):
                        if ev.get("type") == "text" and ev.get("text"):
                            produced.append(ev["text"])
                            yield ev["text"]
                        elif ev.get("type") == "tool_calls":
                            calls = [c for c in ev.get("calls") or [] if c.get("name")]
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001
                    in_llm = False
                    self.llm_errors += 1
                    log.error("call %s llm error: %s", self.s.call_id, type(e).__name__)
                    if produced:
                        self._commit("".join(produced), [])
                        return
                    line = TROUBLE if self.llm_errors < 2 else TROUBLE_END
                    yield line
                    self.history.append({"role": "assistant", "content": line})
                    self._said(line)
                    if self.llm_errors >= 2:
                        await self.s.end("assistant error")
                    return
                in_llm = False
                said = "".join(produced).strip()
                if calls and not said and self.speak_fillers and calls[0]["name"] in FILLERS:
                    said = FILLERS[calls[0]["name"]]
                    yield said + " "
                self._commit(said, calls)
                if not calls:
                    return
                terminal = None
                for c in calls:
                    self.unresolved[c["id"]] = None
                for c in calls:
                    task = asyncio.ensure_future(self._run_tool(c))
                    self.unresolved[c["id"]] = task
                    result = await asyncio.shield(task)
                    self.unresolved.pop(c["id"], None)
                    self.history.append(self._tool_msg(c["id"], result))
                    if result is None:
                        terminal = c
                        break
                if terminal is not None:
                    for c in calls:                       # anything after a hang-up / transfer never runs
                        if c["id"] in self.unresolved:
                            self.unresolved.pop(c["id"])
                            self.history.append(self._tool_msg(c["id"], {"status": "skipped"}))
                    if not said:
                        line = GOODBYE if terminal["name"] == "end_call" else TRANSFER_LINE.format(
                            label=self._dept_label())
                        yield line + " "
                        self.history.append({"role": "assistant", "content": line})
                        self._said(line)
                    return
        except asyncio.CancelledError:
            if in_llm:          # cut off mid-stream: keep only what was already produced
                partial = "".join(produced).strip()
                if partial:
                    self.history.append({"role": "assistant", "content": partial + CUT})
                    self.s.handle_sync(Event("assistant_text", text=partial + " [cut off]"))
                    self.publish("assistant", partial + " …")
            raise
        finally:
            self.replying = False

    def _commit(self, said: str, calls: list[dict]):
        msg = {"role": "assistant", "content": said or None}
        if calls:
            msg["tool_calls"] = [{"id": c["id"], "type": "function",
                                  "function": {"name": c["name"], "arguments": c.get("arguments") or "{}"}}
                                 for c in calls]
        self.history.append(msg)
        if said:
            self._said(said)

    def _dept_label(self) -> str:
        from .departments import DEPARTMENTS
        d = (self.s.transfer_info or {}).get("department")
        return DEPARTMENTS.get(d, "someone at the shop")

    # ---- barge-in ---------------------------------------------------------------------------
    def on_interrupt(self, spoken: str | None):
        """Trim the last assistant turn to what was actually spoken before the caller cut in."""
        for m in reversed(self.history):
            if m["role"] == "user":
                return
            if m["role"] == "assistant" and m.get("content"):
                full = m["content"].removesuffix(CUT)
                kept = (spoken or "").strip()
                if not kept or len(kept) >= len(full):
                    return
                m["content"] = kept + CUT
                for t in reversed(self.s.transcript):
                    if t["role"] == "assistant":
                        t["text"] = kept + " [cut off]"
                        break
                self.s.last_assistant = kept
                self.publish("system", f"Caller cut in after: “{kept}”")
                return

    async def collect(self, text: str) -> str:
        """The whole reply as one string (text messages)."""
        return "".join([t async for t in self.reply(text)]).strip()
