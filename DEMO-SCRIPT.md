# Demo video script (under 3 minutes)

Goal: a live call starts in the first 15 seconds, and the judge watches a real booking land on the
shop's schedule while the caller is still on the line.

**Screen layout:** left two-thirds = the shop's scheduler in a browser (the receptionist's own
headed Chromium, `BOOKING_HEADLESS=0 BOOKING_SLOW_MO_MS=250`), right third = phone on speaker
(screen-mirrored or a phone-call overlay) with live captions. Bottom strip: the agent's console log.

**Before recording:** scheduler running with a fixed seed and `--now` set to a weekday morning, the
receptionist service up, `/bookings` open in a second tab, a "taken" slot picked for the ask
(Thursday 10:00 AM in the default seed, or whichever `find_slot` returns).

---

### 0:00-0:15 Cold open: the call starts

- (Phone rings on screen. Dial the shop's number.)
- **Receptionist:** "Thanks for calling Bayline Auto Care. I'm Ava, the shop's virtual assistant. I can
  book you in, answer a quick question, or get you to a manager."
- **Caller:** "Hi, my brakes are grinding. Can I bring it in Thursday at ten?"
- Lower-third title: *Bayline Auto Care. An AI receptionist that really books.*

### 0:15-0:45 It checks the real schedule

- **Receptionist:** "One moment while I check the schedule."
- (Browser, left: Start -> ticks *Brake Inspection* -> types the note -> Continue -> the week view.
  Thursday 10:00 is struck through.)
- **Receptionist:** "Ten o'clock Thursday is already booked. I have 9:30, 10:30, or 11:15 on Thursday.
  Which works?"
- Caption: *Never offers a time it hasn't checked. Nearest three, same day first.*

### 0:45-1:25 It books while you're on the line

- **Caller:** "10:30."
- **Receptionist:** "Great, I just need a few details. What's your first and last name?" ->
  "Sam Rivera." -> "Is the number you're calling from the best one to reach you?" -> "Yes."
- **Receptionist:** "One moment while I book that."
- (Browser: clicks 10:30 -> types Sam / Rivera / phone -> **Confirm appointment** -> "You're booked!"
  with the code.)
- **Receptionist:** "You're all set for Thursday, January 7th at 10:30 AM for a brake inspection. Your
  confirmation code is B-A-C, 2-9-0-7-2. Is there anything else I can help with?"
- (Switch to the `/bookings` tab and refresh: the new row is there.)

### 1:25-1:55 It knows when to get a person

- **Caller:** "Actually, the last time I was in, the bill was way higher than the quote. That's
  ridiculous."
- **Receptionist:** "I'm sorry, that sounds frustrating. Would you like me to get a manager for you?"
- **Caller:** "Yes."
- **Receptionist:** "Sure, I'll get a manager for you. I'm also sending the manager a summary of this
  call, so you won't have to repeat yourself." (Transfer rings the manager's phone on screen.)

### 1:55-2:20 What the owner sees

- Show the summary (console or email): name, callback, vehicle, *BOOKED Thursday 10:30,
  confirmation BAC-29072*, times lookups, *Transfer: connected (reason: dispute over last bill)*,
  *Caller mood: frustrated*, then the transcript.

### 2:20-2:50 How it's built (fast)

- Architecture diagram from the README: Twilio number -> **Twilio Elastic SIP Trunking** -> xAI Grok
  Voice realtime -> our server -> Playwright browser -> the shop's existing booking page.
- Callouts: works with the booking page a shop already has (no calendar API); the transport is
  pluggable: **Twilio ConversationRelay** with any LLM is the second transport; signed webhooks;
  cost guards; tested offline with a real browser.

### 2:50-3:00 Close

- "Bayline Auto Care. It doesn't take a message. It books." Repo URL + "MIT licensed".

---

**Backup take:** if the live call misbehaves, record `python scripts/offline_call.py` with the headed
browser (same booking, scripted dialogue) and use the live call only for the opening 15 seconds.
