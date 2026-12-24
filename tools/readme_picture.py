"""Make the README's picture of the home page: `python tools/readme_picture.py OUT.png`, run with
the repository's `.venv` from its top, with the `dev` and `browser` extras and Chromium installed
as for the browser tests.

Everything in the picture is made up, and the same on every run: the main design's example jobs,
played by the rules through a week to 9:40 on a Friday morning, saved to a data folder of the
script's own that is removed at the end, and shown by a real dashboard. The password store is
replaced by one that holds nothing, so the owner's is never read."""

import logging
import os
import sys
import tempfile
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path

# For `tests`, whose helpers make the morning and serve it.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import keyring
import keyring.backends.null
from playwright.sync_api import sync_playwright

from cats_eye import store
from tests.browser.conftest import BROWSERS
from tests.builders import World, after, at, every, job, local
from tests.cli_helpers import saved
from tests.dash_helpers import served_from

MIN = 60
NOT_YET = 75  # the download's exit code while the vendor's file is not there
TODAY = date(2026, 12, 11)  # a Friday
FIRST_DAY = TODAY - timedelta(days=7)  # the Friday before, so the weekly job has a last run
LATE_DAY = date(2026, 12, 8)  # the vendor's file came only by the evening
JOBS = (
    job(
        "warehouse-build",
        name="Warehouse build",
        start=at("05:30", days="mon tue wed thu fri"),
    ),
    job("dashboard-refresh", name="Dashboard refresh", start=at("08:45"), shares=("bi-token",)),
    job(
        "weekly-publish", name="Weekly publish", start=at("09:00", days="fri"), shares=("bi-token",)
    ),
    job(
        "vendor-download",
        name="Vendor download",
        start=every("12h", start="06:00", until_success=True),
        not_yet=frozenset({NOT_YET}),
    ),
    job("vendor-load", name="Vendor load", start=after("vendor-download")),
)
USUAL: dict[str, int | None] = {
    "warehouse-build": 42 * MIN,
    "dashboard-refresh": 77 * MIN,
    "weekly-publish": 24 * MIN,
    "vendor-download": 1 * MIN,
    "vendor-load": 12 * MIN,
}
# When the runners report, in the day's order: the hour and minute, and the job whose run ends
# then, if it has one running.
ENDS = (
    (6, 1, "vendor-download"),
    (6, 12, "warehouse-build"),
    (6, 13, "vendor-load"),
    (10, 2, "dashboard-refresh"),
    (10, 26, "weekly-publish"),
    (18, 1, "vendor-download"),
    (18, 13, "vendor-load"),
)
WIDTH, HEIGHT = 1280, 800


def the_week(now: datetime) -> World:
    """The jobs played by the rules from the evening before the first day to `now`. The vendor's
    file is there at 6:00 on every day but two: on LATE_DAY it comes by the evening, and today it
    has not come yet. A download that succeeds switches itself off, so it is turned on again each
    evening for the next day's file."""
    world = World(*JOBS, start=local(23, day=FIRST_DAY - timedelta(days=1)))
    for days in range((TODAY - FIRST_DAY).days + 1):
        day = FIRST_DAY + timedelta(days=days)
        for hour, minute, key in ENDS:
            when = local(hour, minute, day=day)
            if when > now:
                break
            world.to(when)
            if world.states().get(key) == "running":
                late = key == "vendor-download" and hour == 6 and day in (LATE_DAY, TODAY)
                world.finish(key, exit_code=NOT_YET if late else 0)
        if day < TODAY:
            world.to(local(20, day=day))
            refused = world.request("on", "vendor-download")
            assert refused is None, refused
    world.to(now)
    return world


def take(url: str, out: Path) -> None:
    """A screenshot of the home page at `url`, in the light theme, saved to `out`."""
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(BROWSERS))
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch(headless=True)
        page = chromium.new_page(
            viewport={"width": WIDTH, "height": HEIGHT}, color_scheme="light", locale="en-US"
        )
        page.goto(url)
        page.wait_for_selector(".ce-row[data-job=dashboard-refresh] .ce-bar.ce-run")
        page.screenshot(path=out)
        chromium.close()


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit("usage: python tools/readme_picture.py OUT.png")
    out = Path(sys.argv[1]).resolve()
    keyring.set_keyring(keyring.backends.null.Keyring())
    now = local(9, 40, day=TODAY)
    with tempfile.TemporaryDirectory() as temporary:
        home = Path(temporary)
        os.environ["CATS_EYE_HOME"] = str(home)
        with closing(saved(home, the_week(now), USUAL)) as conn:
            store.replace_shared(conn, {"bi-token": None})
        try:
            with served_from(home, now) as (url, _, _):
                take(url, out)
        finally:
            logging.shutdown()  # Windows cannot remove a log file that is still open
    print(f"Saved {out}")


if __name__ == "__main__":
    main()
