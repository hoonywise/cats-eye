import logging
import os
import signal
import socket
import threading
import time
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfoNotFoundError

import pytest
import waitress

from cats_eye import db, paths, scheduler, store
from cats_eye.clock import FakeClock, to_text
from cats_eye.dashboard import (
    END_ASKED,
    ENDED_AT,
    HOST,
    PORT_SETTING,
    PROBLEM,
    address,
    process,
)
from tests.builders import local
from tests.dash_helpers import free_port
from tests.helpers import wait_until

START = local(9, 30)


def _heartbeat(home: Path) -> store.Heartbeat | None:
    with closing(db.connect(home)) as conn:
        return store.heartbeat(conn, "dashboard")


def _setting(home: Path, key: str) -> str | None:
    with closing(db.connect(home)) as conn:
        return store.get_setting(conn, key)


def _set(home: Path, key: str, value: str | None) -> None:
    with closing(db.connect(home)) as conn:
        store.set_setting(conn, key, value)


def _fetch(url: str) -> int:
    """GET the address, with no proxy the PC may be set up with: the answer's status."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=10) as answer:
        return answer.status


def _asked_to_end(beat: store.Heartbeat) -> str:
    return f"{beat.pid}:{to_text(beat.started_at)}"


class Dashboard:
    """`process.run` in a thread. Each of its one-second sleeps moves the pretend clock one second
    on and pauses a moment for real.

    The database is made first, as the scheduler has made it before a dashboard starts: two
    connections that make a new database at the same moment can find it locked."""

    def __init__(self, home: Path, clk: FakeClock, **kwargs: Any) -> None:
        self.home = home
        self.clk = clk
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
        self.clk.advance(seconds=int(seconds))
        time.sleep(0.02)

    def wait_until_beating(self) -> store.Heartbeat:
        wait_until(lambda: (beat := _heartbeat(self.home)) is not None and beat.pid == os.getpid())
        beat = _heartbeat(self.home)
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
            _set(self.home, END_ASKED, _asked_to_end(self.wait_until_beating()))
        return self.code()


@contextmanager
def a_dashboard(home: Path, clk: FakeClock | None = None, **kwargs: Any) -> Iterator[Dashboard]:
    """A dashboard running until the block ends (asked to end then, if it is still running)."""
    dash = Dashboard(home, clk or FakeClock(START), **kwargs)
    try:
        yield dash
    finally:
        dash.end()


def run_once(home: Path, clk: FakeClock | None = None, **kwargs: Any) -> int:
    """`process.run` in a thread until it ends by itself: its code."""
    return Dashboard(home, clk or FakeClock(START), **kwargs).code()


def test_it_serves_the_page_and_beats(home):
    port = free_port()
    with a_dashboard(home, port=port) as dash:
        first = dash.wait_until_beating()
        assert _fetch(address(port) + "/") == 200
        beat = _heartbeat(home)
        assert beat is not None and beat.pid == os.getpid()
        wait_until(
            lambda: (later := _heartbeat(home)) is not None and later.beat_at > first.beat_at
        )


def test_it_beats_every_five_seconds(home):
    assert run_once(home, port=free_port(), max_loops=7) == 0  # its passes at 0, 1, ... 6 seconds
    beat = _heartbeat(home)
    assert beat is not None
    assert (beat.started_at, beat.beat_at) == (START, START + timedelta(seconds=5))


REAL_CREATE_SERVER = waitress.create_server  # pyright: ignore[reportAttributeAccessIssue]


def _stand_in(
    made: list[Any],
    *,
    run: Callable[[], None] | None = None,
    close: Callable[[], None] | None = None,
) -> Callable[..., Any]:
    """A stand-in for `waitress.create_server`: a real server, kept in `made`, whose `run` or
    `close` is the one given instead."""

    def making(app: Any, **kwargs: Any) -> Any:
        server: Any = REAL_CREATE_SERVER(app, **kwargs)
        made.append(server)
        if run is not None:
            server.run = run
        if close is not None:
            server.close = close
        return server

    return making


def _really_close(server: Any) -> None:
    """Close a server whose own `close` was replaced: its port and its trigger."""
    type(server).close(server)
    server.task_dispatcher.shutdown()


def _cannot_close() -> None:
    raise OSError("secret-text")


def test_a_server_that_fails_ends_the_dashboard_and_says_why(
    home, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    def fails() -> None:
        raise RuntimeError("secret-text")

    monkeypatch.setattr(waitress, "create_server", _stand_in([], run=fails))
    port = free_port()
    clk = FakeClock(START)
    assert run_once(home, clk, port=port, max_loops=50) == 6
    assert _setting(home, PROBLEM) == "its server stopped (RuntimeError)"
    assert _heartbeat(home) is None  # so the keep-alive starts a new one
    assert _setting(home, ENDED_AT) == to_text(clk.now())  # so doctor says when it ended
    assert capsys.readouterr().out == "The dashboard ended: its server stopped (RuntimeError).\n"
    log = (paths.logs_dir(home) / "dashboard.log").read_text(encoding="utf-8")
    assert "RuntimeError" in log and "secret-text" not in log
    socket.create_server(("127.0.0.1", port)).close()  # the server was closed as usual


def test_a_server_that_stops_by_itself_ends_the_dashboard(
    home, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setattr(waitress, "create_server", _stand_in([], run=lambda: None))
    clk = FakeClock(START)
    assert run_once(home, clk, port=free_port(), max_loops=50) == 6
    assert _setting(home, PROBLEM) == "its server stopped"
    assert _heartbeat(home) is None
    assert _setting(home, ENDED_AT) == to_text(clk.now())
    assert capsys.readouterr().out == "The dashboard ended: its server stopped.\n"
    monkeypatch.setattr(waitress, "create_server", REAL_CREATE_SERVER)
    assert run_once(home, port=free_port(), max_loops=1) == 0
    assert _setting(home, PROBLEM) is None
    assert _setting(home, ENDED_AT) is None


def test_a_server_that_cannot_be_closed_still_ends_and_says_so(
    home, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    made: list[Any] = []
    stand_in = _stand_in(made, run=lambda: None, close=_cannot_close)
    monkeypatch.setattr(waitress, "create_server", stand_in)
    clk = FakeClock(START)
    assert run_once(home, clk, port=free_port(), max_loops=50) == 6
    assert _setting(home, PROBLEM) == "its server stopped"
    assert _heartbeat(home) is None
    assert _setting(home, ENDED_AT) == to_text(clk.now())
    printed = capsys.readouterr()
    log = (paths.logs_dir(home) / "dashboard.log").read_text(encoding="utf-8")
    assert "could not close its server (OSError)" in log
    assert "secret-text" not in log + printed.out + printed.err
    _really_close(made[0])


def test_a_server_that_cannot_be_closed_still_ends_when_asked(
    home, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    """Here the closing is done in the server's own loop, whose trigger would log the error's
    text if the error reached it."""
    made: list[Any] = []
    monkeypatch.setattr(waitress, "create_server", _stand_in(made, close=_cannot_close))
    with a_dashboard(home, port=free_port()) as dash:
        assert dash.end() == 0
    assert _heartbeat(home) is None
    assert _setting(home, ENDED_AT) == to_text(dash.clk.now())
    printed = capsys.readouterr()
    log = (paths.logs_dir(home) / "dashboard.log").read_text(encoding="utf-8")
    assert "could not close its server (OSError)" in log
    assert "secret-text" not in log + printed.out + printed.err
    _really_close(made[0])


def test_it_listens_on_the_local_address_only(home, monkeypatch: pytest.MonkeyPatch):
    seen: list[dict[str, Any]] = []
    real = waitress.create_server  # pyright: ignore[reportAttributeAccessIssue]

    def recording(app: Any, **kwargs: Any) -> Any:
        seen.append(kwargs)
        return real(app, **kwargs)

    monkeypatch.setattr(waitress, "create_server", recording)
    port = free_port()
    assert run_once(home, port=port, max_loops=1) == 0
    assert [(made["host"], made["port"]) for made in seen] == [("127.0.0.1", port)]


def test_it_ends_when_asked_and_removes_its_heartbeat(home):
    port = free_port()
    with a_dashboard(home, port=port) as dash:
        beat = dash.wait_until_beating()
        _set(home, END_ASKED, f"{beat.pid}:{to_text(beat.started_at)}")
        assert dash.code() == 0
    assert _heartbeat(home) is None
    assert _setting(home, END_ASKED) is None
    assert _setting(home, ENDED_AT) == to_text(dash.clk.now())  # so doctor says when it ended
    socket.create_server(("127.0.0.1", port)).close()  # the port is free again


def test_a_start_that_opens_the_port_forgets_when_the_last_one_ended(home):
    _set(home, ENDED_AT, to_text(START - timedelta(minutes=5)))
    port = free_port()
    with socket.create_server(("127.0.0.1", port)):
        assert run_once(home, port=port, max_loops=1) == 5
    assert _setting(home, ENDED_AT) == to_text(START - timedelta(minutes=5))  # nothing ran
    assert run_once(home, port=port, max_loops=1) == 0
    assert _setting(home, ENDED_AT) is None


def test_an_end_asked_of_an_earlier_dashboard_is_forgotten(home):
    _set(home, END_ASKED, "1:2020-01-01T00:00:00Z")
    assert run_once(home, port=free_port(), max_loops=3) == 0
    assert _setting(home, END_ASKED) is None
    assert _heartbeat(home) is not None  # it ran its loops: the request was not for it


def test_a_port_in_use_is_a_problem(home, capsys: pytest.CaptureFixture[str]):
    port = free_port()
    with socket.create_server(("127.0.0.1", port)):
        assert run_once(home, port=port, max_loops=1) == 5
    problem = _setting(home, PROBLEM)
    assert problem is not None and problem.startswith(f"port {port} could not be opened")
    assert capsys.readouterr().out == f"The dashboard could not start: {problem}.\n"
    log = (paths.logs_dir(home) / "dashboard.log").read_text(encoding="utf-8")
    assert problem in log
    assert run_once(home, port=port, max_loops=1) == 0
    assert _setting(home, PROBLEM) is None


def test_a_port_in_use_is_found_even_where_the_server_would_share_it(
    home, monkeypatch: pytest.MonkeyPatch
):
    """Waitress sets SO_REUSEADDR, which on Windows lets it bind a port another socket listens on.
    The stand-in opens anything, as Waitress does there: the dashboard still finds the port taken
    and never makes the server."""
    made: list[dict[str, Any]] = []
    monkeypatch.setattr(waitress, "create_server", lambda app, **kwargs: made.append(kwargs))
    port = free_port()
    with socket.create_server(("127.0.0.1", port)):
        assert run_once(home, port=port, max_loops=1) == 5
    assert made == []


def test_a_second_dashboard_says_one_is_running(home, capsys: pytest.CaptureFixture[str]):
    clk = FakeClock(START)
    with closing(db.connect(home)) as conn:
        store.beat(conn, "dashboard", os.getpid() + 1, clk.now() - timedelta(seconds=4))
    port = free_port()
    with socket.create_server(("127.0.0.1", port)):
        assert run_once(home, clk, port=port, max_loops=1) == 3
    assert capsys.readouterr().out == "The dashboard is already running.\n"
    assert _setting(home, PROBLEM) is None
    beat = _heartbeat(home)
    assert beat is not None and beat.pid == os.getpid() + 1  # left as it was


def test_a_second_dashboard_on_another_port_is_refused(
    home, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    clk = FakeClock(START)
    other = os.getpid() + 1
    with closing(db.connect(home)) as conn:
        store.beat(conn, "dashboard", other, clk.now() - timedelta(seconds=4))
        before = store.heartbeat(conn, "dashboard")
    assert before is not None
    _set(home, END_ASKED, _asked_to_end(before))
    made: list[Any] = []
    monkeypatch.setattr(waitress, "create_server", _stand_in(made))
    assert run_once(home, clk, port=free_port(), max_loops=1) == 3
    assert capsys.readouterr().out == "The dashboard is already running.\n"
    assert made == []
    assert _heartbeat(home) == before
    assert _setting(home, END_ASKED) == _asked_to_end(before)
    assert _setting(home, PROBLEM) is None


def test_a_port_held_by_waitress_itself_is_found(home):
    """Waitress sets SO_REUSEADDR on its socket: on Windows the case the port check exists for."""

    def app(environ: Any, start_response: Any) -> list[bytes]:
        start_response("200 OK", [("Content-Type", "text/plain")])
        return [b"held"]

    port = free_port()
    held: Any = REAL_CREATE_SERVER(app, host=HOST, port=port)  # made, not run: it listens
    try:
        assert run_once(home, port=port, max_loops=1) == 5
    finally:
        held.close()
        held.task_dispatcher.shutdown()
    problem = _setting(home, PROBLEM)
    assert problem is not None and problem.startswith(f"port {port} could not be opened")


def test_waitress_s_own_log_lines_reach_the_dashboard_log(home):
    with a_dashboard(home, port=free_port()) as dash:
        dash.wait_until_beating()
        logging.getLogger("waitress").warning("a line from waitress itself")
    log = (paths.logs_dir(home) / "dashboard.log").read_text(encoding="utf-8")
    assert "a line from waitress itself" in log


def test_a_port_in_use_with_a_silent_dashboard_is_a_problem(home):
    clk = FakeClock(START)
    with closing(db.connect(home)) as conn:
        store.beat(conn, "dashboard", os.getpid() + 1, clk.now() - timedelta(minutes=2))
    port = free_port()
    with socket.create_server(("127.0.0.1", port)):
        assert run_once(home, clk, port=port, max_loops=1) == 5
    assert _setting(home, PROBLEM) is not None


def test_the_saved_port_is_used(home):
    port = free_port()
    _set(home, PORT_SETTING, str(port))
    with a_dashboard(home) as dash:
        dash.wait_until_beating()
        assert _fetch(address(port) + "/") == 200


def test_sigterm_ends_it_removing_its_heartbeat_and_handlers_are_put_back(home):
    before = signal.getsignal(signal.SIGTERM)
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        if len(slept) == 2:
            signal.raise_signal(signal.SIGTERM)

    assert process.run(home, FakeClock(START), port=free_port(), sleep=sleep) == 0
    assert len(slept) == 2
    assert signal.getsignal(signal.SIGTERM) == before
    assert _heartbeat(home) is None  # a start right after it is not refused as a second one
    assert _setting(home, ENDED_AT) == to_text(START)


def test_without_the_time_zone_it_does_not_start(
    home, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    def unreadable():
        raise ZoneInfoNotFoundError("no zone")

    monkeypatch.setattr(process, "local_zone", unreadable)
    assert run_once(home, port=free_port(), max_loops=1) == 4
    assert capsys.readouterr().out == scheduler.NO_ZONE + "\n"
