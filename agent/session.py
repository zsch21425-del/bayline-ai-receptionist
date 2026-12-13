"""One phone call: the receptionist's tool logic, guards and timers. Transport-agnostic.

Behaviours enforced in code (not only in the prompt):
  - check before offering: book_service refuses any (date, time) that find_times did not return on
    this call (status check_first)
  - never offer a closed day: every option comes from the driver's hours-filtered results
  - nearest 3 when a slot is taken, never a silent different time
  - caps per call on lookups, bookings and failures; a second tool job while one runs gets busy
  - absolute call timer and idle hang-up (cost guards)
The prompt adds: AI disclosure, transfer in the same turn, "anything else?" before goodbye.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

from booking import slots as S

from . import dates as D
from . import departments as DEP
from . import tools as T
from .config import Config
from .transports.base import Event, SessionSetup, Transport

log = logging.getLogger("agent.session")
PROMPT = (Path(__file__).resolve().parent / "prompt.md").read_text()
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(\.[A-Za-z0-9\-]+)+$")
KEYTERMS = ["Bayline", "Bayline Auto Care", "check engine", "brake inspection", "oil change", "alignment"]
TIME_LIMIT_LINE = "We're about out of time on this call. Someone from the shop will call you back. Goodbye."
IDLE_LINE = "I'll let you go for now. Someone from the shop will call you back. Goodbye."
NO_TRANSFER = "No manager can pick up right now. Say so, take a message (name, best number, what it's about), and say a manager will call them back."
NO_DEPT = ("Nobody in {label} can take calls on this line right now. Say so, take a message (name, best number, what "
           "it's about), call take_message, and say they'll call back.")
def norm_ref(raw) -> str:
    """'BAC-12345', 'bac 12345', 'B-A-C, 1-2-3-4-5', '12345' -> 'BAC-12345'; anything else -> ''."""
    digits = re.sub(r"\D", "", str(raw or ""))
    return f"BAC-{digits}" if len(digits) == 5 else ""


def shop_now(cfg: Config) -> datetime:
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(cfg.shop_tz)).replace(tzinfo=None)
    except Exception:  # noqa: BLE001
        return datetime.now()


def speakable_number(n: str) -> str:
    d = re.sub(r"\D", "", n or "")
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    return "-".join(d)


def caller_line(caller_id: str | None) -> str:
    if caller_id:
        return (f"caller ID shows {speakable_number(caller_id)}. Don't ask them to recite a number. Ask: \"Is the "
                "number you're calling from the best one to reach you?\" Only if they say no, ask for the better "
                "number and read it back digit by digit.")
    return "caller ID isn't available. Ask for the best number to reach them and read it back digit by digit."


def build_instructions(cfg: Config, caller_id: str | None, now: datetime) -> str:
    return (PROMPT.replace("{{SHOP_NAME}}", cfg.shop_name)
            .replace("{{TODAY_BLOCK}}", D.today_block(now.date()))
            .replace("{{CALLER_LINE}}", caller_line(caller_id)))


def setup_for(cfg: Config, caller_id: str | None, now: datetime) -> SessionSetup:
    return SessionSetup(instructions=build_instructions(cfg, caller_id, now), tools=T.ALL_TOOLS,
                        greeting=cfg.greeting, voice=cfg.voice, keyterms=KEYTERMS,
                        idle_timeout_ms=cfg.idle_timeout_ms)


def _clean(s, n=120) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()[:n]


class CallSession:
    MAX_LOOKUPS = 8
    MAX_BOOKINGS = 4
    MAX_FAILURES = 2

    def __init__(self, cfg: Config, booking, transport: Transport, caller_id: str | None = None,
                 call_id: str = "", now_fn=None, reporter=None, notify=None, handoffs=None,
                 known_bookings: list[dict] | None = None, channel: str = "voice"):
        self.cfg, self.booking, self.t = cfg, booking, transport
        self.notify = notify                # async fn(kind, **data): live screen, texts, memory
        self.handoffs = handoffs            # departments.HandoffStore (Agent Connect path)
        self.known = list(known_bookings or [])   # this caller's bookings from memory
        self.channel = channel
        self.moves: list[dict] = []
        self.cancels: list[dict] = []
        self.messages: list[dict] = []
        self.handoff = None
        self.caller_id, self.call_id = caller_id, call_id
        self.now_fn = now_fn or (lambda: shop_now(cfg))
        self.reporter = reporter
        self.transcript: list[dict] = []
        self.lookups: list[dict] = []
        self.bookings: list[dict] = []
        self.offered: list[dict] = []       # every {date, time} find_times/book returned on this call
        self.failures = 0
        self.inflight = False
        self.transfer_info: dict | None = None
        self.ended_by = "caller hung up"
        self.started = time.time()
        self.idle_count = 0
        self.last_assistant = ""
        self.closing = False
        self.tasks: set[asyncio.Task] = set()

    # ---- helpers ---------------------------------------------------------------------
    def speech_wait(self, text: str) -> float:
        if getattr(self.t, "plays_out", False):   # Twilio finishes speaking before it acts on `end`
            return 0.0
        return min(12.0, len((text or "").split()) * self.cfg.speech_seconds_per_word)

    async def _notify(self, kind: str, **data):
        if self.notify is None:
            return
        try:
            await self.notify(kind, **data)
        except Exception as e:  # noqa: BLE001
            log.warning("call %s notify %s failed: %s", self.call_id, kind, type(e).__name__)

    def _caller_digits(self, a: dict | None = None) -> str:
        phone = re.sub(r"\D", "", str((a or {}).get("phone") or "")) or re.sub(r"\D", "", self.caller_id or "")
        return phone[1:] if len(phone) == 11 and phone.startswith("1") else phone

    def _pick_ref(self, a: dict) -> str:
        ref = norm_ref(a.get("ref"))
        if ref:
            return ref
        up = [b for b in self.known if b.get("status") == "confirmed"]
        return up[0]["ref"] if len(up) == 1 else ""

    def _slot_from(self, a: dict, today) -> tuple[dict | None, list[str]]:
        missing = []
        tm = D.normalize_time(a.get("time"))
        d = D.resolve_date(a.get("date"), today)
        if d is None and tm:
            hit = [o for o in self.offered if o["time"] == tm]
            d = D.resolve_date(hit[0]["date"], today) if len(hit) == 1 else None
        if not tm:
            missing.append("the time they picked")
        if d is None:
            missing.append("the day they picked")
        return ({"date": d.isoformat(), "time": tm} if not missing else None), missing

    def done_so_far(self) -> list[str]:
        out = []
        for b in self.bookings:
            if b["status"] == "booked":
                out.append(f"booked {b['service']} for {D.slot_words(b['slot'])} ({b['ref']})")
        for m in self.moves:
            out.append(f"moved {m['ref']} to {D.slot_words(m['slot'])}")
        for c in self.cancels:
            out.append(f"cancelled {c['ref']}")
        if not out and self.lookups:
            x = self.lookups[-1]
            out.append(f"checked open times for {D.day_words(x['date'])}")
        return out

    def _remember(self, options):
        for o in options or []:
            k = {"date": o["date"], "time": o["time"]}
            if k not in self.offered:
                self.offered.append(k)

    # ---- tools -------------------------------------------------------------------------
    async def find_times(self, a: dict) -> dict:
        if self.inflight:
            return T.times_result({"status": "busy"})
        if self.failures >= self.MAX_FAILURES or len(self.lookups) >= self.MAX_LOOKUPS:
            return T.times_result({"status": "failed"})
        now = self.now_fn()
        today = now.date()
        service, problem = _clean(a.get("service")), _clean(a.get("problem"), 400)
        missing = [] if (service or problem) else ["what's going on with the car"]
        raw = _clean(a.get("date")).lower()
        d = today if raw in D.SOONEST else D.resolve_date(raw, today)
        if d is None:
            missing.append("the day they'd like")
        tm = D.normalize_time(a.get("time")) if a.get("time") else None
        if a.get("time") and not tm:
            missing.append("the time they'd like")
        if missing:
            return T.times_result({"status": "need_info", "missing": missing})
        d = max(d, today)
        if d > today + timedelta(days=S.MAX_DAYS_AHEAD):
            return T.times_result({"status": "too_far"})
        part = _clean(a.get("part")).lower()
        after = D.normalize_time(a.get("after")) if a.get("after") else None
        not_before = (now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
        self.inflight = True
        try:
            res = await self.booking.find_times(service or "General Repair Request", d.isoformat(), tm,
                                                part=part if part in ("morning", "afternoon") else None,
                                                after=after, not_before=not_before, problem=problem)
        except Exception as e:  # noqa: BLE001
            res = {"status": "failed", "reason": type(e).__name__}
        finally:
            self.inflight = False
        if res.get("status") == "failed":
            self.failures += 1
        self._remember(res.get("options"))
        self.lookups.append({"status": res.get("status"), "date": d.isoformat(), "time": tm,
                             "options": res.get("options") or [], "service": res.get("service", "")})
        log.info("call %s find_times -> %s (%d options, %s ms)", self.call_id, res.get("status"),
                 len(res.get("options") or []), res.get("elapsed_ms", "-"))
        return T.times_result(res)

    async def book_service(self, a: dict) -> dict:
        if self.inflight:
            return T.book_result({"status": "busy"})
        if self.failures >= self.MAX_FAILURES or len(self.bookings) >= self.MAX_BOOKINGS:
            return T.book_result({"status": "failed"})
        today = self.now_fn().date()
        missing = []
        service, problem = _clean(a.get("service")), _clean(a.get("problem"), 400)
        if not service and not problem:
            missing.append("what's going on with the car")
        tm = D.normalize_time(a.get("time"))
        d = D.resolve_date(a.get("date"), today)
        if d is None and tm:   # the model dropped the date: use the offered option with that time
            hit = [o for o in self.offered if o["time"] == tm]
            d = D.resolve_date(hit[0]["date"], today) if len(hit) == 1 else None
        if not tm:
            missing.append("the time they picked")
        if d is None:
            missing.append("the day they picked")
        first, last = _clean(a.get("first_name"), 40), _clean(a.get("last_name"), 40)
        if not first:
            missing.append("their first name")
        if not last:
            missing.append("their last name")
        phone = re.sub(r"\D", "", str(a.get("phone") or "")) or re.sub(r"\D", "", self.caller_id or "")
        if len(phone) == 11 and phone.startswith("1"):
            phone = phone[1:]
        if len(phone) != 10:
            missing.append("the best phone number")
        email = re.sub(r"\s+", "", str(a.get("email") or "")).rstrip(".")
        if email and not EMAIL_RE.match(email):
            missing.append("their email spelled out (or skip the email)")
        if missing:
            return T.book_result({"status": "need_info", "missing": missing})
        slot = {"date": d.isoformat(), "time": tm}
        if slot not in self.offered:
            ok, why = S.check_hours(slot["date"], tm)
            return T.book_result({"status": "outside_hours", "reason": why} if not ok else {"status": "check_first"})
        v = a.get("vehicle") if isinstance(a.get("vehicle"), dict) else {}
        vehicle = {k: _clean(v.get(k), 30) for k in ("year", "make", "model") if v.get(k)}
        customer = {"first_name": first, "last_name": last, "phone": phone, "email": email}
        self.inflight = True
        try:
            res = await self.booking.book(service or "General Repair Request", slot["date"], tm, customer,
                                          problem=problem, vehicle=vehicle)
        except Exception as e:  # noqa: BLE001
            res = {"status": "failed", "reason": type(e).__name__}
        finally:
            self.inflight = False
        if res.get("status") == "failed":
            self.failures += 1
        if res.get("status") == "taken":
            self.offered = [o for o in self.offered if o != slot]
            self._remember(res.get("options"))
        self.bookings.append({"status": res.get("status"), "slot": slot, "ref": res.get("ref", ""),
                              "service": res.get("service", service), "customer": customer, "vehicle": vehicle,
                              "problem": problem, "screenshot": res.get("screenshot", "")})
        log.info("call %s book_service -> %s (%s ms)", self.call_id, res.get("status"), res.get("elapsed_ms", "-"))
        if res.get("status") == "booked":
            b = {"ref": res.get("ref", ""), "date": slot["date"], "time": tm, "service": res.get("service", service),
                 "status": "confirmed"}
            self.known = [k for k in self.known if k["ref"] != b["ref"]] + [b]
            await self._notify("booked", booking=b, customer=customer)
        return T.book_result(res)

    async def move_booking(self, a: dict) -> dict:
        if self.inflight:
            return T.move_result({"status": "busy"})
        if self.failures >= self.MAX_FAILURES or len(self.moves) >= self.MAX_BOOKINGS:
            return T.move_result({"status": "failed"})
        slot, missing = self._slot_from(a, self.now_fn().date())
        ref = self._pick_ref(a)
        if not ref:
            missing.append("which appointment (the confirmation code)")
        phone = self._caller_digits(a)
        if len(phone) != 10:
            missing.append("the phone number the appointment was booked with")
        if missing:
            return T.move_result({"status": "need_info", "missing": missing})
        if slot not in self.offered:
            ok, why = S.check_hours(slot["date"], slot["time"])
            return T.move_result({"status": "outside_hours", "reason": why} if not ok else {"status": "check_first"})
        self.inflight = True
        try:
            res = await self.booking.move(ref, phone, slot["date"], slot["time"],
                                          not_before=(self.now_fn() + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"))
        except Exception as e:  # noqa: BLE001
            res = {"status": "failed", "reason": type(e).__name__}
        finally:
            self.inflight = False
        st = res.get("status")
        if st == "failed":
            self.failures += 1
        if st == "taken":
            self.offered = [o for o in self.offered if o != slot]
            self._remember(res.get("options"))
        log.info("call %s move_booking -> %s", self.call_id, st)
        if st == "moved":
            prev = next((k for k in self.known if k["ref"] == ref), {})
            b = {**prev, "ref": ref, "date": slot["date"], "time": slot["time"], "status": "confirmed"}
            b.setdefault("service", "your appointment")
            self.known = [k for k in self.known if k["ref"] != ref] + [b]
            self.moves.append({"ref": ref, "slot": slot, "old": res.get("old") or {}})
            await self._notify("moved", booking=b, old=res.get("old") or {})
        return T.move_result(res)

    async def cancel_booking(self, a: dict) -> dict:
        if self.inflight:
            return T.cancel_result({"status": "busy"})
        if self.failures >= self.MAX_FAILURES or len(self.cancels) >= self.MAX_BOOKINGS:
            return T.cancel_result({"status": "failed"})
        ref, phone = self._pick_ref(a), self._caller_digits(a)
        missing = ([] if ref else ["which appointment (the confirmation code)"]) + (
            [] if len(phone) == 10 else ["the phone number the appointment was booked with"])
        if missing:
            return T.cancel_result({"status": "need_info", "missing": missing})
        self.inflight = True
        try:
            res = await self.booking.cancel(ref, phone)
        except Exception as e:  # noqa: BLE001
            res = {"status": "failed", "reason": type(e).__name__}
        finally:
            self.inflight = False
        if res.get("status") == "failed":
            self.failures += 1
        log.info("call %s cancel_booking -> %s", self.call_id, res.get("status"))
        if res.get("status") == "cancelled":
            prev = next((k for k in self.known if k["ref"] == ref), {})
            old = res.get("old") or {"date": prev.get("date", ""), "time": prev.get("time", "")}
            b = {**prev, "ref": ref, "date": old.get("date", ""), "time": old.get("time", ""), "status": "cancelled"}
            b.setdefault("service", "your appointment")
            self.known = [k for k in self.known if k["ref"] != ref]
            self.cancels.append({"ref": ref, "old": old})
            await self._notify("cancelled", booking=b)
        return T.cancel_result(res)

    async def transfer_call(self, a: dict) -> dict | None:
        """Warm transfer to an allow-listed department (Agent Connect path: <Dial> + whisper)."""
        dept = DEP.normalize(a.get("department"))
        if dept is None:
            return {"status": "error", "detail": "Unknown department. Use service, sales, parts, service_manager or sales_manager."}
        label = DEP.DEPARTMENTS[dept]
        self.transfer_info = {"reason": _clean(a.get("reason"), 200), "caller_name": _clean(a.get("caller_name"), 60),
                              "mood": _clean(a.get("mood"), 20).lower(), "result": "pending", "department": dept,
                              "at": self.now_fn().strftime("%I:%M %p").lstrip("0")}
        number = DEP.directory(self.cfg).get(dept)
        if not number:
            self.transfer_info["result"] = "department not configured"
            return {"status": "failed", "detail": NO_DEPT.format(label=label)}
        h = None
        if self.handoffs is not None:
            h = self.handoffs.create(department=dept, number=number, caller=self.caller_id or "",
                                     caller_name=self.transfer_info["caller_name"], reason=self.transfer_info["reason"],
                                     mood=self.transfer_info["mood"] or "calm", done=self.done_so_far(),
                                     note=_clean(a.get("summary"), 300), call_sid=self.call_id)
            self.handoff = h
            await self._notify("handoff", handoff=h)
        await asyncio.sleep(self.speech_wait(self.last_assistant))
        ok, detail = await self.t.transfer(f"tel:{number}", context={"handoff": h, "department": dept})
        self.transfer_info["result"] = "connecting" if ok and h else ("connected" if ok else f"failed ({detail})")
        if ok:
            self.ended_by = f"transferred to {DEP.SHORT[dept]}"
            self.transcript.append({"role": "system", "text": f"[transferring to {DEP.SHORT[dept]}]"})
            return None
        self.transcript.append({"role": "system", "text": f"[transfer failed: {detail}]"})
        return {"status": "failed", "detail": NO_DEPT.format(label=label)}

    async def take_message(self, a: dict) -> dict:
        dept = DEP.normalize(a.get("department")) or "service"
        msg = {"department": dept, "name": _clean(a.get("name"), 60), "message": _clean(a.get("message"), 400),
               "callback": re.sub(r"\D", "", str(a.get("callback_number") or "")) or self._caller_digits(),
               "at": self.now_fn().strftime("%I:%M %p").lstrip("0")}
        if not msg["message"]:
            return {"status": "need_info", "missing": "what the message is about",
                    "next": "Ask what it's about, then call take_message again."}
        self.messages.append(msg)
        await self._notify("message", message=msg)
        return {"status": "taken", "next": (f"Say you've passed the message to {DEP.DEPARTMENTS[dept]} and they'll call "
                                             "back. Offer a callback time if they want one, then ask if there's anything else.")}

    async def transfer(self, a: dict) -> dict | None:
        self.transfer_info = {"reason": _clean(a.get("reason"), 200), "caller_name": _clean(a.get("caller_name"), 60),
                              "mood": _clean(a.get("mood"), 20).lower(), "result": "pending",
                              "at": self.now_fn().strftime("%I:%M %p").lstrip("0")}
        if not self.cfg.transfer_target:
            self.transfer_info["result"] = "no transfer target configured"
            return {"status": "failed", "detail": NO_TRANSFER}
        await asyncio.sleep(self.speech_wait(self.last_assistant))
        ok, detail = await self.t.transfer(self.cfg.transfer_target)
        self.transfer_info["result"] = "connected" if ok else f"failed ({detail})"
        if ok:
            self.ended_by = "transferred to a manager"
            self.transcript.append({"role": "system", "text": "[call transferred to a manager]"})
            return None
        self.transcript.append({"role": "system", "text": f"[transfer failed: {detail}]"})
        return {"status": "failed", "detail": NO_TRANSFER}

    async def run_tool(self, name: str, args: dict) -> dict | None:
        """Execute one tool. None = no result to send (call ended or transferred)."""
        if name == "find_times":
            return await self.find_times(args)
        if name == "book_service":
            return await self.book_service(args)
        if name == "transfer_to_manager":
            return await self.transfer(args)
        if name == "move_booking":
            return await self.move_booking(args)
        if name == "cancel_booking":
            return await self.cancel_booking(args)
        if name == "transfer_call":
            return await self.transfer_call(args)
        if name == "take_message":
            return await self.take_message(args)
        if name == "end_call":
            await asyncio.sleep(self.speech_wait(self.last_assistant) + 0.5 * bool(self.cfg.speech_seconds_per_word))
            await self.end("assistant ended the call")
            return None
        return {"status": "error", "detail": "unknown tool"}

    async def on_tool_call(self, ev: Event):
        try:
            args = json.loads(ev.arguments or "{}")
        except ValueError:
            args = {}
        result = await self.run_tool(ev.name, args if isinstance(args, dict) else {})
        if result is not None and not self.closing:
            await self.t.send_tool_result(ev.call_id, result)

    # ---- call lifecycle --------------------------------------------------------------------
    async def end(self, reason: str):
        if self.closing:
            return
        self.closing = True
        self.ended_by = reason
        await self.t.hangup(reason)

    async def say_and_end(self, line: str, reason: str):
        await self.t.say(line)
        self.transcript.append({"role": "assistant", "text": line})
        await asyncio.sleep(self.speech_wait(line))
        await self.end(reason)

    async def _max_timer(self):
        await asyncio.sleep(max(0, self.cfg.max_call_seconds - 20))
        await self.say_and_end(TIME_LIMIT_LINE, "time limit")

    def handle_sync(self, ev: Event):
        """Transcript bookkeeping (used directly by the Agent Connect conversation loop)."""
        if ev.kind == "assistant_text":
            self.last_assistant = ev.text
            self.transcript.append({"role": "assistant", "text": ev.text})
        elif ev.kind == "caller_text":
            self.idle_count = 0
            self.transcript.append({"role": "caller", "text": ev.text})

    async def handle(self, ev: Event):
        if ev.kind in ("assistant_text", "caller_text"):
            self.handle_sync(ev)
        elif ev.kind == "speech_started":
            self.idle_count = 0
        elif ev.kind == "idle":
            self.idle_count += 1
            if self.idle_count >= self.cfg.idle_hangup_after:
                self._spawn(self.say_and_end(IDLE_LINE, "caller silent"))
        elif ev.kind == "tool_call":
            self._spawn(self.on_tool_call(ev))
        elif ev.kind == "error":
            log.warning("call %s transport error: %s", self.call_id, ev.text)

    def _spawn(self, coro):
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def start_timer(self) -> asyncio.Task:
        self.timer = asyncio.create_task(self._max_timer())
        return self.timer

    async def finish(self) -> dict:
        """Wait for loose tool tasks, build the summary and deliver it. Returns the report dict."""
        t = getattr(self, "timer", None)
        if t:
            t.cancel()
        if self.tasks:
            await asyncio.wait(set(self.tasks), timeout=100)
        from .report import build_report
        report = build_report(self)
        if self.reporter is not None:
            try:
                await self.reporter(report)
            except Exception as e:  # noqa: BLE001
                log.error("report delivery failed: %s", type(e).__name__)
        return report

    async def run(self) -> dict:
        """Drive the call to the end, then deliver the summary. Returns the report dict."""
        timer = None
        try:
            await self.t.start(setup_for(self.cfg, self.caller_id, self.now_fn()))
            timer = asyncio.create_task(self._max_timer())
            async for ev in self.t.events():
                if ev.kind == "closed":
                    break
                await self.handle(ev)
        except Exception as e:  # noqa: BLE001
            log.error("call %s failed: %s", self.call_id, type(e).__name__)
            if not self.closing:
                try:
                    await self.t.hangup("error")
                except Exception:  # noqa: BLE001
                    pass
        finally:
            if timer:
                timer.cancel()
            if self.tasks:   # a transfer can still be resolving when the session closes
                await asyncio.wait(set(self.tasks), timeout=100)
        from .report import build_report
        report = build_report(self)
        if self.reporter is not None:
            try:
                await self.reporter(report)
            except Exception as e:  # noqa: BLE001
                log.error("report delivery failed: %s", type(e).__name__)
        return report
