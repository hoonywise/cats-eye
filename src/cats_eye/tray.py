"""What the Windows tray icon shows and how it starts: everything it decides, with no Windows
call, so it is tested on every platform. It only reads cats-eye's data.

It imports nothing from Flask or Waitress (see `cats_eye.dashboard`)."""

import contextlib
import hashlib
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, tzinfo
from pathlib import Path, PurePath
from typing import Protocol

from cats_eye import dashboard, db, scheduler, store
from cats_eye.dashboard import day

TIP_LIMIT = 127  # the longest hover line Windows takes, in UTF-16 units
NOT_SERVING = "The dashboard is not running; the keep-alive starts it within 5 minutes."
READ_EVERY_S = 5.0
READ_SHARE = 10  # a wait is at least this many times as long as the read before it
PLATFORM = sys.platform


@dataclass(frozen=True)
class Shown:
    """What the icon shows: its look (`good`, `busy`, `bad`, or `none` when cats-eye's data
    could not be read), its hover line and the address a double-click opens."""

    look: str
    tip: str
    address: str


def tip(words: str, summary: str, *, dashboard_running: bool) -> str:
    """The hover line: the eye's words, the summary and, with no dashboard, NOT_SERVING, which
    stays whole while what is before it is cut."""
    said = _one_line(f"cats-eye: {words}. {summary}")
    if dashboard_running:
        return _cut(said, TIP_LIMIT)
    if not said.endswith("."):
        said += "."
    end = f" {NOT_SERVING}"
    return _cut(said, TIP_LIMIT - _units(end)) + end


def read(home: Path, now: datetime, tz: tzinfo) -> Shown:
    """What the icon shows at `now`, all of it read at one moment. It never raises: whatever goes
    wrong gives the grey look, with the reason in the hover line."""
    try:
        with contextlib.closing(db.connect_to_read(home)) as conn, store.one_reading(conn):
            seen = day.glance(conn, now, tz)
            beat = store.heartbeat(conn, "dashboard")
            running = beat is not None and scheduler.heartbeat_is_fresh(beat.beat_at, now)
            # a dashboard that died leaves its port behind: it counts only while one is running
            serving = dashboard.serving_port(conn) if running else None
            port = serving or dashboard.port_of(conn)
        line = tip(seen.words, seen.summary, dashboard_running=running)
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
    """The seconds to wait before the next read, after one that took `took_s`."""
    return max(READ_EVERY_S, READ_SHARE * took_s)


def console_is_its_own(attached: Collection[int], pid: int, parent: int, *, in_venv: bool) -> bool:
    """Whether only the icon uses its console, so it may leave it. `attached` is every process
    attached to the console. In a virtual environment the parent is the small launcher that
    `python.exe` is there, which starts the real Python and stays attached."""
    own = {pid, parent} if in_venv else {pid}
    return bool(attached) and set(attached) <= own


def run_value(python: PurePath, home: PurePath) -> str:
    """The command line saved in the `Run` key, which starts the icon at sign-in."""
    return subprocess.list2cmdline([str(python), "-m", "cats_eye", "--home", str(home), "tray"])


def windowless_python(executable: PurePath) -> PurePath:
    """The `pythonw.exe` beside `executable`: it runs with no console window."""
    return executable.with_name("pythonw.exe")


def _folder_mark(home: PurePath) -> str:
    """A short name for a data folder, the same whatever case it is written in."""
    text = str(home).lower().encode("utf-8", "surrogatepass")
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


@dataclass(frozen=True)
class WindowsParts:
    """What the `tray` commands and the doctor need from Windows, so tests can replace it."""

    key: RunKey
    showing: Callable[[], bool]  # whether the icon is up
    close: Callable[[], bool]  # asks the icon to end; False when there was none
    start: Callable[[Sequence[str]], None]  # starts a command on its own
    # a file's Authenticode status word, None when it could not be read
    signed: Callable[[PurePath], str | None]
