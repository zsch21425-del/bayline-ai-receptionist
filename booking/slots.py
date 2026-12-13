"""Pure slot logic for the booking driver (no browser). Unit-tested in tests/test_slots.py.

A slot is {"date": "YYYY-MM-DD", "min": <minutes after midnight>, "time": "h:mm AM"}; only OPEN
slots are passed in. Rules (kept from the receptionist that proved them on real calls):
  - exact match on date + start time, else NEVER book a different time on our own: return the
    3 nearest open options (same day closest in time first, then the following days in order)
  - the hours rule filters every option, so a closed day or a too-late start is never offered
  - "today" is offered only from `not_before` on (for example an hour from now)
"""
from __future__ import annotations

import re
from datetime import date, timedelta

# Hours rule. Must match scheduler/rules.py (tests/test_slots.py checks they agree).
OPEN_MIN = 7 * 60 + 30
LAST_START_WEEKDAY = 16 * 60 + 45
LAST_START_SAT = 14 * 60 + 45
STEP_MIN = 15
MAX_DAYS_AHEAD = 84
SEARCH_DAYS = 21           # a soonest-times lookup reads about 3 weeks past the start day


def parse_time_min(s) -> int | None:
    """'1:15 PM' / '1:15pm' / '1 p.m.' / '13:15' / 'noon' -> minutes after midnight; None if not a time."""
    t = str(s or "").strip().lower()
    if t in ("noon", "12 noon", "midday"):
        return 12 * 60
    m = re.search(r"(\d{1,2})(?::(\d{2}))?\s*([ap])\.?\s*m?\.?", t)
    if m:
        h = int(m.group(1)) % 12 + (12 if m.group(3) == "p" else 0)
        return h * 60 + int(m.group(2) or 0)
    m = re.fullmatch(r"(\d{1,2}):(\d{2})(?::\d{2})?", t)
    if m and int(m.group(1)) < 24:
        return int(m.group(1)) * 60 + int(m.group(2))
    return None


def fmt_min(m: int) -> str:
    h = m // 60
    return f"{(h % 12) or 12}:{m % 60:02d} {'PM' if h >= 12 else 'AM'}"


def nice_day(iso: str) -> str:
    """'2027-01-07' -> 'Thu Jan 7' (live screen labels)."""
    d = date.fromisoformat(iso)
    return f"{d.strftime('%a')} {d.strftime('%b')} {d.day}"


def add_days(iso: str, n: int) -> str:
    return (date.fromisoformat(iso) + timedelta(days=n)).isoformat()


def check_hours(date_iso: str, time_str) -> tuple[bool, str]:
    """(ok, reason). Mon-Fri starts 7:30-4:45, Sat 7:30-2:45, Sun closed, quarter hours."""
    try:
        d = date.fromisoformat(str(date_iso))
    except ValueError:
        return False, "date must be YYYY-MM-DD"
    m = time_str if isinstance(time_str, int) else parse_time_min(time_str)
    if m is None:
        return False, f"time not understood: {time_str}"
    if d.weekday() == 6:
        return False, "closed on Sundays"
    last = LAST_START_SAT if d.weekday() == 5 else LAST_START_WEEKDAY
    if m < OPEN_MIN:
        return False, "before opening (first start 7:30 AM)"
    if m > last:
        return False, ("too late for Saturday (last start 2:45 PM)" if d.weekday() == 5
                       else "too late (last start 4:45 PM on weekdays)")
    if (m - OPEN_MIN) % STEP_MIN:
        return False, "times are on the quarter hour (e.g. 10:00, 10:15)"
    return True, ""


def _not_before(nb: str | None) -> tuple[str, int] | None:
    m = re.match(r"(\d{4}-\d{2}-\d{2})T(\d{1,2}):(\d{2})", str(nb or ""))
    return (m.group(1), int(m.group(2)) * 60 + int(m.group(3))) if m else None


def usable(slots, not_before: str | None = None) -> list[dict]:
    """Open slots that pass the hours rule and not_before, deduped, earliest first."""
    nb = _not_before(not_before)
    seen, out = set(), []
    for s in slots or []:
        if not s or not s.get("date") or not isinstance(s.get("min"), int):
            continue
        if nb and (s["date"] < nb[0] or (s["date"] == nb[0] and s["min"] < nb[1])):
            continue
        if not check_hours(s["date"], s["min"])[0]:
            continue
        key = (s["date"], s["min"])
        if key in seen:
            continue
        seen.add(key)
        out.append({"date": s["date"], "min": s["min"], "time": fmt_min(s["min"])})
    return sorted(out, key=lambda s: (s["date"], s["min"]))


def nearest(slots, want_date: str, want_min: int, n: int = 3) -> list[dict]:
    """Same day first (closest in time), then later days in order. Never a day before want_date.
    The chosen few come back in time order, so they read naturally ("9:15, 9:30 or 10:30")."""
    later = [s for s in slots if s["date"] >= want_date]
    picked = sorted(later, key=lambda s: (0, abs(s["min"] - want_min), s["min"]) if s["date"] == want_date
                    else (1, s["date"], s["min"]))[:n]
    return sorted(picked, key=lambda s: (s["date"], s["min"]))


def pick_slot(slots, want_date: str, want_time, not_before: str | None = None) -> dict:
    """{'ok': True, 'slot': {...}} for an exact open match, else
    {'ok': False, 'unavailable': True, 'reason': ..., 'options': [<=3 nearest {date, time}]}.
    Outside the hours rule: {'ok': False, 'outside_hours': True, 'reason', 'options'}."""
    want_min = parse_time_min(want_time)
    if want_min is None:
        want_min = OPEN_MIN
    ok, why = check_hours(want_date, want_min)
    good = usable(slots, not_before)
    exact = next((s for s in good if s["date"] == want_date and s["min"] == want_min), None)
    if ok and exact:
        return {"ok": True, "slot": {"date": exact["date"], "time": exact["time"]}}
    opts = [{"date": s["date"], "time": s["time"]} for s in nearest(good, want_date, want_min)]
    out = {"ok": False, "options": opts}
    if not ok:
        out.update(outside_hours=True, reason=why)
    else:
        out.update(unavailable=True, reason="requested time not available" if opts else
                   f"no open times on or after {want_date} in the weeks searched")
    return out


def filter_times(slots, start: str, until: str | None = None, after=None, part: str | None = None,
                 not_before: str | None = None, n: int = 3) -> list[dict]:
    """Earliest n open times from `start` (soonest lookup), with optional morning/afternoon/after filters."""
    n = max(1, min(int(n or 3), 10))
    a = parse_time_min(after) if after else None
    part = str(part or "").lower()
    out = []
    for s in usable(slots, not_before):
        if s["date"] < start or (until and s["date"] > until):
            continue
        if part == "morning" and s["min"] >= 12 * 60:
            continue
        if part == "afternoon" and s["min"] < 12 * 60:
            continue
        if a is not None and s["min"] < a:
            continue
        out.append({"date": s["date"], "time": s["time"]})
    return out[:n]


def times_answer(seen, start: str, time=None, part=None, after=None, not_before=None, n: int = 3) -> dict:
    """The find_times decision over the slots read from the scheduler (see driver.py for statuses)."""
    if time:
        want = parse_time_min(time)
        if want is None:
            return {"status": "failed", "options": [], "reason": f"time not understood: {time}"}
        r = pick_slot(seen, start, time, not_before)
        if r["ok"]:
            return {"status": "exact", "options": [r["slot"]]}
        status = "outside_hours" if r.get("outside_hours") else ("taken" if r["options"] else "none")
        return {"status": status, "options": r["options"], "reason": r.get("reason", ""),
                "requested": {"date": start, "time": fmt_min(want)}}
    until = add_days(start, SEARCH_DAYS)
    opts = filter_times(seen, start, until, after, part, not_before, n)
    return {"status": "soonest" if opts else "none", "options": opts, "searched_through": until}


# ---- service matching: what the caller said -> one of the scheduler's service labels --------
# Checked in order: brake words beat a plain "noise" ("grinding noise when I brake" = brakes).
SERVICE_KEYWORDS = [
    (r"\bbrak(e|es|ing)\b|squeal|grind", "brake"),
    (r"\ba/?c\b|air ?condition|blow(s|ing)? (warm|hot)|not (blowing|cooling) cold", "a/c"),
    (r"shak|pull(s|ing|ed)?\b|vibrat|wobbl|shimm|alignment", "alignment"),
    (r"check engine|engine light|warning light|running rough|runs rough|rough idle|\bidl(e|es|ing)\b|nois|knock|stall|misfir|hesitat",
     "check engine"),
    (r"\boil\b", "oil"),
    (r"rotat", "tire rotation"),
    (r"batter|won'?t start|slow start|dead", "battery"),
]


def match_service(want, labels: list[str]) -> int:
    """Index of the best label: case-insensitive prefix, then substring, then symptom keywords; -1 if none."""
    w = re.sub(r"\s+", " ", str(want or "")).strip().lower()
    if not w:
        return -1
    low = [re.sub(r"\s+", " ", x).strip().lower() for x in labels]
    for i, x in enumerate(low):
        if x.startswith(w):
            return i
    for i, x in enumerate(low):
        if re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", x):   # whole words: "ac" is not in "replacement"
            return i
    for rx, label in SERVICE_KEYWORDS:
        if re.search(rx, w):
            for i, x in enumerate(low):
                if label in x:
                    return i
    return -1
