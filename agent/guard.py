"""Anti-abuse for a public demo line (Twilio's hackathon resources warn about toll abuse).

  - per-caller call rate (per hour + per day) and a total calls-per-day cap
  - max concurrent calls, max call length (timer in CallSession), idle hang-up
  - texts: per-number rate; callbacks: per-number per-day, only to known customers
  - blocked numbers; transfers only to the allow-listed department numbers (agent/departments.py)
In-memory sliding windows: a restart resets them, which is fine for a demo line.
"""
from __future__ import annotations

import time
from collections import defaultdict

from .memory import phone_key

HOUR, DAY = 3600, 86400


class Guard:
    def __init__(self, cfg, clock=time.time):
        self.cfg, self.clock = cfg, clock
        self.hits: dict[str, list[float]] = defaultdict(list)
        self.active_calls: set[str] = set()
        self.blocked = {phone_key(n) for n in (cfg.blocked_numbers or "").split(",") if phone_key(n)}

    def _count(self, key: str, window: int) -> int:
        now = self.clock()
        self.hits[key] = [t for t in self.hits[key] if now - t < DAY]
        return sum(1 for t in self.hits[key] if now - t < window)

    def _hit(self, key: str):
        self.hits[key].append(self.clock())

    def allow_call(self, caller: str | None, call_sid: str = "") -> tuple[bool, str]:
        k = phone_key(caller) or "anonymous"
        if k in self.blocked:
            return False, "blocked"
        self.active_calls = {c for c in self.active_calls if c}
        if len(self.active_calls) >= self.cfg.max_concurrent_calls:
            return False, "busy"
        if self._count("calls:total", DAY) >= self.cfg.calls_per_day_total:
            return False, "daily cap"
        if self._count(f"call:{k}", HOUR) >= self.cfg.calls_per_caller_per_hour:
            return False, "caller hourly limit"
        if self._count(f"call:{k}", DAY) >= self.cfg.calls_per_caller_per_day:
            return False, "caller daily limit"
        self._hit("calls:total")
        self._hit(f"call:{k}")
        if call_sid:
            self.active_calls.add(call_sid)
        return True, ""

    def call_ended(self, call_sid: str):
        self.active_calls.discard(call_sid)

    def allow_sms(self, number: str | None) -> bool:
        k = phone_key(number)
        if not k or k in self.blocked:
            return False
        if self._count(f"sms:{k}", HOUR) >= self.cfg.sms_per_number_per_hour:
            return False
        self._hit(f"sms:{k}")
        return True

    def allow_callback(self, number: str | None) -> bool:
        k = phone_key(number)
        if not k or k in self.blocked:
            return False
        if self._count(f"cb:{k}", DAY) >= self.cfg.callbacks_per_number_per_day:
            return False
        self._hit(f"cb:{k}")
        return True


BUSY_LINE = ("Thanks for calling Bayline Auto Care. Our AI assistant is helping other callers right now, "
             "or this number has called a lot today. Please try again a little later. Goodbye.")
