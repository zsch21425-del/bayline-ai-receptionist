# Architecture

Three parts that only talk through narrow interfaces:

```
scheduler/   the shop's own booking website (we own it here; in real life it's the shop's existing page)
booking/     a browser driver that uses that website like a person
agent/       the phone receptionist: transport -> CallSession -> booking driver
```

## 1. A call, step by step (Grok SIP transport)

```mermaid
sequenceDiagram
    participant C as Caller
    participant T as Twilio (number + Elastic SIP Trunk)
    participant X as xAI Grok Voice
    participant S as agent/server.py
    participant CS as CallSession
    participant B as BookingDriver (Chromium)
    participant W as Scheduler site

    C->>T: dials the shop
    T->>X: SIP INVITE (origination URI)
    X->>S: POST /xai/webhook realtime.call.incoming (signed)
    S->>S: verify signature, timestamp, replay, concurrency cap
    S->>X: join wss realtime?call_id=..., session.update (prompt, tools), greeting
    C->>X: "Brakes squeal, Thursday at 10?"
    X->>CS: tool call find_times(service, date, time)
    CS->>B: find_times(...)
    B->>W: Start, Services, Date & time, page weeks, read open slots
    B-->>CS: taken + 3 nearest options
    CS-->>X: {status: taken, options: [...]}
    X->>C: "10 is booked. 9:30, 10:30 or 11:15?"
    C->>X: "9:30. Sam Rivera."
    X->>CS: tool call book_service(... 9:30 ...)
    CS->>CS: guard: 9:30 was returned by find_times on this call
    CS->>B: book(...)
    B->>W: same steps, click 9:30, fill details, press Confirm
    W-->>B: confirmation page BAC-12345
    CS-->>X: {status: booked, confirmation_code: "B-A-C, 1-2-3-4-5"}
    X->>C: reads it back, "anything else?", goodbye
    X->>CS: tool call end_call
    CS->>X: REST hangup
    CS->>CS: build summary from tool results, deliver (console / SMTP)
```

## 2. The scheduler (`scheduler/`)

A stdlib `ThreadingHTTPServer`, no framework. Server-side rendered pages, one in-progress appointment
per browser (cookie -> server-side draft), bookings persisted to `data/scheduler/bookings.json`.

- Hours: Mon-Fri 7:30-5:00 (last start 4:45), Sat 7:30-3:00 (last start 2:45), Sun closed. Quarter
  hours, one car per start time, bookable 12 weeks out. `rules.py`.
- Real availability: each slot gets a stable pseudo-random "already booked" state from
  `(seed, date, time)` (35-75% of a day taken, mornings busier), plus the real bookings on top.
  Same seed = same calendar, which makes demos and tests repeatable. `--now` freezes the clock.
- Confirm re-checks the slot under a lock, so two callers can't take the same time.
- `/bookings` (staff list) and `/api/bookings` (JSON) show what the receptionist booked.

## 3. The booking driver (`booking/`)

`slots.py` is pure logic and carries the rules proven on real calls with an earlier receptionist:
exact match or **nearest 3** (same day closest first, then later days, never earlier, never a
different time booked silently), the **hours rule** on every option (no closed days, no late
Saturdays), `not_before` (no time in the next hour today), soonest-3 with morning/afternoon/after
filters, and symptom-to-service matching ("grinding when I brake" -> Brake Inspection).

`driver.py` runs each job in a fresh Chromium context (no half-finished booking can leak between
jobs), walks the pages like a person (click Start, tick the service, type the note and vehicle,
click Continue, page "Next week" until the date is on screen, read the open buttons), and either
stops there (`find_times`, read-only) or clicks the slot, fills the details and presses Confirm
(`book`). It verifies the confirmation page shows the slot it asked for. One job at a time; a second
concurrent job gets `busy`. Optional screenshots per job, optional headed + slow-mo for the video.

## 4. The receptionist (`agent/`)

### Transport interface (`agent/transports/base.py`)

`CallSession` never touches Twilio or xAI. A transport yields normalized events
(`caller_text`, `assistant_text`, `tool_call`, `speech_started`, `idle`, `error`, `closed`) and
implements `start`, `send_tool_result`, `say`, `hangup`, `transfer`.

| Transport | Speech | Turn-taking + tool calls | Transfer | Status |
| --- | --- | --- | --- | --- |
| `grok_sip` | xAI speech-to-speech | xAI realtime model | xAI REST `refer` -> SIP REFER via the Twilio trunk | Implemented |
| `conversation_relay` | Twilio STT/TTS | our `TurnEngine` (any LLM) | `end` + `handoffData` -> `<Connect action>` -> `<Dial>` | Stub: mechanics + tests done, LLM engine is Phase 2 |

### ConversationRelay (Phase 2) in more detail

```
POST /twilio/voice   (X-Twilio-Signature checked)  ->  <Connect action="/twilio/handoff">
                                                         <ConversationRelay url="wss://.../twilio/relay" welcomeGreeting="..."/>
                                                       </Connect>
WS   /twilio/relay   in:  setup | prompt{voicePrompt,last} | interrupt | dtmf | error
                     out: text{token,last} | end{handoffData}
POST /twilio/handoff (after the relay ends)         ->  <Dial> the manager, or <Hangup/>
```

`ConversationRelayTransport` turns `prompt` into `caller_text`, asks the `TurnEngine` what to do,
speaks `Say` actions as `text` messages and emits `ToolCall` actions as `tool_call` events, so the
same `CallSession` runs the same four tools with the same guards. Phase 2 only has to implement
`TurnEngine` (start / user_turn / tool_result) on a chosen LLM. `NotConfiguredEngine` ends the call
politely until then. Re-check message field names against Twilio's current ConversationRelay docs
before going live.

### CallSession (`agent/session.py`)

| Tool | What it does | Guards |
| --- | --- | --- |
| `find_times(service, date, time?, part?, after?)` | Read-only lookup through the driver | dates resolved in shop time ("next Tuesday"), today only from now + 1 h, 12-week cap, 8 lookups per call |
| `book_service(service, date, time, first/last name, phone?, email?, vehicle?)` | Books and confirms | must be a time `find_times` returned on this call (`check_first`), hours rule before the browser, phone falls back to caller ID, 4 attempts, 2 failures max |
| `transfer_to_manager(reason, caller_name?, mood?)` | Transfer via the transport | waits for the line to finish; failure -> "take a message" |
| `end_call()` | Hang up after goodbye | waits for the goodbye to finish |

Results are plain, speakable fields (`say`, `say_options`, `next`) plus the exact date/time to pass
back. Timers: absolute call limit (says a line, hangs up), idle hang-up after N silent intervals.

### After the call (`agent/report.py`)

The summary is built from what the tools did (booked slot, confirmation code, lookups, transfer
result and mood), not from a model's paraphrase, then printed to the console and optionally emailed
via your own SMTP server. Nothing is sent anywhere by default.

### Webhook security (`agent/webhook.py`)

- xAI: Standard Webhooks v1 (HMAC-SHA256 over `id.timestamp.body`), 300 s tolerance, replay
  de-dupe by `webhook-id`, fail closed if no secret is configured.
- Twilio: `X-Twilio-Signature` (HMAC-SHA1 over URL + sorted params) on `/twilio/voice` and `/twilio/handoff`.

## 5. Tests

All offline: `python -m unittest discover -s tests -t .` (pytest collects them too).
See BUILD-REPORT.md for counts. The browser tests run a real headless Chromium against a scheduler
on a random local port with a frozen clock, and one end-to-end test drives a whole call (fake realtime
model -> session -> real browser -> real scheduler).
