"""The transport interface: how a call's audio/text reaches the receptionist logic.

The receptionist logic (agent/session.py) never talks to Twilio or xAI directly. It consumes normalized
`Event`s from a transport and calls back through five methods. Transports:

  agent_connect       Twilio Agent Connect in ConversationRelay mode (agent/agent_connect.py, the headline
                      path): Twilio does STT/TTS/turn-taking, our LLM loop (agent/conversation.py) calls
                      the tools directly, and RelayTransport does say / hang up / warm transfer.
  grok_sip            Twilio Elastic SIP Trunking -> xAI Grok Voice (speech-to-speech, tool calls
                      come from the realtime model). The alternative.

Write a new transport by subclassing `Transport` and yielding these events:
  caller_text      text      (a finished caller utterance)
  assistant_text   text      (what the assistant just said)
  tool_call        name, call_id, arguments (JSON string)
  speech_started             (caller started talking; resets the idle counter)
  idle                       (no caller speech for the idle interval)
  error            text
  closed                     (call is over; always the last event)
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import AsyncIterator


@dataclass
class Event:
    kind: str
    text: str = ""
    name: str = ""
    call_id: str = ""
    arguments: str = "{}"


@dataclass
class SessionSetup:
    instructions: str
    tools: list[dict]
    greeting: str
    voice: str = "ara"
    keyterms: list[str] = field(default_factory=list)
    idle_timeout_ms: int = 15000


class Transport(ABC):
    name = "base"

    @abstractmethod
    async def start(self, setup: SessionSetup) -> None:
        """Open the session: send instructions + tools, speak the greeting."""

    @abstractmethod
    def events(self) -> AsyncIterator[Event]:
        """Normalized events until the call ends (last event: kind 'closed')."""

    @abstractmethod
    async def send_tool_result(self, call_id: str, result: dict) -> None:
        """Return a tool result to the model and let it respond."""

    @abstractmethod
    async def say(self, text: str) -> None:
        """Speak a fixed line now (time limit, idle goodbye)."""

    @abstractmethod
    async def hangup(self, reason: str) -> None:
        """End the call."""

    @abstractmethod
    async def transfer(self, target: str, context: dict | None = None) -> tuple[bool, str]:
        """Hand the caller to a person at `target` (tel:/sip: URI). (ok, detail). `context` may carry the
        warm-handoff record (Agent Connect path)."""
