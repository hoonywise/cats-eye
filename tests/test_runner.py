import sqlite3
import sys
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from cats_eye import db, proc, rules, runner, sql_files, store, today
from cats_eye.clock import SystemClock, local_zone, show
from cats_eye.connections import Connection
from cats_eye.model import Job, Request, Run, RunState, SqlExport, State
from cats_eye.stored_secrets import Act, Secret, change
from tests.builders import job
from tests.conftest import FakeKeyring, RaisingKeyring
from tests.helpers import OWN_PASSWORD_VALUE, is_alive, scheduler_with, script, wait_until

NOW = SystemClock().now()
EMPTY = State({}, (), (), NOW, NOW)


def gone_soon(pidfile: Path) -> None:
    """The process whose id is in pidfile is gone, or the test fails. It is waited for, up to 5
    seconds: on Windows the process list has shown one for a moment after the kill returned. One
    that really outlived the kill stays listed, and the test still fails."""
    wait_until(lambda: not is_alive(int(pidfile.read_text())), seconds=5)


def save(home: Path, a_job: Job, **fields) -> int:
    """Save the job and a running run of it (try 1 under way); the run's id."""
    base = Run(
        -1,
        a_job.key,
        "manual",
        NOW,
        RunState.RUNNING,
        NOW,
        started_at=NOW,
        beat_at=NOW,
        tries_used=1,
    )
    state = replace(EMPTY, jobs={a_job.key: a_job}, runs=(replace(base, **fields),))
    conn = db.connect(home)
    try:
        with db.transaction(conn):
            ids = store.save_state(conn, EMPTY, state, NOW)
    finally:
        conn.close()
    return ids[-1]


def later(home: Path, seconds: float, act) -> threading.Thread:
    """Call act(conn), on a connection of its own, after `seconds`, from another thread."""

    def work() -> None:
        time.sleep(seconds)
        conn = db.connect(home)
        try:
            act(conn)
        finally:
            conn.close()

    thread = threading.Thread(target=work)
    thread.start()
    return thread


def ran(
    home: Path,
    a_job: Job,
    *,
    stop_after: float | None = None,
    interrupt_after: float | None = None,
    beat_every: float | None = None,
) -> Run:
    run_id = save(home, a_job)
    threads = []
    if stop_after is not None:

        def stop(conn: sqlite3.Connection) -> None:
            conn.execute("UPDATE runs SET stop_requested = 1 WHERE id = ?", (run_id,))

        threads.append(later(home, stop_after, stop))
    if interrupt_after is not None:

        def interrupt(conn: sqlite3.Connection) -> None:
            run = store.get_run(conn, run_id)
            assert run is not None
            store.save_run(
                conn, replace(run, state=RunState.INTERRUPTED, ended_at=SystemClock().now())
            )

        threads.append(later(home, interrupt_after, interrupt))
    code = runner.run(
        home,
        run_id,
        SystemClock(),
        poll_every=0.05,
        beat_every=5.0 if beat_every is None else beat_every,
    )
    for thread in threads:
        thread.join()
    assert code == 0
    conn = db.connect(home)
    try:
        run = store.get_run(conn, run_id)
    finally:
        conn.close()
    assert run is not None
    return run


def tries_of(home: Path, run_id: int):
    conn = db.connect(home)
    try:
        return store.tries(conn, run_id)
    finally:
        conn.close()


def output_of(home: Path, run: Run, number: int = 1) -> bytes:
    return (home / "output" / str(run.id) / f"try-{number}.log").read_bytes()


def test_exit_code_0_succeeds(home):
    run = ran(home, job("a", command=script("exit_with.py", 0)))
    (one,) = tries_of(home, run.id)
    assert run.state == "succeeded" and run.ended_at is not None
    assert (one.number, one.exit_code, one.result, one.output) == (
        1,
        0,
        "succeeded",
        f"output/{run.id}/try-1.log",
    )
    assert one.ended_at is not None


def test_another_code_fails(home):
    assert ran(home, job("a", command=script("exit_with.py", 3))).state == "failed"


def test_a_not_yet_code(home):
    run = ran(home, job("a", command=script("exit_with.py", 75), not_yet=frozenset({75})))
    assert run.state == "not_yet"


def test_a_failure_with_a_try_left_waits_to_try_again(home):
    run = ran(home, job("a", command=script("exit_with.py", 1), tries=1, retry_wait_s=300))
    (one,) = tries_of(home, run.id)
    assert run.state == "retrying" and run.retry_at is not None and run.ended_at is None
    assert one.result == "failed" and one.exit_code == 1


def test_output_and_errors_are_kept_as_they_came(home):
    run = ran(home, job("a", command=script("noisy.py")))
    data = output_of(home, run)
    assert b"out" in data and b"err" in data and b"\xff\xfe" in data


def test_plain_values_are_added_to_the_environment(home):
    run = ran(home, job("a", command=script("print_env.py", "REGION"), env={"REGION": "west"}))
    assert b"west" in output_of(home, run)


def token_job() -> Job:
    """A job that prints the value it is given as REPORT_TOKEN, from the stored secret
    report-token."""
    return job(
        "a",
        command=script("print_env.py", "REPORT_TOKEN"),
        secrets={"REPORT_TOKEN": "report-token"},
    )


def uses_of(home: Path) -> list[store.Use]:
    conn = db.connect(home)
    try:
        return store.secret_uses(conn)["a"]
    finally:
        conn.close()


def test_a_kept_secret_reaches_the_job_and_its_line_comes_first(home, fake_keyring: FakeKeyring):
    conn = db.connect(home)
    try:
        change(conn, Act("set", "report-token", value="tok-123"))
    finally:
        conn.close()
    run = ran(home, token_job())
    assert output_of(home, run).splitlines() == [
        b'cats-eye: REPORT_TOKEN is the kept copy of the stored secret "report-token".',
        b"tok-123",
    ]
    (use,) = uses_of(home)
    assert (use.env_name, use.secret, use.source, use.reason, use.run_id) == (
        "REPORT_TOKEN",
        "report-token",
        "kept",
        None,
        run.id,
    )


def test_a_store_that_fails_at_start_falls_back_and_says_only_its_kind(
    home, raising_keyring: RaisingKeyring, tmp_path
):
    env_file = tmp_path / "reports" / ".env"
    env_file.parent.mkdir()
    env_file.write_text("REPORT_TOKEN=from-file\n")
    conn = db.connect(home)
    try:
        store.put_stored_secret(conn, Secret("report-token", True, str(env_file), "REPORT_TOKEN"))
    finally:
        conn.close()
    run = ran(home, token_job())
    data = output_of(home, run)
    line = f"cats-eye: REPORT_TOKEN comes from the file {env_file}, because the password store "
    line += "failed: Exception."
    assert data.splitlines() == [line.encode(), b"from-file"]
    assert raising_keyring.asked == 1
    (use,) = uses_of(home)
    assert (use.source, use.reason) == ("file", "the password store failed: Exception")
    said = RaisingKeyring.SAID
    assert said.encode() not in data and said not in runner_log(home)


def test_an_inherited_value_of_the_same_name_is_not_passed_on(
    home, fake_keyring: FakeKeyring, monkeypatch
):
    monkeypatch.setenv("REPORT_TOKEN", "other-tool")  # another tool's, in the account
    run = ran(home, token_job())
    data = output_of(home, run)
    assert data.splitlines() == [
        b'cats-eye: REPORT_TOKEN was not given: there is no stored secret "report-token" here.',
        b"(not set)",
    ]
    assert b"other-tool" not in data
    assert uses_of(home)[0].source == "unknown"


def test_stored_secrets_that_cannot_be_read_are_not_given_and_the_job_starts(
    home, fake_keyring: FakeKeyring, monkeypatch
):
    """A database error reading what the stored secrets are: each is not given, for that reason
    (not "there is no stored secret here", which would be false), its inherited name is taken
    out, and the job starts (spec 5.4). The error is logged by its kind."""
    monkeypatch.setenv("REPORT_TOKEN", "other-tool")

    def broken(conn):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(store, "stored_secrets", broken)
    run = ran(home, token_job())
    (one,) = tries_of(home, run.id)
    reason = "the stored secrets could not be read here: OperationalError"
    assert run.state == "succeeded" and (one.exit_code, one.result) == (0, "succeeded")
    assert output_of(home, run).splitlines() == [
        f"cats-eye: REPORT_TOKEN was not given: {reason}.".encode(),
        b"(not set)",
    ]
    (use,) = uses_of(home)
    assert (use.source, use.reason) == ("none", reason)
    assert "the stored secrets could not be read (OperationalError)" in runner_log(home)


def test_any_database_error_writing_the_secret_record_lets_the_job_run(
    home, fake_keyring: FakeKeyring, monkeypatch
):
    def broken(*args, **kwargs):
        raise sqlite3.DatabaseError("file is not a database")

    monkeypatch.setattr(store, "record_secret_uses", broken)
    run = ran(home, token_job())
    (one,) = tries_of(home, run.id)
    assert run.state == "succeeded" and (one.exit_code, one.result) == (0, "succeeded")
    assert "the database failed (DatabaseError); no secret record" in runner_log(home)


def test_a_fresh_heartbeat_is_written_before_the_secrets_are_found(
    home, fake_keyring: FakeKeyring, monkeypatch
):
    """Finding the values can take a while (a file on a slow share), and a run is judged by its
    last heartbeat: one is written as its try starts, before they are looked for."""
    run_id = save(home, token_job(), beat_at=NOW - timedelta(minutes=5))
    real = store.stored_secrets
    beats: list[datetime | None] = []

    def read(conn):
        beats.append(stored(home, run_id).beat_at)
        return real(conn)

    monkeypatch.setattr(store, "stored_secrets", read)
    assert runner.run(home, run_id, SystemClock(), poll_every=0.05) == 0
    (one,) = tries_of(home, run_id)
    (beat,) = beats
    assert beat is not None and beat >= one.started_at


def test_a_run_found_moved_on_by_that_heartbeat_is_never_started(
    home, fake_keyring: FakeKeyring, monkeypatch
):
    """The scheduler called the run interrupted just after its try was recorded: its command is
    never started, nor its secrets looked for, and the try ends interrupted."""
    run_id = save(home, token_job())
    real = store.beat_run

    def interrupted_first(conn, *args, **kwargs):
        run = store.get_run(conn, run_id)
        assert run is not None
        store.save_run(conn, replace(run, state=RunState.INTERRUPTED, ended_at=NOW))
        monkeypatch.setattr(store, "beat_run", real)
        return real(conn, *args, **kwargs)

    def never(*args, **kwargs):
        raise AssertionError("not to be called")

    monkeypatch.setattr(store, "beat_run", interrupted_first)
    monkeypatch.setattr(store, "stored_secrets", never)
    monkeypatch.setattr(proc.Child, "start", never)
    assert runner.run(home, run_id, SystemClock(), poll_every=0.05) == 0
    (one,) = tries_of(home, run_id)
    assert stored(home, run_id).state == "interrupted"
    assert one.result == "interrupted" and one.ended_at is not None


def keep_token(home: Path) -> None:
    """Keep a copy of report-token, tok-123, in the test's password store."""
    conn = db.connect(home)
    try:
        change(conn, Act("set", "report-token", value="tok-123"))
    finally:
        conn.close()


def beats_counted(monkeypatch) -> list[bool]:
    """One entry for each heartbeat the runner writes from here on."""
    real = store.beat_run
    beats: list[bool] = []

    def counted(*args, **kwargs):
        beats.append(True)
        return real(*args, **kwargs)

    monkeypatch.setattr(store, "beat_run", counted)
    return beats


def test_a_slow_lookup_keeps_the_heartbeat_going_and_the_job_runs_to_its_end(
    home, fake_keyring: FakeKeyring, monkeypatch
):
    """A file on a share that does not answer, or a password store waiting on a dialog, can hold
    the values back for longer than a run may go without a heartbeat: the runner keeps beating
    while it waits, and the job then runs."""
    keep_token(home)
    beats = beats_counted(monkeypatch)
    real = fake_keyring.get_password
    during: list[int] = []

    def slow(service: str, username: str) -> str | None:
        before = len(beats)
        wait_until(lambda: len(beats) >= before + 3, seconds=5)
        during.append(len(beats) - before)
        return real(service, username)

    monkeypatch.setattr(fake_keyring, "get_password", slow)
    run_id = save(home, token_job())
    assert runner.run(home, run_id, Stepping(NOW), poll_every=0.05, beat_every=0.1) == 0
    run = stored(home, run_id)
    assert run.state == "succeeded" and output_of(home, run).splitlines()[-1] == b"tok-123"
    assert during and during[0] >= 3


def test_a_stop_asked_while_the_secrets_are_looked_up_ends_the_try_unstarted(
    home, fake_keyring: FakeKeyring, monkeypatch
):
    """The owner stops the run while its password store waits on a dialog: the command is never
    started, and the try ends stopped, as a stop asked before it began ends it."""
    keep_token(home)
    run_id = save(home, token_job())
    release = threading.Event()
    real_get = fake_keyring.get_password

    def stopped_meanwhile(service: str, username: str) -> str | None:
        conn = db.connect(home)
        try:
            conn.execute("UPDATE runs SET stop_requested = 1 WHERE id = ?", (run_id,))
        finally:
            conn.close()
        release.wait(3)
        return real_get(service, username)

    real_start = proc.Child.start
    starts = []

    def counted(*args, **kwargs):
        starts.append(args)
        return real_start(*args, **kwargs)

    monkeypatch.setattr(fake_keyring, "get_password", stopped_meanwhile)
    monkeypatch.setattr(proc.Child, "start", counted)
    try:
        assert runner.run(home, run_id, SystemClock(), poll_every=0.05) == 0
    finally:
        release.set()
    run = stored(home, run_id)
    (one,) = tries_of(home, run_id)
    assert starts == []
    assert run.state == "stopped" and (one.exit_code, one.result) == (None, "stopped")


def test_the_time_limit_counts_from_the_commands_start_not_from_the_lookup(
    home, fake_keyring: FakeKeyring, monkeypatch
):
    keep_token(home)
    seconds = [0.0]
    real = fake_keyring.get_password

    def slow(service: str, username: str) -> str | None:
        seconds[0] += 1000  # the lookup alone takes longer than the job may run
        return real(service, username)

    monkeypatch.setattr(fake_keyring, "get_password", slow)
    a_job = replace(token_job(), command=script("sleep_then_exit.py", 0.5, 0), too_long_s=60)
    run_id = save(home, a_job)
    code = runner.run(home, run_id, SystemClock(), poll_every=0.05, monotonic=lambda: seconds[0])
    assert code == 0 and stored(home, run_id).state == "succeeded"


def test_a_job_without_secrets_does_no_more_than_before_stored_secrets(home, monkeypatch):
    """No heartbeat before its command, no read of the stored secrets and no record: only the
    heartbeat its command's watch begins with."""
    beats = beats_counted(monkeypatch)
    touched: list[str] = []

    def read(conn):
        touched.append("read")
        return {}

    def record(*args, **kwargs):
        touched.append("record")

    monkeypatch.setattr(store, "stored_secrets", read)
    monkeypatch.setattr(store, "record_secret_uses", record)
    run = ran(home, job("a", command=script("exit_with.py", 0)))
    assert run.state == "succeeded"
    assert touched == [] and len(beats) == 1


def test_a_job_without_secrets_writes_no_secret_lines(home, fake_keyring: FakeKeyring):
    run = ran(home, job("a", command=script("print_env.py", "REPORT_TOKEN")))
    assert not output_of(home, run).startswith(b"cats-eye:")
    conn = db.connect(home)
    try:
        assert store.secret_uses(conn) == {}
    finally:
        conn.close()


class SteppedClock:
    """A wall clock that reads `start` once, then `start + seconds` ever after: one stepped by a
    time sync, or a whole-second clock that turned over, just after the run began."""

    def __init__(self, seconds: int) -> None:
        self._start = SystemClock().now()
        self._seconds = seconds
        self._read = False

    def now(self):
        if not self._read:
            self._read = True
            return self._start
        return self._start + timedelta(seconds=self._seconds)


def test_a_time_limit_is_not_cut_short_by_the_wall_clock(home):
    run_id = save(home, job("a", command=script("sleep_then_exit.py", 1, 0), too_long_s=5))
    assert runner.run(home, run_id, SteppedClock(5), poll_every=0.05) == 0
    assert stored(home, run_id).state == "succeeded"


def test_a_time_limit_is_measured_on_the_monotonic_clock_it_is_given(home):
    run_id = save(home, job("a", command=script("sleep_then_exit.py", 60, 0), too_long_s=3))
    ticks = iter(range(1000))  # each reading one second later
    code = runner.run(
        home, run_id, SystemClock(), poll_every=0.05, monotonic=lambda: float(next(ticks))
    )
    (one,) = tries_of(home, run_id)
    assert code == 0 and stored(home, run_id).state == "timed_out"
    assert one.result == "timed_out"


@pytest.mark.parametrize(
    ("platform", "clock"),
    [
        ("darwin", "CLOCK_MONOTONIC"),  # time.monotonic stops while asleep there; this does not
        ("linux", "CLOCK_BOOTTIME"),
        ("win32", None),  # time.monotonic (QueryPerformanceCounter) counts sleep
        ("freebsd14", None),
    ],
)
def test_the_runner_measures_its_limit_with_a_clock_that_counts_sleep(
    monkeypatch: pytest.MonkeyPatch, platform: str, clock: str | None
):
    """Sleep cannot be simulated, so check the clock it chooses on each system: a named clock is
    read with `time.clock_gettime`, else it is `time.monotonic`. The clocks are pretend ones, so
    every system is checked on every system."""
    numbers = {"CLOCK_MONOTONIC": 6, "CLOCK_BOOTTIME": 7}
    read: list[int] = []

    def clock_gettime(clock_id: int) -> float:
        read.append(clock_id)
        return 42.0

    monkeypatch.setattr(sys, "platform", platform)
    for name, number in numbers.items():
        monkeypatch.setattr(time, name, number, raising=False)
    monkeypatch.setattr(time, "clock_gettime", clock_gettime, raising=False)
    chosen = runner._awake_clock()
    if clock is None:
        assert chosen is time.monotonic
        assert read == []
    else:
        assert chosen() == 42.0
        assert read == [numbers[clock]]


def test_a_timed_out_try_records_no_exit_code(home):
    run = ran(home, job("a", command=script("sleep_then_exit.py", 60, 0), too_long_s=2))
    (one,) = tries_of(home, run.id)
    assert run.state == "timed_out"
    assert (one.exit_code, one.result) == (None, "timed_out")


def test_too_long_stops_the_whole_tree(home, tmp_path):
    pidfile = tmp_path / "grandchild.pid"
    run = ran(home, job("a", command=script("grandchild.py", pidfile), too_long_s=3))
    (one,) = tries_of(home, run.id)
    assert run.state == "timed_out" and one.result == "timed_out"
    wait_until(lambda: pidfile.exists())
    gone_soon(pidfile)


def test_a_stop_request_stops_it(home):
    run = ran(home, job("a", command=script("sleep_then_exit.py", 60, 0)), stop_after=0.3)
    (one,) = tries_of(home, run.id)
    assert run.state == "stopped" and run.stop_requested and one.result == "stopped"
    assert one.exit_code is None


def test_a_stop_request_made_as_the_command_ends_is_kept_and_does_not_change_the_result(home):
    run_id = save(home, job("a", command=script("sleep_then_exit.py", 0.3, 0)))
    asked = []

    def sleep(seconds: float) -> None:
        if not asked:  # the first pause: the command ends, and only then the request comes
            time.sleep(0.8)
            conn = db.connect(home)
            conn.execute("UPDATE runs SET stop_requested = 1 WHERE id = ?", (run_id,))
            conn.close()
            asked.append(True)

    assert runner.run(home, run_id, SystemClock(), poll_every=0.05, sleep=sleep) == 0
    conn = db.connect(home)
    run = store.get_run(conn, run_id)
    conn.close()
    assert run is not None and run.state == "succeeded" and run.stop_requested


def test_a_run_asked_to_stop_before_its_command_starts_is_not_started(home, tmp_path, monkeypatch):
    """The stop came after the scheduler gave the run its turn and before its runner began:
    the command never starts, the try is recorded and the run ends stopped, as a stop while
    running ends it."""
    marker = tmp_path / "ran.txt"
    run_id = save(home, job("a", command=script("write_later.py", marker, 0)), stop_requested=True)
    real = proc.Child.start
    starts = []

    def counted(*args, **kwargs):
        starts.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(proc.Child, "start", counted)
    assert runner.run(home, run_id, SystemClock(), poll_every=0.05) == 0
    run = stored(home, run_id)
    (one,) = tries_of(home, run_id)
    assert starts == []
    assert run.state == "stopped" and run.ended_at is not None and run.holds == ()
    assert (one.number, one.exit_code, one.result) == (1, None, "stopped")
    assert one.ended_at is not None
    time.sleep(0.5)
    assert not marker.exists()


def in_the_way(home: Path, run_id: int) -> Path:
    """A file where the run's output folder would be made."""
    (home / "output").mkdir(exist_ok=True)
    blocker = home / "output" / str(run_id)
    blocker.write_text("in the way")
    return blocker


def runner_log(home: Path) -> str:
    return (home / "logs" / "runner.log").read_text()


def test_a_try_whose_output_folder_cannot_be_made_fails_with_a_plain_reason(home):
    run_id = save(home, job("a", command=script("exit_with.py", 0)))
    blocker = in_the_way(home, run_id)
    assert runner.run(home, run_id, SystemClock(), poll_every=0.05) == 0
    run = stored(home, run_id)
    (one,) = tries_of(home, run_id)
    assert run.state == "failed" and run.ended_at is not None and run.holds == ()
    assert (one.exit_code, one.result) == (None, "failed") and one.ended_at is not None
    assert f"the output folder could not be made: {blocker} (FileExistsError)" in runner_log(home)


def test_a_try_whose_output_folder_cannot_be_made_is_tried_again_while_tries_are_left(home):
    run_id = save(home, job("a", command=script("exit_with.py", 0), tries=1, retry_wait_s=300))
    in_the_way(home, run_id)
    assert runner.run(home, run_id, SystemClock(), poll_every=0.05) == 0
    run = stored(home, run_id)
    (one,) = tries_of(home, run_id)
    assert run.state == "retrying" and run.retry_at is not None
    assert one.result == "failed" and one.ended_at is not None


def test_an_unexpected_error_starting_the_command_fails_the_try_without_its_text(home, monkeypatch):
    run_id = save(home, job("a", command=script("exit_with.py", 0)))

    def broken(*args, **kwargs):
        raise RuntimeError("password=hunter2")

    monkeypatch.setattr(proc.Child, "start", broken)
    assert runner.run(home, run_id, SystemClock(), poll_every=0.05) == 0
    run = stored(home, run_id)
    (one,) = tries_of(home, run_id)
    assert run.state == "failed" and one.result == "failed" and one.ended_at is not None
    said = "it could not be started (RuntimeError)"
    assert said in runner_log(home) and said.encode() in output_of(home, run)
    assert "hunter2" not in runner_log(home) and b"hunter2" not in output_of(home, run)


def test_a_missing_folder_fails_with_a_plain_reason(home):
    run = ran(home, job("a", command="anything", folder=str(home / "nowhere")))
    (one,) = tries_of(home, run.id)
    assert run.state == "failed" and one.exit_code is None
    assert b"the folder does not exist" in output_of(home, run)


def test_a_command_that_does_not_exist_fails_and_says_so(home):
    run = ran(home, job("a", command="no-such-program-here"))
    assert run.state == "failed"
    assert (home / "output" / str(run.id) / "try-1.log").stat().st_size > 0


def test_it_keeps_checking_in_while_the_job_runs(home):
    run = ran(home, job("a", command=script("sleep_then_exit.py", 2, 0)), beat_every=0.1)
    assert run.beat_at is not None and run.started_at is not None
    assert run.beat_at > run.started_at


def test_a_run_already_called_interrupted_keeps_that_but_the_try_is_recorded(home):
    run = ran(home, job("a", command=script("sleep_then_exit.py", 1, 0)), interrupt_after=0.3)
    (one,) = tries_of(home, run.id)
    assert run.state == "interrupted"
    assert (one.exit_code, one.result) == (0, "succeeded") and one.ended_at is not None


def test_a_run_that_is_not_running_is_left_alone(home):
    run_id = save(home, job("a", command=script("exit_with.py", 0)), state=RunState.SUCCEEDED)
    assert runner.run(home, run_id, SystemClock(), poll_every=0.05) == 1
    assert tries_of(home, run_id) == []


def test_a_run_that_does_not_exist_is_left_alone(home):
    assert runner.run(home, 999, SystemClock(), poll_every=0.05) == 1


def test_a_second_runner_for_the_same_try_starts_nothing(home, tmp_path):
    marker = tmp_path / "ran.txt"
    command = script("write_later.py", marker, 0)
    run_id = save(home, job("a", command=command))
    conn = db.connect(home)
    store.add_try(conn, run_id, 1, NOW, f"output/{run_id}/try-1.log")
    conn.close()
    assert runner.run(home, run_id, SystemClock(), poll_every=0.05) == 1
    assert not marker.exists()


def test_an_unexpected_error_ends_the_command_before_it_leaves(home, tmp_path, monkeypatch):
    pidfile = tmp_path / "grandchild.pid"
    run_id = save(home, job("a", command=script("grandchild.py", pidfile)))

    def broken(*args, **kwargs):
        wait_until(lambda: pidfile.exists())
        raise RuntimeError("the database went away")

    monkeypatch.setattr(store, "stop_requested", broken)
    with pytest.raises(RuntimeError, match="database went away"):
        runner.run(home, run_id, SystemClock(), poll_every=0.05)
    gone_soon(pidfile)


def test_a_failed_final_write_is_rolled_back_whole_and_the_error_is_not_swallowed(
    home, monkeypatch
):
    run_id = save(home, job("a", command=script("exit_with.py", 0)))

    def broken(*args, **kwargs):
        raise RuntimeError("the write failed")

    monkeypatch.setattr(store, "save_run", broken)
    with pytest.raises(RuntimeError, match="the write failed"):
        runner.run(home, run_id, SystemClock(), poll_every=0.05)
    (one,) = tries_of(home, run_id)
    assert one.ended_at is None and one.result is None  # end_try was rolled back with it
    conn = db.connect(home)
    run = store.get_run(conn, run_id)
    conn.close()
    assert run is not None and run.state == "running"


def stored(home: Path, run_id: int) -> Run:
    conn = db.connect(home)
    try:
        run = store.get_run(conn, run_id)
    finally:
        conn.close()
    assert run is not None
    return run


def test_a_runner_whose_run_was_called_interrupted_ends_its_command_and_steps_aside(home, tmp_path):
    pidfile = tmp_path / "grandchild.pid"
    run = ran(
        home,
        job("a", command=script("grandchild.py", pidfile)),
        interrupt_after=3.0,  # time for two Pythons to start, even on a slow PC
        beat_every=0.1,
    )
    (one,) = tries_of(home, run.id)
    assert run.state == "interrupted"  # the run row is as the scheduler left it
    assert one.result == "interrupted" and one.exit_code is None and one.ended_at is not None
    wait_until(pidfile.exists)
    gone_soon(pidfile)


def test_a_runner_whose_run_was_started_again_ends_its_command_and_leaves_the_new_try(
    home, tmp_path
):
    pidfile = tmp_path / "grandchild.pid"
    run_id = save(home, job("a", command=script("grandchild.py", pidfile)))

    def start_again(conn: sqlite3.Connection) -> None:
        conn.execute("UPDATE runs SET tries_used = 2 WHERE id = ?", (run_id,))

    thread = later(home, 3.0, start_again)  # time for two Pythons to start, even on a slow PC
    code = runner.run(home, run_id, SystemClock(), poll_every=0.05, beat_every=0.1)
    thread.join()
    run = stored(home, run_id)
    (one,) = tries_of(home, run_id)
    assert code == 0 and run.state == "running" and run.tries_used == 2
    assert one.number == 1 and one.result == "interrupted" and one.exit_code is None
    wait_until(pidfile.exists)
    gone_soon(pidfile)


def test_a_busy_database_is_waited_out_when_the_result_is_written(home, monkeypatch):
    run_id = save(home, job("a", command=script("exit_with.py", 0)))
    real = store.end_try
    refused = []

    def busy_twice(*args, **kwargs):
        if len(refused) < 2:
            refused.append(True)
            raise sqlite3.OperationalError("database is locked")
        return real(*args, **kwargs)

    waits: list[float] = []
    monkeypatch.setattr(store, "end_try", busy_twice)
    code = runner.run(home, run_id, SystemClock(), poll_every=0.05, sleep=waits.append)
    run = stored(home, run_id)
    (one,) = tries_of(home, run_id)
    assert code == 0 and run.state == "succeeded" and one.result == "succeeded"
    assert waits.count(runner.RETRY_EVERY_S) == 2


def test_a_database_that_stays_busy_is_given_up_on_after_a_while(home, monkeypatch):
    run_id = save(home, job("a", command=script("exit_with.py", 0)))

    def busy(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(store, "end_try", busy)
    waits: list[float] = []
    with pytest.raises(sqlite3.OperationalError):
        runner.run(home, run_id, SystemClock(), poll_every=0.05, sleep=waits.append)
    assert sum(w for w in waits if w == runner.RETRY_EVERY_S) >= runner.GIVE_UP_AFTER_S


def test_an_unexpected_error_is_logged_with_its_traceback(home, monkeypatch):
    run_id = save(home, job("a", command=script("sleep_then_exit.py", 5, 0)))

    def broken(*args, **kwargs):
        raise RuntimeError("the database went away")

    monkeypatch.setattr(store, "stop_requested", broken)
    with pytest.raises(RuntimeError):
        runner.run(home, run_id, SystemClock(), poll_every=0.05)
    log = (home / "logs" / "runner.log").read_text()
    assert "the database went away" in log and "Traceback" in log


class Stepping:
    """A clock the test controls: each reading is a second after the one before, so a heartbeat
    is due at every poll. (The system clock has whole seconds: a beat every 0.1 s on it really
    comes once a second, and a job of one second could end before the beat after a busy one.)"""

    def __init__(self, start: datetime) -> None:
        self._now = start

    def now(self) -> datetime:
        self._now += timedelta(seconds=1)
        return self._now


def test_a_busy_database_during_a_heartbeat_does_not_end_the_job(home, monkeypatch):
    run_id = save(home, job("a", command=script("sleep_then_exit.py", 1, 0)))
    real = store.beat_run
    calls = []

    def busy_once(*args, **kwargs):
        calls.append(True)
        if len(calls) == 2:
            raise sqlite3.OperationalError("database is locked")
        return real(*args, **kwargs)

    monkeypatch.setattr(store, "beat_run", busy_once)
    code = runner.run(home, run_id, Stepping(NOW), poll_every=0.05, beat_every=0.1)
    assert code == 0 and stored(home, run_id).state == "succeeded" and len(calls) > 2
    assert "database is locked" in (home / "logs" / "runner.log").read_text()


def test_a_busy_database_during_the_stop_request_check_does_not_end_the_job(home, monkeypatch):
    run_id = save(home, job("a", command=script("sleep_then_exit.py", 0.5, 0)))
    real = store.stop_requested
    calls = []

    def busy_once(*args, **kwargs):
        calls.append(True)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(*args, **kwargs)

    monkeypatch.setattr(store, "stop_requested", busy_once)
    code = runner.run(home, run_id, SystemClock(), poll_every=0.05)
    assert code == 0 and stored(home, run_id).state == "succeeded" and len(calls) > 1


# ---------------------------------------------------------------- SQL exports


def warehouse(home: Path, tmp_path: Path, *, password: str | None = None) -> Path:
    """A SQLite database with two orders, kept as the connection `warehouse` (its password, if
    given, the name of a stored secret: SQLite ignores it); the folder the export writes in."""
    path = tmp_path / "warehouse.db"
    db_conn = sqlite3.connect(path)
    db_conn.execute("create table orders (region text, amount numeric)")
    db_conn.execute("insert into orders values ('north', 10), ('south', 20.5)")
    db_conn.commit()
    db_conn.close()
    conn = db.connect(home)
    try:
        c = Connection("warehouse", "sqlite", password=password, database=str(path))
        store.put_connection(conn, c)  # stored as is: an export only needs to find it
    finally:
        conn.close()
    folder = tmp_path / "exports"
    folder.mkdir()
    return folder


def export_job(folder: Path, query: str, **settings) -> Job:
    """The export `Orders export` as the job "a": no command and no folder of its own."""
    spec = SqlExport("warehouse", query, str(folder), "orders_{date}.csv")
    return job("a", name="Orders export", command="", folder="", sql=spec, **settings)


def export_file(folder: Path) -> Path:
    """The file an export run due at NOW writes."""
    return folder / sql_files.file_name("orders_{date}.csv", NOW.astimezone(local_zone()))


def test_a_sql_export_runs_as_a_try_and_writes_its_file(home, tmp_path):
    folder = warehouse(home, tmp_path)
    run = ran(home, export_job(folder, "select region, amount from orders order by region"))
    data = output_of(home, run)
    assert run.state == "succeeded", data
    assert export_file(folder).exists()
    assert b"cats-eye: wrote 2 rows and 2 columns to " in data


def test_an_exports_password_comes_from_its_connections_secret(
    home, tmp_path, fake_keyring: FakeKeyring
):
    folder = warehouse(home, tmp_path, password="warehouse-password")
    env_file = tmp_path / "reports" / ".env"
    env_file.parent.mkdir()
    env_file.write_text("WAREHOUSE_PASSWORD=pw-123\n")
    conn = db.connect(home)
    try:
        secret = Secret("warehouse-password", False, str(env_file), "WAREHOUSE_PASSWORD")
        store.put_stored_secret(conn, secret)
    finally:
        conn.close()
    run = ran(home, export_job(folder, "select region from orders"))
    lines = output_of(home, run).splitlines()
    assert run.state == "succeeded", lines
    assert lines[0] == (
        f'cats-eye: the password of the database connection "warehouse" comes from the file '
        f"{env_file}.".encode()
    )
    (use,) = uses_of(home)
    assert (use.env_name, use.secret, use.source) == (
        "CATS_EYE_DB_PASSWORD_WAREHOUSE",
        "warehouse-password",
        "file",
    )


def test_an_exports_password_from_the_file_in_place_of_its_kept_copy_is_a_notice(
    home, tmp_path, fake_keyring: FakeKeyring
):
    """The connection's password works as any stored secret: no kept copy here, so it came from
    the file, and the home page and `today` say so."""
    folder = warehouse(home, tmp_path, password="warehouse-password")
    env_file = tmp_path / "reports" / ".env"
    env_file.parent.mkdir()
    env_file.write_text("WAREHOUSE_PASSWORD=pw-123\n")
    conn = db.connect(home)
    try:
        secret = Secret("warehouse-password", True, str(env_file), "WAREHOUSE_PASSWORD")
        store.put_stored_secret(conn, secret)
    finally:
        conn.close()
    run = ran(home, export_job(folder, "select region from orders"))
    assert run.state == "succeeded", output_of(home, run)
    conn = db.connect(home)
    try:
        notices = today.secret_notices(conn, local_zone())
    finally:
        conn.close()
    (use,) = uses_of(home)
    when = show(use.at, local_zone())  # when the try started
    assert notices == [
        (
            "a",
            f"Orders export did not get the kept copy of warehouse-password when it last "
            f"started ({when}); it used the file.",
        )
    ]


# Rows that come slowly: each one counts to 20,000 (the `n.i` keeps SQLite from counting once).
SLOW_ROWS = """
with recursive n(i) as (select 1 union all select i + 1 from n where i < 1000000)
select i, (
    with recursive c(j) as (select 1 union all select j + 1 from c where j < 20000 + 0 * n.i)
    select count(*) from c
) as work
from n
"""


def test_a_timed_out_export_leaves_the_earlier_file_and_no_partial(home, tmp_path):
    folder = warehouse(home, tmp_path)
    target = export_file(folder)
    target.write_bytes(b"old")
    partial = sql_files.partial_path(target)
    seen: list[bool] = []
    watching = threading.Event()

    def watch() -> None:  # the partial file must have been there for its removal to count
        while not watching.is_set():
            if partial.exists():
                seen.append(True)
                return
            time.sleep(0.02)

    watcher = threading.Thread(target=watch)
    watcher.start()
    try:
        run = ran(home, export_job(folder, SLOW_ROWS, too_long_s=5))
    finally:
        watching.set()
        watcher.join()
    assert run.state == "timed_out"
    assert seen, "the export never began its partial file"
    assert target.read_bytes() == b"old"
    assert not partial.exists()


def test_a_partial_file_held_for_a_moment_after_the_kill_is_still_removed(tmp_path, monkeypatch):
    """Windows can hold the ended SQL program's partial file for a moment: its removal is tried
    again until Windows lets go."""
    import logging

    folder = tmp_path / "exports"
    folder.mkdir()
    partial = sql_files.partial_path(export_file(folder))
    partial.write_bytes(b"half")
    unlink = Path.unlink
    refusals = [PermissionError(13, "held"), PermissionError(13, "held")]

    def held(self: Path, missing_ok: bool = False) -> None:
        if self == partial and refusals:
            raise refusals.pop()
        unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", held)
    a_run = Run(7, "a", "manual", NOW, RunState.RUNNING, NOW)
    runner._drop_partial(export_job(folder, "select 1"), a_run, logging.getLogger("test"))
    assert not partial.exists() and not refusals


def envs_given(monkeypatch) -> list[dict[str, str]]:
    """The environment each command or program is started with, from here on."""
    seen: list[dict[str, str]] = []
    real = proc.Child.start

    def start(cls, command, **kwargs):
        seen.append(dict(kwargs["env"]))
        return real(command, **kwargs)

    monkeypatch.setattr(proc.Child, "start", classmethod(start))
    return seen


@pytest.mark.parametrize("kept", [True, False], ids=["no-password", "no-connection"])
def test_an_inherited_password_variable_never_reaches_an_export(home, tmp_path, monkeypatch, kept):
    """The connection names no password, or is not there: the account's own variable of that
    name, and one in the job's values, are taken out all the same (stage 3 spec 5.4)."""
    folder = warehouse(home, tmp_path)
    if not kept:
        conn = db.connect(home)
        store.delete_connection(conn, "warehouse")
        conn.close()
    monkeypatch.setenv("CATS_EYE_DB_PASSWORD_WAREHOUSE", "inherited")
    seen = envs_given(monkeypatch)
    a_job = export_job(folder, "select region from orders")
    ran(home, replace(a_job, env={**OWN_PASSWORD_VALUE, "REGION": "x"}))
    (env,) = seen
    assert not {k for k in env if k.upper() == "CATS_EYE_DB_PASSWORD_WAREHOUSE"}
    assert env["REGION"] == "x"


def test_a_password_secret_not_found_is_not_made_up_from_the_jobs_values(
    home, tmp_path, fake_keyring: FakeKeyring, monkeypatch
):
    folder = warehouse(home, tmp_path, password="warehouse-password")  # no such stored secret
    monkeypatch.setenv("CATS_EYE_DB_PASSWORD_WAREHOUSE", "inherited")
    seen = envs_given(monkeypatch)
    a_job = export_job(folder, "select region from orders")
    run = ran(home, replace(a_job, env=OWN_PASSWORD_VALUE))
    (env,) = seen
    assert not {k for k in env if k.upper() == "CATS_EYE_DB_PASSWORD_WAREHOUSE"}
    assert output_of(home, run).splitlines()[0] == (
        b'cats-eye: the password of the database connection "warehouse" was not given: '
        b'there is no stored secret "warehouse-password" here.'
    )


def notices_now(home: Path) -> list[tuple[str, str]]:
    conn = db.connect(home)
    try:
        return today.secret_notices(conn, local_zone())
    finally:
        conn.close()


def test_a_secret_taken_off_a_job_and_put_back_brings_back_no_old_notice(
    home, tmp_path, fake_keyring: FakeKeyring
):
    """Monday's start got no value for API_KEY. It is taken off the job, which starts again on
    Tuesday; once it is put back, the home page says nothing of Monday's start."""
    env_file = tmp_path / "reports" / ".env"
    env_file.parent.mkdir()
    env_file.write_text("REPORT_TOKEN=tok-123\n")
    conn = db.connect(home)
    try:
        store.put_stored_secret(conn, Secret("report-token", False, str(env_file), "REPORT_TOKEN"))
    finally:
        conn.close()
    both = job(
        "a",
        name="Report",
        command=script("exit_with.py", 0),
        secrets={"REPORT_TOKEN": "report-token", "API_KEY": "api-key"},  # api-key: not set up
    )
    ran(home, both)
    assert [sentence.split(" when ")[0] for _, sentence in notices_now(home)] == [
        "Report was not given API_KEY"
    ]
    ran(home, replace(both, secrets={"REPORT_TOKEN": "report-token"}))
    save(home, both)  # API_KEY is back, and the job has not started since
    assert notices_now(home) == []


def test_an_export_moved_to_another_connection_and_back_brings_back_no_old_notice(
    home, tmp_path, fake_keyring: FakeKeyring
):
    """Its start on warehouse fell back to the file; it then starts on reporting; once it is back
    on warehouse, the home page says nothing of that old start."""
    folder = warehouse(home, tmp_path, password="warehouse-password")
    env_file = tmp_path / "reports" / ".env"
    env_file.parent.mkdir()
    env_file.write_text("WAREHOUSE_PASSWORD=pw-123\nREPORTING_PASSWORD=pw-456\n")
    conn = db.connect(home)
    try:
        kept = Secret("warehouse-password", True, str(env_file), "WAREHOUSE_PASSWORD")
        store.put_stored_secret(conn, kept)  # no kept copy here: the file is used, and said
        filed = Secret("reporting-password", False, str(env_file), "REPORTING_PASSWORD")
        store.put_stored_secret(conn, filed)
        database = str(tmp_path / "warehouse.db")
        reporting = Connection(
            "reporting", "sqlite", password="reporting-password", database=database
        )
        store.put_connection(conn, reporting)
    finally:
        conn.close()
    on_warehouse = export_job(folder, "select region from orders")
    assert ran(home, on_warehouse).state == "succeeded"
    assert [key for key, _ in notices_now(home)] == ["a"]
    spec = on_warehouse.sql
    assert spec is not None
    on_reporting = replace(on_warehouse, sql=replace(spec, connection="reporting"))
    assert ran(home, on_reporting).state == "succeeded"
    save(home, on_warehouse)  # back on warehouse, and not started since
    assert notices_now(home) == []


class SetBack:
    """A clock that reads a second later each time, until the fourth reading, when it is set back
    30 minutes."""

    def __init__(self, start: datetime) -> None:
        self._start = start
        self._reads = 0

    def now(self) -> datetime:
        self._reads += 1
        back = timedelta(minutes=30) if self._reads >= 4 else timedelta(0)
        return self._start + timedelta(seconds=self._reads) - back


def test_a_runner_beats_after_the_clock_is_set_back(home, monkeypatch):
    """A live runner whose clock now reads earlier than its last beat still writes a beat, so
    the run is not taken for dead."""
    written: list[datetime] = []
    real = store.beat_run

    def noted(conn, run_id, now, **kwargs):
        written.append(now)
        return real(conn, run_id, now, **kwargs)

    monkeypatch.setattr(store, "beat_run", noted)
    run_id = save(home, job("a", command=script("sleep_then_exit.py", 1, 0)))
    assert runner.run(home, run_id, SetBack(NOW), poll_every=0.05, beat_every=0.1) == 0
    assert written and max(written) > NOW  # beats before the set-back
    assert any(at < NOW for at in written), "no beat after the clock was set back"


def test_a_job_changed_as_its_runner_starts_runs_as_it_was_given_its_turn(home):
    """The run takes its turn with command A, sharing warehouse; the job is then saved on the page
    with command B, sharing warehouse and token, in the second its runner's Python takes to start.
    The runner runs A, the job whose shares the scheduler counts as held: B would fail."""
    started: list[int] = []

    def spawn(args, log) -> proc.Spawned:
        started.append(int(args[-1]))  # the runner is run below, by hand
        return proc.Spawned(1, True)

    first = job("nightly-export", command=script("exit_with.py", 0), shares=("warehouse",))
    s = scheduler_with(home, first, spawn=spawn)
    conn = db.connect(home)
    try:
        store.add_request(conn, Request("run_now", first.key, {"with_followers": False}), NOW)
        s.tick()
        (run_id,) = started
        then = replace(first, command=script("exit_with.py", 3), shares=("warehouse", "token"))
        entry = rules.entry_of(then)
        saved = store.add_request(
            conn, Request("save_job", first.key, {"job": entry, "new": False}), NOW
        )
        s.tick()
        assert store.request_result(conn, saved) == ("done", None)
        current = store.get_job(conn, first.key)
        assert current is not None and current.command == then.command
    finally:
        conn.close()
    assert stored(home, run_id).holds == ("warehouse",)
    assert runner.run(home, run_id, SystemClock(), poll_every=0.05) == 0
    (one,) = tries_of(home, run_id)
    assert (one.exit_code, stored(home, run_id).state) == (0, "succeeded")


def given_its_turn_then_saved(home: Path, at_turn: Job, now_is: Job) -> int:
    """A run of the job, running as it was given its turn with `at_turn`, kept as the scheduler
    keeps it; the job then saved as `now_is`. The run's id."""
    run_id = save(home, at_turn, holds=at_turn.shares)
    conn = db.connect(home)
    try:
        with db.transaction(conn):
            store.keep_job_at_turn(conn, run_id, at_turn)
            jobs = replace(EMPTY, jobs={at_turn.key: at_turn})
            store.save_state(conn, jobs, replace(EMPTY, jobs={at_turn.key: now_is}), NOW)
    finally:
        conn.close()
    return run_id


def test_its_exit_code_is_judged_by_the_job_that_ran_and_what_follows_by_the_job_now(home):
    """75 was a "not yet" code of the job that ran: its try ended not yet, though the job saved
    since has none. A failure gets the tries and the wait of the job as it is now: they decide
    what happens next."""
    waits = job("vendor-download", command=script("exit_with.py", 75), not_yet=frozenset({75}))
    run_id = given_its_turn_then_saved(home, waits, replace(waits, not_yet=frozenset()))
    assert runner.run(home, run_id, SystemClock(), poll_every=0.05) == 0
    assert stored(home, run_id).state == "not_yet"

    fails = job("nightly-export", command=script("exit_with.py", 3))
    run_id = given_its_turn_then_saved(home, fails, replace(fails, tries=1, retry_wait_s=300))
    assert runner.run(home, run_id, SystemClock(), poll_every=0.05) == 0
    run = stored(home, run_id)
    assert run.state == "retrying" and run.retry_at is not None


def test_a_job_kept_at_its_turn_that_cannot_be_read_is_not_run(home, tmp_path):
    """Never the job as it is now instead: the runner says so and runs nothing, and the scheduler
    then finds the run interrupted, which it tells."""
    mark = tmp_path / "ran.txt"
    a_job = job("nightly-export", command=script("write_later.py", mark, 0))
    run_id = given_its_turn_then_saved(home, a_job, a_job)
    conn = db.connect(home)
    try:
        with db.transaction(conn):
            conn.execute("UPDATE runs SET job_at_turn = '{not json' WHERE id = ?", (run_id,))
    finally:
        conn.close()
    assert runner.run(home, run_id, SystemClock(), poll_every=0.05) == 1
    assert tries_of(home, run_id) == [] and not mark.exists()
    assert stored(home, run_id).state == "running"
    assert f"run {run_id}: the job it was given its turn with cannot be read" in runner_log(home)
