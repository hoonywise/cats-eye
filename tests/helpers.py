"""Helpers for the tests that start real processes, and for the tests that drive a scheduler."""

import os
import ssl
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from email.message import EmailMessage
from pathlib import Path

from cats_eye import db, mail, proc, scheduler, secrets, store
from cats_eye.clock import Clock, FakeClock, SystemClock
from cats_eye.model import At, Job, Run, State
from tests.builders import LA, at

SCRIPTS = Path(__file__).parent / "scripts"
# A job's own value named as a connection's password is handed over in: that name is refused when
# a job is loaded, in any case on Windows (`jobsfile.kept_for_cats_eye`). Elsewhere a name in
# another case still loads, and must be taken out all the same.
OWN_PASSWORD_VALUE = {} if os.name == "nt" else {"cats_eye_db_password_warehouse": "from-job"}


def script(name: str, *args: object) -> str:
    """A command line running tests/scripts/<name> with the test's own Python, every part quoted."""
    parts = (sys.executable, SCRIPTS / name, *args)
    return " ".join(f'"{part}"' for part in parts)


def wait_until(condition: Callable[[], object], *, seconds: float = 10) -> None:
    """Return once condition() is true; fail the test if it is still false after `seconds`."""
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError(f"still not true after {seconds} seconds")
        time.sleep(0.05)


def is_alive(pid: int) -> bool:
    if sys.platform == "win32":
        listed = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            check=True,
        )
        return f'"{pid}"' in listed.stdout
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # it exists, but belongs to someone else
    return True


class FakeSMTP:
    """A stand-in for `smtplib.SMTP`. `factory` is called like the real class; it never opens a
    connection. `calls` lists what was done, `sent` is the message, `login_error` makes the
    sign-in fail."""

    def __init__(self, login_error: Exception | None = None) -> None:
        self.calls: list[str] = []
        self.address: tuple[str, int] | None = None
        self.timeout: float | None = None
        self.sent: EmailMessage | None = None
        self.login_error = login_error
        self.starttls_error: Exception | None = None
        self.send_error: Exception | None = None
        self.refused: dict[str, tuple[int, bytes]] = {}
        self.context: ssl.SSLContext | None = None

    def factory(self, server: str, port: int, timeout: float | None = None) -> "FakeSMTP":
        self.address = (server, port)
        self.timeout = timeout
        return self

    def starttls(self, *, context: object = None) -> None:
        self.calls.append("starttls")
        self.context = context  # type: ignore[assignment]
        if self.starttls_error is not None:
            raise self.starttls_error

    def login(self, user: str, password: str) -> None:
        self.calls.append(f"login {user}")
        if self.login_error is not None:
            raise self.login_error

    def send_message(self, message: EmailMessage) -> dict[str, tuple[int, bytes]]:
        """Like `smtplib.SMTP.send_message`: the recipients the server refused while taking the
        others (`refused`, empty by default)."""
        self.calls.append("send_message")
        if self.send_error is not None:
            raise self.send_error
        self.sent = message
        return self.refused

    def quit(self) -> None:
        self.calls.append("quit")


class WatchedClock(FakeClock):
    """A pretend clock another thread can wait on (`wait_until`), such as the scheduler's mail
    thread while the test moves the clock on."""

    def __init__(self, start: datetime) -> None:
        super().__init__(start)
        self._moved = threading.Condition()

    def advance(self, seconds: int = 0, minutes: int = 0, hours: int = 0) -> None:
        with self._moved:
            super().advance(seconds=seconds, minutes=minutes, hours=hours)
            self._moved.notify_all()

    def set(self, moment: datetime) -> None:
        with self._moved:
            super().set(moment)
            self._moved.notify_all()

    def wait_until(self, moment: datetime, seconds: float) -> bool:
        """Whether the clock reached `moment` within `seconds` real seconds."""
        with self._moved:
            return self._moved.wait_for(lambda: self.now() >= moment, seconds)


class SlowSMTP(FakeSMTP):
    """A mail server whose STARTTLS answers `seconds` later on the clock, whoever moves the clock
    there; `began` is set as that step begins. If the clock has not got there within GIVE_UP_S
    real seconds, the thread waiting for the server is the one that would move it (the mail is
    sent inside the tick): the step then moves the clock there itself, as that time would have
    passed, so the test fails instead of hanging."""

    GIVE_UP_S = 30

    def __init__(self, clock: WatchedClock, seconds: int) -> None:
        super().__init__()
        self.clock = clock
        self.seconds = seconds
        self.began = threading.Event()

    def starttls(self, *, context: object = None) -> None:
        answered_at = self.clock.now() + timedelta(seconds=self.seconds)
        self.began.set()
        if not self.clock.wait_until(answered_at, self.GIVE_UP_S):
            self.clock.set(answered_at)
        super().starttls(context=context)


def save_mail_settings(home: Path) -> None:
    """Mail settings in the database and the mail password in the password store: ask for a
    pretend one (`fake_keyring`)."""
    conn = db.connect(home)
    try:
        mail.save(
            conn,
            mail.Settings(
                "smtp.example.com",
                587,
                "alerts@example.com",
                "alerts@example.com",
                ("pat@example.com",),
            ),
        )
    finally:
        conn.close()
    secrets.put(mail.PASSWORD_NAME, "app-password")


# ---------------------------------------------------------------- driving a scheduler
#
# Two kinds of scheduler test, never mixed in one test:
# - real runners: the system clock, the PC's own zone, real runner processes and real checks;
# - a pretend clock: a FakeClock, the zone LA and `fake_spawn`, which starts nothing.

_made: list[scheduler.Scheduler] = []


def fake_spawn(args: Sequence[str], log: Path) -> proc.Spawned:
    """Starts nothing: a pretend clock's stand-in for starting a runner."""
    return proc.Spawned(1, True)


def load(home: Path, *jobs: Job, now: datetime | None = None) -> None:
    """Save the jobs as if they were loaded an hour ago, with `scheduled_through` one minute ago,
    so a job due this minute starts at the first tick."""
    now = now or SystemClock().now()
    an_hour_ago = now - timedelta(hours=1)
    loaded = {
        j.key: j if j.on_since is not None else replace(j, on_since=an_hour_ago) for j in jobs
    }
    empty = State({}, (), (), an_hour_ago, an_hour_ago)
    conn = db.connect(home)
    try:
        with db.transaction(conn):
            after = State(loaded, (), (), now - timedelta(minutes=1), an_hour_ago)
            store.save_state(conn, empty, after, now)
    finally:
        conn.close()


def scheduler_with(
    home: Path,
    *jobs: Job,
    clock: Clock | None = None,
    spawn: Callable[[Sequence[str], Path], proc.Spawned] | None = None,
) -> scheduler.Scheduler:
    """A scheduler for these jobs, saved as `load` saves them. Given a clock (a FakeClock), it
    has the zone LA; without one, the system clock and the PC's own zone. The conftest closes it
    after the test, ending any check it still has going."""
    load(home, *jobs, now=(clock or SystemClock()).now())
    made = scheduler.Scheduler(
        home,
        clock or SystemClock(),
        tz=LA if clock is not None else None,
        spawn=spawn if spawn is not None else proc.spawn_detached,
    )
    _made.append(made)
    return made


def scheduler_again(
    home: Path,
    *,
    clock: Clock,
    spawn: Callable[[Sequence[str], Path], proc.Spawned] | None = None,
    lock_taken_at: datetime | None = None,
) -> scheduler.Scheduler:
    """Another scheduler on the same data folder with its jobs as they are, as after a restart: a
    pretend clock and the zone LA. The conftest closes it after the test."""
    made = scheduler.Scheduler(
        home,
        clock,
        tz=LA,
        spawn=spawn if spawn is not None else proc.spawn_detached,
        lock_taken_at=lock_taken_at,
    )
    _made.append(made)
    return made


def close_schedulers() -> None:
    """Close every scheduler `scheduler_with` made."""
    while _made:
        _made.pop().close()


def at_now() -> At:
    """A rule for this minute, local time. In a minute's last two seconds it waits for the next
    minute, so the minute it names is still on when the scheduler is made."""
    now = datetime.now()
    if now.second >= 58:
        time.sleep(60.05 - now.second - now.microsecond / 1_000_000)
        now = datetime.now()
    return at(now.strftime("%H:%M"))


def ticking(s: scheduler.Scheduler, until: Callable[[], object], *, seconds: float = 20) -> None:
    """Tick with short real sleeps until the condition holds; fail after `seconds`."""
    deadline = time.monotonic() + seconds
    while True:
        s.tick()
        if until():
            return
        if time.monotonic() > deadline:
            raise AssertionError(f"still not true after {seconds} seconds")
        time.sleep(0.1)


def pass_time(s: scheduler.Scheduler, clk: FakeClock, seconds: int) -> None:
    """Advance the clock 5 seconds at a time and tick after each step, as a live scheduler ticks
    all along."""
    left = seconds
    while left > 0:
        step = min(5, left)
        clk.advance(seconds=step)
        s.tick()
        left -= step


def latest(home: Path, job_key: str) -> Run:
    """The job's run with the latest due time (ties go to the one made last)."""
    conn = db.connect(home)
    try:
        runs = store.recent_runs(conn, job_key, 1)
    finally:
        conn.close()
    assert runs, f'"{job_key}" has no runs'
    return runs[0]


def state_of(home: Path, job_key: str) -> str | None:
    """The state of the job's latest run, or None when it has none."""
    conn = db.connect(home)
    try:
        runs = store.recent_runs(conn, job_key, 1)
    finally:
        conn.close()
    return runs[0].state.value if runs else None


class FakeRunKey:
    """Stands in for the tray icon's value in the registry's `Run` key (see `tray.RunKey`).
    `error` is raised by whatever reads it."""

    def __init__(
        self,
        value: str | None = None,
        *,
        policy: bool | None = False,
        off: bool = False,
        error: Exception | None = None,
    ) -> None:
        self.value, self.policy, self.off, self.error = value, policy, off, error

    def get(self) -> str | None:
        if self.error is not None:
            raise self.error
        return self.value

    def set(self, value: str) -> None:
        raise AssertionError("doctor changes nothing")

    def delete(self) -> bool:
        raise AssertionError("doctor changes nothing")

    def policy_off(self) -> bool | None:
        if self.error is not None:
            raise self.error
        return self.policy

    def switched_off(self) -> bool:
        return self.off
