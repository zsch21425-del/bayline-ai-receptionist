# Bayline Auto Care: a phone receptionist that really books

Call the shop and say "my brakes are squealing, can I come in Thursday at 10?". While you're still on
the line, the AI receptionist opens the shop's own online scheduler in a browser and checks Thursday.
It tells you 10:00 is taken but 9:30, 10:30 or 11:15 are open, takes your name, and **presses
Confirm**. A text with your confirmation lands before you hang up. Reply "can we do Friday instead?"
and it moves the booking on the same website. Ask for sales and it puts you through to a person,
who first hears a short summary of who you are and what you need.

A `/live` screen shows all of it as it happens: the transcript, each browser step, screenshots of
the booking page (with private fields blurred) and the texts going out.

Bayline Auto Care is a made-up independent repair shop. Everything here is generic and open source (MIT).

## Built on Twilio Agent Connect + ConversationRelay

The main path is **Twilio Agent Connect** (the `twilio-agent-connect` Python SDK, `tac`) in
**ConversationRelay mode**. Twilio does speech-to-text, text-to-speech and turn-taking; our LLM
decides what to say and which tool to call.

| Piece | Twilio product / SDK class | Where |
| --- | --- | --- |
| The shop's phone number | Programmable Voice number, voice URL `/twilio/voice` | `scripts/provision_twilio.py` |
| Speech in/out, turn-taking, barge-in | **ConversationRelay** via Agent Connect `VoiceChannel` + `ConversationRelayProvider` (`interruptible`, `ignoreBackchannel`, `welcomeGreeting`, DTMF detection, optional ElevenLabs/Google voice) | `agent/agent_connect.py` |
| The websocket + TwiML + call-event server | Agent Connect `TACFastAPIServer` (`/ws`, `/conversation-relay-callback`), signature-checked | `agent/agent_connect.py` |
| Warm transfer to a department | ConversationRelay `end` + `handoffData` -> `<Connect action>` -> `<Dial><Number url="/twilio/whisper">` (the whisper plays to staff only), `<Dial action>` for no-answer | `agent/departments.py` |
| Confirmation texts, "change it by text" | Programmable Messaging (outbound + inbound `/twilio/sms`, same agent and tools) | `agent/sms.py`, `agent/agent_connect.py` |
| Outbound callback ("call me back about my booking") | Agent Connect `initiate_outbound_conversation` | `Receptionist.callback` |
| Webhook security | `X-Twilio-Signature` on every Twilio webhook and the relay websocket | Agent Connect `build_http_signature_dependency` |
| Alternative transport | **Elastic SIP Trunking** -> xAI Grok Voice speech-to-speech | `agent/server.py`, `agent/transports/grok_sip.py` |

The LLM is any OpenAI-compatible chat-completions endpoint (`LLM_BASE_URL`, `LLM_API_KEY`,
`LLM_MODEL`; xAI by default). Replies stream to ConversationRelay token by token (`last:false` ...
`last:true`) with tool calling.

## Architecture

```mermaid
flowchart LR
    caller([Caller]) -->|PSTN| num[Twilio number]
    num -->|POST /twilio/voice<br/>signed| app[agent/agent_connect.py<br/>Receptionist]
    app -->|TwiML Connect + ConversationRelay| cr[Twilio ConversationRelay<br/>STT / TTS / turn-taking]
    cr <-->|websocket /ws<br/>prompt / interrupt / dtmf<br/>text tokens / end| tac[Agent Connect<br/>VoiceChannel]
    tac --> conv[Conversation<br/>streaming LLM + tools]
    conv <-->|chat completions<br/>stream + tool calls| llm[(LLM<br/>OpenAI-compatible)]
    conv --> sess[CallSession<br/>guards: check-first,<br/>hours, allow-list]
    sess -->|find / book / move / cancel| drv[booking/driver.py<br/>Playwright Chromium]
    drv -->|clicks like a person| sch[scheduler/<br/>shop's booking site]
    sess -->|confirmation| sms[Twilio Messaging]
    sms -->|reply 'Friday instead?'<br/>POST /twilio/sms| app
    sess -->|transfer_call| cr
    cr -->|Connect action| app
    app -->|Dial + whisper| dept([Sales / Service / Parts / Managers])
    app -->|SSE| live[/live screen/]
    app --> mem[(caller memory)]

    num -. alternative .-> trunk[Elastic SIP Trunk] -.-> grok[xAI Grok Voice] -.-> sess
```

More detail: [ARCHITECTURE.md](ARCHITECTURE.md).

## Features, mapped to the judging criteria

**Technical (real-time, interruptions, latency)**
- Streams LLM tokens straight into ConversationRelay, so the first words play while the rest is still
  being written. When a tool runs, a short filler line ("One moment while I check the schedule") plays first.
- **Barge-in:** when the caller talks over it, the rest of the reply is dropped and the transcript keeps only what
  was actually spoken (Twilio's `utteranceUntilInterrupt`). A booking already in flight finishes
  instead of being left half done (the tool is shielded from cancellation), and its result goes into the next turn.
- `interruptible=speech`, `ignoreBackchannel` ("uh-huh" doesn't cut it off), an interruptible
  `welcomeGreeting`, DTMF detection (press 0 for a person).

**Design (a natural call)**
- **Checks before it offers.** Only times the website actually returned are offered. It gives the
  nearest three, never a closed day, and never books a different time without asking. A booking
  is refused in code unless that time was returned on this call.
- **Changes of mind** mid-call ("actually, make it Friday") and **after the call by text**.
- **Remembers you.** A returning caller is greeted by name, and the agent asks whether they're
  calling about their upcoming booking. It can move or cancel that booking on the website, but only
  one that belongs to the number calling.
- **Warm handoff:** it writes the summary first. Staff hear it as a whisper before the caller is
  connected, and it is optionally texted to them (`DEPT_NOTIFY_SMS`) and posted to the live screen. If nobody answers, the
  call comes back to the AI, which takes a message and offers a callback.

**Impact**
- Small shops miss calls while they're under a car. This uses the booking page the shop already
  has, the way a front-desk person would, so there's no calendar API and nothing new to learn.

**Innovation (beyond a support bot)**
- It operates a real website live, and you can watch it happen on `/live`. The same agent and the
  same tools answer the phone and the texts.

**Safety for a public line**
- Always says it's an AI assistant. Per-caller hourly and daily call limits, a daily total cap, a
  concurrent-call cap, a maximum call length (7 minutes on the judge line) and idle hang-up. Transfers go only to allow-listed
  department numbers from env, and the model can't dial an arbitrary number. SMS and callback rate
  limits, a blocklist, and a token-protected admin page and callback API. Phone numbers are masked
  on the live screen.

## Run it locally (no phone, no keys)

Needs Python 3.11+ and a Playwright Chromium.

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m playwright install chromium

# all tests, offline (scripted LLM, fake Twilio, real browser + real scheduler)
.venv/bin/python -m pytest -q

# the shop's booking site
.venv/bin/python -m scheduler.server --port 8800 --now 2027-01-04T08:00
#   http://127.0.0.1:8800/book/   /book/manage   /bookings

# a whole Grok-path call offline (scripted model -> session -> real browser)
.venv/bin/python scripts/offline_call.py
```

The Agent Connect story end to end (call, book, text, move by text, call back recognized, cancel) is
`tests/test_relay_browser.py::StoryEndToEnd`.

## Run it on a real phone line

1. `cp .env.example .env` and fill in the Twilio, LLM, department and token values.
2. Run the scheduler and `python -m agent.agent_connect` behind an HTTPS tunnel (`deploy/`).
3. `python scripts/provision_twilio.py` (dry run), then `--yes` to point the number at
   `PUBLIC_BASE_URL/twilio/voice` and `/twilio/sms`.
4. Call the number. Open `PUBLIC_BASE_URL/live?k=LIVE_TOKEN` to watch.

The exact go-live checklist is in [BUILD-REPORT.md](BUILD-REPORT.md#phase-3-go-live-steps).

## Repo map

| Path | What |
| --- | --- |
| `scheduler/` | The shop's booking site: book, find/move/cancel a booking, bookings list, JSON API |
| `booking/` | `slots.py` pure slot logic; `driver.py` Playwright driver: find, book, move, cancel, live steps |
| `agent/agent_connect.py` | **Main app**: Agent Connect VoiceChannel, TwiML, handoff/whisper/dial-result, SMS, callback, admin |
| `agent/conversation.py` | Streaming LLM turn loop, tool calls, barge-in handling |
| `agent/llm.py` | OpenAI-compatible streaming client + a scripted fake for tests |
| `agent/session.py` | One conversation's tools and guards (shared by voice, SMS and the Grok path) |
| `agent/departments.py` | Department allow-list, handoff summary, whisper and Dial TwiML |
| `agent/memory.py`, `agent/sms.py`, `agent/live.py`, `agent/guard.py` | Caller memory, texts, the live screen, anti-abuse |
| `agent/server.py`, `agent/transports/grok_sip.py` | The Elastic SIP + Grok Voice alternative |
| `deploy/` | systemd units, cloudflared ingress, nightly demo reset |
| `scripts/provision_twilio.py` | Configure (or buy) the number; dry run unless `--yes` |
| `tests/` | Offline tests |

## License

MIT, see [LICENSE](LICENSE).
