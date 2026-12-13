"""Screenshots of each scheduler page (for docs / the demo video) into test-artifacts/."""
import asyncio
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from booking.driver import find_chromium  # noqa: E402
from scheduler.server import serve_in_thread  # noqa: E402
from scheduler.store import Store  # noqa: E402


async def main():
    from playwright.async_api import async_playwright
    out = ROOT / "test-artifacts"
    out.mkdir(exist_ok=True)
    store = Store(tempfile.mkdtemp(), "bayline", lambda: datetime(2027, 1, 4, 8, 0))
    srv, url = serve_in_thread(store)
    async with async_playwright() as p:
        try:
            b = await p.chromium.launch()
        except Exception:
            b = await p.chromium.launch(executable_path=find_chromium())
        pg = await b.new_page(viewport={"width": 1280, "height": 900})
        await pg.goto(url + "/book/")
        await pg.screenshot(path=str(out / "1-start.png"), full_page=True)
        await pg.click("#start")
        await pg.locator("label.svc").nth(2).click()
        await pg.fill("#notes", "Squeal from the front when braking")
        await pg.screenshot(path=str(out / "2-services.png"), full_page=True)
        await pg.click("#continue")
        await pg.screenshot(path=str(out / "3-time.png"), full_page=False)
        await pg.locator("button.slot:not([disabled])").nth(10).click()
        await pg.fill("#first_name", "Sam")
        await pg.fill("#last_name", "Rivera")
        await pg.fill("#phone", "555-555-0142")
        await pg.screenshot(path=str(out / "4-contact.png"), full_page=True)
        await pg.click("#confirm")
        await pg.screenshot(path=str(out / "5-done.png"), full_page=True)
        await pg.goto(url + "/bookings")
        await pg.screenshot(path=str(out / "6-bookings.png"), full_page=True)
        await b.close()
    srv.shutdown()
    print("wrote", sorted(x.name for x in out.glob("*.png")))


asyncio.run(main())
