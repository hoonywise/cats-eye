"""Load and save the state, and everything else the three processes share in the database.

Every writing function takes its own transaction (db.transaction), so call it outside one. The
one exception is `save_state`: the caller holds the transaction, so that loading the state,
running the rules and saving what changed happen as one step."""

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, fields, replace
from datetime import datetime
from typing import Any

from cats_eye import db, jobsfile
from cats_eye.clock import from_text, to_text
from cats_eye.model import (
    ACTIVE,
    Change,
    Job,
    Request,
    Run,
    RunState,
    State,
    Try,
)


@dataclass(frozen=True)
class Heartbeat:
    part: str
    pid: int
    started_at: datetime
    beat_at: datetime


def beat(conn: sqlite3.Connection, part: str, pid: int, now: datetime) -> None:
    """Record that a part is alive. Its start moment is kept while the process is the same one."""
    with db.transaction(conn):
        conn.execute(
            "INSERT INTO heartbeats (part, pid, started_at, beat_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(part) DO UPDATE SET "
            "started_at = CASE WHEN heartbeats.pid = excluded.pid "
            "THEN heartbeats.started_at ELSE excluded.started_at END, "
            "pid = excluded.pid, beat_at = excluded.beat_at",
            (part, pid, to_text(now), to_text(now)),
        )


def heartbeat(conn: sqlite3.Connection, part: str) -> Heartbeat | None:
    row = conn.execute("SELECT * FROM heartbeats WHERE part = ?", (part,)).fetchone()
    if row is None:
        return None
    return Heartbeat(
        row["part"], row["pid"], from_text(row["started_at"]), from_text(row["beat_at"])
    )


def get_setting(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return default if row is None else row["value"]


def set_setting(conn: sqlite3.Connection, key: str, value: str | None) -> None:
    """Save a setting; None deletes it."""
    with db.transaction(conn):
        if value is None:
            conn.execute("DELETE FROM settings WHERE key = ?", (key,))
        else:
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )


# ---------------------------------------------------------------- jobs and shared things


def _job(row: sqlite3.Row) -> Job:
    """The job from its spec; the columns win over anything the spec says."""
    job = jobsfile.job_from_dict(row["key"], json.loads(row["spec"]))
    return replace(
        job, name=row["name"], on=bool(row["enabled"]), on_since=from_text(row["on_since"])
    )


def get_job(conn: sqlite3.Connection, key: str) -> Job | None:
    """The job, a removed one too."""
    row = conn.execute("SELECT * FROM jobs WHERE key = ?", (key,)).fetchone()
    return None if row is None else _job(row)


def jobs(conn: sqlite3.Connection) -> dict[str, Job]:
    """The jobs that are not removed, in order of name."""
    rows = conn.execute(
        "SELECT * FROM jobs WHERE removed_at IS NULL ORDER BY lower(name), name, key"
    ).fetchall()
    return {row["key"]: _job(row) for row in rows}


def shared(conn: sqlite3.Connection) -> dict[str, str | None]:
    rows = conn.execute("SELECT key, name FROM shared ORDER BY key").fetchall()
    return {row["key"]: row["name"] for row in rows}


def replace_shared(conn: sqlite3.Connection, things: dict[str, str | None]) -> None:
    with db.transaction(conn):
        conn.execute("DELETE FROM shared")
        conn.executemany("INSERT INTO shared (key, name) VALUES (?, ?)", things.items())


# ---------------------------------------------------------------- runs

_MOMENTS = frozenset(
    {
        "slot",
        "due_at",
        "created_at",
        "started_at",
        "ended_at",
        "check_next_at",
        "check_deadline",
        "retry_at",
        "beat_at",
    }
)
_FLAGS = frozenset(
    {"with_followers", "followers_done", "stop_requested", "late_alerted", "rerun_after_interrupt"}
)
_NEVER_OFF = frozenset({"stop_requested", "late_alerted"})
_RUN_COLUMNS = tuple(f.name for f in fields(Run) if f.name != "id")


def _run_value(run: Run, column: str, real_id: Callable[[int | None], int | None]) -> Any:
    value = getattr(run, column)
    if column in _MOMENTS:
        return None if value is None else to_text(value)
    if column in _FLAGS:
        return int(value)
    if column == "state":
        return value.value
    if column == "holds":
        return json.dumps(list(value))
    if column == "parent_run_id":
        return real_id(value)
    return value


def _run(row: sqlite3.Row) -> Run:
    values: dict[str, Any] = {"id": row["id"]}
    for column in _RUN_COLUMNS:
        value = row[column]
        if column in _MOMENTS:
            value = None if value is None else from_text(value)
        elif column in _FLAGS:
            value = bool(value)
        elif column == "state":
            value = RunState(value)
        elif column == "holds":
            value = tuple(json.loads(value))
        values[column] = value
    return Run(**values)


def get_run(conn: sqlite3.Connection, run_id: int) -> Run | None:
    row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    return None if row is None else _run(row)


def save_run(conn: sqlite3.Connection, run: Run, *, only_if_try: int | None = None) -> bool:
    """Write every field of a stored run; False when nothing was written.

    With `only_if_try`, write only while the stored run is still running that try. A runner that
    stalled, was judged gone and comes back must not overwrite a run that has moved on."""
    # A stop request and a late alert, once made, are never written off by a stale copy.
    sets = ", ".join(
        f"{column} = ({column} OR ?)" if column in _NEVER_OFF else f"{column} = ?"
        for column in _RUN_COLUMNS
    )
    values = [_run_value(run, column, lambda parent: parent) for column in _RUN_COLUMNS]
    where = "id = ?"
    values.append(run.id)
    if only_if_try is not None:
        where += " AND state = 'running' AND tries_used = ?"
        values.append(only_if_try)
    with db.transaction(conn):
        done = conn.execute(f"UPDATE runs SET {sets} WHERE {where}", values)
    return done.rowcount == 1


def beat_run(
    conn: sqlite3.Connection, run_id: int, now: datetime, *, only_if_try: int | None = None
) -> bool:
    """Stamp the run's heartbeat; False when nothing was written.

    With `only_if_try`, write only while the stored run is still running that try, so a runner
    whose run has moved on cannot keep it looking alive."""
    where = "id = ?"
    values: list[object] = [to_text(now), run_id]
    if only_if_try is not None:
        where += " AND state = 'running' AND tries_used = ?"
        values.append(only_if_try)
    with db.transaction(conn):
        done = conn.execute(f"UPDATE runs SET beat_at = ? WHERE {where}", values)
    return done.rowcount == 1


def stop_requested(conn: sqlite3.Connection, run_id: int) -> bool:
    row = conn.execute("SELECT stop_requested FROM runs WHERE id = ?", (run_id,)).fetchone()
    return row is not None and bool(row["stop_requested"])


def runs_between(conn: sqlite3.Connection, start: datetime, end: datetime) -> list[Run]:
    """The runs with start <= due_at < end, by due time."""
    rows = conn.execute(
        "SELECT * FROM runs WHERE due_at >= ? AND due_at < ? ORDER BY due_at, id",
        (to_text(start), to_text(end)),
    )
    return [_run(row) for row in rows]


def recent_runs(conn: sqlite3.Connection, job_key: str, limit: int) -> list[Run]:
    """The job's latest runs by due time, newest first."""
    rows = conn.execute(
        "SELECT * FROM runs WHERE job_key = ? ORDER BY due_at DESC, id DESC LIMIT ?",
        (job_key, limit),
    )
    return [_run(row) for row in rows]


# ---------------------------------------------------------------- tries


def add_try(
    conn: sqlite3.Connection, run_id: int, number: int, started_at: datetime, output: str
) -> int:
    with db.transaction(conn):
        done = conn.execute(
            "INSERT INTO tries (run_id, number, started_at, output) VALUES (?, ?, ?, ?)",
            (run_id, number, to_text(started_at), output),
        )
    assert done.lastrowid is not None
    return done.lastrowid


def end_try(
    conn: sqlite3.Connection,
    try_id: int,
    ended_at: datetime,
    exit_code: int | None,
    result: str,
) -> None:
    with db.transaction(conn):
        conn.execute(
            "UPDATE tries SET ended_at = ?, exit_code = ?, result = ? WHERE id = ?",
            (to_text(ended_at), exit_code, result, try_id),
        )


def tries(conn: sqlite3.Connection, run_id: int) -> list[Try]:
    rows = conn.execute("SELECT * FROM tries WHERE run_id = ? ORDER BY number", (run_id,))
    return [
        Try(
            row["id"],
            row["run_id"],
            row["number"],
            from_text(row["started_at"]),
            None if row["ended_at"] is None else from_text(row["ended_at"]),
            row["exit_code"],
            row["result"],
            row["output"],
        )
        for row in rows
    ]


def success_lengths(conn: sqlite3.Connection, job_key: str, limit: int = 10) -> list[int]:
    """Whole seconds the job's newest successful tries took, newest first."""
    rows = conn.execute(
        "SELECT t.started_at, t.ended_at FROM tries t JOIN runs r ON r.id = t.run_id "
        "WHERE r.job_key = ? AND t.result = 'succeeded' AND t.ended_at IS NOT NULL "
        "ORDER BY t.ended_at DESC, t.id DESC LIMIT ?",
        (job_key, limit),
    )
    return [
        int((from_text(row["ended_at"]) - from_text(row["started_at"])).total_seconds())
        for row in rows
    ]


# ---------------------------------------------------------------- requests


def add_request(conn: sqlite3.Connection, req: Request, now: datetime) -> int:
    with db.transaction(conn):
        done = conn.execute(
            "INSERT INTO requests (created_at, kind, job_key, args) VALUES (?, ?, ?, ?)",
            (to_text(now), req.kind, req.job_key, json.dumps(dict(req.args))),
        )
    assert done.lastrowid is not None
    return done.lastrowid


def pending_requests(conn: sqlite3.Connection) -> list[tuple[int, Request]]:
    """The requests nobody has answered yet, oldest first."""
    rows = conn.execute("SELECT * FROM requests WHERE state = 'new' ORDER BY created_at, id")
    return [
        (row["id"], Request(row["kind"], row["job_key"], json.loads(row["args"]))) for row in rows
    ]


def finish_request(
    conn: sqlite3.Connection, request_id: int, refusal: str | None, now: datetime
) -> None:
    """Answer a request: done, or refused with the reason. A cancelled request stays cancelled."""
    state = "done" if refusal is None else "refused"
    with db.transaction(conn):
        conn.execute(
            "UPDATE requests SET state = ?, reason = ?, done_at = ? WHERE id = ? AND state = 'new'",
            (state, refusal, to_text(now), request_id),
        )


def request_result(conn: sqlite3.Connection, request_id: int) -> tuple[str, str | None]:
    """The state (new, done, refused or cancelled) and the reason."""
    row = conn.execute("SELECT state, reason FROM requests WHERE id = ?", (request_id,)).fetchone()
    if row is None:
        raise KeyError(request_id)
    return row["state"], row["reason"]


def cancel_request(conn: sqlite3.Connection, request_id: int) -> bool:
    """Cancel a request that is still new; False when it was already answered."""
    with db.transaction(conn):
        done = conn.execute(
            "UPDATE requests SET state = 'cancelled' WHERE id = ? AND state = 'new'",
            (request_id,),
        )
    return done.rowcount == 1


# ---------------------------------------------------------------- the whole state


def _change(row: sqlite3.Row) -> Change:
    return Change(
        row["id"],
        row["job_key"],
        row["kind"],
        None if row["slot"] is None else from_text(row["slot"]),
        None if row["new_due_at"] is None else from_text(row["new_due_at"]),
        from_text(row["expires_at"]),
        bool(row["used"]),
    )


def _scheduled_through(conn: sqlite3.Connection, default: datetime) -> datetime:
    text = get_setting(conn, "scheduled_through")
    return default if text is None else from_text(text)


def load_state(
    conn: sqlite3.Connection, awake_since: datetime, *, now: datetime | None = None
) -> State:
    """The jobs, the changes and the runs the rules need: those still active, those whose jobs
    after it are not yet handled, and those whose slot is later than `scheduled_through` or
    `now`, whichever is earlier. `now` is `awake_since` unless given: the scheduler, awake
    since long before, gives it.

    After the clock was set back, `now` is the earlier: the runs made while the clock was ahead
    are given too, so no rule takes their slots as still to come."""
    through = _scheduled_through(conn, awake_since)
    since = min(through, now or awake_since)
    active = ", ".join(f"'{state.value}'" for state in sorted(ACTIVE))
    rows = conn.execute(
        f"SELECT * FROM runs WHERE state IN ({active}) OR followers_done = 0 "
        "OR slot > ? ORDER BY id",
        (to_text(since),),
    )
    changes = conn.execute("SELECT * FROM changes ORDER BY id")
    return State(
        jobs(conn),
        tuple(_run(row) for row in rows),
        tuple(_change(row) for row in changes),
        through,
        awake_since,
    )


def _save_job(conn: sqlite3.Connection, job: Job, now: datetime) -> None:
    conn.execute(
        "INSERT INTO jobs (key, name, enabled, on_since, spec, removed_at) "
        "VALUES (?, ?, ?, ?, ?, NULL) ON CONFLICT(key) DO UPDATE SET name = excluded.name, "
        "enabled = excluded.enabled, on_since = excluded.on_since, spec = excluded.spec, "
        "removed_at = NULL",
        (
            job.key,
            job.name,
            int(job.on),
            to_text(job.on_since or now),
            json.dumps(jobsfile.job_to_dict(job)),
        ),
    )


def _write_run(
    conn: sqlite3.Connection,
    run: Run,
    previous: Run | None,
    real_id: Callable[[int | None], int | None],
) -> None:
    """Update the columns that differ from `previous`, so a field another process changed in
    the meantime (a stop request, a heartbeat) is not overwritten with an old value."""
    columns = [
        column
        for column in _RUN_COLUMNS
        if previous is None or getattr(run, column) != getattr(previous, column)
    ]
    if not columns:
        return
    sets = ", ".join(f"{column} = ?" for column in columns)
    values = [_run_value(run, column, real_id) for column in columns]
    conn.execute(f"UPDATE runs SET {sets} WHERE id = ?", (*values, run.id))


def save_state(
    conn: sqlite3.Connection, before: State, after: State, now: datetime
) -> dict[int, int]:
    """Write what differs between `before` and `after`; the caller holds the transaction.

    Returns the real id of each run that came with a negative one and was saved (a change is
    never referred to by its temporary id). A run is never deleted.
    A job that is only in `before` is marked removed, and keeps its row for its history.

    A new run whose job already has a run for its slot is left unsaved, and so is each new run
    made for the jobs after it: two runs for one slot must never be, and one such run must not
    undo the whole save. Neither has an id here; what else changed is saved as given, including
    a change the rules marked used when they made that run.
    """
    for key, job in after.jobs.items():
        if before.jobs.get(key) != job:
            _save_job(conn, job, now)
    for key in before.jobs.keys() - after.jobs.keys():
        conn.execute("UPDATE jobs SET removed_at = ? WHERE key = ?", (to_text(now), key))

    ids: dict[int, int] = {}
    unsaved: set[int] = set()
    old_runs = {run.id: run for run in before.runs}
    new_runs = [run for run in after.runs if run.id < 0]
    names = ", ".join(_RUN_COLUMNS)
    marks = ", ".join("?" for _ in _RUN_COLUMNS)
    for run in new_runs:  # a parent is pointed at its real id once every new run has one
        if run.parent_run_id in unsaved:  # a run is made after its parent, so comes after it
            unsaved.add(run.id)
            continue
        values = [_run_value(run, column, lambda _: None) for column in _RUN_COLUMNS]
        done = conn.execute(
            f"INSERT INTO runs ({names}) VALUES ({marks}) "
            "ON CONFLICT (job_key, slot) WHERE slot IS NOT NULL DO NOTHING",
            values,
        )
        if done.rowcount == 0:  # its job already has a run for that slot
            unsaved.add(run.id)
            continue
        assert done.lastrowid is not None
        ids[run.id] = done.lastrowid

    def real(parent: int | None) -> int | None:
        return ids.get(parent, parent) if parent is not None else None

    for run in new_runs:
        if run.id in ids and run.parent_run_id is not None:
            conn.execute(
                "UPDATE runs SET parent_run_id = ? WHERE id = ?",
                (real(run.parent_run_id), ids[run.id]),
            )
    for run in after.runs:
        if run.id > 0:
            _write_run(conn, run, old_runs.get(run.id), real)

    old_changes = {change.id: change for change in before.changes}
    for change in after.changes:
        if change.id < 0:
            conn.execute(
                "INSERT INTO changes (job_key, kind, slot, new_due_at, expires_at, used) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                _change_values(change),
            )
        elif old_changes.get(change.id) != change:
            conn.execute(
                "UPDATE changes SET job_key = ?, kind = ?, slot = ?, new_due_at = ?, "
                "expires_at = ?, used = ? WHERE id = ?",
                (*_change_values(change), change.id),
            )
    for gone in old_changes.keys() - {change.id for change in after.changes}:
        conn.execute("DELETE FROM changes WHERE id = ?", (gone,))

    if after.scheduled_through != before.scheduled_through:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES ('scheduled_through', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (to_text(after.scheduled_through),),
        )
    return ids


def _change_values(change: Change) -> tuple[Any, ...]:
    return (
        change.job_key,
        change.kind,
        None if change.slot is None else to_text(change.slot),
        None if change.new_due_at is None else to_text(change.new_due_at),
        to_text(change.expires_at),
        int(change.used),
    )
