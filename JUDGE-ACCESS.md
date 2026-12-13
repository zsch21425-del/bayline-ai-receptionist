# Judge access (template, filled in for Phase 2)

## Try it by phone

- **Call:** `+1 (___) ___-____`  *(Phase 2: the dedicated demo number)*
- **Available:** `____` to `____` (time zone `____`) through `____` (judging end date)
- Each call is limited to 10 minutes. Two calls can run at once; a third caller hears a busy line.

### Things to try

1. "My brakes are squealing, can I come in Thursday at 10?" (it checks, offers the nearest open times,
   and books the one you pick)
2. "Can I come in Sunday morning?" (the shop is closed Sundays: it says so and offers Monday)
3. "Saturday at 4?" (after Saturday's last start: it explains and offers earlier Saturday times)
4. "Are you a real person?" (it says it's an AI assistant)
5. "Let me talk to a manager." (it tells you it's sending a summary and transfers; on the demo line the
   "manager" is `____`, or you'll hear the take-a-message fallback)

## Watch the booking land

- Shop scheduler: `https://____/book/` (you can also book there by hand)
- Bookings list: `https://____/bookings` (refresh after your call; your confirmation code is there)
- The demo schedule resets `____` (for example nightly), so test bookings don't pile up.

## Run it yourself (no phone needed)

```bash
git clone https://github.com/____/____ && cd ____
pip install -r requirements.txt && python -m playwright install chromium
python -m unittest discover -s tests -t .
python scripts/offline_call.py
```

## Notes for judges

- The shop, its address and its phone number are fictional. Phone numbers in the repo use 555 test
  ranges and emails use example.com.
- Test calls may be logged (call summary + transcript) for the shop's demo inbox only, and deleted
  after judging.
- Contact for access problems: `____@example.com`
