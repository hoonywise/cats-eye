"""The jobs file: read it, check it, write it.

A mistake in the file is named plainly and never ignored. `from_dict` collects every problem before
it raises, so one run of a command shows them all. The dict shape is the one `tomllib` gives for
the file (same keys, durations as text, times as "HH:MM", days as names), so it survives JSON.
"""

import os
import re
import tomllib
from collections.abc import Iterable, Mapping
from datetime import time
from typing import Any

from cats_eye import durations, sql_files
from cats_eye.model import (
    ALL_DAYS,
    EVENTS,
    PASSWORD_ENV_PREFIX,
    SECRET_NAME,
    After,
    At,
    Check,
    Every,
    Job,
    JobsFile,
    SqlExport,
)
from cats_eye.paths import is_full

DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
EVENT_NAMES = ("failed", "interrupted", "late", "check")

_KEY = re.compile(r"[a-z0-9-]+")
_TIME = re.compile(r"([01][0-9]|2[0-3]):([0-5][0-9])")
_JOB_SETTINGS = (
    "name",
    "command",
    "folder",
    "sql",
    "on",
    "env",
    "secrets",
    "start",
    "shares",
    "waits_for",
    "not_yet",
    "if_fails",
    "too_long",
    "if_missed",
    "late_start",
    "usual_length",
    "if_interrupted",
    "email",
)
_START_SETTINGS = ("at", "every", "after", "from", "days", "until_success", "only_if")
_SQL_SETTINGS = ("connection", "query", "folder", "file")
_CHECK_SETTINGS = ("command", "connection", "query", "every", "up_to", "then")
_FAILS_SETTINGS = ("tries", "wait")
_KEPT_FOR_CATS_EYE = f"names starting with {PASSWORD_ENV_PREFIX} are kept for cats-eye"
_DEFAULTS = Job("", "", "", "")


class Problems(Exception):
    """The jobs file has mistakes; `.problems` names each one."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = problems


# ---------------------------------------------------------------- reading


def parse(text: str) -> JobsFile:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise Problems([_toml_problem(error, text)]) from None
    return from_dict(data)


def _toml_problem(error: tomllib.TOMLDecodeError, text: str) -> str:
    message = str(error)
    end = re.search(r"\s*\(at end of document\)\s*$", message)
    if end is not None:
        return f"line {max(len(text.splitlines()), 1)}: {message[: end.start()]}"
    match = re.search(r"\s*\(at line (\d+), column \d+\)\s*$", message)
    if match is None:
        return f"line 1: {message}"
    return f"line {match.group(1)}: {message[: match.start()]}"


def from_dict(data: Mapping[str, Any]) -> JobsFile:
    problems: list[str] = []
    for section in data:
        if section not in ("shared", "jobs"):
            problems.append(f'"{section}" is not a section; use [shared] and [jobs]')

    shared = _read_shared(data.get("shared", {}), problems)

    jobs: dict[str, Job] = {}
    raw_jobs = data.get("jobs", {})
    if not isinstance(raw_jobs, Mapping):
        problems.append("jobs must be a table of [jobs.<key>]")
        raw_jobs = {}
    for key, raw in raw_jobs.items():
        jobs[key] = _read_job(key, raw, problems)

    _check_across_jobs(jobs, shared, problems)
    if problems:
        raise Problems(problems)
    return JobsFile(jobs, shared)


def job_from_dict(key: str, data: Mapping[str, Any]) -> Job:
    """One job; its problems are named with its key."""
    problems: list[str] = []
    job = _read_job(key, data, problems)
    if problems:
        raise Problems(problems)
    return job


def shared_from_dict(raw: object) -> dict[str, str | None]:
    """The shared things of a `[shared]` table, each key with its name or None, read as
    `from_dict` reads them; their problems are named with their keys."""
    problems: list[str] = []
    shared = _read_shared(raw, problems)
    if problems:
        raise Problems(problems)
    return shared


def _read_shared(raw: Any, problems: list[str]) -> dict[str, str | None]:
    shared: dict[str, str | None] = {}
    if not isinstance(raw, Mapping):
        problems.append("shared must be a table of [shared.<key>]")
        return shared
    for key, body in raw.items():
        if not _KEY.fullmatch(key):
            problems.append(f"{key}: a shared key uses lowercase letters, digits and hyphens")
        if not isinstance(body, Mapping):
            problems.append(f"{key}: a shared thing is a table, like [shared.{key}]")
            continue
        for setting in body:
            if setting != "name":
                problems.append(f'{key}: "{setting}" is not a setting')
        name = body.get("name")
        if name is not None and not (isinstance(name, str) and name):
            problems.append(f"{key}: name must be text")
            name = None
        shared[key] = name
    return shared


def in_env_and_secrets(
    env: Iterable[str], secrets: Iterable[str], *, any_case: bool = os.name == "nt"
) -> list[str]:
    """The names in `env` that `secrets` names too, in order of name. With `any_case`, as on
    Windows, a name is the same whatever its case."""
    if any_case:
        given = {name.upper() for name in secrets}
        return sorted(name for name in env if name.upper() in given)
    return sorted(set(env) & set(secrets))


def kept_for_cats_eye(name: str, *, any_case: bool = os.name == "nt") -> bool:
    """Whether the name starts as a connection's password is handed over (`PASSWORD_ENV_PREFIX`):
    a job's own value or secret of that name would be taken for it. With `any_case`, as on
    Windows, in any case."""
    return (name.upper() if any_case else name).startswith(PASSWORD_ENV_PREFIX)


def case_twins(names: Iterable[str], *, any_case: bool = os.name == "nt") -> list[tuple[str, str]]:
    """With `any_case`, as on Windows, each name met that differs only in case from one met
    before it, paired with that one, in order: there they are one variable. Else none."""
    if not any_case:
        return []
    first: dict[str, str] = {}
    twins: list[tuple[str, str]] = []
    for name in names:
        met = first.setdefault(name.upper(), name)
        if met != name:
            twins.append((met, name))
    return twins


def _read_job(key: str, data: Any, problems: list[str]) -> Job:
    if not isinstance(data, Mapping):
        problems.append(f"{key}: a job is a table, like [jobs.{key}]")
        return Job(key, "", "", "")
    reader = _Reader(key, problems)
    return reader.job(data)


class _Reader:
    """Reads one job's settings, adding a problem (prefixed with the key) for each mistake."""

    def __init__(self, key: str, problems: list[str]) -> None:
        self.key = key
        self.problems = problems

    def bad(self, message: str) -> None:
        self.problems.append(f"{self.key}: {message}")

    def job(self, data: Mapping[str, Any]) -> Job:
        if not _KEY.fullmatch(self.key):
            self.bad("a job key uses lowercase letters, digits and hyphens")
        for setting in data:
            if setting not in _JOB_SETTINGS:
                self.bad(f'"{setting}" is not a setting')
        d = _DEFAULTS
        tries, retry_wait_s = self.if_fails(data["if_fails"]) if "if_fails" in data else (0, 0)
        env = self.env(data["env"]) if "env" in data else {}
        secrets = self.secrets(data["secrets"]) if "secrets" in data else {}
        sql = self.sql(data["sql"]) if "sql" in data else None
        waits_for = self.waits_for(data["waits_for"]) if "waits_for" in data else None
        if sql is not None:
            self.export_has_no_command_settings(data, waits_for)
        for name in in_env_and_secrets(env, secrets):
            self.bad(f'"{name}" is both in env and in secrets')
        for met, name in [*case_twins(env), *case_twins(secrets)]:
            self.bad(f'"{met}" and "{name}" differ only in case')
        return Job(
            key=self.key,
            name=self.required_text(data, "name"),
            command="" if "sql" in data else self.required_text(data, "command"),
            folder="" if "sql" in data else self.required_text(data, "folder"),
            on=self.boolean(data["on"]) if "on" in data else d.on,
            env=env,
            secrets=secrets,
            sql=sql,
            start=self.start(data["start"]) if "start" in data else None,
            shares=self.shares(data["shares"]) if "shares" in data else (),
            waits_for=waits_for,
            not_yet=self.not_yet(data["not_yet"]) if "not_yet" in data else frozenset(),
            tries=tries,
            retry_wait_s=retry_wait_s,
            too_long_s=self.optional_duration(data, "too_long"),
            if_missed_s=self.optional_duration(data, "if_missed") or d.if_missed_s,
            late_start_s=self.optional_duration(data, "late_start") or d.late_start_s,
            if_interrupted=self.choice(data, "if_interrupted", ("leave", "run_again"), "leave"),
            email=self.email(data["email"]) if "email" in data else EVENTS,
            usual_length_s=self.optional_duration(data, "usual_length"),
        )

    # -- single values

    def required_text(self, data: Mapping[str, Any], setting: str) -> str:
        if setting not in data:
            self.bad(f"{setting} is missing")
            return ""
        value = data[setting]
        if not isinstance(value, str):
            self.bad(f"{setting} must be text")
            return ""
        if not value.strip():
            self.bad(f"{setting} cannot be empty")
        return value

    def boolean(self, value: Any) -> bool:
        if isinstance(value, bool):
            return value
        self.bad("on must be true or false")
        return True

    def duration(self, setting: str, value: Any) -> int:
        if not isinstance(value, str):
            self.bad(f'{setting} must be a duration written like "5m"')
            return 0
        try:
            return durations.parse(value)
        except ValueError as error:
            self.bad(f"{setting}: {error}")
            return 0

    def optional_duration(self, data: Mapping[str, Any], setting: str) -> int | None:
        return self.duration(setting, data[setting]) if setting in data else None

    def choice(
        self, data: Mapping[str, Any], setting: str, allowed: tuple[str, ...], default: str
    ) -> str:
        if setting not in data:
            return default
        if data[setting] in allowed:
            return data[setting]
        self.bad(f"{setting} must be " + " or ".join(f'"{a}"' for a in allowed))
        return default

    def text_list(self, setting: str, value: Any) -> list[str]:
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            self.bad(f"{setting} must be a list of text, like [...]")
            return []
        return list(value)  # pyright: ignore[reportUnknownArgumentType]

    # -- tables and lists

    def env(self, value: Any) -> dict[str, str]:
        if not isinstance(value, Mapping):
            self.bad('env must be a table like { KEY = "value" }')
            return {}
        env: dict[str, str] = {}
        for name, text in value.items():
            if not name or "=" in name:
                self.bad(f'env name "{name}" cannot be empty or contain =')
            elif kept_for_cats_eye(name):
                self.bad(f'env name "{name}": {_KEPT_FOR_CATS_EYE}')
            elif not isinstance(text, str):
                self.bad(f'env "{name}" must be text')
            else:
                env[name] = text
        return env

    def secrets(self, value: Any) -> dict[str, str]:
        if not isinstance(value, Mapping):
            self.bad('secrets must be a table like { NAME = "report-token" }')
            return {}
        secrets: dict[str, str] = {}
        for name, secret in value.items():
            if not name or "=" in name:
                self.bad(f'secrets name "{name}" cannot be empty or contain =')
            elif kept_for_cats_eye(name):
                self.bad(f'secrets name "{name}": {_KEPT_FOR_CATS_EYE}')
            elif not isinstance(secret, str) or not SECRET_NAME.fullmatch(secret):
                self.bad(f'secrets "{name}" must name a stored secret, like report-token')
            else:
                secrets[name] = secret
        return secrets

    def shares(self, value: Any) -> tuple[str, ...]:
        return tuple(self.text_list("shares", value))

    def not_yet(self, value: Any) -> frozenset[int]:
        if not isinstance(value, list):
            self.bad("not_yet must be a list of exit codes, like [75]")
            return frozenset()
        codes: set[int] = set()
        for code in value:  # pyright: ignore[reportUnknownVariableType]
            if isinstance(code, bool) or not isinstance(code, int):
                self.bad(f'{code!r} is not a whole number, so it cannot be a "not yet" code')
            elif code == 0:
                self.bad('0 cannot be a "not yet" code, because 0 means success')
            elif not 1 <= code <= 255:
                self.bad(f'{code} cannot be a "not yet" code; use 1 to 255')
            else:
                codes.add(code)
        return frozenset(codes)

    def email(self, value: Any) -> frozenset[str]:
        events: set[str] = set()
        for event in self.text_list("email", value):
            if event in EVENTS:
                events.add(event)
            else:
                self.bad(f'"{event}" is not an event to email about; use ' + " ".join(EVENT_NAMES))
        return frozenset(events)

    def unknown_keys(self, table: str, value: Mapping[str, Any], known: tuple[str, ...]) -> None:
        for setting in value:
            if setting not in known:
                self.bad(f'"{setting}" is not a setting of {table}')

    def export_has_no_command_settings(
        self, data: Mapping[str, Any], waits_for: Check | None
    ) -> None:
        if "command" in data:
            self.bad("a SQL export has no command")
        if "folder" in data:
            self.bad("a SQL export has its folder under sql")
        if "secrets" in data:
            self.bad(
                "a SQL export gets its password from its connection; secrets are for a command"
            )
        if waits_for is not None and waits_for.command:
            self.bad("a SQL export can wait only for a query")

    def connection(self, value: Mapping[str, Any], message: str) -> str:
        name = value.get("connection")
        if isinstance(name, str) and SECRET_NAME.fullmatch(name):
            return name
        self.bad(message)
        return ""

    def sql(self, value: Any) -> SqlExport | None:
        if not isinstance(value, Mapping):
            self.bad(f"sql must be a table like [jobs.{self.key}.sql]")
            return None
        self.unknown_keys("sql", value, _SQL_SETTINGS)
        connection = self.connection(
            value, "sql needs a connection: the name of a database connection, like warehouse"
        )
        query = value.get("query")
        if not isinstance(query, str) or not query.strip():
            self.bad("sql needs a query")
            query = ""
        folder = value.get("folder")
        if not isinstance(folder, str) or not folder.strip():
            self.bad("sql needs a folder")
            folder = ""
        elif not is_full(folder):
            self.bad("the folder of a SQL export must be a full path")
        file = value.get("file")
        if not isinstance(file, str) or not file.strip():
            self.bad("sql needs a file name")
            file = ""
        else:
            problem = sql_files.file_name_problem(file)
            if problem is not None:
                self.bad(problem)
        return SqlExport(connection, query, folder, file)

    def waits_for(self, value: Any) -> Check | None:
        if not isinstance(value, Mapping):
            self.bad("waits_for must be a table like { command = ... }")
            return None
        self.unknown_keys("waits_for", value, _CHECK_SETTINGS)
        # A command or a query given at all counts: one that is not text is never dropped.
        command = value.get("command")
        has_command = isinstance(command, str) and bool(command.strip())
        query = value.get("query")
        has_query = isinstance(query, str) and bool(query.strip())
        connection: str | None = None
        if "command" in value and "query" in value:
            self.bad("waits_for needs a command or a query, not both")
        elif has_query:
            connection = self.connection(
                value, "a query in waits_for needs a connection, like warehouse"
            )
        elif "connection" in value:
            self.bad("waits_for has a connection but no query")
        elif not has_command:
            self.bad("waits_for needs a command or a query")
        defaults = Check("")
        return Check(
            command if has_command and isinstance(command, str) else "",
            self.duration("every", value["every"]) if "every" in value else defaults.every_s,
            self.duration("up_to", value["up_to"]) if "up_to" in value else defaults.up_to_s,
            self.choice(value, "then", ("run", "skip"), defaults.then),
            connection,
            query if has_query and isinstance(query, str) else None,
        )

    def if_fails(self, value: Any) -> tuple[int, int]:
        if not isinstance(value, Mapping):
            self.bad('if_fails must be a table like { tries = 1, wait = "5m" }')
            return 0, 0
        self.unknown_keys("if_fails", value, _FAILS_SETTINGS)
        tries = value.get("tries")
        if tries is None:
            self.bad("if_fails needs tries")
            tries = 0
        elif isinstance(tries, bool) or not isinstance(tries, int) or not 0 <= tries <= 10:
            self.bad("tries must be a whole number from 0 to 10")
            tries = 0
        wait = self.duration("wait", value["wait"]) if "wait" in value else 0
        if tries > 0 and "wait" not in value:
            self.bad("if_fails needs wait when tries is above 0")
        return tries, wait

    # -- start

    def start(self, value: Any) -> At | Every | After | None:
        if not isinstance(value, Mapping):
            self.bad("start must be a table like { at = [...] }")
            return None
        self.unknown_keys("start", value, _START_SETTINGS)
        kinds = [kind for kind in ("at", "every", "after") if kind in value]
        if len(kinds) != 1:
            self.bad("start needs exactly one of at, every, after")
            return None
        kind = kinds[0]
        if "until_success" in value and kind != "every":
            self.bad("until_success only works with every")
        if "from" in value and kind != "every":
            self.bad("from only works with every")
        if "only_if" in value and kind != "after":
            self.bad("only_if only works with after")
        if "days" in value and kind == "after":
            self.bad("days only works with at or every")
        days = self.days(value["days"]) if "days" in value else ALL_DAYS
        if kind == "at":
            return At(self.times(value["at"]), days)
        if kind == "every":
            return self.every(value, days)
        return self.after(value)

    def clock_time(self, value: Any) -> time:
        match = _TIME.fullmatch(value) if isinstance(value, str) else None
        if match is None:
            self.bad(f'"{value}" is not a time; use HH:MM from 00:00 to 23:59')
            return time(0, 0)
        return time(int(match.group(1)), int(match.group(2)))

    def times(self, value: Any) -> tuple[time, ...]:
        if not isinstance(value, list) or not value:
            self.bad('at must be a list of times, like ["05:30"]')
            return ()
        return tuple(self.clock_time(item) for item in value)  # pyright: ignore[reportUnknownVariableType]

    def days(self, value: Any) -> frozenset[int]:
        names = self.text_list("days", value)
        if not names:
            self.bad("days cannot be empty; leave it out to run every day")
        days: set[int] = set()
        for name in names:
            if name in DAY_NAMES:
                days.add(DAY_NAMES.index(name))
            else:
                self.bad(f'"{name}" is not a day; use ' + " ".join(DAY_NAMES))
        return frozenset(days) or ALL_DAYS

    def every(self, value: Mapping[str, Any], days: frozenset[int]) -> Every:
        seconds = self.duration("every", value["every"])
        if seconds and not (60 <= seconds <= 86400 and seconds % 60 == 0):
            self.bad("every must be whole minutes, from 1m to 24h")
        until_success = value.get("until_success", False)
        if not isinstance(until_success, bool):
            self.bad("until_success must be true or false")
            until_success = False
        return Every(
            seconds // 60,
            self.clock_time(value["from"]) if "from" in value else time(0, 0),
            days,
            until_success,
        )

    def after(self, value: Mapping[str, Any]) -> After | None:
        target = value["after"]
        if not isinstance(target, str) or not target.strip():
            self.bad("after must be the key of a job")
            return None
        only_if = self.choice(value, "only_if", ("succeeded", "either_way"), "succeeded")
        return After(target, only_if == "either_way")


def _check_across_jobs(
    jobs: Mapping[str, Job], shared: Mapping[str, str | None], problems: list[str]
) -> None:
    for key, job in jobs.items():
        for thing in job.shares:
            if thing not in shared:
                problems.append(f'{key}: "{thing}" is not declared under [shared]')
        if isinstance(job.start, After):
            if job.start.job == key:
                problems.append(f"{key}: it cannot start after itself")
            elif job.start.job not in jobs:
                problems.append(f'{key}: it starts after "{job.start.job}", which is not a job')

    by_name: dict[str, list[Job]] = {}
    for job in jobs.values():
        if job.name:
            by_name.setdefault(job.name.casefold(), []).append(job)
    for same in by_name.values():
        if len(same) > 1:
            count = {2: "two", 3: "three"}.get(len(same), str(len(same)))
            keys = ", ".join(job.key for job in same)
            problems.append(f'"{same[0].name}" is the name of {count} jobs: {keys}')

    order = list(jobs)
    seen: set[frozenset[str]] = set()

    def next_in_chain(key: str) -> str | None:
        start = jobs[key].start
        if isinstance(start, After) and start.job in jobs and start.job != key:
            return start.job
        return None

    for first in order:
        path: list[str] = []
        current: str | None = first
        while current is not None and current not in path:
            path.append(current)
            current = next_in_chain(current)
        if current is not None:
            loop = frozenset(path[path.index(current) :])
            if loop not in seen:
                seen.add(loop)
                members = ", ".join(sorted(loop, key=order.index))
                problems.append(f"the chain {members} loops back on itself")


# ---------------------------------------------------------------- writing


def to_dict(file: JobsFile) -> dict[str, Any]:
    return {
        "shared": {
            key: ({} if name is None else {"name": name}) for key, name in file.shared.items()
        },
        "jobs": {key: job_to_dict(job) for key, job in file.jobs.items()},
    }


def job_to_dict(job: Job) -> dict[str, Any]:
    """Only settings that differ from their default. `on_since` is engine state, never written."""
    d = _DEFAULTS
    out: dict[str, Any] = {"name": job.name}
    if job.sql is not None:
        sql = job.sql
        out["sql"] = {
            "connection": sql.connection,
            "query": sql.query,
            "folder": sql.folder,
            "file": sql.file,
        }
    else:
        out["command"] = job.command
        out["folder"] = job.folder
    if job.on != d.on:
        out["on"] = job.on
    if job.env:
        out["env"] = dict(job.env)
    if job.secrets:
        out["secrets"] = dict(job.secrets)
    if job.start is not None:
        out["start"] = _start_to_dict(job.start)
    if job.shares:
        out["shares"] = list(job.shares)
    if job.waits_for is not None:
        check = job.waits_for
        wait: dict[str, Any] = (
            {"connection": check.connection, "query": check.query}
            if check.query is not None
            else {"command": check.command}
        )
        wait["every"] = durations.text(check.every_s)
        wait["up_to"] = durations.text(check.up_to_s)
        wait["then"] = check.then
        out["waits_for"] = wait
    if job.not_yet:
        out["not_yet"] = sorted(job.not_yet)
    if job.tries > 0 or job.retry_wait_s > 0:
        fails: dict[str, Any] = {"tries": job.tries}
        if job.retry_wait_s > 0:
            fails["wait"] = durations.text(job.retry_wait_s)
        out["if_fails"] = fails
    for setting, seconds, default in (
        ("too_long", job.too_long_s, d.too_long_s),
        ("if_missed", job.if_missed_s, d.if_missed_s),
        ("late_start", job.late_start_s, d.late_start_s),
        ("usual_length", job.usual_length_s, d.usual_length_s),
    ):
        if seconds != default and seconds is not None:
            out[setting] = durations.text(seconds)
    if job.if_interrupted != d.if_interrupted:
        out["if_interrupted"] = job.if_interrupted
    if job.email != EVENTS:
        out["email"] = [event for event in EVENT_NAMES if event in job.email]
    return out


def _clock(value: time) -> str:
    return f"{value:%H:%M}"


def _day_names(days: frozenset[int]) -> list[str]:
    return [DAY_NAMES[day] for day in sorted(days)]


def _start_to_dict(start: At | Every | After) -> dict[str, Any]:
    out: dict[str, Any] = {}
    match start:
        case At():
            out["at"] = [_clock(t) for t in start.times]
        case Every():
            out["every"] = durations.text(start.minutes * 60)
            if start.start != time(0, 0):
                out["from"] = _clock(start.start)
        case After():
            out["after"] = start.job
            if start.either_way:
                out["only_if"] = "either_way"
    if not isinstance(start, After) and start.days != ALL_DAYS:
        out["days"] = _day_names(start.days)
    if isinstance(start, Every) and start.until_success:
        out["until_success"] = True
    return out


def dump(file: JobsFile) -> str:
    data = to_dict(file)
    blocks: list[str] = []
    for key, body in data["shared"].items():
        blocks.append(_table(f"shared.{key}", body))
    for key, body in data["jobs"].items():
        plain = {setting: value for setting, value in body.items() if setting != "sql"}
        blocks.append(_table(f"jobs.{key}", plain))
        if "sql" in body:
            blocks.append(_table(f"jobs.{key}.sql", body["sql"]))
    return "\n".join(blocks)


_INLINE = ("env", "secrets", "start", "waits_for", "if_fails")


def _table(header: str, body: Mapping[str, Any]) -> str:
    lines = [f"[{header}]"]
    for setting, value in body.items():
        if setting in _INLINE:
            inline = ", ".join(f"{_key(k)} = {_value(v)}" for k, v in value.items())
            lines.append(f"{setting} = {{ {inline} }}")
        else:
            lines.append(f"{setting} = {_value(value)}")
    return "\n".join(lines) + "\n"


def _key(name: str) -> str:
    return name if re.fullmatch(r"[A-Za-z0-9_-]+", name) else _basic(name)


def _value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(_value(item) for item in value) + "]"  # pyright: ignore[reportUnknownVariableType]
    return _string(value)


_ESCAPES = {
    "\\": "\\\\",
    '"': '\\"',
    "\b": "\\b",
    "\t": "\\t",
    "\n": "\\n",
    "\f": "\\f",
    "\r": "\\r",
}


def _is_control(char: str) -> bool:
    return ord(char) < 32 or ord(char) == 127


def folder_of(job: Job) -> str:
    """The folder a job works in: a SQL export's is under its `sql`."""
    return job.folder if job.sql is None else job.sql.folder


def _string(text: str) -> str:
    """A literal '...' when it has no single quote and no control character. Text with a line feed
    (a query) is a multi-line literal when it has no three single quotes in a row and no control
    character but tab and line feed. Else a basic string."""
    if "\n" in text and "'''" not in text:
        if not any(_is_control(c) for c in text if c not in "\t\n"):
            return f"'''\n{text}'''"
    if "'" not in text and not any(_is_control(c) for c in text):
        return f"'{text}'"
    return _basic(text)


def _escape(char: str) -> str:
    if char in _ESCAPES:
        return _ESCAPES[char]
    return f"\\u{ord(char):04X}" if _is_control(char) else char


def _basic(text: str) -> str:
    return '"' + "".join(_escape(c) for c in text) + '"'
