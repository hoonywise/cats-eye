"""One try of one run: start the job's command, keep checking in, enforce the time limit, obey a
stop request and record the result, even if the scheduler has died meanwhile.

The time limit is measured on a monotonic clock: the clock the moments are stored on moves in
whole seconds and can be stepped by a time sync, and neither may cut a run short."""

import logging
import os
import sqlite3
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

from cats_eye import db, logs, paths, proc, rules, store, stored_secrets
from cats_eye.clock import Clock
from cats_eye.model import RunState

RETRY_EVERY_S = 3.0
GIVE_UP_AFTER_S = 300.0


def run(
    home: Path,
    run_id: int,
    clock: Clock,
    *,
    poll_every: float = 1.0,
    beat_every: float = 5.0,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> int:
    """Run the try the run is on. 0 when the result was recorded; 1 when there was nothing to
    run (no such run, not running, or a runner already took this try). `monotonic` gives the
    seconds the time limit is measured in."""
    log = logs.setup(home, "runner")
    conn = db.connect(home)
    try:
        return _run(home, conn, run_id, clock, poll_every, beat_every, sleep, monotonic, log)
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
    monotonic: Callable[[], float],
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
        began = monotonic()  # the time limit counts from here
        try:
            try_id = store.add_try(
                conn, run_id, number, started, output.relative_to(home).as_posix()
            )
        except sqlite3.IntegrityError:
            log.info("run %s try %s already has a runner", run_id, number)
            return 1
    if the_run.stop_requested:
        # Asked to stop after it was given its turn: its command is never started, and the try
        # ends stopped, as a stop while it runs ends it.
        log.info("run %s try %s was asked to stop before it started", run_id, number)
        _finish(conn, run_id, number, try_id, clock, sleep, log, Outcome(None, False, True))
        return 0
    # A fresh heartbeat before its values are looked for, which can take a while (a file on a
    # slow share): the run is judged by its last one.
    if _beat(conn, run_id, number, clock.now(), log) is False:
        log.info("run %s try %s: the run had moved on before it started", run_id, number)
        _finish(conn, run_id, number, try_id, clock, sleep, log, None)
        return 0
    # Its stored secrets: a value that cannot be found is never a reason not to start (spec 5.4).
    try:
        defined = store.stored_secrets(conn)
    except sqlite3.Error as error:
        # Read as none set up here: each is not given, and its inherited name is taken out.
        log.warning(
            "run %s try %s: the stored secrets could not be read (%s); none is given",
            run_id,
            number,
            type(error).__name__,
        )
        defined = {}
    values, given = stored_secrets.give(job.secrets, defined)
    # A running job is worth more than the record of where its values came from.
    try:
        store.record_secret_uses(conn, job.key, given, started, run_id)
    except sqlite3.OperationalError as busy:
        log.warning(
            "run %s try %s: the database is busy (%s); no secret record", run_id, number, busy
        )
    except sqlite3.Error as error:
        log.warning(
            "run %s try %s: the database failed (%s); no secret record",
            run_id,
            number,
            type(error).__name__,
        )
    not_given = [name for name in job.secrets if name not in values]
    try:
        _begin_output(output, [one.line for one in given])
        child = _start(job.command, job.folder, {**job.env, **values}, not_given, output)
    except _NotStarted as problem:
        # The try is recorded, so it must end: as a command that could not start, whose job's
        # tries then apply.
        try:
            with open(output, "ab") as out:
                out.write(f"{problem}\n".encode())
        except OSError:
            pass  # no output file to say it in: the log says it
        log.warning("run %s try %s could not start: %s", run_id, number, problem)
        _finish(conn, run_id, number, try_id, clock, sleep, log, Outcome(None, False, False))
        return 0
    try:
        outcome = _watch(
            conn,
            child,
            run_id,
            number,
            job.too_long_s,
            began,
            monotonic,
            clock,
            poll_every,
            beat_every,
            sleep,
            log,
        )
        if outcome is None:
            child.kill_tree()  # two copies of one job must never run at once
            _finish(conn, run_id, number, try_id, clock, sleep, log, None)
        else:
            _finish(conn, run_id, number, try_id, clock, sleep, log, outcome)
    except BaseException:
        child.kill_tree()  # no job may keep running once its run can no longer be recorded
        log.exception("run %s try %s: unexpected error", run_id, number)
        raise
    return 0


class _NotStarted(Exception):
    """The command was not started; the message says why in plain words that are safe to keep."""


def _begin_output(output: Path, lines: Sequence[str]) -> None:
    """Make the output folder and write the lines that come before the command's own output.
    Any failure raises _NotStarted, worded from what failed and the error's class."""
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        why = f"the output folder could not be made: {output.parent} ({type(error).__name__})"
        raise _NotStarted(why) from error
    if not lines:
        return
    try:
        with open(output, "ab") as out:
            out.write("".join(f"{line}\n" for line in lines).encode())
    except OSError as error:
        why = f"the output could not be written: {output} ({type(error).__name__})"
        raise _NotStarted(why) from error


def _start(
    command: str, folder: str, env: Mapping[str, str], drop: Collection[str], output: Path
) -> proc.Child:
    """Start the command with `env` added to this process's environment and the names in `drop`,
    the stored secrets that were not given, taken out of it. Any failure raises _NotStarted,
    worded from what failed and the error's class: an error's own text could hold a secret, and
    only proc.CannotStart's is built to be safe."""
    environment = stored_secrets.environment(os.environ, env, drop)
    try:
        return proc.Child.start(command, cwd=folder, env=environment, output=output)
    except proc.CannotStart as error:
        raise _NotStarted(str(error)) from error
    except Exception as error:
        raise _NotStarted(f"it could not be started ({type(error).__name__})") from error


class Outcome(NamedTuple):
    exit_code: int | None
    timed_out: bool  # the runner ended it for being too long
    stopped: bool  # the runner ended it because of a stop request


def _beat(
    conn: sqlite3.Connection, run_id: int, number: int, now: datetime, log: logging.Logger
) -> bool | None:
    """True when the beat was written, False when the run has moved on, None when the database
    was busy: a running job is worth more than one heartbeat, so the next poll tries again."""
    try:
        return store.beat_run(conn, run_id, now, only_if_try=number)
    except sqlite3.OperationalError as busy:
        log.warning("run %s try %s: the database is busy (%s); no heartbeat", run_id, number, busy)
        return None


def _watch(
    conn: sqlite3.Connection,
    child: proc.Child,
    run_id: int,
    number: int,
    too_long_s: int | None,
    began: float,
    monotonic: Callable[[], float],
    clock: Clock,
    poll_every: float,
    beat_every: float,
    sleep: Callable[[float], None],
    log: logging.Logger,
) -> Outcome | None:
    """Wait for the command. None when the run has moved on (a heartbeat was refused). The time
    limit counts from `began`, on `monotonic`."""
    last_beat = None  # None: the next poll beats
    first = _beat(conn, run_id, number, clock.now(), log)
    if first is False:
        return None
    if first:
        last_beat = clock.now()
    while True:
        code = child.poll()
        if code is not None:
            return Outcome(code, False, False)
        try:
            asked = store.stop_requested(conn, run_id)
        except sqlite3.OperationalError as busy:
            log.warning("run %s try %s: the database is busy (%s); not asked", run_id, number, busy)
            asked = False
        if asked:
            child.kill_tree()
            return Outcome(child.poll(), False, True)
        if too_long_s is not None and monotonic() - began >= too_long_s:
            child.kill_tree()
            return Outcome(child.poll(), True, False)
        now = clock.now()
        if last_beat is None or (now - last_beat).total_seconds() >= beat_every:
            beat = _beat(conn, run_id, number, now, log)
            if beat is False:
                return None
            if beat:
                last_beat = now
        sleep(poll_every)


def _finish(
    conn: sqlite3.Connection,
    run_id: int,
    number: int,
    try_id: int,
    clock: Clock,
    sleep: Callable[[float], None],
    log: logging.Logger,
    outcome: Outcome | None,
) -> None:
    """Record the try, then the run as it is now (a stop request made meanwhile must be kept).

    With no outcome the run had moved on: the command was ended, the try is recorded as
    interrupted and the run is left alone. Otherwise the run is written only while it is still
    running this try: if the scheduler judged it interrupted, or it has been started again, the
    try is recorded and the run left as it is. A busy database is waited out."""
    now = clock.now()

    def write() -> str:
        with db.transaction(conn):
            if outcome is None:
                store.end_try(conn, try_id, now, None, RunState.INTERRUPTED.value)
                return "the run had moved on, so the try was ended as interrupted"
            fresh = store.get_run(conn, run_id)
            # It was still running this try at its last beat, and the clean-up deletes only runs
            # that ended long ago.
            assert fresh is not None
            job = store.get_job(conn, fresh.job_key)
            assert job is not None  # a removed job keeps its row
            ended = rules.finish_try(
                fresh,
                job,
                now,
                exit_code=outcome.exit_code,
                timed_out=outcome.timed_out,
                stopped=outcome.stopped,
            )
            result = RunState.FAILED if ended.state is RunState.RETRYING else ended.state
            store.end_try(conn, try_id, now, outcome.exit_code, result.value)
            if store.save_run(conn, ended, only_if_try=number):
                return f"ended: {ended.state.value}"
            return f"ended ({result.value}), but the run had moved on"

    waited = 0.0
    while True:
        try:
            said = write()
            break
        except sqlite3.OperationalError as busy:
            if waited >= GIVE_UP_AFTER_S:
                raise
            log.warning("run %s try %s: the database is busy (%s); waiting", run_id, number, busy)
            sleep(RETRY_EVERY_S)
            waited += RETRY_EVERY_S
    log.info("run %s try %s %s", run_id, number, said)
