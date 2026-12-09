"""The keep-alive pass: start the scheduler if it is not running."""

import logging
import os
import sqlite3
import sys
import time
from collections.abc import Callable
from pathlib import Path

from cats_eye import db, logs, paths, proc, store
from cats_eye.clock import Clock
from cats_eye.scheduler import heartbeat_is_fresh

START_WAIT_S = 30
STAY_EVERY_S = 60

Spawn = Callable[[list[str], Path], proc.Spawned]


def run(
    home: Path,
    clock: Clock,
    *,
    spawn: Spawn = proc.spawn_detached,
    sleep: Callable[[float], None] = time.sleep,
    max_passes: int | None = None,
) -> int:
    """One pass, then exit, unless the scheduler could not leave this process's group: then keep
    passing every STAY_EVERY_S seconds (max_passes ends that, for tests). While it stays, a pass
    that fails is logged and the next one follows: ending would end the scheduler with it."""
    home.mkdir(parents=True, exist_ok=True)
    log = logs.setup(home, "keeper")
    conn = db.connect(home)
    try:
        passes = 0
        stays = False
        while True:
            try:
                if _pass(home, clock, conn, spawn, sleep, log):
                    stays = True
                    store.set_setting(conn, "keeper.mode", "stays")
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
) -> bool:
    """Do one pass. True when it started a scheduler that Windows would not let leave the group."""
    store.beat(conn, "keeper", os.getpid(), clock.now())
    scheduler = store.heartbeat(conn, "scheduler")
    if scheduler is not None and heartbeat_is_fresh(scheduler.beat_at, clock.now()):
        store.set_setting(conn, "keeper.problem", None)
        log.info("the scheduler is running")
        return False
    lock = proc.Lock.acquire(paths.lock_file(home))
    if lock is None:
        store.set_setting(conn, "keeper.problem", "the scheduler is running but not responding")
        log.warning("the scheduler holds its lock but does not beat; not starting another")
        return False
    lock.release()
    before = clock.now()
    command = [sys.executable, "-m", "cats_eye", "--home", str(home), "scheduler"]
    try:
        spawned = spawn(command, paths.logs_dir(home) / "scheduler.out")
    except (proc.CannotStart, OSError) as problem:
        store.set_setting(conn, "keeper.problem", "the scheduler did not start")
        log.error("could not start the scheduler: %s", problem)
        return False
    for waited in range(START_WAIT_S + 1):
        beat = store.heartbeat(conn, "scheduler")
        if (
            beat is not None
            and beat.beat_at >= before
            and heartbeat_is_fresh(beat.beat_at, clock.now())
        ):
            store.set_setting(conn, "keeper.problem", None)
            log.info("started the scheduler (process %d)", spawned.pid)
            break
        if waited < START_WAIT_S:
            sleep(1)
    else:
        store.set_setting(conn, "keeper.problem", "the scheduler did not start")
        log.error("started the scheduler (process %d) but it never beat", spawned.pid)
    return not spawned.left_parent_group
