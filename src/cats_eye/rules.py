"""Every schedule rule, as pure functions.

The scheduler and the forecast both call these, so the plan shown to a person is the plan the
scheduler follows. Nothing here reads a clock, a database or a time zone setting: every function
takes what it needs and returns new values.

`tick` runs the phases in the order of "How the rules are called" and repeats them until a full
pass changes nothing. New runs and changes get negative ids; the store gives them real ones.
"""

import itertools
import re
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Set
from dataclasses import replace
from datetime import datetime, time, timedelta, tzinfo
from typing import Any

from cats_eye import jobsfile, times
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

# A skip travels one job down a chain per pass, so a tick may need a pass for every job on top
# of these; a state that still changes after that is a real loop.
_MAX_PASSES = 100
_LOOK_AHEAD_DAYS = (1, 8)  # the near day first; 8 days is as far as times.next_slot looks
_HHMM = re.compile(r"([01][0-9]|2[0-3]):([0-5][0-9])")
# A running run whose runner has not beaten for this long is interrupted, but only once the
# scheduler itself has been awake this long: after the PC sleeps, runners get time to beat again.
_HEARTBEAT_LIMIT = timedelta(seconds=60)
WAITING = frozenset({RunState.WAITING_CHECK, RunState.WAITING_TURN, RunState.RETRYING})
FAILED = frozenset({RunState.FAILED, RunState.TIMED_OUT})

NOT_RUNNING = "cats-eye was not running"
SKIPPED_BY_OWNER = "skipped by the owner"
STILL_BUSY = "its earlier run had not finished"
CHECK_RAN_OUT = "its check did not pass in time"
TURNED_OFF = "the job was turned off"
REMOVED = "the job was removed"
NOT_LIVE = "the scheduler is not running"  # a request only a running scheduler can carry out
_NO_RUN_LEFT = "it has no run left today"
_TIME_PASSED = "that time has already passed"
_BEFORE_ON = "the job was not on yet then"  # at or before the moment it was turned on
_TIME_TAKEN = "it already has a run at that time"
NOT_A_TIME = '"{text}" is not a time; use HH:MM'  # a clock time `move` cannot read
NEW_TIME_STEP_MIN = 5  # a run dragged on the page's timeline goes to a whole 5 minutes

# Spec 6.9: a job skipped because of the run before it says, after that job's name, how it ended.
_HOW_IT_ENDED = {
    RunState.FAILED: "failed",
    RunState.TIMED_OUT: "timed out",
    RunState.SKIPPED: "was skipped",
    RunState.MISSED: "was missed",
    RunState.STOPPED: "was stopped",
    RunState.INTERRUPTED: "was interrupted",
}
# "Either way" does not override the owner stopping a run, nor go past a run whose result is
# unknown (spec 6.9).
_ENDS_EVERY_CHAIN = frozenset({RunState.STOPPED, RunState.INTERRUPTED})


# ---------------------------------------------------------------- the tick


class DidNotSettle(RuntimeError):
    """The rules did not settle within `_MAX_PASSES` passes (plus one per job) of one tick."""


def tick(state: State, now: datetime, tz: tzinfo) -> tuple[State, list[Effect]]:
    effects: list[Effect] = []
    max_passes = _MAX_PASSES + len(state.jobs)
    for _ in range(max_passes):
        before = state
        for phase in _PHASES:
            state, made = phase(state, now, tz)
            effects += made
        if state == before:
            break
    else:
        raise DidNotSettle(f"the rules did not settle after {max_passes} passes at {now}")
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
            yield _late_from(run) + timedelta(seconds=job.late_start_s)


# ---------------------------------------------------------------- phase 1: stops


def _stops(state: State, now: datetime, tz: tzinfo) -> tuple[State, list[Effect]]:
    """A run waiting for its check, its turn or a retry that has a stop request becomes stopped.
    Then any other waiting run of a removed job ends (`_end_removed`).

    A running run's stop request is for its runner, which ends the try as stopped. This holds
    for a removed job's run too.
    """
    stopped = {
        run.id: replace(run, state=RunState.STOPPED, ended_at=now)
        for run in state.runs
        if run.stop_requested and run.state in WAITING
    }
    return _end_removed(_with(state, stopped), now), []


def _end_removed(state: State, now: datetime) -> State:
    """A run of a removed job never waits. Trying again, it is failed: a try failed and no other
    will come. Waiting for its check or its turn, it is skipped. Phase 3 then marks it handled,
    with no alert and no followers. This also catches a removed job's run whose try fails with
    tries left after the reload."""
    ended = {
        r.id: replace(
            r,
            state=RunState.FAILED if r.state is RunState.RETRYING else RunState.SKIPPED,
            reason=REMOVED,
            ended_at=now,
        )
        for r in state.runs
        if r.state in WAITING and r.job_key not in state.jobs
    }
    return _with(state, ended)


# ---------------------------------------------------------------- phase 2: interrupted


def _interrupted(state: State, now: datetime, tz: tzinfo) -> tuple[State, list[Effect]]:
    """A running run whose runner has gone quiet. A job set to run again if interrupted waits
    its turn again, once, unless the owner asked to stop the run or it is a run of the
    schedule's whose job is off (spec 6.2); any other run is interrupted.
    Either way it lets go of what it held, and an alert when the job emails about interruptions:
    "rerun" for one put back in line, "interrupted" for one that ends, since an alert is kept
    once per kind and run. A removed job's run is interrupted too, with no alert: there is no job
    to say who wants one."""
    if now - state.awake_since < _HEARTBEAT_LIMIT:
        return state, []
    changed: dict[int, Run] = {}
    # (kind, run, job, the run as it ended): the counts wait until every run of the tick is
    # judged, so a job whose own run was interrupted too is not counted as busy.
    judged: list[tuple[str, Run, Job | None, Run]] = []
    for run in state.runs:
        if run.state is not RunState.RUNNING or abs(now - _last_beat(run)) < _HEARTBEAT_LIMIT:
            continue
        job = state.jobs.get(run.job_key)
        if (
            job is not None
            and job.if_interrupted == "run_again"
            and not (run.rerun_after_interrupt or run.stop_requested)
            and not schedule_off(run, job)
        ):
            changed[run.id] = replace(
                run, state=RunState.WAITING_TURN, rerun_after_interrupt=True, holds=()
            )
            judged.append(("rerun", run, job, changed[run.id]))
        else:
            ended = replace(
                run,
                state=RunState.INTERRUPTED,
                ended_at=now,
                holds=(),
                with_followers=reaches_followers(run, job),
            )
            changed[run.id] = ended
            judged.append(("interrupted", run, job, ended))
    after = _with(state, changed)
    effects: list[Effect] = []
    for kind, run, job, ended in judged:
        if kind == "rerun":
            effects += _alert("rerun", run, job, event="interrupted")
        else:
            count = _not_run(after, ended, RunState.INTERRUPTED, now)
            effects += _alert("interrupted", run, job, count=count)
    return after, effects


# ---------------------------------------------------------------- phase 3: the jobs after it


def _after_ended(state: State, now: datetime, tz: tzinfo) -> tuple[State, list[Effect]]:
    """Each ended run not yet handled, in the order the runs were made.

    A run whose job was removed gets nothing more. Otherwise: the failure alert; then, unless the
    run reaches no one (`reaches_followers`: a Run now without the jobs after it, or a run of the
    schedule's whose job is off) or ended "not yet", a run for each job that starts after it and
    was already on when it ended (spec 6.9; spec 6.2: a job turned on later first runs at its
    next due time), and the watcher's switch-off. A run made here is handled in the next pass,
    so a skip travels down the chain within one tick.

    This phase comes before due runs, so a watcher is off, and its waiting runs ended as `off`
    ends them, before its next time can make a run in the same tick.
    """
    todo = _unhandled(state.runs)
    if not todo:
        return state, []
    runs = {r.id: r for r in state.runs}
    ids = itertools.count(_next_id(state.runs), -1)
    used: set[int] = set()
    switched_off: list[str] = []
    effects: list[Effect] = []
    for run in todo:
        runs[run.id] = replace(run, followers_done=True)
        job = state.jobs.get(run.job_key)
        if job is None:
            continue
        if run.state in FAILED:
            count = _not_run(state, run, run.state, now, runs.values())
            effects += _alert("failed", run, job, count=count)
        if not followers_follow(run) or run.state is RunState.NOT_YET:
            continue
        if (
            run.state is RunState.SUCCEEDED
            and isinstance(job.start, Every)
            and job.start.until_success
        ):
            switched_off.append(job.key)  # a watcher whose wait is over (spec 6.5)
        due_at = run.ended_at or now
        for follower, rule in _followers(state.jobs, job.key, due_at):
            busy = _busy(runs.values(), follower.key)
            if _starts(run.state, rule):
                # The owner's skip covers a start due on the day it was made: it expires then.
                skips = _unused(state.changes, follower.key, "skip")
                skip = [
                    c.id
                    for c in skips
                    if c.slot is None and c.expires_at > due_at and c.id not in used
                ][:1]
                fields, skip_used = _following(follower, due_at, now, busy, bool(skip))
                if skip_used:
                    used.update(skip)
            else:
                # A job still busy passes nothing on: the jobs after it follow its earlier run.
                reason = f"{job.name} {_HOW_IT_ENDED[run.state]}"
                fields = _ended(RunState.SKIPPED, reason, now, followers_done=busy)
            made = Run(
                next(ids),
                follower.key,
                "after",
                due_at,
                created_at=now,
                parent_run_id=run.id,
                **fields,
            )
            runs[made.id] = made
    changes = tuple(replace(c, used=True) if c.id in used else c for c in state.changes)
    state = replace(state, runs=tuple(runs.values()), changes=changes)
    for key in switched_off:
        state = _turn_off(state, key, now)
    return state, effects


def followers_follow(run: Run) -> bool:
    """Whether the jobs that start after the run's job follow this run once it ends: true but for
    a Run now asked for without them, and for a run of the schedule's that ended while its job was
    off (spec 6.2, "Turned off"). A run records that as it ends (`reaches_followers`), so the job
    turned off or on after that, before the run is handled, changes nothing."""
    return run.with_followers


def reaches_followers(run: Run, job: Job | None) -> bool:
    """Whether the jobs that start after the run's job will follow it, were it to end with its job
    as it is: not for a Run now asked for without them (`followers_follow`), and not for a run of
    the schedule's whose job is off (spec 6.2). A run ending records this answer; the forecast and
    the what-if lines ask it of a run still going. `job` is None for a removed job."""
    return followers_follow(run) and not (job is not None and schedule_off(run, job))


def schedule_off(run: Run, job: Job) -> bool:
    """The run is the schedule's, not one the owner asked for by hand, and its job is off: Off
    turns off the schedule, so the run gets no more tries and reaches no one (spec 6.2)."""
    return not job.on and run.origin != "manual"


def _following(
    job: Job, due_at: datetime, now: datetime, busy: bool, skip_waiting: bool
) -> tuple[dict[str, Any], bool]:
    """The fields of a new run of a job that starts after another, and whether it used the
    owner's skip. In this order, as for the run the catch-up rule considers: dropped while its
    earlier run is still going, reaching no one; missed once its catch-up time has passed;
    skipped by the owner; else it waits for its check or its turn. A start that is dropped or
    missed leaves the skip for the job's next real start."""
    if busy:
        return _ended(RunState.SKIPPED, STILL_BUSY, now, followers_done=True), False
    if now - due_at > timedelta(seconds=job.if_missed_s):
        return _ended(RunState.MISSED, NOT_RUNNING, now), False
    if skip_waiting:
        return _ended(RunState.SKIPPED, SKIPPED_BY_OWNER, now), True
    return _waiting(job, now), False


def not_run_after(
    jobs: Mapping[str, Job],
    job_key: str,
    ended_as: RunState,
    *,
    ended_at: datetime | None = None,
    now: datetime | None = None,
    busy: Collection[str] = (),
) -> int:
    """How many jobs down the chain will be skipped when a run of this job ends that way.

    Each job that is on and is skipped by spec 6.9 counts, with those after it by the "skipped"
    row. A job in `busy` (still waiting, running or trying again) counts whether its rule skips
    it or starts it: phase 3 skips its run either way, and that run passes nothing on, so the
    jobs after it do not count. Any other job that starts ends the count on its branch: how its
    own run ends is not known yet. Given the moment the run ended, a job turned on after it does
    not count (`_followers`); the runs skipped down the chain end `now`, so the jobs after them
    count from then.
    """
    found = 0
    for follower, rule in _followers(jobs, job_key, ended_at):
        starts = _starts(ended_as, rule)
        if starts is None or (starts and follower.key not in busy):
            continue  # it keeps waiting, or it starts
        found += 1
        if follower.key not in busy:
            found += not_run_after(
                jobs, follower.key, RunState.SKIPPED, ended_at=now, now=now, busy=busy
            )
    return found


def _followers(
    jobs: Mapping[str, Job], job_key: str, ended_at: datetime | None = None
) -> list[tuple[Job, After]]:
    """The jobs that are on and start after that job, by key, each with its rule. Given the moment
    a run of that job ended, only those that were already on then: as for a time (`_counts`), a
    job turned on later first runs at its next due time (spec 6.2)."""
    found: list[tuple[Job, After]] = []
    for key in sorted(jobs):
        job = jobs[key]
        if (
            job.on
            and isinstance(job.start, After)
            and job.start.job == job_key
            and (ended_at is None or _counts(job, ended_at))
        ):
            found.append((job, job.start))
    return found


def _not_run(
    state: State, run: Run, ended_as: RunState, now: datetime, runs: Iterable[Run] | None = None
) -> int:
    """The count for an alert about a run that ended that way, when it ended or else now; 0 for a
    run that reaches no one (`followers_follow`). It is the runs phase 3 will skip: a job that is
    busy now (in `runs`, by default the state's) gets one, and passes nothing on."""
    if not followers_follow(run):
        return 0
    busy = {r.job_key for r in (state.runs if runs is None else runs) if r.state in ACTIVE}
    return not_run_after(
        state.jobs, run.job_key, ended_as, ended_at=run.ended_at or now, now=now, busy=busy
    )


def _starts(ended_as: RunState, rule: After) -> bool | None:
    """Spec 6.9: whether a job set to start after the run's job starts (True), is skipped (False)
    or keeps waiting (None), for the way that run ended."""
    if ended_as is RunState.NOT_YET:
        return None
    if ended_as is RunState.SUCCEEDED:
        return True
    return rule.either_way and ended_as not in _ENDS_EVERY_CHAIN


# ---------------------------------------------------------------- phase 4: due runs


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
    # While the job still has a run going, every start is dropped, so none uses up a skip: the
    # skip stays on its slot and expires.
    busy = _busy(state.runs, job.key)
    skips = {} if busy else {c.slot: c for c in _unused(state.changes, job.key, "skip")}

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

    # Each slot appears once in `due`. The catch-up rule considers the latest one not skipped, or
    # the latest one when every run of the pass is skipped by the owner. Only that run may reach
    # the jobs after it: still busy, missed, skipped by the owner or started, in that order. The
    # others of the pass are skipped by the owner or missed, and reach no one.
    latest = next((slot for slot, _, _ in reversed(due) if slot not in skips), None)
    considered = latest if latest is not None or not due else due[-1][0]
    used = {move.id for _, _, move in due if move is not None}
    made: list[Run] = []
    for slot, due_at, _ in due:
        fields: dict[str, Any]
        if slot != considered and slot in skips:
            used.add(skips[slot].id)
            fields = _ended(RunState.SKIPPED, SKIPPED_BY_OWNER, now, followers_done=True)
        elif slot != considered:
            fields = _ended(RunState.MISSED, NOT_RUNNING, now, followers_done=True)
        elif busy:
            fields = _ended(RunState.SKIPPED, STILL_BUSY, now, followers_done=True)
        elif now - due_at > timedelta(seconds=job.if_missed_s):
            fields = _ended(RunState.MISSED, NOT_RUNNING, now)
        elif slot in skips:
            used.add(skips[slot].id)
            fields = _ended(RunState.SKIPPED, SKIPPED_BY_OWNER, now)
        else:
            fields = _waiting(job, now)
        made.append(
            Run(next(ids), job.key, "schedule", due_at, created_at=now, slot=slot, **fields)
        )
    return made, used


def _ended(state: RunState, reason: str, now: datetime, **more: Any) -> dict[str, Any]:
    """The fields of a run that ends as it is made."""
    return {"state": state, "reason": reason, "ended_at": now, **more}


def _waiting(job: Job, now: datetime) -> dict[str, Any]:
    """The fields of a run that is due now: it waits for its check when the job has one, asked at
    once, and otherwise its turn."""
    if job.waits_for is None:
        return {"state": RunState.WAITING_TURN}
    deadline = now + timedelta(seconds=job.waits_for.up_to_s)
    return {"state": RunState.WAITING_CHECK, "check_next_at": now, "check_deadline": deadline}


# ---------------------------------------------------------------- phase 5: checks


def _checks(state: State, now: datetime, tz: tzinfo) -> tuple[State, list[Effect]]:
    """A run waiting for its check: when the time is up, it waits its turn or is skipped, as the
    check says; otherwise the check is asked whenever it is due."""
    changed: dict[int, Run] = {}
    # In order, each check to ask, or a run skipped with its job: a skip's count waits until every
    # run of the tick is judged, so a job whose own run was skipped too is not counted as busy.
    steps: list[Effect | tuple[Run, Job]] = []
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
                steps.append((run, job))
            else:
                changed[run.id] = replace(run, state=RunState.WAITING_TURN)
        elif run.check_next_at is None or now >= run.check_next_at:
            changed[run.id] = replace(run, check_next_at=now + timedelta(seconds=check.every_s))
            steps.append(AskCheck(run.id))
    after = _with(state, changed)
    effects: list[Effect] = []
    for step in steps:
        if isinstance(step, tuple):
            run, job = step
            count = _not_run(after, run, RunState.SKIPPED, now)
            effects += _alert("check", run, job, count=count)
        else:
            effects.append(step)
    return after, effects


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
    cannot jump ahead of it for one of its things.

    In use is what running runs hold: what their job shared when the try started. A reload that
    changes or removes the job cannot let another job take the thing early.

    No turn is given while an ended run waits to be handled (phases 4 and 5 can end runs after
    phase 3). The next pass handles it first, so every run the tick makes for the jobs after it
    is here in time, and spec 6.3 holds within a tick: by due time, ties by job name, ignoring case.
    """
    if _unhandled(state.runs):
        return state, []
    in_use = {thing for run in state.runs if run.state is RunState.RUNNING for thing in run.holds}
    claimed: set[str] = set()
    started: dict[int, Run] = {}
    waiting = sorted(
        ((run, job) for run, job in _runs_with_jobs(state) if run.state is RunState.WAITING_TURN),
        key=lambda pair: (pair[0].due_at, pair[1].name.casefold(), pair[1].key),
    )
    for run, job in waiting:
        things = set(job.shares)
        if things & (in_use | claimed):
            claimed |= things
        else:
            started[run.id] = _start(run, job, now)
            in_use |= things
    return _with(state, started), [StartTry(run_id) for run_id in started]


def _start(run: Run, job: Job, now: datetime) -> Run:
    return replace(
        run,
        state=RunState.RUNNING,
        started_at=run.started_at if run.started_at is not None else now,
        tries_used=run.tries_used + 1,
        beat_at=now,
        holds=job.shares,
    )


# ---------------------------------------------------------------- phase 8: late starts


def _late_starts(state: State, now: datetime, tz: tzinfo) -> tuple[State, list[Effect]]:
    """One alert per run still not started when its late-start time passes. It keeps waiting.

    Like turns, it waits while an ended run waits to be handled: a run that takes its turn later
    in the tick has started, so it is not late.
    """
    if _unhandled(state.runs):
        return state, []
    changed: dict[int, Run] = {}
    effects: list[Effect] = []
    for run, job in _runs_with_jobs(state):
        if _may_be_late(run) and now - _late_from(run) >= timedelta(seconds=job.late_start_s):
            changed[run.id] = replace(run, late_alerted=True)
            effects += _alert("late", run, job)
    return _with(state, changed), effects


def _late_from(run: Run) -> datetime:
    """A late start counts from the later of the due time and the moment the run was made, so a
    run made in catch-up is not late in the tick that makes it: the downtime email covers it."""
    return max(run.due_at, run.created_at)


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
    _after_ended,
    _due_runs,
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
    while tries are left, and is failed after that. Either way the run lets go of what it held.

    The job's tries are for failures (spec 6.1): a try that was interrupted and started again
    does not use one up. `tries_used` still counts every start, since it numbers the tries. A run
    of the schedule's whose job is off gets no more tries: it is failed, as turned off, and an
    ended run records whether the jobs after it follow it (`reaches_followers`, spec 6.2).
    """
    if stopped:
        ending = RunState.STOPPED
    elif timed_out:
        ending = RunState.TIMED_OUT
    elif exit_code == 0:
        ending = RunState.SUCCEEDED
    elif exit_code in job.not_yet:
        ending = RunState.NOT_YET
    elif _failed_tries(run) <= job.tries and schedule_off(run, job):
        return replace(
            run,
            state=RunState.FAILED,
            reason=TURNED_OFF,
            ended_at=now,
            holds=(),
            with_followers=False,
        )
    elif _failed_tries(run) <= job.tries:
        retry_at = now + timedelta(seconds=job.retry_wait_s)
        return replace(run, state=RunState.RETRYING, retry_at=retry_at, holds=())
    else:
        ending = RunState.FAILED
    return replace(
        run, state=ending, ended_at=now, holds=(), with_followers=reaches_followers(run, job)
    )


def _failed_tries(run: Run) -> int:
    """How many of the run's tries failed, its running try counted as failed: every try started
    but the one an interruption put back in line (a run is put back once at most)."""
    return run.tries_used - (1 if run.rerun_after_interrupt else 0)


def check_result(state: State, run_id: int, passed: bool, ended_at: datetime) -> State:
    """A check that passed sends its run to wait its turn, when it ended before the run's time
    for its check was up (`check_deadline`): a check counts by the moment it ended, not by when
    it is read. Anything else changes nothing, and phase 5 settles the run when its time is up.
    The scheduler reads a check that has ended before the rules tick, so one that passed in time
    counts even when the first tick to read it comes after its time is up."""
    if not passed:
        return state
    runs = tuple(
        replace(r, state=RunState.WAITING_TURN)
        if r.id == run_id
        and r.state is RunState.WAITING_CHECK
        and (r.check_deadline is None or ended_at < r.check_deadline)
        else r
        for r in state.runs
    )
    return replace(state, runs=runs)


# ---------------------------------------------------------------- requests


class Refusal(str):
    """A refusal that names several mistakes, as a jobs file's reading names them. Its text is
    them joined with "; ", as any refusal is said; `mistakes` keeps each one whole, for a page to
    show one a line. The text cannot be split back: the jobs file's own sentences, and what was
    typed, can hold "; " too."""

    mistakes: tuple[str, ...]

    def __new__(cls, mistakes: Iterable[str]) -> "Refusal":
        kept = tuple(mistakes)
        made = super().__new__(cls, "; ".join(kept))
        made.mistakes = kept
        return made

    def __reduce__(self) -> tuple[type["Refusal"], tuple[tuple[str, ...]]]:
        return Refusal, (self.mistakes,)  # a copy is made from the mistakes, not from the text


def mistakes_of(refusal: str | None) -> list[str]:
    """The mistakes a refusal names, one a line: a `Refusal`'s own, else the refusal as one;
    none when there is no refusal."""
    if refusal is None:
        return []
    if isinstance(refusal, Refusal):
        return list(refusal.mistakes)
    return [refusal]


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
    if not job.on:
        return state, "it is off"  # spec 6.7: turning it on, then skipping, does it on purpose
    if isinstance(job.start, After):
        slot = None
        expires = _end_of_day(now, tz)
    else:
        # The run that starts next, as `move` picks it; with none left today, a later day's.
        to_come = runs_to_come_today(state, job.key, now, tz)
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
    refusal = _has_no_time(state, req)
    if refusal is not None:
        return state, refusal
    job = state.jobs[req.job_key or ""]
    to_text = req.args.get("to", "")
    to = clock_time(to_text)
    if to is None:
        return state, NOT_A_TIME.format(text=to_text)
    from_text = req.args.get("from")
    from_ = None if from_text is None else clock_time(from_text)
    if from_text is not None and from_ is None:
        return state, NOT_A_TIME.format(text=from_text)

    today = times.local_day(now, tz)
    new_due = times.local_to_utc(today, to, tz)
    if new_due < now:
        return state, _TIME_PASSED
    if not _counts(job, new_due):
        return state, _BEFORE_ON  # a run at a time that does not count is never made
    end = _end_of_day(now, tz)
    to_come = runs_to_come_today(state, job.key, now, tz)
    if from_ is not None:
        slot = times.local_to_utc(today, from_, tz)
        if slot not in to_come:
            return state, f"it has no run at {from_text} left today"
    elif to_come:
        slot = _starts_first(to_come)
    else:
        return state, _NO_RUN_LEFT
    # Two runs at one moment would make the catch-up rule call one of them missed.
    if any(due == new_due for other, due in to_come.items() if other != slot):
        return state, _TIME_TAKEN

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


def move_refusal(state: State, job_key: str, now: datetime, tz: tzinfo) -> str | None:
    """Why no run of the job can be moved today, whatever the time asked for; None when one can.
    These are reasons `move` gives too, in the same words. `move` looks at the times it is given
    before it looks for a run left today, so a request that is wrong both ways is refused there
    for its time."""
    refusal = _has_no_time(state, Request("move", job_key))
    if refusal is None and not runs_to_come_today(state, job_key, now, tz):
        return _NO_RUN_LEFT
    return refusal


def earliest_new_time(now: datetime, tz: tzinfo) -> datetime:
    """The earliest time a run dragged on the page's timeline may be given: the first moment at
    or after `now` whose local clock time is a whole 5 minutes, with no seconds."""
    moment = now.replace(second=0, microsecond=0)
    if moment < now:
        moment += timedelta(minutes=1)
    while moment.astimezone(tz).minute % NEW_TIME_STEP_MIN:
        moment += timedelta(minutes=1)
    return moment


def retime_refusal(
    state: State, job_key: str, from_at: datetime, to_at: datetime, now: datetime, tz: tzinfo
) -> str | None:
    """Why the job's time `from_at` cannot become `to_at` from now on, as a change to its rule;
    None when it can. `from_at` is one of its times when it is the moment of one of them on its
    own local day (`time_at`), so a time in the spring-forward gap is found at the minute it runs.
    The job's days do not count: the rule changes whatever day it is. The reasons are looked at in
    this order: a job with no time of its own (as `move` says it), one that repeats, a `from_at`
    that is not one of its times, a `to_at` already past, and a `to_at` it has already: one of its
    times, or the moment another of today's runs still to come starts (a run moved there today),
    as `move` refuses it."""
    refusal = _has_no_time(state, Request("save_job", job_key))
    if refusal is not None:
        return refusal
    job = state.jobs[job_key]
    rule = job.start
    if not isinstance(rule, At):
        return "it repeats, so it has no set time to change"
    if time_at(job, from_at, tz) is None:
        return "it has no run at that time"
    if to_at < now:
        return _TIME_PASSED
    # Taken when one of its times runs at that moment, and when its clock time is one of them:
    # the rule holds clock times, and in the hour that comes twice a clock time has two moments.
    if time_at(job, to_at, tz) is not None or _local_clock(to_at, tz) in rule.times:
        return _TIME_TAKEN
    # Two runs at one moment would make the catch-up rule call one of them missed.
    to_come = runs_to_come_today(state, job_key, now, tz)
    if any(due == to_at for slot, due in to_come.items() if slot != from_at):
        return _TIME_TAKEN
    return None


def time_at(job: Job, moment: datetime, tz: tzinfo) -> time | None:
    """The job's set time whose run on `moment`'s local day is at `moment`; None when there is
    none, or the job has no set times. On an ordinary day that is the time with the moment's clock
    time; a time in the spring-forward gap runs at the next minute that exists. When two times run
    at the moment that way (02:30 and 03:00 both at 3:00), it is the one its clock shows."""
    rule = job.start
    if not isinstance(rule, At):
        return None
    day = times.local_day(moment, tz)
    running = [t for t in rule.times if times.local_to_utc(day, t, tz) == moment]
    shown = _local_clock(moment, tz)
    return shown if shown in running else next(iter(running), None)


def _has_no_time(state: State, req: Request) -> str | None:
    """Why the request's job has no time of its own to move: there is no such job, it runs by
    hand, or it starts after another job. None when it has one."""
    job = state.jobs.get(req.job_key or "")
    if job is None:
        return _no_such_job(req)
    if job.start is None:
        return "it only runs by hand"
    if isinstance(job.start, After):
        return "it starts after another job, so it has no time of its own"
    return None


def runs_to_come_today(
    state: State, job_key: str, now: datetime, tz: tzinfo
) -> dict[datetime, datetime]:
    """The job's runs still to come today: each slot, with the moment its run would start. Empty
    for a job that is not in the state.

    These are its rule times later than now that have no run and were not moved, and the slots of
    its unused moves that will still make a run: the new time is later than now (the rule time may
    have passed), or it came due and counts, so the next tick makes the run. A move whose new time
    passed while it could not count (the job was off) never makes a run, so its slot is left out.
    So is a move that has expired: it was for an earlier day, and only no tick has dropped it yet
    (a request applied with no scheduler running).
    """
    job = state.jobs.get(job_key)
    if job is None:
        return {}
    end = _end_of_day(now, tz)
    taken = _taken_slots(state.runs, job.key)
    moved = {
        c.slot: c.new_due_at
        for c in changes_to_come(state.changes, job.key, now)
        if c.kind == "move"
        and c.slot is not None
        and c.new_due_at is not None
        and c.slot not in taken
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


def _run_now(
    state: State, req: Request, now: datetime, tz: tzinfo, live: bool
) -> tuple[State, str | None]:
    """A run due now that waits its turn, even for a job that is off or has a check (spec 6.7).
    It reaches the jobs after it only when asked."""
    job = state.jobs.get(req.job_key or "")
    if job is None:
        return state, _no_such_job(req)
    if not live:
        return state, NOT_LIVE
    with_followers = req.args.get("with_followers", False)
    if not isinstance(with_followers, bool):
        return state, "with_followers must be true or false"
    if _busy(state.runs, job.key):
        return state, "it is already running or waiting"
    run = Run(
        _next_id(state.runs),
        job.key,
        "manual",
        now,
        RunState.WAITING_TURN,
        created_at=now,
        with_followers=with_followers,
    )
    return replace(state, runs=(*state.runs, run)), None


def _on(
    state: State, req: Request, now: datetime, tz: tzinfo, live: bool
) -> tuple[State, str | None]:
    """The job is on; its times count from now (spec 6.2). A job already on keeps its own."""
    job = state.jobs.get(req.job_key or "")
    if job is None:
        return state, _no_such_job(req)
    if job.on:
        return state, None
    return replace(state, jobs={**state.jobs, job.key: replace(job, on=True, on_since=now)}), None


def _off(
    state: State, req: Request, now: datetime, tz: tzinfo, live: bool
) -> tuple[State, str | None]:
    """The job is off: its waiting runs of the schedule's are ended and a running try goes on
    (`_turn_off`). A run by hand is left alone."""
    job = state.jobs.get(req.job_key or "")
    if job is None:
        return state, _no_such_job(req)
    return _turn_off(state, job.key, now), None


def _load_jobs(
    state: State, req: Request, now: datetime, tz: tzinfo, live: bool
) -> tuple[State, str | None]:
    """The jobs file replaces every job (`_take_jobs`), or a mistake in it refuses the request.

    Unless the request says `replace`, it is refused too when it would undo a change made to a
    job on the page, or bring back a job removed there (`_undone`). That guards the jobs only:
    the shared things set on the settings page are replaced by the file's `[shared]` table, as
    the scheduler saves it. A load that is carried out leaves no job changed and no job removed
    on the page: from then on, the file is the master copy.
    """
    file = req.args.get("file")
    if not isinstance(file, Mapping):
        return state, "the request has no jobs file"
    anyway = req.args.get("replace", False)
    if not isinstance(anyway, bool):
        return state, "replace must be true or false"
    try:
        loaded = jobsfile.from_dict(file)
    except jobsfile.Problems as error:
        return state, Refusal(error.problems)
    entries: Mapping[str, Mapping[str, Any]] = file.get("jobs", {})  # from_dict checked them
    says_on = {key for key, entry in entries.items() if "on" in entry}
    undone = [] if anyway else _undone(state, loaded.jobs, says_on)
    if undone:
        return state, (
            "these jobs were last changed on the page, and this file would undo that: "
            f"{', '.join(undone)}. To keep a copy of the jobs as they are now, run jobs save "
            "first; to load this file anyway, add --replace"
        )
    state = _take_jobs(state, loaded.jobs, says_on, now)  # a file's jobs are not changed_on_page
    return replace(state, removed_on_page=frozenset()), None


def _undone(state: State, jobs: Mapping[str, Job], says_on: Set[str]) -> list[str]:
    """The names of the jobs whose change on the page these jobs would undo: each job changed on
    the page that they remove or change (on or off as `_take_jobs` would leave it, when its entry
    does not say), then each job removed on the page that they bring back."""
    names: list[str] = []
    for key, old in state.jobs.items():
        if not old.changed_on_page:
            continue
        new = jobs.get(key)
        if new is not None and key not in says_on:
            new = replace(new, on=old.on)
        if new is None or replace(new, on_since=old.on_since, changed_on_page=True) != old:
            names.append(old.name)
    names += (job.name for key, job in jobs.items() if key in state.removed_on_page)
    return names


def _take_jobs(state: State, jobs: Mapping[str, Job], says_on: Set[str], now: datetime) -> State:
    """The state with these jobs, as a jobs file that holds them makes it. Loading a file and the
    page's requests for one job all come here, so a job saved on the page behaves as that job
    changed in a loaded file.

    A job is on or off as given when its key is in `says_on` (its entry says); a job already
    there whose entry does not say stays as it was, so a reload does not turn back on a job the
    owner or a watcher's success turned off. A job's times count from now when it is new, its
    start rule changed or it goes from off to on. Unused changes made for a rule that is gone are
    dropped; a save from the page (`_save_job`) keeps those for a slot the job's new rule still
    has, its time and its day. The waiting runs of a removed job end as phase 1 ends them; those
    of a job that goes from on to off are ended as `off` ends them. Running tries go on to their
    end.
    """
    taken: dict[str, Job] = {}
    for key, new in jobs.items():
        old = state.jobs.get(key)
        if old is not None and key not in says_on:
            new = replace(new, on=old.on)
        if old is None or old.start != new.start or (new.on and not old.on):
            taken[key] = replace(new, on_since=now)
        else:
            taken[key] = replace(new, on_since=old.on_since)
    old_rule = (state.jobs.keys() - taken.keys()) | {
        k for k, j in taken.items() if k in state.jobs and state.jobs[k].start != j.start
    }
    turned_off = {k for k, j in taken.items() if k in state.jobs and state.jobs[k].on and not j.on}
    changes = tuple(c for c in state.changes if c.used or c.job_key not in old_rule)
    state = _end_removed(replace(state, jobs=taken, changes=changes), now)
    return _skip_waiting(state, turned_off, TURNED_OFF, now)


def _save_job(
    state: State, req: Request, now: datetime, tz: tzinfo, live: bool
) -> tuple[State, str | None]:
    """One job, new or changed on the page. Its entry is read as a jobs file reads it, in a file
    of the jobs in their order with this one in its place (at the end when it is new) that
    declares every shared thing they name: the file's mistakes are the refusal. The job then
    comes in as it would from that file (`_take_jobs`), changed on the page, but with today's
    changes for the times it still has kept (`_for_times_kept`). The page lets the person type a
    new job's key, so a missing one is said plainly; one with other characters is the file's
    mistake.

    The page's form also sends `was`, the entry it was filled from (as `entry_of` gives it): a
    change to the job since then (a jobs file loaded, another tab) refuses it, so the form does
    not put back what it had. The command line never sends it, and a new job has none."""
    key = req.job_key or ""
    if not key:
        return state, "the job needs a key"
    entry = req.args.get("job")
    if not isinstance(entry, Mapping):
        return state, "the request has no job"
    new = req.args.get("new")
    if not isinstance(new, bool):
        return state, "new must be true or false"
    was = req.args.get("was")
    if "was" in req.args and not isinstance(was, Mapping):
        return state, "was must be a job's entry"
    if new and key in state.jobs:
        return state, f'there is already a job with the key "{key}"'
    if not new and key not in state.jobs:
        return state, _no_such_job(req)
    if not new and was is not None and entry_of(state.jobs[key]) != dict(was):
        return state, (
            f"{state.jobs[key].name} was changed since this form was opened. Open it again to "
            "see the change"
        )
    entries: dict[str, Mapping[str, Any]] = {
        k: jobsfile.job_to_dict(j) for k, j in state.jobs.items()
    }
    entries[key] = entry
    try:
        loaded = jobsfile.from_dict({"shared": _declared(entries.values()), "jobs": entries})
    except jobsfile.Problems as error:
        return state, Refusal(error.problems)
    jobs = dict(state.jobs)
    jobs[key] = replace(loaded.jobs[key], changed_on_page=True)
    kept = {c.id for c in _for_times_kept(state, jobs[key], now, tz)}
    taken = _take_jobs(state, jobs, {key} if "on" in entry else set(), now)
    kept |= {c.id for c in taken.changes}
    changes = tuple(c for c in state.changes if c.id in kept)  # in the order they were made
    return replace(taken, changes=changes, removed_on_page=taken.removed_on_page - {key}), None


def _for_times_kept(state: State, job: Job, now: datetime, tz: tzinfo) -> list[Change]:
    """The job's unused changes for a slot it still has, its time and its day (`_is_slot_of`): a
    page save keeps them, though a new start rule drops its changes (`_take_jobs`), so changing
    one of its times does not undo today's move or skip of another, and taking a day out drops
    that day's changes as before. A move to the moment one of the job's times today starts a run
    under it (a slot still to come with no run) is not kept: two runs at one moment would make the
    catch-up rule call one of them missed."""
    end = _end_of_day(now, tz)
    taken = _taken_slots(state.runs, job.key)
    starts = {slot for slot in times.slots(job, now, end, tz) if slot not in taken}
    return [
        c
        for c in state.changes
        if c.job_key == job.key
        and not c.used
        and c.slot is not None
        and _is_slot_of(job, c.slot, tz)
        and (c.kind != "move" or c.new_due_at not in starts - {c.slot})
    ]


def _is_slot_of(job: Job, moment: datetime, tz: tzinfo) -> bool:
    """Whether `moment` is a slot of the job's set times: one of its times runs then (`time_at`),
    on a day of its rule."""
    if time_at(job, moment, tz) is None:
        return False
    return moment in times.slots(job, moment - timedelta(minutes=1), moment, tz)


def entry_of(job: Job) -> dict[str, Any]:
    """The job's entry as a jobs file holds it, without "on": the page's form does not turn a job
    on or off, so a saved entry leaves that as it is, and turning the job on or off is no change
    to its entry."""
    entry = jobsfile.job_to_dict(job)
    entry.pop("on", None)
    return entry


def _declared(entries: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, str]]:
    """A `[shared]` table that declares each thing the entries share, with no name. A `shares`
    that is not a list of text is left for the file's reading to name."""
    things: dict[str, dict[str, str]] = {}
    for entry in entries:
        shares = entry.get("shares")
        if isinstance(shares, list):
            things.update((thing, {}) for thing in shares if isinstance(thing, str))
    return things


def _remove_job(
    state: State, req: Request, now: datetime, tz: tzinfo, live: bool
) -> tuple[State, str | None]:
    """The job is removed as a loaded file without it would remove it (`_take_jobs`), and its
    key is kept as removed on the page. Refused while another job, on or off, starts after it:
    the jobs would no longer make a jobs file."""
    job = state.jobs.get(req.job_key or "")
    if job is None:
        return state, _no_such_job(req)
    after_it = [
        j.name for j in state.jobs.values() if isinstance(j.start, After) and j.start.job == job.key
    ]
    if len(after_it) == 1:
        return state, f"{after_it[0]} starts after it; change or remove it first"
    if after_it:
        return state, f"{', '.join(after_it)} start after it; change or remove them first"
    jobs = {k: j for k, j in state.jobs.items() if k != job.key}
    state = _take_jobs(state, jobs, set(), now)
    return replace(state, removed_on_page=state.removed_on_page | {job.key}), None


def _set_shared(
    state: State, req: Request, now: datetime, tz: tzinfo, live: bool
) -> tuple[State, str | None]:
    """Accepted with no change to the state: the scheduler saves the shared things. Each key
    must be one a jobs file allows, with a name or none, and each thing a job shares must
    stay."""
    things = req.args.get("things")
    if not isinstance(things, Mapping):
        return state, "the request has no shared things"
    table = {key: {} if name is None else {"name": name} for key, name in things.items()}
    problems: list[str] = []
    try:
        jobsfile.shared_from_dict(table)
    except jobsfile.Problems as error:
        problems += error.problems
    users: dict[str, list[str]] = {}
    for job in state.jobs.values():
        for thing in dict.fromkeys(job.shares):  # each once, in order
            if thing not in things:
                users.setdefault(thing, []).append(job.name)
    for thing, names in users.items():
        if len(names) == 1:
            problems.append(f'"{thing}" is shared by {names[0]}; change that job first')
        else:
            problems.append(f'"{thing}" is shared by {", ".join(names)}; change those jobs first')
    return state, "; ".join(problems) or None


def _shutdown(
    state: State, req: Request, now: datetime, tz: tzinfo, live: bool
) -> tuple[State, str | None]:
    """Accepted with no change to the state: the scheduler itself acts on it. Refused when no
    scheduler is running: a command carrying out the requests itself would otherwise mark
    another command's restart done, and that command would say the scheduler is stopping."""
    if not live:
        return state, NOT_LIVE
    return state, None


_REQUESTS: dict[str, Handler] = {
    "skip": _skip,
    "move": _move,
    "stop": _stop,
    "run_now": _run_now,
    "on": _on,
    "off": _off,
    "load_jobs": _load_jobs,
    "save_job": _save_job,
    "remove_job": _remove_job,
    "set_shared": _set_shared,
    "shutdown": _shutdown,
}


def _turn_off(state: State, key: str, now: datetime) -> State:
    """The job is off, and its waiting runs of the schedule's are ended (`_skip_waiting`); a run
    by hand is left alone. A running run goes on to the end of its try, with no more tries if it
    is the schedule's (`finish_try`). A job already off is left as it is. The `off` request and
    a watcher's success both turn a job off this way."""
    job = state.jobs[key]
    if not job.on:
        return state
    state = replace(state, jobs={**state.jobs, key: replace(job, on=False)})
    return _skip_waiting(state, {key}, TURNED_OFF, now)


def _skip_waiting(state: State, keys: set[str], reason: str, now: datetime) -> State:
    """The schedule's runs of those jobs that wait for a check or a turn are skipped. They reach
    no one: a job that follows a job that is off does not start by itself (spec 6.9). One with a
    failed try behind it, waiting to try again or, its wait over, for its turn, is failed, as a
    running try that fails then is (`finish_try`): a try failed and no other will come. Phase 3
    sends its alert and makes no runs after it (`followers_follow`). A run the owner asked for
    by hand is left alone (spec 6.2)."""
    ended = {
        r.id: replace(r, state=RunState.FAILED, reason=reason, ended_at=now, with_followers=False)
        if r.state is RunState.RETRYING or _failed_tries(r) > 0
        else replace(r, state=RunState.SKIPPED, reason=reason, ended_at=now, followers_done=True)
        for r in state.runs
        if r.job_key in keys and r.state in WAITING and r.origin != "manual"
    }
    return _with(state, ended)


# ---------------------------------------------------------------- small helpers


def _next_id(items: Iterable[Run] | Iterable[Change]) -> int:
    """New ids count down from below the lowest id already there, starting at -1."""
    return min(min((item.id for item in items), default=0), 0) - 1


def _unhandled(runs: Iterable[Run]) -> list[Run]:
    """The ended runs whose jobs after them phase 3 has not handled yet."""
    return [r for r in runs if r.state not in ACTIVE and not r.followers_done]


def _busy(runs: Iterable[Run], job_key: str) -> bool:
    """Whether the job still has a run waiting, running or trying again. One run at a time (spec
    6.2): while it has, a new start is dropped and Run now is refused."""
    return any(r.job_key == job_key and r.state in ACTIVE for r in runs)


def _counts(job: Job, moment: datetime) -> bool:
    """A time counts only when it is later than the moment the job was turned on."""
    return job.on_since is None or moment > job.on_since


def _runs_with_jobs(state: State) -> Iterator[tuple[Run, Job]]:
    """Each run whose job still exists, with its job. A removed job's run never waits (phase 1
    ends it), so what the other phases leave out is a running or an ended run: it sends no
    alerts, while its vanished runner (phase 2), what it holds (phase 7) and being marked handled
    (phase 3) still apply to it."""
    for run in state.runs:
        job = state.jobs.get(run.job_key)
        if job is not None:
            yield run, job


def _with(state: State, changed: dict[int, Run]) -> State:
    """The state with those runs replaced, in place; the same state when there are none."""
    if not changed:
        return state
    return replace(state, runs=tuple(changed.get(r.id, r) for r in state.runs))


def _alert(
    kind: str, run: Run, job: Job | None, *, event: str | None = None, count: int = 0
) -> list[Effect]:
    """The alert, when the job still exists and emails about that event (by default, its kind).
    `count` is how many jobs after the run will not run."""
    if job is None or (event or kind) not in job.email:
        return []
    return [Alert(kind, run.id, run.job_key, not_run_after=count)]


def _last_beat(run: Run) -> datetime:
    """The runner's last heartbeat; a run with none yet counts from when it started."""
    return run.beat_at or run.started_at or run.created_at


def _taken_slots(runs: Iterable[Run], job_key: str) -> set[datetime]:
    return {r.slot for r in runs if r.job_key == job_key and r.slot is not None}


def changes_to_come(changes: Iterable[Change], job_key: str, now: datetime) -> list[Change]:
    """The job's changes not yet used and not expired, in the order made."""
    return [c for c in changes if c.job_key == job_key and not c.used and c.expires_at > now]


def due_after_moves(changes: Iterable[Change], job_key: str, slot: datetime) -> datetime:
    """The moment a slot's run is due: the new time of a move of that slot when there is one,
    else the slot."""
    return next(
        (
            c.new_due_at
            for c in changes
            if c.job_key == job_key and c.kind == "move" and c.slot == slot and c.new_due_at
        ),
        slot,
    )


def _unused(changes: Iterable[Change], job_key: str, kind: str) -> list[Change]:
    return [c for c in changes if c.job_key == job_key and c.kind == kind and not c.used]


def _moved_slots(moves: Iterable[Change]) -> set[datetime]:
    return {c.slot for c in moves if c.slot is not None}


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


def _local_clock(moment: datetime, tz: tzinfo) -> time:
    """The moment's local clock time, to the minute."""
    local = moment.astimezone(tz)
    return time(local.hour, local.minute)


def clock_time(value: object) -> time | None:
    """The clock time a request gives as HH:MM (`move`'s "from" and "to"); None for anything
    else, which `move` refuses with NOT_A_TIME."""
    if not isinstance(value, str):
        return None
    match = _HHMM.fullmatch(value)
    return None if match is None else time(int(match[1]), int(match[2]))


def _no_such_job(req: Request) -> str:
    return f'there is no job called "{req.job_key or ""}"'
