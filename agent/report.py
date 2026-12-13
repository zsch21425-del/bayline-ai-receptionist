"""After-call summary for the shop, built from what the tools actually did (not from a model's guess).

Delivered to the console (default) and, when REPORT_MODE=smtp, by email through your own SMTP server.
"""
from __future__ import annotations

import asyncio
import logging
import smtplib
import time
from email.message import EmailMessage
from pathlib import Path

from . import dates as D

log = logging.getLogger("agent.report")


def build_report(s) -> dict:
    done = next((b for b in reversed(s.bookings) if b["status"] == "booked"), None)
    last = s.bookings[-1] if s.bookings else None
    lines = [f"Caller ID: {s.caller_id or 'unknown'}"]
    who = done or last
    if who:
        c = who["customer"]
        lines.append(f"Name: {c['first_name']} {c['last_name']}")
        lines.append(f"Callback: {c['phone']}" + (f"  Email: {c['email']}" if c.get("email") else ""))
        if who.get("vehicle"):
            lines.append("Vehicle: " + " ".join(who["vehicle"].values()))
        lines.append(f"Service: {who['service']}" + (f" ({who['problem']})" if who.get("problem") else ""))
    moves, cancels, msgs = getattr(s, "moves", []), getattr(s, "cancels", []), getattr(s, "messages", [])
    t_res = (s.transfer_info or {}).get("result", "")
    dept = (s.transfer_info or {}).get("department", "")
    if done:
        outcome = f"BOOKED {D.slot_words(done['slot'])}, confirmation {done['ref']}"
    elif moves:
        outcome = f"MOVED {moves[-1]['ref']} to {D.slot_words(moves[-1]['slot'])}"
    elif cancels:
        outcome = f"CANCELLED {cancels[-1]['ref']}"
    elif t_res in ("connected", "connecting"):
        outcome = f"transferred to {dept.replace('_', ' ')}" if dept else "transferred to a manager"
    elif msgs:
        outcome = f"message taken for {msgs[-1]['department'].replace('_', ' ')}"
    elif last:
        outcome = f"not booked (last attempt: {last['status']})"
    elif s.lookups:
        outcome = "checked times, did not book"
    else:
        outcome = "no booking attempted"
    lines.append(f"Outcome: {outcome}")
    if s.lookups:
        lines.append("Times lookups: " + "; ".join(
            f"{x['date']}{' ' + x['time'] if x['time'] else ''} -> {x['status']}" for x in s.lookups))
    if len(s.bookings) > 1:
        lines.append("Booking attempts: " + ", ".join(b["status"] for b in s.bookings))
    for m in moves:
        lines.append(f"Moved: {m['ref']} -> {D.slot_words(m['slot'])}")
    for c in cancels:
        lines.append(f"Cancelled: {c['ref']}")
    for m in msgs:
        lines.append(f"Message for {m['department']}: {m['name'] or '-'} ({m['callback'] or 'no number'}): {m['message']}")
    if s.transfer_info:
        t = s.transfer_info
        to = f" to {t['department']}" if t.get("department") else ""
        lines.append(f"Transfer{to} at {t['at']}: {t['result']} (reason: {t['reason'] or '-'})")
        if t.get("mood") in ("frustrated", "upset"):
            lines.append(f"Caller mood: {t['mood']}")
    secs = int(time.time() - s.started)
    lines.append(f"Duration: {secs // 60}m {secs % 60}s   Ended: {s.ended_by}   Transport: {s.t.name}")
    if done and done.get("screenshot"):
        lines.append(f"Screenshot: {done['screenshot']}")
    convo = "\n".join(f"{t['role'].capitalize()}: {t['text']}" for t in s.transcript) or "(no speech captured)"
    name = f"{who['customer']['first_name']} {who['customer']['last_name']}" if who else (s.caller_id or "unknown caller")
    subject = f"Call: {name} - {outcome}"[:150]
    return {"subject": subject, "text": "\n".join(lines) + "\n\nTranscript\n" + convo + "\n",
            "outcome": outcome, "booked": bool(done)}


def _send_smtp(cfg, report: dict):
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = report["subject"], cfg.email_from, cfg.email_to
    msg.set_content(report["text"])
    with smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=30) as smtp:
        smtp.starttls()
        if cfg.smtp_user:
            smtp.login(cfg.smtp_user, cfg.smtp_password)
        smtp.send_message(msg)


def make_reporter(cfg, out=print):
    async def deliver(report: dict):
        out(f"\n===== {report['subject']} =====\n{report['text']}")
        if cfg.reports_dir:
            p = Path(cfg.reports_dir)
            p.mkdir(parents=True, exist_ok=True)
            (p / f"{time.strftime('%Y%m%d-%H%M%S')}.txt").write_text(report["subject"] + "\n\n" + report["text"])
        if cfg.report_mode == "smtp" and cfg.smtp_host:
            await asyncio.to_thread(_send_smtp, cfg, report)
            log.info("report emailed")
    return deliver
