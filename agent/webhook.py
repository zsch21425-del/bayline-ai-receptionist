"""Webhook signature checks. Fail closed: no secret configured = reject.

verify_xai_webhook   Standard Webhooks v1 (what xAI signs `realtime.call.incoming` with):
                     HMAC-SHA256 over f"{webhook-id}.{webhook-timestamp}.{body}", key = base64 secret
                     after the `whsec_` prefix; header `webhook-signature` = "v1,<b64> v1,<b64> ...".
twilio_signature     Twilio's X-Twilio-Signature (ConversationRelay TwiML webhook, Phase 2):
                     base64 HMAC-SHA1 over the full URL + each POST param name+value sorted by name.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import time


class SignatureError(Exception):
    pass


def _key(secret: str) -> bytes:
    raw = secret[len("whsec_"):] if secret.startswith("whsec_") else secret
    try:
        return base64.b64decode(raw, validate=True)
    except Exception as e:  # noqa: BLE001
        raise SignatureError("bad secret encoding") from e


def sign_xai_webhook(secret: str, msg_id: str, ts: int | str, body: bytes) -> str:
    sig = hmac.new(_key(secret), f"{msg_id}.{ts}.".encode() + body, hashlib.sha256).digest()
    return "v1," + base64.b64encode(sig).decode()


def verify_xai_webhook(secret: str, headers, body: bytes, now: float | None = None, tolerance: int = 300) -> None:
    if not secret:
        raise SignatureError("no signing secret configured")
    msg_id, ts, sig_header = (headers.get("webhook-id"), headers.get("webhook-timestamp"),
                              headers.get("webhook-signature"))
    if not msg_id or not ts or not sig_header:
        raise SignatureError("missing webhook headers")
    try:
        ts_int = int(ts)
    except ValueError:
        raise SignatureError("bad timestamp") from None
    if abs((time.time() if now is None else now) - ts_int) > tolerance:
        raise SignatureError("timestamp outside tolerance")
    expected = sign_xai_webhook(secret, msg_id, ts, body).split(",", 1)[1]
    for part in sig_header.split():
        version, _, sig = part.partition(",")
        if version == "v1" and hmac.compare_digest(sig, expected):
            return
    raise SignatureError("signature mismatch")


def twilio_signature(auth_token: str, url: str, params: dict) -> str:
    data = url + "".join(f"{k}{params[k]}" for k in sorted(params))
    return base64.b64encode(hmac.new(auth_token.encode(), data.encode(), hashlib.sha1).digest()).decode()


def verify_twilio(auth_token: str, url: str, params: dict, signature: str | None) -> bool:
    if not auth_token or not signature:
        return False
    return hmac.compare_digest(twilio_signature(auth_token, url, params), signature)


_NUM = re.compile(r"\+?\d{10,15}")


def caller_id_from_sip_headers(sip_headers) -> str | None:
    """E.164 caller number from the SIP From header, or None."""
    for h in sip_headers or []:
        if str(h.get("name", "")).lower() == "from":
            v = str(h.get("value", ""))
            m = re.search(r"sips?:([^@;>]+)", v)
            n = _NUM.search((m.group(1) if m else v).replace("-", "").replace(" ", ""))
            if not n:
                return None
            d = n.group(0).lstrip("+")
            return "+" + ("1" + d if len(d) == 10 else d)
    return None
