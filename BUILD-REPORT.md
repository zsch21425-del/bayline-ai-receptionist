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
