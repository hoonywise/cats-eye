"""Helpers for the dashboard's tests: a test app, a client that sends the token, a free port, and
a real dashboard running in a thread."""

import os
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from flask import Flask
from flask.testing import FlaskClient
from werkzeug.test import TestResponse

from cats_eye import db, store
from cats_eye.clock import Clock, FakeClock, to_text
from cats_eye.dashboard import END_ASKED, address, process
from cats_eye.dashboard.app import TOKEN_HEADER, create_app
from tests.builders import LA, local
from tests.helpers import wait_until

PORT = 2287
TOKEN = "test-token"
ORIGIN = f"http://127.0.0.1:{PORT}"
START = local(9, 30)


def app_for(home: Path, clk: Clock | None = None) -> Flask:
    """The dashboard's app on PORT with TOKEN: the clock at 9:30 on the builders' Tuesday unless
    given, the zone LA, boot "test"."""
    return create_app(home, clk or FakeClock(START), LA, port=PORT, token=TOKEN, boot="test")


class _LocalClient(FlaskClient):
    """A test client whose requests go to ORIGIN unless they name a base_url."""

    def open(
        self,
        *args: Any,
        buffered: bool = False,
        follow_redirects: bool = False,
        **kwargs: Any,
    ) -> TestResponse:
        kwargs.setdefault("base_url", ORIGIN)
        return super().open(*args, buffered=buffered, follow_redirects=follow_redirects, **kwargs)


def client_of(app: Flask) -> FlaskClient:
    app.test_client_class = _LocalClient
    return app.test_client()


def client_for(home: Path, clk: Clock | None = None) -> FlaskClient:
    return client_of(app_for(home, clk))


def post(client: FlaskClient, path: str, body: object) -> TestResponse:
    """POST the body as JSON with the token and our own Origin, as the page does."""
    return client.post(path, json=body, headers={TOKEN_HEADER: TOKEN, "Origin": ORIGIN})


def free_port() -> int:
    """A port on 127.0.0.1 that nothing listens on at this moment."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


# ---------------------------------------------------------------- a real dashboard


def dash_beat(home: Path) -> store.Heartbeat | None:
    with closing(db.connect(home)) as conn:
        return store.heartbeat(conn, "dashboard")


def save_setting(home: Path, key: str, value: str | None) -> None:
    with closing(db.connect(home)) as conn:
        store.set_setting(conn, key, value)


def asked_to_end(beat: store.Heartbeat) -> str:
    """What `restart dashboard` writes to END_ASKED for the dashboard of this heartbeat."""
    return f"{beat.pid}:{to_text(beat.started_at)}"


class Dashboard:
    """`process.run` in a thread. Each of its one-second sleeps moves the pretend clock one second
    on and pauses a moment for real; with `still`, the clock does not move and each sleep only
    pauses (a page in a browser then shows the same moment throughout).

    The database is made first, as the scheduler has made it before a dashboard starts: two
    connections that make a new database at the same moment can find it locked."""

    def __init__(self, home: Path, clk: FakeClock, *, still: bool = False, **kwargs: Any) -> None:
        self.home = home
        self.clk = clk
        self.still = still
        self.outcome: list[int | BaseException] = []
        db.connect(home).close()
        self.thread = threading.Thread(target=self._run, args=(kwargs,), daemon=True)
        self.thread.start()

    def _run(self, kwargs: dict[str, Any]) -> None:
        try:
            self.outcome.append(process.run(self.home, self.clk, sleep=self._sleep, **kwargs))
        except BaseException as error:
            self.outcome.append(error)

    def _sleep(self, seconds: float) -> None:
        if self.still:
            time.sleep(0.05)
            return
        self.clk.advance(seconds=int(seconds))
        time.sleep(0.02)

    def wait_until_beating(self) -> store.Heartbeat:
        wait_until(lambda: (beat := dash_beat(self.home)) is not None and beat.pid == os.getpid())
        beat = dash_beat(self.home)
        assert beat is not None
        return beat

    def code(self) -> int:
        """Wait for it to end: the code it returned, or what it raised, raised again."""
        self.thread.join(30)
        assert not self.thread.is_alive(), "the dashboard did not end"
        [outcome] = self.outcome
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def end(self) -> int:
        """Ask it to end, as `restart dashboard` does, and give its code."""
        if self.thread.is_alive():
            save_setting(self.home, END_ASKED, asked_to_end(self.wait_until_beating()))
        return self.code()


@contextmanager
def a_dashboard(home: Path, clk: FakeClock | None = None, **kwargs: Any) -> Iterator[Dashboard]:
    """A dashboard running until the block ends (asked to end then, if it is still running)."""
    dash = Dashboard(home, clk or FakeClock(START), **kwargs)
    try:
        yield dash
    finally:
        dash.end()


@contextmanager
def served_from(home: Path, now: datetime = START) -> Iterator[tuple[str, FakeClock, Path]]:
    """(url, clock, home): a real dashboard on a free port, in the zone LA, showing the database
    already in `home`, with the scheduler's heartbeat fresh. The pretend clock stays at `now` (9:30
    unless given) unless a test moves it. Afterwards the dashboard has ended and left no thread
    behind."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(process, "local_zone", lambda: LA)
        with closing(db.connect(home)) as conn:
            store.beat(
                conn,
                "scheduler",
                1,
                now - timedelta(seconds=30),
                started_at=now - timedelta(seconds=30),
            )
        before = set(threading.enumerate())
        clock = FakeClock(now)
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
