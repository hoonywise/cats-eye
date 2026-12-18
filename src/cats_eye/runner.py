"""One try of one run: start the job's command, keep checking in, enforce the time limit, obey a
stop request and record the result, even if the scheduler has died meanwhile.

The time limit is measured on a monotonic clock: the clock the moments are stored on moves in
whole seconds and can be stepped by a time sync, and neither may cut a run short. That clock must
also count time asleep, as a wall-clock limit does, so `_awake_clock` picks one that does on each
system (Python's own `time.monotonic` stops while a Mac or Linux PC sleeps)."""

import logging
import os
import sqlite3
import sys
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

from cats_eye import db, logs, paths, proc, rules, sql_files, sql_launch, store, stored_secrets
from cats_eye.clock import Clock, local_zone
from cats_eye.model import Job, Run, RunState

RETRY_EVERY_S = 3.0
GIVE_UP_AFTER_S = 300.0


def _awake_clock() -> Callable[[], float]:
    """A monotonic clock that keeps counting while the PC sleeps. Windows' `time.monotonic` does;
    on macOS it stops, so `CLOCK_MONOTONIC` is read directly (it counts sleep there); on Linux
    `CLOCK_BOOTTIME` counts it."""
    if sys.platform == "darwin":
        return lambda: time.clock_gettime(time.CLOCK_MONOTONIC)
    if sys.platform == "linux":
        return lambda: time.clock_gettime(time.CLOCK_BOOTTIME)
    return time.monotonic


def run(
    home: Path,
    run_id: int,
    clock: Clock,
    *,
    poll_every: float = 1.0,
    beat_every: float = 5.0,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] | None = None,
) -> int:
    """Run the try the run is on. 0 when the result was recorded; 1 when there was nothing to
    run (no such run, not running, or a runner already took this try). `monotonic` gives the
    seconds the time limit is measured in (default: a clock that counts time asleep)."""
    log = logs.setup(home, "runner")
    conn = db.connect(home)
    watch = monotonic if monotonic is not None else _awake_clock()
    try:
        return _run(home, conn, run_id, clock, poll_every, beat_every, sleep, watch, log)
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
        # The job as it was when the run took its turn, whose shares the run holds: one saved
        # since, while this process was starting, waits for the next turn.
        try:
            job = store.job_at_turn(conn, the_run)
        except store.JobAtTurnUnreadable as error:
            log.error("run %s: %s", run_id, error)
            return 1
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
    if the_run.stop_requested:
        # Asked to stop after it was given its turn: its command is never started, and the try
        # ends stopped, as a stop while it runs ends it.
        log.info("run %s try %s was asked to stop before it started", run_id, number)
        _finish(conn, run_id, number, try_id, clock, sleep, log, Outcome(None, False, True), job)
        return 0
    # Its stored secrets, if it names any: a value that cannot be found is never a reason not to
    # start (spec 5.4). Looking them up can take a while (a file on a share that does not
    # answer), so meanwhile the heartbeat goes on and a stop request is looked for. A SQL export
    # looks up its connection's password instead, and starts the SQL program in the data folder.
    # Its connections are read only when it uses one, its query check's too: the record keeps
    # that one's password as one the job still wants.
    defined = sql_launch.connections_for(conn, job, log, f"run {run_id} try {number}")
    wanted: Mapping[str, str] = job.secrets
    command: str | Sequence[str] = job.command
    folder = job.folder
    if job.sql is not None:
        wanted = sql_launch.wanted(defined.get(job.sql.connection))
        command = sql_launch.args(home, "export", str(run_id))
        folder = str(home)
    found = stored_secrets.NOTHING
    if wanted:
        waiting = _Waiting(conn, run_id, number, clock, beat_every, log)
        looked = stored_secrets.look_up_while(
            home,
            wanted,
            waiting.go_on,
            every_s=poll_every,
            labels=sql_launch.labels(defined.values()),
        )
        if looked is None:
            log.info("run %s try %s: %s before it started", run_id, number, waiting.why)
            _finish(conn, run_id, number, try_id, clock, sleep, log, waiting.outcome, job)
            return 0
        found = looked
        if found.trouble is not None:
            log.warning("run %s try %s: %s", run_id, number, found.trouble)
        keep = sql_launch.wanted_names(job, defined)
        _record(conn, job.key, found, started, run_id, number, log, keep)
    add, drop = {**job.env, **found.values}, found.drop
    if job.sql is not None:
        add, drop = sql_launch.environment(job.sql.connection, job.env, found)
    try:
        _begin_output(output, stored_secrets.output_lines(found.given))
        began = monotonic()  # the time limit counts from the command's start
        child = _start(command, folder, add, drop, output)
    except _NotStarted as problem:
        # The try is recorded, so it must end: as a command that could not start, whose job's
        # tries then apply.
        try:
            with open(output, "ab") as out:
                out.write(f"{problem}\n".encode())
        except OSError:
            pass  # no output file to say it in: the log says it
        log.warning("run %s try %s could not start: %s", run_id, number, problem)
        _finish(conn, run_id, number, try_id, clock, sleep, log, Outcome(None, False, False), job)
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
            _finish(conn, run_id, number, try_id, clock, sleep, log, None, job)
        else:
            if outcome.stopped or outcome.timed_out:
                _drop_partial(job, the_run, log)
            _finish(conn, run_id, number, try_id, clock, sleep, log, outcome, job)
    except BaseException:
        child.kill_tree()  # no job may keep running once its run can no longer be recorded
        log.exception("run %s try %s: unexpected error", run_id, number)
        raise
    return 0


class _Waiting:
    """What a runner does while its job's stored secrets are looked up, at each `go_on`: look for
    a stop request, and write a heartbeat every `beat_every` seconds, the first at once. Once it
    says not to go on, `why` says why and `outcome` is the try's end: stopped, or None when the
    run has moved on (a heartbeat was refused)."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        run_id: int,
        number: int,
        clock: Clock,
        beat_every: float,
        log: logging.Logger,
    ) -> None:
        self._conn, self._run_id, self._number = conn, run_id, number
        self._clock, self._beat_every, self._log = clock, beat_every, log
        self._last_beat: datetime | None = None  # None: the next step beats
        self.why = ""
        self.outcome: Outcome | None = None

    def go_on(self) -> bool:
        try:
            asked = store.stop_requested(self._conn, self._run_id)
        except sqlite3.OperationalError as busy:
            self._log.warning(
                "run %s try %s: the database is busy (%s); not asked",
                self._run_id,
                self._number,
                busy,
            )
            asked = False
        if asked:
            self.why, self.outcome = "it was asked to stop", Outcome(None, False, True)
            return False
        now = self._clock.now()
        last = self._last_beat
        if last is None or not 0 <= (now - last).total_seconds() < self._beat_every:
            beat = _beat(self._conn, self._run_id, self._number, now, self._log)
            if beat is False:
                self.why, self.outcome = "the run had moved on", None
                return False
            if beat:
                self._last_beat = now
        return True


def _record(
    conn: sqlite3.Connection,
    job_key: str,
    found: stored_secrets.Found,
    started: datetime,
    run_id: int,
    number: int,
    log: logging.Logger,
    wanted: Collection[str],
) -> None:
    """Record where each value came from, and drop the record of names the job no longer wants
    (`wanted`). A running job is worth more than that record: a database error is logged, and
    the job goes on."""
    try:
        store.record_secret_uses(conn, job_key, found.given, started, run_id, wanted=wanted)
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


def _drop_partial(job: Job, run: Run, log: logging.Logger) -> None:
    """Remove the partial file of an export the runner ended (stopped or too long), as the SQL
    program names it: its earlier file is left as it was. Windows can hold it for a moment after
    the program was ended: that is waited for (`sql_files.remove`). Not done when the run moved
    on: its next try may be writing that file."""
    if job.sql is None:
        return
    try:
        name = sql_files.file_name(job.sql.file, run.due_at.astimezone(local_zone()))
        sql_files.remove(sql_files.partial_path(Path(job.sql.folder) / name))
    except Exception as error:  # the try must still be recorded
        log.warning("run %s: its partial file was not removed (%s)", run.id, type(error).__name__)


class _NotStarted(Exception):
    """The command was not started; the message says why in plain words that are safe to keep."""


def _begin_output(output: Path, lines: bytes) -> None:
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
            out.write(lines)
    except OSError as error:
        why = f"the output could not be written: {output} ({type(error).__name__})"
        raise _NotStarted(why) from error


def _start(
    command: str | Sequence[str],
    folder: str,
    env: Mapping[str, str],
    drop: Collection[str],
    output: Path,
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
            return Outcome(None, False, True)  # the kill's code is cats-eye's, not the command's
        if too_long_s is not None and monotonic() - began >= too_long_s:
            child.kill_tree()
            return Outcome(None, True, False)
        now = clock.now()
        if last_beat is None or not 0 <= (now - last_beat).total_seconds() < beat_every:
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
    ran: Job,
) -> None:
    """Record the try, then the run as it is now (a stop request made meanwhile must be kept).

    With no outcome the run had moved on: the command was ended, the try is recorded as
    interrupted and the run is left alone. Otherwise the run is written only while it is still
    running this try: if the scheduler judged it interrupted, or it has been started again, the
    try is recorded and the run left as it is. A busy database is waited out.

    Its exit code is judged by the "not yet" codes of the job that ran (`ran`, the job as it was
    when the run took its turn); whether the job is off, its tries and its wait before the next
    try are the job's as it is now, since they decide what happens next."""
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
                replace(job, not_yet=ran.not_yet),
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
