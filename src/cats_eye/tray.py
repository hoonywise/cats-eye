"""What the Windows tray icon shows and how it starts: everything it decides, with no Windows
call, so it is tested on every platform. It only reads cats-eye's data.

It imports nothing from Flask or Waitress (see `cats_eye.dashboard`), and the Windows part only
in `windows_parts`."""

import contextlib
import hashlib
import ntpath
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, tzinfo
from pathlib import Path, PurePath
from typing import Protocol

from cats_eye import dashboard, db, logs, paths, proc, scheduler, store
from cats_eye.dashboard import day

TIP_LIMIT = 127  # the longest hover line Windows takes, in UTF-16 units
NOT_SERVING = "The dashboard is not running."
STARTS_SOON = "The dashboard is not running; the keep-alive starts it within 5 minutes."
RUN_LIMIT = 260  # the longest `Run` value that Windows runs, in UTF-16 units
READ_EVERY_S = 5.0
READ_SHARE = 10  # a wait is this many times as long as the read before it, up to:
READ_AT_MOST_S = 120.0
PLATFORM = sys.platform


@dataclass(frozen=True)
class Shown:
    """What the icon shows: its look (`good`, `busy`, `bad`, or `none` when cats-eye's data
    could not be read), its hover line and the address a double-click opens."""

    look: str
    tip: str
    address: str


def tip(words: str, summary: str, *, dashboard_running: bool, keepalive_works: bool = False) -> str:
    """The hover line: the eye's words, the summary and, with no dashboard, NOT_SERVING or, when a
    keep-alive will start it, STARTS_SOON. That stays whole while what is before it is cut."""
    said = _one_line(f"cats-eye: {words}. {summary}")
    if dashboard_running:
        return _cut(said, TIP_LIMIT)
    if not said.endswith("."):
        said += "."
    end = f" {STARTS_SOON if keepalive_works else NOT_SERVING}"
    return _cut(said, TIP_LIMIT - _units(end)) + end


def read(home: Path, now: datetime, tz: tzinfo) -> Shown:
    """What the icon shows at `now`, all of it read at one moment. It never raises: whatever goes
    wrong gives the grey look, with the reason in the hover line."""
    try:
        with contextlib.closing(db.connect_to_read(home)) as conn, store.one_reading(conn):
            seen = day.glance(conn, now, tz)
            running = dashboard.is_running(conn, now)
            works = scheduler.keepalive_works(conn, now)
            port = dashboard.running_port(conn, now) or dashboard.port_of(conn)
        line = tip(seen.words, seen.summary, dashboard_running=running, keepalive_works=works)
        return Shown(seen.eye, line, dashboard.address(port))
    except Exception as error:
        line = _one_line(f"cats-eye: cannot read its data: {_reason(error)}")
        return Shown("none", _cut(line, TIP_LIMIT), dashboard.address(dashboard.DEFAULT_PORT))


def _reason(error: Exception) -> str:
    """The error's own text for one of the database's, SQLite's or the operating system's, else
    only its kind, since another error's text could hold a secret."""
    own = (db.NoDatabase, db.OlderDatabase, db.NewerDatabase, sqlite3.Error, OSError)
    return (str(error) if isinstance(error, own) else "") or type(error).__name__


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _units(text: str) -> int:
    """The length as Windows counts it, in UTF-16 units: an emoji is two."""
    return sum(2 if ord(character) > 0xFFFF else 1 for character in text)


def _cut(text: str, limit: int) -> str:
    """`text` in at most `limit` UTF-16 units, ending in `…` when anything was cut off."""
    if _units(text) <= limit:
        return text
    kept: list[str] = []
    left = limit - 1  # one for the `…`
    for character in text:
        left -= _units(character)
        if left < 0:
            break
        kept.append(character)
    return "".join(kept) + "…"


def wait_after(took_s: float) -> float:
    """The seconds to wait before the next read, after one that took `took_s`. Never more than
    READ_AT_MOST_S: when the PC slept during the read, its hours asleep are in `took_s` too."""
    return min(max(READ_EVERY_S, READ_SHARE * took_s), READ_AT_MOST_S)


def console_is_its_own(attached: Collection[int], pid: int, parent: int, *, in_venv: bool) -> bool:
    """Whether only the icon uses its console, so it may leave it. `attached` is every process
    attached to the console. In a virtual environment the parent is the small launcher that
    `python.exe` is there, which starts the real Python and stays attached."""
    own = {pid, parent} if in_venv else {pid}
    return bool(attached) and set(attached) <= own


def command(python: PurePath, home: PurePath) -> list[str]:
    """The program and its arguments that show the icon of a data folder."""
    return [str(python), "-m", "cats_eye", "--home", str(home), "tray"]


def run_value(python: PurePath, home: PurePath) -> str:
    """The command line saved in the `Run` key, which starts the icon at sign-in."""
    return subprocess.list2cmdline(command(python, home))


def run_length(value: str) -> int:
    """A `Run` value's length as Windows counts it, to compare with RUN_LIMIT."""
    return _units(value)


def is_windowless(python: PurePath) -> bool:
    """Whether this is `pythonw.exe`, which runs with no console window."""
    return python.name.lower() == "pythonw.exe"


def windowless_python(executable: PurePath) -> PurePath:
    """The `pythonw.exe` beside `executable`: it runs with no console window."""
    return executable.with_name("pythonw.exe")


def console_python(executable: PurePath) -> PurePath:
    """`executable`, or the `python.exe` beside it when it is `pythonw.exe` itself."""
    return executable.with_name("python.exe") if is_windowless(executable) else executable


def python_to_use(executable: PurePath, signed: Callable[[PurePath], str | None]) -> PurePath:
    """The Python to start the icon with, for a cats-eye that runs under `executable`: the
    windowless one when it is there and signed, else the one with a console. A PC that starts
    signed programs only would block the first."""
    windowless = windowless_python(executable)
    return windowless if signed(windowless) == "Valid" else console_python(executable)


def python_named(value: str | None, executable: PurePath, home: PurePath) -> PurePath | None:
    """The Python that a `Run` value names, when the value is one that `tray on` could have
    written under `executable` for this data folder; else None. Windows' paths have no case."""
    if value is not None:
        for python in (windowless_python(executable), console_python(executable)):
            if value.casefold() == run_value(python, home).casefold():
                return python
    return None


def start(args: Sequence[str], home: Path) -> None:
    """Start a `command` as a process of its own in the data folder, what it prints added to
    `logs/tray.out`. Raises OSError or `proc.CannotStart` when it cannot be started.

    Not in this process's current folder, which an icon would keep from being renamed or deleted
    for as long as it runs: in a virtual environment on Windows the small launcher that the
    command names stays in the folder it was started in."""
    out = paths.logs_dir(home) / "tray.out"
    out.parent.mkdir(parents=True, exist_ok=True)
    spawned = proc.spawn_detached(args, out, cwd=home)
    if not spawned.left_parent_group:
        with logs.scoped(home, "tray") as log:
            log.warning(
                "the icon started (process %d) could not leave the group of the process that "
                "started it, and may end with it",
                spawned.pid,
            )


def plain_folder(folder: PurePath | str) -> str:
    """A Windows folder in the one form that all its spellings share: no `..`, one kind of slash,
    none at the end and no capitals. A link or a short 8.3 name stays a spelling of its own."""
    return ntpath.normpath(str(folder)).rstrip("\\").lower()


def _folder_mark(home: PurePath) -> str:
    """A short name for a data folder, the same however it is spelled (`plain_folder`)."""
    text = plain_folder(home).encode("utf-8", "surrogatepass")
    return hashlib.sha256(text).hexdigest()[:16]


def lock_name(home: PurePath) -> str:
    """The name of the lock that keeps one icon for each data folder in a sign-in session."""
    return f"Local\\cats-eye-tray-{_folder_mark(home)}"


def window_title(home: PurePath) -> str:
    """The title of the icon's hidden window, by which the icon of a data folder is found."""
    return f"cats-eye tray {_folder_mark(home)}"


class RunKey(Protocol):
    """The icon's value in the registry's `Run` key, which Windows runs at sign-in."""

    def get(self) -> str | None:
        """The saved command line, or None when there is none."""
        ...

    def set(self, value: str) -> None: ...

    def delete(self) -> bool:
        """Remove the value; False when there was none."""
        ...

    def policy_off(self) -> bool | None:
        """Whether a policy keeps `Run` values from starting; None when it could not be read."""
        ...

    def switched_off(self) -> bool:
        """Whether the value's start was switched off in Windows' Startup apps (in Settings or
        Task Manager), which leaves the value there; False too when that could not be read."""
        ...


@dataclass(frozen=True)
class WindowsParts:
    """What the `tray` commands and the doctor need from Windows, so tests can replace it."""

    key: RunKey
    showing: Callable[[], bool]  # whether the icon is up
    close: Callable[[], bool]  # asks the icon to end; False when there was none
    start: Callable[[Sequence[str]], None]  # starts a command on its own
    # a file's Authenticode status word, None when it could not be read
    signed: Callable[[PurePath], str | None]


def windows_parts(home: Path) -> WindowsParts:
    """The real parts, which ask Windows, for this data folder."""
    # Imported here: `tray_win` is empty off Windows, and the doctor asks this module things too.
    from cats_eye import doctor, tray_win

    return WindowsParts(
        key=tray_win.WindowsRunKey(),  # pyright: ignore[reportAttributeAccessIssue]
        showing=lambda: tray_win.showing(home),  # pyright: ignore[reportAttributeAccessIssue]
        close=lambda: tray_win.close(home),  # pyright: ignore[reportAttributeAccessIssue]
        start=lambda args: start(args, home),
        signed=lambda file: doctor.signature_status(doctor.default_run, file),
    )
