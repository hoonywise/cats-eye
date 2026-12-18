"""The keep-alive pass: start the scheduler if it is not running, and email when it cannot; then
start the dashboard if it is not running."""

import logging
import os
import sqlite3
import sys
import time
from collections.abc import Callable
from datetime import datetime, tzinfo
from pathlib import Path

from cats_eye import db, logs, mail, paths, proc, secrets, store
from cats_eye.clock import Clock, local_zone, show, to_text
from cats_eye.scheduler import LOCK_TRY_EVERY_S, LOCK_WAIT_S, heartbeat_is_fresh

START_WAIT_S = 30
STAY_EVERY_S = 60
PROBLEM = "keeper.problem"  # what the last pass could not do; unset after a healthy pass
ALERTED = "keeper.alerted"  # the problem the keeper last emailed successfully; unset likewise
DID_NOT_START = "the scheduler did not start"
NOT_RESPONDING = "the scheduler is running but not responding"
# why the last pass could not start the dashboard; unset by a pass that finds it running
DASHBOARD_PROBLEM = "keeper.dashboard_problem"
DASHBOARD_DID_NOT_START = "the dashboard did not start"

Spawn = Callable[[list[str], Path], proc.Spawned]
Send = Callable[[sqlite3.Connection, str, str], None]


def run(
    home: Path,
    clock: Clock,
    *,
    spawn: Spawn = proc.spawn_detached,
    sleep: Callable[[float], None] = time.sleep,
    max_passes: int | None = None,
    send: Send = mail.send_now,
    tz: tzinfo | None = None,
) -> int:
    """One pass, then exit, unless the scheduler or the dashboard could not leave this process's
    group: then keep passing every STAY_EVERY_S seconds (max_passes ends that, for tests). While
    it stays, a pass that fails is logged and the next one follows: ending would end what it
    started with it. `tz` is the zone its email shows the time in: the PC's when not given.

    The database is opened here, before either part is started, so the two never make a new
    database together. The dashboard is looked at after the scheduler, and nothing in its part can
    stop or fail the pass."""
    started = clock.now()  # the heartbeat names this process by its pid and this
    home.mkdir(parents=True, exist_ok=True)
    log = logs.setup(home, "keeper")
    conn = db.connect(home)
    try:
        passes = 0
        stays = False
        while True:
            try:
                problem, stays_now = _pass(home, clock, conn, spawn, sleep, log, started)
                if stays_now:  # first, so a failure in _note cannot end the keeper
                    stays = True
                    store.set_setting(conn, "keeper.mode", "stays")
                _note(conn, problem, clock.now(), send, tz, log)
            except Exception:
                if not stays:
                    raise
                log.exception("a pass failed; the next one is in %d seconds", STAY_EVERY_S)
            if _look_after_the_dashboard(home, clock, conn, spawn, sleep, log):
                stays = True
            passes += 1
            if not stays:
                store.set_setting(conn, "keeper.mode", "exits")
                return 0
            if max_passes is not None and passes >= max_passes:
                return 0
            sleep(STAY_EVERY_S)
    finally:
        conn.close()


def _pass(
    home: Path,
    clock: Clock,
    conn: sqlite3.Connection,
    spawn: Spawn,
    sleep: Callable[[float], None],
    log: logging.Logger,
    started: datetime,
) -> tuple[str | None, bool]:
    """Do one pass of the keeper that started at `started`. What it could not do (None when the
    scheduler is running), and whether it started a scheduler that Windows would not let leave
    the group."""
    store.beat(conn, "keeper", os.getpid(), clock.now(), started_at=started)
    scheduler = store.heartbeat(conn, "scheduler")
    if scheduler is not None and heartbeat_is_fresh(scheduler.beat_at, clock.now()):
        log.info("the scheduler is running")
        return None, False
    # A command holds the lock for a moment when it carries out a request with no scheduler
    # running: that is not a scheduler that has stopped responding.
    lock = proc.Lock.acquire_within(paths.lock_file(home), LOCK_WAIT_S, LOCK_TRY_EVERY_S, sleep)
    if lock is None:
        # A scheduler that beat while this pass waited is running: after a wake from sleep this
        # pass can come before the scheduler's first tick.
        scheduler = store.heartbeat(conn, "scheduler")
        if scheduler is not None and heartbeat_is_fresh(scheduler.beat_at, clock.now()):
            log.info("the scheduler is running")
            return None, False
        log.warning("the scheduler holds its lock but does not beat; not starting another")
        return NOT_RESPONDING, False
    lock.release()
    before = clock.now()
    try:
        spawned = _spawn("scheduler", home, spawn)
    except (proc.CannotStart, OSError) as problem:
        log.error("could not start the scheduler: %s", problem)
        return DID_NOT_START, False
    if _first_beat("scheduler", before, clock, conn, sleep):
        log.info("started the scheduler (process %d)", spawned.pid)
        return None, not spawned.left_parent_group
    log.error("started the scheduler (process %d) but it never beat", spawned.pid)
    return DID_NOT_START, not spawned.left_parent_group


def _spawn(part: str, home: Path, spawn: Spawn) -> proc.Spawned:
    """Start `python -m cats_eye <part>` on this data folder, its output to logs/<part>.out."""
    command = [sys.executable, "-m", "cats_eye", "--home", str(home), part]
    return spawn(command, paths.logs_dir(home) / f"{part}.out")


def _first_beat(
    part: str,
    before: datetime,
    clock: Clock,
    conn: sqlite3.Connection,
    sleep: Callable[[float], None],
) -> bool:
    """Wait up to START_WAIT_S seconds for a fresh heartbeat of the part from `before` on."""
    for waited in range(START_WAIT_S + 1):
        beat = store.heartbeat(conn, part)
        if (
            beat is not None
            and beat.beat_at >= before
            and heartbeat_is_fresh(beat.beat_at, clock.now())
        ):
            return True
        if waited < START_WAIT_S:
            sleep(1)
    return False


def _look_after_the_dashboard(
    home: Path,
    clock: Clock,
    conn: sqlite3.Connection,
    spawn: Spawn,
    sleep: Callable[[float], None],
    log: logging.Logger,
) -> bool:
    """The dashboard's part of a pass: whether it started a dashboard that Windows would not let
    leave the group, so the keeper must stay.

    Nothing in it can stop or fail the pass: an error is logged by its class name and where it was
    raised, never its text, and the pass goes on. What it could not do is kept in
    DASHBOARD_PROBLEM for `doctor`; nothing is emailed."""
    stays = False
    try:
        problem, stays = _dashboard_pass(home, clock, conn, spawn, sleep, log)
        if stays:  # first, so a failure noting the problem cannot end the keeper
            store.set_setting(conn, "keeper.mode", "stays")
        store.set_setting(conn, DASHBOARD_PROBLEM, problem)
    except Exception as error:
        log.error(
            "could not look after the dashboard (%s)\n%s", type(error).__name__, logs.where(error)
        )
    return stays


def _dashboard_pass(
    home: Path,
    clock: Clock,
    conn: sqlite3.Connection,
    spawn: Spawn,
    sleep: Callable[[float], None],
    log: logging.Logger,
) -> tuple[str | None, bool]:
    """Start the dashboard when its heartbeat is missing or not fresh. What it could not do (None
    when the dashboard is running), and whether it started a dashboard that Windows would not let
    leave the group."""
    beat = store.heartbeat(conn, "dashboard")
    if beat is not None and heartbeat_is_fresh(beat.beat_at, clock.now()):
        log.info("the dashboard is running")
        return None, False
    before = clock.now()
    try:
        spawned = _spawn("dashboard", home, spawn)
    except (proc.CannotStart, OSError) as error:
        log.error("could not start the dashboard (%s)", type(error).__name__)
        return DASHBOARD_DID_NOT_START, False
    if _first_beat("dashboard", before, clock, conn, sleep):
        log.info("started the dashboard (process %d)", spawned.pid)
        return None, not spawned.left_parent_group
    log.error("started the dashboard (process %d) but it never beat", spawned.pid)
    return DASHBOARD_DID_NOT_START, not spawned.left_parent_group


def _note(
    conn: sqlite3.Connection,
    problem: str | None,
    now: datetime,
    send: Send,
    tz: tzinfo | None,
    log: logging.Logger,
) -> None:
    """Keep the pass's problem in `keeper.problem`, and email it the first time: the scheduler
    that would send alerts is the part that is not running. `keeper.alerted` holds the problem an
    email was sent for, and only once the send worked: a send that failed (the network is often
    not up yet just after a restart) is tried again on the next pass, and a different problem is
    emailed too. The same problem is not emailed twice before a healthy pass clears both
    settings. Mail never stops the keeper."""
    if problem is None:
        store.set_setting(conn, PROBLEM, None)
        store.set_setting(conn, ALERTED, None)
        return
    store.set_setting(conn, PROBLEM, problem)
    if store.get_setting(conn, ALERTED) == problem:
        return
    body = (
        f"The keep-alive could not start the scheduler at {_when(now, tz)}: {problem}.\n"
        "Run: python -m cats_eye doctor\n"
    )
    try:
        send(conn, f"cats-eye: {problem}", body)
    except Exception as error:
        # These say what failed in safe words; any other error's text could echo a password.
        safe = isinstance(error, mail.NotSetUp | mail.SendFailed | secrets.Unavailable)
        log.error("could not email that %s: %s", problem, error if safe else type(error).__name__)
    else:
        log.info("emailed that %s", problem)
        store.set_setting(conn, ALERTED, problem)


def _when(moment: datetime, tz: tzinfo | None) -> str:
    """The moment in the zone given, else the PC's; as UTC text when the PC's zone cannot be read,
    which is also a reason the scheduler would not start."""
    try:
        return show(moment, tz if tz is not None else local_zone())
    except Exception:  # tzlocal raises several kinds of error
        return to_text(moment)
