"""Departments, warm handoff and the TwiML around a transfer.

Routing rules (also in the prompt; the tool only accepts these keys, never a phone number):
  sales question (buying a car, trade-in, financing, leasing)   -> sales
  parts question (ordering a part, price or stock of a part)    -> parts
  service question the AI can't handle, or "a person"           -> service
  caller asks for a manager, or is upset and says yes to one    -> that department's manager
                                                                   (service_manager unless it's a sales matter)

The numbers come from env (DEPT_SALES_NUMBER, ...) and are the ONLY places a call can be sent:
an allow-list, so a caller (or a prompt injection) can't make the line dial an arbitrary number.

Before transferring, the agent writes a short summary (who, what, mood, what's been done). The person
who answers hears it as a whisper (`<Dial><Number url=/twilio/whisper>`) before the caller is
connected; it is also posted to the live screen and (optionally) texted to the department phone.
No answer -> `<Dial action>` brings the caller back to the AI, which takes a message and offers a callback.
"""
from __future__ import annotations

import re
import secrets
import time
from dataclasses import dataclass, field
from xml.sax.saxutils import escape, quoteattr

DEPARTMENTS = {
    "service": "our service desk",
    "sales": "our sales team",
    "parts": "our parts department",
    "service_manager": "our service manager",
    "sales_manager": "our sales manager",
}
SHORT = {"service": "Service", "sales": "Sales", "parts": "Parts",
         "service_manager": "Service Manager", "sales_manager": "Sales Manager"}
E164 = re.compile(r"^\+[1-9]\d{9,14}$")


def directory(cfg) -> dict[str, str]:
    """department -> E.164 number, only for valid configured numbers."""
    out = {}
    for key in DEPARTMENTS:
        n = str(getattr(cfg, f"dept_{key}_number", "") or "").strip()
        if E164.match(n):
            out[key] = n
    return out


def normalize(dept: str) -> str | None:
    d = re.sub(r"[^a-z]+", "_", str(dept or "").lower()).strip("_")
    aliases = {"service_desk": "service", "service_advisor": "service", "front_desk": "service",
               "manager": "service_manager", "sales_team": "sales", "parts_department": "parts",
               "parts_counter": "parts", "general_manager": "service_manager"}
    d = aliases.get(d, d)
    return d if d in DEPARTMENTS else None


def last4(phone: str | None) -> str:
    d = re.sub(r"\D", "", phone or "")
    return d[-4:] if len(d) >= 4 else ""


def mask_phone(phone: str | None) -> str:
    l4 = last4(phone)
    return f"(•••) •••-{l4}" if l4 else "unknown number"


@dataclass
class Handoff:
    id: str
    department: str
    number: str
    caller: str
    caller_name: str
    reason: str
    mood: str
    done: list[str]
    note: str
    call_sid: str = ""
    created: float = field(default_factory=time.time)
    result: str = "pending"

    @property
    def label(self) -> str:
        return SHORT[self.department]

    def summary(self) -> str:
        who = self.caller_name or "The caller"
        end = last4(self.caller)
        bits = [f"{who}{f', calling from a number ending {end}' if end else ''}."]
        if self.reason:
            bits.append(f"Needs: {self.reason.rstrip('.')}.")
        if self.mood and self.mood != "calm":
            bits.append(f"Mood: {self.mood}.")
        if self.done:
            bits.append("Done so far: " + "; ".join(self.done) + ".")
        if self.note:
            bits.append(self.note.rstrip(".") + ".")
        return " ".join(bits)

    def whisper_text(self, shop: str) -> str:
        return f"{shop} A.I. assistant, transferring a caller to {self.label}. {self.summary()} Connecting you now."


class HandoffStore:
    """In-memory, short-lived: a handoff lives for the length of the transfer."""

    TTL = 3600

    def __init__(self):
        self.items: dict[str, Handoff] = {}

    def create(self, **kw) -> Handoff:
        now = time.time()
        self.items = {k: v for k, v in self.items.items() if now - v.created < self.TTL}
        h = Handoff(id=secrets.token_urlsafe(9), **kw)
        self.items[h.id] = h
        return h

    def get(self, hid: str) -> Handoff | None:
        return self.items.get(hid or "")


# ---- TwiML ------------------------------------------------------------------------------
XML = '<?xml version="1.0" encoding="UTF-8"?>'


def dial_twiml(h: Handoff, cfg) -> str:
    """Ring the department; the answerer hears the whisper first; no answer comes back to /twilio/dial-result."""
    action = cfg.url(f"/twilio/dial-result?h={h.id}")
    whisper = cfg.url(f"/twilio/whisper?h={h.id}")
    caller_id = f" callerId={quoteattr(cfg.twilio_phone_number)}" if E164.match(cfg.twilio_phone_number or "") else ""
    return (f"{XML}<Response><Dial timeout={quoteattr(str(cfg.dial_timeout_seconds))} answerOnBridge=\"true\""
            f" action={quoteattr(action)}{caller_id}><Number url={quoteattr(whisper)}>{escape(h.number)}</Number>"
            f"</Dial></Response>")


def whisper_twiml(text: str) -> str:
    """Played to the person who answers, before the caller is bridged."""
    return f"{XML}<Response><Say>{escape(text)}</Say><Pause length=\"1\"/></Response>"


def hangup_twiml() -> str:
    return f"{XML}<Response><Hangup/></Response>"


def say_hangup_twiml(text: str) -> str:
    return f"{XML}<Response><Say>{escape(text)}</Say><Hangup/></Response>"
