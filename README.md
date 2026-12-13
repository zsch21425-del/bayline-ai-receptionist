# Bayline Auto Care: a phone receptionist that really books

Call the shop, say "my brakes are squealing, can I come in Thursday at 10?", and while you're still on
the line the AI receptionist opens the shop's own online scheduler in a browser, checks Thursday,
tells you 10:00 is taken but 9:30, 10:30 or 11:15 are open, takes your name, and **presses Confirm**.
You hang up with a confirmation code, the booking shows up on the shop's schedule, and the owner gets
a call summary.

Bayline Auto Care is a made-up independent repair shop. Everything here is generic and open source (MIT).

## Who it's for

Small service businesses (auto shops, salons, clinics, trades) that already have an online booking
page but miss calls while they're under a car. Most "AI receptionists" take a message. This one uses
the booking page the shop already has, the same way a front-desk person would, so there's no
calendar API to integrate and nothing new for the shop to learn.

## How Twilio is used

| Piece | Twilio product | Status |
| --- | --- | --- |
| The shop's phone number | Twilio Programmable Voice number | Phase 2 (judge number) |
| Carrying the call to the voice model | **Elastic SIP Trunking** (origination URI to xAI's SIP endpoint, call transfer enabled) | Implemented (`agent/transports/grok_sip.py`) |
| "Get me a manager" | SIP REFER through the trunk to the manager's phone | Implemented |
| Alternative transport: Twilio speech in/out, our own LLM + tools | **ConversationRelay** (`<Connect><ConversationRelay>`), websocket text in/out | Interface, TwiML, message mapping and tests done; LLM engine stubbed (Phase 2) |
| Webhook security | `X-Twilio-Signature` validation on the TwiML webhooks | Implemented + tested |

The voice model in the SIP path is **xAI Grok Voice** (speech-to-speech realtime with tool calling).

## Architecture

```mermaid
flowchart LR
    caller([Caller]) -->|PSTN| num[Twilio number]
    num -->|Elastic SIP Trunk| xai[xAI Grok Voice<br/>realtime SIP]
    xai -->|signed webhook<br/>realtime.call.incoming| srv[agent/server.py]
    srv <-->|realtime websocket<br/>events + tool calls| xai
    srv --> sess[CallSession<br/>tools + guards]
    sess -->|find_times / book| drv[booking/driver.py<br/>Playwright Chromium]
    drv -->|clicks like a person| sch[scheduler/<br/>shop's booking site]
    sess -->|transfer_to_manager| xai
    xai -->|SIP REFER| mgr([Manager's phone])
    sess -->|after the call| rep[Summary:<br/>console / email]

    num -. Phase 2 .-> cr[Twilio ConversationRelay]
    cr -. websocket text .-> srv
```

More detail: [ARCHITECTURE.md](ARCHITECTURE.md).

## What the receptionist will and won't do

- **Checks before it offers.** It calls `find_times` before taking a name, and only offers times that
  came back. `book_service` refuses any time `find_times` didn't return on this call (enforced in code).
- **Never offers a closed day.** Sundays and late Saturday starts are filtered out of every option.
- **Nearest three.** If 10:00 is taken it offers the three closest open times (same day first), and
  never books a different time on its own.
- **Really books.** `book_service` walks Start, Services, Date & time, Your details and presses
  Confirm; the confirmation code is read back one character at a time.
- **Gets a person.** Asked for a manager (or when the caller is upset and says yes to one), it says it's
  sending the manager a summary and transfers in the same turn. If nobody picks up it takes a message.
- **Never claims to be human.** It says it's an AI assistant whenever asked.
- **Cost guards.** Absolute call timer, idle hang-up after two silent intervals, concurrent-call cap.

## Run it locally (no phone, no keys)

Needs Python 3.11+ and a Playwright Chromium.

```bash
pip install -r requirements.txt
python -m playwright install chromium

# 1. the shop's booking site
python -m scheduler.server --port 8800 --now 2027-01-04T08:00
#    open http://127.0.0.1:8800/book/  and  http://127.0.0.1:8800/bookings

# 2. a full simulated call: scripted model -> real session -> real browser -> real scheduler
python scripts/offline_call.py
BOOKING_HEADLESS=0 BOOKING_SLOW_MO_MS=300 python scripts/offline_call.py   # watch it click

# 3. all tests (offline)
python -m unittest discover -s tests -t .      # or: pytest -q tests
```

## Run it on a real phone line (Phase 2)

1. `cp .env.example .env` and fill in `XAI_API_KEY`, `TRANSFER_TARGET`, `PUBLIC_BASE_URL`.
2. Twilio: create an Elastic SIP Trunk, origination URI `sip:+1NUMBER@sip.voice.x.ai;transport=tls`,
   enable call transfer, attach the number.
3. xAI: register the number as a Direct SIP number (`byo_trunk`) with webhook
   `${PUBLIC_BASE_URL}/xai/webhook`; put the signing secret it returns in `XAI_WEBHOOK_SECRET`.
4. Run the scheduler and `python -m agent.server` behind an HTTPS tunnel. Call the number.

## Repo map

| Path | What |
| --- | --- |
| `scheduler/` | The shop's booking site: stdlib HTTP server, hours rules, seeded availability, bookings list + JSON |
| `booking/slots.py` | Pure slot logic: hours rule, exact match, nearest 3, soonest, service matching |
| `booking/driver.py` | Playwright driver: `find_times(...)`, `book(...)` |
| `agent/session.py` | One call: tools, guards, timers, summary (transport-agnostic) |
| `agent/transports/` | `base.py` interface, `grok_sip.py` (done), `conversation_relay.py` (Phase 2 stub) |
| `agent/server.py` | Webhooks: `/xai/webhook`, `/twilio/voice`, `/twilio/relay`, `/twilio/handoff` |
| `agent/prompt.md` | The receptionist's instructions |
| `tests/` | Offline tests (scheduler, driver in a real browser, signatures, tools, relay, repo hygiene) |

## License

MIT, see [LICENSE](LICENSE).
