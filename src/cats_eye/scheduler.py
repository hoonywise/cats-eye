"""The scheduler: one process, one lock, and a loop whose tick carries out requests, runs the
rules, starts runners and checks, records and sends alerts, beats and checks itself."""

import hashlib
import logging
import os
import signal
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, tzinfo
from pathlib import Path
from types import FrameType

from cats_eye import alerts, db, jobsfile, logs, paths, proc, rules, secrets, store
from cats_eye.clock import Clock, local_zone, to_text
from cats_eye.model import Alert, AskCheck, Effect, Request, RunState, StartTry, State

STALE_AFTER_S = 60
BEAT_EVERY_S = 5
SELFCHECK_EVERY = timedelta(hours=1)
CHECK_LIMIT_S = 60  # a check still going after this long is ended, and counts as "not yet"
# A clock further than this from the last tick means the PC slept or the clock was set: runners
# get time to check in again before any is judged gone.
AWAKE_GAP = timedelta(seconds=10)
REQUEST_FAILED = "cats-eye ran into an error while carrying it out; the scheduler log has details"
NO_ZONE = (
    "The PC's time zone could not be read, so nothing can be scheduled. "
    "Run: python -m cats_eye doctor"
)

_Spawn = Callable[[Sequence[str], Path], proc.Spawned]
_log = logging.getLogger("cats_eye.scheduler")  # the logger logs.setup(home, "scheduler") gives


def _due(now: datetime, last: datetime | None, every: timedelta) -> bool:
    """True the first time, once `every` has passed, or when the clock stepped back."""
    return last is None or now < last or now - last >= every


def handle_requests(conn: sqlite3.Connection, now: datetime, tz: tzinfo, *, live: bool) -> int:
    """Carry out and answer each pending request, oldest first, and save the state, in one
    transaction, without the rest of a tick: for the command line when no scheduler is running.
    How many requests it answered."""
    with db.transaction(conn):
        before = store.load_state(conn, now)
        state = before
        pending = store.pending_requests(conn)
        for request_id, req in pending:
            state, _ = _answer(conn, state, request_id, req, now, tz, live=live, settle=False)
        store.save_state(conn, before, state, now)
    return len(pending)


def _answer(
    conn: sqlite3.Connection,
    state: State,
    request_id: int,
    req: Request,
    now: datetime,
    tz: tzinfo,
    *,
    live: bool,
    settle: bool,
) -> tuple[State, list[Effect]]:
    """Apply one request and answer it, inside the caller's transaction. With `settle`, an
    accepted request is followed by a tick of the rules, so the next request is read against a
    settled state; its effects are returned. A request the rules fail on is refused and changes
    nothing, so one bad request cannot hold up the others for ever."""
    effects: list[Effect] = []
    try:
        after, refusal = rules.request(state, req, now, tz, live=live)
        if refusal is None and settle:
            after, effects = rules.tick(after, now, tz)
    except Exception:
        _log.exception("request %s (%s) could not be carried out", request_id, req.kind)
        after, refusal, effects = state, REQUEST_FAILED, []
    if refusal is None and req.kind == "load_jobs":
        loaded = jobsfile.from_dict(req.args["file"])  # the rules accepted it, so it reads
        store.replace_shared(conn, dict(loaded.shared))
    store.finish_request(conn, request_id, refusal, now)
    _log.info("request %s (%s): %s", request_id, req.kind, refusal or "done")
    return after, effects


@dataclass(frozen=True)
class _CheckGoing:
    child: proc.Child
    started_at: datetime


class Scheduler:
    def __init__(
        self,
        home: Path,
        clock: Clock,
        *,
        tz: tzinfo | None = None,
        spawn: _Spawn = proc.spawn_detached,
    ) -> None:
        self.home = home
        self.clock = clock
        self.tz = tz or local_zone()
        self.spawn = spawn
        self.conn: sqlite3.Connection = db.connect(home)
        self.log = logs.setup(home, "scheduler")
        self.awake_since = clock.now()  # set again at the first tick
        self._last_tick: datetime | None = None
        self._last_beat: datetime | None = None
        self._last_selfcheck: datetime | None = None
        self._checks: dict[int, _CheckGoing] = {}  # by run id

    def tick(self) -> None:
        """One pass. Each step that fails is logged with its traceback, and the rest go on."""
        now = self.clock.now()
        if self._last_tick is None or abs(now - self._last_tick) > AWAKE_GAP:
            self.awake_since = now
        self._last_tick = now
        effects: list[Effect] = []
        with self._step("decide what to do"):
            effects = self._decide(now)
        for effect in effects:
            with self._step(f"carry out {effect}"):
                self._carry_out(effect, now)
        for run_id in list(self._checks):
            with self._step(f"look at the check of run {run_id}"):
                self._settle_check(run_id, now)
        with self._step("send the alerts"):
            # Outside any transaction: a rollback would make an alert that was sent look unsent.
            alerts.send_pending(self.conn, now)
        with self._step("write the heartbeat"):
            if _due(now, self._last_beat, timedelta(seconds=BEAT_EVERY_S)):
                store.beat(self.conn, "scheduler", os.getpid(), now)
                self._last_beat = now
        with self._step("check itself"):
            if _due(now, self._last_selfcheck, SELFCHECK_EVERY):
                self._selfcheck(now)
                self._last_selfcheck = now

    @contextmanager
    def _step(self, what: str) -> Iterator[None]:
        try:
            yield
        except Exception:
            self.log.exception("could not %s", what)

    # ------------------------------------------------------------ the rules and the requests

    def _decide(self, now: datetime) -> list[Effect]:
        """In one transaction: the rules, then each pending request, oldest first, each read
        against the state the rules settled after the one before. Returns the effects, every
        run id a real one."""
        with db.transaction(self.conn):
            before = store.load_state(self.conn, self.awake_since)
            state, effects = rules.tick(before, now, self.tz)
            for request_id, req in store.pending_requests(self.conn):
                state, made = _answer(
                    self.conn, state, request_id, req, now, self.tz, live=True, settle=True
                )
                effects += made
            ids = store.save_state(self.conn, before, state, now)
        return [replace(effect, run_id=ids.get(effect.run_id, effect.run_id)) for effect in effects]

    def _carry_out(self, effect: Effect, now: datetime) -> None:
        if isinstance(effect, StartTry):
            self._start_runner(effect.run_id, now)
        elif isinstance(effect, AskCheck):
            self._ask_check(effect.run_id, now)
        else:
            self._record_alert(effect, now)

    # ------------------------------------------------------------ runners

    def _start_runner(self, run_id: int, now: datetime) -> None:
        """Start the runner of the run's try. One that cannot be started fails the run; the
        rules send the failure alert and handle the jobs after it at the next tick."""
        args = [sys.executable, "-m", "cats_eye", "--home", str(self.home), "run", str(run_id)]
        try:
            spawned = self.spawn(args, paths.logs_dir(self.home) / "runner.out")
        except Exception as error:
            self.log.error("run %s: its runner could not be started: %s", run_id, error)
            self._fail_unstarted(run_id, str(error) or type(error).__name__, now)
            return
        self.log.info("run %s: started its runner (process %s)", run_id, spawned.pid)
        if not spawned.left_parent_group:
            self.log.warning("run %s: its runner could not leave the scheduler's group", run_id)

    def _fail_unstarted(self, run_id: int, why: str, now: datetime) -> None:
        with db.transaction(self.conn):
            run = store.get_run(self.conn, run_id)
            if run is None:
                return
            failed = replace(
                run,
                state=RunState.FAILED,
                ended_at=now,
                holds=(),
                reason=f"its runner could not be started: {why}",
            )
            store.save_run(self.conn, failed, only_if_try=run.tries_used)

    # ------------------------------------------------------------ checks

    def _ask_check(self, run_id: int, now: datetime) -> None:
        """Start the run's check, unless its last one is still going. A last one that ended is
        read first, so its answer is not lost."""
        if run_id in self._checks and not self._settle_check(run_id, now):
            return
        run = store.get_run(self.conn, run_id)
        if run is None or run.state is not RunState.WAITING_CHECK:
            return
        job = store.get_job(self.conn, run.job_key)
        if job is None or job.waits_for is None:
            self.log.warning("run %s: there is no check to ask", run_id)
            return
        folder = paths.output_dir(self.home, run_id)
        folder.mkdir(parents=True, exist_ok=True)
        try:
            child = proc.Child.start(
                job.waits_for.command,
                cwd=job.folder,
                env={**os.environ, **job.env},
                output=folder / "check.log",
            )
        except proc.CannotStart as problem:
            self.log.warning(
                "run %s: its check could not be started, so not yet: %s", run_id, problem
            )
            return
        self._checks[run_id] = _CheckGoing(child, now)

    def _settle_check(self, run_id: int, now: datetime) -> bool:
        """Act on the run's check in progress; True when it is over and forgotten.

        Ended with code 0: its run waits its turn. Ended with another code: not yet. Still going
        while its run no longer waits for it, or for longer than CHECK_LIMIT_S (or the clock went
        back past its start): ended, and not yet."""
        going = self._checks[run_id]
        code = going.child.poll()
        if code is not None:
            if code == 0:
                with db.transaction(self.conn):
                    before = store.load_state(self.conn, self.awake_since)
                    after = rules.check_result(before, run_id, True, now)
                    store.save_state(self.conn, before, after, now)
            self.log.info("run %s: its check ended with code %s", run_id, code)
            del self._checks[run_id]
            return True
        run = store.get_run(self.conn, run_id)
        age = now - going.started_at
        if run is None or run.state is not RunState.WAITING_CHECK:
            why = "its run no longer waits for it"
        elif age > timedelta(seconds=CHECK_LIMIT_S) or age < timedelta(0):
            why = f"it took longer than {CHECK_LIMIT_S} seconds, so not yet"
        else:
            return False
        going.child.kill_tree()
        del self._checks[run_id]
        self.log.info("run %s: its check was ended: %s", run_id, why)
        return True

    # ------------------------------------------------------------ alerts

    def _record_alert(self, effect: Alert, now: datetime) -> None:
        run = store.get_run(self.conn, effect.run_id)
        job = store.get_job(self.conn, effect.job_key)
        if run is None or job is None:
            self.log.error("no run %s of job %s to alert about", effect.run_id, effect.job_key)
            return
        subject, body = alerts.compose(
            effect.kind,
            job,
            run,
            store.tries(self.conn, run.id),
            self.tz,
            not_run_after=effect.not_run_after,
            when=now if effect.kind in ("rerun", "late") else None,  # those runs have not ended
        )
        alerts.record(self.conn, effect.kind, run.id, job.key, subject, body, now)

    # ------------------------------------------------------------ the self-check

    def _selfcheck(self, now: datetime) -> None:
        store.set_setting(self.conn, "selfcheck.at", to_text(now))
        store.set_setting(self.conn, "selfcheck.password_store", self._password_store_state())
        key = getattr(self.tz, "key", None) or str(self.tz)
        store.set_setting(self.conn, "selfcheck.time_zone", key)

    def _password_store_state(self) -> str:
        expected = store.get_setting(self.conn, "probe.sha256")
        if expected is None:
            return "no probe yet"
        try:
            value = secrets.get("probe")
        except secrets.Unavailable:
            return "unavailable"
        if value is None or hashlib.sha256(value.encode()).hexdigest() != expected:
            return "cannot read the probe"
        return "ok"

    def close(self) -> None:
        """End every check still going, and close the database."""
        for going in self._checks.values():
            going.child.kill_tree()
        self._checks.clear()
        self.conn.close()


def run(
    home: Path,
    clock: Clock,
    *,
    sleep: Callable[[float], None] = time.sleep,
    max_ticks: int | None = None,
) -> int:
    """Run the scheduler until SIGINT or SIGTERM (or max_ticks, for tests). 3: already running;
    4: the PC's time zone could not be read."""
    home.mkdir(parents=True, exist_ok=True)
    try:
        tz = local_zone()
    except Exception:  # tzlocal raises several kinds of error
        print(NO_ZONE)
        return 4
    lock = proc.Lock.acquire(paths.lock_file(home))
    if lock is None:
        print("The scheduler is already running.")
        return 3
    stopping = False

    def stop(signum: int, frame: FrameType | None) -> None:
        nonlocal stopping
        stopping = True

    previous: dict[int, object] = {}
    scheduler: Scheduler | None = None
    try:
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGINT, signal.SIGTERM):
                previous[sig] = signal.signal(sig, stop)
        scheduler = Scheduler(home, clock, tz=tz)
        ticks = 0
        while not stopping and (max_ticks is None or ticks < max_ticks):
            scheduler.tick()
            ticks += 1
            if not stopping and (max_ticks is None or ticks < max_ticks):
                sleep(1)
        return 0
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)  # type: ignore[arg-type]
        if scheduler is not None:
            scheduler.close()
        lock.release()
