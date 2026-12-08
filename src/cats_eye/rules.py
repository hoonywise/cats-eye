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

NOT_RUNNING = "cats-eye was not running"
SKIPPED_BY_OWNER = "skipped by the owner"
STILL_BUSY = "its earlier run had not finished"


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
        moved = {c.slot for c in moves if c.slot is not None}
        slot = _first_open_slot(job, after, taken | moved, tz)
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
    return min(found, default=None)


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


# ---------------------------------------------------------------- phase 7: turns


def _turns(state: State, now: datetime, tz: tzinfo) -> tuple[State, list[Effect]]:
    """Runs waiting their turn start, in order of due time then job name. Nothing is shared yet."""
    waiting = sorted(
        (r for r in state.runs if r.state is RunState.WAITING_TURN),
        key=lambda r: (r.due_at, _job_name(state, r.job_key)),
    )
    if not waiting:
        return state, []
    started = {r.id: _start(r, now) for r in waiting}
    runs = tuple(started.get(r.id, r) for r in state.runs)
    return replace(state, runs=runs), [StartTry(r.id) for r in waiting]


def _start(run: Run, now: datetime) -> Run:
    return replace(
        run,
        state=RunState.RUNNING,
        started_at=run.started_at if run.started_at is not None else now,
        tries_used=run.tries_used + 1,
        beat_at=now,
    )


_PHASES: tuple[Phase, ...] = (_due_runs, _turns)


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
    """The run after its running try ended."""
    if exit_code == 0 and not timed_out and not stopped:
        return replace(run, state=RunState.SUCCEEDED, ended_at=now)
    raise NotImplementedError("only a try that exits with code 0 can end yet")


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
            slot = _first_open_slot(job, now, _taken_slots(state.runs, job.key), tz)
            if slot is None:
                return state, "it has no run coming up"
        expires = slot + timedelta(days=1)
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


_REQUESTS: dict[str, Handler] = {"skip": _skip, "move": _move}


# ---------------------------------------------------------------- small helpers


def _next_id(items: Iterable[Run] | Iterable[Change]) -> int:
    """New ids count down from below the lowest id already there, starting at -1."""
    return min(min((item.id for item in items), default=0), 0) - 1


def _counts(job: Job, moment: datetime) -> bool:
    """A time counts only when it is later than the moment the job was turned on."""
    return job.on_since is None or moment > job.on_since


def _job_name(state: State, job_key: str) -> str:
    """The job's name; a removed job's run still sorts, by its key."""
    job = state.jobs.get(job_key)
    return job.name if job is not None else job_key


def _taken_slots(runs: Iterable[Run], job_key: str) -> set[datetime]:
    return {r.slot for r in runs if r.job_key == job_key and r.slot is not None}


def _unused(changes: Iterable[Change], job_key: str, kind: str) -> list[Change]:
    return [c for c in changes if c.job_key == job_key and c.kind == kind and not c.used]


def _runs_to_come_today(
    state: State, job: Job, now: datetime, end: datetime, tz: tzinfo
) -> dict[datetime, datetime]:
    """The job's runs still to come today: each slot, with the moment its run would start.

    These are its rule times later than now that have no run, and the slots of its unused moves
    whose new time is later than now (their rule time may have passed).
    """
    taken = _taken_slots(state.runs, job.key)
    moved = {
        c.slot: c.new_due_at
        for c in _unused(state.changes, job.key, "move")
        if c.slot is not None and c.new_due_at is not None and c.slot not in taken
    }
    to_come = {
        slot: slot for slot in times.slots(job, now, end, tz) if slot < end and slot not in taken
    }
    to_come.update((slot, due) for slot, due in moved.items() if due > now)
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
