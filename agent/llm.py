"""The LLM: any OpenAI-compatible chat-completions endpoint, streaming, with tool calls.

    LLM_BASE_URL=https://api.x.ai/v1        LLM_MODEL=<a Grok fast model>     (default docs)
    LLM_BASE_URL=https://api.openai.com/v1  LLM_MODEL=<a GPT model>
    LLM_BASE_URL=https://api.anthropic.com/v1/  LLM_MODEL=<a Claude model>   (Anthropic's OpenAI-compatible endpoint)

`stream(messages, tools)` yields events:
    {"type": "text", "text": "..."}                       spoken tokens, as they arrive
    {"type": "tool_calls", "calls": [{"id", "name", "arguments"}]}   once, at the end, if any
Tools are given in the realtime/Responses shape ({"type":"function","name",...}) and converted here.
No call is made unless LLM_API_KEY is set; tests use a scripted fake with the same interface.
"""
from __future__ import annotations

import logging
from typing import AsyncIterator

log = logging.getLogger("agent.llm")


def chat_tools(tools: list[dict]) -> list[dict]:
    out = []
    for t in tools:
        if "function" in t:
            out.append(t)
            continue
        out.append({"type": "function", "function": {"name": t["name"], "description": t.get("description", ""),
                                                     "parameters": t.get("parameters", {"type": "object"})}})
    return out


class NotConfigured(RuntimeError):
    pass


class OpenAICompatLLM:
    def __init__(self, base_url: str, api_key: str, model: str, *, temperature: float = 0.3,
                 max_tokens: int = 300, client=None, timeout: float = 20.0):
        self.model, self.temperature, self.max_tokens = model, temperature, max_tokens
        self._client = client
        self._base_url, self._api_key, self._timeout = base_url, api_key, timeout

    @property
    def client(self):
        if self._client is None:
            if not self._api_key:
                raise NotConfigured("LLM_API_KEY is not set")
            from openai import AsyncOpenAI
            self._client = AsyncOpenAI(base_url=self._base_url or None, api_key=self._api_key,
                                       timeout=self._timeout, max_retries=1)
        return self._client

    async def stream(self, messages: list[dict], tools: list[dict]) -> AsyncIterator[dict]:
        kw = {"model": self.model, "messages": messages, "stream": True, "temperature": self.temperature,
              "max_tokens": self.max_tokens}
        if tools:
            kw["tools"] = chat_tools(tools)
            kw["tool_choice"] = "auto"
        resp = await self.client.chat.completions.create(**kw)
        calls: dict[int, dict] = {}
        try:
            async for chunk in resp:
                if not getattr(chunk, "choices", None):
                    continue
                delta = chunk.choices[0].delta
                if delta is None:
                    continue
                if getattr(delta, "content", None):
                    yield {"type": "text", "text": delta.content}
                for tc in getattr(delta, "tool_calls", None) or []:
                    slot = calls.setdefault(tc.index if tc.index is not None else len(calls),
                                            {"id": "", "name": "", "arguments": ""})
                    if tc.id:
                        slot["id"] = tc.id
                    fn = tc.function
                    if fn is not None:
                        if fn.name:
                            slot["name"] += fn.name
                        if fn.arguments:
                            slot["arguments"] += fn.arguments
        finally:
            close = getattr(resp, "close", None)
            if close is not None:
                try:
                    await close()
                except Exception:  # noqa: BLE001
                    pass
        if calls:
            out = []
            for i, c in sorted(calls.items()):
                out.append({"id": c["id"] or f"call_{i}", "name": c["name"], "arguments": c["arguments"] or "{}"})
            yield {"type": "tool_calls", "calls": out}


class ScriptedLLM:
    """Offline stand-in used by the tests and the offline demo: `script(messages) -> list of events`.

    Each event is {"type": "text", "text": ...} or {"type": "tool_calls", "calls": [...]}. Text events
    are yielded with a small delay so interruption can land mid-reply.
    """

    def __init__(self, script, delay: float = 0.0):
        self.script, self.delay, self.requests = script, delay, []

    async def stream(self, messages, tools):
        import asyncio
        self.requests.append({"messages": [dict(m) for m in messages], "tools": [t.get("name") for t in tools]})
        for ev in self.script(messages) or []:
            if self.delay:
                await asyncio.sleep(self.delay)
            yield ev
