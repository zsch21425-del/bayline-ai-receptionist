"""Shared test fixtures: a frozen-clock scheduler, a browser check, fakes for the realtime model."""
from __future__ import annotations

import asyncio
import json
import tempfile
from datetime import date, datetime, timedelta

from booking import slots as S
from scheduler import rules as R
from scheduler.server import serve_in_thread
from scheduler.store import Store

NOW = datetime(2027, 1, 4, 8, 0)          # Monday 8:00 AM, shop time
SEED = "bayline"


def make_store(seed: str = SEED, now: datetime = NOW) -> Store:
    return Store(tempfile.mkdtemp(prefix="bayline-test-"), seed, lambda: now)


def start_scheduler(store: Store | None = None):
    store = store or make_store()
    srv, url = serve_in_thread(store)
    return store, srv, url


def open_slots(store: Store, start: str, days: int) -> list[dict]:
    """Open slots as the driver reads them ({date, min, time})."""
    out = []
    for o in store.open_slots(date.fromisoformat(start), days):
        m = S.parse_time_min(o["time"])
        out.append({"date": o["date"], "min": m, "time": S.fmt_min(m)})
    return out


def find_slot(store: Store, state: str, d: date, weekday_only=True):
    """First slot on/after d with the given state ('open' / 'taken')."""
    for i in range(40):
        day = d + timedelta(days=i)
        if not R.is_open_day(day) or (weekday_only and day.weekday() == 5):
            continue
        for s in store.day(day):
            if s["state"] == state:
                return day.isoformat(), s["time"]
    raise AssertionError(f"no {state} slot found")


_BROWSER = None


def browser_available() -> bool:
    global _BROWSER
    if _BROWSER is None:
        async def probe():
            from booking.driver import BookingDriver
            d = BookingDriver("http://127.0.0.1:1")
            await d.start()
            await d.close()
        try:
            asyncio.run(probe())
            _BROWSER = True
        except Exception:  # noqa: BLE001
            _BROWSER = False
    return _BROWSER


class StoreBooking:
    """Booking backend straight on a scheduler Store (no browser): same decisions as the driver."""

    def __init__(self, store: Store):
        self.store = store
        self.calls: list[tuple] = []

    async def find_times(self, service, date_iso, time=None, *, part=None, after=None, not_before=None,
                         problem="", vehicle=None, n=3):
        self.calls.append(("find_times", service, date_iso, time))
        seen = open_slots(self.store, date_iso, 28)
        return {**S.times_answer(seen, date_iso, time, part, after, not_before, n), "service": service}

    async def book(self, service, date_iso, time, customer, *, problem="", vehicle=None, not_before=None):
        self.calls.append(("book", service, date_iso, time))
        seen = open_slots(self.store, date_iso, 28)
        r = S.pick_slot(seen, date_iso, time, not_before)
        if not r["ok"]:
            return {"status": "outside_hours" if r.get("outside_hours") else "taken", "options": r["options"],
                    "reason": r.get("reason", "")}
        m = S.parse_time_min(time)
        draft = {"services": ["general"], "slot": f"{date_iso}T{R.hhmm(m)}", "notes": problem}
        b = self.store.book(draft, customer)
        return {"status": "booked", "ref": b["ref"], "slot": r["slot"], "service": service}


class FakeWS:
    """Stands in for the xAI realtime websocket: tests push model events, read what we sent."""

    def __init__(self):
        self.sent: list[dict] = []
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.closed = False

    async def send(self, raw: str):
        self.sent.append(json.loads(raw))

    async def close(self):
        if not self.closed:
            self.closed = True
            await self.inbox.put(None)

    def push(self, ev: dict):
        self.inbox.put_nowait(json.dumps(ev))

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self.inbox.get()
        if item is None:
            raise StopAsyncIteration
        return item

    def of_type(self, t: str) -> list[dict]:
        return [m for m in self.sent if m.get("type") == t]

    def tool_outputs(self) -> list[dict]:
        return [json.loads(m["item"]["output"]) for m in self.of_type("conversation.item.create")
                if m["item"].get("type") == "function_call_output"]


class FakeRest:
    def __init__(self, refer_status: int = 200):
        self.refer_status = refer_status
        self.refers: list[tuple] = []
        self.hangups: list[str] = []
        self.ws: FakeWS | None = None

    async def refer(self, call_id, target):
        self.refers.append((call_id, target))
        if self.refer_status == 200 and self.ws:
            await self.ws.close()   # the caller has left the AI session
        return self.refer_status, ""

    async def hangup(self, call_id):
        self.hangups.append(call_id)
        return 200


def fake_connect(ws: FakeWS):
    async def connect(url, **kw):
        ws.url, ws.headers = url, kw.get("additional_headers")
        return ws
    return connect


async def wait_until(cond, timeout=5.0):
    t = 0.0
    while not cond():
        await asyncio.sleep(0.01)
        t += 0.01
        if t > timeout:
            raise AssertionError("timed out waiting")
