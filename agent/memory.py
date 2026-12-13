"""Caller memory: who called before and what they have booked, keyed by phone number.

MEMORY_BACKEND=local (default): a small JSON file under MEMORY_DIR, works in ConversationRelay-only
mode with no Twilio-side setup. MEMORY_BACKEND=twilio: when Agent Connect runs with a Conversation
Orchestrator configuration (TWILIO_CONVERSATION_CONFIGURATION_ID), Twilio Conversation Memory is
recalled once per call (VoiceChannel memory_mode="once") and added to the prompt as well; the local
store still holds the bookings, because the tools need exact confirmation codes.
"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import date
from pathlib import Path

from . import dates as D


def phone_key(phone: str | None) -> str:
    d = re.sub(r"\D", "", phone or "")
    if len(d) == 10:
        d = "1" + d
    return "+" + d if len(d) >= 11 else ""


class CustomerMemory:
    def __init__(self, path: str | Path | None = None):
        self.file = Path(path) / "customers.json" if path else None
        self.lock = threading.Lock()
        self.data: dict[str, dict] = {}
        if self.file and self.file.exists():
            try:
                self.data = json.loads(self.file.read_text())
            except ValueError:
                self.data = {}

    def _save(self):
        if not self.file:
            return
        self.file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2))
        tmp.replace(self.file)

    def get(self, phone: str | None) -> dict | None:
        k = phone_key(phone)
        return json.loads(json.dumps(self.data[k])) if k in self.data else None

    def _rec(self, phone: str) -> dict:
        k = phone_key(phone)
        return self.data.setdefault(k, {"phone": k, "first_name": "", "last_name": "", "bookings": [],
                                        "calls": 0, "texts": 0, "last_summary": "", "last_contact": ""})

    def remember_booking(self, phone: str, first: str, last: str, booking: dict):
        """booking: {ref, date, time, service, status}"""
        if not phone_key(phone):
            return
        with self.lock:
            r = self._rec(phone)
            if first:
                r["first_name"], r["last_name"] = first, last or r["last_name"]
            r["bookings"] = [b for b in r["bookings"] if b["ref"] != booking["ref"]] + [dict(booking)]
            self._save()

    def update_booking(self, ref: str, **changes) -> dict | None:
        with self.lock:
            for r in self.data.values():
                for b in r["bookings"]:
                    if b["ref"] == ref:
                        b.update(changes)
                        self._save()
                        return dict(b)
        return None

    def note_contact(self, phone: str | None, kind: str = "call", summary: str = ""):
        if not phone_key(phone):
            return
        with self.lock:
            r = self._rec(phone)
            r["calls" if kind == "call" else "texts"] += 1
            r["last_contact"] = time.strftime("%Y-%m-%dT%H:%M")
            if summary:
                r["last_summary"] = summary[:300]
            self._save()

    def upcoming(self, phone: str | None, today: date) -> list[dict]:
        r = self.get(phone)
        if not r:
            return []
        out = [b for b in r["bookings"] if b.get("status") == "confirmed" and b["date"] >= today.isoformat()]
        return sorted(out, key=lambda b: (b["date"], D.normalize_time(b["time"]) or b["time"]))

    def owns(self, phone: str | None, ref: str) -> dict | None:
        """The caller's own booking with that code (callers can only change their own bookings)."""
        r = self.get(phone)
        for b in (r or {}).get("bookings", []):
            if b["ref"] == ref:
                return b
        return None

    # ---- what the agent is told at the start of a call / text ------------------------------
    def prompt_block(self, phone: str | None, today: date) -> str:
        r = self.get(phone)
        if not r or not (r.get("first_name") or r.get("bookings")):
            return "This caller isn't in the shop's records yet (new caller)."
        lines = [f"Returning customer: {r['first_name']} {r['last_name']}".strip() + "."]
        up = self.upcoming(phone, today)
        for b in up[:3]:
            lines.append(f"- Upcoming: {b['service']} on {D.slot_words(b)} (confirmation {b['ref']}).")
        if not up:
            lines.append("- No upcoming appointments.")
        if r.get("last_summary"):
            lines.append(f"- Last contact: {r['last_summary']}")
        lines.append("Greet them by first name. If they're calling about an upcoming appointment, you can move or "
                     "cancel it with move_booking / cancel_booking (pass its confirmation code).")
        return "\n".join(lines)

    def greeting(self, phone: str | None, today: date, shop: str, default: str) -> str:
        """welcomeGreeting for the TwiML: personal for a returning caller with an upcoming booking."""
        r = self.get(phone)
        if not r or not r.get("first_name"):
            return default
        up = self.upcoming(phone, today)
        if up:
            b = up[0]
            return (f"Hi {r['first_name']}, thanks for calling {shop}. I'm Ava, the shop's AI assistant. "
                    f"Are you calling about your {b['service'].lower()} on {D.day_words(b['date'])} at {b['time']}?")
        return f"Hi {r['first_name']}, thanks for calling {shop}. I'm Ava, the shop's AI assistant. How can I help today?"
