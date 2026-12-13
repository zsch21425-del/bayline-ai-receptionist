# Judge access (fill in the blanks in Phase 3)

## Try it by phone

- **Call:** `+1 (___) ___-____`
- **Available:** `____` to `____` (time zone `____`) through `____` (judging end date)
- **Text** the same number after booking to change or cancel it (once texting registration is
  approved; until then texts are off).

### Things to try

1. "My brakes are squealing, can I come in Thursday at 10?" It checks the real schedule, offers the
   nearest open times, and books the one you pick. A confirmation text follows.
2. Talk over it while it's listing times. It stops and listens.
3. "Actually, can we make it Friday?" It changes the booking during the call.
4. Call again from the same phone. It greets you by name and asks about your booking ("move it" /
   "cancel it").
5. Reply to the confirmation text: "Can I do Saturday morning instead?"
6. "Can I talk to someone in sales?" Warm transfer: the person hears a short summary first. On
   the judge line the departments ring `____`; if nobody answers, the AI takes a message.
7. "Can I come in Sunday?" (closed) or "Saturday at 4?" (after the last start).
8. "Are you a real person?" It says it's an AI assistant.
9. Press 0 at any time for a person.

## Watch it work

- Live screen: `https://____/live?k=____` (open it before you call: transcript, browser steps and
  screenshots, texts and handoffs; phone numbers masked)
- Shop booking site: `https://____/book/` (book or manage by hand) and `https://____/bookings`
- The demo schedule and caller memory reset nightly at `____`.

## Limits on the public line

- Calls are capped at 7 minutes, with an idle hang-up after about 30 seconds of silence.
- Two calls can run at once; a third caller hears a busy line.
- Each phone number gets 4 calls an hour and 10 a day; the line takes 150 calls a day in total.
- Texts: 12 per number per hour. Callbacks: 2 per number per day, only about an existing booking.
- Transfers go only to the shop's own department phones. It can't be asked to dial any other number.

### Spend note

At worst case under these caps, each call costs Twilio voice minutes, ConversationRelay minutes and
LLM tokens, plus a text or two. The daily cap (150 calls x 7 minutes at most) bounds the worst day.
Twilio usage alerts and an LLM key spend limit are set on the accounts. Calls and texts stop
when the caps are hit; they don't queue.

## Run it yourself (no phone needed)

```bash
git clone https://github.com/____/____ && cd ____
python -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m playwright install chromium
.venv/bin/python -m pytest -q
```

## Notes for judges

- The shop, its address and its phone numbers are fictional. Phone numbers in the repo use 555 test
  ranges and emails use example.com.
- Test calls and texts may be logged (summary + transcript) for the shop's demo inbox only, and
  are deleted after judging.
- Contact for access problems: `____@example.com`
