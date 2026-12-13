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

    async def move(self, ref, phone, date_iso, time, *, not_before=None):
        self.calls.append(("move", ref, date_iso, time))
        b = self.store.find(ref, phone)
        if b is None:
            return {"status": "not_found"}
        old = {"date": b["date"], "time": b["time"]}
        r = S.pick_slot(open_slots(self.store, date_iso, 28), date_iso, time, not_before)
        if not r["ok"]:
            return {"status": "taken", "options": r["options"], "ref": b["ref"], "old": old}
        self.store.reschedule(b["ref"], f"{date_iso}T{R.hhmm(S.parse_time_min(time))}")
        return {"status": "moved", "ref": b["ref"], "slot": r["slot"], "old": old}

    async def cancel(self, ref, phone):
        self.calls.append(("cancel", ref))
        b = self.store.find(ref, phone)
        if b is None:
            return {"status": "not_found"}
        old = {"date": b["date"], "time": b["time"]}
        self.store.cancel(b["ref"])
        return {"status": "cancelled", "ref": b["ref"], "old": old}


# ---- Agent Connect / ConversationRelay fakes ------------------------------------------------------
CALLER = "+15555550142"          # 555 numbers only (repo hygiene)
SHOP_NUMBER = "+15555550100"
_ids = iter(range(1, 10**6))


def say(text: str) -> dict:
    return {"type": "text", "text": text}


def tool(_name: str, **args) -> dict:
    return {"type": "tool_calls", "calls": [{"id": f"call_{next(_ids)}", "name": _name, "arguments": json.dumps(args)}]}


def spoken_for(name: str, r: dict) -> list:
    """What a sensible model says after a tool result (default scripted behaviour)."""
    st = r.get("status")
    if name == "find_times":
        if st == "open":
            return [say(f"{r['slot']['say']} is open. Would you like it?")]
        if r.get("options"):
            return [say(f"That one's taken. I have {r['say_options']}. Which works?")]
        return [say("Nothing's open then. Another day?")]
    if name == "book_service" and st == "booked":
        return [say(f"You're all set for {r['when']}. Your confirmation code is {r['confirmation_code']}.")]
    if name == "move_booking" and st == "moved":
        return [say(f"Done, you're moved to {r['when']}.")]
    if name == "cancel_booking" and st == "cancelled":
        return [say("It's cancelled.")]
    if name == "take_message" and st == "taken":
        return [say("Got it, I've passed that on. They'll call you back.")]
    if name == "transfer_call" and st == "failed":
        return [say("Sorry, nobody can pick up. Can I take a message?")]
    return [say(f"Okay ({name}: {st}).")]


class Brain:
    """A scripted LLM 'brain': rules on the caller's words, sensible lines after tool results.

    on_user: list of (keyword, events | fn(messages) -> events), first match wins.
    """

    def __init__(self, on_user, on_tool=None):
        self.on_user, self.on_tool = on_user, on_tool or spoken_for

    def __call__(self, messages):
        last = messages[-1]
        if last["role"] == "user":
            text = (last.get("content") or "").lower()
            for k, v in self.on_user:
                if k in text:
                    return v(messages) if callable(v) else v
            return [say("Sorry, could you say that again?")]
        if last["role"] == "tool":
            name = ""
            for m in reversed(messages):
                for c in m.get("tool_calls") or []:
                    if c["id"] == last["tool_call_id"]:
                        name = c["function"]["name"]
                if name:
                    break
            return self.on_tool(name, json.loads(last["content"]))
        return [say("How can I help?")]


class FakeRelayWS:
    """The ConversationRelay side of the websocket, for Agent Connect's VoiceChannel.handle_websocket."""

    def __init__(self):
        self.sent: list[dict] = []
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.accepted = self.closed = False

    async def accept(self):
        self.accepted = True

    async def receive_json(self):
        from tac.channels.websocket_protocol import WebSocketDisconnectError
        item = await self.inbox.get()
        if item is None:
            raise WebSocketDisconnectError("closed")
        return item

    async def send_text(self, data: str):
        if self.closed:
            from tac.channels.websocket_protocol import WebSocketDisconnectError
            raise WebSocketDisconnectError("closed")
        m = json.loads(data)
        self.sent.append(m)
        if m.get("type") == "end":          # Twilio ends the session when it gets `end`
            self.hang_up()

    async def close(self):
        self.hang_up()

    def hang_up(self):
        if not self.closed:
            self.closed = True
            self.inbox.put_nowait(None)

    def push(self, m: dict):
        self.inbox.put_nowait(m)

    def setup(self, call_sid="CA0001", caller=CALLER, to=SHOP_NUMBER, direction="inbound"):
        self.push({"type": "setup", "sessionId": "VX1", "callSid": call_sid, "from": caller, "to": to,
                   "direction": direction, "accountSid": "ACtest"})

    def say(self, text: str):
        self.push({"type": "prompt", "voicePrompt": text, "lang": "en-US", "last": True})

    def replies(self) -> list[str]:
        """Each finished reply (tokens joined up to a last:true)."""
        out, cur = [], []
        for m in self.sent:
            if m.get("type") == "text":
                cur.append(m.get("token", ""))
                if m.get("last"):
                    if "".join(cur):
                        out.append("".join(cur))
                    cur = []
        return out

    def ends(self) -> list[dict]:
        return [json.loads(m["handoffData"]) for m in self.sent if m.get("type") == "end"]

    def finals(self) -> int:
        return sum(1 for m in self.sent if m.get("type") == "text" and m.get("last"))


class FakeTwilio:
    """twilio.rest.Client stand-in: records calls.create / messages.create / calls(sid).update."""

    def __init__(self):
        self.created_calls: list[dict] = []
        self.messages_sent: list[dict] = []
        self.updates: list[tuple] = []
        outer = self

        class _Calls:
            def create(self, **kw):
                outer.created_calls.append(kw)
                return type("Call", (), {"sid": f"CAout{len(outer.created_calls):04d}"})()

            def __call__(self, sid):
                class _One:
                    def update(self_inner, **kw):
                        outer.updates.append((sid, kw))
                return _One()

        class _Messages:
            def create(self, **kw):
                outer.messages_sent.append(kw)
                return type("Msg", (), {"sid": f"SMfake{len(outer.messages_sent):04d}"})()

        self.calls, self.messages = _Calls(), _Messages()


class FakeSms:
    def __init__(self):
        self.sent: list[tuple[str, str]] = []

    async def send(self, to, body):
        self.sent.append((to, body))
        return f"SMfake{len(self.sent)}"


def relay_config(**kw):
    from agent.config import Config
    base = dict(public_base_url="https://bayline.example.com", twilio_auth_token="test-token",
                twilio_account_sid="ACtest", twilio_api_key="SKtest", twilio_api_secret="secret-test",
                twilio_phone_number=SHOP_NUMBER, sms_enabled=True, memory_dir="",
                dept_sales_number="+15555550111", dept_service_number="+15555550112",
                dept_service_manager_number="+15555550113", idle_timeout_ms=60000)
    base.update(kw)
    return Config(**base)


def receptionist(store=None, brain=None, booking=None, delay=0.0, **cfg):
    """A Receptionist on real Agent Connect classes, with fakes for the LLM, texts and Twilio REST."""
    from agent.agent_connect import Receptionist
    from agent.llm import ScriptedLLM
    from agent.memory import CustomerMemory
    store = store or make_store()
    rx = Receptionist(relay_config(**cfg), booking or StoreBooking(store),
                      ScriptedLLM(brain or Brain([]), delay=delay), memory=CustomerMemory(None),
                      sms=FakeSms(), now_fn=lambda: NOW, twilio_client=FakeTwilio(),
                      reporter=_collect_reports)
    rx.store = store
    return rx


REPORTS: list[dict] = []


async def _collect_reports(report):
    REPORTS.append(report)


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
