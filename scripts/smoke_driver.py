"""Manual smoke run: start a scheduler on a free port with a frozen clock and drive it once."""
import asyncio
import json
import sys
import tempfile
import urllib.request
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from booking.driver import BookingDriver  # noqa: E402
from scheduler.server import serve_in_thread  # noqa: E402
from scheduler.store import Store  # noqa: E402

CUSTOMER = {"first_name": "Sam", "last_name": "Rivera", "phone": "5555550142"}


async def main():
    st = Store(tempfile.mkdtemp(), "bayline", lambda: datetime(2027, 1, 4, 8, 0))
    srv, url = serve_in_thread(st)
    print(url, "open Tue:", len(st.open_slots(date(2027, 1, 5), 1)))
    async with BookingDriver(url) as d:
        r = await d.find_times("brake inspection", "2027-01-05", "10:00 AM")
        print("exact/taken:", r)
        print("soonest from Sunday:", await d.find_times("oil change", "2027-01-10"))
        print("Saturday 4 PM:", await d.find_times("ac not blowing cold", "2027-01-09", "4:00 PM"))
        o = r["options"][0]
        print("book:", await d.book("brake inspection", o["date"], o["time"], CUSTOMER))
        print("book again:", await d.book("brake inspection", o["date"], o["time"], CUSTOMER))
    print(json.dumps(json.load(urllib.request.urlopen(url + "/api/bookings")), indent=1)[:600])
    srv.shutdown()


asyncio.run(main())
