"""One try of one run: start the job's command, keep checking in, enforce the time limit, obey a
stop request and record the result, even if the scheduler has died meanwhile."""

import logging
import os
import sqlite3
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from cats_eye import db, logs, paths, proc, rules, store
from cats_eye.clock import Clock
from cats_eye.model import RunState


def run(
    home: Path,
    run_id: int,
    clock: Clock,
    *,
    poll_every: float = 1.0,
    beat_every: float = 5.0,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Run the try the run is on. 0 when the result was recorded; 1 when there was nothing to
    run (no such run, not running, or a runner already took this try)."""
    log = logs.setup(home, "runner")
    conn = db.connect(home)
    try:
        return _run(home, conn, run_id, clock, poll_every, beat_every, sleep, log)
    finally:
        conn.close()


def _run(
    home: Path,
    conn: sqlite3.Connection,
    run_id: int,
    clock: Clock,
    poll_every: float,
    beat_every: float,
    sleep: Callable[[float], None],
    log: logging.Logger,
) -> int:
    with db.transaction(conn):
        the_run = store.get_run(conn, run_id)
        if the_run is None or the_run.state is not RunState.RUNNING:
            log.info("run %s is not running, so there is nothing to run", run_id)
            return 1
        job = store.get_job(conn, the_run.job_key)
        if job is None:
            log.error("run %s belongs to the unknown job %s", run_id, the_run.job_key)
            return 1
        number = the_run.tries_used
        output = paths.output_dir(home, run_id) / f"try-{number}.log"
        started = clock.now()
        try:
            try_id = store.add_try(
                conn, run_id, number, started, output.relative_to(home).as_posix()
            )
        except sqlite3.IntegrityError:
            log.info("run %s try %s already has a runner", run_id, number)
            return 1
    output.parent.mkdir(parents=True, exist_ok=True)

    try:
        child = proc.Child.start(
            job.command, cwd=job.folder, env={**os.environ, **job.env}, output=output
        )
    except proc.CannotStart as problem:
        with open(output, "ab") as out:
            out.write(f"{problem}\n".encode())
        log.warning("run %s try %s could not start: %s", run_id, number, problem)
        _finish(conn, run_id, number, try_id, clock, None, False, False, log)
        return 0
    try:
        exit_code, timed_out, stopped = _watch(
            conn, child, run_id, job.too_long_s, started, clock, poll_every, beat_every, sleep
        )
        _finish(conn, run_id, number, try_id, clock, exit_code, timed_out, stopped, log)
    except BaseException:
        child.kill_tree()  # no job may keep running once its run can no longer be recorded
        raise
    return 0


def _watch(
    conn: sqlite3.Connection,
    child: proc.Child,
    run_id: int,
    too_long_s: int | None,
    started: datetime,
    clock: Clock,
    poll_every: float,
    beat_every: float,
    sleep: Callable[[float], None],
) -> tuple[int | None, bool, bool]:
    """Wait for the command: (exit code, ended for being too long, ended by a stop request)."""
    store.beat_run(conn, run_id, clock.now())
    last_beat = clock.now()
    while True:
        code = child.poll()
        if code is not None:
            return code, False, False
        if store.stop_requested(conn, run_id):
            child.kill_tree()
            return child.poll(), False, True
        now = clock.now()
        if too_long_s is not None and (now - started).total_seconds() >= too_long_s:
            child.kill_tree()
            return child.poll(), True, False
        if (now - last_beat).total_seconds() >= beat_every:
            store.beat_run(conn, run_id, now)
            last_beat = now
        sleep(poll_every)


def _finish(
    conn: sqlite3.Connection,
    run_id: int,
    number: int,
    try_id: int,
    clock: Clock,
    exit_code: int | None,
    timed_out: bool,
    stopped: bool,
    log: logging.Logger,
) -> None:
    """Record the try, then the run as it is now (a stop request made meanwhile must be kept).

    The run is written only while it is still running this try: if the scheduler judged it
    interrupted, or it has been started again, the try is recorded and the run left as it is."""
    now = clock.now()
    with db.transaction(conn):
        fresh = store.get_run(conn, run_id)
        assert fresh is not None  # runs are never deleted
        job = store.get_job(conn, fresh.job_key)
        assert job is not None  # a removed job keeps its row
        ended = rules.finish_try(
            fresh, job, now, exit_code=exit_code, timed_out=timed_out, stopped=stopped
        )
        result = RunState.FAILED if ended.state is RunState.RETRYING else ended.state
        store.end_try(conn, try_id, now, exit_code, result.value)
        written = store.save_run(conn, ended, only_if_try=number)
    if written:
        log.info("run %s try %s ended: %s", run_id, number, ended.state.value)
    else:
        log.info("run %s try %s ended (%s), but the run had moved on", run_id, number, result)
