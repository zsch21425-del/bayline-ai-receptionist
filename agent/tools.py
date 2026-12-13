"""Tool schemas the voice model sees, and the speakable results it gets back.

Results carry plain words ("say") plus the exact date/time to pass back to book_service. They
never carry selectors, paths or customer data the model might echo.
"""
from __future__ import annotations

from . import dates as D

_s = {"type": "string"}

FIND_TIMES = {
    "type": "function",
    "name": "find_times",
    "description": (
        "Check the shop's online schedule. READ-ONLY: books nothing. Call it as soon as you know the service and "
        "when they'd like to come in, BEFORE asking for their name. Say one short line first: 'One moment while I "
        "check the schedule.' With a time: returns open (that exact time is free), taken or outside_hours (with up "
        "to 3 nearest open options). Without a time: returns soonest (up to 3 options). Also none, need_info, busy "
        "or failed. Never name a day or time as open unless this tool returned it on this call."),
    "parameters": {"type": "object", "properties": {
        "service": {**_s, "description": "One service from the menu, e.g. Brake Inspection, or General Repair Request"},
        "problem": {**_s, "description": "One sentence on what's going on with the car"},
        "date": {**_s, "description": "YYYY-MM-DD from the Today list, or \"soonest\""},
        "time": {**_s, "description": "Start time they asked for, like 10:30 AM. Omit if they didn't name one"},
        "part": {"type": "string", "enum": ["any", "morning", "afternoon"],
                 "description": "Morning (before noon) or afternoon, only if they said so"},
        "after": {**_s, "description": "Earliest start they can do, like 10:00 AM, only if they said one"},
    }, "required": ["service", "date"]},
}

BOOK_SERVICE = {
    "type": "function",
    "name": "book_service",
    "description": (
        "Book the appointment on the shop's online scheduler and confirm it. Call it only after the caller picked "
        "one of the times find_times returned on this call, and you have their first and last name and phone. "
        "Pass the picked date and time exactly. Say 'One moment while I book that.' first. Returns booked (with a "
        "confirmation code), taken (with new options), check_first, outside_hours, need_info, busy or failed. "
        "Never say the appointment is set before it returns booked."),
    "parameters": {"type": "object", "properties": {
        "service": {**_s, "description": "The service, same as for find_times"},
        "problem": {**_s, "description": "One sentence on what's going on"},
        "date": {**_s, "description": "YYYY-MM-DD of the picked option"},
        "time": {**_s, "description": "Start time of the picked option, like 10:15 AM"},
        "first_name": _s, "last_name": _s,
        "phone": {**_s, "description": "Best callback number, 10 digits"},
        "email": {**_s, "description": "Only if they want an email confirmation"},
        "vehicle": {"type": "object", "properties": {
            "year": {**_s, "description": "4 digits"}, "make": _s, "model": _s}},
    }, "required": ["service", "date", "time", "first_name", "last_name"]},
}

TRANSFER = {
    "type": "function",
    "name": "transfer_to_manager",
    "description": (
        "Transfer the caller to a manager. Use when the caller asks for a manager, a person or someone real, or "
        "says yes to your offer of a manager. First say: 'Sure, I'll get a manager for you. I'm also sending the "
        "manager a summary of this call, so you won't have to repeat yourself.' Then call this IMMEDIATELY in the "
        "same turn. Returns failed if nobody could pick up (then take a message)."),
    "parameters": {"type": "object", "properties": {
        "reason": {**_s, "description": "One sentence: why they need a manager"},
        "caller_name": {**_s, "description": "The caller's name, if you know it"},
        "mood": {"type": "string", "enum": ["calm", "frustrated", "upset"]},
    }, "required": ["reason"]},
}

END_CALL = {
    "type": "function",
    "name": "end_call",
    "description": "Hang up. Use only right after you have said goodbye.",
    "parameters": {"type": "object", "properties": {}, "required": []},
}

MOVE_BOOKING = {
    "type": "function",
    "name": "move_booking",
    "description": (
        "Move the caller's existing appointment to a new time on the shop's website. First call find_times for "
        "the new day and time and let the caller pick one of the returned times; then call this with the "
        "appointment's confirmation code and the picked date and time. Say 'One moment while I move that.' first. "
        "Returns moved, taken (with new options), check_first, not_found, need_info, busy or failed. Never say it's "
        "moved before it returns moved."),
    "parameters": {"type": "object", "properties": {
        "ref": {**_s, "description": "Confirmation code, like BAC-12345 (from the caller's records or the caller)"},
        "date": {**_s, "description": "YYYY-MM-DD of the picked new time"},
        "time": {**_s, "description": "Picked new start time, like 10:15 AM"},
    }, "required": ["date", "time"]},
}

CANCEL_BOOKING = {
    "type": "function",
    "name": "cancel_booking",
    "description": (
        "Cancel the caller's existing appointment on the shop's website. Only after the caller clearly said yes to "
        "'Do you want me to cancel your <service> on <day> at <time>?'. Returns cancelled, not_found, need_info, "
        "busy or failed."),
    "parameters": {"type": "object", "properties": {
        "ref": {**_s, "description": "Confirmation code, like BAC-12345"},
    }, "required": []},
}

TRANSFER_CALL = {
    "type": "function",
    "name": "transfer_call",
    "description": (
        "Warm-transfer the caller to a person in a department. Sales questions (buying a car, trade-in, financing) "
        "-> sales. Parts questions -> parts. Service questions you can't handle, or they want a person -> service. "
        "They ask for a manager, or they're upset and say yes to a manager -> service_manager (sales_manager if "
        "it's about a sale). First say one short line, like 'Just a minute, I'll get you to our sales team.', then "
        "call this IMMEDIATELY in the same turn. Write a short summary so the person answering doesn't make them "
        "repeat themselves. Returns failed if that department can't take calls (then take a message)."),
    "parameters": {"type": "object", "properties": {
        "department": {"type": "string", "enum": ["service", "sales", "parts", "service_manager", "sales_manager"]},
        "reason": {**_s, "description": "One sentence: what they need"},
        "caller_name": {**_s, "description": "The caller's name, if known"},
        "mood": {"type": "string", "enum": ["calm", "frustrated", "upset"]},
        "summary": {**_s, "description": "Up to two sentences for the person answering: who, what, what's been done"},
    }, "required": ["department", "reason"]},
}

TAKE_MESSAGE = {
    "type": "function",
    "name": "take_message",
    "description": (
        "Leave a message for a department when nobody can pick up (or on a text). Get their name, the best "
        "number (the one they're calling from is fine if they say so) and what it's about first. Returns taken."),
    "parameters": {"type": "object", "properties": {
        "department": {"type": "string", "enum": ["service", "sales", "parts", "service_manager", "sales_manager"]},
        "name": _s,
        "callback_number": {**_s, "description": "10 digits, only if different from the number they're calling from"},
        "message": {**_s, "description": "One or two sentences"},
    }, "required": ["department", "message"]},
}

ALL_TOOLS = [FIND_TIMES, BOOK_SERVICE, TRANSFER, END_CALL]           # Grok SIP alternative (Phase 1 set)
RELAY_TOOLS = [FIND_TIMES, BOOK_SERVICE, MOVE_BOOKING, CANCEL_BOOKING, TRANSFER_CALL, TAKE_MESSAGE, END_CALL]
SMS_TOOLS = [FIND_TIMES, BOOK_SERVICE, MOVE_BOOKING, CANCEL_BOOKING, TAKE_MESSAGE]

RULE_WORDS = [
    ("saturday", "On Saturdays the last start time is 2:45 PM."),
    ("weekdays", "On weekdays the last start time is 4:45 PM."),
    ("sunday", "The shop is closed on Sundays."),
    ("before opening", "The first start time is 7:30 AM."),
    ("quarter hour", "Appointments start on the quarter hour, like 10:00 or 10:15."),
]


def rule_words(reason: str) -> str:
    r = (reason or "").lower()
    return next((w for k, w in RULE_WORDS if k in r), "That time isn't open for booking.")


def _opts(options) -> list[dict]:
    return [{"say": D.slot_words(o), "date": o["date"], "time": o["time"]}
            for o in options or [] if o.get("date") and o.get("time")][:3]


def times_result(res: dict) -> dict:
    """booking driver find_times -> what the model sees."""
    st = res.get("status")
    opts = _opts(res.get("options"))
    if st == "exact" and opts:
        return {"status": "open", "slot": opts[0],
                "next": "Tell them that time is open and ask if they'd like it. Don't say it's booked yet."}
    if st in ("taken", "soonest", "outside_hours") and opts:
        out = {"status": st, "options": opts, "say_options": D.options_words(res["options"]),
               "next": "Offer ONLY these times in plain words and ask which works. Don't say it's booked yet."}
        if st == "taken":
            out["next"] = "Say that time is already booked, then " + out["next"][0].lower() + out["next"][1:]
        if st == "outside_hours":
            out["reason"] = rule_words(res.get("reason", ""))
            out["next"] = "Say the reason in plain words, then offer ONLY these times and ask which works."
        return out
    if st in ("taken", "soonest", "outside_hours", "none"):
        return {"status": "none", "next": ("Say nothing's open that matches in the next few weeks. Ask about a "
                                           "different day or part of the day, then call find_times again.")}
    if st == "too_far":
        return {"status": "none", "next": "Say the schedule only goes about twelve weeks out, and ask for an earlier day."}
    if st == "need_info":
        return {"status": "need_info", "missing": ", ".join(res.get("missing") or []),
                "next": "Ask for the missing details one at a time, then call find_times again."}
    if st == "busy":
        return {"status": "busy", "next": "Say it'll take just a moment longer, then call find_times again once."}
    return {"status": "failed", "next": "Apologize once and name no times. Offer a manager or a callback from the shop."}


def book_result(res: dict) -> dict:
    """booking driver book (or a pre-check) -> what the model sees."""
    st = res.get("status")
    if st == "booked":
        slot = res.get("slot") or {}
        return {"status": "booked", "when": D.slot_words(slot) if slot.get("date") else "",
                "service": res.get("service", ""), "confirmation_code": D.spell_ref(res.get("ref", "")),
                "next": "Say the day, time and service back once, then the confirmation code one character at a time."}
    if st == "taken":
        opts = _opts(res.get("options"))
        if opts:
            return {"status": "taken", "options": opts, "say_options": D.options_words(res["options"]),
                    "next": "Say: 'That one just filled up.' Offer only these times; when they pick one, call book_service again."}
        return {"status": "taken", "next": "Say: 'That one just filled up.' Then call find_times again. Name no times yourself."}
    if st == "check_first":
        return {"status": "check_first",
                "next": "That time wasn't checked on this call. Call find_times for it first, then offer what it returns."}
    if st == "outside_hours":
        return {"status": "outside_hours", "reason": rule_words(res.get("reason", "")),
                "next": "Say the reason in plain words, then call find_times for other times."}
    if st == "need_info":
        return {"status": "need_info", "missing": ", ".join(res.get("missing") or []),
                "next": "Ask for the missing details one at a time, then call book_service again."}
    if st == "busy":
        return {"status": "busy", "next": "Say it'll take just a moment longer, then call book_service again once."}
    return {"status": "failed", "next": "Apologize once. Offer to get a manager or have the shop call them back."}


def move_result(res: dict) -> dict:
    st = res.get("status")
    if st == "moved":
        slot = res.get("slot") or {}
        return {"status": "moved", "when": D.slot_words(slot) if slot.get("date") else "",
                "was": D.slot_words(res["old"]) if (res.get("old") or {}).get("date") else "",
                "confirmation_code": D.spell_ref(res.get("ref", "")),
                "next": "Say the new day and time once and that the confirmation code stays the same."}
    if st == "not_found":
        return {"status": "not_found", "next": ("Say you couldn't find that appointment under this phone number. Ask "
                                                "for the confirmation code, or offer to book a new time.")}
    if st == "taken":
        opts = _opts(res.get("options"))
        out = {"status": "taken", "next": "Say that time just filled up. Offer only these times; then call move_booking again."}
        if opts:
            out.update(options=opts, say_options=D.options_words(res["options"]))
        return out
    return {**book_result(res), "next": book_result(res)["next"].replace("book_service", "move_booking")}


def cancel_result(res: dict) -> dict:
    st = res.get("status")
    if st == "cancelled":
        return {"status": "cancelled", "was": D.slot_words(res["old"]) if (res.get("old") or {}).get("date") else "",
                "next": "Say it's cancelled, and ask if they'd like to book a new time."}
    if st == "not_found":
        return {"status": "not_found", "next": "Say you couldn't find that appointment under this phone number. Ask for the confirmation code."}
    if st == "need_info":
        return {"status": "need_info", "missing": ", ".join(res.get("missing") or []),
                "next": "Ask which appointment (the confirmation code), then call cancel_booking again."}
    if st == "busy":
        return {"status": "busy", "next": "Say it'll take just a moment longer, then call cancel_booking again once."}
    return {"status": "failed", "next": "Apologize once. Offer to have the shop call them back."}
