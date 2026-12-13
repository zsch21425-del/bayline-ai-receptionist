"""Dates and times as callers say them, and as the receptionist should say them back."""
from __future__ import annotations

import re
from datetime import date, timedelta

from booking import slots as S

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
MONTHS = {m: i + 1 for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
     "november", "december"])}
MONTHS.update({k[:3]: v for k, v in list(MONTHS.items())})
MONTHS["sept"] = 9
SMALL = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "a": 1, "an": 1}
SOONEST = {"", "soonest", "asap", "as soon as possible", "earliest", "first available", "today", "now",
           "anytime", "any time", "whenever"}


def _safe(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _month_day(s: str, today: date):
    """'january 5th', '5th of january', '1/5', '1/5/2027' -> date (None if invalid); False if no month/day."""
    mo = da = yr = None
    m = re.search(r"\b([a-z]+) (\d{1,2})(?:st|nd|rd|th)?(?: (\d{4}))?\b", s)
    if m and m.group(1) in MONTHS:
        mo, da, yr = MONTHS[m.group(1)], int(m.group(2)), m.group(3)
    else:
        m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)? of ([a-z]+)(?: (\d{4}))?\b", s)
        if m and m.group(2) in MONTHS:
            mo, da, yr = MONTHS[m.group(2)], int(m.group(1)), m.group(3)
        else:
            m = re.search(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b", s)
            if m:
                mo, da, yr = int(m.group(1)), int(m.group(2)), m.group(3)
                if yr and len(yr) == 2:
                    yr = "20" + yr
    if mo is None:
        return False
    if yr:
        return _safe(int(yr), mo, da)
    d = _safe(today.year, mo, da)
    if d and d < today:
        d = _safe(today.year + 1, mo, da)
    return d


def resolve_date(text, today: date) -> date | None:
    """'2027-01-05', 'today', 'tomorrow', 'next Tuesday', 'Saturday', 'Jan 5th', '1/5', 'in 2 weeks' -> date.

    A bare weekday is the next such day after today (never today itself). An explicit month/day
    wins over a weekday word. Month/day without a year rolls to next year once passed."""
    s = str(text or "").strip().lower()
    if not s:
        return None
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        return _safe(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    s = re.sub(r"\s+", " ", re.sub(r"[,.]", " ", s)).strip()
    if s in ("today", "this morning", "this afternoon"):
        return today
    if s in ("tomorrow", "tomorrow morning", "tomorrow afternoon"):
        return today + timedelta(days=1)
    if s in ("day after tomorrow", "the day after tomorrow"):
        return today + timedelta(days=2)
    m = re.fullmatch(r"in (\d+|one|two|three|four|five|six|a|an) (day|days|week|weeks)", s)
    if m:
        n = int(m.group(1)) if m.group(1).isdigit() else SMALL[m.group(1)]
        return today + timedelta(days=n * (7 if m.group(2).startswith("week") else 1))
    explicit = _month_day(s, today)
    if explicit is not False:
        return explicit
    for i, wd in enumerate(WEEKDAYS):
        if re.search(rf"\b{wd}\b", s):
            if "next week" in s:
                return today + timedelta(days=7 - today.weekday()) + timedelta(days=i)
            ahead = (i - today.weekday()) % 7 or 7
            if "week from" in s or "after next" in s:
                ahead += 7
            return today + timedelta(days=ahead)
    return None


def normalize_time(text) -> str | None:
    """'10:30 AM', '10:30am', '2 pm', 'noon', '10:30' -> 'h:mm AM'. Without AM/PM, 7-11 = AM, 12-6 = PM."""
    s = str(text or "").strip().lower()
    if not s:
        return None
    if re.search(r"[ap]\.?\s*m\b|noon|midday", s) or re.fullmatch(r"\d{1,2}:\d{2}", s) and int(s.split(":")[0]) > 12:
        m = S.parse_time_min(s)
        return S.fmt_min(m) if m is not None else None
    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?", s)
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2) or 0)
    if not (1 <= h <= 12 and 0 <= mi <= 59):
        return None
    return f"{h}:{mi:02d} {'AM' if 7 <= h <= 11 else 'PM'}"


def _ordinal(n: int) -> str:
    return f"{n}{'th' if 11 <= n % 100 <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def day_words(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{WEEKDAYS[d.weekday()].capitalize()}, {d.strftime('%B')} {_ordinal(d.day)}"


def slot_words(o: dict) -> str:
    return f"{day_words(o['date'])} at {o['time']}"


def options_words(options: list[dict]) -> str:
    """-> '9:15 AM, 9:30 AM, or 10:30 AM on Tuesday, January 5th' (one day) or a list of day+time."""
    opts = [o for o in options or [] if o.get("date") and o.get("time")][:3]
    if not opts:
        return ""

    def join(items):
        return items[0] if len(items) == 1 else ", ".join(items[:-1]) + (", or " if len(items) > 2 else " or ") + items[-1]

    if len({o["date"] for o in opts}) == 1:
        return f"{join([o['time'] for o in opts])} on {day_words(opts[0]['date'])}"
    return join([slot_words(o) for o in opts])


def day_marker(d: date) -> str:
    if d.weekday() == 6:
        return " (closed)"
    if d.weekday() == 5:
        return " (Saturday hours: last start 2:45 PM)"
    return ""


def today_block(today: date, days: int = S.MAX_DAYS_AHEAD) -> str:
    """Prompt block: today's date and every bookable day with its ISO date; Sundays marked closed."""
    rows = [f"{(today + timedelta(days=i)).strftime('%a %b')} {(today + timedelta(days=i)).day} = "
            f"{(today + timedelta(days=i)).isoformat()}{day_marker(today + timedelta(days=i))}"
            for i in range(1, days + 1)]
    return "\n".join([
        "## Today",
        f"Today is {day_words(today.isoformat())}, {today.year} ({today.isoformat()}), shop time{day_marker(today)}.",
        "You can book up to 12 weeks ahead.",
        "Never suggest a day or a time yourself. Only offer times that `find_times` returned on this call.",
        "Upcoming days (pass dates to the tools as YYYY-MM-DD from this list): " + "; ".join(rows) + ".",
    ])


def spell_ref(ref: str) -> str:
    """'BAC-7F3A2C' -> 'B-A-C, 7-F-3-A-2-C' (read one character at a time)."""
    return ", ".join("-".join(part) for part in str(ref).split("-") if part)
