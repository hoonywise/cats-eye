"""What the commands `today`, `jobs list` and `runs` print: the lines, as plain sentences. The
dashboard's day document is made from the same entries (`shown`) and words."""

import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo

from cats_eye import alerts, durations, forecast, mail, rules, sql_launch, store, times
from cats_eye.clock import from_text, show, show_day, show_time
from cats_eye.jobsfile import DAY_NAMES
from cats_eye.keeper import PROBLEM as KEEPER_PROBLEM
from cats_eye.model import (
    ACTIVE,
    ALL_DAYS,
    WORDS,
    After,
    At,
    Every,
    Job,
    Run,
    RunState,
    State,
    Try,
)
from cats_eye.scheduler import CLOCK_PROBLEM, KEEPALIVE_PROBLEM, heartbeat_is_fresh
from cats_eye.scheduler import PROBLEM as SCHEDULER_PROBLEM
from cats_eye.stored_secrets import FILE, NONE, UNKNOWN

NO_ESTIMATE = "no estimate yet"
NO_JOBS = "No jobs are loaded."
CARRIED_STATES = frozenset(
    {RunState.FAILED, RunState.TIMED_OUT, RunState.INTERRUPTED, RunState.MISSED}
)
PLAN_FAILED = "The plan for the rest of the day could not be worked out."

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


@dataclass(frozen=True)
class Row:
    time: str
    job: str
    what: str


@dataclass(frozen=True)
class Entry:
    """One row of the day, with what it was made from: a run, a plan item, or both."""

    job_key: str
    job: str  # the job's name
    moment: datetime | None  # the moment it is shown at; None for a row with no time
    row: Row
    run: Run | None  # the run, when it exists; None for a run the plan makes
    item: forecast.PlanItem | None  # its plan item, for one that is going or still to come


@dataclass(frozen=True)
class Shown:
    entries: tuple[Entry, ...]
    plan_failed: bool  # the plan could not be made; the entries are what has ended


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


def counts(runs: Iterable[Run]) -> tuple[int, int]:
    """How many of the runs are running, and how many are waiting (trying again counts)."""
    states = [run.state for run in runs]
    return (
        sum(1 for state in states if state is RunState.RUNNING),
        sum(1 for state in states if state in rules.WAITING),
    )


def scheduler_is_running(conn: sqlite3.Connection, now: datetime) -> bool:
    beat = store.heartbeat(conn, "scheduler")
    return beat is not None and heartbeat_is_fresh(beat.beat_at, now)


def header(
    conn: sqlite3.Connection,
    now: datetime,
    tz: tzinfo,
    *,
    carried: Sequence[tuple[Run, str]] | None = None,
) -> list[str]:
    """The date and the counts; then, only when true, what needs attention. A run due on an
    earlier day that ended today in a state that needs attention is named: those in `carried`,
    worked out here (`carried_over`) when it is None; the dashboard gives them, none for its
    page of an earlier day."""
    local = now.astimezone(tz)
    running, waiting = counts(store.load_state(conn, now).runs)
    day = f"{_WEEKDAYS[local.weekday()]}, {_MONTHS[local.month - 1]} {local.day}"
    lines = [f"{day}. {running} running, {waiting} waiting."]
    if not scheduler_is_running(conn, now):
        lines.append("The scheduler is not running.")
    for name in (SCHEDULER_PROBLEM, CLOCK_PROBLEM):
        if (problem := store.get_setting(conn, name)) is not None:
            lines.append(_sentence(f"The scheduler reported a problem: {problem}"))
    if (problem := store.get_setting(conn, KEEPER_PROBLEM)) is not None:
        lines.append(_sentence(f"The keep-alive reported a problem: {problem}"))
    if store.get_setting(conn, KEEPALIVE_PROBLEM) is not None:
        lines.append("The keep-alive has stopped checking in.")
    refused = store.get_setting(conn, mail.REFUSED)
    if refused is not None:
        at = store.get_setting(conn, mail.REFUSED_AT)
        when = f" at {_moment(from_text(at), now, tz)}" if at else ""  # it may be days old
        lines.append(
            f"The mail server refused alerts to {refused}{when}. "
            "Check the address: python -m cats_eye mail set"
        )
    unsent, error = alerts.waiting(conn)
    if unsent:
        lines.append(_sentence(alerts.unsent_sentence(unsent, error)))
    if carried is None:
        carried = carried_over(conn, now, tz)
    lines.extend(carried_notice(run, name, tz) for run, name in carried)
    lines.extend(sentence for _, sentence in secret_notices(conn, tz))
    return lines


def carried_over(conn: sqlite3.Connection, now: datetime, tz: tzinfo) -> list[tuple[Run, str]]:
    """(run, job name) for each job whose run that ended last today was due on an earlier day
    and needs attention: failed, timed out, interrupted or missed (the rules end a missed run
    as they make it). A run belongs to the day it is due, so today's timeline does not list it;
    today's eye and notices still weigh it. Any run of the job that ended after it today, due
    on whichever day, settles it, and none that ended before it does. By job name."""
    day_start, day_end = times.day_bounds(times.local_day(now, tz), tz)
    last: dict[str, Run] = {}
    for run in store.runs_ended_between(conn, day_start, day_end):  # by end: the last stays
        last[run.job_key] = run
    name = _Names(conn)
    return sorted(
        (
            (run, name(run.job_key))
            for run in last.values()
            if run.due_at < day_start and run.state in CARRIED_STATES
        ),
        key=lambda p: p[1],
    )


def carried_notice(run: Run, job: str, tz: tzinfo) -> str:
    """The notice for a carried run, a sentence: `Nightly build (due yesterday) failed at 12:40
    AM.` A missed run gives no time, since it ended only when cats-eye saw it was missed:
    `Nightly export (due yesterday) was missed.`"""
    assert run.ended_at is not None
    ended = run.ended_at.astimezone(tz).date()
    due = run.due_at.astimezone(tz).date()
    when = "yesterday" if due == ended - timedelta(days=1) else show_day(due)
    if run.state is RunState.MISSED:
        return f"{job} (due {when}) was missed."
    return _sentence(f"{job} (due {when}) {WORDS[run.state]} at {show_time(run.ended_at, tz)}")


def secret_notices(conn: sqlite3.Connection, tz: tzinfo) -> list[tuple[str, str]]:
    """(job key, sentence) for each job whose latest start gave a secret from other than its
    usual source: the file in place of the kept copy, or nothing at all. A connection's password
    counts as one of its job's secrets (`sql_launch.wanted_names`), and is named by its
    connection. By job name, then in that order. The next start from the usual source clears it;
    a record of a name the job no longer wants is not read."""
    with store.one_reading(conn):
        uses = store.secret_uses(conn)
        defined = store.connections(conn)
        jobs = store.jobs(conn)
    notices: list[tuple[str, str]] = []
    for key, job in jobs.items():
        order = sql_launch.wanted_names(job, defined)
        labels = sql_launch.labels(defined[n] for n in job.connection_names() if n in defined)
        mine = [use for use in uses.get(key, []) if use.env_name in order]
        for use in sorted(mine, key=lambda use: order.index(use.env_name)):
            when = show(use.at, tz)
            if use.source == FILE and use.reason is not None:
                notices.append(
                    (
                        key,
                        f"{job.name} did not get the kept copy of {use.secret} when it last "
                        f"started ({when}); it used the file.",
                    )
                )
            elif use.source in (NONE, UNKNOWN):
                notices.append(
                    (
                        key,
                        f"{job.name} was not given {labels.get(use.env_name, use.env_name)} "
                        f"when it last started ({when}): {use.reason}.",
                    )
                )
    return notices


def shown(
    conn: sqlite3.Connection,
    now: datetime,
    tz: tzinfo,
    day: date | None = None,
    *,
    state: State | None = None,
) -> Shown:
    """The day's entries, each in order of the moment shown (the start, or the due time when
    there is none); an entry with no time comes last, by job name.

    Today (`day` None or the local day of `now`): the runs due today that ended, then the plan
    from now to the end of the local day, made from `state` when given, else from the state in
    the database. When the plan cannot be made (`forecast.PlanTooLong`, or the rules did not
    settle: `rules.DidNotSettle`), only the runs that ended, with `plan_failed`; any other error
    from the plan goes on up.
    An earlier day: the runs due that day and no plan; a run still going says its state.

    Everything is read at one moment (`store.one_reading`), in the caller's transaction when one
    is open: a run that ends meanwhile is neither left out nor shown twice."""
    with store.one_reading(conn):
        return _shown(conn, now, tz, day, state)


def _shown(
    conn: sqlite3.Connection, now: datetime, tz: tzinfo, day: date | None, state: State | None
) -> Shown:
    name = _Names(conn)
    if day is None:
        day = times.local_day(now, tz)
    day_start, day_end = times.day_bounds(day, tz)
    due = store.runs_between(conn, day_start, day_end)
    if day != times.local_day(now, tz):
        found = [_run_entry(run, name(run.job_key), tz) for run in due]
        return Shown(_in_order(found, now), plan_failed=False)
    found = [_run_entry(run, name(run.job_key), tz) for run in due if run.state not in ACTIVE]
    if state is None:
        state = store.load_state(conn, now)
    try:
        plan = plan_of(conn, state, now, tz)
    except (forecast.PlanTooLong, rules.DidNotSettle):
        return Shown(_in_order(found, now), plan_failed=True)
    runs = {run.id: run for run in state.runs}
    for item in plan:
        job = name(item.job_key)
        moment, row = _plan_row(item, job, tz, day)
        run = None if item.run_id is None else runs.get(item.run_id)
        found.append(Entry(item.job_key, job, moment, row, run, item))
    return Shown(_in_order(found, now), plan_failed=False)


def plan_of(
    conn: sqlite3.Connection, state: State, now: datetime, tz: tzinfo
) -> list[forecast.PlanItem]:
    """The plan from `now` to the end of its local day, made from `state` as `shown` makes it:
    each job's usual length from the database, and each running run timed from the start of its
    current try. Raises what `forecast.plan` raises."""
    day_end = times.day_bounds(times.local_day(now, tz), tz)[1]
    started = {
        run.id: tries[-1].started_at
        for run in state.runs
        if run.state is RunState.RUNNING and (tries := store.tries(conn, run.id))
    }
    return forecast.plan(
        state,
        now,
        day_end - timedelta(seconds=1),
        tz,
        usual_lengths(conn, state.jobs),
        running_since=started,
    )


def rows(conn: sqlite3.Connection, now: datetime, tz: tzinfo) -> list[Row]:
    """The rows of today's entries (`shown`)."""
    return [entry.row for entry in shown(conn, now, tz).entries]


def usual_lengths(conn: sqlite3.Connection, jobs: Mapping[str, Job]) -> dict[str, int | None]:
    """Each job's usual length in seconds, from its newest successful tries or its estimate."""
    return {
        key: forecast.usual_length(store.success_lengths(conn, key), job.usual_length_s)
        for key, job in jobs.items()
    }


def _in_order(found: list[Entry], now: datetime) -> tuple[Entry, ...]:
    return tuple(
        sorted(
            found,
            key=lambda e: (e.moment is None, e.moment or now, e.job if e.moment is None else ""),
        )
    )


def _run_entry(run: Run, job: str, tz: tzinfo) -> Entry:
    """A run with no plan item: one that ended, as `_ended_row` words it; one still going (on
    an earlier day) by its state's words, at its start or else its due time."""
    if run.state in ACTIVE:
        moment = run.started_at or run.due_at
        return Entry(
            run.job_key, job, moment, Row(show_time(moment, tz), job, run_words(run)), run, None
        )
    moment, row = _ended_row(run, job, tz)
    return Entry(run.job_key, job, moment, row, run, None)


def run_words(run: Run) -> str:
    """A run in words when there is no plan item for it. One still going: its state. One that
    ended: its state, with the reason when it never started, else with how long it took."""
    words = WORDS[run.state]
    if run.state in ACTIVE:
        return words
    if run.started_at is None:
        return f"{words}: {run.reason}" if run.reason else words
    if run.ended_at is None:
        return words
    length = durations.show(durations.between(run.started_at, run.ended_at))
    return f"{words} ({length})"


def _ended_row(run: Run, job: str, tz: tzinfo) -> tuple[datetime | None, Row]:
    if run.started_at is None:
        return run.due_at, Row(show_time(run.due_at, tz), job, run_words(run))
    if run.ended_at is None:
        return run.started_at, Row(show_time(run.started_at, tz), job, run_words(run))
    span = f"{show_time(run.started_at, tz)} to {show_time(run.ended_at, tz)}"
    return run.started_at, Row(span, job, run_words(run))


def _plan_row(
    item: forecast.PlanItem, job: str, tz: tzinfo, day: date
) -> tuple[datetime | None, Row]:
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
    return moment, Row("" if moment is None else _time_on(moment, day, tz), job, what)


def _time_on(moment: datetime, day: date, tz: tzinfo) -> str:
    """The time of day when `moment` falls on `day`; else with its day: "yesterday, 11:00 PM",
    or the date as `show` writes it when it is older (or later)."""
    local = times.local_day(moment, tz)
    if local == day:
        return show_time(moment, tz)
    if local == day - timedelta(days=1):
        return f"yesterday, {show_time(moment, tz)}"
    return show(moment, tz)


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


def on_words(job: Job) -> str:
    """Whether the job is on, in a word."""
    return "on" if job.on else "off"


def shares_words(job: Job, shared: Mapping[str, str | None]) -> str:
    """What the job shares, in words; nothing when it shares nothing."""
    if not job.shares:
        return ""
    return "shares " + ", ".join(shared.get(key) or key for key in job.shares)


def last_words(conn: sqlite3.Connection, job_key: str, tz: tzinfo) -> str:
    """How the job's run that ended last ended, and when; "never ran" when none has (among
    its newest 10)."""
    ended = [r for r in store.recent_runs(conn, job_key, 10) if r.state not in ACTIVE]
    if not ended:
        return "never ran"
    last = max(ended, key=lambda r: r.ended_at or r.due_at)
    return f"{WORDS[last.state]} {show(last.ended_at or last.due_at, tz)}"


def job_lines(conn: sqlite3.Connection, tz: tzinfo) -> list[str]:
    """One line for each job that is not removed, in order of name."""
    jobs = store.jobs(conn)
    names = {key: job.name for key, job in jobs.items()}
    shared = store.shared(conn)
    usual = usual_lengths(conn, jobs)
    lines: list[str] = []
    for key, job in jobs.items():
        length = usual[key]
        parts = (
            f"{job.name} ({key})",
            on_words(job),
            start_words(job, names),
            shares_words(job, shared),
            NO_ESTIMATE if length is None else durations.show(length),
            last_words(conn, key, tz),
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
    """The exit codes of the failed tries; nothing when no try failed. When every one has a code,
    the codes in the order they first happened (`exit codes 3, 1`); when none has, `no exit code`;
    otherwise each failed try in order (`no exit code, then exit code 1`)."""
    codes = [found.exit_code for found in tries if found.result == "failed"]
    if not codes:
        return ""
    if all(code is None for code in codes):
        return _code_words(None)
    if None in codes:
        return ", then ".join(_code_words(code) for code in codes)
    distinct = list(dict.fromkeys(str(code) for code in codes))
    return ("exit code " if len(distinct) == 1 else "exit codes ") + ", ".join(distinct)


def exit_note(run: Run, tries: Sequence[Try]) -> str:
    """The exit codes of the run's failed tries as `runs` says them after its state: for a failed
    run, `exit_words`; for a run in any other state, `an earlier try failed: <exit_words>`;
    nothing when no try failed."""
    exits = exit_words(tries)
    if not exits or run.state is RunState.FAILED:
        return exits
    return f"an earlier try failed: {exits}"


def try_exit_words(found: Try) -> str:
    """One try's own exit code, whatever its result; `no exit code` for a failed try that has
    none; nothing for any other try that has none, such as one still running, and nothing for a
    try cats-eye ended (timed out, stopped): a code on its row is the kill's, not the job's."""
    if found.result in (RunState.TIMED_OUT.value, RunState.STOPPED.value):
        return ""
    if found.exit_code is None and found.result != "failed":
        return ""
    return _code_words(found.exit_code)


def _code_words(code: int | None) -> str:
    return "no exit code" if code is None else f"exit code {code}"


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
        if note := exit_note(run, tries):
            words += f" ({note})"
        started = f"started {_moment(run.started_at, now, tz)}"
        ended = run.ended_at
        length = "-" if ended is None else durations.show(durations.between(run.started_at, ended))
        output = tries[-1].output if tries else "-"
    parts = [words, f"due {_moment(run.due_at, now, tz)}", started, length, output]
    return "   ".join(parts if job is None else [job, *parts])
