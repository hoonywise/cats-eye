"""What the commands `today`, `jobs list` and `runs` print: the lines, as plain sentences."""

import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta, tzinfo

from cats_eye import alerts, durations, forecast, store, times
from cats_eye.clock import show, show_time
from cats_eye.jobsfile import DAY_NAMES
from cats_eye.keeper import PROBLEM as KEEPER_PROBLEM
from cats_eye.model import ACTIVE, ALL_DAYS, WORDS, After, At, Every, Job, Run, RunState, Try
from cats_eye.scheduler import CLOCK_PROBLEM, KEEPALIVE_PROBLEM, heartbeat_is_fresh
from cats_eye.scheduler import PROBLEM as SCHEDULER_PROBLEM

NO_ESTIMATE = "no estimate yet"
NO_JOBS = "No jobs are loaded."

_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
_WAITING = frozenset({RunState.WAITING_CHECK, RunState.WAITING_TURN, RunState.RETRYING})


@dataclass(frozen=True)
class Row:
    time: str
    job: str
    what: str


def _sentence(text: str) -> str:
    return text if text.endswith(".") else f"{text}."


class _Names:
    """A job's name, from the jobs and, for a removed job, from its row; else its key."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._known = {key: job.name for key, job in store.jobs(conn).items()}

    def __call__(self, key: str) -> str:
        if key not in self._known:
            job = store.get_job(self._conn, key)
            self._known[key] = key if job is None else job.name
        return self._known[key]


# ---------------------------------------------------------------- today


def header(conn: sqlite3.Connection, now: datetime, tz: tzinfo) -> list[str]:
    """The date and the counts; then, only when true, what needs attention."""
    local = now.astimezone(tz)
    active = store.load_state(conn, now).runs
    running = sum(1 for run in active if run.state is RunState.RUNNING)
    waiting = sum(1 for run in active if run.state in _WAITING)
    day = f"{_WEEKDAYS[local.weekday()]}, {_MONTHS[local.month - 1]} {local.day}"
    lines = [f"{day}. {running} running, {waiting} waiting."]
    beat = store.heartbeat(conn, "scheduler")
    if beat is None or not heartbeat_is_fresh(beat.beat_at, now):
        lines.append("The scheduler is not running.")
    for name in (SCHEDULER_PROBLEM, CLOCK_PROBLEM):
        if (problem := store.get_setting(conn, name)) is not None:
            lines.append(_sentence(f"The scheduler reported a problem: {problem}"))
    if (problem := store.get_setting(conn, KEEPER_PROBLEM)) is not None:
        lines.append(_sentence(f"The keep-alive reported a problem: {problem}"))
    if store.get_setting(conn, KEEPALIVE_PROBLEM) is not None:
        lines.append("The keep-alive has stopped checking in.")
    unsent, error = alerts.waiting(conn)
    if unsent:
        lines.append(_sentence(alerts.unsent_sentence(unsent, error)))
    return lines


def rows(conn: sqlite3.Connection, now: datetime, tz: tzinfo) -> list[Row]:
    """The day's runs: those that ended, then the plan from now to the end of the local day, each
    in order of the moment shown (the start, or the due time when there is none); a row with no
    time comes last, by job name."""
    name = _Names(conn)
    day_start, day_end = times.day_bounds(times.local_day(now, tz), tz)
    shown = [
        _ended_row(run, name(run.job_key), tz)
        for run in store.runs_between(conn, day_start, day_end)
        if run.state not in ACTIVE
    ]
    state = store.load_state(conn, now)
    usual = {
        key: forecast.usual_length(store.success_lengths(conn, key), job.usual_length_s)
        for key, job in state.jobs.items()
    }
    started = {
        run.id: tries[-1].started_at
        for run in state.runs
        if run.state is RunState.RUNNING and (tries := store.tries(conn, run.id))
    }
    plan = forecast.plan(
        state, now, day_end - timedelta(seconds=1), tz, usual, running_since=started
    )
    shown += [_plan_row(item, name(item.job_key), tz) for item in plan]
    shown.sort(key=lambda s: (s[0] is None, s[0] or now, s[1].job if s[0] is None else ""))
    return [row for _, row in shown]


def _ended_row(run: Run, job: str, tz: tzinfo) -> tuple[datetime | None, Row]:
    words = WORDS[run.state]
    if run.started_at is None:
        what = f"{words}: {run.reason}" if run.reason else words
        return run.due_at, Row(show_time(run.due_at, tz), job, what)
    if run.ended_at is None:
        return run.started_at, Row(show_time(run.started_at, tz), job, words)
    span = f"{show_time(run.started_at, tz)} to {show_time(run.ended_at, tz)}"
    length = durations.show(max(0, int((run.ended_at - run.started_at).total_seconds())))
    return run.started_at, Row(span, job, f"{words} ({length})")


def _plan_row(item: forecast.PlanItem, job: str, tz: tzinfo) -> tuple[datetime | None, Row]:
    ends = f"ends about {show_time(item.end, tz)}" if item.end else ""
    match item.state:
        case RunState.RUNNING.value:
            if item.note == forecast.BEING_STOPPED:
                what = "running, being stopped"
            elif item.note == forecast.LONGER_THAN_USUAL:
                what = item.note
            elif item.note == forecast.NO_ESTIMATE:
                what = "running, no estimate yet"
            else:
                what = f"running, {ends}" if ends else "running"
            moment = item.start
        case RunState.WAITING_CHECK.value:
            what, moment = WORDS[RunState.WAITING_CHECK], item.due
        case RunState.RETRYING.value:
            what, moment = WORDS[RunState.RETRYING], item.start or item.due
        case forecast.PLANNED:
            if item.start is None:
                what, moment = item.note or forecast.PLANNED, None
            else:
                what = ", ".join(part for part in (forecast.PLANNED, item.note, ends) if part)
                moment = item.start
        case _:  # it ends in the plan without starting
            words = WORDS[RunState(item.state)]
            what, moment = (f"{words}: {item.note}" if item.note else words), item.due
    return moment, Row("" if moment is None else show_time(moment, tz), job, what)


# ---------------------------------------------------------------- jobs list


def _wall(value: time) -> str:
    return show_time(datetime(2000, 1, 1, value.hour, value.minute, tzinfo=UTC), UTC)


def _days(days: frozenset[int]) -> str:
    return "" if days == ALL_DAYS else " on " + " ".join(DAY_NAMES[day] for day in sorted(days))


def start_words(job: Job, names: dict[str, str]) -> str:
    """How the job starts, in words."""
    rule = job.start
    if isinstance(rule, At):
        return "at " + ", ".join(_wall(t) for t in rule.times) + _days(rule.days)
    if isinstance(rule, Every):
        text = f"every {durations.text(rule.minutes * 60)} from {_wall(rule.start)}"
        return text + _days(rule.days) + (", until it succeeds" if rule.until_success else "")
    if isinstance(rule, After):
        return f"after {names.get(rule.job, rule.job)}" + (
            ", either way" if rule.either_way else ""
        )
    return "by hand"


def shares_words(job: Job, shared: Mapping[str, str | None]) -> str:
    """What the job shares, in words; nothing when it shares nothing."""
    if not job.shares:
        return ""
    return "shares " + ", ".join(shared.get(key) or key for key in job.shares)


def job_lines(conn: sqlite3.Connection, tz: tzinfo) -> list[str]:
    """One line for each job that is not removed, in order of name."""
    jobs = store.jobs(conn)
    names = {key: job.name for key, job in jobs.items()}
    shared = store.shared(conn)
    lines: list[str] = []
    for key, job in jobs.items():
        usual = forecast.usual_length(store.success_lengths(conn, key), job.usual_length_s)
        ended = [r for r in store.recent_runs(conn, key, 10) if r.state not in ACTIVE]
        last = "never ran"
        if ended:
            when = ended[0].ended_at or ended[0].due_at
            last = f"{WORDS[ended[0].state]} {show(when, tz)}"
        parts = (
            f"{job.name} ({key})",
            "on" if job.on else "off",
            start_words(job, names),
            shares_words(job, shared),
            NO_ESTIMATE if usual is None else durations.show(usual),
            last,
        )
        lines.append("   ".join(part for part in parts if part))
    return lines


# ---------------------------------------------------------------- runs


def run_lines(
    conn: sqlite3.Connection, now: datetime, tz: tzinfo, job_key: str | None, days: int
) -> list[str]:
    """The runs due in the last `days` local days (today counts as one), newest first, of one job
    or of every job, which then say whose they are."""
    today = times.local_day(now, tz)
    start = times.day_bounds(today - timedelta(days=days - 1), tz)[0]
    end = times.day_bounds(today, tz)[1]
    name = _Names(conn)
    found = [r for r in store.runs_between(conn, start, end) if job_key in (None, r.job_key)]
    return [
        _run_line(conn, run, None if job_key else name(run.job_key), now, tz) for run in found[::-1]
    ]


def exit_words(tries: Sequence[Try]) -> str:
    """The exit codes of the failed tries, in the order they first happened; nothing when no try
    failed."""
    codes: list[str] = []
    for found in tries:
        if found.result == "failed":
            code = "no exit code" if found.exit_code is None else str(found.exit_code)
            if code not in codes:
                codes.append(code)
    if not codes:
        return ""
    if codes == ["no exit code"]:
        return "no exit code"
    return ("exit code " if len(codes) == 1 else "exit codes ") + ", ".join(codes)


def _moment(moment: datetime, now: datetime, tz: tzinfo) -> str:
    """The time, with the day when it is not today."""
    same_day = times.local_day(moment, tz) == times.local_day(now, tz)
    return show_time(moment, tz) if same_day else show(moment, tz)


def _run_line(
    conn: sqlite3.Connection, run: Run, job: str | None, now: datetime, tz: tzinfo
) -> str:
    words = WORDS[run.state]
    if run.started_at is None:
        words = f"{words}: {run.reason}" if run.reason else words
        started, length, output = "never started", "-", "-"
    else:
        tries = store.tries(conn, run.id)
        if exits := exit_words(tries):
            words += (
                f" ({exits})"
                if run.state is RunState.FAILED
                else f" (an earlier try failed: {exits})"
            )
        started = f"started {_moment(run.started_at, now, tz)}"
        ended = run.ended_at
        length = (
            "-" if ended is None else durations.show(int((ended - run.started_at).total_seconds()))
        )
        output = tries[-1].output if tries else "-"
    parts = [words, f"due {_moment(run.due_at, now, tz)}", started, length, output]
    return "   ".join(parts if job is None else [job, *parts])
