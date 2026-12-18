"""Load and save the state, and everything else the three processes share in the database; and
the daily clean-up of what is past its time, run output included.

Every writing function takes its own transaction (db.transaction), so call it outside one. The
one exception is `save_state`: the caller holds the transaction, so that loading the state,
running the rules and saving what changed happen as one step. Several reads that must agree go
inside `one_reading`."""

import json
import logging
import os
import shutil
import sqlite3
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, fields, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from cats_eye import db, durations, jobsfile, paths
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

if TYPE_CHECKING:  # stored_secrets imports this module, so `Secret` is imported where it is used
    from cats_eye.connections import Connection
    from cats_eye.stored_secrets import Given, Secret

_log = logging.getLogger("cats_eye.scheduler")  # clean_up runs in the scheduler, so its log


@contextmanager
def one_reading(conn: sqlite3.Connection) -> Iterator[None]:
    """Every read inside sees the database at one moment: one read transaction, ended without
    writing anything, also when the block raises. Nothing inside may write. Inside a transaction
    that is already open it joins that one, which its owner ends."""
    if conn.in_transaction:
        yield
        return
    conn.execute("BEGIN")
    try:
        yield
    finally:
        if conn.in_transaction:
            conn.execute("ROLLBACK")


@dataclass(frozen=True)
class Heartbeat:
    part: str
    pid: int
    started_at: datetime
    beat_at: datetime


def beat(
    conn: sqlite3.Connection, part: str, pid: int, now: datetime, *, started_at: datetime
) -> None:
    """Record that a part is alive. `started_at` is the part's own start moment: a pid alone does
    not name a process, because a new process can get an old one's pid, but a pid with its start
    moment does."""
    with db.transaction(conn):
        conn.execute(
            "INSERT INTO heartbeats (part, pid, started_at, beat_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(part) DO UPDATE SET "
            "pid = excluded.pid, started_at = excluded.started_at, beat_at = excluded.beat_at",
            (part, pid, to_text(started_at), to_text(now)),
        )


def clear_heartbeat(conn: sqlite3.Connection, part: str) -> None:
    """Forget a part's heartbeat, so a part that stopped on purpose no longer looks alive."""
    with db.transaction(conn):
        conn.execute("DELETE FROM heartbeats WHERE part = ?", (part,))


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
        job,
        name=row["name"],
        on=bool(row["enabled"]),
        on_since=from_text(row["on_since"]),
        changed_on_page=bool(row["changed_on_page"]),
    )


def get_job(conn: sqlite3.Connection, key: str) -> Job | None:
    """The job, a removed one too."""
    row = conn.execute("SELECT * FROM jobs WHERE key = ?", (key,)).fetchone()
    return None if row is None else _job(row)


def removed_at(conn: sqlite3.Connection, key: str) -> datetime | None:
    """When the job was removed; None for a job that is not removed, or no such job."""
    row = conn.execute("SELECT removed_at FROM jobs WHERE key = ?", (key,)).fetchone()
    return None if row is None or row["removed_at"] is None else from_text(row["removed_at"])


def jobs(conn: sqlite3.Connection) -> dict[str, Job]:
    """The jobs that are not removed, in order of name."""
    rows = conn.execute(
        "SELECT * FROM jobs WHERE removed_at IS NULL ORDER BY lower(name), name, key"
    ).fetchall()
    return {row["key"]: _job(row) for row in rows}


def job_keys(conn: sqlite3.Connection) -> set[str]:
    """The key of every job there has been, removed ones too: their runs are kept under it."""
    return {row["key"] for row in conn.execute("SELECT key FROM jobs")}


def shared(conn: sqlite3.Connection) -> dict[str, str | None]:
    rows = conn.execute("SELECT key, name FROM shared ORDER BY key").fetchall()
    return {row["key"]: row["name"] for row in rows}


def replace_shared(conn: sqlite3.Connection, things: dict[str, str | None]) -> None:
    with db.transaction(conn):
        conn.execute("DELETE FROM shared")
        conn.executemany("INSERT INTO shared (key, name) VALUES (?, ?)", things.items())


def add_shared(conn: sqlite3.Connection, keys: Iterable[str]) -> None:
    """Add the keys that are not there yet, with no name; those there keep theirs."""
    with db.transaction(conn):
        conn.executemany(
            "INSERT INTO shared (key, name) VALUES (?, NULL) ON CONFLICT(key) DO NOTHING",
            [(key,) for key in keys],
        )


# ---------------------------------------------------------------- stored secrets


def stored_secrets(conn: sqlite3.Connection) -> "dict[str, Secret]":
    """The stored secrets, in order of name. A value is never in the database: only whether a copy
    is kept in the password store, and the file and key to read."""
    from cats_eye.stored_secrets import Secret

    rows = conn.execute("SELECT * FROM stored_secrets ORDER BY name").fetchall()
    return {
        row["name"]: Secret(row["name"], bool(row["keep"]), row["file"], row["file_key"])
        for row in rows
    }


def put_stored_secret(conn: sqlite3.Connection, secret: "Secret") -> None:
    """Add the stored secret, or replace the one of that name."""
    with db.transaction(conn):
        conn.execute(
            "INSERT INTO stored_secrets (name, keep, file, file_key) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET keep = excluded.keep, file = excluded.file, "
            "file_key = excluded.file_key",
            (secret.name, int(secret.keep), secret.file, secret.file_key),
        )


def delete_stored_secret(conn: sqlite3.Connection, name: str) -> None:
    with db.transaction(conn):
        conn.execute("DELETE FROM stored_secrets WHERE name = ?", (name,))


# ---------------------------------------------------------------- database connections


def connections(conn: sqlite3.Connection) -> "dict[str, Connection]":
    """The database connections, in order of name. A password is never in the database: only the
    name of a stored secret."""
    from cats_eye.connections import from_spec

    rows = conn.execute("SELECT name, spec FROM connections ORDER BY name").fetchall()
    return {row["name"]: from_spec(row["name"], json.loads(row["spec"])) for row in rows}


def put_connection(conn: sqlite3.Connection, c: "Connection") -> None:
    """Add the connection, or replace the one of that name."""
    from cats_eye.connections import to_spec

    with db.transaction(conn):
        conn.execute(
            "INSERT INTO connections (name, spec) VALUES (?, ?) "
            "ON CONFLICT(name) DO UPDATE SET spec = excluded.spec",
            (c.name, json.dumps(to_spec(c))),
        )


def delete_connection(conn: sqlite3.Connection, name: str) -> None:
    with db.transaction(conn):
        conn.execute("DELETE FROM connections WHERE name = ?", (name,))


@dataclass(frozen=True)
class Use:
    """Where one entry of a job's secrets came from at its latest start: names, the source word
    (`stored_secrets.KEPT`, `FILE`, `NONE` or `UNKNOWN`) and the reason a source gave nothing.
    Never a value."""

    env_name: str
    secret: str
    source: str
    reason: str | None
    at: datetime
    run_id: int | None


def record_secret_uses(
    conn: sqlite3.Connection,
    job_key: str,
    given: "Sequence[Given]",
    at: datetime,
    run_id: int | None,
    *,
    wanted: Collection[str] | None = None,
) -> None:
    """Replace the job's record of the names in `given` with what this start gave, in one
    transaction. The record of its other names the job still wants (`wanted`, the names its
    starts look up: `sql_launch.wanted_names`) is left as it is: a job's command is given its own
    secrets and its query check its connection's password, and an ask must not wipe the record
    of the job's last start. The record of a name it no longer wants is dropped, so a name put
    back later brings back no notice of an old start. With no `wanted`, only the names in
    `given` are touched."""
    with db.transaction(conn):
        if wanted is not None:
            kept = {*wanted, *(one.env_name for one in given)}
            recorded = conn.execute(
                "SELECT env_name FROM secret_uses WHERE job_key = ?", (job_key,)
            ).fetchall()
            conn.executemany(
                "DELETE FROM secret_uses WHERE job_key = ? AND env_name = ?",
                [(job_key, row["env_name"]) for row in recorded if row["env_name"] not in kept],
            )
        conn.executemany(
            "DELETE FROM secret_uses WHERE job_key = ? AND env_name = ?",
            [(job_key, one.env_name) for one in given],
        )
        conn.executemany(
            "INSERT INTO secret_uses (job_key, env_name, secret, source, reason, at, run_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (job_key, one.env_name, one.secret, one.source, one.reason, to_text(at), run_id)
                for one in given
            ],
        )


def secret_uses(conn: sqlite3.Connection) -> dict[str, list[Use]]:
    """Each job's record, by job key, in the order it was written."""
    uses: dict[str, list[Use]] = {}
    for row in conn.execute("SELECT * FROM secret_uses ORDER BY job_key, rowid"):
        uses.setdefault(row["job_key"], []).append(
            Use(
                row["env_name"],
                row["secret"],
                row["source"],
                row["reason"],
                from_text(row["at"]),
                row["run_id"],
            )
        )
    return uses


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


class JobAtTurnUnreadable(Exception):
    """The job a run kept at its turn cannot be read: its text is not what `keep_job_at_turn`
    writes, or it no longer reads as a job. It is never taken for the job as it is now."""


def keep_job_at_turn(conn: sqlite3.Connection, run_id: int, job: Job) -> None:
    """Keep on the run the job as it is when the run takes its turn: the job its runner runs, and
    the one the shares it holds came from. The scheduler keeps it in the transaction that saves
    the run as running, so no runner reads a running run without it, and afresh at each turn.

    As JSON: the job's entry as the jobs table keeps it (`jobsfile.job_to_dict`), with what that
    table keeps in columns of its own and the entry leaves out."""
    text = json.dumps(
        {
            "job": jobsfile.job_to_dict(job),
            "on_since": None if job.on_since is None else to_text(job.on_since),
            "changed_on_page": job.changed_on_page,
        }
    )
    with db.transaction(conn):
        conn.execute("UPDATE runs SET job_at_turn = ? WHERE id = ?", (text, run_id))


def job_at_turn(conn: sqlite3.Connection, run: Run) -> Job | None:
    """The job as it was when the run last took its turn (`keep_job_at_turn`). A run that kept
    none, made before cats-eye kept it, gets its job as it is now (`get_job`): None when there is
    no such job. JobAtTurnUnreadable when the job it kept cannot be read."""
    row = conn.execute("SELECT job_at_turn FROM runs WHERE id = ?", (run.id,)).fetchone()
    text = None if row is None else row["job_at_turn"]
    if text is None:
        return get_job(conn, run.job_key)
    try:
        kept = json.loads(text)
        job = jobsfile.job_from_dict(run.job_key, kept["job"])
        on_since = kept["on_since"]
        return replace(
            job,
            on_since=None if on_since is None else from_text(on_since),
            changed_on_page=bool(kept["changed_on_page"]),
        )
    except (ValueError, TypeError, KeyError, jobsfile.Problems) as error:
        why = f"the job it was given its turn with cannot be read ({type(error).__name__})"
        raise JobAtTurnUnreadable(why) from error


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


def runs_ended_between(conn: sqlite3.Connection, start: datetime, end: datetime) -> list[Run]:
    """The runs with start <= ended_at < end, by end time."""
    rows = conn.execute(
        "SELECT * FROM runs WHERE ended_at >= ? AND ended_at < ? ORDER BY ended_at, id",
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


def _try(row: sqlite3.Row) -> Try:
    return Try(
        row["id"],
        row["run_id"],
        row["number"],
        from_text(row["started_at"]),
        None if row["ended_at"] is None else from_text(row["ended_at"]),
        row["exit_code"],
        row["result"],
        row["output"],
    )


def tries(conn: sqlite3.Connection, run_id: int) -> list[Try]:
    rows = conn.execute("SELECT * FROM tries WHERE run_id = ? ORDER BY number", (run_id,))
    return [_try(row) for row in rows]


def tries_of(conn: sqlite3.Connection, run_ids: Collection[int]) -> dict[int, list[Try]]:
    """The tries of each of the runs, in try order, in one query; a run with no tries has an
    empty list."""
    found: dict[int, list[Try]] = {run_id: [] for run_id in run_ids}
    marks = ", ".join("?" for _ in found)
    rows = conn.execute(
        f"SELECT * FROM tries WHERE run_id IN ({marks}) ORDER BY run_id, number", tuple(found)
    )
    for row in rows:
        found[row["run_id"]].append(_try(row))
    return found


def success_lengths(conn: sqlite3.Connection, job_key: str, limit: int = 10) -> list[int]:
    """Whole seconds the job's newest successful tries took, newest first."""
    rows = conn.execute(
        "SELECT t.started_at, t.ended_at FROM tries t JOIN runs r ON r.id = t.run_id "
        "WHERE r.job_key = ? AND t.result = 'succeeded' AND t.ended_at IS NOT NULL "
        "ORDER BY t.ended_at DESC, t.id DESC LIMIT ?",
        (job_key, limit),
    )
    return [
        durations.between(from_text(row["started_at"]), from_text(row["ended_at"])) for row in rows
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


def cancel_shutdowns_before(conn: sqlite3.Connection, moment: datetime) -> list[int]:
    """Cancel the shutdown requests still new that were made before `moment`; their ids. The
    times are whole seconds, so one made in the same second as `moment` is kept."""
    with db.transaction(conn):
        rows = conn.execute(
            "UPDATE requests SET state = 'cancelled' "
            "WHERE kind = 'shutdown' AND state = 'new' AND created_at < ? RETURNING id",
            (to_text(moment),),
        ).fetchall()
    return [row["id"] for row in rows]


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


def scheduled_through(conn: sqlite3.Connection) -> datetime | None:
    """The moment up to which the rules have made every run that came due; None before the
    first saved tick."""
    text = get_setting(conn, "scheduled_through")
    return None if text is None else from_text(text)


def has_history(conn: sqlite3.Connection) -> bool:
    """True once the scheduler has decided anything: `scheduled_through` is saved or a run
    exists."""
    if scheduled_through(conn) is not None:
        return True
    return conn.execute("SELECT 1 FROM runs LIMIT 1").fetchone() is not None


def _scheduled_through(conn: sqlite3.Connection, default: datetime) -> datetime:
    through = scheduled_through(conn)
    return default if through is None else through


def load_state(
    conn: sqlite3.Connection, awake_since: datetime, *, now: datetime | None = None
) -> State:
    """The jobs, the changes and the runs the rules need: those still active, those whose jobs
    after it are not yet handled, and those whose slot is later than `scheduled_through` or
    `now`, whichever is earlier. `now` is `awake_since` unless given: the scheduler, awake
    since long before, gives it. And the keys of the jobs removed on the page: removed rows
    whose `changed_on_page` is set.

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
    removed = conn.execute(
        "SELECT key FROM jobs WHERE removed_at IS NOT NULL AND changed_on_page = 1"
    )
    return State(
        jobs(conn),
        tuple(_run(row) for row in rows),
        tuple(_change(row) for row in changes),
        through,
        awake_since,
        frozenset(row["key"] for row in removed),
    )


def _save_job(conn: sqlite3.Connection, job: Job, now: datetime) -> None:
    """The job's row. `changed_on_page` is a column, never part of the spec: a jobs file never
    holds it."""
    conn.execute(
        "INSERT INTO jobs (key, name, enabled, on_since, spec, removed_at, changed_on_page) "
        "VALUES (?, ?, ?, ?, ?, NULL, ?) ON CONFLICT(key) DO UPDATE SET name = excluded.name, "
        "enabled = excluded.enabled, on_since = excluded.on_since, spec = excluded.spec, "
        "removed_at = NULL, changed_on_page = excluded.changed_on_page",
        (
            job.key,
            job.name,
            int(job.on),
            to_text(job.on_since or now),
            json.dumps(jobsfile.job_to_dict(job)),
            int(job.changed_on_page),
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
    never referred to by its temporary id). It deletes no run: one that is only in `before` keeps
    its row (only `clean_up` deletes runs, those that ended long ago).
    A job that is only in `before` is marked removed, and keeps its row for its history; the row's
    `changed_on_page` says whether it was removed on the page (its key is in `removed_on_page`),
    and is cleared on a removed row whose key left that set.

    A new run whose job already has a run for its slot is left unsaved, and so is each new run
    made for the jobs after it: two runs for one slot must never be, and one such run must not
    undo the whole save. Neither has an id here; what else changed is saved as given, including
    a change the rules marked used when they made that run.
    """
    for key, job in after.jobs.items():
        if before.jobs.get(key) != job:
            _save_job(conn, job, now)
    for key in before.jobs.keys() - after.jobs.keys():
        conn.execute(
            "UPDATE jobs SET removed_at = ?, changed_on_page = ? WHERE key = ?",
            (to_text(now), int(key in after.removed_on_page), key),
        )
    for key in before.removed_on_page - after.removed_on_page - after.jobs.keys():
        conn.execute(
            "UPDATE jobs SET changed_on_page = 0 WHERE key = ? AND removed_at IS NOT NULL", (key,)
        )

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


# ---------------------------------------------------------------- clean-up

RUNS_KEPT = timedelta(days=90)
OUTPUT_KEPT = timedelta(days=30)
ALERTS_KEPT = timedelta(days=90)
REQUESTS_KEPT = timedelta(days=7)


def clean_up(conn: sqlite3.Connection, home: Path, now: datetime) -> None:
    """Remove what is past its time: the output folder of each run that ended more than 30 days
    ago; each run that ended more than 90 days ago, with its tries; each sent alert made more than
    90 days ago; each request answered or cancelled more than 7 days ago. A run that has not
    ended, an alert not sent and a request still new are never touched.

    A run keeps its row while its output folder is still there, so the folder is tried again
    rather than left with no run to find it by. The newest run keeps its row too: SQLite gives a
    deleted highest id again, and an old alert or folder would then belong to a new run. So does a
    run whose jobs after it are not handled yet: the rules still need it."""
    active = ", ".join(f"'{state.value}'" for state in sorted(ACTIVE))
    old_output = conn.execute(
        f"SELECT id FROM runs WHERE ended_at < ? AND state NOT IN ({active}) ORDER BY id",
        (to_text(now - OUTPUT_KEPT),),
    ).fetchall()
    # Outside the transaction: removing folders can be slow, and must not hold the database.
    gone = [row["id"] for row in old_output if _remove_output(home, row["id"])]
    with db.transaction(conn):
        # `id < newest`: the newest run is never deleted. SQLite gives the next run MAX(id) + 1,
        # so deleting the highest id would hand that id to a new run, and an unsent alert of the
        # old run (alerts_once on kind and run_id) would silently swallow the new run's alert, and
        # an old output folder of that id would be taken as the new run's.
        newest = conn.execute("SELECT MAX(id) FROM runs").fetchone()[0]
        conn.executemany(
            f"DELETE FROM runs WHERE id = ? AND id < ? AND ended_at < ? "
            f"AND state NOT IN ({active}) AND followers_done = 1",
            [(run_id, newest, to_text(now - RUNS_KEPT)) for run_id in gone],
        )
        conn.execute(
            "DELETE FROM alerts WHERE sent_at IS NOT NULL AND created_at < ?",
            (to_text(now - ALERTS_KEPT),),
        )
        # A cancelled request has no done_at: it was cancelled moments after it was made.
        conn.execute(
            "DELETE FROM requests WHERE state != 'new' AND COALESCE(done_at, created_at) < ?",
            (to_text(now - REQUESTS_KEPT),),
        )


def _inside(folder: Path, path: Path) -> bool:
    return path != folder and folder in path.parents


def _remove_output(home: Path, run_id: int) -> bool:
    """Remove `<home>/output/<run_id>`; True when it is not there any more. Nothing outside the
    output folder is ever removed: a link there is removed itself, never what it points to, and a
    folder is removed only when its real path is inside the output folder's real path. A folder
    that cannot be removed is logged and kept."""
    root = (home / "output").resolve()
    path = paths.output_dir(home, run_id)
    entry = path.parent.resolve() / path.name  # the folders above it followed, not the entry
    if not _inside(root, entry):
        _log.warning("the output of run %s is not inside %s, so it was left alone", run_id, root)
        return False
    try:
        if not os.path.lexists(entry):
            return True
        if entry.is_symlink() or entry.is_junction():
            entry.unlink()  # the link only
            return True
        real = entry.resolve()
        if not _inside(root, real):
            _log.warning(
                "the output of run %s is not inside %s, so it was left alone", run_id, root
            )
            return False
        if real.is_dir():
            shutil.rmtree(real)
        else:
            real.unlink()
    except OSError as error:
        _log.warning("the output of run %s could not be removed: %s", run_id, error)
        return False
    return True


def _change_values(change: Change) -> tuple[Any, ...]:
    return (
        change.job_key,
        change.kind,
        None if change.slot is None else to_text(change.slot),
        None if change.new_due_at is None else to_text(change.new_due_at),
        to_text(change.expires_at),
        int(change.used),
    )
