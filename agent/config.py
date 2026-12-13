"""All configuration comes from the environment (see .env.example). Nothing secret lives in the repo.

Every field reads the env var of the same name in upper case (`llm_model` <- LLM_MODEL).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field, fields


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _bool(raw: str) -> bool:
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Config:
    # shop
    shop_name: str = "Bayline Auto Care"
    shop_tz: str = "America/New_York"
    greeting: str = ("Thanks for calling Bayline Auto Care. I'm Ava, the shop's AI assistant. "
                     "I can book or change an appointment, or get you to the right department.")
    # server
    host: str = "127.0.0.1"
    port: int = 8790
    public_base_url: str = ""          # https URL Twilio / xAI reach this service on
    transport: str = "agent_connect"   # agent_connect (headline) | grok_sip (alternative)
    # xAI Grok Voice (Elastic SIP alternative)
    xai_api_key: str = ""
    xai_webhook_secret: str = ""
    voice: str = "ara"
    # Twilio + Agent Connect (ConversationRelay mode)
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_api_key: str = ""
    twilio_api_secret: str = ""
    twilio_phone_number: str = ""      # the shop's Twilio number (E.164)
    twilio_conversation_configuration_id: str = ""   # set = Conversation Orchestrator + Memory (optional)
    memory_backend: str = "local"      # local (our JSON store) | twilio (Conversation Memory, needs the id above)
    # ConversationRelay voice options (all optional; Twilio defaults apply when empty)
    cr_language: str = "en-US"
    cr_tts_provider: str = ""          # ElevenLabs | Google | Amazon
    cr_voice: str = ""                 # a voice id for that provider
    cr_transcription_provider: str = ""   # Deepgram | Google
    cr_speech_model: str = ""
    cr_interruptible: str = "speech"   # what can interrupt the agent: speech | any | dtmf | none
    cr_ignore_backchannel: bool = True  # "uh-huh" / "yeah" doesn't cut the agent off
    # LLM (any OpenAI-compatible chat completions endpoint: xAI, OpenAI, Anthropic's compat endpoint, ...)
    llm_base_url: str = "https://api.x.ai/v1"
    llm_api_key: str = ""
    llm_model: str = "grok-4-fast-non-reasoning"
    llm_temperature: float = 0.3
    llm_max_tokens: int = 300
    # call handling
    transfer_target: str = ""          # Grok SIP path: who "get me a manager" rings (tel:/sip:)
    max_call_seconds: int = 600
    idle_timeout_ms: int = 15000
    idle_hangup_after: int = 2
    max_concurrent_calls: int = 2
    webhook_tolerance_seconds: int = 300
    speech_seconds_per_word: float = 0.38   # Grok SIP: how long a line takes before hangup/transfer
    # departments (allow-listed transfer targets, E.164). Empty = that department takes a message.
    dept_service_number: str = ""
    dept_sales_number: str = ""
    dept_parts_number: str = ""
    dept_service_manager_number: str = ""
    dept_sales_manager_number: str = ""
    dept_notify_sms: bool = False      # also text the handoff summary to the department phone
    dial_timeout_seconds: int = 20
    # SMS (Twilio Messaging). Real sending needs A2P 10DLC or toll-free verification.
    sms_enabled: bool = False
    # live "watch it book" screen
    live_enabled: bool = True
    live_token: str = ""               # set = /live needs ?k=<token>
    # anti-abuse (public judge line)
    admin_token: str = ""              # required for /api/callback and /admin
    calls_per_caller_per_hour: int = 4
    calls_per_caller_per_day: int = 10
    calls_per_day_total: int = 150
    sms_per_number_per_hour: int = 12
    callbacks_per_number_per_day: int = 2
    blocked_numbers: str = ""          # comma-separated E.164
    # booking
    scheduler_url: str = "http://127.0.0.1:8800"
    booking_screenshots_dir: str = ""
    # memory
    memory_dir: str = "data/memory"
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
            elif f.type in ("bool", bool):
                kw[f.name] = _bool(raw)
            else:
                kw[f.name] = raw
        return cls(**kw)

    @property
    def public_host(self) -> str:
        u = self.public_base_url.strip().rstrip("/")
        for scheme in ("https://", "http://"):
            if u.startswith(scheme):
                u = u[len(scheme):]
        return u

    def url(self, path: str) -> str:
        return self.public_base_url.rstrip("/") + path
