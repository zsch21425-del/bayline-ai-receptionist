"""All configuration comes from the environment (see .env.example). Nothing secret lives in the repo."""
from __future__ import annotations

import os
from dataclasses import dataclass, field, fields


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


@dataclass
class Config:
    # shop
    shop_name: str = "Bayline Auto Care"
    shop_tz: str = "America/New_York"
    greeting: str = ("Thanks for calling Bayline Auto Care. I'm Ava, the shop's virtual assistant. "
                     "I can book you in, answer a quick question, or get you to a manager.")
    # server
    host: str = "127.0.0.1"
    port: int = 8790
    public_base_url: str = ""          # https URL Twilio / xAI reach this service on (Phase 2)
    transport: str = "grok_sip"        # grok_sip | conversation_relay
    # xAI Grok Voice (SIP transport)
    xai_api_key: str = ""
    xai_webhook_secret: str = ""
    voice: str = "ara"
    # Twilio (ConversationRelay transport, Phase 2)
    twilio_auth_token: str = ""
    # call handling
    transfer_target: str = ""          # tel:+1... or sip:...; empty = transfers are declined politely
    max_call_seconds: int = 600
    idle_timeout_ms: int = 15000
    idle_hangup_after: int = 2
    max_concurrent_calls: int = 2
    webhook_tolerance_seconds: int = 300
    speech_seconds_per_word: float = 0.38   # how long to wait for a line to finish before hangup/transfer
    # booking
    scheduler_url: str = "http://127.0.0.1:8800"
    booking_screenshots_dir: str = ""
    # after-call summary
    report_mode: str = "console"       # console | smtp
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    email_from: str = "receptionist@example.com"
    email_to: str = "frontdesk@example.com"
    reports_dir: str = ""              # optional: also write each report as a .txt file here
    extra: dict = field(default_factory=dict)

    @classmethod
    def from_env(cls) -> "Config":
        kw = {}
        for f in fields(cls):
            if f.name == "extra":
                continue
            raw = os.environ.get(f.name.upper())
            if raw is None:
                continue
            raw = raw.strip()
            if f.type in ("int", int):
                kw[f.name] = int(raw)
            elif f.type in ("float", float):
                kw[f.name] = float(raw)
            else:
                kw[f.name] = raw
        return cls(**kw)
