"""Business rules for the Bayline Auto Care scheduler: hours, the slot grid, seeded availability.

Hours (shop time):
  Mon-Fri 7:30 AM - 5:00 PM, last appointment start 4:45 PM
  Sat     7:30 AM - 3:00 PM, last appointment start 2:45 PM
  Sun     closed
Appointments start on the quarter hour. One car per start time. Bookable up to 12 weeks ahead.

"Seeded" availability makes the demo look like a real, busy shop: every slot gets a stable
pseudo-random taken/open state from (seed, date, time), so the same seed always shows the
same calendar. Real bookings made through the site are layered on top.
"""
from __future__ import annotations

import hashlib
from datetime import date, datetime, timedelta

OPEN_MIN = 7 * 60 + 30            # 7:30 AM
STEP_MIN = 15
LAST_START = {0: 16 * 60 + 45, 1: 16 * 60 + 45, 2: 16 * 60 + 45, 3: 16 * 60 + 45, 4: 16 * 60 + 45,
              5: 14 * 60 + 45}    # weekday() -> last start minute; Sunday (6) absent = closed
CLOSE = {0: 17 * 60, 1: 17 * 60, 2: 17 * 60, 3: 17 * 60, 4: 17 * 60, 5: 15 * 60}
BOOKING_WINDOW_DAYS = 84          # 12 weeks

SERVICES = [
    {"id": "oil", "name": "Oil & Filter Change", "price": "from $59.95",
     "blurb": "Up to 5 qt synthetic blend, new filter, fluid top-off."},
    {"id": "rotate", "name": "Tire Rotation", "price": "from $29.95",
     "blurb": "Rotate and set pressures. Free with any oil change."},
    {"id": "brakes", "name": "Brake Inspection", "price": "from $24.95",
     "blurb": "Squealing, grinding or a soft pedal? We'll measure pads and rotors."},
    {"id": "battery", "name": "Battery Test & Replacement", "price": "from $19.95",
     "blurb": "Slow starts or a dead battery."},
    {"id": "engine", "name": "Check Engine Light Diagnostic", "price": "from $119.00",
     "blurb": "Warning lights, running rough, stalling, odd noises."},
    {"id": "ac", "name": "A/C Check & Recharge", "price": "from $149.95",
     "blurb": "Not blowing cold? Leak check and recharge."},
    {"id": "align", "name": "Alignment & Steering Check", "price": "from $89.95",
     "blurb": "Shaking, pulling or uneven tire wear."},
    {"id": "general", "name": "General Repair Request", "price": "quote at visit",
     "blurb": "Anything else: tell us what's going on."},
]
SERVICE_BY_ID = {s["id"]: s for s in SERVICES}


def is_open_day(d: date) -> bool:
    return d.weekday() in LAST_START


def day_start_mins(d: date) -> list[int]:
    """Every appointment start minute for that day ([] when closed)."""
    if not is_open_day(d):
        return []
    return list(range(OPEN_MIN, LAST_START[d.weekday()] + 1, STEP_MIN))


def fmt_min(m: int) -> str:
    h = m // 60
    return f"{(h % 12) or 12}:{m % 60:02d} {'PM' if h >= 12 else 'AM'}"


def hhmm(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


def parse_hhmm(s: str) -> int | None:
    try:
        h, mi = str(s).split(":")[:2]
        return int(h) * 60 + int(mi)
    except (ValueError, TypeError):
        return None


def check_start(d: date, m: int) -> str:
    """'' when (d, m) is a valid appointment start by the hours rule, else a plain reason."""
    if not is_open_day(d):
        return "closed on Sundays"
    if m < OPEN_MIN:
        return "before opening (7:30 AM)"
    if m > LAST_START[d.weekday()]:
        return f"after the last start time ({fmt_min(LAST_START[d.weekday()])})"
    if (m - OPEN_MIN) % STEP_MIN:
        return "times are on the quarter hour"
    return ""


def week_start(d: date) -> date:
    """Monday of d's week."""
    return d - timedelta(days=d.weekday())


def _density(d: date, seed: str) -> int:
    """Percent of a day's slots that are already taken (35-75%), busier early in the week."""
    h = int(hashlib.sha256(f"{seed}|density|{d.isoformat()}".encode()).hexdigest()[:8], 16)
    base = 35 + h % 31
    return min(75, base + (10 if d.weekday() in (0, 5) else 0))


def seeded_taken(d: date, m: int, seed: str) -> bool:
    """Stable 'already booked by someone else' state for a slot. Mornings run a bit busier."""
    if not seed:
        return False
    h = int(hashlib.sha256(f"{seed}|{d.isoformat()}|{m}".encode()).hexdigest()[:8], 16)
    bump = 10 if m < 10 * 60 else 0
    return h % 100 < _density(d, seed) + bump


def window(today: date) -> tuple[date, date]:
    return today, today + timedelta(days=BOOKING_WINDOW_DAYS)


def parse_now(s: str | None) -> datetime | None:
    if not s:
        return None
    return datetime.fromisoformat(s)
