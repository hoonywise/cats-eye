"""Checks for the things that commonly go wrong on a locked-down PC. Each result starts with what
was checked and a colon. `checks` never raises: an unexpected error becomes a failed result."""

import hashlib
import os
import re
import smtplib
import sqlite3
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, tzinfo
from pathlib import Path, PurePath
from typing import Any, Literal

from cats_eye import (
    alerts,
    dashboard,
    db,
    durations,
    jobsfile,
    keeper,
    mail,
    paths,
    scheduler,
    secrets,
    sql_launch,
    store,
    stored_secrets,
    tray,
)
from cats_eye.clock import Clock, from_text, local_zone, show, to_text
from cats_eye.model import After, Job
from cats_eye.scheduler import heartbeat_is_fresh, keepalive_is_missed, keepalive_is_quiet
from cats_eye.setup_cmd import TASK_NAME
from cats_eye.stored_secrets import FILE, KEPT, give

MINIMUM_PYTHON = (3, 12)
_NS = "{http://schemas.microsoft.com/windows/2004/02/mit/task}"
_UTC_PINNED = re.compile(r"(Z|[+-]\d\d:?\d\d)$")
_ISO_LIMIT = re.compile(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$")

type Level = Literal["ok", "warn", "fail"]
type Run = Callable[[Sequence[str]], tuple[int, bytes]]

# Each level as a word, before a result's text: the command's and the settings page's.
LABELS: dict[Level, str] = {"ok": "ok", "warn": "WARN", "fail": "FAIL"}


@dataclass(frozen=True)
class Result:
    level: Level
    text: str


def default_run(args: Sequence[str]) -> tuple[int, bytes]:
    """Run a program and return its exit code and what it printed. The program is not given
    PSModulePath: when doctor is started from PowerShell 7 it holds PowerShell 7's module
    folders, and Windows PowerShell cannot load its own commands from them."""
    env = {name: value for name, value in os.environ.items() if name.upper() != "PSMODULEPATH"}
    done = subprocess.run(list(args), capture_output=True, timeout=30, check=False, env=env)
    return done.returncode, done.stdout


def _decode(data: bytes, platform: str) -> str:
    if platform == "win32":
        try:
            return data.decode("oem", errors="replace")
        except LookupError:
            pass
    return data.decode("utf-8", errors="replace")


def _windows_program(*parts: str) -> str:
    """A program of Windows's own, by its full path: by a bare name Windows would look in the
    current folder first."""
    return str(Path(os.environ.get("SystemRoot", r"C:\Windows"), "System32", *parts))


def _ok(text: str) -> Result:
    return Result("ok", text)


def _warn(text: str) -> Result:
    return Result("warn", text)


def _fail(text: str) -> Result:
    return Result("fail", text)


def _limit_text(limit: str) -> str:
    match = _ISO_LIMIT.fullmatch(limit)
    if match is None or not any(match.groups()):
        return limit
    hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return durations.show(hours * 3600 + minutes * 60 + seconds)


def check_task(xml: str | None, python: str, home: Path) -> list[Result]:
    """Judge the keep-alive task from its definition (None: there is no such task)."""
    label = "Keep-alive task"
    if xml is None:
        return [
            _fail(
                f"{label}: there is no task named '{TASK_NAME}'; "
                "run python -m cats_eye setup and follow what it prints"
            )
        ]
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return [_fail(f"{label}: the task's definition could not be read")]

    def text_of(path: str) -> str | None:
        node = root.find("./" + "/".join(_NS + part for part in path.split("/")))
        return None if node is None or node.text is None else node.text.strip()

    results: list[Result] = []
    if (text_of("Settings/Enabled") or "true").lower() == "false":
        results.append(_fail(f"{label}: the task is switched off"))
    else:
        results.append(_ok(f"{label}: the task is switched on"))

    starts = [node.text or "" for node in root.iter(f"{_NS}StartBoundary")]
    pinned = [start for start in starts if _UTC_PINNED.search(start.strip())]
    if pinned:
        results.append(
            _fail(
                f"{label}: the start time {pinned[0]} is pinned to UTC, so it moves an hour "
                "when daylight saving changes; run setup again and use what it prints"
            )
        )
    else:
        results.append(_ok(f"{label}: the start time follows the PC's local clock"))

    logon = text_of("Principals/Principal/LogonType")
    if logon == "Password":
        results.append(_ok(f"{label}: runs whether or not anyone is logged on"))
    elif logon == "InteractiveToken":
        results.append(
            _fail(
                f"{label}: the task only runs while someone is logged on; "
                "run setup again and give it your password"
            )
        )
    else:
        results.append(_fail(f"{label}: the task logs on as '{logon}', not with a password"))

    limit = text_of("Settings/ExecutionTimeLimit") or "PT72H"
    if limit == "PT0S":
        results.append(_ok(f"{label}: the task has no time limit"))
    else:
        results.append(
            _fail(
                f"{label}: the task would be stopped after {_limit_text(limit)}; remove the limit"
            )
        )

    command = text_of("Actions/Exec/Command") or ""
    command = command.strip('"')
    if command.casefold() == python.casefold():
        results.append(_ok(f"{label}: the task starts this Python"))
    else:
        results.append(
            _warn(f"{label}: the task starts a different Python ({command}), not {python}")
        )

    arguments = text_of("Actions/Exec/Arguments") or ""
    found = _home_argument(arguments)
    if found is not None and '"' in found:
        results.append(
            _warn(
                f"{label}: the task's data folder cannot be read from its arguments; "
                "run setup again"
            )
        )
    elif _same_folder(found, str(home)):
        results.append(_ok(f"{label}: the task uses this data folder"))
    else:
        results.append(_warn(f"{label}: the task's arguments do not name the data folder {home}"))
    return results


def split_windows_command_line(line: str) -> list[str]:
    """Split a command line the way Windows (CommandLineToArgvW) does: double quotes group,
    2n backslashes before a quote are n backslashes and the quote groups, 2n+1 are n backslashes
    and a literal quote, backslashes elsewhere are literal."""
    args: list[str] = []
    current: list[str] = []
    started = in_quotes = False
    i = 0
    while i < len(line):
        char = line[i]
        if char == "\\":
            count = 0
            while i < len(line) and line[i] == "\\":
                count += 1
                i += 1
            started = True
            if i < len(line) and line[i] == '"':
                current.append("\\" * (count // 2))
                if count % 2:
                    current.append('"')
                    i += 1
            else:
                current.append("\\" * count)
            continue
        if char == '"':
            in_quotes = not in_quotes
            started = True
        elif char in " \t" and not in_quotes:
            if started:
                args.append("".join(current))
                current, started = [], False
        else:
            current.append(char)
            started = True
        i += 1
    if started:
        args.append("".join(current))
    return args


def _home_argument(arguments: str) -> str | None:
    """The value of --home in the task's arguments, or None when there is none."""
    parts = split_windows_command_line(arguments)
    for index, part in enumerate(parts):
        if part == "--home" and index + 1 < len(parts):
            value = parts[index + 1]
        elif part.startswith("--home="):
            value = part[len("--home=") :]
        else:
            continue
        return value
    return None


def _same_folder(found: str | None, home: str) -> bool:
    """Whole paths, ignoring case, slash direction and a trailing backslash."""
    if found is None:
        return False

    def normal(path: str) -> str:
        return path.replace("/", "\\").rstrip("\\").casefold()

    return normal(found) == normal(home)


def _python() -> list[Result]:
    version = ".".join(str(part) for part in sys.version_info[:3])
    if sys.version_info[:2] >= MINIMUM_PYTHON:
        return [_ok(f"Python: {version} at {sys.executable}")]
    return [_fail(f"Python: {version} is too old, 3.12 or newer is needed ({sys.executable})")]


def _read_signature(run: Run, path: PurePath) -> tuple[str | None, str]:
    """The word that Windows PowerShell gives for a file's Authenticode signature, such as
    `Valid` or `NotSigned`; None, with the reason, when it could not be read."""
    # PowerShell takes the four curly quotes as single quotes too, so they are doubled as well.
    quoted = re.sub("(['\u2018\u2019\u201a\u201b])", r"\1\1", str(path))
    command = f"(Get-AuthenticodeSignature -LiteralPath '{quoted}').Status"
    powershell = _windows_program("WindowsPowerShell", "v1.0", "powershell.exe")
    try:
        code, out = run([powershell, "-NoProfile", "-Command", command])
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, f"Windows PowerShell did not run: {type(error).__name__}"
    status = _decode(out, "win32").strip()
    if status and (code == 0 or status != "Valid"):
        return status, ""
    return None, f"Windows PowerShell gave no answer, exit code {code}"


def signature_status(run: Run, path: PurePath) -> str | None:
    """A file's Authenticode status word, `Valid` for one that is signed; None when it could not
    be read, as for a file that is not there. For Windows only."""
    return _read_signature(run, path)[0]


def _signature(run: Run, platform: str) -> list[Result]:
    if platform != "win32":
        return []
    status, why = _read_signature(run, Path(sys.executable))
    # A check that could not be carried out says nothing about the Python: a warning. Only a
    # status that Windows PowerShell printed can fail it.
    if status is None:
        return [_warn(f"Python signature: could not be checked ({why})")]
    if status == "Valid":
        return [_ok("Python signature: this Python is signed")]
    return [
        _fail(
            f"Python signature: this Python is not signed (status: {status}), "
            "so the PC may block it; use the python.exe inside the virtual environment"
        )
    ]


_NO_WINDOW_FOR_IT = "tray on will use python.exe, whose window shows for a moment at sign-in"


def windows_run_key() -> tray.RunKey | None:
    """The tray icon's value in this account's `Run` key; None off Windows, which has none."""
    if sys.platform != "win32":
        return None
    # Imported here: `tray_win` is empty off Windows.
    from cats_eye import tray_win

    return tray_win.WindowsRunKey()


def _tray_python(run: Run) -> list[Result]:
    """Whether the icon can run with no console window: `tray.python_to_use` takes `pythonw.exe`
    only when it is signed."""
    label = "Tray Python"
    windowless = tray.windowless_python(Path(sys.executable))
    if not Path(windowless).is_file():
        return [_warn(f"{label}: there is no pythonw.exe beside this Python; {_NO_WINDOW_FOR_IT}")]
    status, why = _read_signature(run, windowless)
    if status == "Valid":
        return [_ok(f"{label}: pythonw.exe is signed")]
    if status is None:
        said = f"could not be checked ({why})"
    else:
        said = f"is not signed (status: {status})"
    return [_warn(f"{label}: pythonw.exe {said}; {_NO_WINDOW_FOR_IT}")]


def _tray_at_sign_in(home: Path, run_key: tray.RunKey | None) -> list[Result]:
    """Whether the icon starts at each sign-in. No line where there is no `Run` key to read."""
    label = "Tray at sign-in"
    key = windows_run_key() if run_key is None else run_key
    if key is None:
        return []
    if key.policy_off():
        return [
            _warn(
                f"{label}: a policy stops programs from starting at sign-in; "
                "start the icon with: python -m cats_eye tray"
            )
        ]
    value = key.get()
    if value is None:
        return [_ok(f"{label}: off (optional; turn it on with: python -m cats_eye tray on)")]
    if tray.python_named(value, Path(sys.executable), home) is None:
        return [
            _warn(
                f"{label}: it starts another Python or data folder ({value}); "
                "point it here with: python -m cats_eye tray on"
            )
        ]
    if key.switched_off():
        return [
            _warn(
                f"{label}: it is switched off in Windows' Startup apps; "
                "switch it on in Settings > Apps > Startup"
            )
        ]
    return [_ok(f"{label}: the icon starts at each sign-in")]


def _data_folder(home: Path, env: Mapping[str, str]) -> list[Result]:
    probe = home / ".write-check"
    probe.write_text("x")
    probe.unlink()
    results = [_ok(f"Data folder: {home} can be written")]
    onedrive = env.get("OneDrive")
    if onedrive and home.resolve().is_relative_to(Path(onedrive).resolve()):
        results.append(
            _warn(
                "Data folder: it is inside OneDrive, which can lock or sync the database; "
                "choose a folder outside it with --home"
            )
        )
    return results


def folder_cannot_be_made(folder: Path, error: OSError) -> Result:
    """The one result when the data folder cannot be made, so nothing else can be checked. It
    names the error's class only."""
    return _fail(
        f"Data folder: {folder} cannot be made ({type(error).__name__}); "
        "choose another folder with --home"
    )


def _time_zone(tz: tzinfo | None) -> tuple[tzinfo, list[Result]]:
    """The zone to show times in, and the result. UTC stands in when the PC's zone is unreadable."""
    try:
        zone = tz or local_zone()
        return zone, [_ok(f"Time zone: {getattr(zone, 'key', None) or str(zone)}")]
    except Exception:  # noqa: BLE001 - tzlocal raises several kinds of error
        return UTC, [
            _fail(
                "Time zone: the PC's time zone could not be read, so job times cannot be "
                "trusted until it is fixed; times below are shown in UTC"
            )
        ]


def _scheduler(conn: sqlite3.Connection, clock: Clock, tz: tzinfo) -> list[Result]:
    """A scheduler that stopped on purpose (`restart`) removed its heartbeat and recorded when it
    stopped; with neither, no scheduler has ever run on this data folder."""
    beat = store.heartbeat(conn, "scheduler")
    if beat is None:
        stopped = store.get_setting(conn, scheduler.STOPPED_AT)
        if stopped is not None:
            when = show(from_text(stopped), tz)
            return [_fail(f"Scheduler: not running; it was stopped on purpose at {when}")]
        return [_fail("Scheduler: not running, and it has never run")]
    if heartbeat_is_fresh(beat.beat_at, clock.now()):
        return [_ok(f"Scheduler: running since {show(beat.started_at, tz)}")]
    return [_fail(f"Scheduler: not running; it was last seen {show(beat.beat_at, tz)}")]


def _dashboard(conn: sqlite3.Connection, clock: Clock, tz: tzinfo) -> list[Result]:
    """Every orderly end of a dashboard (`restart dashboard`, a signal, its server stopping)
    removes its heartbeat and saves when it ended (`dashboard.ENDED_AT`, unset by a start that
    opens the port); with neither, no dashboard has ever run on this data folder. A heartbeat
    that is still there but not fresh is a dashboard that died. The address shown is the port the
    dashboard opened (`dashboard.SERVING_PORT`), else the saved port's."""
    beat = store.heartbeat(conn, "dashboard")
    if beat is None:
        ended = store.get_setting(conn, dashboard.ENDED_AT)
        if ended is not None:
            return [_fail(f"Dashboard: not running; it ended at {show(from_text(ended), tz)}")]
        return [_fail("Dashboard: not running, and it has never run")]
    if heartbeat_is_fresh(beat.beat_at, clock.now()):
        at = dashboard.address(dashboard.serving_port(conn) or dashboard.port_of(conn))
        return [_ok(f"Dashboard: running since {show(beat.started_at, tz)}, at {at}")]
    return [_fail(f"Dashboard: not running; it was last seen {show(beat.beat_at, tz)}")]


def _keeper(conn: sqlite3.Connection, clock: Clock, platform: str) -> list[Result]:
    beat = store.heartbeat(conn, "keeper")
    if beat is None:
        text = "Keep-alive: it has never checked in"
        return [_fail(text) if platform == "win32" else _warn(text)]
    now = clock.now()
    quiet = keepalive_is_quiet(beat.beat_at, now)
    missed = keepalive_is_missed(beat.beat_at, now)
    if beat.beat_at > now and missed:
        ahead = durations.show(int((beat.beat_at - now).total_seconds()))
        text = f"Keep-alive: its last check-in is dated {ahead} in the future"
    else:
        age = max(0, int((now - beat.beat_at).total_seconds()))
        mode = store.get_setting(conn, "keeper.mode")
        suffix = {
            "stays": ", and it stays running",
            "exits": ", and it exits after each check",
        }.get(mode or "", "")
        text = f"Keep-alive: checked in {durations.show(age)} ago{suffix}"
    if quiet:
        return [_fail(text)]
    if missed:
        return [_warn(f"{text}; restart will be refused until the keep-alive checks in again")]
    return [_ok(text)]


def _task(home: Path, run: Run, platform: str) -> list[Result]:
    if platform != "win32":
        return [_warn("Keep-alive task: the keep-alive is set up on Windows only for now")]
    code, out = run([_windows_program("schtasks.exe"), "/Query", "/TN", TASK_NAME, "/XML"])
    xml: str | None = None
    if code == 0:
        lines = _decode(out, platform).lstrip("﻿").splitlines()
        if lines and lines[0].lstrip().startswith("<?xml"):
            lines = lines[1:]
        xml = "\n".join(lines)
    return check_task(xml, sys.executable, home)


def _current_probe(conn: sqlite3.Connection) -> str | None:
    """The hash of the probe in the password store when it is the one saved, else None."""
    saved = store.get_setting(conn, "probe.sha256")
    value = secrets.get("probe")
    if saved is not None and value is not None and _sha256(value) == saved:
        return saved
    return None


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _put_probe(conn: sqlite3.Connection, clock: Clock) -> str:
    """Replace the probe, in the order the scheduler's check relies on (see
    `Scheduler._password_store_state`): mark it as being replaced, put the value, then save the
    hash and clear the mark in one write. Returns the hash."""
    token = os.urandom(16).hex()
    digest = _sha256(token)
    store.set_setting(conn, scheduler.PROBE_REPLACING, to_text(clock.now()))
    try:
        secrets.put("probe", token)
    except BaseException:
        store.set_setting(conn, scheduler.PROBE_REPLACING, None)
        raise
    with db.transaction(conn):
        store.set_setting(conn, "probe.sha256", digest)
        store.set_setting(conn, scheduler.PROBE_REPLACING, None)
    return digest


def _password_store(conn: sqlite3.Connection, clock: Clock) -> list[Result]:
    """A probe is left in the password store for the scheduler to read from its own session. One
    that is still in place is kept, so the scheduler's answer stays an answer for it; a new one
    is written only when there is none, and the line then says the scheduler has not read it."""
    try:
        name = secrets.backend()
        digest = _current_probe(conn)
        if digest is None:
            digest = _put_probe(conn, clock)
        value = secrets.get("probe")
        readable = value is not None and _sha256(value) == digest
    except secrets.Unavailable as error:
        return [_fail(f"Password store: it cannot be used here ({error})")]
    if not readable:
        return [_fail(f"Password store: {name} did not give back what was stored")]
    seen = store.get_setting(conn, "selfcheck.password_store")
    at = store.get_setting(conn, "selfcheck.password_store_at")
    ago = (
        f"{durations.show(max(0, durations.between(from_text(at), clock.now())))} ago" if at else ""
    )
    prefix = f"Password store: {name}; read by the scheduler:"
    if seen is None:
        return [_warn(f"{prefix} not checked yet")]
    if store.get_setting(conn, "selfcheck.password_store_probe") != digest:
        return [
            _warn(
                f"{prefix} not yet for the probe left now; its last answer, {seen}"
                + (f", was {ago}" if ago else "")
                + ", for an earlier one"
            )
        ]
    text = f"{prefix} {seen}" + (f", checked {ago}" if ago else "")
    if seen == "ok":
        return [_ok(text)]
    if seen in ("not checked yet", "no probe yet"):
        return [_warn(text)]
    return [_fail(text)]


_MAIL_SETUP = "run python -m cats_eye mail set"


def check_mail(
    settings: mail.Settings | None,
    password: str | None,
    *,
    smtp: Callable[..., Any] = smtplib.SMTP,
) -> list[Result]:
    """Sign in to the mail server without sending anything. Only the safe sentences of
    `mail.SendFailed` are shown: never the server's reply or the password."""
    if settings is None:
        return [_fail(f"Mail: it is not set up; {_MAIL_SETUP}")]
    if not password:
        return [_fail(f"Mail: the settings are saved but no password is stored; {_MAIL_SETUP}")]
    try:
        mail.check_sign_in(settings, password, smtp=smtp)
    except mail.SendFailed as error:
        return [_fail(f"Mail: {error}")]
    return [_ok(f"Mail: signed in to {settings.server} as {settings.user}; nothing was sent")]


def check_jobs(jobs: Mapping[str, Job]) -> list[Result]:
    """Folders that are missing, and jobs that wait for a job that is off."""
    if not jobs:
        return [_warn("Jobs: none are loaded; run python -m cats_eye jobs load")]
    results: list[Result] = []
    for job in jobs.values():
        folder = jobsfile.folder_of(job)
        if not Path(folder).is_dir():
            results.append(_fail(f"The folder of {job.name} does not exist: {folder}"))
        start = job.start
        if isinstance(start, After) and start.job in jobs and not jobs[start.job].on:
            results.append(_warn(f"{job.name} waits for a job that is off: {jobs[start.job].name}"))
    if not results:
        count = len(jobs)
        results.append(_ok(f"Jobs: {count} {'job is' if count == 1 else 'jobs are'} loaded"))
    return results


def _mail(conn: sqlite3.Connection, smtp: Callable[..., Any]) -> list[Result]:
    settings = mail.load(conn)
    try:
        password = secrets.get(mail.PASSWORD_NAME) if settings is not None else None
    except secrets.Unavailable:
        return [_fail("Mail: the password store cannot be read, so the password is not known")]
    return check_mail(settings, password, smtp=smtp)


def _stored_secrets(conn: sqlite3.Connection) -> list[Result]:
    """One line for each stored secret a job or a database connection names: whether a value
    would come. It calls `give` only to see whether one comes back, and never shows it."""
    defined = store.stored_secrets(conn)
    jobs = store.jobs(conn).values()
    connected = store.connections(conn).values()
    named = {name for job in jobs for name in job.secrets.values()}
    named |= {c.password for c in connected if c.password}
    results: list[Result] = []
    for name in sorted(named):
        label = f"Stored secret {name}"
        _, (one,) = give({"X": name}, defined)
        if name not in defined:
            users = stored_secrets.users(name, jobs, connected)
            refer = "refers" if len(users) == 1 else "refer"
            results.append(
                _warn(f"{label}: {', '.join(users)} {refer} to it, but it is not set up here")
            )
        elif one.source == KEPT:
            results.append(_ok(f"{label}: the kept copy can be read"))
        elif one.source == FILE and one.reason is None:
            results.append(_ok(f"{label}: its file gives the value"))
        elif one.source == FILE:
            results.append(_warn(f"{label}: jobs get it from its file ({one.reason})"))
        else:
            results.append(_warn(f"{label}: nothing gives a value ({one.reason})"))
    return results


def _connections(home: Path, conn: sqlite3.Connection) -> list[Result]:
    """One line for each database connection, from a real test of it, and one for each a job
    uses that is not set up here."""
    defined = store.connections(conn)
    results: list[Result] = []
    for name in defined:
        ok, sentence = sql_launch.test(home, name)
        line = f"Database connection {name}: {sentence}"
        results.append(_ok(line) if ok else _warn(line))
    users: dict[str, list[str]] = {}
    for job in store.jobs(conn).values():
        for name in job.connection_names():
            if name not in defined:
                users.setdefault(name, []).append(job.name)
    for name in sorted(users):
        uses = "uses" if len(users[name]) == 1 else "use"
        jobs = ", ".join(users[name])
        results.append(
            _warn(f"Database connection {name}: {jobs} {uses} it, but it is not set up here")
        )
    return results


def _unsent(conn: sqlite3.Connection) -> list[Result]:
    count, error = alerts.waiting(conn)
    return [_warn(alerts.unsent_sentence(count, error))] if count else []


def _problems(conn: sqlite3.Connection) -> list[Result]:
    results: list[Result] = []
    for name, who in (
        (keeper.PROBLEM, "keep-alive"),
        (keeper.DASHBOARD_PROBLEM, "keep-alive"),
        (scheduler.PROBLEM, "scheduler"),
        (scheduler.CLOCK_PROBLEM, "scheduler"),
        (scheduler.KEEPALIVE_PROBLEM, "scheduler"),
        (dashboard.PROBLEM, "dashboard"),
    ):
        problem = store.get_setting(conn, name)
        if problem:
            results.append(_fail(f"The {who} reported: {problem}"))
    return results


def _safe(
    label: str,
    check: Callable[[], list[Result]],
    could_not: Callable[[str], Result] = _fail,
) -> list[Result]:
    """The check's results, else one that says it could not run: a failure, or what `could_not`
    makes of it."""
    try:
        return check()
    except Exception as error:  # noqa: BLE001 - a check must never take the others down
        return [could_not(f"{label}: this check could not run ({type(error).__name__})")]


def _tray(home: Path, run: Run, platform: str, run_key: tray.RunKey | None) -> list[Result]:
    """The tray icon's two lines, on Windows. The icon is optional, so neither is ever worse
    than a warning."""
    if platform != "win32":
        return []
    results = _safe("Tray Python", lambda: _tray_python(run), _warn)
    results += _safe("Tray at sign-in", lambda: _tray_at_sign_in(home, run_key), _warn)
    return results


def checks(
    home: Path,
    clock: Clock,
    *,
    tz: tzinfo | None = None,
    run: Run = default_run,
    platform: str = sys.platform,
    env: Mapping[str, str] | None = None,
    smtp: Callable[..., Any] = smtplib.SMTP,
    run_key: tray.RunKey | None = None,
) -> list[Result]:
    """Every check, in order. `run_key` is where the tray icon's sign-in value is read, else
    this account's `Run` key."""
    zone, zone_results = _time_zone(tz)
    results = _safe("Python", _python)
    results += _safe("Python signature", lambda: _signature(run, platform))
    results += _safe("Data folder", lambda: _data_folder(home, os.environ if env is None else env))

    conn_box: list[sqlite3.Connection] = []

    def open_db() -> list[Result]:
        conn_box.append(db.connect(home))
        return [_ok(f"Database: opens ({paths.db_file(home)})")]

    results += _safe("Database", open_db)
    results += zone_results

    def needs_db(label: str, check: Callable[[sqlite3.Connection], list[Result]]) -> None:
        if conn_box:
            results.extend(_safe(label, lambda: check(conn_box[0])))
        else:
            results.append(_fail(f"{label}: not checked, because the database did not open"))

    needs_db("Scheduler", lambda conn: _scheduler(conn, clock, zone))
    needs_db("Dashboard", lambda conn: _dashboard(conn, clock, zone))
    needs_db("Keep-alive", lambda conn: _keeper(conn, clock, platform))
    results += _safe("Keep-alive task", lambda: _task(home, run, platform))
    results += _tray(home, run, platform, run_key)
    needs_db("Password store", lambda conn: _password_store(conn, clock))
    needs_db("Mail", lambda conn: _mail(conn, smtp))
    needs_db("Stored secrets", _stored_secrets)
    needs_db("Database connections", lambda conn: _connections(home, conn))
    needs_db("Jobs", lambda conn: check_jobs(store.jobs(conn)))
    needs_db("Unsent alerts", _unsent)
    needs_db("Recorded problems", _problems)
    for conn in conn_box:
        conn.close()
    return results
