"""The scheduler: one process, one lock, and a loop whose tick carries out requests and runs the
rules (saved together with its heartbeat), starts runners and checks, records alerts, checks
itself, watches the keep-alive and the clock, and cleans up once a day. A thread of its own sends
the alerts, so a slow mail server holds up no tick. After it was down, it tells what it missed."""

import hashlib
import json
import logging
import os
import signal
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, tzinfo
from pathlib import Path
from types import FrameType

from cats_eye import (
    alerts,
    db,
    jobsfile,
    logs,
    paths,
    proc,
    rules,
    secrets,
    sql_launch,
    store,
    stored_secrets,
    times,
)
from cats_eye.clock import Clock, from_text, local_zone, show, to_text
from cats_eye.model import (
    ACTIVE,
    Alert,
    AskCheck,
    Effect,
    Job,
    Request,
    Run,
    RunState,
    StartTry,
    State,
)

STALE_AFTER_S = 60
BEAT_EVERY_S = 5
SELFCHECK_EVERY = timedelta(hours=1)
CHECK_LIMIT_S = 60  # a check still going after this long is ended, and counts as "not yet"
# The longest a tick waits for a check's stored secrets; one not found by then is not given.
CHECK_LOOKUP_S = 10
PROBLEM = "scheduler.problem"  # the setting that says the scheduler cannot decide; else unset
ERROR_ALERTED_AT = "scheduler.alerted_at"  # the moment of the last scheduler_error alert
ERROR_ALERT_EVERY = timedelta(hours=1)  # a scheduler_error alert at most this often
# Set while the problem's alert waits for ERROR_ALERT_EVERY to pass since the last one.
ERROR_ALERT_HELD = "scheduler.alert_held"
DOWN_AFTER_S = 300  # a gap between heartbeats this long is told even when nothing was missed
# The same after a restart the owner asked for: they were told the keep-alive brings it back
# within 5 minutes, so only a gap this long, the keep-alive not doing its part, is told.
RESTART_DOWN_AFTER_S = 900
LATE_AFTER_S = 60  # a run made this long after its due time is starting late
KEEPALIVE_QUIET = timedelta(minutes=20)  # without a heartbeat this long it has stopped (spec 7)
# `restart` is refused when the keep-alive last checked in this long ago: two keep-alive passes
# missed, so it may be stopped, and nothing would start the scheduler again.
KEEPALIVE_MISSED = timedelta(minutes=10)
KEEPALIVE_PROBLEM = "keepalive.problem"  # set while the keep-alive has stopped checking in
# Set once the clock is found more than CLOCK_BEHIND behind `scheduled_through`, until it reaches
# that moment: no scheduled run starts before then. Further than a time sync's usual correction.
CLOCK_PROBLEM = "clock.problem"
CLOCK_BEHIND = timedelta(minutes=10)
CLEANED_DAY = "cleanup.day"  # the local day of the last clean-up
# Two of the scheduler's own moments further apart than TIME_JUMP may mean a wrong clock, which
# would make every run look old: the clean-up then waits CLEANUP_WAIT, so a clock set right
# again within a day deletes nothing. A wait more than CLEANUP_WAIT_AT_MOST ahead of the clock
# (the clock was set back) is brought back to CLEANUP_WAIT.
CLEANUP_NOT_BEFORE = "cleanup.not_before"
TIME_JUMP = timedelta(days=1)
CLEANUP_WAIT = timedelta(hours=24)
CLEANUP_WAIT_AT_MOST = timedelta(days=2)
STOPPED_AT = "scheduler.stopped_at"  # when a scheduler last stopped for a shutdown request
# The gaps still to tell while ticks whose rules fail hold the email back, so a start after this
# one tells them too: a JSON list of [from, to, stopped on purpose]. Unset once told.
DOWNTIME = "scheduler.downtime"
LOCK_WAIT_S = 5  # how long a starting scheduler, or the keeper, waits for a command's lock
LOCK_TRY_EVERY_S = 0.2
# A clock further than this from the start of the last tick means the PC slept or the clock was
# set: runners get time to check in again before any is judged gone. Downtime is told from the
# end of the last tick, so a tick that is slow is not told as downtime unless a run was missed
# meanwhile (`Scheduler._decide`).
AWAKE_GAP = timedelta(seconds=10)
MAIL_EVERY_S = 5  # the mail thread looks for alerts to send this often, besides each tick's wake
MAIL_STOP_WAIT_S = 3  # stopping waits this long for the mail thread's last pass and end
REQUEST_FAILED = "cats-eye ran into an error while carrying it out; the scheduler log has details"
NO_ZONE = (
    "The PC's time zone could not be read, so nothing can be scheduled. "
    "Run: python -m cats_eye doctor"
)

_Spawn = Callable[[Sequence[str], Path], proc.Spawned]
_log = logging.getLogger("cats_eye.scheduler")  # the logger logs.setup(home, "scheduler") gives


def keepalive_is_missed(beat_at: datetime, now: datetime) -> bool:
    """True when the keep-alive's last heartbeat is KEEPALIVE_MISSED or more from now, before or
    after. `restart` is refused then, and doctor warns."""
    return abs(now - beat_at) >= KEEPALIVE_MISSED


def keepalive_works(conn: sqlite3.Connection, now: datetime) -> bool:
    """The keep-alive checked in within KEEPALIVE_MISSED (two passes; not dated ahead) and the
    scheduler has not found it silent, so something will start the scheduler and the dashboard
    again."""
    beat = store.heartbeat(conn, "keeper")
    return (
        beat is not None
        and not keepalive_is_missed(beat.beat_at, now)
        and store.get_setting(conn, KEEPALIVE_PROBLEM) is None
    )


def keepalive_is_quiet(beat_at: datetime, now: datetime) -> bool:
    """True when the keep-alive's last heartbeat is KEEPALIVE_QUIET or more from now, before or
    after: one dated ahead was written before the clock was set back, so it says nothing about
    now. The limit of the scheduler's alert and of doctor's failure."""
    return abs(now - beat_at) >= KEEPALIVE_QUIET


def heartbeat_is_fresh(beat_at: datetime, now: datetime) -> bool:
    """True when a scheduler heartbeat says it is running: less than STALE_AFTER_S seconds from
    now, before or after. One further ahead was written before the clock was set back, so it
    says nothing about now."""
    return abs(now - beat_at) < timedelta(seconds=STALE_AFTER_S)


def _safe_why(error: Exception) -> str:
    """Why something could not be started, in words safe to keep: an operating system error's
    own description with its kind, else only its kind, since an error's text could hold a
    secret."""
    if isinstance(error, OSError) and error.strerror:
        return f"{error.strerror} ({type(error).__name__})"
    return type(error).__name__


def _due(now: datetime, last: datetime | None, every: timedelta) -> bool:
    """True the first time, once `every` has passed, or when the clock stepped back."""
    return last is None or now < last or now - last >= every


@dataclass(frozen=True)
class _Gap:
    """A time the scheduler was not running, still to tell: from when it was last alive to when
    it was back, and whether it had stopped on purpose (`restart`)."""

    down_from: datetime
    back_at: datetime
    on_purpose: bool

    def is_long(self) -> bool:
        """Told even with nothing missed: DOWN_AFTER_S or more, RESTART_DOWN_AFTER_S after a
        restart the owner asked for."""
        limit = RESTART_DOWN_AFTER_S if self.on_purpose else DOWN_AFTER_S
        return self.back_at - self.down_from >= timedelta(seconds=limit)


def _gaps_text(gaps: Sequence[_Gap]) -> str:
    """The `scheduler.downtime` setting that keeps these gaps."""
    return json.dumps([[to_text(g.down_from), to_text(g.back_at), g.on_purpose] for g in gaps])


def _gaps_from(text: str | None) -> list[_Gap]:
    """The gaps a `scheduler.downtime` setting keeps; none when it is unset."""
    if text is None:
        return []
    return [_Gap(from_text(a), from_text(b), bool(on)) for a, b, on in json.loads(text)]


def _turns_taken(state: State, effects: Sequence[Effect]) -> dict[int, Job]:
    """Each run these effects start a try of, with the job it took its turn with: its job in
    `state`, the state the rules gave the turns in, whose shares it holds. A request read later
    in the same tick may save that job again: the run still runs the job it took its turn with
    (`store.keep_job_at_turn`)."""
    starting = {effect.run_id for effect in effects if isinstance(effect, StartTry)}
    return {run.id: state.jobs[run.job_key] for run in state.runs if run.id in starting}


def handle_requests(conn: sqlite3.Connection, now: datetime, tz: tzinfo, *, live: bool) -> int:
    """Carry out and answer each pending request, oldest first, and save the state, in one
    transaction, without the rest of a tick: for the command line when no scheduler is running.
    How many requests it answered."""
    with db.transaction(conn):
        before = store.load_state(conn, now)
        state = before
        pending = store.pending_requests(conn)
        for request_id, req in pending:
            state, _ = _answer(conn, state, request_id, req, now, tz, live=live)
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
) -> tuple[State, bool]:
    """Apply one request and answer it, inside the caller's transaction; the state after it,
    and whether it was accepted. A request the rules fail on is refused and changes nothing, so
    one bad request cannot hold up the others for ever.

    The shared things are not part of the state, so they are saved here: a loaded file's replace
    them, a saved job adds those it names, and `set_shared` replaces them."""
    try:
        after, refusal = rules.request(state, req, now, tz, live=live)
    except Exception:
        _log.exception("request %s (%s) could not be carried out", request_id, req.kind)
        after, refusal = state, REQUEST_FAILED
    if refusal is None and req.kind == "load_jobs":
        loaded = jobsfile.from_dict(req.args["file"])  # the rules accepted it, so it reads
        store.replace_shared(conn, dict(loaded.shared))
    elif refusal is None and req.kind == "save_job":
        store.add_shared(conn, after.jobs[req.job_key or ""].shares)
    elif refusal is None and req.kind == "set_shared":
        store.replace_shared(conn, dict(req.args["things"]))  # the rules accepted them as they are
    store.finish_request(conn, request_id, refusal, now)
    _log.info("request %s (%s): %s", request_id, req.kind, refusal or "done")
    return after, refusal is None


def _settled(
    state: State, now: datetime, tz: tzinfo
) -> tuple[State, list[Effect], Exception | None]:
    """`rules.tick`, guarded: the state it gives and its effects, and no error. If the rules
    raise, it gives the state it was given, no effects, and the error (the scheduler logs it),
    so the tick still reads the requests that could put things right."""
    try:
        after, effects = rules.tick(state, now, tz)
    except Exception as error:
        return state, [], error
    return after, effects, None


class _Mailer:
    """Sends the alerts on a thread of its own, so a slow mail server (each SMTP step may wait
    30 s) holds up no tick: no start or stop waits for it, and the heartbeat stays fresh. It has
    its own connection to the database, since one is not shared between threads, and its own
    `alerts.Outbox`. It is the only sender, so an alert is never sent twice.

    A tick wakes it; it also looks every MAIL_EVERY_S. A pass that fails is logged by the error's
    kind and where it was raised, never its text, which could quote the mail password, and the
    thread goes on. It is a daemon: a process that ends does not wait for a step in progress."""

    def __init__(self, home: Path, clock: Clock, log: logging.Logger) -> None:
        self._home = home
        self._clock = clock
        self._log = log
        self._outbox = alerts.Outbox()  # remembers an alert sent but not yet marked sent
        self._woken = threading.Event()
        self._stopping = threading.Event()
        self._passes = threading.Condition()
        self._begun = 0  # passes begun, and ended: under `_passes`
        self._ended = 0
        self._thread = threading.Thread(target=self._run, name="cats-eye mail", daemon=True)
        self._thread.start()

    def wake(self) -> None:
        self._woken.set()

    def wait(self, within_s: float) -> bool:
        """Wake it, and wait up to `within_s` seconds for a whole pass that began after this
        call; whether one ended in time."""
        with self._passes:
            wanted = self._begun + 1
        self.wake()
        with self._passes:
            return self._passes.wait_for(lambda: self._ended >= wanted, within_s)

    def stop(self, within_s: float) -> None:
        """End the thread after one last pass, so an alert the last tick recorded goes out now;
        the pass and the end together wait up to `within_s` seconds. A pass still in progress
        then is left to finish or die with the process: its alert stays unsent, or sent but not
        marked, and the next start sends it (one sent but not marked may then go out twice)."""
        if self._thread.is_alive() and not self._stopping.is_set():
            began = time.monotonic()
            self.wait(within_s)
            within_s = max(0.0, within_s - (time.monotonic() - began))
        self._stopping.set()
        self._woken.set()
        self._thread.join(within_s)

    def _run(self) -> None:
        conn: sqlite3.Connection | None = None
        try:
            while True:
                self._woken.wait(MAIL_EVERY_S)
                self._woken.clear()
                if self._stopping.is_set():
                    return
                with self._passes:
                    self._begun += 1
                try:
                    if conn is None:
                        conn = db.connect(self._home)
                    self._outbox.send_pending(conn, self._clock.now(), clock=self._clock)
                except Exception as error:
                    self._log.error(
                        "could not send the alerts (%s)\n%s",
                        type(error).__name__,
                        logs.where(error),
                    )
                with self._passes:
                    self._ended += 1
                    self._passes.notify_all()
        finally:
            if conn is not None:
                conn.close()


@dataclass(frozen=True)
class _CheckGoing:
    """A check in progress: the tick that asked it, and when it started, once its stored secrets
    were looked up. Its CHECK_LIMIT_S counts from the start."""

    child: proc.Child
    asked_at: datetime
    started_at: datetime


PROBE_REPLACING = "probe.replacing"
PROBE_REPLACING_STALE = timedelta(minutes=5)  # a mark `doctor` left when it died is ignored


def _replacing(conn: sqlite3.Connection, now: datetime) -> bool:
    """Whether `doctor` is replacing the probe right now: its mark is less than
    PROBE_REPLACING_STALE from now, before or after. One further ahead was left before the clock
    was set back, so it says nothing about now."""
    marked = store.get_setting(conn, PROBE_REPLACING)
    return marked is not None and abs(now - from_text(marked)) < PROBE_REPLACING_STALE


class Scheduler:
    def __init__(
        self,
        home: Path,
        clock: Clock,
        *,
        tz: tzinfo | None = None,
        spawn: _Spawn = proc.spawn_detached,
        lock_taken_at: datetime | None = None,
    ) -> None:
        """`lock_taken_at` is when the process took the scheduler lock (its own clock); without
        it, now. A shutdown request made before it is for an earlier scheduler."""
        taken_at = clock.now() if lock_taken_at is None else lock_taken_at
        self.started_at = taken_at  # the heartbeat names this process by its pid and this
        self.home = home
        self.clock = clock
        self.tz = tz or local_zone()
        self.spawn = spawn
        self.conn: sqlite3.Connection = db.connect(home)
        self.log = logs.setup(home, "scheduler")
        self.awake_since = clock.now()  # set again at the first tick
        self._last_tick_began: datetime | None = None
        self._last_tick_ended: datetime | None = None
        self._last_beat: datetime | None = None
        self._last_selfcheck: datetime | None = None
        self._checks: dict[int, _CheckGoing] = {}  # by run id
        self._problem_logged_at: datetime | None = None  # while the scheduler cannot decide
        # The downtime to tell (`_record_downtime`): `_gaps`, in order. First those an earlier
        # scheduler kept in `scheduler.downtime`, not yet told; `_gaps_saved` says whether that
        # setting keeps them all. Then this start's own: from `_last_alive`, when the scheduler
        # before this one was last alive, read before this one beats (its last heartbeat or,
        # when it stopped for a restart and removed it, the moment it stopped; None the first
        # time cats-eye ever runs), to this process's first tick. A gap this process lives
        # through is added too. Told at the first saved tick whose rules did not fail; the runs
        # made missed or late by ticks before it wait in `_down_missed` and `_down_late`.
        beat = store.heartbeat(self.conn, "scheduler")
        text = store.get_setting(self.conn, STOPPED_AT)
        stopped = None if text is None else from_text(text)
        alive = [m for m in (None if beat is None else beat.beat_at, stopped) if m is not None]
        self._last_alive = max(alive, default=None)
        # It stopped on purpose (`restart`) when the moment it stopped is the latest one.
        self._stopped_on_purpose = stopped is not None and stopped == self._last_alive
        try:
            self._gaps = _gaps_from(store.get_setting(self.conn, DOWNTIME))
        except (ValueError, TypeError, RecursionError) as error:
            # It must not stop the scheduler from starting, nor must a value nested too deep for
            # the JSON reader (RecursionError). Its text is not logged. The tick that tells the
            # downtime clears it; one whose rules fail writes it again.
            self.log.warning(
                "%s could not be read (%s): the downtime it kept is not told",
                DOWNTIME,
                type(error).__name__,
            )
            self._gaps = []
        self._gaps_saved = True
        self._down_missed: list[tuple[Job, Run]] = []
        self._down_late: list[tuple[Job, Run]] = []
        self._cleaned_day: str | None = None  # the local day this process last cleaned up for
        self._cleanup_hold: datetime | None = None  # the clean-up's wait, also here (_note_jump)
        self._hold_saved = False  # whether that wait is saved in `cleanup.not_before`
        self.shutdown_asked = False  # a tick accepted a shutdown request: the loop ends
        # A shutdown request made before this process took its lock is for the scheduler that was
        # running then: one left waiting (its command was ended mid-wait) must not stop this one.
        # One made after it (a `restart` sent just after the keep-alive started this scheduler)
        # is carried out by the first tick.
        for request_id in store.cancel_shutdowns_before(self.conn, taken_at):
            self.log.info(
                "request %s (shutdown) was for an earlier scheduler: cancelled", request_id
            )
        self._mailer = _Mailer(home, clock, self.log)

    def tick(self) -> None:
        """One pass. Each step that fails is logged with its traceback, and the rest go on. The
        alerts it records are sent by the mail thread, which it wakes.

        A sleep or a clock change is looked for from the start of the last tick, so one that came
        in the middle of a tick is still seen: runners get their time to check in again, and the
        clean-up waits after a jump. Downtime is told from the end of the last tick, so a tick
        that is slow (a check's stored secrets looked up, a runner slow to start) is not told as
        downtime; but a tick whose rules make runs missed with no downtime to tell them under
        tells the time from the start of the last tick (`_decide`), so the runs missed in a sleep
        that began inside a tick are told. The heartbeat is written as the tick ends too, when
        one is due, but not by a tick that accepted a shutdown: `restart` takes a beat after it
        for a scheduler that is still running (`cli._still_running`)."""
        now = self.clock.now()
        began, ended = self._last_tick_began, self._last_tick_ended
        if began is None or abs(now - began) > AWAKE_GAP:
            self.awake_since = now
        gap = None
        if ended is None:
            if self._last_alive is not None:
                gap = _Gap(self._last_alive, now, self._stopped_on_purpose)
        elif now - ended > AWAKE_GAP:  # forward only: a clock set back arms nothing
            # The PC slept or the clock jumped forward while this process lived (from the end
            # of the last tick): downtime too, told as a stop that was not on purpose.
            gap = _Gap(ended, now, False)
        if gap is not None:
            self._gaps.append(gap)
            self._gaps_saved = False
        with self._step("note a jump in time"):
            self._note_jump(began if began is not None else self._last_alive, now)
        with self._step("save the clean-up's wait"):
            self._save_hold(now)
        self._last_tick_began = now
        for run_id in list(self._checks):
            # Before the rules: a check that passed before its time was up counts by when it
            # ended, even if the rules would see its time is up now (`rules.check_result`).
            with self._step(f"read the check of run {run_id}"):
                self._read_check(run_id, now)
        work: list[StartTry | AskCheck] = []
        failure: Exception | None = None
        try:
            work, failure = self._decide(now, began)
        except Exception as error:  # rolled back: nothing of this tick is carried out
            failure = error
        with self._step("write the heartbeat"):
            # A saved tick beat in its own transaction (`_decide`); this is for one that was rolled
            # back, so a scheduler that cannot decide still shows it is alive. Before any slow step.
            if self._beat_due(now):
                self._beat(now)
        with self._step("note whether the scheduler could decide"):
            self._note_problem(failure, now)
        for effect in work:
            with self._step(f"carry out {effect}"):
                self._carry_out(effect, now)
        for run_id in list(self._checks):
            with self._step(f"look at the check of run {run_id}"):
                self._settle_check(run_id, now)
        with self._step("watch the keep-alive"):
            self._watch_keepalive(now)
        with self._step("watch the clock"):
            self._watch_clock(now)
        with self._step("wake the mail thread"):
            self._mailer.wake()
        with self._step("check itself"):
            if _due(now, self._last_selfcheck, SELFCHECK_EVERY):
                self._last_selfcheck = now  # first: a check that fails waits its hour like the rest
                self._selfcheck(now)
        with self._step("clean up old runs and output"):
            self._clean_up(now)
        ended = self.clock.now()
        with self._step("write the heartbeat as the tick ends"):
            if not self.shutdown_asked and self._beat_due(ended):
                self._beat(ended)
        self._last_tick_ended = ended

    def _beat_due(self, now: datetime) -> bool:
        return _due(now, self._last_beat, timedelta(seconds=BEAT_EVERY_S))

    def _beat(self, now: datetime) -> None:
        """Write the heartbeat outside `_decide`'s transaction, in one transaction with the gaps
        still to tell when they are not saved yet (`_decide` says why)."""
        with db.transaction(self.conn):
            if not self._gaps_saved:
                store.set_setting(self.conn, DOWNTIME, _gaps_text(self._gaps))
            store.beat(self.conn, "scheduler", os.getpid(), now, started_at=self.started_at)
        self._gaps_saved = True
        self._last_beat = now

    def wait_for_mail(self, within_s: float) -> bool:
        """Wait up to `within_s` seconds for the mail thread to have looked at every alert recorded
        so far (a whole pass that began after this call); whether it did. For tests, which tick
        the scheduler by hand."""
        return self._mailer.wait(within_s)

    @contextmanager
    def _step(self, what: str) -> Iterator[None]:
        try:
            yield
        except Exception:
            self.log.exception("could not %s", what)

    # ------------------------------------------------------------ the rules and the requests

    def _decide(
        self, now: datetime, last_began: datetime | None = None
    ) -> tuple[list[StartTry | AskCheck], Exception | None]:
        """In one transaction: the rules, then each pending request, oldest first, each read
        against the state the rules settled after the one before; the state saved, with the job
        each run given its turn took it with (`_turns_taken`), so no runner reads a running run
        without it; and each alert recorded, so an event is never marked handled without its
        alert.

        While a downtime is still to be told, it also looks at the runs this tick made, and tells
        it at a tick whose rules did not fail (`_record_downtime`), clearing `scheduler.downtime`
        with the alert, so no later start tells it again. At a tick whose rules fail, the gaps
        not saved yet are saved in that setting. An accepted shutdown request ends the loop once
        this is saved. A run missed is one cats-eye was not running for: when this tick makes
        one with no downtime to tell, the time from `last_began`, the start of the last tick, to
        now is downtime too (the PC slept, or the clock jumped, inside that tick).

        The scheduler's heartbeat is saved in the same transaction, every BEAT_EVERY_S and always
        at the tick that tells the downtime and clears `stopped_at`. The next start learns when
        this one was last alive from the heartbeat or `stopped_at`, so no commit may leave the
        database with neither, and no slow step (runners, checks) may come between a saved
        tick and its heartbeat. A heartbeat says nothing of the time before it, so it is never
        saved while a gap before it is untold and unsaved (`_beat`): a start after this one
        finds that gap in `scheduler.downtime`.

        Returns the runners and checks to start, every run id a real one, and the first error
        the rules raised, if any (`_settled`)."""
        shutdown = False
        down: tuple[list[tuple[Job, Run]], list[tuple[Job, Run]]] | None = None
        looked = False
        with db.transaction(self.conn):
            before = store.load_state(self.conn, self.awake_since, now=now)
            state, effects, failure = _settled(before, now, self.tz)
            turns = _turns_taken(state, effects)
            for request_id, req in store.pending_requests(self.conn):
                state, accepted = _answer(
                    self.conn, state, request_id, req, now, self.tz, live=True
                )
                if accepted:
                    shutdown = shutdown or req.kind == "shutdown"
                    state, made, failed = _settled(state, now, self.tz)
                    effects += made
                    turns |= _turns_taken(state, made)
                    failure = failure or failed
            ids = store.save_state(self.conn, before, state, now)
            if (
                not self._gaps
                and last_began is not None
                and last_began < now
                and any(run.state is RunState.MISSED for run in state.runs if run.id in ids)
            ):
                # Kept even if this transaction rolls back: `_beat` saves it with the heartbeat.
                self._gaps.append(_Gap(last_began, now, False))
                self._gaps_saved = False
            unsaved = self._unsaved(state, ids)
            for run_id, job in turns.items():
                if run_id not in unsaved:
                    store.keep_job_at_turn(self.conn, ids.get(run_id, run_id), job)
            effects = [
                replace(e, run_id=ids.get(e.run_id, e.run_id))
                for e in effects
                if e.run_id not in unsaved
            ]
            for effect in effects:
                if isinstance(effect, Alert):
                    self._record_alert(effect, now)
            if self._gaps:
                down = self._missed_and_late(state, ids, now)
                looked = failure is None
                if looked:
                    self._record_downtime(
                        self._down_missed + down[0], self._down_late + down[1], now
                    )
                    store.set_setting(self.conn, STOPPED_AT, None)  # used: a later start reads anew
                    store.set_setting(self.conn, DOWNTIME, None)  # told
                elif not self._gaps_saved:
                    store.set_setting(self.conn, DOWNTIME, _gaps_text(self._gaps))
            beats = looked or self._beat_due(now)
            if beats:
                store.beat(self.conn, "scheduler", os.getpid(), now, started_at=self.started_at)
        self._gaps_saved = True
        if beats:
            self._last_beat = now
        # Only once saved: a tick that rolled back made no runs, and is looked at again.
        if looked:
            self._gaps = []
            self._down_missed, self._down_late = [], []
        elif down is not None:  # the rules failed: told with the runs of the tick they recover
            self._down_missed += down[0]
            self._down_late += down[1]
        if shutdown:
            self.shutdown_asked = True
            self.log.info("a restart was asked: the scheduler stops after this tick")
        return [e for e in effects if not isinstance(e, Alert)], failure

    def _unsaved(self, state: State, ids: dict[int, int]) -> set[int]:
        """The temporary ids of the new runs `store.save_state` left unsaved, because their job
        already had a run for that slot, with the runs made after them. Each is logged; nothing
        is carried out or told for it."""
        unsaved = [run for run in state.runs if run.id < 0 and run.id not in ids]
        for run in unsaved:
            if run.slot is not None:
                self.log.warning(
                    "a run of %s for %s was not saved: that time already has a run",
                    run.job_key,
                    to_text(run.slot),
                )
            else:
                self.log.warning(
                    "a run of %s was not saved: the run it follows was not saved", run.job_key
                )
        return {run.id for run in unsaved}

    def _missed_and_late(
        self, after: State, ids: dict[int, int], now: datetime
    ) -> tuple[list[tuple[Job, Run]], list[tuple[Job, Run]]]:
        """The runs this tick made that were missed, and those that start LATE_AFTER_S or more
        after their due time, each with its job. A run skipped as it was made did not start, so
        it is in neither list."""
        made = [replace(run, id=ids[run.id]) for run in after.runs if run.id in ids]
        missed = [run for run in made if run.state is RunState.MISSED]
        late = [
            run
            for run in made
            if run.state in ACTIVE and now - run.due_at >= timedelta(seconds=LATE_AFTER_S)
        ]

        def with_job(runs: list[Run]) -> list[tuple[Job, Run]]:
            # A job removed by a request in this same tick keeps its row, and so its name.
            return [
                (
                    after.jobs.get(run.job_key)
                    or store.get_job(self.conn, run.job_key)
                    or Job(run.job_key, run.job_key, "", ""),
                    run,
                )
                for run in runs
            ]

        return with_job(missed), with_job(late)

    def _record_downtime(
        self, missed: list[tuple[Job, Run]], late: list[tuple[Job, Run]], now: datetime
    ) -> None:
        """Inside the tick's transaction: one alert for the gaps still to tell, naming each that
        is long (`_Gap.is_long`) or has a run missed or starting late told under it
        (`alerts.period_of`). Nothing when no gap is named."""
        periods = [(gap.down_from, gap.back_at) for gap in self._gaps]
        with_runs = {alerts.period_of(periods, run.due_at) for _, run in [*missed, *late]}
        told = [
            periods[index]
            for index, gap in enumerate(self._gaps)
            if gap.is_long() or index in with_runs
        ]
        if not told:
            return
        try:
            subject, body = alerts.compose_downtime(told, missed, late, self.tz)
        except Exception:
            self.log.exception("the downtime alert is sent plainly")
            subject = "cats-eye was not running"
            body = (
                f"cats-eye was not running until {show(told[-1][1], self.tz)}, "
                "but cats-eye could not describe what it missed.\n"
                "Run: python -m cats_eye runs\n"
            )
        alerts.record(self.conn, "was_down", None, None, subject, body, now)

    def _note_problem(self, failure: Exception | None, now: datetime) -> None:
        """Make a scheduler that cannot decide visible: the setting `scheduler.problem`, and one
        alert per episode, not again while the setting is set, and at most one per
        ERROR_ALERT_EVERY, so a fault that comes and goes is not told at every return. An episode
        whose alert that limit held back (`scheduler.alert_held`) is told once it has passed, if
        the problem is still there. A tick that decided without a failure clears both settings.
        Its own transaction, since the tick's may have rolled back, and only when something
        changes (only the scheduler writes these settings).

        The log gets the traceback when the problem starts, when its kind of error changes, and
        the first time this process meets it; otherwise one line at most once a minute."""
        noted = store.get_setting(self.conn, PROBLEM)
        if failure is None:
            if noted is not None:
                with db.transaction(self.conn):
                    store.set_setting(self.conn, PROBLEM, None)
                    store.set_setting(self.conn, ERROR_ALERT_HELD, None)
                self.log.info("the scheduler can work out what to start again")
            self._problem_logged_at = None
            return
        kind = type(failure).__name__
        problem = f"the scheduler could not work out what to start ({kind})"
        if noted != problem or self._problem_logged_at is None:
            self.log.error("the scheduler could not work out what to start", exc_info=failure)
            self._problem_logged_at = now
        elif _due(now, self._problem_logged_at, timedelta(minutes=1)):
            self.log.error("the scheduler still cannot work out what to start (%s)", kind)
            self._problem_logged_at = now
        untold = noted is None or store.get_setting(self.conn, ERROR_ALERT_HELD) is not None
        if noted == problem and not untold:
            return
        text = store.get_setting(self.conn, ERROR_ALERTED_AT)
        tell = untold and _due(now, None if text is None else from_text(text), ERROR_ALERT_EVERY)
        if noted == problem and not tell:
            return  # still held back
        with db.transaction(self.conn):
            store.set_setting(self.conn, PROBLEM, problem)
            if tell:
                subject, body = alerts.scheduler_error(now, self.tz)
                alerts.record(self.conn, "scheduler_error", None, None, subject, body, now)
                store.set_setting(self.conn, ERROR_ALERTED_AT, to_text(now))
                store.set_setting(self.conn, ERROR_ALERT_HELD, None)
            elif untold:
                store.set_setting(self.conn, ERROR_ALERT_HELD, to_text(now))

    def _carry_out(self, effect: StartTry | AskCheck, now: datetime) -> None:
        if isinstance(effect, StartTry):
            self._start_runner(effect.run_id, now)
        else:
            self._ask_check(effect.run_id, now)

    # ------------------------------------------------------------ runners

    def _start_runner(self, run_id: int, now: datetime) -> None:
        """Start the runner of the run's try. One that cannot be started ends the try as a
        command that could not start (`_fail_unstarted`); the rules handle the rest at the next
        tick."""
        args = [sys.executable, "-m", "cats_eye", "--home", str(self.home), "run", str(run_id)]
        try:
            spawned = self.spawn(args, paths.logs_dir(self.home) / "runner.out")
        except Exception as error:
            why = _safe_why(error)
            self.log.error("run %s: its runner could not be started: %s", run_id, why)
            self._fail_unstarted(run_id, why, now)
            return
        self.log.info("run %s: started its runner (process %s)", run_id, spawned.pid)
        if not spawned.left_parent_group:
            self.log.warning("run %s: its runner could not leave the scheduler's group", run_id)

    def _fail_unstarted(self, run_id: int, why: str, now: datetime) -> None:
        """End the try of a run whose runner could not be started as `rules.finish_try` ends a
        command that could not start, so the job's tries apply; a run that fails gets the reason.
        A run asked to stop ends stopped, as its runner would have ended it. Only while the run is
        still on that try. A run whose job cannot be found is failed."""
        reason = f"its runner could not be started: {why}"
        with db.transaction(self.conn):
            run = store.get_run(self.conn, run_id)
            if run is None:
                return
            job = store.get_job(self.conn, run.job_key)
            if job is None:
                ended = replace(run, state=RunState.FAILED, ended_at=now, holds=(), reason=reason)
            else:
                ended = rules.finish_try(run, job, now, exit_code=None, stopped=run.stop_requested)
                if ended.state is RunState.FAILED:
                    ended = replace(ended, reason=reason)
            store.save_run(self.conn, ended, only_if_try=run.tries_used)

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
        check = job.waits_for
        folder = paths.output_dir(self.home, run_id)
        folder.mkdir(parents=True, exist_ok=True)
        output = folder / "check.log"
        # The job's stored secrets, as its command gets them (runner._run), said before each ask,
        # never waited for longer than CHECK_LOOKUP_S: the tick must go on. The check is asked
        # whatever becomes of the record and the lines: the rules have already moved its next ask
        # on by its interval. A query check looks up only its connection's password, and starts
        # the SQL program in the data folder.
        defined = sql_launch.connections_for(self.conn, job, self.log, f"run {run_id}")
        wanted: Mapping[str, str] = job.secrets
        command: str | Sequence[str] = check.command
        cwd = job.folder
        if check.query is not None:
            wanted = sql_launch.wanted(defined.get(check.connection or ""))
            command = sql_launch.args(self.home, "check", str(run_id))
            cwd = str(self.home)
        found, started = stored_secrets.NOTHING, now
        if wanted:
            found = stored_secrets.look_up(
                self.home,
                wanted,
                within_s=CHECK_LOOKUP_S,
                labels=sql_launch.labels(defined.values()),
            )
            keep = sql_launch.wanted_names(job, defined)
            self._say_check_secrets(run_id, job.key, found, now, output, keep)
            started = self.clock.now()  # its CHECK_LIMIT_S counts from here
        add, drop = {**job.env, **found.values}, found.drop
        if check.query is not None:
            add, drop = sql_launch.environment(check.connection or "", job.env, found)
        try:
            child = proc.Child.start(
                command,
                cwd=cwd,
                env=stored_secrets.environment(os.environ, add, drop),
                output=output,
                clock=self.clock.now,  # it counts by when it ended (`_read_check`)
            )
        except proc.CannotStart as problem:
            self.log.warning(
                "run %s: its check could not be started, so not yet: %s", run_id, problem
            )
            return
        self._checks[run_id] = _CheckGoing(child, now, started)

    def _say_check_secrets(
        self,
        run_id: int,
        job_key: str,
        found: stored_secrets.Found,
        now: datetime,
        output: Path,
        wanted: Collection[str],
    ) -> None:
        """Log why some of a check's secrets were not looked up, record where each came from
        (dropping the record of names its job no longer wants: `wanted`), and write their lines
        at the top of its output. A failure of either is logged, by its kind."""
        if found.trouble is not None:
            self.log.warning("run %s: its check's secrets: %s", run_id, found.trouble)
        try:
            store.record_secret_uses(self.conn, job_key, found.given, now, run_id, wanted=wanted)
        except sqlite3.Error as error:
            self.log.warning(
                "run %s: the record of its check's secrets was not written (%s)",
                run_id,
                type(error).__name__,
            )
        try:
            with open(output, "ab") as out:
                out.write(stored_secrets.output_lines(found.given))
        except OSError as error:
            self.log.warning(
                "run %s: the lines about its check's secrets were not written (%s)",
                run_id,
                type(error).__name__,
            )

    def _read_check(self, run_id: int, now: datetime) -> bool:
        """Read the run's check if it has ended, and forget it; True when it had. Ended with code
        0 before its run's time for it was up: its run waits its turn (`rules.check_result`).
        Ended with another code, or too late: not yet."""
        going = self._checks[run_id]
        end = going.child.ended()
        if end is None:
            return False
        code, ended_at = end
        if code == 0:
            with db.transaction(self.conn):
                before = store.load_state(self.conn, self.awake_since, now=now)
                after = rules.check_result(before, run_id, True, ended_at)
                store.save_state(self.conn, before, after, now)
        self.log.info("run %s: its check ended with code %s", run_id, code)
        del self._checks[run_id]
        return True

    def _settle_check(self, run_id: int, now: datetime) -> bool:
        """Act on the run's check in progress; True when it is over and forgotten.

        Ended: read (`_read_check`). Still going while its run no longer waits for it, or for
        longer than CHECK_LIMIT_S since it started (or the clock went back past the tick that
        asked it): ended, and not yet."""
        if self._read_check(run_id, now):
            return True
        going = self._checks[run_id]
        run = store.get_run(self.conn, run_id)
        age = now - going.started_at
        if run is None or run.state is not RunState.WAITING_CHECK:
            why = "its run no longer waits for it"
        elif age > timedelta(seconds=CHECK_LIMIT_S) or now < going.asked_at:
            why = f"it took longer than {CHECK_LIMIT_S} seconds, so not yet"
        else:
            return False
        going.child.kill_tree()
        del self._checks[run_id]
        self.log.info("run %s: its check was ended: %s", run_id, why)
        return True

    # ------------------------------------------------------------ alerts

    def _record_alert(self, effect: Alert, now: datetime) -> None:
        """Compose and record one alert, inside the tick's transaction. If it cannot be composed,
        or its job or run cannot be found, a plain one is recorded instead, so it is not lost."""
        # A database error here is not caught: the tick rolls back, and the alert comes again.
        run = store.get_run(self.conn, effect.run_id)
        job = store.get_job(self.conn, effect.job_key)
        tries = store.tries(self.conn, effect.run_id)
        try:
            if run is None or job is None:
                raise LookupError(f"no run {effect.run_id} of job {effect.job_key}")
            subject, body = alerts.compose(
                effect.kind,
                job,
                run,
                tries,
                self.tz,
                not_run_after=effect.not_run_after,
                when=now if effect.kind in ("rerun", "late") else None,  # those have not ended
            )
        except Exception:
            self.log.exception(
                "the %s alert for run %s is sent plainly", effect.kind, effect.run_id
            )
            name = job.name if job is not None else effect.job_key
            subject, body = alerts.fallback(effect.kind, effect.job_key, name, now, self.tz)
        alerts.record(self.conn, effect.kind, effect.run_id, effect.job_key, subject, body, now)

    # ------------------------------------------------------------ watching the keep-alive

    def _watch_keepalive(self, now: datetime) -> None:
        """The keep-alive is watched too (spec 7): when it has been silent for KEEPALIVE_QUIET
        while this scheduler was awake, the setting `keepalive.problem` and one alert, not again
        until a younger heartbeat clears the setting. Nothing when no keep-alive has ever checked
        in. Silence is counted from the later of its heartbeat and the moment this scheduler woke:
        after the PC sleeps, Task Scheduler gets its chance to run it before it is judged."""
        beat = store.heartbeat(self.conn, "keeper")
        if beat is None:
            return
        noted = store.get_setting(self.conn, KEEPALIVE_PROBLEM)
        if not keepalive_is_quiet(beat.beat_at, now):
            if noted is not None:
                store.set_setting(self.conn, KEEPALIVE_PROBLEM, None)
                self.log.info("the keep-alive is checking in again")
            return
        # A beat dated ahead of now is no check-in at all: count from the wake alone.
        since = self.awake_since if beat.beat_at > now else max(beat.beat_at, self.awake_since)
        if noted is not None or now - since < KEEPALIVE_QUIET:
            return
        with db.transaction(self.conn):
            store.set_setting(
                self.conn, KEEPALIVE_PROBLEM, "the keep-alive has stopped checking in"
            )
            subject, body = alerts.keepalive_quiet(beat.beat_at, self.tz)
            alerts.record(self.conn, "keepalive", None, None, subject, body, now)
        self.log.warning("the keep-alive has not checked in since %s", to_text(beat.beat_at))

    # ------------------------------------------------------------ watching the clock

    def _watch_clock(self, now: datetime) -> None:
        """A clock that reads earlier than `scheduled_through`, because it was ahead and is set
        right again or because it is behind now, starts no scheduled run until it reaches that
        moment. Once the clock is found more than CLOCK_BEHIND behind it: the setting
        `clock.problem`, which names that moment, and one alert, not again while the setting is
        set. The setting stays until the clock has reached that moment, the last minutes
        included, since nothing scheduled starts before then. `scheduled_through` itself is never
        moved back here."""
        through = store.scheduled_through(self.conn)
        noted = store.get_setting(self.conn, CLOCK_PROBLEM)
        if through is None:
            behind = False
        elif noted is None:
            behind = through - now > CLOCK_BEHIND  # not for a time sync's small correction
        else:
            behind = through > now  # once told, until the clock reaches it
        if through is None or not behind:
            if noted is not None:
                store.set_setting(self.conn, CLOCK_PROBLEM, None)
                self.log.info("the clock has passed what was planned: scheduled jobs start again")
            return
        problem = (
            "the PC's clock is behind what cats-eye has already planned: "
            f"no scheduled job will start until {show(through, self.tz)}"
        )
        if noted == problem:
            return
        with db.transaction(self.conn):
            store.set_setting(self.conn, CLOCK_PROBLEM, problem)
            if noted is None:
                subject, body = alerts.clock_behind(through, now, self.tz)
                alerts.record(self.conn, "clock", None, None, subject, body, now)
        self.log.warning(
            "the clock reads %s, behind what was planned up to %s: no scheduled job starts "
            "until then",
            to_text(now),
            to_text(through),
        )

    # ------------------------------------------------------------ clean-up

    def _note_jump(self, before: datetime | None, now: datetime) -> None:
        """More than TIME_JUMP between this tick and the scheduler's moment before it (the last
        tick, or at a start the last moment of the scheduler before): the clean-up waits. A start
        with no moment before it waits too when there is history (`store.has_history`): that
        moment was lost, so the clock cannot be checked. Only the very first start needs no wait.

        The wait is kept in this process, so it holds here even when it cannot be saved; the
        tick's next step saves it (`_save_hold`)."""
        if before is not None and abs(now - before) <= TIME_JUMP:
            return
        self._cleanup_hold = now + CLEANUP_WAIT  # first: it holds even if what follows fails
        self._hold_saved = False
        if before is None and not store.has_history(self.conn):
            self._cleanup_hold = None
            return
        if before is None:
            self.log.warning("the scheduler's last moment is not known: the clean-up waits a day")
        else:
            self.log.warning(
                "the clock moved from %s to %s: the clean-up waits a day",
                to_text(before),
                to_text(now),
            )

    def _save_hold(self, now: datetime) -> None:
        """Save the clean-up's wait held in this process, while it is in force and not saved yet,
        so a save that fails is tried again at each tick: a scheduler started after this one, with
        the clock still wrong, finds a recent heartbeat and so notes no jump itself; only the
        saved wait stops it cleaning up by that clock."""
        if self._cleanup_hold is None or self._hold_saved or now >= self._cleanup_hold:
            return
        store.set_setting(self.conn, CLEANUP_NOT_BEFORE, to_text(self._cleanup_hold))
        self._hold_saved = True

    def _clean_up(self, now: datetime) -> None:
        """Once per local day: at the day's first tick, and at the first tick after a start when
        that day's has not run (store.clean_up). Tried once a day in this process: one that
        fails is logged by the tick, and tried again the next day or at the next start.

        Not before the wait this process noted, nor before `cleanup.not_before` (`_note_jump`):
        while it waits, the day is not marked, so it runs at the first tick after the wait."""
        day = times.local_day(now, self.tz).isoformat()
        if day == self._cleaned_day:
            return
        if self._cleanup_hold is not None:
            if self._cleanup_hold - now > CLEANUP_WAIT_AT_MOST:  # the clock was set back
                self._cleanup_hold = now + CLEANUP_WAIT
            if now < self._cleanup_hold:
                return
        text = store.get_setting(self.conn, CLEANUP_NOT_BEFORE)
        if text is not None:
            not_before = from_text(text)
            if not_before - now > CLEANUP_WAIT_AT_MOST:  # the clock was set back
                not_before = now + CLEANUP_WAIT
                store.set_setting(self.conn, CLEANUP_NOT_BEFORE, to_text(not_before))
            if now < not_before:
                return
        self._cleaned_day = day
        if store.get_setting(self.conn, CLEANED_DAY) == day:
            return
        store.clean_up(self.conn, self.home, now)
        store.set_setting(self.conn, CLEANED_DAY, day)
        self.log.info("cleaned up old runs, output, alerts and requests")

    # ------------------------------------------------------------ the self-check

    def _selfcheck(self, now: datetime) -> None:
        """What `doctor` shows as seen by the scheduler: when it last looked, its time zone, and
        whether it can read the probe `doctor` left in the password store."""
        store.set_setting(self.conn, "selfcheck.at", to_text(now))
        key = getattr(self.tz, "key", None) or str(self.tz)
        store.set_setting(self.conn, "selfcheck.time_zone", key)
        answer = self._password_store_state()
        if answer is not None:  # None: `doctor` was in the middle of replacing the probe
            state, probe = answer
            with db.transaction(self.conn):
                store.set_setting(self.conn, "selfcheck.password_store", state)
                store.set_setting(self.conn, "selfcheck.password_store_probe", probe)
                store.set_setting(self.conn, "selfcheck.password_store_at", to_text(now))

    def _password_store_state(self) -> tuple[str, str] | None:
        """(ok, no probe yet, cannot read the probe, or unavailable (any failure of the store:
        `secrets.Unavailable`), so a store that fails never leaves an earlier "ok" standing;
        and the hash of the probe it looked at). None when `doctor` was replacing the probe.

        `doctor` marks the probe as being replaced, puts the new value in the password store,
        then saves its hash and clears the mark in one write. The password store cannot be
        used inside a database transaction, so the order is what keeps the two together: a
        mismatch counts only when no mark was up and the hash stayed the same around the read."""
        now = self.clock.now()
        expected = store.get_setting(self.conn, "probe.sha256")
        if _replacing(self.conn, now):
            return None
        if expected is None:
            return "no probe yet", ""
        try:
            value = secrets.get("probe")
        except secrets.Unavailable:
            return "unavailable", expected
        if value is not None and hashlib.sha256(value.encode()).hexdigest() == expected:
            return "ok", expected
        if _replacing(self.conn, now) or store.get_setting(self.conn, "probe.sha256") != expected:
            return None
        return "cannot read the probe", expected

    def close(self) -> None:
        """Stop the mail thread after its last pass, waiting for both at most MAIL_STOP_WAIT_S;
        end every check still going; and close the database.

        A scheduler that stops for a shutdown request removes its heartbeat, so the keep-alive's
        next pass sees no scheduler and starts one; it keeps the moment it stopped in
        `scheduler.stopped_at`, so the next one can still tell how long it was down. One ended
        by a signal keeps its heartbeat."""
        self._mailer.stop(MAIL_STOP_WAIT_S)
        for going in self._checks.values():
            # One that ended was collected by the thread watching it (`proc.Child`), so its number
            # may be another process's by now: as when a tick reads it, it is left alone.
            if going.child.ended() is None:
                going.child.kill_tree()
        self._checks.clear()
        if self.shutdown_asked:
            with self._step("remove the heartbeat"), db.transaction(self.conn):
                store.clear_heartbeat(self.conn, "scheduler")
                store.set_setting(self.conn, STOPPED_AT, to_text(self.clock.now()))
        self.conn.close()


def run(
    home: Path,
    clock: Clock,
    *,
    sleep: Callable[[float], None] = time.sleep,
    max_ticks: int | None = None,
) -> int:
    """Run the scheduler until SIGINT or SIGTERM, or until the tick that accepts a shutdown
    request (or max_ticks, for tests). 3: already running; 4: the PC's time zone could not be read.

    A command with no scheduler running holds the lock for a moment while it carries out its
    request, so a lock that is taken is tried again for up to LOCK_WAIT_S before giving up."""
    home.mkdir(parents=True, exist_ok=True)
    try:
        tz = local_zone()
    except Exception:  # tzlocal raises several kinds of error
        print(NO_ZONE)
        return 4
    lock = proc.Lock.acquire_within(paths.lock_file(home), LOCK_WAIT_S, LOCK_TRY_EVERY_S, sleep)
    if lock is None:
        print("The scheduler is already running.")
        return 3
    lock_taken_at = clock.now()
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
        scheduler = Scheduler(home, clock, tz=tz, lock_taken_at=lock_taken_at)
        ticks = 0
        while not stopping and (max_ticks is None or ticks < max_ticks):
            scheduler.tick()
            ticks += 1
            if scheduler.shutdown_asked:
                break
            if not stopping and (max_ticks is None or ticks < max_ticks):
                sleep(1)
        return 0
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)  # type: ignore[arg-type]
        if scheduler is not None:
            scheduler.close()
        lock.release()
