"""Browser booking driver: fills the shop's online scheduler the way a person would (Playwright).

    driver = BookingDriver("http://127.0.0.1:8800")
    await driver.start()
    await driver.find_times("brake inspection", "2027-01-05", "10:00 AM")   # read-only
    await driver.book("brake inspection", "2027-01-05", "10:15 AM",
                      {"first_name": "Sam", "last_name": "Rivera", "phone": "5555550142"})
    await driver.close()

Every job runs in a fresh browser context (clean cookies = no half-finished appointment from an
earlier job) and walks the real pages: Start -> Services -> Date & time (paging "Next week") ->
Your details -> Confirm. One job at a time: a second concurrent job gets status "busy".

find_times(service, date, time=None, ...) -> dict
  status "exact"          the requested start is open           options=[that slot]
  status "taken"          requested start is not open           options=<=3 nearest open
  status "outside_hours"  requested start breaks the hours rule  options=<=3 nearest open, reason
  status "soonest"        no time asked: earliest open from date options=<=3
  status "none"           nothing open in the weeks searched
  status "busy" / "failed"
book(service, date, time, customer, ...) -> dict
  status "booked" (ref, slot) | "taken" (options) | "outside_hours" | "busy" | "failed"
move(ref, phone, date, time) -> dict        "Change or cancel" page -> Change time -> pick -> Confirm new time
  status "moved" (ref, slot, old) | "taken" (options) | "outside_hours" | "not_found" | "busy" | "failed"
cancel(ref, phone) -> dict                  "Change or cancel" page -> Cancel appointment
  status "cancelled" (ref, old) | "not_found" | "busy" | "failed"
The driver never books a time other than the one it was given.

Live view: set `driver.on_step = async fn(step: dict)` to get each step as it happens
({"kind", "text", "image": JPEG bytes or None}). Screenshots for it blur every `[data-private]` field
(names, phone, email), so the public live screen never shows them.
"""
from __future__ import annotations

import asyncio
import glob
import logging
import os
import time as _time
from datetime import date as _date
from pathlib import Path

from . import slots as S

log = logging.getLogger("booking")

PRIVATE_CSS = "[data-private]{filter:blur(7px)!important}"

READ_SLOTS_JS = """() => Array.from(document.querySelectorAll('form.week button.slot'))
  .filter(b => !b.disabled && !b.classList.contains('taken'))
  .map(b => ({date: b.dataset.date, time: b.dataset.time}))"""


class DriverError(Exception):
    def __init__(self, step: str, reason: str):
        super().__init__(f"{step}: {reason}")
        self.step, self.reason = step, reason


def find_chromium() -> str | None:
    """A locally installed Playwright Chromium, newest first (used only if the default launch fails)."""
    roots = [os.environ.get("PLAYWRIGHT_BROWSERS_PATH", ""), str(Path.home() / ".cache" / "ms-playwright")]
    for root in filter(None, roots):
        for pat in ("chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell",
                    "chromium-*/chrome-linux64/chrome"):
            hits = sorted(glob.glob(os.path.join(root, pat)), reverse=True)
            if hits:
                return hits[0]
    return None


class BookingDriver:
    def __init__(self, base_url: str, *, headless: bool | None = None, executable_path: str | None = None,
                 slow_mo_ms: int | None = None, job_timeout: float = 45.0, screenshots_dir: str | None = None):
        self.base = base_url.rstrip("/")
        env_headless = os.environ.get("BOOKING_HEADLESS", "1") not in ("0", "false", "no")
        self.headless = env_headless if headless is None else headless
        self.executable_path = executable_path or os.environ.get("BOOKING_CHROMIUM") or None
        self.slow_mo = int(os.environ.get("BOOKING_SLOW_MO_MS", "0")) if slow_mo_ms is None else slow_mo_ms
        self.job_timeout = job_timeout
        self.shots = Path(screenshots_dir) if screenshots_dir else None
        self.lock = asyncio.Lock()
        self._pw = self._browser = None
        self.jobs = 0
        self.on_step = None                 # async fn(dict) for the live screen
        self.step_screenshots = os.environ.get("LIVE_SCREENSHOTS", "1") not in ("0", "false", "no")

    # ---- lifecycle ------------------------------------------------------------------
    async def start(self):
        from playwright.async_api import async_playwright
        self._pw = await async_playwright().start()
        kw = {"headless": self.headless, "slow_mo": self.slow_mo}
        try:
            self._browser = await self._pw.chromium.launch(executable_path=self.executable_path, **kw)
        except Exception:
            alt = None if self.executable_path else find_chromium()
            if not alt:
                raise
            self._browser = await self._pw.chromium.launch(executable_path=alt, **kw)
        return self

    async def close(self):
        try:
            if self._browser:
                await self._browser.close()
        finally:
            if self._pw:
                await self._pw.stop()
            self._pw = self._browser = None

    async def __aenter__(self):
        return await self.start()

    async def __aexit__(self, *exc):
        await self.close()

    # ---- public API -------------------------------------------------------------------
    async def find_times(self, service: str, date: str | None = None, time: str | None = None, *,
                         part: str | None = None, after: str | None = None, not_before: str | None = None,
                         problem: str = "", vehicle: dict | None = None, n: int = 3) -> dict:
        """Read-only availability lookup. Clicks no slot and never reaches the details page."""
        start = date or _date.today().isoformat()
        try:
            _date.fromisoformat(start)
        except ValueError:
            return {"status": "failed", "reason": "date must be YYYY-MM-DD"}
        return await self._job("times", self._times, service, start, time, part, after, not_before, problem, vehicle, n)

    async def book(self, service: str, date: str, time: str, customer: dict, *, problem: str = "",
                   vehicle: dict | None = None, not_before: str | None = None) -> dict:
        """Book exactly (date, time) and press Confirm. Returns options instead if it is not open."""
        c = customer or {}
        if not (c.get("first_name") and c.get("last_name") and c.get("phone")):
            return {"status": "failed", "reason": "customer first_name, last_name and phone are required"}
        return await self._job("book", self._book, service, date, time, c, problem, vehicle, not_before)

    async def move(self, ref: str, phone: str, date: str, time: str, *, not_before: str | None = None) -> dict:
        """Move an existing booking to exactly (date, time) on the site's "Change or cancel" pages."""
        if not ref or not phone:
            return {"status": "failed", "reason": "ref and phone are required"}
        return await self._job("move", self._move, ref, phone, date, time, not_before)

    async def cancel(self, ref: str, phone: str) -> dict:
        """Cancel an existing booking on the site's "Change or cancel" pages."""
        if not ref or not phone:
            return {"status": "failed", "reason": "ref and phone are required"}
        return await self._job("cancel", self._cancel, ref, phone)

    # ---- live steps -------------------------------------------------------------------
    async def _step(self, page, text: str, kind: str = "step", shot: bool = True):
        if self.on_step is None:
            return
        img = None
        try:
            await page.add_style_tag(content=PRIVATE_CSS)     # always, so no later capture can show them
            if shot and self.step_screenshots:
                img = await page.screenshot(type="jpeg", quality=55)
        except Exception:  # noqa: BLE001
            img = None
        try:
            await self.on_step({"kind": kind, "text": text, "image": img})
        except Exception:  # noqa: BLE001
            log.warning("live step callback failed")

    # ---- job wrapper --------------------------------------------------------------------
    async def _job(self, kind, fn, *args):
        if self.lock.locked():
            return {"status": "busy", "reason": "another booking job is running"}
        async with self.lock:
            if self._browser is None:
                await self.start()
            self.jobs += 1
            t0 = _time.monotonic()
            ctx = await self._browser.new_context(viewport={"width": 1280, "height": 900}, locale="en-US")
            page = await ctx.new_page()
            page.set_default_timeout(10000)
            try:
                out = await asyncio.wait_for(fn(page, *args), self.job_timeout)
            except asyncio.TimeoutError:
                out = {"status": "failed", "reason": f"timed out after {int(self.job_timeout)} s"}
            except DriverError as e:
                out = {"status": "failed", "reason": str(e)}
            except Exception as e:  # noqa: BLE001
                out = {"status": "failed", "reason": f"browser error ({type(e).__name__}: {str(e)[:160]})"}
            out["elapsed_ms"] = int((_time.monotonic() - t0) * 1000)
            if self.shots:
                try:
                    self.shots.mkdir(parents=True, exist_ok=True)
                    out["screenshot"] = str(self.shots / f"{_time.strftime('%Y%m%d-%H%M%S')}-{self.jobs:03d}-{kind}.png")
                    await page.screenshot(path=out["screenshot"], full_page=True)
                except Exception:  # noqa: BLE001
                    out.pop("screenshot", None)
            await ctx.close()
            log.info("%s job %d -> %s in %d ms", kind, self.jobs, out["status"], out["elapsed_ms"])
            return out

    # ---- page steps -----------------------------------------------------------------------
    async def _to_time_page(self, page, service: str, problem: str, vehicle: dict | None) -> str:
        await page.goto(self.base + "/book/", wait_until="domcontentloaded")
        await self._step(page, "Opened the shop's online booking page")
        await page.click("#start")
        await page.wait_for_url("**/book/services")
        labels = [t.strip() for t in await page.locator("label.svc b").all_inner_texts()]
        idx = S.match_service(service, labels)
        if idx < 0:
            idx = S.match_service(problem, labels)
        general = idx < 0
        if general:
            idx = next((i for i, x in enumerate(labels) if "general" in x.lower()), -1)
            if idx < 0:
                raise DriverError("services", f"no service matched {service!r}")
        await page.locator("label.svc").nth(idx).locator("input[type=checkbox]").check()
        note = problem or ""
        if general and service and service.lower() not in note.lower():
            note = f"{service}: {note}" if note else service
        if note:
            await page.fill("#notes", note[:500])
        v = vehicle or {}
        for k in ("year", "make", "model", "mileage"):
            if v.get(k):
                await page.fill(f"#{k}", str(v[k])[:40])
        await self._step(page, f"Picked the service: {labels[idx]}")
        await page.click("#continue")
        await page.wait_for_url("**/book/time**")
        return labels[idx]

    async def _week(self, page) -> str:
        return await page.get_attribute("form.week", "data-week")

    async def _next_week(self, page) -> bool:
        nxt = page.locator("a#next-week")
        if not await nxt.count():
            return False
        before = await self._week(page)
        await nxt.click()
        await page.wait_for_function(
            "(b) => { const f = document.querySelector('form.week'); return f && f.dataset.week !== b; }", arg=before)
        return True

    async def _read(self, page) -> list[dict]:
        out = []
        for s in await page.evaluate(READ_SLOTS_JS):
            m = S.parse_time_min(s.get("time"))
            if s.get("date") and m is not None:
                out.append({"date": s["date"], "min": m, "time": S.fmt_min(m)})
        return out

    async def _collect(self, page, from_iso: str, until_iso: str, enough) -> list[dict]:
        """Page forward to the week holding from_iso, then read week by week until enough(slots)."""
        for _ in range(16):
            if S.add_days(await self._week(page), 6) >= from_iso or not await self._next_week(page):
                break
        seen: list[dict] = []
        for _ in range(16):
            got = await self._read(page)
            seen += got
            wk = await self._week(page)
            await self._step(page, f"Week of {S.nice_day(wk)}: {len(got)} open start times")
            end = S.add_days(wk, 6)
            if enough(seen) or end >= until_iso or not await self._next_week(page):
                break
        return seen

    async def _times(self, page, service, start, time, part, after, not_before, problem, vehicle, n):
        label = await self._to_time_page(page, service, problem, vehicle)
        if time:
            if S.parse_time_min(time) is None:
                return {"status": "failed", "reason": f"time not understood: {time}"}
            # nearest-3 needs the whole requested day (one page) plus 3 open on/after it
            seen = await self._collect(page, start, S.add_days(start, 28), lambda xs: len(
                [s for s in S.usable(xs, not_before) if s["date"] >= start]) >= 3)
        else:
            until = S.add_days(start, S.SEARCH_DAYS)
            seen = await self._collect(page, start, until, lambda xs: len(
                S.filter_times(xs, start, until, after, part, not_before, n)) >= n)
        return {**S.times_answer(seen, start, time, part, after, not_before, n), "service": label}

    async def _book(self, page, service, date, time, customer, problem, vehicle, not_before):
        ok, why = S.check_hours(date, time)
        label = await self._to_time_page(page, service, problem, vehicle)
        seen = await self._collect(page, date, S.add_days(date, 28),
                                   lambda xs: len([s for s in S.usable(xs, not_before) if s["date"] >= date]) >= 3)
        r = S.pick_slot(seen, date, time, not_before)
        if not ok:
            return {"status": "outside_hours", "reason": why, "options": r["options"], "service": label}
        if not r["ok"]:
            return {"status": "taken" if r["options"] else "none", "options": r["options"], "service": label}
        slot = r["slot"]
        # back to the week holding the slot (we may have read a following week for the options)
        for _ in range(8):
            before = await self._week(page)
            if before <= date or not await page.locator("a#prev-week").count():
                break
            await page.click("a#prev-week")
            await page.wait_for_function(
                "(b) => { const f = document.querySelector('form.week'); return f && f.dataset.week !== b; }", arg=before)
        btn = page.locator(f'form.week button.slot[data-date="{slot["date"]}"][data-time="{slot["time"]}"]:not([disabled])')
        if not await btn.count():
            raise DriverError("time", f"slot button {slot['date']} {slot['time']} not on the page")
        await btn.first.click()
        await page.wait_for_url("**/book/**")
        if "/book/contact" not in page.url:
            return await self._taken_now(page, date, time, not_before, label)
        await self._step(page, f"Clicked {S.nice_day(slot['date'])} at {slot['time']}", shot=False)
        await page.fill("#first_name", str(customer["first_name"])[:40])
        await page.fill("#last_name", str(customer["last_name"])[:40])
        await page.fill("#phone", str(customer["phone"])[:20])
        if customer.get("email"):
            await page.fill("#email", str(customer["email"])[:120])
        await self._step(page, "Filled in the customer's details (hidden here for privacy)")
        await page.click("#confirm")
        await page.wait_for_url("**/book/**")
        if "/book/done" not in page.url:
            return await self._taken_now(page, date, time, not_before, label)
        ref = (await page.inner_text("#ref")).strip()
        when = page.locator("#done-when")
        got = {"date": await when.get_attribute("data-date"), "time": await when.get_attribute("data-time")}
        if got != slot:
            raise DriverError("done", f"confirmation shows {got}, expected {slot}")
        await self._step(page, f"Pressed Confirm: booked, confirmation {ref}", kind="done")
        return {"status": "booked", "ref": ref, "slot": slot, "service": label}

    async def _open_booking(self, page, ref: str, phone: str) -> dict | None:
        """Change or cancel page -> type code + phone -> the appointment page. None = not found."""
        await page.goto(self.base + "/book/manage", wait_until="domcontentloaded")
        await self._step(page, "Opened the shop's \"Change or cancel\" page")
        await page.fill("#ref-code", str(ref)[:20])
        await page.fill("#manage-phone", str(phone)[:20])
        await page.click("#find-booking")
        await page.wait_for_url("**/book/manage**")
        if "/book/manage/view" not in page.url:
            return None
        when = page.locator("#m-when")
        old = {"date": await when.get_attribute("data-date"), "time": await when.get_attribute("data-time")}
        ref_now = (await page.inner_text("#m-ref")).strip()
        await self._step(page, f"Found appointment {ref_now}: {S.nice_day(old['date'])} at {old['time']}")
        return {"ref": ref_now, "old": old}

    async def _move(self, page, ref, phone, date, time, not_before):
        ok, why = S.check_hours(date, time)
        found = await self._open_booking(page, ref, phone)
        if found is None:
            return {"status": "not_found"}
        await page.click("#change-time")
        await page.wait_for_url("**/book/manage/time**")
        seen = await self._collect(page, date, S.add_days(date, 28),
                                   lambda xs: len([s for s in S.usable(xs, not_before) if s["date"] >= date]) >= 3)
        r = S.pick_slot(seen, date, time, not_before)
        if not ok:
            return {"status": "outside_hours", "reason": why, "options": r["options"], **found}
        if not r["ok"]:
            return {"status": "taken" if r["options"] else "none", "options": r["options"], **found}
        slot = r["slot"]
        for _ in range(8):
            before = await self._week(page)
            if before <= date or not await page.locator("a#prev-week").count():
                break
            await page.click("a#prev-week")
            await page.wait_for_function(
                "(b) => { const f = document.querySelector('form.week'); return f && f.dataset.week !== b; }", arg=before)
        btn = page.locator(f'form.week button.slot[data-date="{slot["date"]}"][data-time="{slot["time"]}"]:not([disabled])')
        if not await btn.count():
            raise DriverError("time", f"slot button {slot['date']} {slot['time']} not on the page")
        await btn.first.click()
        await page.wait_for_url("**/book/manage/**")
        if "/book/manage/confirm" not in page.url:
            seen = await self._read(page)
            return {"status": "taken", "options": S.pick_slot(seen, date, time, not_before)["options"], **found}
        await self._step(page, f"Picked the new time: {S.nice_day(slot['date'])} at {slot['time']}")
        await page.click("#confirm-move")
        await page.wait_for_url("**/book/**")
        if "/book/done" not in page.url:
            seen = await self._read(page) if "/book/manage/time" in page.url else []
            return {"status": "taken", "options": S.pick_slot(seen, date, time, not_before)["options"], **found}
        when = page.locator("#done-when")
        got = {"date": await when.get_attribute("data-date"), "time": await when.get_attribute("data-time")}
        if got != slot:
            raise DriverError("done", f"confirmation shows {got}, expected {slot}")
        await self._step(page, f"Pressed Confirm new time: {found['ref']} moved", kind="done")
        return {"status": "moved", "ref": found["ref"], "slot": slot, "old": found["old"]}

    async def _cancel(self, page, ref, phone):
        found = await self._open_booking(page, ref, phone)
        if found is None:
            return {"status": "not_found"}
        await page.click("#cancel-appt")
        await page.wait_for_url("**/book/**")
        if "/book/cancelled" not in page.url:
            raise DriverError("cancel", f"unexpected page {page.url}")
        await self._step(page, f"Pressed Cancel appointment: {found['ref']} cancelled", kind="done")
        return {"status": "cancelled", "ref": found["ref"], "old": found["old"]}

    async def _taken_now(self, page, date, time, not_before, label):
        """The slot went between reading and confirming: re-read and offer the nearest options."""
        if "/book/time" not in page.url:
            raise DriverError("confirm", f"unexpected page {page.url}")
        seen = await self._read(page)
        r = S.pick_slot(seen, date, time, not_before)
        return {"status": "taken", "options": r["options"], "service": label, "reason": "just booked by someone else"}
