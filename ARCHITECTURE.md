# Architecture

Three parts that only talk through narrow interfaces:

```
scheduler/   the shop's own booking website (we own it here; in real life it's the shop's existing page)
booking/     a browser driver that uses that website like a person
agent/       the receptionist: Twilio Agent Connect (ConversationRelay) -> Conversation -> CallSession -> driver
```

## 1. A call, step by step (Agent Connect + ConversationRelay)

```mermaid
sequenceDiagram
    participant C as Caller
    participant T as Twilio (number + ConversationRelay)
    participant A as agent_connect.py (Agent Connect VoiceChannel)
    participant L as LLM (OpenAI-compatible)
    participant CS as CallSession (tools + guards)
    participant B as BookingDriver (Chromium)
    participant W as Scheduler site
    participant V as /live screen

    C->>T: dials the shop
    T->>A: POST /twilio/voice (signed)
    A->>A: Guard: blocklist, per-caller + daily limits, concurrency
    A->>A: CustomerMemory: known caller? personal greeting
    A-->>T: TwiML Connect(action=/twilio/handoff) + ConversationRelay(welcomeGreeting, interruptible, ...)
    T->>A: websocket /ws: setup (signed)
    T->>C: speaks the welcome greeting
    C->>T: "Brakes squeal, Thursday at 10?"
    T->>A: prompt{voicePrompt, last:true}
    A->>L: chat.completions(stream, tools)
    L-->>A: tool_call find_times(...)
    A->>T: text "One moment while I check the schedule." (last:false)
    A->>CS: find_times
    CS->>B: find_times(...)
    B->>W: Start, Services, Date & time, page weeks, read open slots
    B-->>V: each step + a screenshot (private fields blurred)
    B-->>CS: taken + 3 nearest
    A->>L: tool result
    L-->>A: tokens "10 is booked. 9:30, 10:30 or 11:15?"
    A->>T: text tokens ... last:true
    C->>T: "10:30. Sam Rivera."
    A->>CS: book_service (guard: 10:30 was returned on this call)
    CS->>B: book -> Confirm -> BAC-12345
    A-->>C: (Twilio SMS) confirmation text
    A-->>V: booked card, text card
    L-->>A: reads the code back, "anything else?"
```

### Interruptions (barge-in)

ConversationRelay plays our text tokens as they arrive. When the caller talks over the agent, Twilio
stops playback and sends `interrupt{utteranceUntilInterrupt}`; Agent Connect gives that to
`on_interrupt`.

- If the reply is still streaming, `Conversation.reply` is cancelled. The rest of the LLM output is
  dropped and the assistant message in the history is cut to what was actually spoken, plus a
  `[cut off by the caller]` marker, so the model knows the caller didn't hear the rest.
- If the reply had already finished, the last assistant message is trimmed to the utterance.
- Tools run under `asyncio.shield`. A booking that's already clicking Confirm finishes instead of
  being left half done, and `settle()` adds its result to the history before the next turn.

Turn-taking options from env: `interruptible=speech`, `ignoreBackchannel=true`, an interruptible
welcome greeting, `dtmfDetection` (0 = a person), speech hints for service names, and an optional
`ttsProvider`/`voice` and `transcriptionProvider`/`speechModel`. Agent Connect layers TwiML options
from lowest to highest priority: SDK defaults, then host options, then our `default_twiml_options`,
then per-call options. That's why the greeting is set per call (personalized for returning callers)
and not in the defaults.

### Warm handoff to a department

```mermaid
sequenceDiagram
    participant C as Caller
    participant T as Twilio
    participant A as agent_connect.py
    participant D as Department phone

    C->>A: "Can I talk to sales about a trade-in?"
    A->>A: transfer_call(department=sales, reason, name) -> allow-list check -> Handoff summary
    A-->>D: (optional SMS) summary text
    A->>T: text "I'll put you through to Sales..." then end{handoffData: {reason: transfer, handoff: id}}
    T->>A: POST /twilio/handoff (Connect action, signed)
    A->>A: re-check the number is in the department allow-list
    A-->>T: Dial(timeout, answerOnBridge, action=/twilio/dial-result?h=id) Number(url=/twilio/whisper?h=id)
    T->>D: rings
    D->>T: answers
    T->>A: POST /twilio/whisper?h=id
    A-->>T: Say "Bayline AI receptionist: Sam Rivera, about a trade-in..." (staff only)
    T->>C: bridged to the person
    T->>A: POST /twilio/dial-result (completed / no-answer / busy)
    A-->>T: no answer: a NEW ConversationRelay session ("Sales didn't pick up, I can take a message")
```

If nobody answers, the call comes back to the AI with the same history. It takes a message
(`take_message`) and offers a callback. The model only picks a department name, never a number. The
number comes from `DEPT_*_NUMBER` env, and both the tool and the `/twilio/handoff` webhook check it
against the allow-list.

### Texts (Programmable Messaging)

- After `book_service`, `move_booking` or `cancel_booking` succeeds, the customer gets a text, rate-limited per number.
- An inbound text hits `POST /twilio/sms` (signed). We answer the webhook at once with empty TwiML and
  run the reply in the background, because the browser can take longer than Twilio's webhook
  timeout. The same `Conversation` and `CallSession` run with `SMS_TOOLS`, keyed by phone number.
  That means "can we do Friday instead?" uses the same check-first, nearest-3 and ownership guards
  as a call. STOP/HELP are left to Twilio's opt-out handling.
- In relay-only mode (no `TWILIO_CONVERSATION_CONFIGURATION_ID`), Agent Connect's own SMS channel
  needs Conversation Orchestrator, so we use our own webhook. With an orchestrator config,
  `on_message_ready` also routes `channel == "SMS"` to the same text handler.

### Memory and returning callers

`agent/memory.py` stores, per caller phone number, the name, bookings (ref, service, slot, status)
and the last contact in `data/memory/customers.json`. When a known number calls:

- The welcome greeting is personal ("Hi Sam ... are you calling about your brake inspection on Thursday?").
- The prompt gets a memory block listing their upcoming bookings.
- `move_booking` and `cancel_booking` only accept a booking this number owns. The website also checks
  the phone on the booking.

Moves and cancels go through the website's own "Manage a booking" pages (`/book/manage`), the way a
customer would do it. `POST /api/callback` (admin token) calls a known customer back about a
booking through Agent Connect's `initiate_outbound_conversation`. It is limited per number per day.

### The live screen (`/live`)

`LiveBus` (in-process) fans events out over Server-Sent Events to `/live/events`. It sends call
start/end, transcript lines, each driver step with an optional JPEG screenshot, and
booked/moved/cancelled/text/handoff/message cards. Before anything is published, every phone
number is masked to its last four digits. Before each screenshot the driver injects a style that
blurs fields marked `data-private` (last name, phone, email). `/live` can require `?k=LIVE_TOKEN`.

## 2. The scheduler (`scheduler/`)

A stdlib `ThreadingHTTPServer`, no framework. Pages are rendered on the server. Each browser has one
in-progress appointment (cookie -> server-side draft), and bookings are saved to
`data/scheduler/bookings.json`.

- **Hours:** Mon-Fri 7:30-5:00 (last start 4:45), Sat 7:30-3:00 (last start 2:45), Sun closed.
  Starts are on the quarter hour, one car per start time, bookable 12 weeks out. See `rules.py`.
- **Realistic availability:** each slot gets a stable pseudo-random "already booked" state from
  `(seed, date, time)` (35-75% of a day taken, mornings busier), with the real bookings on top. The
  same seed gives the same calendar, so demos and tests repeat. `--now` freezes the clock.
- **Locked confirm:** Confirm re-checks the slot under a lock, so two callers can't take the same time.
- **Manage a booking:** `/book/manage` finds a booking by confirmation code + phone, and then
  "Change time" (the same week view) or "Cancel appointment". Moves keep a history, and cancelled
  bookings free the slot.
- **Staff views:** `/bookings` (staff list with status) and `/api/bookings` (JSON).

## 3. The booking driver (`booking/`)

`slots.py` is pure logic. It carries the rules proven on real calls with an earlier receptionist:

- Exact match, or the **nearest 3**: same day closest first, then later days, never earlier, and
  never a different time booked without asking.
- The **hours rule** on every option: no closed days, no late Saturdays.
- `not_before`: no time in the next hour today.
- Soonest 3, with morning/afternoon/after filters.
- Symptom-to-service matching ("grinding when I brake" -> Brake Inspection).

`driver.py` runs each job in a fresh Chromium context, so no half-finished booking can leak between
jobs. It walks the pages like a person: click Start, tick the service, type the note and vehicle,
click Continue, page "Next week" until the date is on screen, and read the open buttons. Then it
either stops (`find_times`, read-only) or clicks the slot, fills the details and presses Confirm
(`book`). `move` and `cancel` go through the Manage pages. Each step is reported to `on_step` for the
live screen. One job at a time; a second concurrent job gets `busy`.

## 4. The receptionist (`agent/`)

| File | Role |
| --- | --- |
| `agent_connect.py` | `Receptionist` (Agent Connect `TAC`, `VoiceChannel`, `ConversationRelayProvider` config, callbacks), `RelayTransport`, `make_app` (FastAPI + `TACFastAPIServer`), `main` |
| `conversation.py` | One conversation's LLM loop: streaming tokens, tool calls, fillers, barge-in, two strikes on LLM errors -> polite end |
| `llm.py` | `OpenAICompatLLM` (streams, assembles tool-call deltas) and `ScriptedLLM` (tests) |
| `session.py` | `CallSession`: tools + guards, shared by voice, SMS and the Grok path |
| `tools.py` | Tool schemas and speakable results; `RELAY_TOOLS`, `SMS_TOOLS`, `ALL_TOOLS` (Grok) |
| `departments.py` | Allow-list from env, `Handoff` summary/whisper, Dial/whisper TwiML |
| `memory.py`, `sms.py`, `live.py`, `guard.py`, `report.py` | Caller memory, texts, live screen, anti-abuse, after-call summary |
| `prompt_relay.md` | The Agent Connect prompt (AI disclosure, check first, departments, mind changes) |
| `server.py`, `transports/grok_sip.py`, `prompt.md` | The Elastic SIP + xAI Grok Voice alternative |

### Tools (`CallSession`)

| Tool | What it does | Guards |
| --- | --- | --- |
| `find_times(service, date, time?, part?, after?)` | Read-only lookup in the browser | Dates in shop time, today only from now + 1 h, 12-week cap, 8 lookups per call |
| `book_service(...)` | Books and confirms | The time must have been returned on this call (`check_first`); hours rule; phone falls back to caller ID |
| `move_booking(ref?, date, time)` | Moves a booking on the Manage pages | The caller must own it (memory + phone on the website); check-first; taken -> nearest 3, nothing changed |
| `cancel_booking(ref?)` | Cancels on the Manage pages | Ownership; the caller must say yes first (prompt) |
| `transfer_call(department, reason, ...)` | Warm handoff | Allow-listed departments only; not configured -> take a message |
| `take_message(...)` | Message for staff (report + live screen) | |
| `end_call()` | Hang up after goodbye | |

### Time, idle and summary

- **Time limit:** `MAX_CALL_SECONDS` (7 minutes on the judge line). The agent says a line and hangs up.
- **Idle:** ConversationRelay has no idle event, so we time silence ourselves. The agent asks "Are
  you still there?", then hangs up.
- **Summary:** after the call, `agent/report.py` builds it from what the tools did (booked/moved/cancelled,
  codes, transfers, messages) plus the transcript. It goes to the console, or by SMTP if configured.

## 5. Anti-abuse (public judge line)

| Risk | Guard |
| --- | --- |
| Someone calls in a loop | `CALLS_PER_CALLER_PER_HOUR` / `_PER_DAY`, `CALLS_PER_DAY_TOTAL`, `BLOCKED_NUMBERS`; refused calls hear a short line and `<Hangup/>` |
| Long calls burning minutes | `MAX_CALL_SECONDS`, idle hang-up, `MAX_CONCURRENT_CALLS` (others hear a busy line) |
| Toll fraud through transfers | The model picks a department name; numbers come only from env and are re-checked at `/twilio/handoff` |
| Text or callback floods | `SMS_PER_NUMBER_PER_HOUR`, `CALLBACKS_PER_NUMBER_PER_DAY`, only known customers get callbacks |
| Forged webhooks | `X-Twilio-Signature` on `/twilio/*`, the relay websocket and Agent Connect's callbacks; the app fails closed with a random token if none is set |
| Admin surface | `/api/callback` and `/admin` need `ADMIN_TOKEN`; disabled when it's empty |
| Privacy on the live screen | Phone numbers masked, `data-private` fields blurred in screenshots, optional `LIVE_TOKEN` |

Spend: see JUDGE-ACCESS.md.

## 6. The Elastic SIP alternative

`python -m agent.server`: Twilio Elastic SIP Trunk -> xAI Grok Voice (speech-to-speech realtime)
-> signed `/xai/webhook` -> the same `CallSession` through `transports/grok_sip.py`. Transfers use SIP
REFER through the trunk. This was Phase 1 and is still tested. It is kept as an alternative for
shops that want a speech-to-speech model.

## 7. Tests

All offline: `.venv/bin/python -m pytest -q`. They use a scripted LLM (`ScriptedLLM`), a fake
ConversationRelay websocket, and a fake Twilio REST client and SMS sender. The browser tests run a
real headless Chromium against a real scheduler on a random local port with a frozen clock. See
BUILD-REPORT.md for counts.
