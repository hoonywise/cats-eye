"""The day document: what the page draws a day's timeline from.

It is made from what `today.shown` gives, the same entries and the same plan the command `today`
prints. Nothing here works out a rule or any part of the plan: each entry becomes a piece, with
its words already made, the marks to draw, and whether it can be dragged to a new time (the rules
say which runs can be moved). Every moment is text as `clock.to_text` writes it; a mark's start or
end may also be the word "now", which the page replaces with its own moving now.
"""

import bisect
import sqlite3
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from typing import Any

from cats_eye import durations, forecast, rules, store, times, today
from cats_eye.clock import show_day, show_time, to_text
from cats_eye.model import ACTIVE, WORDS, After, At, Every, Job, Run, RunState, State, Try

SYMBOLS = {
    "succeeded": "✓",
    "failed": "✕",
    "timed_out": "✕",
    "interrupted": "✕",
    "stopped": "■",
    "skipped": "⤼",
    "missed": "⤼",
    "not_yet": "◇",
    "running": "●",
    "waiting_check": "⏸",
    "waiting_turn": "⏸",
    "retrying": "↻",
    "planned": "○",
}
WAIT_SHOWN_S = 60  # a wait shorter than this before a start draws no line
EARLIER_DAYS = 5
NOT_YET = "That day has not come yet."
NOT_KEPT = "That day is no longer kept."

NOW = "now"
NO_RUN = "–"
REMOVED = "removed"  # under a removed job's name, in place of the rule it had: it will not run
# Why a piece cannot be dragged to a new time (`_drag`).
ALREADY_DONE = "Already done. A finished run cannot be moved."
ALREADY_RUNNING = "Already running. You can stop it, but not move it."
ALREADY_DUE = "Already due. You can stop it, but not move it."
FOLLOWS = "It starts after {name}, so it follows that job. Drag {name} instead."
REPEATS = 'It repeats, so it has no set time to drag. Use "Move today\'s run", or change its rule.'
TIME_PASSED = "Its time has passed, so it cannot be moved."
_EYE_WORDS = {
    "bad": "needs attention",
    "busy": "running or waiting",
    "good": "nothing needs attention",
}
_NEEDS_ATTENTION = frozenset(
    {RunState.FAILED, RunState.TIMED_OUT, RunState.INTERRUPTED, RunState.MISSED}
)
_IN_LINE = frozenset({RunState.WAITING_CHECK, RunState.WAITING_TURN})
_GOING = frozenset(state.value for state in ACTIVE)  # a plan item's state, while its run goes on
_TRY_LOOKS = {
    RunState.SUCCEEDED.value: "ok",
    RunState.FAILED.value: "bad",
    RunState.TIMED_OUT.value: "bad",
    RunState.INTERRUPTED.value: "bad",
    RunState.STOPPED.value: "stopped",
}
_NO_EXPECTED_END = frozenset({forecast.LONGER_THAN_USUAL, forecast.BEING_STOPPED})
_BUSY_HOURS = 8  # the busy range is never shorter, unless the day is
_STEP = timedelta(minutes=15)  # every zone's offset from UTC is a whole number of quarter hours

type Moment = datetime | str | None  # a moment, the word "now", or none
type Mark = tuple[str, Moment, Moment]  # its look, its start and its end


class NoSuchDay(ValueError):
    """A day after today, or before the oldest day kept. Its text is a sentence to show."""


@dataclass(frozen=True)
class Glance:
    """What the home page's header says of today: the eye, its words and the summary."""

    eye: str
    words: str
    summary: str


def glance(conn: sqlite3.Connection, now: datetime, tz: tzinfo) -> Glance:
    """Today's eye, words and summary, the same as today's `document` has, without making the
    rest of it. Read at one moment (`store.one_reading`)."""
    with store.one_reading(conn):
        state = store.load_state(conn, now)
        shown = today.shown(conn, now, tz, state=state)
        carried = today.carried_over(conn, now, tz)
        eye, summary = _eye_and_summary(conn, now, tz, shown, state, carried)
    return Glance(eye, _EYE_WORDS[eye], summary)


def document(
    conn: sqlite3.Connection,
    now: datetime,
    tz: tzinfo,
    day: date | None = None,
    *,
    state: State | None = None,
    boot: str = "",
) -> dict[str, Any]:
    """The document for `day`: today when None, else a day from the oldest kept whole (the day
    after today less `store.RUNS_KEPT`) to today; any other raises NoSuchDay. Today's plan is made
    from `state` when given, else from the state in the database.

    Everything in it is read at one moment (`store.one_reading`): a run that ends while the
    document is made is in it once, as it was when its reading began."""
    with store.one_reading(conn):
        return _document(conn, now, tz, day, state=state, boot=boot)


def _document(
    conn: sqlite3.Connection,
    now: datetime,
    tz: tzinfo,
    day: date | None,
    *,
    state: State | None,
    boot: str,
) -> dict[str, Any]:
    this_day = times.local_day(now, tz)
    shown_day = this_day if day is None else day
    # `store.clean_up` removes ended runs by the moment RUNS_KEPT ago, at the scheduler's first
    # tick of a day: the day that far back may already be missing its early hours.
    oldest = this_day - store.RUNS_KEPT + timedelta(days=1)
    if shown_day > this_day:
        raise NoSuchDay(NOT_YET)
    if shown_day < oldest:
        raise NoSuchDay(NOT_KEPT)
    is_today = shown_day == this_day
    if is_today:
        state = state if state is not None else store.load_state(conn, now)
        jobs: Mapping[str, Job] = state.jobs
    else:
        state = None
        jobs = store.jobs(conn)
    shown = today.shown(conn, now, tz, shown_day, state=state)
    names = {key: job.name for key, job in jobs.items()}
    shared = store.shared(conn)

    by_job: dict[str, list[today.Entry]] = {}
    for entry in shown.entries:
        by_job.setdefault(entry.job_key, []).append(entry)
    rows: list[dict[str, Any]] = []
    moments = [now] if is_today else []
    earliest = to_text(rules.earliest_new_time(now, tz)) if is_today else None  # none to drag
    for key in sorted(by_job, key=lambda key: _earliest(by_job[key][0], now)):
        job = jobs.get(key) or store.get_job(conn, key)  # a removed job keeps its row
        movable = _movable(state, key, now, tz)
        pieces = []
        for entry in by_job[key]:
            marks = _marks(conn, entry, job, now)
            moments += [_at(m, now) for _, s, e in marks for m in (s, e) if m is not None]
            pieces.append(_piece(entry, marks) | _drag(entry, job, names, movable, earliest))
        rows.append(_row(key, by_job[key][0].job, job, key in jobs, names, shared, pieces))
    rows += [
        _row(job.key, job.name, job, True, names, shared, [])
        for job in _by_name(jobs.values())
        if job.key not in by_job
    ]

    carried = today.carried_over(conn, now, tz) if is_today else []
    eye, summary = _eye_and_summary(conn, now, tz, shown, state, carried)
    notices = today.header(conn, now, tz, carried=carried)[1:]
    if shown.plan_failed:
        notices.append(today.PLAN_FAILED)
    return {
        "boot": boot,
        "now": to_text(now),
        "day": shown_day.isoformat(),
        "title": show_day(shown_day),
        "is_today": is_today,
        "day_before": None if shown_day == oldest else _day(shown_day - timedelta(days=1)),
        "day_after": None if is_today else _day(shown_day + timedelta(days=1)),
        "earlier": [_day(this_day - timedelta(days=n)) for n in range(1, EARLIER_DAYS + 1)],
        "oldest": oldest.isoformat(),
        "today": this_day.isoformat(),
        "eye": eye,
        "eye_words": _EYE_WORDS[eye],
        "summary": summary,
        "notices": notices,
        "now_label": f"now, {show_time(now, tz)}" if is_today else None,
        "ranges": _ranges(shown_day, tz, moments),
        "rows": rows,
        "jobs": _job_list(conn, jobs, names, shared, now, tz),
    }


# ---------------------------------------------------------------- rows and pieces


def _earliest(first: today.Entry, now: datetime) -> tuple[bool, datetime, str]:
    """Where a job's row goes, by its first entry: in order of its moment, then name; a job
    whose first entry has no moment after those that have one."""
    return first.moment is None, first.moment or now, first.job


def _by_name(jobs: Iterable[Job]) -> list[Job]:
    # Sorted here: a given state's jobs need not be in the order `store.jobs` gives.
    return sorted(jobs, key=lambda job: (job.name.lower(), job.name, job.key))


def _rule(job: Job, names: dict[str, str], shared: Mapping[str, str | None]) -> str:
    starts = today.start_words(job, names)
    return " · ".join(part for part in (starts, today.shares_words(job, shared)) if part)


def _row(
    key: str,
    name: str,
    job: Job | None,
    kept: bool,
    names: dict[str, str],
    shared: Mapping[str, str | None],
    pieces: list[dict[str, Any]],
) -> dict[str, Any]:
    """A job's row; a removed job (not `kept`) is never on, and says so in place of its rule."""
    if not kept:
        rule = REMOVED
    else:
        rule = "" if job is None else _rule(job, names, shared)
    return {
        "key": key,
        "name": name if job is None else job.name,
        "on": kept and job is not None and job.on,
        "rule": rule,
        "pieces": pieces,
    }


def piece_state(entry: today.Entry) -> str:
    """The state an entry's piece shows: its run's, or its plan item's when there is no run or
    the plan ends a run that still waits, so the symbol says what the words say."""
    run, item = entry.run, entry.item
    if run is not None and not _waits_but_the_plan_ends_it(run, item):
        return run.state.value
    assert item is not None  # an entry is a run, a plan item, or both
    return item.state


def _piece(entry: today.Entry, marks: list[Mark]) -> dict[str, Any]:
    state = piece_state(entry)
    words = entry.row.what
    when = f", {entry.row.time}" if entry.row.time else ""
    label_at: Moment = None
    if marks:
        _, start, end = marks[-1]
        label_at = start if end is None else end
    return {
        "run": None if entry.run is None else entry.run.id,
        "state": state,
        "symbol": SYMBOLS[state],
        "words": words,
        "tip": f"{entry.job}{when}: {words}",
        "marks": [{"look": look, "start": _text(s), "end": _text(e)} for look, s, e in marks],
        "label_at": _text(label_at),
    }


def _movable(
    state: State | None, key: str, now: datetime, tz: tzinfo
) -> Mapping[datetime, datetime]:
    """The slots of the job's runs that can be moved, each with the moment its run would start,
    as the rules say: those still to come today (`rules.runs_to_come_today`), worked out once and
    only for a job that starts at set times, which is the one `rules.move_refusal` lets move when
    it has a run left. Empty for any other job, and on a day other than today, which has no
    state."""
    if state is None:
        return {}
    job = state.jobs.get(key)
    if job is None or not isinstance(job.start, At):
        return {}
    return rules.runs_to_come_today(state, key, now, tz)


def _drag(
    entry: today.Entry,
    job: Job | None,
    names: Mapping[str, str],
    movable: Mapping[datetime, datetime],
    earliest: str | None,
) -> dict[str, Any]:
    """`drag` when the piece can be dragged to a new time: the slot a move or a new time from now
    on takes it from (for a run moved today, its first time, not its new one), the moment its run
    would now start (`at`: its new time, for a run moved today), the earliest time it may go to
    (None only on a day other than today, which has nothing `movable`), and the step its new time
    goes in (`rules.NEW_TIME_STEP_MIN`, in seconds). Else `no_drag`, the sentence that says why
    not. A run that has ended, is running or waits cannot be moved; a run still to come can be
    when the job starts at set times and its slot is one the rules can move (`movable`)."""
    run, item = entry.run, entry.item
    if run is not None:
        if run.state not in ACTIVE:
            return {"no_drag": ALREADY_DONE}
        return {"no_drag": ALREADY_RUNNING if run.state is RunState.RUNNING else ALREADY_DUE}
    rule = None if job is None else job.start
    if isinstance(rule, After):
        return {"no_drag": FOLLOWS.format(name=names.get(rule.job, rule.job))}
    if isinstance(rule, Every):
        return {"no_drag": REPEATS}
    if item is not None and item.slot is not None and item.slot in movable:
        at = to_text(movable[item.slot])
        step_s = rules.NEW_TIME_STEP_MIN * 60
        return {
            "drag": {"from_at": to_text(item.slot), "at": at, "min_at": earliest, "step_s": step_s}
        }
    return {"no_drag": TIME_PASSED}


# ---------------------------------------------------------------- marks


def _marks(
    conn: sqlite3.Connection, entry: today.Entry, job: Job | None, now: datetime
) -> list[Mark]:
    """What to draw for one entry: what its run did, then what the plan expects of it."""
    run, item = entry.run, entry.item
    if run is None:
        # It ends in the plan without starting (skipped, missed): drawn as one that ended so.
        if item is not None and item.due is not None and _ends_unstarted(item):
            return [("none", item.due, None)]
        return _to_start(item, job)
    if run.started_at is None:
        if run.state not in ACTIVE or _waits_but_the_plan_ends_it(run, item):
            return [("none", run.due_at, None)]  # it ended without starting
        planned_start = item.start if item is not None else None
        return _wait(run.due_at, planned_start or NOW, now) + _to_start(item, job)

    tries = store.tries(conn, run.id)
    # While the run is running its last try is the current one, even when the runner has written
    # that try's end and the scheduler has not yet ticked: the words say running, so does the bar.
    going = run.state is RunState.RUNNING and bool(tries)
    done = tries[:-1] if going else tries
    marks = _wait(run.due_at, tries[0].started_at if tries else run.started_at, now)
    for number, found in enumerate(done):
        cut = tries[number + 1].started_at if number + 1 < len(tries) else run.ended_at
        marks += _try_marks(found, cut)
    if run.state is RunState.RUNNING:
        marks.append(("run", tries[-1].started_at if going else run.started_at, NOW))
        if item is not None and item.end is not None and item.note not in _NO_EXPECTED_END:
            marks.append(("expected", NOW, item.end))
    elif run.state is RunState.RETRYING:
        if run.retry_at is not None:
            marks.append(("planned", run.retry_at, None))
    elif run.state in _IN_LINE:  # put back in line after an interruption
        marks += _to_start(item, job)
    return marks


def _ends_unstarted(item: forecast.PlanItem) -> bool:
    """The plan ends the run without a start: skipped, stopped or missed. A planned run with no
    start is not one: the plan cannot say when it starts."""
    return item.start is None and item.state != forecast.PLANNED and item.state not in _GOING


def _waits_but_the_plan_ends_it(run: Run, item: forecast.PlanItem | None) -> bool:
    """A run that never started and still waits in the database, whose plan item ends it without
    a start. With no scheduler running a request is answered at once and nothing ticks, so the
    database can still say waiting for a run the plan's first tick stops or skips. It is drawn
    as the plan has it: as a run that ended without starting."""
    return (
        run.started_at is None
        and run.state in ACTIVE
        and item is not None
        and _ends_unstarted(item)
    )


def _wait(due: datetime, start: datetime | str, now: datetime) -> list[Mark]:
    """The wait from the due time to the start (a moment, or "now"), when long enough to show."""
    if _at(start, now) - due < timedelta(seconds=WAIT_SHOWN_S):
        return []
    return [("wait", due, start)]


def _try_marks(found: Try, cut: datetime | None) -> list[Mark]:
    """A try that ended, by its result; "not yet" is a point at its start. A try with no end was
    cut off when its runner was gone: bad up to `cut`, the next try's start or the run's end."""
    if found.ended_at is None:
        return [] if cut is None else [("bad", found.started_at, cut)]
    if found.result == RunState.NOT_YET.value:
        return [("not_yet", found.started_at, None)]
    look = _TRY_LOOKS.get(found.result or "")
    return [] if look is None else [(look, found.started_at, found.ended_at)]


def _to_start(item: forecast.PlanItem | None, job: Job | None) -> list[Mark]:
    """A run still to start: planned from the plan's start to its end (none when there is no
    estimate), or a point at the start for a job the plan expects to say "not yet". Nothing when
    the plan gives it no start."""
    if item is None or item.start is None:
        return []
    if job is not None and forecast.expected_exit_code(job) != 0:
        return [("not_yet_planned", item.start, None)]
    return [("planned", item.start, item.end)]


def _at(moment: datetime | str, now: datetime) -> datetime:
    return moment if isinstance(moment, datetime) else now


def _text(moment: Moment) -> str | None:
    return to_text(moment) if isinstance(moment, datetime) else moment


# ---------------------------------------------------------------- ranges


def _ranges(shown_day: date, tz: tzinfo, moments: list[datetime]) -> list[dict[str, Any]]:
    """The busy hours, when there is anything to show, and the whole day.

    The busy range runs from the hour that holds the earliest moment to one hour after the hour
    boundary at or after the latest, widened to 8 hours (later first, then earlier) and kept
    inside the day."""
    start, end = times.day_bounds(shown_day, tz)
    hours = _hours(start, end, tz)
    whole = _range("day", "Whole day", hours, tz)
    if not moments:
        return [whole]
    last_hour = len(hours) - 1
    first = max(bisect.bisect_right(hours, min(moments)) - 1, 0)
    last = min(bisect.bisect_left(hours, max(moments)) + 1, last_hour)
    if last - first < _BUSY_HOURS:
        last = min(first + _BUSY_HOURS, last_hour)
        first = max(last - _BUSY_HOURS, 0)
    busy = hours[first : last + 1]
    label = f"{_hour(busy[0], tz)} to {_hour(busy[-1], tz)}"
    return [_range("busy", label, busy, tz), whole]


def _hours(start: datetime, end: datetime, tz: tzinfo) -> list[datetime]:
    """Every local hour boundary from `start` to `end`, both included. On a day of 23 or 25
    hours there are 24 or 26."""
    found = []
    moment = start
    while moment <= end:
        if moment.astimezone(tz).minute == 0:
            found.append(moment)
        moment += _STEP
    return found


def _range(name: str, label: str, hours: list[datetime], tz: tzinfo) -> dict[str, Any]:
    return {
        "id": name,
        "label": label,
        "start": to_text(hours[0]),
        "end": to_text(hours[-1]),
        "ticks": [{"at": to_text(hour), "label": _hour(hour, tz)} for hour in hours],
    }


def _hour(moment: datetime, tz: tzinfo) -> str:
    hour = moment.astimezone(tz).hour
    return f"{hour % 12 or 12} {'AM' if hour < 12 else 'PM'}"


# ---------------------------------------------------------------- the header


def _day(shown_day: date) -> dict[str, str]:
    return {"day": shown_day.isoformat(), "title": show_day(shown_day)}


def _eye_and_summary(
    conn: sqlite3.Connection,
    now: datetime,
    tz: tzinfo,
    shown: today.Shown,
    state: State | None,
    carried: list[tuple[Run, str]],
) -> tuple[str, str]:
    """The eye and the summary of the day `shown`. `state` is today's, and None for an earlier
    day; `carried` is what `today.carried_over` found, none for an earlier day."""
    is_today = state is not None
    running, waiting = today.counts(state.runs) if state is not None else (0, 0)
    eye = _eye(conn, now, shown, state, is_today, running + waiting, bool(carried))
    return eye, _summary(shown, is_today, running, waiting, tz)


def _summary(shown: today.Shown, is_today: bool, running: int, waiting: int, tz: tzinfo) -> str:
    if not is_today:
        counted = Counter(entry.run.state for entry in shown.entries if entry.run is not None)
        return ", ".join(f"{counted[s]} {WORDS[s]}" for s in WORDS if counted[s]) or "no runs"
    counts = f"{running} running, {waiting} waiting" if running or waiting else "nothing running"
    if shown.plan_failed:  # nothing is known of what comes: the PLAN_FAILED notice says why
        return counts
    items = [entry.item for entry in shown.entries if entry.item is not None]
    if running or waiting:
        timed = [item for item in items if item.start is not None]
        # A run past its expected end has an end in the plan only so that what follows can be
        # planned: it is no estimate of when it ends.
        ends = [
            item.end
            for item in timed
            if item.end is not None and item.note != forecast.LONGER_THAN_USUAL
        ]
        if timed and len(ends) == len(timed):
            return f"{counts}, all done by about {show_time(max(ends), tz)}"
        return f"{counts}, no estimate yet for when all is done"
    for entry in shown.entries:
        item = entry.item
        if item is not None and item.state == forecast.PLANNED and item.start is not None:
            return f"nothing running, next: {entry.job} at {show_time(item.start, tz)}"
    return "nothing running, nothing more today"


def _eye(
    conn: sqlite3.Connection,
    now: datetime,
    shown: today.Shown,
    state: State | None,
    is_today: bool,
    going: int,
    carried: bool,
) -> str:
    """bad: today, the scheduler is not running; or a job's latest ended run due that day failed,
    timed out, was interrupted or missed; or, today only, a job's run that ended last today was
    due on an earlier day and failed, timed out, was interrupted or missed (`carried`, from
    `today.carried_over`: the run stays on its own day's page); or a run is trying again. busy:
    today, a run is running or waiting. Else good."""
    if is_today:
        if not today.scheduler_is_running(conn, now):
            return "bad"
        if carried:
            return "bad"
    latest: dict[str, Run] = {}
    for entry in shown.entries:
        run = entry.run
        if run is None or run.state in ACTIVE:
            continue
        known = latest.get(run.job_key)
        if known is None or (run.due_at, run.id) > (known.due_at, known.id):
            latest[run.job_key] = run
    if any(run.state in _NEEDS_ATTENTION for run in latest.values()):
        return "bad"
    runs = state.runs if state is not None else [e.run for e in shown.entries if e.run is not None]
    if any(run.state is RunState.RETRYING for run in runs):
        return "bad"
    return "busy" if is_today and going else "good"


# ---------------------------------------------------------------- the job list


def _job_list(
    conn: sqlite3.Connection,
    jobs: Mapping[str, Job],
    names: dict[str, str],
    shared: Mapping[str, str | None],
    now: datetime,
    tz: tzinfo,
) -> list[dict[str, Any]]:
    """Each job that is not removed, by name, with its last run and the five days before today,
    each decided by the job's latest run due that day."""
    this_day = times.local_day(now, tz)
    days = [this_day - timedelta(days=n) for n in range(EARLIER_DAYS, 0, -1)]
    latest: dict[tuple[str, date], Run] = {}
    begin, end = times.day_bounds(days[0], tz)[0], times.day_bounds(this_day, tz)[0]
    for run in store.runs_between(conn, begin, end):  # in order of due time: the latest stays
        latest[run.job_key, times.local_day(run.due_at, tz)] = run
    usual = today.usual_lengths(conn, jobs)
    listed = []
    for job in _by_name(jobs.values()):
        length = usual[job.key]
        listed.append(
            {
                "key": job.key,
                "name": job.name,
                "on": job.on,
                "on_words": today.on_words(job),
                "starts": today.start_words(job, names),
                "shares": today.shares_words(job, shared),
                "usual": today.NO_ESTIMATE if length is None else durations.show(length),
                "last": today.last_words(conn, job.key, tz),
                "days": [_on_day(latest.get((job.key, d)), d) for d in days],
            }
        )
    return listed


def _on_day(run: Run | None, shown_day: date) -> dict[str, str]:
    if run is None:
        return {**_day(shown_day), "symbol": NO_RUN, "words": "no run"}
    return {**_day(shown_day), "symbol": SYMBOLS[run.state.value], "words": WORDS[run.state]}
