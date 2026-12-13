# Demo video script (under 3 minutes)

Goal: a live call is under way within the first 10-15 seconds. The viewer watches the booking land
on the live screen, sees the text arrive, sees the booking change by text, and hears a sales
transfer with the whisper.

**Caller:** Zach, on his own phone, on speaker.
**Screen:** left two-thirds is `/live?k=...` (the transcript plus the receptionist's browser
screenshots and steps). The right third is the phone screen (mirrored), so the texts are visible.
A second phone (the "Sales desk", set as `DEPT_SALES_NUMBER`) sits on the desk in shot.

**Before recording:**
- Scheduler on a fixed seed with `--now` set to a weekday morning (Thursday 10:00 taken in the
  default seed). Receptionist up behind the tunnel.
- `SMS_ENABLED=true` (the texting registration is approved), `DEPT_NOTIFY_SMS=true`.
- Zach's number is not in memory yet (run `deploy/reset-demo.sh`).
- One test call made, `/live` open and connected.

---

### 0:00-0:12 Cold open: the call starts

- (Zach dials. The live screen flips to "Call in progress" with a masked number.)
- **Receptionist:** "Thanks for calling Bayline Auto Care. I'm Ava, the shop's AI assistant. I can
  book or change an appointment, or get you to the right department."
- **Zach:** "Hi, my brakes are grinding. Can I bring it in Thursday at ten?"
- Lower third: *Twilio Agent Connect + ConversationRelay. An AI receptionist that really books.*

### 0:12-0:40 It checks the real schedule (live screen)

- **Receptionist:** "One moment while I check the schedule."
- (Live screen: "Opened the booking page", "Picked Brake Inspection", screenshot of the week view
  with Thursday 10:00 taken.)
- **Receptionist:** "Ten o'clock Thursday is already booked. I have 9:30, 10:30, or 11:15 on
  Thursday. Which works?"
- **Zach** (cuts in halfway): "Ten thirty." The agent stops mid-sentence. Caption: *Barge-in: it
  stops talking and only remembers what you actually heard.*

### 0:40-1:10 It books while you're on the line, and the text arrives

- **Receptionist:** "Great. What's your first and last name?" **Zach:** "Zach ..." -> "Is this number
  the best one to reach you?" -> "Yes."
- **Receptionist:** "One moment while I book that." (Live screen: details filled with the last name
  and phone blurred, Confirm pressed, green "Booked BAC-xxxxx" card.)
- **Receptionist:** "You're all set for Thursday, January 7th at 10:30 AM for a brake inspection.
  Your confirmation code is B-A-C ..."
- (Zach's phone buzzes: the confirmation text arrives on screen. The live screen shows a "Text
  sent" card.)

### 1:10-1:45 A sales transfer with the whisper

- **Zach:** "Also, I'm thinking about trading the car in. Can I talk to someone in sales?"
- **Receptionist:** "Sure. I'll put you through to Sales and pass along what you need, so you won't
  have to repeat yourself."
- (Live screen: a handoff card with the summary. The sales phone on the desk rings and gets the
  summary text.)
- Sales picks up on speaker. The **whisper**, which only staff hear: "Bayline Auto Care A.I. assistant,
  transferring a caller to Sales. Zach, calling from a number ending 0142. Needs: thinking about a
  trade-in. Done so far: booked a brake inspection Thursday at 10:30 AM. Connecting you now."
- Sales: "Hi Zach, I hear you're thinking about a trade-in?" (Cut after 3 seconds.) Caption:
  *Warm handoff: summary first, whispered to staff, texted, on screen. No answer -> the AI takes a message.*

### 1:45-2:15 A change by text

- (Close-up on Zach's phone.) Zach replies to the confirmation: "Can we do Friday morning instead?"
- (Live screen: "Opened Manage booking", the week view on Friday, "Moved" card.)
- Reply text: "Done. You're now booked Friday, January 8th at 8:00 AM ... same code." Caption: *Same
  agent, same tools, same guards, by text.*

### 2:15-2:45 How it's built (fast)

- The README's Mermaid diagram: Twilio number -> **ConversationRelay** <-> **Agent Connect**
  `VoiceChannel` -> streaming LLM + tools -> Playwright on the shop's own booking page. Plus
  Messaging for texts and `<Dial>` with a whisper URL for handoffs.
- Callouts: no calendar API (it uses the page the shop already has); it remembers returning
  callers; check-first is enforced in code; it says it's an AI; rate limits, allow-listed transfers
  and call length limits for a public line; tested offline with a real browser.

### 2:45-2:55 Close

- "Bayline Auto Care. It doesn't take a message. It books." Repo URL + "MIT licensed" + the judge number.

---

**Backup takes:**
- If the transfer phone doesn't answer, keep the take. It shows the no-answer path ("Sales didn't
  pick up. I can take a message and have them call you back").
- If texting isn't approved in time, show the live screen's "Text" card and cut the text-change segment.
- Record a second call from the same phone to show memory: "Hi Zach ... are you calling about your
  brake inspection on Friday?"
