"""The data shapes every part of cats-eye shares. All of them are frozen."""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, time
from enum import StrEnum
from typing import Any

# A stored secret's name; used with fullmatch. Here, not in stored_secrets, so jobsfile can use it
# without importing the store.
SECRET_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
# How the environment name a connection's password is handed over in starts. Here, not in
# connections, so jobsfile can keep it from a job's own names without importing the store.
PASSWORD_ENV_PREFIX = "CATS_EYE_DB_PASSWORD_"


class RunState(StrEnum):
    WAITING_CHECK = "waiting_check"
    WAITING_TURN = "waiting_turn"
    RUNNING = "running"
    RETRYING = "retrying"
    SUCCEEDED = "succeeded"
    NOT_YET = "not_yet"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    STOPPED = "stopped"
    SKIPPED = "skipped"
    MISSED = "missed"
    INTERRUPTED = "interrupted"


ACTIVE = frozenset(
    {RunState.WAITING_CHECK, RunState.WAITING_TURN, RunState.RUNNING, RunState.RETRYING}
)

WORDS: dict[RunState, str] = {
    RunState.WAITING_CHECK: "waiting for a check",
    RunState.WAITING_TURN: "waiting its turn",
    RunState.RUNNING: "running",
    RunState.RETRYING: "trying again",
    RunState.SUCCEEDED: "succeeded",
    RunState.NOT_YET: "not yet",
    RunState.FAILED: "failed",
    RunState.TIMED_OUT: "timed out",
    RunState.STOPPED: "stopped",
    RunState.SKIPPED: "skipped",
    RunState.MISSED: "missed",
    RunState.INTERRUPTED: "interrupted",
}

ALL_DAYS = frozenset(range(7))  # 0 is Monday
EVENTS = frozenset({"failed", "interrupted", "late", "check"})


@dataclass(frozen=True)
class At:
    times: tuple[time, ...]
    days: frozenset[int] = ALL_DAYS


@dataclass(frozen=True)
class Every:
    minutes: int
    start: time = time(0, 0)
    days: frozenset[int] = ALL_DAYS
    until_success: bool = False


@dataclass(frozen=True)
class After:
    job: str
    either_way: bool = False


@dataclass(frozen=True)
class Check:
    command: str
    every_s: int = 300
    up_to_s: int = 2700
    then: str = "run"  # "run" | "skip"
    # A query check has no command; both are set. The connection is a database connection's name.
    connection: str | None = None
    query: str | None = None


@dataclass(frozen=True)
class SqlExport:
    """A job that saves a query's rows as a CSV file: the connection's name, the query's text, the
    full path of the folder and the file name pattern (it may hold `{date}`)."""

    connection: str
    query: str
    folder: str
    file: str


@dataclass(frozen=True)
class Job:
    key: str
    name: str
    command: str
    folder: str
    on: bool = True
    env: Mapping[str, str] = field(default_factory=dict)
    # Environment name -> the name of a stored secret that gives its value when the job starts.
    secrets: Mapping[str, str] = field(default_factory=dict)
    # A SQL export has no command and no folder of its own (its folder is `sql.folder`).
    sql: SqlExport | None = None
    start: At | Every | After | None = None
    shares: tuple[str, ...] = ()
    waits_for: Check | None = None
    not_yet: frozenset[int] = frozenset()
    tries: int = 0
    retry_wait_s: int = 0
    too_long_s: int | None = None
    if_missed_s: int = 14400
    late_start_s: int = 3600
    if_interrupted: str = "leave"  # "leave" | "run_again"
    email: frozenset[str] = EVENTS
    usual_length_s: int | None = None
    on_since: datetime | None = None
    changed_on_page: bool = False  # last changed on the page; never in a jobs file

    def connection_uses(self) -> tuple[tuple[str, str], ...]:
        """The database connections it uses, as `(name, "export" | "check")`: its export's
        first, then its query check's."""
        uses: list[tuple[str, str]] = []
        if self.sql is not None:
            uses.append((self.sql.connection, "export"))
        if self.waits_for is not None and self.waits_for.connection is not None:
            uses.append((self.waits_for.connection, "check"))
        return tuple(uses)

    def connection_names(self) -> list[str]:
        """The names of the database connections it uses, each once: its export's first."""
        return list(dict.fromkeys(name for name, _ in self.connection_uses()))


@dataclass(frozen=True)
class Run:
    id: int
    job_key: str
    origin: str  # "schedule" | "after" | "manual"
    due_at: datetime
    state: RunState
    created_at: datetime
    slot: datetime | None = None
    reason: str | None = None
    parent_run_id: int | None = None
    with_followers: bool = True
    followers_done: bool = False
    started_at: datetime | None = None
    ended_at: datetime | None = None
    tries_used: int = 0
    check_next_at: datetime | None = None
    check_deadline: datetime | None = None
    retry_at: datetime | None = None
    stop_requested: bool = False
    late_alerted: bool = False
    rerun_after_interrupt: bool = False
    beat_at: datetime | None = None
    holds: tuple[str, ...] = ()  # the shared things its running try took; empty otherwise


@dataclass(frozen=True)
class Try:
    id: int
    run_id: int
    number: int
    started_at: datetime
    ended_at: datetime | None
    exit_code: int | None
    result: str | None
    output: str


@dataclass(frozen=True)
class Change:
    id: int
    job_key: str
    kind: str  # "skip" | "move"
    slot: datetime | None
    new_due_at: datetime | None
    expires_at: datetime
    used: bool = False


@dataclass(frozen=True)
class State:
    jobs: Mapping[str, Job]
    runs: tuple[Run, ...]
    changes: tuple[Change, ...]
    scheduled_through: datetime
    awake_since: datetime
    removed_on_page: frozenset[str] = frozenset()  # keys of jobs removed on the page


@dataclass(frozen=True)
class Request:
    kind: str
    job_key: str | None = None
    args: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class StartTry:
    run_id: int


@dataclass(frozen=True)
class AskCheck:
    run_id: int


@dataclass(frozen=True)
class Alert:
    kind: str
    run_id: int
    job_key: str
    not_run_after: int = 0


Effect = StartTry | AskCheck | Alert


@dataclass(frozen=True)
class JobsFile:
    jobs: Mapping[str, Job]
    shared: Mapping[str, str | None]
