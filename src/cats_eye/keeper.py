"""The keep-alive pass: start the scheduler if it is not running, and email when it cannot."""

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
ALERTED = "keeper.alerted"  # the moment the keeper emailed about its problem; unset likewise
DID_NOT_START = "the scheduler did not start"
NOT_RESPONDING = "the scheduler is running but not responding"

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
    """One pass, then exit, unless the scheduler could not leave this process's group: then keep
    passing every STAY_EVERY_S seconds (max_passes ends that, for tests). While it stays, a pass
    that fails is logged and the next one follows: ending would end the scheduler with it. `tz`
    is the zone its email shows the time in: the PC's when not given."""
    home.mkdir(parents=True, exist_ok=True)
    log = logs.setup(home, "keeper")
    conn = db.connect(home)
    try:
        passes = 0
        stays = False
        while True:
            try:
                problem, stays_now = _pass(home, clock, conn, spawn, sleep, log)
                if stays_now:  # first, so a failure in _note cannot end the keeper
                    stays = True
                    store.set_setting(conn, "keeper.mode", "stays")
                _note(conn, problem, clock.now(), send, tz, log)
            except Exception:
                if not stays:
                    raise
                log.exception("a pass failed; the next one is in %d seconds", STAY_EVERY_S)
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
) -> tuple[str | None, bool]:
    """Do one pass. What it could not do (None when the scheduler is running), and whether it
    started a scheduler that Windows would not let leave the group."""
    store.beat(conn, "keeper", os.getpid(), clock.now())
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
    command = [sys.executable, "-m", "cats_eye", "--home", str(home), "scheduler"]
    try:
        spawned = spawn(command, paths.logs_dir(home) / "scheduler.out")
    except (proc.CannotStart, OSError) as problem:
        log.error("could not start the scheduler: %s", problem)
        return DID_NOT_START, False
    for waited in range(START_WAIT_S + 1):
        beat = store.heartbeat(conn, "scheduler")
        if (
            beat is not None
            and beat.beat_at >= before
            and heartbeat_is_fresh(beat.beat_at, clock.now())
        ):
            log.info("started the scheduler (process %d)", spawned.pid)
            return None, not spawned.left_parent_group
        if waited < START_WAIT_S:
            sleep(1)
    log.error("started the scheduler (process %d) but it never beat", spawned.pid)
    return DID_NOT_START, not spawned.left_parent_group


def _note(
    conn: sqlite3.Connection,
    problem: str | None,
    now: datetime,
    send: Send,
    tz: tzinfo | None,
    log: logging.Logger,
) -> None:
    """Keep the pass's problem in `keeper.problem`, and email it the first time: the scheduler
    that would send alerts is the part that is not running. Not again until a healthy pass clears
    both settings, even when the email could not be sent, so a mail server that is down is not
    tried every five minutes. Mail never stops the keeper."""
    if problem is None:
        store.set_setting(conn, PROBLEM, None)
        store.set_setting(conn, ALERTED, None)
        return
    store.set_setting(conn, PROBLEM, problem)
    if store.get_setting(conn, ALERTED) is not None:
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
    store.set_setting(conn, ALERTED, to_text(now))


def _when(moment: datetime, tz: tzinfo | None) -> str:
    """The moment in the zone given, else the PC's; as UTC text when the PC's zone cannot be read,
    which is also a reason the scheduler would not start."""
    try:
        return show(moment, tz if tz is not None else local_zone())
    except Exception:  # tzlocal raises several kinds of error
        return to_text(moment)
