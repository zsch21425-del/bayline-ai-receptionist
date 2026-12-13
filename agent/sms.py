"""Text messages: the booking confirmation out, and replies in ("can I move it to Friday?").

Gated by SMS_ENABLED. Real sending needs the number in an A2P-registered messaging service (or toll-free verification).

Inbound texts: Agent Connect's SMS channel needs Conversation Orchestrator (a Twilio-side setup), so in
ConversationRelay-only mode inbound texts arrive on a plain Twilio Messaging webhook (POST /twilio/sms),
and the same agent (same LLM, same tools, same caller memory) answers them. When Orchestrator is
configured, the TAC on_message_ready callback routes SMS-channel sessions to the same text agent.
"""
from __future__ import annotations

import asyncio
import logging
import os

from . import dates as D

log = logging.getLogger("agent.sms")
FOOTER = "Reply here to change or cancel. Reply STOP to opt out."


class TwilioSms:
    """Sends through Twilio Messaging (REST). `client` is a twilio.rest.Client."""

    def __init__(self, client, from_number: str):
        self.client, self.from_ = client, from_number

    async def send(self, to: str, body: str) -> str:
        msg = await asyncio.to_thread(self.client.messages.create, to=to, from_=self.from_, body=body)
        return getattr(msg, "sid", "")


class NullSms:
    """SMS_ENABLED is off: log only (no number, no body)."""

    def __init__(self):
        self.skipped = 0

    async def send(self, to: str, body: str) -> str:
        self.skipped += 1
        log.info("sms disabled: not sending a %d-character text", len(body))
        return ""


def confirmation_text(shop: str, kind: str, b: dict) -> str:
    # SMS_SENDER: the registered sender name carriers expect at the start of each text (A2P), e.g.
    # "Bayline Auto Care (a Local Launch demo)". Defaults to the shop name.
    shop = os.environ.get("SMS_SENDER") or shop
    when = f"{D.day_words(b['date'])} at {b['time']}"
    svc = b.get("service") or "your appointment"
    if kind == "booked":
        return f"{shop}: you're booked for {svc} on {when}. Confirmation {b['ref']}. {FOOTER}"
    if kind == "moved":
        return f"{shop}: your {svc} is moved to {when}. Confirmation {b['ref']} (same code). {FOOTER}"
    if kind == "cancelled":
        return f"{shop}: your {svc} on {when} ({b['ref']}) is cancelled. Reply here to book a new time."
    raise ValueError(kind)


SMS_PROMPT_SUFFIX = """
## You are answering TEXT MESSAGES now, not a phone call
- Reply in one or two short sentences, plain text, no markdown.
- The customer is texting from {{CALLER}}; their phone number is already known, never ask for it.
- You can check times, move or cancel their booking, or book a new one with the same tools. Check with
  find_times before offering a time. To move a booking, call find_times for the new day first, then move_booking.
- You can't transfer a text. If they need a person, say the shop will call them back, and call take_message.
- Never call end_call on a text.
"""
