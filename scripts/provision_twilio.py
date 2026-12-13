"""Point a Twilio number at the receptionist (buy one only if needed). Idempotent. Dry run unless --yes.

    python scripts/provision_twilio.py                      # prints the plan, touches nothing
    python scripts/provision_twilio.py --yes                # does it
    python scripts/provision_twilio.py --yes --area-code 412   # if it has to buy, prefer this area code

Reads from the environment (never printed): TWILIO_ACCOUNT_SID and either TWILIO_API_KEY + TWILIO_API_SECRET
or TWILIO_AUTH_TOKEN; PUBLIC_BASE_URL (https, the tunnel hostname); optional TWILIO_PHONE_NUMBER (use this
number, never buy).

What it does with --yes:
  1. Find the number: TWILIO_PHONE_NUMBER if it's on the account, else one already named "Bayline receptionist",
     else buy ONE local voice+SMS number (the only step that costs money: about a dollar or so a month).
  2. Set voice URL = PUBLIC_BASE_URL/twilio/voice (POST) and SMS URL = PUBLIC_BASE_URL/twilio/sms (POST).
     Only fields that differ are updated; running it twice changes nothing the second time.
It does not register A2P 10DLC / toll-free verification (needed before real texts go out); see BUILD-REPORT.md.
"""
from __future__ import annotations

import argparse
import os
import sys

NAME = "Bayline receptionist"


def plan_urls(base: str) -> dict:
    base = base.rstrip("/")
    return {"voice_url": f"{base}/twilio/voice", "voice_method": "POST",
            "sms_url": f"{base}/twilio/sms", "sms_method": "POST", "friendly_name": NAME}


def make_client(env):
    from twilio.rest import Client
    sid = env["TWILIO_ACCOUNT_SID"]
    if env.get("TWILIO_API_KEY") and env.get("TWILIO_API_SECRET"):
        return Client(env["TWILIO_API_KEY"], env["TWILIO_API_SECRET"], sid)
    return Client(sid, env["TWILIO_AUTH_TOKEN"])


def find_number(client, wanted: str | None):
    nums = client.incoming_phone_numbers.list(limit=200)
    if wanted:
        return next((n for n in nums if n.phone_number == wanted), None)
    return next((n for n in nums if (n.friendly_name or "") == NAME), None)


def main(argv=None, client=None, env=None, out=print) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--yes", action="store_true", help="actually make the changes (default: dry run)")
    ap.add_argument("--area-code", default="", help="preferred area code if a number has to be bought")
    ap.add_argument("--country", default="US")
    a = ap.parse_args(argv)
    env = os.environ if env is None else env

    base = env.get("PUBLIC_BASE_URL", "").strip()
    if not base.startswith("https://"):
        out("PUBLIC_BASE_URL must be the public https URL (the tunnel hostname). Nothing done.")
        return 2
    missing = [k for k in ("TWILIO_ACCOUNT_SID",) if not env.get(k)]
    if not (env.get("TWILIO_API_KEY") and env.get("TWILIO_API_SECRET")) and not env.get("TWILIO_AUTH_TOKEN"):
        missing.append("TWILIO_API_KEY+TWILIO_API_SECRET or TWILIO_AUTH_TOKEN")
    if missing:
        out("Missing in the environment: " + ", ".join(missing) + ". Nothing done.")
        return 2
    want = plan_urls(base)
    wanted = env.get("TWILIO_PHONE_NUMBER", "").strip() or None

    if not a.yes:
        out("DRY RUN (add --yes to apply). Plan:")
        out(f"  number: {wanted or 'the one named ' + repr(NAME) + ', or buy one local voice+SMS number'}"
            + (f" (area code {a.area_code})" if a.area_code and not wanted else ""))
        for k in ("voice_url", "sms_url"):
            out(f"  {k} = {want[k]} (POST)")
        return 0

    client = client or make_client(env)
    num = find_number(client, wanted)
    if num is None and wanted:
        out("TWILIO_PHONE_NUMBER is not on this account. Nothing bought, nothing changed.")
        return 3
    bought = False
    if num is None:
        search = client.available_phone_numbers(a.country).local
        kw = {"voice_enabled": True, "sms_enabled": True, "limit": 1}
        if a.area_code:
            kw["area_code"] = a.area_code
        avail = search.list(**kw)
        if not avail:
            out("No number available with those filters. Nothing bought.")
            return 4
        num = client.incoming_phone_numbers.create(phone_number=avail[0].phone_number, **want)
        bought = True
        out(f"Bought {num.phone_number} and pointed it at {base}.")
    else:
        diff = {k: v for k, v in want.items() if getattr(num, k, None) != v}
        if diff:
            client.incoming_phone_numbers(num.sid).update(**diff)
            out(f"Updated {num.phone_number}: {', '.join(sorted(diff))}.")
        else:
            out(f"{num.phone_number} already points at {base}. Nothing to change.")
    out(f"Set TWILIO_PHONE_NUMBER={num.phone_number} in .env" if bought or not wanted else "Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
