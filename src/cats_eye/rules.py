"""Every schedule rule, as pure functions.

The scheduler and the forecast both call these, so the plan shown to a person is the plan the
scheduler follows. Nothing here reads a clock, a database or a time zone setting: every function
takes what it needs and returns new values.

`tick` runs the phases in the order of "How the rules are called" and repeats them until a full
pass changes nothing. New runs and changes get negative ids; the store gives them real ones.
"""

import itertools
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import replace
from datetime import datetime, time, timedelta, tzinfo
from typing import Any

from cats_eye import times
from cats_eye.model import (
    ACTIVE,
    After,
    Alert,
    AskCheck,
    At,
    Change,
    Effect,
    Every,
    Job,
    Request,
    Run,
    RunState,
    StartTry,
    State,
)

Phase = Callable[[State, datetime, tzinfo], tuple[State, list[Effect]]]
Handler = Callable[[State, Request, datetime, tzinfo, bool], tuple[State, str | None]]

_MAX_PASSES = 100
_LOOK_AHEAD_DAYS = (1, 8)  # the near day first; 8 days is as far as times.next_slot looks
_HHMM = re.compile(r"([01][0-9]|2[0-3]):([0-5][0-9])")
# A running run whose runner has not beaten for this long is interrupted, but only once the
# scheduler itself has been awake this long: after the PC sleeps, runners get time to beat again.
_HEARTBEAT_LIMIT = timedelta(seconds=60)
_WAITING = frozenset({RunState.WAITING_CHECK, RunState.WAITING_TURN, RunState.RETRYING})
_FAILED = frozenset({RunState.FAILED, RunState.TIMED_OUT})

NOT_RUNNING = "cats-eye was not running"
SKIPPED_BY_OWNER = "skipped by the owner"
STILL_BUSY = "its earlier run had not finished"
CHECK_RAN_OUT = "its check did not pass in time"


# ---------------------------------------------------------------- the tick


def tick(state: State, now: datetime, tz: tzinfo) -> tuple[State, list[Effect]]:
    effects: list[Effect] = []
    for _ in range(_MAX_PASSES):
        before = state
        for phase in _PHASES:
            state, made = phase(state, now, tz)
            effects += made
        if state == before:
            break
    else:
        raise RuntimeError(f"the rules did not settle after {_MAX_PASSES} passes at {now}")
    # Only now, with every pass done, are expired changes dropped: a change's slot is never
    # later than its expiry, so `scheduled_through = now` has already gone past it. Dropping one
    # inside the loop would let a later pass see its slot again, with the old scheduled_through.
    changes = tuple(c for c in state.changes if c.expires_at > now)
    state = replace(state, changes=changes, scheduled_through=max(now, state.scheduled_through))
    return state, effects


def next_time(state: State, now: datetime, tz: tzinfo) -> datetime | None:
    """The earliest moment after `now` at which `tick` could do something by itself, or None."""
    after = max(now, state.scheduled_through)
    found: list[datetime] = []
    for job in state.jobs.values():
        if not job.on or not isinstance(job.start, At | Every):
            continue
        taken = _taken_slots(state.runs, job.key)
        moves = _unused(state.changes, job.key, "move")
        slot = _first_open_slot(job, after, taken | _moved_slots(moves), tz)
        if slot is not None:
            found.append(slot)
        found += (
            c.new_due_at
            for c in moves
            if c.new_due_at is not None
            and c.new_due_at > now
            and c.slot not in taken
            and _counts(job, c.new_due_at)
        )
    found += (moment for moment in _run_moments(state) if moment > now)
    return min(found, default=None)


def _run_moments(state: State) -> Iterator[datetime]:
    """The moments at which a phase acts on a run by itself: checks, retries, late starts and
    heartbeats. Some may have passed already."""
    for run in state.runs:
        if run.state is RunState.RUNNING:  # a removed job's run too: its runner can still vanish
            yield _last_beat(run) + _HEARTBEAT_LIMIT
            yield state.awake_since + _HEARTBEAT_LIMIT
    for run, job in _runs_with_jobs(state):
        if run.state is RunState.WAITING_CHECK:
            yield from (m for m in (run.check_next_at, run.check_deadline) if m is not None)
        if run.state is RunState.RETRYING and run.retry_at is not None:
            yield run.retry_at
        if _may_be_late(run):
            yield run.due_at + timedelta(seconds=job.late_start_s)


# ---------------------------------------------------------------- phase 1: stops


def _stops(state: State, now: datetime, tz: tzinfo) -> tuple[State, list[Effect]]:
    """A run waiting for its check, its turn or a retry that has a stop request becomes stopped.

    A running run's stop request is for its runner, which ends the try as stopped. This holds
    for a removed job's run too.
    """
    stopped = {
        run.id: replace(run, state=RunState.STOPPED, ended_at=now)
        for run in state.runs
        if run.stop_requested and run.state in _WAITING
    }
    return _with(state, stopped), []


# ---------------------------------------------------------------- phase 2: interrupted


def _interrupted(state: State, now: datetime, tz: tzinfo) -> tuple[State, list[Effect]]:
    """A running run whose runner has gone quiet. A job set to run again if interrupted waits
    its turn again, once, unless the owner asked to stop the run; any other run is interrupted.
    Either way an alert. A removed job's run is interrupted too, with no alert: there is no job
    to say who wants one."""
    if now - state.awake_since < _HEARTBEAT_LIMIT:
        return state, []
    changed: dict[int, Run] = {}
    effects: list[Effect] = []
    for run in state.runs:
        if run.state is not RunState.RUNNING or now - _last_beat(run) < _HEARTBEAT_LIMIT:
            continue
        job = state.jobs.get(run.job_key)
        if (
            job is not None
            and job.if_interrupted == "run_again"
            and not (run.rerun_after_interrupt or run.stop_requested)
        ):
            changed[run.id] = replace(run, state=RunState.WAITING_TURN, rerun_after_interrupt=True)
        else:
            changed[run.id] = replace(run, state=RunState.INTERRUPTED, ended_at=now)
        effects += _alert("interrupted", run, job)
    return _with(state, changed), effects


# ---------------------------------------------------------------- phase 3: due runs


def _due_runs(state: State, now: datetime, tz: tzinfo) -> tuple[State, list[Effect]]:
    """Times that came due since `scheduled_through`: moves, skips, one run at a time, catch-up."""
    ids = itertools.count(_next_id(state.runs), -1)
    runs = list(state.runs)
    used: set[int] = set()
    for key in sorted(state.jobs):
        job = state.jobs[key]
        if job.on and isinstance(job.start, At | Every):
            made, used_here = _due_for(job, state, now, tz, ids)
            runs += made
            used |= used_here
    changes = tuple(replace(c, used=True) if c.id in used else c for c in state.changes)
    return replace(state, runs=tuple(runs), changes=changes), []


def _due_for(
    job: Job, state: State, now: datetime, tz: tzinfo, ids: Iterator[int]
) -> tuple[list[Run], set[int]]:
    """The new runs of one job, and the ids of the changes they used."""
    taken = _taken_slots(state.runs, job.key)
    moves = {c.slot: c for c in _unused(state.changes, job.key, "move")}
    skips = {c.slot: c for c in _unused(state.changes, job.key, "skip")}

    # (slot, due_at, the move that set due_at)
    due: list[tuple[datetime, datetime, Change | None]] = [
        (slot, slot, None)
        for slot in times.slots(job, state.scheduled_through, now, tz)
        if _counts(job, slot) and slot not in taken and slot not in moves
    ]
    due += (
        (c.slot, c.new_due_at, c)
        for c in moves.values()
        if c.slot is not None
        and c.new_due_at is not None
        and c.slot not in taken
        and c.new_due_at <= now
        and _counts(job, c.new_due_at)
    )
    due.sort(key=lambda d: (d[1], d[0]))

    # Each slot appears once in `due`. The catch-up rule considers the latest one not skipped.
    # Only one run of the pass may reach the jobs after it: that one, or the latest skipped run
    # when every run of the pass is skipped by the owner.
    latest = next((slot for slot, _, _ in reversed(due) if slot not in skips), None)
    reaches_followers = latest if latest is not None or not due else due[-1][0]
    busy = any(r.job_key == job.key and r.state in ACTIVE for r in state.runs)
    used = {move.id for _, _, move in due if move is not None}
    made: list[Run] = []
    for slot, due_at, _ in due:
        fields: dict[str, Any]
        if slot in skips:
            used.add(skips[slot].id)
            done = slot != reaches_followers
            fields = _ended(RunState.SKIPPED, SKIPPED_BY_OWNER, now, followers_done=done)
        elif slot != latest:
            fields = _ended(RunState.MISSED, NOT_RUNNING, now, followers_done=True)
        elif now - due_at > timedelta(seconds=job.if_missed_s):
            fields = _ended(RunState.MISSED, NOT_RUNNING, now)
        elif busy:
            fields = _ended(RunState.SKIPPED, STILL_BUSY, now, followers_done=True)
        elif job.waits_for is not None:
            deadline = now + timedelta(seconds=job.waits_for.up_to_s)
            fields = {
                "state": RunState.WAITING_CHECK,
                "check_next_at": now,
                "check_deadline": deadline,
            }
        else:
            fields = {"state": RunState.WAITING_TURN}
        made.append(
            Run(next(ids), job.key, "schedule", due_at, created_at=now, slot=slot, **fields)
        )
    return made, used


def _ended(state: RunState, reason: str, now: datetime, **more: Any) -> dict[str, Any]:
    """The fields of a run that ends as it is made."""
    return {"state": state, "reason": reason, "ended_at": now, **more}


# ---------------------------------------------------------------- phase 4: the jobs after it


def _after_ended(state: State, now: datetime, tz: tzinfo) -> tuple[State, list[Effect]]:
    """Each ended run not yet handled. So far only a failed or timed-out run: it is handled, with
    its failure alert. Other ended runs are left for the jobs after them."""
    changed: dict[int, Run] = {}
    effects: list[Effect] = []
    for run, job in _runs_with_jobs(state):
        if run.state in _FAILED and not run.followers_done:
            changed[run.id] = replace(run, followers_done=True)
            effects += _alert("failed", run, job)
    return _with(state, changed), effects


# ---------------------------------------------------------------- phase 5: checks


def _checks(state: State, now: datetime, tz: tzinfo) -> tuple[State, list[Effect]]:
    """A run waiting for its check: when the time is up, it waits its turn or is skipped, as the
    check says; otherwise the check is asked whenever it is due."""
    changed: dict[int, Run] = {}
    effects: list[Effect] = []
    for run, job in _runs_with_jobs(state):
        if run.state is not RunState.WAITING_CHECK:
            continue
        check = job.waits_for
        if check is None:  # the job no longer has a check, so nothing holds the run back
            changed[run.id] = replace(run, state=RunState.WAITING_TURN)
        elif run.check_deadline is not None and now >= run.check_deadline:
            if check.then == "skip":
                changed[run.id] = replace(
                    run, state=RunState.SKIPPED, reason=CHECK_RAN_OUT, ended_at=now
                )
                effects += _alert("check", run, job)
            else:
                changed[run.id] = replace(run, state=RunState.WAITING_TURN)
        elif run.check_next_at is None or now >= run.check_next_at:
            changed[run.id] = replace(run, check_next_at=now + timedelta(seconds=check.every_s))
            effects.append(AskCheck(run.id))
    return _with(state, changed), effects


# ---------------------------------------------------------------- phase 6: retries


def _retries(state: State, now: datetime, tz: tzinfo) -> tuple[State, list[Effect]]:
    """A retry whose wait is over waits its turn again."""
    due = {
        run.id: replace(run, state=RunState.WAITING_TURN)
        for run, _ in _runs_with_jobs(state)
        if run.state is RunState.RETRYING and (run.retry_at is None or now >= run.retry_at)
    }
    return _with(state, due), []


# ---------------------------------------------------------------- phase 7: turns


def _turns(state: State, now: datetime, tz: tzinfo) -> tuple[State, list[Effect]]:
    """Runs waiting their turn, in order of due time then job name. A run starts when nothing it
    shares is in use or claimed; a run that cannot start claims what it shares, so a later run
    cannot jump ahead of it for one of its things."""
    in_use = {
        thing
        for run, job in _runs_with_jobs(state)
        if run.state is RunState.RUNNING
        for thing in job.shares
    }
    claimed: set[str] = set()
    started: dict[int, Run] = {}
    waiting = sorted(
        ((run, job) for run, job in _runs_with_jobs(state) if run.state is RunState.WAITING_TURN),
        key=lambda pair: (pair[0].due_at, pair[1].name),
    )
    for run, job in waiting:
        things = set(job.shares)
        if things & (in_use | claimed):
            claimed |= things
        else:
            started[run.id] = _start(run, now)
            in_use |= things
    return _with(state, started), [StartTry(run_id) for run_id in started]


def _start(run: Run, now: datetime) -> Run:
    return replace(
        run,
        state=RunState.RUNNING,
        started_at=run.started_at if run.started_at is not None else now,
        tries_used=run.tries_used + 1,
        beat_at=now,
    )


# ---------------------------------------------------------------- phase 8: late starts


def _late_starts(state: State, now: datetime, tz: tzinfo) -> tuple[State, list[Effect]]:
    """One alert per run still not started when its late-start time passes. It keeps waiting."""
    changed: dict[int, Run] = {}
    effects: list[Effect] = []
    for run, job in _runs_with_jobs(state):
        if _may_be_late(run) and now - run.due_at >= timedelta(seconds=job.late_start_s):
            changed[run.id] = replace(run, late_alerted=True)
            effects += _alert("late", run, job)
    return _with(state, changed), effects


def _may_be_late(run: Run) -> bool:
    """Waiting for its check or its turn, never started, and not yet told about."""
    return (
        run.state in (RunState.WAITING_CHECK, RunState.WAITING_TURN)
        and run.started_at is None
        and not run.late_alerted
    )


_PHASES: tuple[Phase, ...] = (
    _stops,
    _interrupted,
    _due_runs,
    _after_ended,
    _checks,
    _retries,
    _turns,
    _late_starts,
)


# ---------------------------------------------------------------- tries and checks


def finish_try(
    run: Run,
    job: Job,
    now: datetime,
    *,
    exit_code: int | None,
    timed_out: bool = False,
    stopped: bool = False,
) -> Run:
    """The run after its running try ended.

    Stopped wins, then timed out, then exit code 0 (succeeded), then a "not yet" code. Anything
    else is a failure, including a try that could not start at all (no exit code): it tries again
    while tries are left, and is failed after that.
    """
    if stopped:
        ending = RunState.STOPPED
    elif timed_out:
        ending = RunState.TIMED_OUT
    elif exit_code == 0:
        ending = RunState.SUCCEEDED
    elif exit_code in job.not_yet:
        ending = RunState.NOT_YET
    elif run.tries_used <= job.tries:
        retry_at = now + timedelta(seconds=job.retry_wait_s)
        return replace(run, state=RunState.RETRYING, retry_at=retry_at)
    else:
        ending = RunState.FAILED
    return replace(run, state=ending, ended_at=now)


def check_result(state: State, run_id: int, passed: bool, now: datetime) -> State:
    """A passed check sends its run to wait its turn. Anything else changes nothing."""
    if not passed:
        return state
    runs = tuple(
        replace(r, state=RunState.WAITING_TURN)
        if r.id == run_id and r.state is RunState.WAITING_CHECK
        else r
        for r in state.runs
    )
    return replace(state, runs=runs)


# ---------------------------------------------------------------- requests


def request(
    state: State, req: Request, now: datetime, tz: tzinfo, *, live: bool
) -> tuple[State, str | None]:
    """The state after the request, and the reason for a refusal (which changes nothing)."""
    handler = _REQUESTS.get(req.kind)
    if handler is None:
        return state, f'"{req.kind}" is not something cats-eye can do'
    return handler(state, req, now, tz, live)


def _skip(
    state: State, req: Request, now: datetime, tz: tzinfo, live: bool
) -> tuple[State, str | None]:
    job = state.jobs.get(req.job_key or "")
    if job is None:
        return state, _no_such_job(req)
    if job.start is None:
        return state, "it only runs by hand"
    if isinstance(job.start, After):
        slot = None
        expires = _end_of_day(now, tz)
    else:
        # The run that starts next, as `move` picks it; with none left today, a later day's.
        to_come = _runs_to_come_today(state, job, now, _end_of_day(now, tz), tz)
        if to_come:
            slot = _starts_first(to_come)
        else:
            moves = _unused(state.changes, job.key, "move")
            closed = _taken_slots(state.runs, job.key) | _moved_slots(moves)
            slot = _first_open_slot(job, now, closed, tz)
            if slot is None:
                return state, "it has no run coming up"
        # A day after its time, and never before the end of that day: a moved run starts on its
        # slot's day, and that day can be 25 hours long.
        expires = max(slot + timedelta(days=1), _end_of_day(slot, tz))
    if any(c.slot == slot for c in _unused(state.changes, job.key, "skip")):
        return state, "that run is already going to be skipped"
    change = Change(_next_id(state.changes), job.key, "skip", slot, None, expires)
    return replace(state, changes=(*state.changes, change)), None


def _move(
    state: State, req: Request, now: datetime, tz: tzinfo, live: bool
) -> tuple[State, str | None]:
    job = state.jobs.get(req.job_key or "")
    if job is None:
        return state, _no_such_job(req)
    if job.start is None:
        return state, "it only runs by hand"
    if isinstance(job.start, After):
        return state, "it starts after another job, so it has no time of its own"
    to_text = req.args.get("to", "")
    to = _clock_time(to_text)
    if to is None:
        return state, f'"{to_text}" is not a time; use HH:MM'
    from_text = req.args.get("from")
    from_ = None if from_text is None else _clock_time(from_text)
    if from_text is not None and from_ is None:
        return state, f'"{from_text}" is not a time; use HH:MM'

    today = times.local_day(now, tz)
    new_due = times.local_to_utc(today, to, tz)
    if new_due < now:
        return state, "that time has already passed"
    end = _end_of_day(now, tz)
    to_come = _runs_to_come_today(state, job, now, end, tz)
    if from_ is not None:
        slot = times.local_to_utc(today, from_, tz)
        if slot not in to_come:
            return state, f"it has no run at {from_text} left today"
    elif to_come:
        slot = _starts_first(to_come)
    else:
        return state, "it has no run left today"
    # Two runs at one moment would make the catch-up rule call one of them missed.
    if any(due == new_due for other, due in to_come.items() if other != slot):
        return state, "it already has a run at that time"

    earlier = {c.id for c in _unused(state.changes, job.key, "move") if c.slot == slot}
    if earlier:
        changes = tuple(
            replace(c, new_due_at=new_due, expires_at=end) if c.id in earlier else c
            for c in state.changes
        )
    else:
        change = Change(_next_id(state.changes), job.key, "move", slot, new_due, end)
        changes = (*state.changes, change)
    return replace(state, changes=changes), None


def _stop(
    state: State, req: Request, now: datetime, tz: tzinfo, live: bool
) -> tuple[State, str | None]:
    # A removed job's run can still be stopped; only a key with no run in ACTIVE needs its job.
    active = {
        r.id: replace(r, stop_requested=True)
        for r in state.runs
        if r.job_key == req.job_key and r.state in ACTIVE
    }
    if active:
        return _with(state, active), None
    if (req.job_key or "") not in state.jobs:
        return state, _no_such_job(req)
    return state, "it is not running or waiting"


_REQUESTS: dict[str, Handler] = {"skip": _skip, "move": _move, "stop": _stop}


# ---------------------------------------------------------------- small helpers


def _next_id(items: Iterable[Run] | Iterable[Change]) -> int:
    """New ids count down from below the lowest id already there, starting at -1."""
    return min(min((item.id for item in items), default=0), 0) - 1


def _counts(job: Job, moment: datetime) -> bool:
    """A time counts only when it is later than the moment the job was turned on."""
    return job.on_since is None or moment > job.on_since


def _runs_with_jobs(state: State) -> Iterator[tuple[Run, Job]]:
    """Each run whose job still exists, with its job. The phases that need the job leave a removed
    job's runs out: they share nothing, are never late or started, and send no alerts. Stops
    (phase 1) and vanished runners (phase 2) still apply to them."""
    for run in state.runs:
        job = state.jobs.get(run.job_key)
        if job is not None:
            yield run, job


def _with(state: State, changed: dict[int, Run]) -> State:
    """The state with those runs replaced, in place; the same state when there are none."""
    if not changed:
        return state
    return replace(state, runs=tuple(changed.get(r.id, r) for r in state.runs))


def _alert(kind: str, run: Run, job: Job | None) -> list[Effect]:
    """The alert, when the job still exists and emails about that kind of event."""
    return [Alert(kind, run.id, run.job_key)] if job is not None and kind in job.email else []


def _last_beat(run: Run) -> datetime:
    """The runner's last heartbeat; a run with none yet counts from when it started."""
    return run.beat_at or run.started_at or run.created_at


def _taken_slots(runs: Iterable[Run], job_key: str) -> set[datetime]:
    return {r.slot for r in runs if r.job_key == job_key and r.slot is not None}


def _unused(changes: Iterable[Change], job_key: str, kind: str) -> list[Change]:
    return [c for c in changes if c.job_key == job_key and c.kind == kind and not c.used]


def _moved_slots(moves: Iterable[Change]) -> set[datetime]:
    return {c.slot for c in moves if c.slot is not None}


def _runs_to_come_today(
    state: State, job: Job, now: datetime, end: datetime, tz: tzinfo
) -> dict[datetime, datetime]:
    """The job's runs still to come today: each slot, with the moment its run would start.

    These are its rule times later than now that have no run and were not moved, and the slots of
    its unused moves that will still make a run: the new time is later than now (the rule time may
    have passed), or it came due and counts, so the next tick makes the run. A move whose new time
    passed while it could not count (the job was off) never makes a run, so its slot is left out.
    """
    taken = _taken_slots(state.runs, job.key)
    moved = {
        c.slot: c.new_due_at
        for c in _unused(state.changes, job.key, "move")
        if c.slot is not None and c.new_due_at is not None and c.slot not in taken
    }
    to_come = {
        slot: slot
        for slot in times.slots(job, now, end, tz)
        if slot < end and slot not in taken and slot not in moved
    }
    to_come.update(
        (slot, due) for slot, due in moved.items() if due > now or (job.on and _counts(job, due))
    )
    return to_come


def _starts_first(to_come: dict[datetime, datetime]) -> datetime:
    """The slot whose run would start first (ties to the earlier slot)."""
    return min(to_come, key=lambda slot: (to_come[slot], slot))


def _first_open_slot(
    job: Job, after: datetime, closed: set[datetime], tz: tzinfo
) -> datetime | None:
    """The job's first rule time after `after` that counts and is not in `closed`."""
    for days in _LOOK_AHEAD_DAYS:
        for slot in times.slots(job, after, after + timedelta(days=days), tz):
            if slot not in closed and _counts(job, slot):
                return slot
    return None


def _end_of_day(now: datetime, tz: tzinfo) -> datetime:
    return times.day_bounds(times.local_day(now, tz), tz)[1]


def _clock_time(value: object) -> time | None:
    if not isinstance(value, str):
        return None
    match = _HHMM.fullmatch(value)
    return None if match is None else time(int(match[1]), int(match[2]))


def _no_such_job(req: Request) -> str:
    return f'there is no job called "{req.job_key or ""}"'
