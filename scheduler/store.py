"""Bookings + availability for the scheduler. Bookings persist to <data_dir>/bookings.json."""
from __future__ import annotations

import json
import secrets
import threading
from datetime import date, datetime, timedelta
from pathlib import Path

from . import rules as R


class SlotTaken(Exception):
    pass


class BadSlot(Exception):
    pass


class Store:
    def __init__(self, data_dir: str | Path, seed: str = "bayline", now_fn=None):
        self.dir = Path(data_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.file = self.dir / "bookings.json"
        self.seed = seed
        self.now_fn = now_fn or datetime.now
        self.lock = threading.Lock()
        self.drafts: dict[str, dict] = {}
        self.manage: dict[str, dict] = {}     # "manage my booking" sessions: token -> {ref, slot}
        self.bookings: list[dict] = json.loads(self.file.read_text()) if self.file.exists() else []

    # ---- time ---------------------------------------------------------------
    def now(self) -> datetime:
        return self.now_fn()

    def today(self) -> date:
        return self.now().date()

    def in_window(self, d: date) -> bool:
        lo, hi = R.window(self.today())
        return lo <= d <= hi

    # ---- availability ---------------------------------------------------------
    def _booked(self, d: date, m: int) -> bool:
        key = f"{d.isoformat()}T{R.hhmm(m)}"
        return any(b["slot"] == key and b["status"] == "confirmed" for b in self.bookings)

    def slot_state(self, d: date, m: int) -> str:
        """open | taken | past | closed"""
        if R.check_start(d, m) or not self.in_window(d):
            return "closed"
        if datetime.combine(d, datetime.min.time()) + timedelta(minutes=m) <= self.now():
            return "past"
        if self._booked(d, m) or R.seeded_taken(d, m, self.seed):
            return "taken"
        return "open"

    def day(self, d: date) -> list[dict]:
        return [{"min": m, "time": R.fmt_min(m), "value": f"{d.isoformat()}T{R.hhmm(m)}",
                 "state": self.slot_state(d, m)} for m in R.day_start_mins(d)]

    def open_slots(self, start: date, days: int) -> list[dict]:
        out = []
        for i in range(days):
            d = start + timedelta(days=i)
            out += [{"date": d.isoformat(), "time": s["time"]} for s in self.day(d) if s["state"] == "open"]
        return out

    # ---- drafts (one in-progress appointment per browser cookie) ----------------
    def new_draft(self) -> str:
        did = secrets.token_urlsafe(12)
        with self.lock:
            if len(self.drafts) > 500:
                self.drafts.pop(next(iter(self.drafts)))
            self.drafts[did] = {"services": [], "notes": "", "vehicle": {}, "slot": ""}
        return did

    def draft(self, did: str | None) -> dict | None:
        return self.drafts.get(did or "")

    # ---- booking ---------------------------------------------------------------
    @staticmethod
    def parse_slot(value: str) -> tuple[date, int]:
        try:
            ds, ts = str(value).split("T")
            d, m = date.fromisoformat(ds), R.parse_hhmm(ts)
        except ValueError as e:
            raise BadSlot(str(value)) from e
        if m is None:
            raise BadSlot(str(value))
        return d, m

    def book(self, draft: dict, contact: dict) -> dict:
        d, m = self.parse_slot(draft.get("slot", ""))
        with self.lock:
            state = self.slot_state(d, m)
            if state != "open":
                raise SlotTaken(state)
            used = {x["ref"] for x in self.bookings}
            ref = ""
            while not ref or ref in used:   # digits only: easy to read out on the phone
                ref = f"BAC-{secrets.randbelow(90000) + 10000}"
            b = {
                "ref": ref,
                "slot": f"{d.isoformat()}T{R.hhmm(m)}",
                "date": d.isoformat(),
                "time": R.fmt_min(m),
                "services": [R.SERVICE_BY_ID[s]["name"] for s in draft.get("services", []) if s in R.SERVICE_BY_ID],
                "notes": draft.get("notes", ""),
                "vehicle": draft.get("vehicle", {}),
                "customer": {k: str(contact.get(k, "")).strip()[:120] for k in ("first_name", "last_name", "phone", "email")},
                "status": "confirmed",
                "created_at": self.now().isoformat(timespec="seconds"),
            }
            self.bookings.append(b)
            self._save()
        return b

    def _save(self):
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.bookings, indent=2))
        tmp.replace(self.file)

    # ---- manage an existing booking (change time / cancel) ---------------------------
    @staticmethod
    def _digits(s) -> str:
        d = "".join(ch for ch in str(s or "") if ch.isdigit())
        return d[1:] if len(d) == 11 and d.startswith("1") else d

    def find(self, ref: str, phone: str) -> dict | None:
        """A confirmed booking by confirmation code + the phone number it was booked with."""
        ref = str(ref or "").strip().upper().replace(" ", "")
        if ref and not ref.startswith("BAC-") and ref[3:4] != "-":
            ref = "BAC-" + ref.removeprefix("BAC")
        want = self._digits(phone)
        for b in self.bookings:
            if b["ref"] == ref and b["status"] == "confirmed" and want and self._digits(b["customer"]["phone"]) == want:
                return b
        return None

    def new_manage(self, ref: str) -> str:
        tok = secrets.token_urlsafe(12)
        with self.lock:
            if len(self.manage) > 500:
                self.manage.pop(next(iter(self.manage)))
            self.manage[tok] = {"ref": ref, "slot": ""}
        return tok

    def by_ref(self, ref: str) -> dict | None:
        return next((b for b in self.bookings if b["ref"] == ref), None)

    def reschedule(self, ref: str, value: str) -> dict:
        d, m = self.parse_slot(value)
        with self.lock:
            b = self.by_ref(ref)
            if b is None or b["status"] != "confirmed":
                raise BadSlot(ref)
            state = self.slot_state(d, m)
            if state != "open":
                raise SlotTaken(state)
            b.setdefault("history", []).append({"from": b["slot"], "at": self.now().isoformat(timespec="seconds")})
            b["slot"], b["date"], b["time"] = f"{d.isoformat()}T{R.hhmm(m)}", d.isoformat(), R.fmt_min(m)
            self._save()
        return b

    def cancel(self, ref: str) -> dict:
        with self.lock:
            b = self.by_ref(ref)
            if b is None or b["status"] != "confirmed":
                raise BadSlot(ref)
            b["status"] = "cancelled"
            b["cancelled_at"] = self.now().isoformat(timespec="seconds")
            self._save()
        return b
