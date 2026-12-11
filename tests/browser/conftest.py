"""Fixtures for the browser tests: a real dashboard showing the morning, and a page in Chromium.

Playwright is imported inside the fixtures, so this file loads where Playwright is missing; each
test module then skips itself with `pytest.importorskip`. Chromium is the one in the repository's
`.browsers` folder (git-ignored) unless PLAYWRIGHT_BROWSERS_PATH names another. It always runs
headless."""

import os
import threading
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from cats_eye import store
from cats_eye.clock import FakeClock
from cats_eye.dashboard import address, process
from tests.builders import LA, local
from tests.cli_helpers import morning_in_the_database
from tests.dash_helpers import START, a_dashboard, free_port
from tests.helpers import wait_until

if TYPE_CHECKING:
    from playwright.sync_api import Browser, ConsoleMessage, Page

BROWSERS = Path(__file__).resolve().parents[2] / ".browsers"
NO_CHROMIUM = (
    "Chromium for the browser tests could not start. Install it into the repository with "
    "`python -m playwright install chromium`, with PLAYWRIGHT_BROWSERS_PATH set to .browsers."
)
WIDTH, HEIGHT = 1280, 900


@pytest.fixture
def served(home: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[str, FakeClock, Path]]:
    """(url, clock, home): a real dashboard on a free port, in the zone LA, showing the forecast
    tests' morning (Build done, Download said "not yet", Refresh running since 8:45, Publish
    waiting its turn), with the scheduler's heartbeat fresh. The pretend clock stays at 9:30
    unless a test moves it. Afterwards the dashboard has ended and left no thread behind."""
    monkeypatch.setattr(process, "local_zone", lambda: LA)
    with closing(morning_in_the_database(home)) as conn:
        store.beat(conn, "scheduler", 1, local(9, 29, 30))
    before = set(threading.enumerate())
    clock = FakeClock(START)
    port = free_port()
    with a_dashboard(home, clock, still=True, port=port) as dash:
        dash.wait_until_beating()
        yield address(port), clock, home
    assert dash.code() == 0
    wait_until(lambda: not _serving_threads(before))


def _serving_threads(before: set[threading.Thread]) -> list[threading.Thread]:
    """The threads of the dashboard's server still alive: its loop and Waitress's workers. (The
    dashboard's own thread has ended: `code` waited for it.)"""
    return [
        thread
        for thread in threading.enumerate()
        if thread not in before
        and (thread.name == "dashboard server" or thread.name.startswith("waitress-"))
    ]


@pytest.fixture(scope="session")
def browser() -> Iterator["Browser"]:
    """Chromium, headless, for the whole run. A test that needs it is skipped, saying what to
    install, when it cannot start."""
    from playwright.sync_api import Error, sync_playwright

    with pytest.MonkeyPatch.context() as patch:
        if "PLAYWRIGHT_BROWSERS_PATH" not in os.environ:
            patch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(BROWSERS))
        with sync_playwright() as playwright:
            try:
                chromium = playwright.chromium.launch(headless=True)
            except Error:
                pytest.skip(NO_CHROMIUM)
            try:
                yield chromium
            finally:
                chromium.close()


@pytest.fixture
def page_errors() -> list[str]:
    """What the page logged as an error, or raised. A test that expects one clears the list."""
    return []


@pytest.fixture
def page(browser: "Browser", page_errors: list[str]) -> Iterator["Page"]:
    """A page 1280 wide and 900 high, on a system set to the light theme. The test fails when
    the page logged an error or raised one: a refused inline script or style shows up so."""
    context = browser.new_context(viewport={"width": WIDTH, "height": HEIGHT}, color_scheme="light")
    opened = context.new_page()

    def logged(message: "ConsoleMessage") -> None:
        if message.type == "error":
            page_errors.append(f"console: {message.text}")

    opened.on("console", logged)
    opened.on("pageerror", lambda error: page_errors.append(f"page error: {error}"))
    try:
        yield opened
    finally:
        context.close()
    assert page_errors == [], "the page logged or raised errors"
