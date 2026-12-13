# Build report: Phase 1 (build + test locally)

Date: 2026-12-13. Everything ran offline on the build machine. No calls, texts, purchases, pushes or
paid API calls were made, and nothing outside this folder was changed.

## Test results

Command (from the repo root):

```bash
python3 -m unittest discover -s tests -t .
```

Result: **Ran 93 tests in about 16 s: OK** (0 failures, 0 errors, 0 skipped).

| File | Tests | Covers |
| --- | --- | --- |
| `tests/test_slots.py` | 14 | Hours rule, exact / nearest-3 / never earlier / closed-day options, not_before, soonest + morning/afternoon/after, dedupe, `times_answer` statuses, symptom-to-service matching |
| `tests/test_scheduler_rules.py` | 10 | Slot grid per day, start reasons, driver rule == scheduler rule (every 5 min, 2 weeks), seeded availability stable + realistic, past/closed/12-week window, booking takes the slot, persistence, no closed/past booking |
| `tests/test_scheduler_http.py` | 6 | Full HTTP flow to a confirmation, bookings list + JSON, taken-slot refusal, week paging bounds, availability API |
| `tests/test_booking_browser.py` | 10 | **Real headless Chromium** against the local scheduler: exact, taken -> 3 nearest (equal to the schedule), Sunday/late Saturday never offered, soonest from a Sunday, paging 6 weeks out, really confirms then the slot is taken, outside hours books nothing, general request fallback, concurrent job -> busy, plus one **end-to-end call** (fake realtime model -> session -> real browser -> real scheduler -> summary) |
| `tests/test_webhook.py` | 16 | xAI Standard Webhooks signature good / several sigs / wrong secret / tampered body / stale + future / missing headers / no secret / wrong version; Twilio signature good/bad + known vector; SIP caller ID; `/xai/webhook` 401 bad + stale, joins once (duplicate ignored), bad call_id, concurrency cap |
| `tests/test_agent_tools.py` | 22 | Tool logic through the Grok SIP transport with a fake realtime session: session.update + greeting, prompt rules, open / taken / Sunday / soonest / need_info / too far, **book refused unless find_times returned the time**, check -> book -> report, time-only pick, slot taken between check and book, need_info, outside hours never reaches the scheduler, transfer connected / failed / not configured, idle hang-up, time limit, transcript, unknown tool, date + time words |
| `tests/test_conversation_relay.py` | 8 | TwiML (`<Connect><ConversationRelay>`), escaping, handoff `<Dial>`/`<Hangup/>`, the same session booking over the relay with a scripted engine, transfer via `end` + handoffData, not-configured engine ends politely, `/twilio/voice` + `/twilio/handoff` signature checks |
| `tests/test_repo_hygiene.py` | 7 | Greps every file git would commit for API keys/tokens/private keys/webhook secrets, E.164 numbers other than 555 fakes, emails other than example.com, third-party names; no .env / brief / log files; scanner self-test |

Also run by hand:
- `python3 scripts/offline_call.py`: scripted call booked "Thursday, January 7th at 7:30 AM" after
  7:45 was taken; summary printed with the confirmation code.
- `python3 scripts/screenshots.py`: screenshots of all six scheduler pages (in `test-artifacts/`, not committed).
- `python3 -m agent.server`: boots, `/health` = ok, an unsigned webhook gets 401 (fails closed).

Build-machine note: pip installs weren't available in this session, so the tests are standard-library
`unittest` (pytest collects them as-is). The installed Playwright's default Chromium build was missing;
the driver falls back to any Playwright Chromium found in `~/.cache/ms-playwright` (or `BOOKING_CHROMIUM`).

## File tree

```
.
├── LICENSE                    MIT
├── README.md                  what / who / how Twilio is used / Mermaid diagram / run steps
├── ARCHITECTURE.md            call sequence, components, transports, guards, security
├── DEMO-SCRIPT.md             < 3 min video, live call in the first 15 s
├── JUDGE-ACCESS.md            template (blanks for Phase 2)
├── BUILD-REPORT.md            this file
├── .env.example               every setting, no values that matter
├── .gitignore                 .env, data/, logs, private briefs, test-artifacts/
├── requirements.txt           aiohttp, websockets, playwright
├── scheduler/                 the shop's booking site (stdlib HTTP server)
│   ├── rules.py               hours, slot grid, services, seeded availability
│   ├── store.py               drafts, availability, bookings (JSON file, locked confirm)
│   ├── server.py              pages: start, services, time (week view), contact, done, /bookings, /api/*
│   └── static/style.css
├── booking/                   browser booking driver
│   ├── slots.py               pure slot logic (rewritten from the proven receptionist rules)
│   └── driver.py              Playwright: find_times(...), book(...)
├── agent/                     the voice receptionist
│   ├── config.py              env -> Config
│   ├── prompt.md              instructions (AI disclosure, check-first, transfer same turn, guardrails)
│   ├── dates.py               "next Tuesday", "2 pm", speakable days/options, Today block
│   ├── tools.py               tool schemas + speakable results
│   ├── session.py             CallSession: tools, guards, timers (transport-agnostic)
│   ├── report.py              after-call summary from tool results; console / SMTP
│   ├── webhook.py             xAI + Twilio signature checks, SIP caller ID
│   ├── server.py              aiohttp: /health, /xai/webhook, /twilio/voice, /twilio/relay, /twilio/handoff
│   └── transports/
│       ├── base.py            Transport interface + Event + SessionSetup
│       ├── grok_sip.py        Twilio Elastic SIP -> xAI Grok Voice realtime (implemented)
│       └── conversation_relay.py  Twilio ConversationRelay (Phase 2 stub)
├── scripts/
│   ├── run_tests.sh           pytest if present, else unittest
│   ├── offline_call.py        a whole call offline (add BOOKING_HEADLESS=0 to watch it)
│   ├── smoke_driver.py        driver smoke run
│   └── screenshots.py         page screenshots for docs/video
└── tests/                     93 offline tests (see above)
```

## What's stubbed or not yet exercised

- **ConversationRelay LLM engine:** `NotConfiguredEngine` raises, so the call ends politely. The
  transport, TwiML, handoff and signature checks are real and tested with a scripted engine.
  ConversationRelay message/attribute names were written from memory: re-check against Twilio's
  current docs.
- **No live call has been made in this repo.** The Grok SIP transport is tested with a fake realtime
  websocket and a fake REST client; its event names and REST endpoints follow the receptionist that
  already runs on live calls, but this codebase hasn't been on a real call yet.
- **Email delivery:** SMTP path is written but untested (default is console). No LLM-written summary
  (kept free of paid calls); the summary comes from tool results + transcript.
- **No deploy files** (systemd unit, tunnel config); run steps only.
- The driver runs in the receptionist process (one browser, one job at a time). The earlier
  production design put the browser in a separate worker process; worth doing before real traffic.

## Phase 2 needs

1. **A Twilio number for judges** (plus an Elastic SIP trunk with transfer enabled, the xAI number
   registration and its webhook secret), an always-on HTTPS host for the scheduler + receptionist,
   and a nightly reset of the demo schedule.
2. **ConversationRelay + an LLM key decision:** pick the LLM for the `TurnEngine` (and who pays for
   it), implement it, and decide whether the submission demos SIP + Grok, ConversationRelay, or both.
3. **The GitHub repo:** create it, push (author identity on these commits is the local git user;
   check it's the one you want public), fill the repo URL into README / JUDGE-ACCESS.
4. **The video:** record per DEMO-SCRIPT.md (live call in the first 15 s, headed browser on screen).
5. **Devpost registration** and the submission form (Track 1: Voice AI Agent), fill JUDGE-ACCESS.md.
6. A manager transfer target for the demo line (a phone that will answer during judging), and a
   human test call before recording.

---

# Build report: Phase 2 (Agent Connect + ConversationRelay, features 1-7)

Date: 2026-12-13. Everything ran offline on the build machine. No calls, texts, purchases, pushes or
paid API calls were made; the LLM is a scripted fake in every test. Nothing was changed outside
this folder: not /opt, not /etc, not systemd, not the Twilio account, not xAI.
`scripts/provision_twilio.py` was **not** run; only its offline test with a fake client was.

## Test results

Command (from the repo root):

```bash
.venv/bin/python -m pytest -q          # or scripts/run_tests.sh
```

Result: **140 passed in about 43 s** (0 failed, 0 skipped).

| File | Tests | Covers |
| --- | --- | --- |
| `tests/test_agent_connect.py` | 16 | Runs over a fake ConversationRelay websocket through the real Agent Connect `VoiceChannel`. **Streaming and booking:** tokens stream `last:false` ... `last:true` and booking sends a text; check-first is enforced; a mind change mid-call; `end` after the goodbye. **Barge-in:** it drops the rest and keeps only what was spoken; an interrupt after generation trims to the utterance; a barge-in during booking never leaves a half booking. **Departments:** sales warm transfer (summary, handoffData, whisper, live card); no answer -> back to the AI to take a message; allow-listed departments only; DTMF 0 gets a person. **Memory:** a returning caller is greeted by name and can cancel; nobody can touch someone else's booking. **Guards:** idle asks, then hangs up; time limit; an LLM failure is polite |
| `tests/test_routes.py` | 14 | Health; every `/twilio/*` route needs a valid signature; `/twilio/voice` returns Agent Connect ConversationRelay TwiML; voice options come from env; rate limit + blocklist; whisper + dial-result routes; an inbound text is answered by the same agent; SMS disabled / STOP does nothing; callback needs the admin token and a known customer; live page + token; a signed relay websocket runs a turn, an unsigned one is refused; SSE replays the current call then streams; phone masking |
| `tests/test_relay_browser.py` | 5 | **Real headless Chromium.** Manage-page cases: move to an exact time; a taken time offers the nearest 3 and changes nothing; cancel, and a wrong phone is refused; private fields are blurred in live screenshots. **End-to-end story:** call -> book -> confirmation text -> move by text -> call back recognized by name -> cancel |
| `tests/test_scheduler_manage.py` | 5 | Find needs code + matching phone; reschedule frees the old slot and keeps the code; move flow and cancel flow over HTTP; not found; a taken slot on move is refused |
| `tests/test_phase2_units.py` | 11 | OpenAI-compatible streaming + tool-call delta assembly (fake client), no key -> no call, tool schema shape, memory (upcoming, greeting, persistence), guard limits (caller/total, concurrency, SMS, callbacks, blocklist), department allow-list, handoff summary + whisper + Dial, confirmation texts, `norm_ref`, tools after a hang-up are answered, not run |
| `tests/test_provision.py` | 4 | Provisioning with a fake Twilio client: a dry run touches nothing and prints no secrets; it buys once, then is idempotent; it updates only the differences and never buys when the configured number is missing; it refuses without https or creds |
| Phase 1 files | 85 | `test_slots` 14, `test_scheduler_rules` 10, `test_scheduler_http` 6, `test_booking_browser` 10, `test_webhook` 16, `test_agent_tools` 22 (Grok path, still green), `test_repo_hygiene` 7 (all new files scanned) |

The Phase 1 stub (`agent/transports/conversation_relay.py`) and its tests
(`tests/test_conversation_relay.py`) were removed. Agent Connect's `VoiceChannel` replaces them.

## Feature -> file map

| Brief item | Where |
| --- | --- |
| Main path: Agent Connect (`TAC`, `VoiceChannel`, `ConversationRelayProviderConfig`, `TACFastAPIServer`, handoff via `pending_handoff_data`) | `agent/agent_connect.py` (`Receptionist`, `RelayTransport`, `make_app`, `main`) |
| LLM: OpenAI-compatible env, streaming, tool calling | `agent/llm.py`, `agent/conversation.py`, `agent/config.py` (`LLM_*`) |
| Barge-in: drop the rest, keep only what was spoken | `agent/conversation.py` (`reply` cancel path, `on_interrupt`, `settle`), `Receptionist.on_interrupt` |
| CR features: interruptible, ignoreBackchannel, welcomeGreeting, voice options, DTMF, `<Connect action>` | `Receptionist.twiml_defaults` / `inbound_twiml` / `on_dtmf`, `/twilio/handoff` |
| 1. Real booking (check first, nearest 3, hours, closed days, mind changes) | `agent/session.py`, `booking/driver.py`, `booking/slots.py`, `agent/prompt_relay.md` |
| 2. Live screen (SSE, transcript, browser steps, screenshots, masking) | `agent/live.py`, `agent/live_page.html`, `booking/driver.py` (`on_step`, `PRIVATE_CSS`) |
| 3. SMS confirmation + change/cancel by text (`SMS_ENABLED`) | `agent/sms.py`, `Receptionist.text` / `text_reply` / `handle_inbound_sms`, `/twilio/sms` |
| 4. Reschedule/cancel + memory + outbound callback | `scheduler/store.py` + `scheduler/server.py` (`/book/manage*`), `booking/driver.py` (`move`, `cancel`), `agent/memory.py`, `Receptionist.callback`, `/api/callback`, `/admin` |
| 5. Departments + warm handoff (summary -> whisper, text, live; no answer -> message + callback) | `agent/departments.py`, `CallSession.transfer_call` / `take_message`, `Receptionist.connect_action` / `whisper` / `dial_result` |
| 6. AI disclosure, no closed days, time limit, idle hang-up, call summary | `agent/prompt_relay.md`, `agent/config.py` (greeting), `booking/slots.py`, `Receptionist` idle loop + `CallSession.start_timer`, `agent/report.py` |
| 7. Anti-abuse (rate limits, max length, allow-listed departments, spend note) | `agent/guard.py`, `agent/departments.py` (`directory`), `/twilio/voice`, JUDGE-ACCESS.md (spend note), ARCHITECTURE.md section 5 |
| Grok Elastic SIP alternative | `agent/server.py`, `agent/transports/grok_sip.py`, `agent/prompt.md` |
| Deploy | `deploy/bayline-receptionist.service`, `deploy/bayline-scheduler.service`, `deploy/cloudflared-ingress.yml`, `deploy/reset-demo.sh`, `scripts/provision_twilio.py` |

## What's real vs stubbed

**Real and tested offline:**
- The Agent Connect SDK itself: `VoiceChannel`, the `TACFastAPIServer` routes and signature checks,
  and its websocket protocol handling (driven by a fake Twilio side).
- Booking, moving and cancelling in a real browser against the real scheduler.
- The live screen, memory, guards, department TwiML and the provisioning logic.

**Faked in tests:**
- The LLM: `ScriptedLLM` everywhere; `OpenAICompatLLM` is tested against a fake streaming client.
- The Twilio REST client: SMS sends, outbound calls, number lookup and purchase.
- The ConversationRelay side of the websocket.

**Not yet exercised live (verify in Phase 3):**
- **No live call, text or LLM request has been made.** The first real call is the Phase 3 smoke test.
- **ConversationRelay attribute values:** confirm `interruptible="speech"` and `ignoreBackchannel` against
  Twilio's current docs. Leave `CR_TTS_PROVIDER` / `CR_VOICE` / `CR_SPEECH_MODEL` empty (Twilio
  defaults) until a voice id is checked.
- **LLM model name:** the `LLM_MODEL` default is `grok-4-fast-non-reasoning`. Confirm it on the xAI account. Any
  OpenAI-compatible endpoint works by env.
- **SMS:** real sending needs A2P 10DLC registration (local number) or toll-free verification, so
  `SMS_ENABLED=false` until approved. Agent Connect's own SMS channel needs Conversation Orchestrator
  (`TWILIO_CONVERSATION_CONFIGURATION_ID`), so in relay-only mode we use our own `/twilio/sms` webhook.
- **Twilio memory backend:** `MEMORY_BACKEND=twilio` (Twilio Conversation Memory) is wired through
  the SDK config but untested. The tested store is the default local JSON one.
- **Whisper:** it relies on Twilio fetching `<Number url>` when staff answer, and `answerOnBridge`
  keeps the caller hearing ringback. Check this on the first real transfer.
- **Browser placement:** the browser still runs inside the receptionist process, one job at a time.

## Phase 3 go-live steps

Do these in order. Steps that spend money or touch an account are marked **(account)**.

1. **Host + tunnel**
   - Clone to `/srv/bayline` on the always-on machine and install:
     `python -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/python -m playwright install chromium`.
   - **(account)** Run `cloudflared tunnel create bayline`.
   - Merge `deploy/cloudflared-ingress.yml` with the real hostnames (`receptionist.<domain>` -> :8790,
     `book.<domain>` -> :8800), then run `cloudflared tunnel route dns` for both.
2. **`.env`** (chmod 600, start from `.env.example`)
   - `PUBLIC_BASE_URL=https://receptionist.<domain>`
   - Twilio: `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_API_KEY`, `TWILIO_API_SECRET`
   - LLM: `LLM_BASE_URL`, `LLM_API_KEY` (a key with a monthly spend cap), `LLM_MODEL`
   - Departments: `DEPT_SALES_NUMBER` and `DEPT_SERVICE_NUMBER` must be phones that answer during
     judging. Set the others or leave them empty. Set `DEPT_NOTIFY_SMS=true`.
   - `ADMIN_TOKEN` and `LIVE_TOKEN`: random values, for example from
     `python -c "import secrets;print(secrets.token_urlsafe(24))"`
   - `MAX_CALL_SECONDS=420`, the default limits, and `SMS_ENABLED=false` for now
   - `SCHEDULER_NOW`: empty for the real clock, or a fixed date for the video
3. **Services**
   - `sudo cp deploy/bayline-*.service /etc/systemd/system/`, then fix `User=` and the paths.
   - `sudo systemctl daemon-reload && sudo systemctl enable --now bayline-scheduler bayline-receptionist`
   - `curl https://receptionist.<domain>/health` should return `ok`.
   - Add `deploy/reset-demo.sh` to root's crontab, nightly.
4. **Number** (about $1-2 a month) **(account)**
   - Run `.venv/bin/python scripts/provision_twilio.py` (dry run) and read the plan.
   - Run it again with `--yes`. If it has to buy a number, add `--area-code NNN`.
   - Put the printed number in `TWILIO_PHONE_NUMBER` and restart the receptionist.
   - Run `--yes` once more: it should say "Nothing to change".
5. **SMS** **(account)**: add the number to an existing A2P-verified messaging service (or register one if you have none).
   - Register A2P 10DLC for the local number: a brand, plus a campaign for customer-initiated
     appointment confirmations and changes. Or use a toll-free number with toll-free verification.
   - When it's approved, set `SMS_ENABLED=true` and restart. Until then calls work and texts are skipped.
6. **Spend guards** **(account):** a Twilio usage trigger (for example, an email at $10/day) and
   the spend limit on the LLM key.
7. **Smoke test.** Call from your own phone with `https://receptionist.<domain>/live?k=LIVE_TOKEN` open.
   1. The greeting says "AI assistant".
   2. Ask for Thursday at 10. It offers the nearest 3; book one, then check `/bookings`. Once SMS is
      on, the text should arrive.
   3. Talk over it once: it stops at once.
   4. Ask for sales. The department phone rings and hears the whisper. Let it ring out once: the call
      comes back to the AI, which takes a message.
   5. Reply to the text "move it to Friday morning", then check `/bookings`.
   6. Call again from the same phone. It should greet you by name; cancel the booking.
   7. Press 0 mid-call. It should transfer to service.
   8. Make a 5th call within an hour from the same phone. It should hear the busy line.
   9. Read the after-call summaries in the receptionist log (`journalctl -u bayline-receptionist`).
      The number's call and message logs in the Twilio Console should show no errors.
8. **Finish:** fill in JUDGE-ACCESS.md (number, hours, hostnames, live link, department phone) and the
   repo URL, then record per DEMO-SCRIPT.md.
