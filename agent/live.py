"""The live "watch it book" screen: what the agent is doing on the call, as it happens.

  GET /live              the page (big, readable on a phone too)
  GET /live/events       Server-Sent Events: replay of the recent events, then live ones
  GET /live/shot/{id}    a browser step screenshot (JPEG, private fields blurred by the driver)

Events (JSON): call_start, line (caller/assistant/system), step (+ img), booked / moved / cancelled,
sms (in/out), handoff, message, call_end. Caller phone numbers are only ever shown masked
((•••) •••-0142); digit runs and emails inside transcript lines are masked too.
"""
from __future__ import annotations

import asyncio
import json
import re
import secrets
import time
from collections import OrderedDict, deque
from pathlib import Path

from fastapi import Request

from .departments import mask_phone

PAGE = (Path(__file__).resolve().parent / "live_page.html").read_text()
_DIGITS = re.compile(r"(?<![\w-])(?:\+?1[\s.-]?)?(?:\(?\d{3}\)?[\s.-]?)\d{3}[\s.-]?\d{4}(?!\d)")
_SPOKEN_DIGITS = re.compile(r"\b(?:\d[\s-]){6,}\d\b")
_EMAIL = re.compile(r"\b[\w.%+-]+@[\w-]+(?:\.[\w-]+)+\b")


def mask_text(text: str) -> str:
    def last4(m):
        d = re.sub(r"\D", "", m.group(0))
        return f"•••-{d[-4:]}"
    t = _DIGITS.sub(last4, text or "")
    t = _SPOKEN_DIGITS.sub(last4, t)
    return _EMAIL.sub("•••@•••", t)


class LiveBus:
    def __init__(self, keep: int = 400, keep_shots: int = 60):
        self.events: deque[dict] = deque(maxlen=keep)
        self.shots: OrderedDict[str, bytes] = OrderedDict()
        self.keep_shots = keep_shots
        self.subs: set[asyncio.Queue] = set()
        self.seq = 0

    def publish(self, type_: str, **data) -> dict:
        self.seq += 1
        img = data.pop("image", None)
        if img:
            sid = f"{self.seq}-{secrets.token_hex(4)}"
            self.shots[sid] = img
            while len(self.shots) > self.keep_shots:
                self.shots.popitem(last=False)
            data["img"] = f"/live/shot/{sid}"
        for k in ("caller", "to", "from_"):
            if k in data:
                data[k] = mask_phone(data[k])
        for k in ("text", "summary"):
            if isinstance(data.get(k), str):
                data[k] = mask_text(data[k])
        ev = {"seq": self.seq, "t": round(time.time(), 2), "type": type_, **data}
        self.events.append(ev)
        for q in list(self.subs):
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:
                pass
        return ev

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=500)
        self.subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue):
        self.subs.discard(q)

    def replay(self) -> list[dict]:
        """Everything since the most recent call started (plus texts after it)."""
        evs = list(self.events)
        starts = [i for i, e in enumerate(evs) if e["type"] == "call_start"]
        return evs[starts[-1]:] if starts else evs[-80:]

    async def stream(self, is_disconnected=None, heartbeat: float = 15.0):
        """SSE byte chunks: the replay, then live events, with comment heartbeats."""
        q = self.subscribe()
        try:
            for ev in self.replay():
                yield f"id: {ev['seq']}\ndata: {json.dumps(ev)}\n\n"
            while True:
                if is_disconnected is not None and await is_disconnected():
                    return
                try:
                    ev = await asyncio.wait_for(q.get(), heartbeat)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                yield f"id: {ev['seq']}\ndata: {json.dumps(ev)}\n\n"
        finally:
            self.unsubscribe(q)


def install_routes(app, cfg, bus: LiveBus):
    """Mount /live, /live/events and /live/shot/{id} on a FastAPI app."""
    from fastapi import HTTPException
    from fastapi.responses import HTMLResponse, Response, StreamingResponse

    def check(req: Request):
        if not cfg.live_enabled:
            raise HTTPException(404)
        if cfg.live_token and not secrets.compare_digest(req.query_params.get("k", ""), cfg.live_token):
            raise HTTPException(403)

    @app.get("/live")
    async def live_page(req: Request):
        check(req)
        k = req.query_params.get("k", "")
        html = PAGE.replace("{{SHOP_NAME}}", cfg.shop_name).replace("{{TOKEN_QS}}", f"?k={k}" if k else "")
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    @app.get("/live/events")
    async def live_events(req: Request):
        check(req)
        return StreamingResponse(bus.stream(req.is_disconnected), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.get("/live/shot/{sid}")
    async def live_shot(sid: str, req: Request):
        check(req)
        img = bus.shots.get(sid)
        if img is None:
            raise HTTPException(404)
        return Response(img, media_type="image/jpeg", headers={"Cache-Control": "max-age=3600"})
