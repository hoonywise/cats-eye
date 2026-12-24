"""Open the database and create its tables."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from cats_eye import paths

# Version 1, exactly as part 1 shipped it. Never change it: a database made by it is upgraded by
# the steps after it.
_SCHEMA_V1 = """
CREATE TABLE jobs (key TEXT PRIMARY KEY, name TEXT NOT NULL, enabled INTEGER NOT NULL,
  on_since TEXT NOT NULL, spec TEXT NOT NULL, removed_at TEXT);
CREATE TABLE shared (key TEXT PRIMARY KEY, name TEXT);
CREATE TABLE runs (
  id INTEGER PRIMARY KEY, job_key TEXT NOT NULL, origin TEXT NOT NULL, slot TEXT,
  due_at TEXT NOT NULL,
  state TEXT NOT NULL, reason TEXT, parent_run_id INTEGER,
  with_followers INTEGER NOT NULL DEFAULT 1, followers_done INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL, started_at TEXT, ended_at TEXT, tries_used INTEGER NOT NULL DEFAULT 0,
  check_next_at TEXT, check_deadline TEXT, retry_at TEXT,
  stop_requested INTEGER NOT NULL DEFAULT 0, late_alerted INTEGER NOT NULL DEFAULT 0,
  rerun_after_interrupt INTEGER NOT NULL DEFAULT 0, beat_at TEXT);
CREATE UNIQUE INDEX runs_slot ON runs(job_key, slot) WHERE slot IS NOT NULL;
CREATE INDEX runs_state ON runs(state);
CREATE INDEX runs_due ON runs(due_at);
CREATE TABLE tries (id INTEGER PRIMARY KEY,
  run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE, number INTEGER NOT NULL,
  started_at TEXT NOT NULL, ended_at TEXT, exit_code INTEGER, result TEXT, output TEXT NOT NULL,
  UNIQUE(run_id, number));
CREATE TABLE changes (id INTEGER PRIMARY KEY, job_key TEXT NOT NULL, kind TEXT NOT NULL,
  slot TEXT, new_due_at TEXT, expires_at TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0);
CREATE TABLE requests (id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, kind TEXT NOT NULL,
  job_key TEXT, args TEXT NOT NULL DEFAULT '{}', state TEXT NOT NULL DEFAULT 'new',
  reason TEXT, done_at TEXT);
CREATE TABLE heartbeats (part TEXT PRIMARY KEY, pid INTEGER NOT NULL,
  started_at TEXT NOT NULL, beat_at TEXT NOT NULL);
CREATE TABLE alerts (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, run_id INTEGER, job_key TEXT,
  created_at TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL, sent_at TEXT,
  attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT, next_try_at TEXT);
CREATE UNIQUE INDEX alerts_once ON alerts(kind, run_id) WHERE run_id IS NOT NULL;
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

# Step n brings a database from version n to version n + 1. A schema change adds one step at the
# end; a step already here never changes.
_STEPS: tuple[str, ...] = (
    _SCHEMA_V1,
    # 2: the shared things a running run holds (a JSON list).
    "ALTER TABLE runs ADD COLUMN holds TEXT NOT NULL DEFAULT '[]';",
    # 3: whether a job was last changed on the page (1) or by a jobs file (0); on a removed job's
    # row, whether it was removed on the page.
    "ALTER TABLE jobs ADD COLUMN changed_on_page INTEGER NOT NULL DEFAULT 0;",
    # 4: the stored secrets (whether a copy is kept, and the file and key to read; a value is
    # never here, only in the password store), and where each of a job's secrets came from when
    # it last started.
    """
CREATE TABLE stored_secrets (name TEXT PRIMARY KEY, keep INTEGER NOT NULL, file TEXT,
  file_key TEXT);
CREATE TABLE secret_uses (job_key TEXT NOT NULL, env_name TEXT NOT NULL, secret TEXT NOT NULL,
  source TEXT NOT NULL, reason TEXT, at TEXT NOT NULL, run_id INTEGER,
  PRIMARY KEY (job_key, env_name));
""",
    # 5: the database connections. `spec` is the definition as JSON; a password is never in it,
    # only the name of a stored secret.
    "CREATE TABLE connections (name TEXT PRIMARY KEY, spec TEXT NOT NULL);",
    # 6: when an alert's last error happened, so the newest error can be told.
    "ALTER TABLE alerts ADD COLUMN error_at TEXT;",
    # 7: the job as it was when the run last took its turn, which its runner runs (JSON: see
    # store.keep_job_at_turn). Empty on a run that has not taken a turn since this step. It keeps
    # a job's entry as jobs.spec does: a later step that reshapes jobs.spec must reshape
    # runs.job_at_turn the same way, or a run in flight at that upgrade cannot be read by its
    # runner (store.JobAtTurnUnreadable), never starts, and is judged interrupted.
    "ALTER TABLE runs ADD COLUMN job_at_turn TEXT;",
)
SCHEMA_VERSION = len(_STEPS)
_TIMEOUT_S = 30  # how long a connection waits for another's lock


class NewerDatabase(Exception):
    """The database was made by a newer cats-eye than this one."""


class NoDatabase(Exception):
    """There is no database in the data folder to read."""

    def __init__(self) -> None:
        super().__init__("there is no database in the data folder")


class OlderDatabase(Exception):
    """The database is below this cats-eye's version, and a reader does not upgrade it."""

    def __init__(self) -> None:
        super().__init__(
            "the database is from an older cats-eye; the scheduler updates it when it starts"
        )


def _version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def _upgrade(conn: sqlite3.Connection) -> None:
    """Bring the database up to SCHEMA_VERSION one step at a time, each step in one transaction
    with its version. A new database takes every step. Two processes may start together: each
    step is taken only if the version is still the one it starts from once the lock is held."""
    while (version := _version(conn)) < SCHEMA_VERSION:
        with transaction(conn):
            if _version(conn) == version:
                for statement in _STEPS[version].split(";"):
                    if statement.strip():
                        conn.execute(statement)
                conn.execute(f"PRAGMA user_version = {version + 1}")


def _open(database: Path | str, *, uri: bool = False) -> sqlite3.Connection:
    """A connection as cats-eye uses one: rows by name, no transaction unless one is begun."""
    conn = sqlite3.connect(database, timeout=_TIMEOUT_S, isolation_level=None, uri=uri)
    conn.row_factory = sqlite3.Row
    return conn


def _refuse_newer(conn: sqlite3.Connection) -> None:
    if _version(conn) > SCHEMA_VERSION:
        raise NewerDatabase(
            f"this database was made by a newer cats-eye (version {_version(conn)}); "
            "update cats-eye to use it"
        )


def connect(home: Path) -> sqlite3.Connection:
    home.mkdir(parents=True, exist_ok=True)
    conn = _open(paths.db_file(home))
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        _upgrade(conn)
        _refuse_newer(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def connect_to_read(home: Path) -> sqlite3.Connection:
    """The database opened read-only, for a part that only looks. It never makes the folder or
    the database and never upgrades one: it raises NoDatabase, OlderDatabase or NewerDatabase.
    SQLite may leave its own `-wal` and `-shm` files beside a database it only read."""
    file = paths.db_file(home)
    if not file.is_file():
        raise NoDatabase
    conn = _open(file.absolute().as_uri() + "?mode=ro", uri=True)
    try:
        if _version(conn) < SCHEMA_VERSION:
            raise OlderDatabase
        _refuse_newer(conn)
    except BaseException:
        conn.close()
        raise
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """One transaction. Inside one that is already open it joins it: only the outermost block
    begins and commits, and an error anywhere rolls everything back."""
    if conn.in_transaction:
        yield conn
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        if conn.in_transaction:  # the body may have ended it; its own error must come out
            conn.execute("ROLLBACK")
        raise
    try:
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:  # a failed commit leaves the transaction open: end it, or the
            conn.execute("ROLLBACK")  # next block would join it and never commit
        raise
