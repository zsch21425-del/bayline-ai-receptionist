"""Offline demo of one call, no phone and no API key: a scripted 'model' drives the real receptionist
session, the real browser driver and the real scheduler. Prints the tool results and the summary.

    python3 scripts/offline_call.py            # headless
    BOOKING_HEADLESS=0 BOOKING_SLOW_MO_MS=300 python3 scripts/offline_call.py   # watch it book
"""
import asyncio
import json
import sys
import tempfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent.config import Config  # noqa: E402
from agent.report import make_reporter  # noqa: E402
from agent.session import CallSession  # noqa: E402
from agent.transports.grok_sip import GrokSipTransport  # noqa: E402
from booking.driver import BookingDriver  # noqa: E402
from scheduler.server import serve_in_thread  # noqa: E402
from scheduler.store import Store  # noqa: E402
from tests.helpers import FakeRest, FakeWS, fake_connect, find_slot, wait_until  # noqa: E402

NOW = datetime(2027, 1, 4, 8, 0)


async def main():
    store = Store(tempfile.mkdtemp(), "bayline", lambda: NOW)
    srv, url = serve_in_thread(store)
    print(f"scheduler: {url}/book/   bookings: {url}/bookings")
    driver = await BookingDriver(url).start()
    ws, rest = FakeWS(), FakeRest()
    cfg = Config(speech_seconds_per_word=0)
    sess = CallSession(cfg, driver, GrokSipTransport("call_offline_demo", "none", rest, fake_connect(ws)),
                       caller_id="+15005550006", call_id="call_offline_demo", now_fn=lambda: NOW,
                       reporter=make_reporter(cfg))
    task = asyncio.create_task(sess.run())
    await wait_until(lambda: ws.of_type("session.update"))
    d, t = find_slot(store, "taken", NOW.date().replace(day=7))

    async def say(who, text):
        print(f"{who:>9}: {text}")
        ev = "conversation.item.input_audio_transcription.completed" if who == "caller" else "response.output_audio_transcript.done"
        ws.push({"type": ev, "transcript": text})

    async def tool(name, **args):
        n = len(ws.tool_outputs())
        ws.push({"type": "response.function_call_arguments.done", "name": name, "call_id": f"{name}-{n}",
                 "arguments": json.dumps(args)})
        await wait_until(lambda: len(ws.tool_outputs()) > n, 60)
        out = ws.tool_outputs()[-1]
        print(f"     tool: {name} -> {json.dumps(out)[:220]}")
        return out

    await say("caller", f"Hi, my brakes are squealing. Could I come in Thursday at {t}?")
    await say("assistant", "One moment while I check the schedule.")
    out = await tool("find_times", service="Brake Inspection", problem="brakes squeal", date=d, time=t)
    pick = out["options"][0]
    await say("assistant", f"{t} is booked. I have {out['say_options']}. Which works?")
    await say("caller", f"{pick['time']} works. Sam Rivera.")
    await say("assistant", "One moment while I book that.")
    out = await tool("book_service", service="Brake Inspection", problem="brakes squeal", date=pick["date"],
                     time=pick["time"], first_name="Sam", last_name="Rivera",
                     vehicle={"year": "2017", "make": "Honda", "model": "Civic"})
    await say("assistant", f"You're all set for {out['when']}. Your code is {out['confirmation_code']}. Anything else?")
    await say("caller", "No, thanks. Bye!")
    await say("assistant", "Thanks for calling Bayline Auto Care. Goodbye!")
    ws.push({"type": "response.function_call_arguments.done", "name": "end_call", "call_id": "end", "arguments": "{}"})
    await task
    await driver.close()
    srv.shutdown()


asyncio.run(main())
