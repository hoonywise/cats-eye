import logging
import os
import signal
import socket
import sqlite3
import urllib.request
from collections.abc import Callable
from contextlib import closing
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
    SERVING_PORT,
    address,
    process,
)
from tests.dash_helpers import (
    START,
    Dashboard,
    a_dashboard,
    asked_to_end,
    dash_beat,
    free_port,
    save_setting,
)
from tests.helpers import wait_until


def _setting(home: Path, key: str) -> str | None:
    with closing(db.connect(home)) as conn:
        return store.get_setting(conn, key)


def _fetch(url: str) -> int:
    """GET the address, with no proxy the PC may be set up with: the answer's status."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=10) as answer:
        return answer.status


def run_once(home: Path, clk: FakeClock | None = None, **kwargs: Any) -> int:
    """`process.run` in a thread until it ends by itself: its code."""
    return Dashboard(home, clk or FakeClock(START), **kwargs).code()


def test_it_serves_the_page_and_beats(home):
    port = free_port()
    with a_dashboard(home, port=port) as dash:
        first = dash.wait_until_beating()
        assert _fetch(address(port) + "/") == 200
        beat = dash_beat(home)
        assert beat is not None and beat.pid == os.getpid()
        wait_until(lambda: (later := dash_beat(home)) is not None and later.beat_at > first.beat_at)


def test_it_beats_every_five_seconds(home):
    assert run_once(home, port=free_port(), max_loops=7) == 0  # its passes at 0, 1, ... 6 seconds
    beat = dash_beat(home)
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
    assert dash_beat(home) is None  # so the keep-alive starts a new one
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
    assert dash_beat(home) is None
    assert _setting(home, ENDED_AT) == to_text(clk.now())
    assert _setting(home, SERVING_PORT) is None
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
    try:
        assert run_once(home, clk, port=free_port(), max_loops=50) == 6
        assert _setting(home, PROBLEM) == "its server stopped"
        assert dash_beat(home) is None
        assert _setting(home, ENDED_AT) == to_text(clk.now())
        printed = capsys.readouterr()
        log = (paths.logs_dir(home) / "dashboard.log").read_text(encoding="utf-8")
        assert "could not close its server (OSError)" in log
        assert "secret-text" not in log + printed.out + printed.err
    finally:
        for server in made:
            _really_close(server)


def test_a_server_that_cannot_be_closed_still_ends_when_asked(
    home, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    """Here the closing is done in the server's own loop, whose trigger would log the error's
    text if the error reached it."""
    made: list[Any] = []
    monkeypatch.setattr(waitress, "create_server", _stand_in(made, close=_cannot_close))
    try:
        with a_dashboard(home, port=free_port()) as dash:
            assert dash.end() == 0
        assert dash_beat(home) is None
        assert _setting(home, ENDED_AT) == to_text(dash.clk.now())
        printed = capsys.readouterr()
        log = (paths.logs_dir(home) / "dashboard.log").read_text(encoding="utf-8")
        assert "could not close its server (OSError)" in log
        assert "secret-text" not in log + printed.out + printed.err
    finally:
        for server in made:
            _really_close(server)


def test_an_error_in_its_own_loop_ends_it_and_says_why(
    home, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    real = store.beat
    beats: list[int] = []

    def locked_after_the_first(*args: Any, **kwargs: Any) -> None:
        beats.append(1)
        if len(beats) > 1:  # the database is locked past its wait during a beat
            raise sqlite3.OperationalError("secret-text")
        real(*args, **kwargs)

    monkeypatch.setattr(store, "beat", locked_after_the_first)
    port = free_port()
    clk = FakeClock(START)
    assert run_once(home, clk, port=port, max_loops=50) == 7
    assert len(beats) == 2  # it ended at the first beat that failed
    socket.create_server(("127.0.0.1", port)).close()  # the server was closed
    assert dash_beat(home) is None  # so doctor and the keep-alive do not see it running
    assert _setting(home, PROBLEM) == "it ended with an error (OperationalError)"
    assert _setting(home, ENDED_AT) == to_text(clk.now())
    assert _setting(home, SERVING_PORT) is None
    printed = capsys.readouterr()
    assert printed.out == "The dashboard ended: it ended with an error (OperationalError).\n"
    log = (paths.logs_dir(home) / "dashboard.log").read_text(encoding="utf-8")
    assert "OperationalError" in log and "_serve" in log  # its class and where it was raised
    assert "secret-text" not in log + printed.out + printed.err


def test_a_server_that_stopped_is_closed_even_when_its_end_cannot_be_saved(
    home, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setattr(waitress, "create_server", _stand_in([], run=lambda: None))
    real = store.set_setting

    def locked_at_the_end(conn: sqlite3.Connection, key: str, value: str | None) -> None:
        if key == PROBLEM and value is not None:  # only the write that says why it ended fails
            raise sqlite3.OperationalError("secret-text")
        real(conn, key, value)

    monkeypatch.setattr(store, "set_setting", locked_at_the_end)
    port = free_port()
    assert run_once(home, FakeClock(START), port=port, max_loops=50) == 6
    socket.create_server(("127.0.0.1", port)).close()  # the server was closed
    printed = capsys.readouterr()
    assert printed.out == "The dashboard ended: its server stopped.\n"
    log = (paths.logs_dir(home) / "dashboard.log").read_text(encoding="utf-8")
    assert "OperationalError" in log
    assert "secret-text" not in log + printed.out + printed.err


def test_it_listens_on_the_local_address_only(home, monkeypatch: pytest.MonkeyPatch):
    made: list[Any] = []
    monkeypatch.setattr(waitress, "create_server", _stand_in(made))
    port = free_port()
    assert run_once(home, port=port, max_loops=1) == 0
    # What the server's socket is bound to, as Waitress reads it back: numbers, as text.
    assert [(server.effective_host, server.effective_port) for server in made] == [
        ("127.0.0.1", str(port))
    ]


def test_it_ends_when_asked_and_removes_its_heartbeat(home):
    port = free_port()
    with a_dashboard(home, port=port) as dash:
        beat = dash.wait_until_beating()
        save_setting(home, END_ASKED, asked_to_end(beat))
        assert dash.code() == 0
    assert dash_beat(home) is None
    assert _setting(home, END_ASKED) is None
    assert _setting(home, ENDED_AT) == to_text(dash.clk.now())  # so doctor says when it ended
    socket.create_server(("127.0.0.1", port)).close()  # the port is free again


def test_a_serving_dashboard_saves_the_port_it_opened_until_it_ends(home):
    save_setting(home, PORT_SETTING, "8080")
    port = free_port()
    with a_dashboard(home, port=port) as dash:  # for this run only, as `dashboard --port` is
        dash.wait_until_beating()
        assert _setting(home, SERVING_PORT) == str(port)
        assert dash.end() == 0
    assert _setting(home, SERVING_PORT) is None
    assert _setting(home, PORT_SETTING) == "8080"


def test_a_start_that_opens_the_port_forgets_when_the_last_one_ended(home):
    save_setting(home, ENDED_AT, to_text(START - timedelta(minutes=5)))
    port = free_port()
    with socket.create_server(("127.0.0.1", port)):
        assert run_once(home, port=port, max_loops=1) == 5
    assert _setting(home, ENDED_AT) == to_text(START - timedelta(minutes=5))  # nothing ran
    assert run_once(home, port=port, max_loops=1) == 0
    assert _setting(home, ENDED_AT) is None


def test_an_end_asked_of_an_earlier_dashboard_is_forgotten(home):
    save_setting(home, END_ASKED, "1:2020-01-01T00:00:00Z")
    assert run_once(home, port=free_port(), max_loops=3) == 0
    assert _setting(home, END_ASKED) is None
    assert dash_beat(home) is not None  # it ran its loops: the request was not for it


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
        store.beat(
            conn,
            "dashboard",
            os.getpid() + 1,
            clk.now() - timedelta(seconds=4),
            started_at=clk.now() - timedelta(seconds=4),
        )
    port = free_port()
    with socket.create_server(("127.0.0.1", port)):
        assert run_once(home, clk, port=port, max_loops=1) == 3
    assert capsys.readouterr().out == "The dashboard is already running.\n"
    assert _setting(home, PROBLEM) is None
    beat = dash_beat(home)
    assert beat is not None and beat.pid == os.getpid() + 1  # left as it was


def test_a_second_dashboard_on_another_port_is_refused(
    home, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    clk = FakeClock(START)
    other = os.getpid() + 1
    with closing(db.connect(home)) as conn:
        store.beat(
            conn,
            "dashboard",
            other,
            clk.now() - timedelta(seconds=4),
            started_at=clk.now() - timedelta(seconds=4),
        )
        before = store.heartbeat(conn, "dashboard")
    assert before is not None
    save_setting(home, END_ASKED, asked_to_end(before))
    made: list[Any] = []
    monkeypatch.setattr(waitress, "create_server", _stand_in(made))
    assert run_once(home, clk, port=free_port(), max_loops=1) == 3
    assert capsys.readouterr().out == "The dashboard is already running.\n"
    assert made == []
    assert dash_beat(home) == before
    assert _setting(home, END_ASKED) == asked_to_end(before)
    assert _setting(home, PROBLEM) is None


def test_a_dashboard_that_started_since_the_check_is_not_a_problem(
    home, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    """Between the check in `run` and the open, another dashboard starts and takes the port."""
    clk = FakeClock(START)
    real = process._refuse_if_taken

    def another_starts_first(port: int) -> None:
        with closing(db.connect(home)) as conn:
            store.beat(conn, "dashboard", os.getpid() + 1, clk.now(), started_at=clk.now())
        real(port)

    monkeypatch.setattr(process, "_refuse_if_taken", another_starts_first)
    port = free_port()
    with socket.create_server(("127.0.0.1", port)):
        assert run_once(home, clk, port=port, max_loops=1) == 3
    assert capsys.readouterr().out == "The dashboard is already running.\n"
    assert _setting(home, PROBLEM) is None
    beat = dash_beat(home)
    assert beat is not None and beat.pid == os.getpid() + 1  # left as it was


def test_a_serving_dashboard_unsets_a_problem_at_its_next_beat(home):
    """A second start that found the port taken saved a problem; the first one serves on."""
    with a_dashboard(home, port=free_port()) as dash:
        dash.wait_until_beating()
        save_setting(home, PROBLEM, "port 2287 could not be opened (OSError)")
        known = dash_beat(home)  # the latest beat once the problem is there
        assert known is not None
        wait_until(lambda: (beat := dash_beat(home)) is not None and beat.beat_at > known.beat_at)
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
        store.beat(
            conn,
            "dashboard",
            os.getpid() + 1,
            clk.now() - timedelta(minutes=2),
            started_at=clk.now() - timedelta(minutes=2),
        )
    port = free_port()
    with socket.create_server(("127.0.0.1", port)):
        assert run_once(home, clk, port=port, max_loops=1) == 5
    assert _setting(home, PROBLEM) is not None


def test_the_saved_port_is_used(home):
    port = free_port()
    save_setting(home, PORT_SETTING, str(port))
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
    assert dash_beat(home) is None  # a start right after it is not refused as a second one
    assert _setting(home, ENDED_AT) == to_text(START)
    assert _setting(home, SERVING_PORT) is None


def test_without_the_time_zone_it_does_not_start(
    home, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    def unreadable():
        raise ZoneInfoNotFoundError("no zone")

    monkeypatch.setattr(process, "local_zone", unreadable)
    assert run_once(home, port=free_port(), max_loops=1) == 4
    assert capsys.readouterr().out == scheduler.NO_ZONE + "\n"
