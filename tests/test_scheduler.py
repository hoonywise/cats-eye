"""The scheduler's tick. Two kinds of test, never mixed in one test (see tests/helpers.py): real
runners on the system clock, and a pretend clock with `fake_spawn`."""

import errno
import logging
import os
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfoNotFoundError

import pytest

from cats_eye import alerts, db, jobsfile, proc, rules, scheduler, store, today
from cats_eye.clock import FakeClock, to_text
from cats_eye.connections import Connection
from cats_eye.model import Change, Check, JobsFile, Request, Run, RunState, State
from cats_eye.stored_secrets import FILE, Given, Secret
from tests.builders import LA, WED, after, at, job, local
from tests.conftest import FakeKeyring
from tests.helpers import (
    OWN_PASSWORD_VALUE,
    FakeSMTP,
    SlowSMTP,
    WatchedClock,
    at_now,
    fake_spawn,
    is_alive,
    latest,
    load,
    pass_time,
    save_mail_settings,
    scheduler_again,
    scheduler_with,
    script,
    state_of,
    ticking,
    wait_until,
)


def _alerts(home: Path) -> list[tuple[str, str]]:
    conn = db.connect(home)
    try:
        return [(row["kind"], row["subject"]) for row in conn.execute("SELECT * FROM alerts")]
    finally:
        conn.close()


def alerts_in_full(home: Path) -> list[tuple[str, int | None, str, str]]:
    conn = db.connect(home)
    try:
        rows = conn.execute("SELECT kind, run_id, subject, body FROM alerts ORDER BY id")
        return [(row["kind"], row["run_id"], row["subject"], row["body"]) for row in rows]
    finally:
        conn.close()


def setting(home: Path, key: str) -> str | None:
    conn = db.connect(home)
    try:
        return store.get_setting(conn, key)
    finally:
        conn.close()


def alert_kinds(home: Path) -> list[str]:
    return [kind for kind, _ in _alerts(home)]


def alert_subjects(home: Path) -> list[str]:
    return [subject for _, subject in _alerts(home)]


def ask(home: Path, req: Request, now) -> int:
    conn = db.connect(home)
    try:
        return store.add_request(conn, req, now)
    finally:
        conn.close()


def answer(home: Path, request_id: int) -> tuple[str, str | None]:
    conn = db.connect(home)
    try:
        return store.request_result(conn, request_id)
    finally:
        conn.close()


def log_of(home: Path) -> str:
    return (home / "logs" / "scheduler.log").read_text()


def runner_ends(home: Path, job_key: str, now, exit_code: int = 0) -> None:
    """Write what a runner writes when its try ends: a pretend clock has no runners."""
    conn = db.connect(home)
    try:
        with db.transaction(conn):
            (running,) = [
                r for r in store.recent_runs(conn, job_key, 10) if r.state is RunState.RUNNING
            ]
            a_job = store.get_job(conn, job_key)
            assert a_job is not None
            ended = rules.finish_try(running, a_job, now, exit_code=exit_code)
            assert store.save_run(conn, ended, only_if_try=running.tries_used)
    finally:
        conn.close()


def recording_spawn(started: list[int]):
    """A pretend spawn that keeps the id of each run it was asked to start a runner for."""

    def spawn(args: Sequence[str], log: Path) -> proc.Spawned:
        started.append(int(args[-1]))
        return proc.Spawned(1, True)

    return spawn


class PretendCheck:
    """A pretend clock's stand-in for a check's process (`proc.Child`), which the test ends:
    `end` is its exit code and the moment it ended, None while it is going; `killed` counts the
    calls to end it."""

    def __init__(self) -> None:
        self.end: tuple[int, datetime] | None = None
        self.killed = 0

    def ended(self) -> tuple[int, datetime] | None:
        return self.end

    def kill_tree(self) -> None:
        """There is no process to end: it is only counted."""
        self.killed += 1


def pretend_checks(monkeypatch: pytest.MonkeyPatch) -> list[PretendCheck]:
    """Asking a check starts no process: each one asked is a PretendCheck, added to the list."""
    asked: list[PretendCheck] = []

    def start(cls, command, **kwargs):
        asked.append(PretendCheck())
        return asked[-1]

    monkeypatch.setattr(proc.Child, "start", classmethod(start))
    return asked


@contextmanager
def scheduler_process(home: Path) -> Iterator[subprocess.Popen[bytes]]:
    """A real scheduler process, ended when the block ends, whatever happened in it."""
    env = {**os.environ, "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring"}
    started = subprocess.Popen(
        [sys.executable, "-m", "cats_eye", "--home", str(home), "scheduler"], env=env
    )
    try:
        yield started
    finally:
        if started.poll() is None:
            started.kill()
        started.wait()


def tries_started(home: Path, job_key: str) -> int:
    """How many tries the job's latest run has: a runner adds one as it starts."""
    conn = db.connect(home)
    try:
        runs = store.recent_runs(conn, job_key, 1)
        return len(store.tries(conn, runs[0].id)) if runs else 0
    finally:
        conn.close()


def scheduler_beat(home: Path) -> store.Heartbeat | None:
    conn = db.connect(home)
    try:
        return store.heartbeat(conn, "scheduler")
    finally:
        conn.close()


# ---------------------------------------------------------------- real runners


def test_a_chain_runs_from_start_to_finish(home):
    s = scheduler_with(
        home,
        job("a", command=script("exit_with.py", 0), start=at_now()),
        job("b", command=script("exit_with.py", 0), start=after("a")),
    )
    ticking(s, lambda: state_of(home, "b") == "succeeded")
    a, b = latest(home, "a"), latest(home, "b")
    assert a.state == "succeeded" and b.due_at == a.ended_at and b.parent_run_id == a.id
    assert (home / "output" / str(b.id) / "try-1.log").exists()


def test_jobs_that_share_something_never_overlap(home, tmp_path):
    log = tmp_path / "times"
    start = at_now()  # once: two readings can fall in two minutes
    s = scheduler_with(
        home,
        *(
            job(k, command=script("mark_start_and_end.py", log, k, 0.3), start=start, shares=("t",))
            for k in "ab"
        ),
    )
    ticking(s, lambda: state_of(home, "a") == state_of(home, "b") == "succeeded")
    assert log.read_text().split() == ["a-start", "a-end", "b-start", "b-end"]


def test_a_check_that_passes_lets_the_job_start(home, tmp_path):
    flag = tmp_path / "ready"
    s = scheduler_with(
        home,
        job(
            "a",
            command=script("exit_with.py", 0),
            start=at_now(),
            waits_for=Check(script("exit_0_if_exists.py", flag), every_s=1),
        ),
    )
    ticking(s, lambda: state_of(home, "a") == "waiting_check", seconds=5)
    flag.touch()
    ticking(s, lambda: state_of(home, "a") == "succeeded")


def filed_secret(home: Path, tmp_path: Path) -> Path:
    """The stored secret report-token, read from a file only, so no password store is touched,
    here or in the runner; the file."""
    env_file = tmp_path / "reports" / ".env"
    env_file.parent.mkdir()
    env_file.write_text("REPORT_TOKEN=from-file\n")
    conn = db.connect(home)
    try:
        store.put_stored_secret(conn, Secret("report-token", False, str(env_file), "REPORT_TOKEN"))
    finally:
        conn.close()
    return env_file


def checked_with_secret(home: Path) -> scheduler.Scheduler:
    """A scheduler with one job, due now, whose check prints the value of report-token."""
    return scheduler_with(
        home,
        job(
            "a",
            command=script("exit_with.py", 0),
            start=at_now(),
            secrets={"REPORT_TOKEN": "report-token"},
            waits_for=Check(script("print_env.py", "REPORT_TOKEN"), every_s=1),
        ),
    )


def check_log(home: Path) -> bytes:
    return (home / "output" / str(latest(home, "a").id) / "check.log").read_bytes()


def test_a_check_is_given_the_jobs_secrets_too(home, tmp_path):
    env_file = filed_secret(home, tmp_path)
    s = checked_with_secret(home)
    ticking(s, lambda: state_of(home, "a") == "succeeded")
    assert check_log(home).splitlines()[:2] == [
        f"cats-eye: REPORT_TOKEN comes from the file {env_file}.".encode(),
        b"from-file",
    ]


def query_checked(home: Path, tmp_path: Path, done: int, **settings) -> scheduler.Scheduler:
    """A scheduler with one job, due now, that waits for `select done from load_log` to say yes
    on the SQLite connection `warehouse`, where `load_log.done` is `done`."""
    path = tmp_path / "warehouse.db"
    db_conn = sqlite3.connect(path)
    db_conn.execute("create table load_log (done integer)")
    db_conn.execute("insert into load_log values (?)", (done,))
    db_conn.commit()
    db_conn.close()
    conn = db.connect(home)
    try:
        store.put_connection(conn, Connection("warehouse", "sqlite", database=str(path)))
    finally:
        conn.close()
    check = Check("", every_s=1, connection="warehouse", query="select done from load_log")
    return scheduler_with(
        home,
        job("a", command=script("exit_with.py", 0), start=at_now(), waits_for=check, **settings),
    )


def check_log_so_far(home: Path) -> bytes:
    try:
        return check_log(home)
    except FileNotFoundError:
        return b""


def test_a_query_check_lets_its_job_start_when_it_says_yes(home, tmp_path):
    s = query_checked(home, tmp_path, 1)
    ticking(s, lambda: state_of(home, "a") == "succeeded")
    assert b'cats-eye: asked "warehouse": yes.' in check_log(home).splitlines()


def test_a_query_check_that_says_no_keeps_its_job_waiting(home, tmp_path):
    s = query_checked(home, tmp_path, 0)
    said = b'cats-eye: asked "warehouse": not yet, the first value is zero.'
    ticking(s, lambda: said in check_log_so_far(home).splitlines())
    assert state_of(home, "a") == "waiting_check"


def test_an_inherited_password_variable_never_reaches_a_query_check(home, tmp_path, monkeypatch):
    """The connection names no password: the account's own variable of that name, and one in the
    job's values, are taken out all the same (stage 3 spec 5.4)."""
    monkeypatch.setenv("CATS_EYE_DB_PASSWORD_WAREHOUSE", "inherited")
    seen: list[dict[str, str]] = []
    real = proc.Child.start

    def start(cls, command, **kwargs):
        seen.append(dict(kwargs["env"]))
        return real(command, **kwargs)

    monkeypatch.setattr(proc.Child, "start", classmethod(start))
    s = query_checked(home, tmp_path, 1, env={**OWN_PASSWORD_VALUE, "REGION": "x"})
    ticking(s, lambda: state_of(home, "a") == "succeeded")
    assert seen
    for env in seen:
        assert not {k for k in env if k.upper() == "CATS_EYE_DB_PASSWORD_WAREHOUSE"}
        assert env["REGION"] == "x"


def test_a_check_is_asked_when_the_record_of_its_secrets_cannot_be_written(
    home, tmp_path, monkeypatch
):
    """The check comes first: a database error writing the record is logged, by its kind, and
    the check is asked all the same, as its interval has already moved on."""
    env_file = filed_secret(home, tmp_path)

    def busy(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(store, "record_secret_uses", busy)  # the runner's own process is spared
    s = checked_with_secret(home)
    ticking(s, lambda: state_of(home, "a") == "succeeded")
    assert check_log(home).splitlines()[:2] == [
        f"cats-eye: REPORT_TOKEN comes from the file {env_file}.".encode(),
        b"from-file",
    ]
    said = (home / "logs" / "scheduler.log").read_text()
    assert "the record of its check's secrets was not written (OperationalError)" in said


def test_a_check_is_asked_when_the_lines_about_its_secrets_cannot_be_written(
    home, tmp_path, monkeypatch
):
    """An output file that cannot be opened for those lines is logged, by its kind, and the
    check is asked all the same."""
    filed_secret(home, tmp_path)
    real = open

    def refused(file, *args, **kwargs):
        if Path(file).name == "check.log":
            raise PermissionError(errno.EACCES, "refused")
        return real(file, *args, **kwargs)

    monkeypatch.setattr(scheduler, "open", refused, raising=False)  # proc opens it for the check
    s = checked_with_secret(home)
    ticking(s, lambda: state_of(home, "a") == "succeeded")
    assert check_log(home).splitlines()[:1] == [b"from-file"]
    said = (home / "logs" / "scheduler.log").read_text()
    assert "the lines about its check's secrets were not written (PermissionError)" in said


def test_a_check_is_asked_when_the_stored_secrets_cannot_be_read(home, tmp_path, monkeypatch):
    """Each entry is not given, for that reason, and the check is asked all the same."""
    filed_secret(home, tmp_path)

    def broken(conn):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(store, "stored_secrets", broken)  # the runner's own process is spared
    s = checked_with_secret(home)
    ticking(s, lambda: state_of(home, "a") == "succeeded")
    reason = "the stored secrets could not be read here: OperationalError"
    assert check_log(home).splitlines()[:2] == [
        f"cats-eye: REPORT_TOKEN was not given: {reason}.".encode(),
        b"(not set)",
    ]


def test_a_lookup_that_does_not_end_holds_up_neither_the_tick_nor_the_check(
    home, tmp_path, monkeypatch
):
    """A secret on a share that does not answer: the scheduler waits CHECK_LOOKUP_S for the
    check's values, then asks it without those it has not found, saying why, and leaves the
    lookup to end on its own. The inherited value of the name is still taken out."""
    monkeypatch.setattr(scheduler, "CHECK_LOOKUP_S", 0.5)
    monkeypatch.setenv("REPORT_TOKEN", "other-tool")
    filed_secret(home, tmp_path)
    real = store.stored_secrets
    release = threading.Event()

    def stuck(conn):
        release.wait(15)
        return real(conn)

    monkeypatch.setattr(store, "stored_secrets", stuck)  # the runner's own process is spared
    s = checked_with_secret(home)
    longest = 0.0
    deadline = time.monotonic() + 20
    try:
        while state_of(home, "a") != "succeeded":
            assert time.monotonic() < deadline, "the job had not run after 20 seconds"
            began = time.monotonic()
            s.tick()
            longest = max(longest, time.monotonic() - began)
            time.sleep(0.1)
    finally:
        release.set()
    late = "looking it up took longer than 0.5 seconds"
    assert longest < 5
    assert check_log(home).splitlines()[:2] == [
        f"cats-eye: REPORT_TOKEN was not given: {late}.".encode(),
        b"(not set)",
    ]
    assert "looking them up took longer than 0.5 seconds" in log_of(home)


def test_a_check_of_a_job_without_secrets_reads_and_records_nothing_about_them(home, monkeypatch):
    touched: list[str] = []

    def read(conn):
        touched.append("read")
        return {}

    def record(*args, **kwargs):
        touched.append("record")

    monkeypatch.setattr(store, "stored_secrets", read)
    monkeypatch.setattr(store, "record_secret_uses", record)
    clk = FakeClock(local(8))
    a = job("a", start=at("08:00"), waits_for=Check(script("exit_with.py", 0), every_s=600))
    s = scheduler_with(home, a, clock=clk, spawn=fake_spawn)
    s.tick()  # asks the check
    assert (home / "output" / str(latest(home, "a").id) / "check.log").exists()
    assert touched == []


def test_a_query_check_leaves_the_record_of_its_jobs_own_secrets(home, tmp_path):
    """A job's command is given its own secrets and its query check its connection's password:
    an ask records the password, and leaves the record of the job's own secrets, and their
    notice, as the job's last start left them."""
    password_file = tmp_path / "warehouse" / ".env"
    password_file.parent.mkdir()
    password_file.write_text("WAREHOUSE_PASSWORD=pw-123\n")
    path = tmp_path / "warehouse.db"
    sqlite3.connect(path).close()
    conn = db.connect(home)
    try:
        secret = Secret("warehouse-password", False, str(password_file), "WAREHOUSE_PASSWORD")
        store.put_stored_secret(conn, secret)
        c = Connection("warehouse", "sqlite", password="warehouse-password", database=str(path))
        store.put_connection(conn, c)  # stored as is: SQLite ignores the password
    finally:
        conn.close()
    a = job(
        "a",
        name="Report refresh",
        start=at("08:00"),
        secrets={"REPORT_TOKEN": "report-token"},
        waits_for=Check("", every_s=600, connection="warehouse", query="select 1"),
    )
    s = scheduler_with(home, a, clock=FakeClock(local(8)), spawn=fake_spawn)
    conn = db.connect(home)
    try:  # its last start got report-token from the file: the kept copy was missing
        reason = 'the stored secret "report-token" has no kept copy here'
        fell_back = Given("REPORT_TOKEN", "report-token", FILE, reason, "line")
        store.record_secret_uses(conn, "a", [fell_back], local(7), None)
        before = today.secret_notices(conn, LA)
    finally:
        conn.close()
    assert [key for key, _ in before] == ["a"]
    s.tick()  # asks the check
    conn = db.connect(home)
    try:
        uses = store.secret_uses(conn)["a"]
        after = today.secret_notices(conn, LA)
    finally:
        conn.close()
    assert [(use.env_name, use.source) for use in uses] == [
        ("REPORT_TOKEN", FILE),
        ("CATS_EYE_DB_PASSWORD_WAREHOUSE", FILE),
    ]
    assert after == before
    assert check_log(home).splitlines()[0] == (
        f'cats-eye: the password of the database connection "warehouse" comes from the file '
        f"{password_file}.".encode()
    )


def test_a_checks_own_time_counts_from_after_its_lookup(home, tmp_path, monkeypatch):
    """A lookup that took longer than a check may run does not count against the check: its
    CHECK_LIMIT_S starts once it is asked."""
    clk = FakeClock(local(8))
    filed_secret(home, tmp_path)
    real = store.stored_secrets

    def slow(conn):
        clk.advance(seconds=scheduler.CHECK_LIMIT_S + 30)
        return real(conn)

    monkeypatch.setattr(store, "stored_secrets", slow)
    a = job(
        "a",
        command="x",
        start=at("08:00"),
        secrets={"REPORT_TOKEN": "report-token"},
        waits_for=Check(script("sleep_then_exit.py", 1.5, 0), every_s=600),
    )
    s = scheduler_with(home, a, clock=clk, spawn=fake_spawn)
    s.tick()  # asks the check, which runs for a second and a half
    clk.advance(seconds=1)
    s.tick()
    deadline = time.monotonic() + 10
    while "its check ended with code 0" not in log_of(home):
        assert "its check was ended" not in log_of(home)
        assert time.monotonic() < deadline, "the check had not ended after 10 seconds"
        time.sleep(0.1)
        s.tick()
    assert state_of(home, "a") in ("waiting_turn", "running")


def test_a_check_that_passed_since_the_last_tick_still_counts(home):
    """Ticks further apart than the check's interval: when it is time to ask again, the last
    check has already passed, and that answer is read before the rules, rather than lost to a
    new check, so the job starts at that tick."""
    always = Check(script("exit_with.py", 0), every_s=1)
    s = scheduler_with(
        home, job("a", command=script("exit_with.py", 0), start=at_now(), waits_for=always)
    )
    for _ in range(4):
        s.tick()
        if state_of(home, "a") != "waiting_check":
            break
        time.sleep(1.2)
    assert state_of(home, "a") in ("running", "succeeded")


def test_a_check_that_hangs_counts_as_not_yet(home, tmp_path, monkeypatch):
    monkeypatch.setattr(scheduler, "CHECK_LIMIT_S", 1)
    pidfile = tmp_path / "check.pid"
    check = Check(script("write_pid_then_sleep.py", pidfile, 3600))  # asked once: every 5 minutes
    s = scheduler_with(
        home, job("a", command=script("exit_with.py", 0), start=at_now(), waits_for=check)
    )

    def check_ended() -> bool:
        return pidfile.exists() and not is_alive(int(pidfile.read_text()))

    longest = 0.0
    deadline = time.monotonic() + 5
    while not check_ended():  # only a tick ends it, once it is older than the limit
        assert time.monotonic() < deadline, "the check was still going after 5 seconds"
        began = time.monotonic()
        s.tick()
        longest = max(longest, time.monotonic() - began)
        time.sleep(0.1)
    s.tick()
    assert state_of(home, "a") == "waiting_check"  # it counted as not yet
    assert longest < 1


def test_a_check_whose_run_stops_waiting_is_ended(home, tmp_path):
    pidfile = tmp_path / "check.pid"
    check = Check(script("write_pid_then_sleep.py", pidfile, 3600))
    s = scheduler_with(
        home, job("a", command=script("exit_with.py", 0), start=at_now(), waits_for=check)
    )
    ticking(s, pidfile.exists, seconds=10)
    ask(home, Request("off", "a"), s.clock.now())
    s.tick()
    assert state_of(home, "a") == "skipped"
    wait_until(lambda: not is_alive(int(pidfile.read_text())), seconds=2)


def test_closing_the_scheduler_ends_its_checks(home, tmp_path):
    pidfile = tmp_path / "check.pid"
    check = Check(script("write_pid_then_sleep.py", pidfile, 3600))
    s = scheduler_with(
        home, job("a", command=script("exit_with.py", 0), start=at_now(), waits_for=check)
    )
    ticking(s, pidfile.exists, seconds=10)
    s.close()
    wait_until(lambda: not is_alive(int(pidfile.read_text())), seconds=2)


@pytest.mark.parametrize("ended", [False, True], ids=["going", "ended"])
def test_closing_the_scheduler_ends_only_the_checks_still_going(home, monkeypatch, ended):
    """A check that has ended was collected by the thread that watched it, so on a Mac its
    process group's number may already be another process's: closing leaves it alone."""
    clk = FakeClock(local(8))
    checks = pretend_checks(monkeypatch)
    ready = Check("ready", every_s=60, up_to_s=600)
    s = scheduler_with(
        home, job("a", command="x", start=at("08:00"), waits_for=ready), clock=clk, spawn=fake_spawn
    )
    s.tick()  # 8:00:00: asks the check
    [check] = checks
    if ended:
        check.end = (1, local(8, 0, 1))  # ended, not yet read by a tick
    s.close()
    assert check.killed == (0 if ended else 1)


def test_a_runner_that_cannot_be_started_fails_the_run(home):
    def broken(args, log):
        raise OSError(errno.EAGAIN, os.strerror(errno.EAGAIN))

    s = scheduler_with(home, job("a", command="x", start=at_now()), spawn=broken)
    s.tick()
    run = latest(home, "a")
    why = f"{os.strerror(errno.EAGAIN)} (BlockingIOError)"
    assert (run.state, run.reason) == ("failed", f"its runner could not be started: {why}")


def test_requests_are_carried_out_and_answered(home):
    s = scheduler_with(home, job("a", command=script("sleep_then_exit.py", 5, 0)), spawn=fake_spawn)
    conn = db.connect(home)
    first = store.add_request(
        conn, Request("run_now", "a", {"with_followers": False}), s.clock.now()
    )
    second = store.add_request(
        conn, Request("run_now", "a", {"with_followers": False}), s.clock.now()
    )
    s.tick()
    assert store.request_result(conn, first) == ("done", None)
    assert store.request_result(conn, second) == ("refused", "it is already running or waiting")
    conn.close()


def test_a_removed_job_that_is_running_still_gets_its_result(home):
    s = scheduler_with(home, job("a", command=script("sleep_then_exit.py", 0.5, 0), start=at_now()))
    ticking(s, lambda: state_of(home, "a") == "running")
    ask(home, Request("load_jobs", None, {"file": {"jobs": {}}}), s.clock.now())
    ticking(s, lambda: state_of(home, "a") == "succeeded")


def test_an_alert_is_recorded_once_and_a_mail_error_does_not_stop_the_tick(
    home, fake_keyring: FakeKeyring
):
    start = at_now()  # once: two readings can fall in two minutes
    s = scheduler_with(
        home,
        job("a", name="Dashboard refresh", command=script("exit_with.py", 3), start=start),
        job("b", command=script("exit_with.py", 0), start=start),
    )
    ticking(s, lambda: state_of(home, "a") == "failed" and state_of(home, "b") == "succeeded")
    s.tick()
    s.tick()
    assert alert_subjects(home) == ["cats-eye: Dashboard refresh failed"]
    assert s.wait_for_mail(10)
    conn = db.connect(home)
    assert alerts.waiting(conn) == (1, "mail is not set up")
    conn.close()


def test_a_killed_scheduler_loses_nothing(home):  # spec 14, "Restarts"
    load(
        home,
        job("a", command=script("sleep_then_exit.py", 1, 0), start=at_now()),
        job("b", command=script("exit_with.py", 0), start=after("a")),
    )
    with scheduler_process(home) as first:
        # Running is saved just before the runner is started: wait for its try, so the kill
        # cannot fall between the two.
        wait_until(lambda: tries_started(home, "a") == 1)
        assert state_of(home, "a") == "running"
        first.kill()
        first.wait()
    wait_until(lambda: state_of(home, "a") == "succeeded", seconds=10)  # the runner finished
    with scheduler_process(home) as second:
        wait_until(lambda: state_of(home, "b") == "succeeded", seconds=20)
        second.terminate()
        second.wait()


def test_two_schedulers_at_once(home):
    env = {**os.environ, "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring"}
    with scheduler_process(home) as first:
        wait_until(lambda: scheduler_beat(home) is not None)
        second = subprocess.run(
            [sys.executable, "-m", "cats_eye", "--home", str(home), "scheduler"],
            capture_output=True,
            text=True,
            env=env,
        )
        first.terminate()
        first.wait()
    assert second.returncode == 3 and "already running" in second.stdout


# ---------------------------------------------------------------- a pretend clock


def test_a_vanished_runner_is_called_interrupted(home, fake_keyring: FakeKeyring):
    clk = FakeClock(local(8))
    s = scheduler_with(home, job("a", command="x", start=at("08:00")), clock=clk, spawn=fake_spawn)
    s.tick()
    pass_time(s, clk, 55)
    assert state_of(home, "a") == "running"
    pass_time(s, clk, 5)  # 60 seconds with no runner checking in
    assert state_of(home, "a") == "interrupted" and alert_kinds(home) == ["interrupted"]


def test_waking_from_sleep_does_not_interrupt_a_running_job(home):  # Review Focus 4
    clk = FakeClock(local(8))
    s = scheduler_with(home, job("a", command="x", start=at("08:00")), clock=clk, spawn=fake_spawn)
    s.tick()
    clk.advance(hours=3)
    s.tick()  # everything slept: no tick for 3 hours
    pass_time(s, clk, 55)
    assert state_of(home, "a") == "running"  # the first minute after waking judges nothing
    conn = db.connect(home)
    store.beat_run(conn, latest(home, "a").id, clk.now())  # the runner woke up too
    conn.close()
    pass_time(s, clk, 30)
    assert state_of(home, "a") == "running"


def test_a_sleep_inside_a_tick_does_not_interrupt_a_running_job(home):
    clk = FakeClock(local(8))
    starts: list[str] = []

    def spawn(args: Sequence[str], log: Path) -> proc.Spawned:
        starts.append(args[-1])
        if len(starts) == 2:  # the PC sleeps 3 hours as b's runner is started
            clk.advance(hours=3)
        return proc.Spawned(1, True)

    s = scheduler_with(
        home,
        job("a", command="x", start=at("08:00")),
        job("b", command="x", start=at("08:01")),
        clock=clk,
        spawn=spawn,
    )
    conn = db.connect(home)
    s.tick()  # 8:00:00 starts a
    a = latest(home, "a")
    while clk.now() < local(8, 1):  # a's runner checks in every second
        clk.advance(seconds=1)
        store.beat_run(conn, a.id, clk.now())
        s.tick()  # at 8:01:00 b starts, and the PC sleeps until 11:01:00
    conn.close()
    clk.advance(seconds=1)
    s.tick()  # the first tick after the wake, before a's runner has checked in again
    assert state_of(home, "a") == "running" and "interrupted" not in alert_kinds(home)


def test_a_clock_set_back_gives_runners_time_again(home, fake_keyring: FakeKeyring):
    clk = FakeClock(local(8))
    s = scheduler_with(home, job("a", command="x", start=at("08:00")), clock=clk, spawn=fake_spawn)
    s.tick()
    pass_time(s, clk, 50)
    clk.set(local(8, 0, 35))  # set back 15 seconds
    s.tick()
    pass_time(s, clk, 55)  # the runner's last beat, at 08:00, is 90 seconds old
    assert state_of(home, "a") == "running"
    pass_time(s, clk, 5)  # a minute after the clock was set back
    assert state_of(home, "a") == "interrupted"


def test_a_clock_set_back_does_not_start_a_job_twice(home):  # Review Focus 4
    clk = FakeClock(local(8, 45))
    s = scheduler_with(home, job("a", command="x", start=at("08:45")), clock=clk, spawn=fake_spawn)
    s.tick()
    clk.set(local(8, 40))
    s.tick()
    clk.set(local(8, 45))
    s.tick()
    clk.advance(seconds=1)
    s.tick()
    conn = db.connect(home)
    assert len(store.recent_runs(conn, "a", 10)) == 1
    conn.close()


def runs_of(home: Path, job_key: str) -> list[tuple[object, RunState]]:
    """The job's runs as (slot, state), newest first."""
    conn = db.connect(home)
    try:
        return [(r.slot, r.state) for r in store.recent_runs(conn, job_key, 20)]
    finally:
        conn.close()


def no_tick_failed(home: Path) -> bool:
    return setting(home, "scheduler.problem") is None and "scheduler_error" not in alert_kinds(home)


def test_a_move_after_the_clock_was_set_back_cannot_take_a_time_that_already_ran(
    home, fake_keyring: FakeKeyring
):
    """refresh ran at 09:00 and the rules planned up to 09:30; then the clock is set back to
    08:30. The 09:00 run still counts: a move cannot make a second run for that time, and no
    tick fails."""
    clk = FakeClock(local(9))
    s = scheduler_with(
        home, job("refresh", command="x", start=at("09:00")), clock=clk, spawn=fake_spawn
    )
    s.tick()
    clk.set(local(9, 10))
    runner_ends(home, "refresh", clk.now())
    s.tick()
    clk.set(local(9, 30))
    s.tick()
    clk.set(local(8, 30))  # the clock is set back
    s.tick()
    asked = ask(home, Request("move", "refresh", {"to": "08:45"}), clk.now())
    s.tick()
    assert answer(home, asked) == ("refused", "it has no run left today")
    clk.set(local(8, 45))
    s.tick()
    pass_time(s, clk, 30)
    assert runs_of(home, "refresh") == [(local(9), RunState.SUCCEEDED)]
    assert no_tick_failed(home)


def test_after_the_clock_was_ahead_a_move_or_a_skip_for_today_does_no_harm(
    home, fake_keyring: FakeKeyring
):
    """The clock ran two days ahead for a while, so the rules made the runs of those days (the
    earlier ones missed). Set right again, those runs still count: a move of today's run is
    refused, a skip takes the first time with no run yet, and no tick fails."""
    thu, fri = date(2026, 12, 10), date(2026, 12, 11)
    clk = FakeClock(local(8))
    s = scheduler_with(
        home, job("refresh", command="x", start=at("08:45")), clock=clk, spawn=fake_spawn
    )
    s.tick()
    clk.set(local(9, day=thu))  # two days ahead
    s.tick()
    runner_ends(home, "refresh", clk.now())
    s.tick()
    clk.set(local(8, 5))  # set right: Tuesday again
    s.tick()
    move = ask(home, Request("move", "refresh", {"to": "10:00"}), clk.now())
    skip = ask(home, Request("skip", "refresh"), clk.now())
    s.tick()
    assert answer(home, move) == ("refused", "it has no run left today")
    assert answer(home, skip) == ("done", None)
    clk.set(local(10))
    s.tick()
    pass_time(s, clk, 30)
    assert runs_of(home, "refresh") == [
        (local(8, 45, day=thu), RunState.SUCCEEDED),
        (local(8, 45, day=WED), RunState.MISSED),
        (local(8, 45), RunState.MISSED),
    ]
    conn = db.connect(home)
    skips = [c.slot for c in store.load_state(conn, clk.now()).changes if c.kind == "skip"]
    conn.close()
    assert skips == [local(8, 45, day=fri)]
    assert no_tick_failed(home)


def test_a_move_of_todays_run_still_moves_it(home):
    clk = FakeClock(local(8))
    s = scheduler_with(
        home, job("refresh", command="x", start=at("08:45")), clock=clk, spawn=fake_spawn
    )
    s.tick()
    asked = ask(home, Request("move", "refresh", {"to": "10:00"}), clk.now())
    s.tick()
    assert answer(home, asked) == ("done", None)
    clk.set(local(8, 45))
    s.tick()
    assert state_of(home, "refresh") is None
    clk.set(local(10))
    s.tick()
    run = latest(home, "refresh")
    assert (run.slot, run.due_at, run.state) == (local(8, 45), local(10), RunState.RUNNING)


def test_a_run_made_for_a_time_that_already_has_one_is_left_unsaved_and_the_tick_goes_on(
    home, fake_keyring: FakeKeyring
):
    """Whatever let it happen (here a move saved by an older cats-eye for a time that had
    already run): the run the rules make for a time that already has a run is left unsaved,
    the move that made it is used, one line is logged, and the rest of the tick is kept."""
    clk = FakeClock(local(9))
    started: list[int] = []
    s = scheduler_with(
        home,
        job("refresh", command="x", start=at("09:00")),
        job("other", command="x", start=at("10:00")),
        clock=clk,
        spawn=recording_spawn(started),
    )
    s.tick()
    runner_ends(home, "refresh", clk.now())
    s.tick()
    ran = latest(home, "refresh")
    conn = db.connect(home)
    before = store.load_state(conn, clk.now())
    bad = Change(-1, "refresh", "move", local(9), local(10), local(23, 59))
    with db.transaction(conn):
        store.save_state(conn, before, replace(before, changes=(bad,)), clk.now())
    conn.close()
    asked = ask(home, Request("off", "refresh"), clk.now())
    clk.set(local(10))
    s.tick()
    other = latest(home, "other")
    assert no_tick_failed(home)
    assert runs_of(home, "refresh") == [(local(9), RunState.SUCCEEDED)]
    assert started == [ran.id, other.id] and other.state is RunState.RUNNING
    assert answer(home, asked) == ("done", None)
    conn = db.connect(home)
    assert [c.used for c in store.load_state(conn, clk.now()).changes] == [True]
    conn.close()
    lines = [line for line in log_of(home).splitlines() if "was not saved" in line]
    assert len(lines) == 1 and "refresh" in lines[0]


def test_loading_jobs_replaces_the_shared_things_too(home):
    clk = FakeClock(local(8))
    s = scheduler_with(home, clock=clk, spawn=fake_spawn)
    conn = db.connect(home)
    store.replace_shared(conn, {"old-thing": None})
    file = {"shared": {"bi-token": {"name": "BI token"}}, "jobs": {}}
    asked = store.add_request(conn, Request("load_jobs", None, {"file": file}), clk.now())
    s.tick()
    assert store.request_result(conn, asked) == ("done", None)
    assert store.shared(conn) == {"bi-token": "BI token"}
    conn.close()


def test_saving_a_job_adds_the_shared_things_it_names(home):
    clk = FakeClock(local(8))
    s = scheduler_with(home, job("a", command="x", start=at("10:00")), clock=clk, spawn=fake_spawn)
    conn = db.connect(home)
    store.replace_shared(conn, {"bi-token": "BI token"})
    entry = {"name": "Report", "command": "x", "folder": ".", "shares": ["bi-token", "new-thing"]}
    asked = store.add_request(
        conn, Request("save_job", "report", {"job": entry, "new": True}), clk.now()
    )
    s.tick()
    assert store.request_result(conn, asked) == ("done", None)
    assert store.shared(conn) == {"bi-token": "BI token", "new-thing": None}
    saved = store.get_job(conn, "report")
    assert saved is not None and saved.changed_on_page
    assert saved.shares == ("bi-token", "new-thing")
    conn.close()


def test_set_shared_replaces_the_table(home):
    clk = FakeClock(local(8))
    s = scheduler_with(home, job("a", command="x", shares=("t",)), clock=clk, spawn=fake_spawn)
    conn = db.connect(home)
    store.replace_shared(conn, {"t": None, "old-thing": "Old"})
    things = {"t": "The thing", "spare": None}
    asked = store.add_request(conn, Request("set_shared", None, {"things": things}), clk.now())
    dropped = store.add_request(conn, Request("set_shared", None, {"things": {}}), clk.now())
    s.tick()
    assert store.request_result(conn, asked) == ("done", None)
    assert store.request_result(conn, dropped) == (
        "refused",
        '"t" is shared by A; change that job first',
    )
    assert store.shared(conn) == things
    conn.close()


def test_a_request_is_read_after_the_runs_that_came_due(home):
    """b starts after a. a ends, so b's run comes due; a skip of b asked at that same moment
    skips b's next run, not the one starting now."""
    clk = FakeClock(local(10))
    s = scheduler_with(
        home,
        job("a", command="x", start=at("10:00", "11:00")),
        job("b", command="x", start=after("a")),
        clock=clk,
        spawn=fake_spawn,
    )
    s.tick()
    runner_ends(home, "a", clk.now())
    asked = ask(home, Request("skip", "b"), clk.now())
    s.tick()
    first = latest(home, "b")
    assert first.state == "running" and answer(home, asked) == ("done", None)
    runner_ends(home, "b", clk.now())
    clk.set(local(11))
    s.tick()
    runner_ends(home, "a", clk.now())
    s.tick()
    then = latest(home, "b")
    assert then.id != first.id and (then.state, then.reason) == ("skipped", "skipped by the owner")


def test_run_now_asked_as_a_run_comes_due_is_refused(home):
    clk = FakeClock(local(8))
    s = scheduler_with(home, job("a", command="x", start=at("08:00")), clock=clk, spawn=fake_spawn)
    asked = ask(home, Request("run_now", "a", {"with_followers": False}), clk.now())
    s.tick()
    run = latest(home, "a")
    assert (run.origin, run.state) == ("schedule", "running")
    assert answer(home, asked) == ("refused", "it is already running or waiting")


def test_a_second_request_is_read_after_the_first(home):
    clk = FakeClock(local(8))
    s = scheduler_with(home, job("a", command="x"), clock=clk, spawn=fake_spawn)
    removal = ask(home, Request("load_jobs", None, {"file": {"jobs": {}}}), clk.now())
    run_now = ask(home, Request("run_now", "a", {"with_followers": False}), clk.now())
    s.tick()
    assert answer(home, removal) == ("done", None)
    assert answer(home, run_now) == ("refused", 'there is no job called "a"')


def test_each_request_is_settled_before_the_next_is_read(home):
    """Two Run nows on one shared thing: the one asked first takes it, though by name the other
    would come first if both waited for one turn."""
    clk = FakeClock(local(8))
    s = scheduler_with(
        home,
        job("a", command="x", shares=("t",)),
        job("b", command="x", shares=("t",)),
        clock=clk,
        spawn=fake_spawn,
    )
    ask(home, Request("run_now", "b", {"with_followers": False}), clk.now())
    ask(home, Request("run_now", "a", {"with_followers": False}), clk.now())
    s.tick()
    assert (state_of(home, "b"), state_of(home, "a")) == ("running", "waiting_turn")


def test_the_effects_of_a_tick_point_at_the_real_runs(home):
    clk = FakeClock(local(8))
    started: list[int] = []
    s = scheduler_with(
        home,
        job("a", command="x", start=at("08:00")),
        job("b", command="x"),
        clock=clk,
        spawn=recording_spawn(started),
    )
    # Three old runs take ids 1 to 3, so a new run's real id is not its temporary one turned round.
    old = tuple(
        Run(-n, "old", "manual", local(7), RunState.SUCCEEDED, local(7), followers_done=True)
        for n in (1, 2, 3)
    )
    empty = State({}, (), (), local(7), local(7))
    conn = db.connect(home)
    with db.transaction(conn):
        store.save_state(conn, empty, State({}, old, (), local(7), local(7)), local(7))
    conn.close()
    ask(home, Request("run_now", "b", {"with_followers": False}), clk.now())
    s.tick()  # a's run comes from the first pass of the rules, b's from the pass after the request
    a, b = latest(home, "a"), latest(home, "b")
    assert (a.id, b.id) == (4, 5) and started == [4, 5]


def test_alerts_are_sent_by_a_thread_of_their_own_that_a_failure_does_not_end(home, monkeypatch):
    clk = FakeClock(local(8))
    s = scheduler_with(home, job("a", command="x", start=at("08:00")), clock=clk, spawn=fake_spawn)
    asked = ask(home, Request("on", "a"), clk.now())
    test_thread = threading.current_thread()
    passes: list[tuple[bool, bool, bool]] = []

    def failing(self, conn, now, **kwargs):
        passes.append(
            (threading.current_thread() is test_thread, conn is s.conn, conn.in_transaction)
        )
        if len(passes) == 1:
            raise RuntimeError("smtp said: password=app-password-123")
        return 0

    monkeypatch.setattr(alerts.Outbox, "send_pending", failing)
    s.tick()
    assert state_of(home, "a") == "running" and answer(home, asked) == ("done", None)
    assert s.wait_for_mail(10)
    log = log_of(home)
    assert "could not send the alerts (RuntimeError)" in log
    assert "app-password-123" not in log and "Traceback" not in log
    assert s.wait_for_mail(10)  # it went on
    assert len(passes) >= 2 and set(passes) == {(False, False, False)}


def test_a_check_that_cannot_start_counts_as_not_yet(home):
    clk = FakeClock(local(8))
    a = job(
        "a",
        command="x",
        start=at("08:00"),
        folder=str(home / "nowhere"),
        waits_for=Check("anything", every_s=60),
    )
    s = scheduler_with(home, a, clock=clk, spawn=fake_spawn)
    s.tick()
    pass_time(s, clk, 60)  # asked again at 08:01
    assert state_of(home, "a") == "waiting_check"
    assert log_of(home).count("the folder does not exist") == 2


def test_a_check_that_passed_before_its_deadline_runs_the_job(home, monkeypatch):
    """The check ends with code 0 a moment before its time is up, and the first tick to read it
    comes at that time: it counts by when it ended, so the job runs, and nobody is told it was
    skipped."""
    clk = FakeClock(local(8))
    checks = pretend_checks(monkeypatch)
    started: list[int] = []
    ready = Check("ready", every_s=60, up_to_s=30, then="skip")  # its time is up at 8:00:30
    a = job("a", command="x", start=at("08:00"), waits_for=ready)
    s = scheduler_with(home, a, clock=clk, spawn=recording_spawn(started))
    s.tick()  # 8:00:00: asks the check
    clk.advance(seconds=15)
    s.tick()  # it is still going
    [check] = checks
    check.end = (0, local(8, 0, 29))
    clk.advance(seconds=15)
    s.tick()  # 8:00:30
    assert started == [latest(home, "a").id]
    assert state_of(home, "a") == "running"
    assert "check" not in alert_kinds(home)


def test_a_check_that_passed_after_its_deadline_does_not_run_a_skip_job(home, monkeypatch):
    """A tick decides before the check's time is up, then is held up (here b's runner takes a
    minute to start) while the check ends with code 0, 30 seconds after its time was up. It
    counts by when it ended: too late, so the job is skipped, as its check says."""
    clk = FakeClock(local(8))
    checks = pretend_checks(monkeypatch)
    started: list[int] = []

    def slow(args: Sequence[str], log: Path) -> proc.Spawned:
        started.append(int(args[-1]))
        clk.advance(seconds=61)
        for check in checks:
            check.end = (0, local(8, 1))
        return proc.Spawned(1, True)

    ready = Check("ready", every_s=60, up_to_s=30, then="skip")  # its time is up at 8:00:30
    s = scheduler_with(
        home,
        job("a", command="x", start=at("08:00"), waits_for=ready),
        job("b", command="x", start=at("08:00")),
        clock=clk,
        spawn=slow,
    )
    s.tick()  # 8:00:00: asks a's check, then starts b's runner, which takes until 8:01:01
    [check] = checks
    assert check.end == (0, local(8, 1)) and started == [latest(home, "b").id]
    s.tick()  # 8:01:01
    run = latest(home, "a")
    assert (run.state, run.reason) == ("skipped", "its check did not pass in time")
    assert started == [latest(home, "b").id]
    assert "check" in alert_kinds(home)


def test_a_runner_that_could_not_start_is_handled_by_the_rules(home, fake_keyring: FakeKeyring):
    clk = FakeClock(local(8))

    def broken(args, log):
        raise OSError("cannot start")

    s = scheduler_with(
        home,
        job("a", command="x", start=at("08:00")),
        job("b", command="x", start=after("a")),
        clock=clk,
        spawn=broken,
    )
    s.tick()
    assert alert_kinds(home) == [] and not latest(home, "a").followers_done
    pass_time(s, clk, 5)  # the next tick: the failure alert, and the job after it
    b = latest(home, "b")
    assert alert_subjects(home) == ["cats-eye: A failed"]
    assert (b.state, b.reason) == ("skipped", "A failed")


def test_a_runner_that_cannot_be_started_is_tried_again_while_tries_are_left(
    home, fake_keyring: FakeKeyring
):
    """As a command that could not start: the job's tries apply. The reason is worded from the
    error's kind, never its text."""
    clk = FakeClock(local(8))

    def broken(args, log):
        raise RuntimeError("password=hunter2")

    s = scheduler_with(
        home,
        job("a", command="x", start=at("08:00"), tries=2, retry_wait_s=300),
        clock=clk,
        spawn=broken,
    )
    s.tick()
    run = latest(home, "a")
    assert (run.state, run.retry_at, run.tries_used) == (RunState.RETRYING, local(8, 5), 1)
    assert run.ended_at is None and run.holds == () and alert_kinds(home) == []
    pass_time(s, clk, 300)  # 08:05: tried again, and again it cannot be started
    run = latest(home, "a")
    assert (run.state, run.retry_at, run.tries_used) == (RunState.RETRYING, local(8, 10), 2)
    pass_time(s, clk, 300)  # 08:10: no tries left
    run = latest(home, "a")
    assert (run.state, run.tries_used, run.ended_at) == (RunState.FAILED, 3, local(8, 10))
    assert run.reason == "its runner could not be started: RuntimeError"
    pass_time(s, clk, 5)
    assert alert_subjects(home) == ["cats-eye: A failed"]
    assert "hunter2" not in log_of(home)


def test_a_runner_that_cannot_be_started_for_a_job_that_cannot_be_found_fails_the_run(
    home, monkeypatch
):
    clk = FakeClock(local(8))

    def broken(args, log):
        raise RuntimeError("no")

    s = scheduler_with(
        home,
        job("a", command="x", start=at("08:00"), tries=2, retry_wait_s=300),
        clock=clk,
        spawn=broken,
    )
    monkeypatch.setattr(store, "get_job", lambda conn, key: None)
    s.tick()
    run = latest(home, "a")
    assert (run.state, run.ended_at) == (RunState.FAILED, local(8))
    assert run.reason == "its runner could not be started: RuntimeError"


def test_a_run_asked_to_stop_whose_runner_cannot_be_started_ends_stopped(
    home, fake_keyring: FakeKeyring
):
    """The stop is read in the tick that gives the run its turn, and then its runner cannot be
    started: the run ends stopped, as its runner would have ended it, not failed. No failure
    alert, and the jobs after it are skipped as after a stopped run, "either way" included."""
    clk = FakeClock(local(8))

    def broken(args, log):
        raise RuntimeError("no")

    s = scheduler_with(
        home,
        job("a", command="x", start=at("08:00")),
        job("b", command="x", start=after("a", either_way=True)),
        job("c", command="x", start=after("a")),
        clock=clk,
        spawn=broken,
    )
    ask(home, Request("stop", "a"), clk.now())
    s.tick()
    a = latest(home, "a")
    assert (a.state, a.stop_requested, a.ended_at) == (RunState.STOPPED, True, local(8))
    assert a.reason is None and a.holds == ()  # as the runner ends a run stopped before it starts
    pass_time(s, clk, 5)
    assert alert_kinds(home) == []
    for key in "bc":
        run = latest(home, key)
        assert (run.state, run.reason) == (RunState.SKIPPED, "A was stopped")


def test_a_runner_that_cannot_be_started_with_no_tries_left_tells_who_did_not_run(
    home, fake_keyring: FakeKeyring
):
    clk = FakeClock(local(8))

    def broken(args, log):
        raise OSError(errno.EAGAIN, os.strerror(errno.EAGAIN))

    s = scheduler_with(
        home,
        job("a", command="x", start=at("08:00")),
        job("b", command="x", start=after("a")),
        job("c", command="x", start=after("b")),
        clock=clk,
        spawn=broken,
    )
    s.tick()
    assert state_of(home, "a") == "failed"
    pass_time(s, clk, 5)
    assert [(kind, subject, body) for kind, _, subject, body in alerts_in_full(home)] == [
        (
            "failed",
            "cats-eye: A failed",
            "A failed.\nWhen: Tue Dec 8, 8:00 AM\n2 jobs after it did not run.\n",
        )
    ]
    assert (state_of(home, "b"), state_of(home, "c")) == ("skipped", "skipped")


def test_one_effect_that_fails_does_not_stop_the_others(home, monkeypatch):
    clk = FakeClock(local(8))
    started: list[int] = []
    s = scheduler_with(
        home,
        job("a", command="x", start=at("08:00"), waits_for=Check("anything")),
        job("b", command="x", start=at("08:00")),
        clock=clk,
        spawn=recording_spawn(started),
    )

    def broken(*args, **kwargs):
        raise RuntimeError("the check broke")

    monkeypatch.setattr(proc.Child, "start", broken)
    s.tick()  # a's check is asked first and fails; b's runner is started all the same
    assert state_of(home, "a") == "waiting_check" and started == [latest(home, "b").id]
    log = log_of(home)
    assert "the check broke" in log and "Traceback" in log


def test_an_alert_that_cannot_be_worded_is_told_plainly_and_the_tick_goes_on(
    home, fake_keyring: FakeKeyring, monkeypatch
):
    clk = FakeClock(local(8))
    started: list[int] = []
    s = scheduler_with(
        home,
        job("a", name="Dashboard refresh", command="x", start=at("08:00")),
        job("b", command="x", start=at("08:01")),
        clock=clk,
        spawn=recording_spawn(started),
    )
    s.tick()
    pass_time(s, clk, 55)

    def broken(*args, **kwargs):
        raise RuntimeError("compose broke")

    monkeypatch.setattr(alerts, "compose", broken)
    pass_time(s, clk, 5)  # 08:01: a's runner is called gone (its alert cannot be worded), b starts
    a = latest(home, "a")
    assert a.state == "interrupted" and alerts_in_full(home) == [
        (
            "interrupted",
            a.id,
            "cats-eye: Dashboard refresh needs attention",
            "Something happened to Dashboard refresh (interrupted) at Tue Dec 8, 8:01 AM, "
            "but cats-eye could not describe it.\nRun: python -m cats_eye runs a\n",
        )
    ]
    assert started == [a.id, latest(home, "b").id]
    log = log_of(home)
    assert "compose broke" in log and "Traceback" in log


def test_an_alert_about_a_job_that_cannot_be_found_is_told_by_its_key(
    home, fake_keyring: FakeKeyring, monkeypatch
):
    clk = FakeClock(local(8))
    s = scheduler_with(home, job("a", command="x", start=at("08:00")), clock=clk, spawn=fake_spawn)
    s.tick()
    pass_time(s, clk, 55)
    monkeypatch.setattr(store, "get_job", lambda conn, key: None)
    pass_time(s, clk, 5)
    assert alert_subjects(home) == ["cats-eye: a needs attention"]


def test_an_alert_is_recorded_with_its_event_even_if_recording_fails_once(
    home, fake_keyring: FakeKeyring, monkeypatch
):
    clk = FakeClock(local(8))
    s = scheduler_with(home, job("a", command="x", start=at("08:00")), clock=clk, spawn=fake_spawn)
    real = alerts.record
    calls: list[str] = []

    def busy_once(*args, **kwargs):
        calls.append(args[1])
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(*args, **kwargs)

    monkeypatch.setattr(alerts, "record", busy_once)
    s.tick()
    pass_time(s, clk, 150)  # called gone at 08:01; that tick cannot record, so it is undone
    assert state_of(home, "a") == "interrupted"
    assert alert_kinds(home) == ["scheduler_error", "interrupted"]
    assert setting(home, "scheduler.problem") is None  # the ticks after it went cleanly


def test_a_job_that_breaks_the_rules_cannot_stop_the_others_silently(
    home, fake_keyring: FakeKeyring, monkeypatch
):
    clk = FakeClock(local(8))
    s = scheduler_with(
        home,
        job("bad", command="x", start=at("09:00")),
        job("good", command="x", start=at("08:00")),
        clock=clk,
        spawn=fake_spawn,
    )
    real = rules.tick

    def breaks_while_bad_is_on(state, now, tz):
        if "bad" in state.jobs and state.jobs["bad"].on:
            raise RuntimeError("a rules bug")
        return real(state, now, tz)

    monkeypatch.setattr(rules, "tick", breaks_while_bad_is_on)
    s.tick()
    pass_time(s, clk, 10)
    assert state_of(home, "good") is None
    assert setting(home, "scheduler.problem") == (
        "the scheduler could not work out what to start (RuntimeError)"
    )
    assert alerts_in_full(home) == [
        (
            "scheduler_error",
            None,
            "cats-eye: the scheduler hit an error",
            "The scheduler could not work out what to start at Tue Dec 8, 8:00 AM. "
            "Jobs may not start until this is fixed.\nRun: python -m cats_eye doctor\n",
        )
    ]
    asked = ask(home, Request("off", "bad"), clk.now())
    pass_time(s, clk, 5)  # the request is still read, and once bad is off the rules work again
    assert answer(home, asked) == ("done", None) and state_of(home, "good") == "running"
    pass_time(s, clk, 5)
    assert setting(home, "scheduler.problem") is None
    assert alert_kinds(home) == ["scheduler_error"]
    log = log_of(home)
    assert "a rules bug" in log and "Traceback" in log


class Records(logging.Handler):
    """Keeps every log record it is given."""

    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def test_a_rule_that_keeps_failing_logs_its_traceback_once(
    home, fake_keyring: FakeKeyring, monkeypatch
):
    clk = FakeClock(local(8))
    s = scheduler_with(home, job("a", command="x", start=at("08:00")), clock=clk, spawn=fake_spawn)

    def broken(*args, **kwargs):
        raise RuntimeError("a rules bug")

    monkeypatch.setattr(rules, "tick", broken)
    kept = Records()
    logger = logging.getLogger("cats_eye.scheduler")  # it does not pass records up to caplog
    logger.addHandler(kept)
    try:
        for _ in range(120):
            clk.advance(seconds=1)
            s.tick()
    finally:
        logger.removeHandler(kept)
    assert len([r for r in kept.records if r.exc_info]) == 1
    assert len(kept.records) <= 3
    assert alert_kinds(home) == ["scheduler_error"]


def test_a_tick_that_cannot_decide_is_made_visible_and_the_next_one_goes_on(
    home, fake_keyring: FakeKeyring, monkeypatch
):
    clk = FakeClock(local(8))
    s = scheduler_with(home, job("a", command="x", start=at("08:00")), clock=clk, spawn=fake_spawn)
    real = store.load_state

    def broken(*args, **kwargs):
        raise sqlite3.DatabaseError("database disk image is malformed")

    monkeypatch.setattr(store, "load_state", broken)
    s.tick()
    pass_time(s, clk, 5)
    assert state_of(home, "a") is None and scheduler_beat(home) is not None
    assert setting(home, "scheduler.problem") == (
        "the scheduler could not work out what to start (DatabaseError)"
    )
    assert alert_kinds(home) == ["scheduler_error"]
    log = log_of(home)
    assert "malformed" in log and "Traceback" in log
    monkeypatch.setattr(store, "load_state", real)
    pass_time(s, clk, 5)
    assert state_of(home, "a") == "running" and setting(home, "scheduler.problem") is None
    assert alert_kinds(home) == ["scheduler_error"]


def test_mail_that_fails_slowly_costs_one_try_every_five_minutes(home, monkeypatch):
    clk = FakeClock(local(8))
    s = scheduler_with(home, clock=clk, spawn=fake_spawn)
    conn = db.connect(home)
    for n in range(10):
        alerts.record(conn, "failed", None, f"old{n}", f"subject {n}", "body", clk.now())
    tried: list[str] = []

    def dropped(c, subject, body):
        tried.append(subject)
        clk.advance(seconds=30)  # a mail server whose packets are dropped: the 30 s timeout
        raise TimeoutError("timed out")

    real = alerts.Outbox.send_pending
    monkeypatch.setattr(
        alerts.Outbox,
        "send_pending",
        lambda self, c, now, **kw: real(self, c, now, send=dropped, **kw),
    )
    s.tick()
    assert s.wait_for_mail(10)
    assert tried == ["subject 0"]
    next_tries = {row[0] for row in conn.execute("SELECT next_try_at FROM alerts")}
    assert next_tries == {to_text(local(8, 5, 30))}  # five minutes after the failure
    pass_time(s, clk, 295)
    assert s.wait_for_mail(10)
    assert tried == ["subject 0"]
    pass_time(s, clk, 5)
    assert s.wait_for_mail(10)
    assert tried == ["subject 0", "subject 1"]  # the one that failed drops behind
    conn.close()


def test_a_slow_mail_server_does_not_delay_a_start(home, fake_keyring, monkeypatch):
    clk = WatchedClock(local(7, 59, 58))
    server = SlowSMTP(clk, seconds=40)  # its STARTTLS answers at 8:00:38
    monkeypatch.setattr("smtplib.SMTP", server.factory)
    started: list[int] = []
    s = scheduler_with(
        home, job("a", command="x", start=at("08:00")), clock=clk, spawn=recording_spawn(started)
    )
    save_mail_settings(home)
    conn = db.connect(home)
    alerts.record(conn, "failed", None, "old", "cats-eye: Old failed", "body", clk.now())
    s.tick()  # 7:59:58: the alert is to be sent
    assert server.began.wait(10)
    clk.advance(seconds=2)
    s.tick()  # 8:00:00: the server has not answered yet
    run = latest(home, "a")
    assert (run.state, run.started_at) == (RunState.RUNNING, local(8)) and started == [run.id]
    for _ in range(38):
        beat = store.heartbeat(conn, "scheduler")
        assert beat is not None and scheduler.heartbeat_is_fresh(beat.beat_at, clk.now())
        clk.advance(seconds=1)
        s.tick()
    assert s.wait_for_mail(10)
    assert server.calls == ["starttls", "login alerts@example.com", "send_message", "quit"]
    assert alerts.waiting(conn) == (0, None)
    conn.close()


def test_an_alert_recorded_just_before_closing_is_sent_by_that_scheduler(
    home, fake_keyring, monkeypatch
):
    """The last tick before a restart recorded an alert, and the mail thread had not looked yet
    when the scheduler closed: closing lets it make one last pass, so the alert goes out now and
    does not wait for the next scheduler."""
    server = FakeSMTP()
    monkeypatch.setattr("smtplib.SMTP", server.factory)
    clk = FakeClock(local(8))
    s = scheduler_with(home, clock=clk, spawn=fake_spawn)
    save_mail_settings(home)
    s.tick()
    assert s.wait_for_mail(10)  # the thread has looked, and waits to be woken
    conn = db.connect(home)
    alerts.record(conn, "failed", None, "a", "cats-eye: A failed", "body", clk.now())
    s.close()
    assert server.calls == ["starttls", "login alerts@example.com", "send_message", "quit"]
    assert alerts.waiting(conn) == (0, None)
    conn.close()


def test_closing_waits_no_longer_for_a_mail_server_that_does_not_answer(
    home, fake_keyring, monkeypatch
):
    clk = WatchedClock(local(8))
    server = SlowSMTP(clk, seconds=40)  # nobody moves the clock: it does not answer
    monkeypatch.setattr("smtplib.SMTP", server.factory)
    monkeypatch.setattr(scheduler, "MAIL_STOP_WAIT_S", 1)
    s = scheduler_with(home, clock=clk, spawn=fake_spawn)
    save_mail_settings(home)
    conn = db.connect(home)
    alerts.record(conn, "failed", None, "a", "cats-eye: A failed", "body", clk.now())
    conn.close()
    began = time.monotonic()
    s.close()
    assert time.monotonic() - began < 2  # the one bound, not one wait after another
    assert server.began.is_set()
    clk.advance(seconds=40)  # the server answers, so the thread it holds ends
    wait_until(lambda: "quit" in server.calls)


def test_a_request_that_breaks_the_rules_is_refused_and_the_others_go_on(home, monkeypatch):
    clk = FakeClock(local(8))
    s = scheduler_with(home, job("a", command="x"), clock=clk, spawn=fake_spawn)
    real = rules.request

    def broken(state, req, now, tz, *, live):
        if req.kind == "skip":
            raise RuntimeError("skip broke")
        return real(state, req, now, tz, live=live)

    monkeypatch.setattr(rules, "request", broken)
    bad = ask(home, Request("skip", "a"), clk.now())
    good = ask(home, Request("run_now", "a", {"with_followers": False}), clk.now())
    s.tick()
    assert answer(home, bad) == ("refused", scheduler.REQUEST_FAILED)
    assert answer(home, good) == ("done", None) and state_of(home, "a") == "running"
    assert "skip broke" in log_of(home)


def test_a_shutdown_request_is_accepted(home):
    clk = FakeClock(local(8))
    s = scheduler_with(home, clock=clk, spawn=fake_spawn)
    asked = ask(home, Request("shutdown"), clk.now())
    s.tick()
    assert answer(home, asked) == ("done", None)


def test_a_restart_sent_while_a_scheduler_starts_is_carried_out(home):
    clk = FakeClock(local(8))
    lock_taken = clk.now()
    clk.advance(seconds=5)
    asked = ask(home, Request("shutdown"), clk.now())  # after the lock, before the first read
    s = scheduler_again(home, clock=clk, lock_taken_at=lock_taken)
    s.tick()
    assert answer(home, asked) == ("done", None)
    assert s.shutdown_asked


def test_a_shutdown_made_before_a_scheduler_took_its_lock_is_cancelled(home):
    clk = FakeClock(local(8))
    old = ask(home, Request("shutdown"), clk.now())
    clk.advance(seconds=5)
    s = scheduler_again(home, clock=clk, lock_taken_at=clk.now())
    s.tick()
    assert answer(home, old) == ("cancelled", None)
    assert not s.shutdown_asked


# ---------------------------------------------------------------- with no scheduler running


def test_requests_can_be_answered_with_no_scheduler_running(home):
    now = local(8)
    a = job("a", start=at("08:00"))
    load(home, a, now=now)
    file = jobsfile.to_dict(JobsFile({"a": a}, {"bi-token": "BI token"}))
    conn = db.connect(home)
    try:
        skip = store.add_request(conn, Request("skip", "a"), now)
        run_now = store.add_request(conn, Request("run_now", "a", {"with_followers": False}), now)
        reload = store.add_request(conn, Request("load_jobs", None, {"file": file}), now)
        assert scheduler.handle_requests(conn, now, LA, live=False) == 3
        assert store.request_result(conn, skip) == ("done", None)
        assert store.request_result(conn, run_now) == ("refused", "the scheduler is not running")
        assert store.request_result(conn, reload) == ("done", None)
        assert store.shared(conn) == {"bi-token": "BI token"}
        assert [row["kind"] for row in conn.execute("SELECT kind FROM changes")] == ["skip"]
        assert store.recent_runs(conn, "a", 5) == []  # no tick: its 08:00 run was not made
        assert scheduler.handle_requests(conn, now, LA, live=False) == 0
    finally:
        conn.close()


def test_with_no_scheduler_running_the_shared_things_are_kept_up_to_date(home):
    """The command line and the dashboard carry out requests themselves when no scheduler runs:
    the shared table changes there as it does in the scheduler."""
    now = local(8)
    load(home, job("a", start=at("08:00")), now=now)
    conn = db.connect(home)
    try:
        entry = {"name": "Report", "command": "x", "folder": ".", "shares": ["bi-token"]}
        store.add_request(conn, Request("save_job", "report", {"job": entry, "new": True}), now)
        assert scheduler.handle_requests(conn, now, LA, live=False) == 1
        assert store.shared(conn) == {"bi-token": None}
        things = {"bi-token": "BI token", "spare": None}
        store.add_request(conn, Request("set_shared", None, {"things": things}), now)
        assert scheduler.handle_requests(conn, now, LA, live=False) == 1
        assert store.shared(conn) == things
    finally:
        conn.close()


def test_a_time_zone_that_cannot_be_read_stops_the_scheduler(
    home, monkeypatch, capsys: pytest.CaptureFixture[str]
):
    def unreadable():
        raise ZoneInfoNotFoundError("no zone")

    monkeypatch.setattr(scheduler, "local_zone", unreadable)
    assert scheduler.run(home, FakeClock(local(8)), max_ticks=1) == 4
    out, err = capsys.readouterr()
    assert out == (
        "The PC's time zone could not be read, so nothing can be scheduled. "
        "Run: python -m cats_eye doctor\n"
    )
    assert err == ""


def job_at_turn(home: Path, run: Run):
    conn = db.connect(home)
    try:
        return store.job_at_turn(conn, run)
    finally:
        conn.close()


@pytest.mark.parametrize("saved_first", [False, True])
def test_a_run_keeps_the_job_its_holds_came_from_when_the_job_is_saved_at_its_turn(
    home, saved_first
):
    """A Run now and a save of the job on the page, read at one tick. Asked first, the run takes
    its turn with the job as it was, and keeps that job, whose shares it holds, though the save
    changes it in the same tick; asked second, it takes its turn, and keeps, the saved job."""
    clk = FakeClock(local(8))
    first = job("nightly-export", command="python export.py", shares=("warehouse",))
    s = scheduler_with(home, first, clock=clk, spawn=fake_spawn)
    then = replace(first, command="python export.py --all", shares=("warehouse", "token"))
    run_now = Request("run_now", first.key, {"with_followers": False})
    save = Request("save_job", first.key, {"job": rules.entry_of(then), "new": False})
    for req in (save, run_now) if saved_first else (run_now, save):
        ask(home, req, clk.now())
    s.tick()
    run = latest(home, first.key)
    kept = job_at_turn(home, run)
    assert run.state is RunState.RUNNING and kept is not None
    assert (kept.command, kept.shares) == (
        (then.command, then.shares) if saved_first else (first.command, first.shares)
    )
    assert run.holds == kept.shares


def test_a_job_saved_after_its_run_took_its_turn_leaves_the_kept_job_alone(home):
    clk = FakeClock(local(8))
    first = job("nightly-export", command="python export.py", shares=("warehouse",))
    s = scheduler_with(home, first, clock=clk, spawn=fake_spawn)
    ask(home, Request("run_now", first.key, {"with_followers": False}), clk.now())
    s.tick()
    then = replace(first, command="python export.py --all", shares=("warehouse", "token"))
    ask(
        home, Request("save_job", first.key, {"job": rules.entry_of(then), "new": False}), clk.now()
    )
    clk.advance(seconds=1)
    s.tick()
    run = latest(home, first.key)
    kept = job_at_turn(home, run)
    assert kept is not None and (kept.command, kept.shares) == (first.command, first.shares)
    assert run.state is RunState.RUNNING and run.holds == kept.shares


def test_each_turn_keeps_the_job_as_it_is_then(home):
    """A try fails with a try left; the job is saved while the run waits to try again. The retry
    takes its turn with the saved job, and keeps it."""
    clk = FakeClock(local(8))
    first = job("nightly-export", command="python export.py", tries=1, retry_wait_s=60)
    s = scheduler_with(home, first, clock=clk, spawn=fake_spawn)
    ask(home, Request("run_now", first.key, {"with_followers": False}), clk.now())
    s.tick()
    runner_ends(home, first.key, clk.now(), exit_code=1)
    then = replace(first, command="python export.py --again", shares=("warehouse",))
    ask(
        home, Request("save_job", first.key, {"job": rules.entry_of(then), "new": False}), clk.now()
    )
    pass_time(s, clk, 60)
    run = latest(home, first.key)
    kept = job_at_turn(home, run)
    assert (run.state, run.tries_used, run.holds) == (RunState.RUNNING, 2, ("warehouse",))
    assert kept is not None and kept.command == then.command


def test_a_turn_whose_job_cannot_be_kept_is_not_given(home, monkeypatch):
    """The job is kept in the transaction that saves the run as running: if it cannot be kept,
    the tick is rolled back, so no runner is started for a run with no job kept."""
    started: list[int] = []
    clk = FakeClock(local(8))
    s = scheduler_with(home, job("nightly-export"), clock=clk, spawn=recording_spawn(started))
    asked = ask(home, Request("run_now", "nightly-export", {"with_followers": False}), clk.now())

    def busy(conn, run_id, a_job):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(store, "keep_job_at_turn", busy)
    s.tick()
    assert started == [] and state_of(home, "nightly-export") is None
    assert answer(home, asked) == ("new", None)
