"""Fixtures for the browser tests: a real dashboard showing the morning, and a page in Chromium.

Playwright is imported inside the fixtures, so this file loads where Playwright is missing; each
test module then skips itself with `pytest.importorskip`. Chromium is the one in the repository's
`.browsers` folder (git-ignored) unless PLAYWRIGHT_BROWSERS_PATH names another. It always runs
headless."""

import os
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from cats_eye import doctor, mail, store
from cats_eye.clock import FakeClock
from tests.builders import LA
from tests.cli_helpers import morning_in_the_database
from tests.conftest import FakeKeyring
from tests.dash_helpers import served_from
from tests.helpers import FakeSMTP

if TYPE_CHECKING:
    from playwright.sync_api import Browser, ConsoleMessage, Page

BROWSERS = Path(__file__).resolve().parents[2] / ".browsers"
NO_CHROMIUM = (
    "Chromium for the browser tests could not start. Install it into the repository with "
    "`python -m playwright install chromium`, with PLAYWRIGHT_BROWSERS_PATH set to .browsers."
)
WIDTH, HEIGHT = 1280, 900


@pytest.fixture(autouse=True)
def _fake_store(fake_keyring: FakeKeyring) -> FakeKeyring:
    """Every browser test keeps and reads values in the in-memory password store: the dashboard it
    serves reads the store for the job form and the settings page."""
    return fake_keyring


@pytest.fixture
def served(home: Path) -> Iterator[tuple[str, FakeClock, Path]]:
    """(url, clock, home), as `served_from` gives them, for the forecast tests' morning: Build
    done, Download said "not yet", Refresh running since 8:45, Publish waiting its turn."""
    morning_in_the_database(home).close()
    with served_from(home) as served:
        yield served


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
            except Error as error:
                pytest.skip(f"{NO_CHROMIUM} It said: {_said(error)}")
            try:
                yield chromium
            finally:
                chromium.close()


def _said(error: Exception) -> str:
    """The error's class name and the first line of its text."""
    lines = str(error).strip().splitlines()
    return type(error).__name__ + (f": {lines[0]}" if lines else "")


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


@pytest.fixture
def let_go(page: "Page") -> Iterator[None]:
    """For a test that holds or rewrites answers on their way: a route still at it when the test
    ends is let go before the page closes. Asked for after `page`, so it ends first."""
    yield
    page.unroute_all(behavior="ignoreErrors")


@dataclass
class Settings:
    """What `settings_served` gives: the dashboard's address and data folder, the stand-in mail
    server, and the results the checks gave the last time they ran."""

    url: str
    home: Path
    smtp: FakeSMTP
    checked: list[doctor.Result]


@pytest.fixture
def settings_served(home, fake_keyring, monkeypatch):
    """The morning, with mail set up and its password stored, the shared things bi-token (named
    "BI token", shared by Publish and Refresh) and spare (no name, no job), served by a real
    dashboard whose checks are doctor's with stand-ins for its commands, its platform and its
    mail server. Nothing reaches a mail server: smtplib.SMTP is the stand-in too."""
    from cats_eye.dashboard import app as app_module

    smtp = FakeSMTP()
    monkeypatch.setattr("smtplib.SMTP", smtp.factory)
    checked: list[doctor.Result] = []

    def no_command(args):
        raise AssertionError(f"doctor ran {args!r}")

    def checks(given_home, clock):
        found = doctor.checks(
            given_home, clock, tz=LA, run=no_command, platform="linux", smtp=smtp.factory
        )
        checked[:] = found
        return found

    made_by = app_module.create_app

    def create_app(*args, **kwargs):
        made = made_by(*args, **kwargs)
        made.config["CHECKS"] = checks
        return made

    monkeypatch.setattr(app_module, "create_app", create_app)
    with closing(morning_in_the_database(home)) as conn:
        mail.save(conn, mail.read("mail.example", 587, None, "a@example.com", "b@example.com"))
        store.replace_shared(conn, {"bi-token": "BI token", "spare": None})
    fake_keyring.stored[("cats-eye", "mail")] = "s3cret-xyz"
    with served_from(home) as (url, _, _):
        yield Settings(url, home, smtp, checked)
