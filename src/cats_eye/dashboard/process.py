"""The dashboard process: the web server in a thread, the heartbeat, and ending when asked.

Only the `dashboard` command imports this, and Flask and Waitress are imported inside `run`, so
every other part of cats-eye works without them."""

import logging
import os
import signal
import socket
import sqlite3
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from types import FrameType
from typing import Any

from cats_eye import db, logs, scheduler, store
from cats_eye.clock import Clock, local_zone, to_text
from cats_eye.dashboard import (
    BEAT_EVERY_S,
    END_ASKED,
    ENDED_AT,
    HOST,
    PROBLEM,
    SERVING_PORT,
    address,
    port_of,
)

END_WAIT_S = 5  # how long an ending dashboard waits for its server's loop to close


def run(
    home: Path,
    clock: Clock,
    *,
    port: int | None = None,
    sleep: Callable[[float], None] = time.sleep,
    max_loops: int | None = None,
) -> int:
    """Serve the dashboard on `port` (else the saved one) until SIGINT or SIGTERM, until
    END_ASKED names this process, until its server stops by itself, or until an error in its own
    once-a-second loop (or max_loops, for tests).

    0: it ended; 3: a dashboard is already running, on whatever port (nothing is changed); 4: the
    PC's time zone could not be read; 5: the port could not be opened; 6: its server stopped by
    itself; 7: an error in its own loop ended it. For 5, 6 and 7, PROBLEM says why until a
    dashboard serves: a start that opens the port, or the next beat of one already serving, unsets
    it. A start that opens the port saves it in SERVING_PORT. An end asked for, by a signal, by
    its server stopping or by an error in its loop removes the heartbeat and SERVING_PORT, so the
    keep-alive or a person can start a new one at once, and saves when in ENDED_AT (for `doctor`)
    until a start that opens the port."""
    home.mkdir(parents=True, exist_ok=True)
    try:
        tz = local_zone()
    except Exception:  # tzlocal raises several kinds of error
        print(scheduler.NO_ZONE)
        return 4
    import waitress

    from cats_eye.dashboard.app import create_app

    log = logs.setup(home, "dashboard")
    _send_waitress_log_to(log)
    conn = db.connect(home)
    try:
        if _another_is_running(conn, clock.now()):
            print("The dashboard is already running.")
            return 3
        port = port_of(conn) if port is None else port
        token, boot = os.urandom(32).hex(), os.urandom(8).hex()
        app = create_app(home, clock, tz, port=port, token=token, boot=boot)
        try:
            _refuse_if_taken(port)
            # typeshed's stub for waitress leaves out the create_server the package exports.
            server = waitress.create_server(app, host=HOST, port=port, threads=4)  # pyright: ignore[reportAttributeAccessIssue]
        except OSError as error:
            return _not_opened(conn, log, port, error, clock.now())
        return _serve(conn, log, server, port, clock, sleep, max_loops)
    finally:
        conn.close()


def _send_waitress_log_to(log: logging.Logger) -> None:
    """Waitress's own messages go to the dashboard's log. There is no access log."""
    waitress_log = logging.getLogger("waitress")
    waitress_log.setLevel(logging.INFO)
    waitress_log.propagate = False
    for handler in log.handlers:
        if handler not in waitress_log.handlers:
            waitress_log.addHandler(handler)


def _refuse_if_taken(port: int) -> None:
    """Raise OSError when another socket holds the port.

    Waitress sets SO_REUSEADDR, which on Windows lets a socket bind a port another one is
    listening on, so its own bind would not fail there. `socket.create_server` sets it only where
    it means "past a closed connection's wait" (not on Windows), so it fails on a port in use on
    every system. It is closed at once, before Waitress opens the port."""
    socket.create_server((HOST, port)).close()


def _another_is_running(conn: sqlite3.Connection, now: datetime) -> bool:
    """Another process's dashboard heartbeat is fresh."""
    beat = store.heartbeat(conn, "dashboard")
    return (
        beat is not None
        and beat.pid != os.getpid()
        and scheduler.heartbeat_is_fresh(beat.beat_at, now)
    )


def _not_opened(
    conn: sqlite3.Connection, log: logging.Logger, port: int, error: OSError, now: datetime
) -> int:
    """The port could not be opened: 3 when another dashboard is running (one that started since
    the check in `run`), else 5, with the reason kept in PROBLEM."""
    if _another_is_running(conn, now):
        print("The dashboard is already running.")
        return 3
    problem = f"port {port} could not be opened ({type(error).__name__})"
    store.set_setting(conn, PROBLEM, problem)
    log.error("could not start: %s", problem)
    print(f"The dashboard could not start: {problem}.")
    return 5


def _serve(
    conn: sqlite3.Connection,
    log: logging.Logger,
    server: Any,
    port: int,
    clock: Clock,
    sleep: Callable[[float], None],
    max_loops: int | None,
) -> int:
    """Serve in a daemon thread; once a second, here, look for an end request, check that the
    server still serves, and beat. An error in this loop ends the dashboard (7): a dashboard that
    no longer beats must not leave a heartbeat that says it serves."""
    pid = os.getpid()
    started = clock.now()
    me = f"{pid}:{to_text(started)}"
    with db.transaction(conn):
        store.set_setting(conn, PROBLEM, None)
        store.set_setting(conn, ENDED_AT, None)
        # This process starts now, even when an earlier one that had its process id left a beat.
        store.clear_heartbeat(conn, "dashboard")
        store.beat(conn, "dashboard", pid, started, started_at=started)
        store.set_setting(conn, SERVING_PORT, str(port))
        if store.get_setting(conn, END_ASKED) not in (None, me):
            store.set_setting(conn, END_ASKED, None)  # meant for a dashboard that has gone
    log.info("serving at %s", address(port))
    ended_by: list[Exception] = []  # the error the server's loop ended with, if any

    def serve() -> None:
        try:
            server.run()
        except Exception as error:  # kept for the main loop to report
            ended_by.append(error)

    serving = threading.Thread(target=serve, name="dashboard server", daemon=True)
    stopping = False
    asked = False
    stopped = False  # its server stopped by itself
    failed: str | None = None  # why this loop ended with an error, if it did

    def stop(signum: int, frame: FrameType | None) -> None:
        nonlocal stopping
        stopping = True

    previous: dict[int, object] = {}
    try:
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGINT, signal.SIGTERM):
                previous[sig] = signal.signal(sig, stop)
        serving.start()
        last_beat = started
        loops = 0
        while not stopping and (max_loops is None or loops < max_loops):
            if store.get_setting(conn, END_ASKED) == me:
                asked = True
                break
            if not serving.is_alive():  # a dashboard that serves nothing must not look alive
                stopped = True
                break
            now = clock.now()
            # Also when the clock stepped back, so a beat is never held up by it.
            if now < last_beat or now - last_beat >= timedelta(seconds=BEAT_EVERY_S):
                _beat(conn, pid, now, started)
                last_beat = now
            loops += 1
            if not stopping and (max_loops is None or loops < max_loops):
                sleep(1)
    except Exception as error:  # for example, the database locked past its wait during a beat
        failed = f"it ended with an error ({type(error).__name__})"
        log.error("ended: %s\n%s", failed, logs.where(error))
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)  # type: ignore[arg-type]
        if stopped:  # said before the close is tried, so nothing in the close can keep it unsaid
            try:
                _say_the_server_stopped(conn, log, ended_by[0] if ended_by else None, clock.now())
            except Exception as error:  # nothing in saying so may keep the server open
                log.error("could not say that its server stopped (%s)", type(error).__name__)
        _end_serving(server, serving, log)
        # These once the port is closed, so a dashboard started as the heartbeat goes finds it free.
        if failed is not None:
            _ended_by_itself(conn, log, failed, clock.now())
        elif not stopped and (asked or stopping):
            with db.transaction(conn):
                store.clear_heartbeat(conn, "dashboard")
                store.set_setting(conn, ENDED_AT, to_text(clock.now()))
                store.set_setting(conn, SERVING_PORT, None)
                if asked:
                    store.set_setting(conn, END_ASKED, None)
        log.info("ended%s", " when asked" if asked else "")
    if failed is not None:
        return 7
    return 6 if stopped else 0


def _beat(conn: sqlite3.Connection, pid: int, now: datetime, started: datetime) -> None:
    """Beat, and unset PROBLEM in the same write: it says why no dashboard serves, and this one
    does. (A second start that found this one's heartbeat stale for a moment, as after the PC
    slept, saves one and ends.)"""
    with db.transaction(conn):
        store.beat(conn, "dashboard", pid, now, started_at=started)
        store.set_setting(conn, PROBLEM, None)


def _say_the_server_stopped(
    conn: sqlite3.Connection, log: logging.Logger, error: Exception | None, now: datetime
) -> None:
    """Its server stopped by itself (`_ended_by_itself`). The log gets the error's class name and
    where it was raised, never its text."""
    problem = "its server stopped" + ("" if error is None else f" ({type(error).__name__})")
    if error is None:
        log.error("ended: %s", problem)
    else:
        log.error("ended: %s\n%s", problem, logs.where(error))
    _ended_by_itself(conn, log, problem, now)


def _ended_by_itself(
    conn: sqlite3.Connection, log: logging.Logger, problem: str, now: datetime
) -> None:
    """An end nobody asked for: in one write PROBLEM says why, ENDED_AT says when, and the
    heartbeat and SERVING_PORT go, so the keep-alive starts a new dashboard; then it is said. A
    write that fails (the database locked past its wait) is logged by its class name, and the end
    goes on."""
    try:
        with db.transaction(conn):
            store.clear_heartbeat(conn, "dashboard")
            store.set_setting(conn, PROBLEM, problem)
            store.set_setting(conn, ENDED_AT, to_text(now))
            store.set_setting(conn, SERVING_PORT, None)
    except Exception as error:
        log.error("could not save that it ended (%s)", type(error).__name__)
    print(f"The dashboard ended: {problem}.")


def _end_serving(server: Any, serving: threading.Thread, log: logging.Logger) -> None:
    """Close the server, and every connection still open, and let its worker threads go.

    The closing is done in the server's own loop, through its trigger: a loop that waits on a
    socket another thread closed fails, and a browser keeps its connection open. The loop ends
    once nothing is left open. An error while closing is logged by its class name only and the
    end goes on: the trigger itself would log an error that reached it with its text."""
    from waitress import wasyncore

    failed: list[Exception] = []

    def close() -> None:
        try:
            server.close()  # the listening socket and the trigger
        except Exception as error:
            failed.append(error)
        # Every connection, and whatever the close left: once nothing is left the loop ends.
        wasyncore.close_all(server._map, ignore_all=True)

    try:
        if serving.is_alive():
            server.trigger.pull_trigger(close)
            serving.join(END_WAIT_S)
        else:
            close()
        server.task_dispatcher.shutdown()
    except Exception as error:
        failed.append(error)
    for error in failed:
        log.error("could not close its server (%s)", type(error).__name__)
