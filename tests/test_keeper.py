import logging
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from cats_eye import cli, db, keeper, mail, paths, proc, store
from cats_eye.clock import FakeClock, utc

NOW = utc(2026, 12, 8, 16)
DASHBOARD = "dashboard"

# True or False for every part, or by part ("scheduler", "dashboard"); a part not named is True.
type ByPart = bool | dict[str, bool]


def _for(value: ByPart, part: str) -> bool:
    return value if isinstance(value, bool) else value.get(part, True)


class Started:
    """A stand-in for spawn_detached. It records its calls in .calls. The part it starts is its
    command's last word. It returns Spawned(4242, left for that part), and when beats is true for
    that part writes its heartbeat at clk.now(), as the real part would."""

    def __init__(self, home: Path, clk: FakeClock, left: ByPart, beats: ByPart) -> None:
        self.home, self.clk, self.left, self.beats = home, clk, left, beats
        self.calls: list[tuple[list[str], Path]] = []

    def __call__(self, args: list[str], log: Path) -> proc.Spawned:
        self.calls.append((list(args), log))
        part = args[-1]
        if _for(self.beats, part):
            conn = db.connect(self.home)
            store.beat(conn, part, 4242, self.clk.now(), started_at=self.clk.now())
            conn.close()
        return proc.Spawned(4242, _for(self.left, part))


def started(home: Path, clk: FakeClock, *, left: ByPart = True, beats: ByPart = True) -> Started:
    return Started(home, clk, left, beats)


def no_sleep(seconds: float) -> None:
    pass


def with_an_old_beat(home: Path, clk: FakeClock, part: str) -> keeper.Spawn:
    """A stand-in spawn whose parts never beat. As `part` is started, a heartbeat of it from 10
    seconds before comes in (another process's): fresh, but from before the spawn."""
    spawn = started(home, clk, beats=False)

    def spawning(args: list[str], log: Path) -> proc.Spawned:
        if args[-1] == part:
            with closing(db.connect(home)) as conn:
                store.beat(
                    conn,
                    part,
                    7,
                    clk.now() - timedelta(seconds=10),
                    started_at=clk.now() - timedelta(seconds=10),
                )
        return spawn(args, log)

    return spawning


def dashboard_running(home: Path, when: datetime = NOW) -> None:
    """A dashboard heartbeat at `when`, so a pass leaves the dashboard alone."""
    conn = db.connect(home)
    store.beat(conn, DASHBOARD, 4343, when, started_at=when)
    conn.close()


def test_a_healthy_scheduler_is_left_alone(home: Path):
    clk = FakeClock(NOW)
    conn = db.connect(home)
    store.beat(conn, "scheduler", 1, NOW, started_at=NOW)
    dashboard_running(home)
    spawn = started(home, clk)
    assert keeper.run(home, clk, spawn=spawn) == 0
    beat = store.heartbeat(conn, "keeper")
    assert spawn.calls == [] and beat is not None and beat.beat_at == NOW


def test_a_missing_scheduler_is_started(home: Path):
    clk = FakeClock(NOW)
    dashboard_running(home)
    spawn = started(home, clk)
    assert keeper.run(home, clk, spawn=spawn, sleep=no_sleep) == 0
    assert spawn.calls == [
        (
            [sys.executable, "-m", "cats_eye", "--home", str(home), "scheduler"],
            paths.logs_dir(home) / "scheduler.out",
        )
    ]
    assert store.get_setting(db.connect(home), "keeper.mode") == "exits"


def test_a_stale_heartbeat_counts_as_missing(home: Path):
    clk = FakeClock(NOW)
    store.beat(
        db.connect(home),
        "scheduler",
        1,
        NOW - timedelta(seconds=60),
        started_at=NOW - timedelta(seconds=60),
    )
    dashboard_running(home)
    spawn = started(home, clk)
    keeper.run(home, clk, spawn=spawn, sleep=no_sleep)
    assert len(spawn.calls) == 1


def test_a_heartbeat_just_inside_the_limit_is_healthy(home: Path):
    clk = FakeClock(NOW)
    store.beat(
        db.connect(home),
        "scheduler",
        1,
        NOW - timedelta(seconds=59),
        started_at=NOW - timedelta(seconds=59),
    )
    dashboard_running(home)
    spawn = started(home, clk)
    keeper.run(home, clk, spawn=spawn, sleep=no_sleep)
    assert spawn.calls == []


def test_a_heartbeat_an_hour_ahead_is_not_a_running_scheduler(home: Path):
    # The scheduler beat while the clock ran an hour fast, then died; the clock was set right.
    clk = FakeClock(NOW)
    store.beat(
        db.connect(home),
        "scheduler",
        1,
        NOW + timedelta(hours=1),
        started_at=NOW + timedelta(hours=1),
    )
    dashboard_running(home)
    spawn = started(home, clk)
    keeper.run(home, clk, spawn=spawn, sleep=no_sleep)
    assert len(spawn.calls) == 1
    assert store.get_setting(db.connect(home), "keeper.problem") is None


def test_a_heartbeat_an_hour_ahead_is_not_the_first_beat_of_the_one_it_started(home: Path):
    clk = FakeClock(NOW)
    store.beat(
        db.connect(home),
        "scheduler",
        1,
        NOW + timedelta(hours=1),
        started_at=NOW + timedelta(hours=1),
    )
    keeper.run(
        home,
        clk,
        spawn=started(home, clk, beats=False),
        sleep=lambda s: clk.advance(seconds=int(s)),
    )
    assert store.get_setting(db.connect(home), "keeper.problem") == "the scheduler did not start"


def test_a_heartbeat_a_few_seconds_ahead_is_still_a_running_scheduler(home: Path):
    clk = FakeClock(NOW)  # a small correction set the clock back a few seconds
    store.beat(
        db.connect(home),
        "scheduler",
        1,
        NOW + timedelta(seconds=5),
        started_at=NOW + timedelta(seconds=5),
    )
    dashboard_running(home)
    spawn = started(home, clk)
    keeper.run(home, clk, spawn=spawn, sleep=no_sleep)
    assert spawn.calls == []


def test_it_stays_when_windows_would_not_let_the_scheduler_leave(home: Path):
    clk = FakeClock(NOW)
    conn = db.connect(home)
    dashboard_running(home)
    spawn = started(home, clk, left=False)
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:  # time passes, and the scheduler it started keeps beating
        sleeps.append(seconds)
        clk.advance(seconds=int(seconds))
        store.beat(conn, "scheduler", 4242, clk.now(), started_at=clk.now())
        store.beat(conn, DASHBOARD, 4343, clk.now(), started_at=clk.now())

    keeper.run(home, clk, spawn=spawn, sleep=sleep, max_passes=3)
    assert store.get_setting(conn, "keeper.mode") == "stays"
    assert sleeps == [60, 60] and len(spawn.calls) == 1
    beat = store.heartbeat(conn, "keeper")
    # It beats at each pass; it started once, when the keeper did.
    assert beat is not None and (beat.started_at, beat.beat_at) == (NOW, clk.now())


def test_while_it_stays_a_pass_that_fails_is_logged_and_the_passes_go_on(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    clk = FakeClock(NOW)
    conn = db.connect(home)
    real_pass = keeper._pass
    calls = 0

    def locked_once(*args: Any) -> Any:  # the second pass meets a locked database
        nonlocal calls
        calls += 1
        if calls == 2:
            raise sqlite3.OperationalError("database is locked")
        return real_pass(*args)

    def sleep(seconds: float) -> None:
        clk.advance(seconds=int(seconds))
        store.beat(conn, "scheduler", 4242, clk.now(), started_at=clk.now())
        store.beat(conn, DASHBOARD, 4343, clk.now(), started_at=clk.now())

    monkeypatch.setattr(keeper, "_pass", locked_once)
    dashboard_running(home)
    spawn = started(home, clk, left=False)
    assert keeper.run(home, clk, spawn=spawn, sleep=sleep, max_passes=4) == 0
    assert calls == 4 and len(spawn.calls) == 1
    beat = store.heartbeat(conn, "keeper")
    assert beat is not None and beat.beat_at == clk.now()  # the passes after it ran
    for handler in keeper.logs.setup(home, "keeper").handlers:
        handler.flush()
    log = (paths.logs_dir(home) / "keeper.log").read_text()
    assert "a pass failed" in log and "OperationalError" in log


def test_a_failure_noting_the_pass_that_made_it_stay_does_not_end_it(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    clk = FakeClock(NOW)
    conn = db.connect(home)
    real_note = keeper._note
    calls = 0

    def locked_once(*args: Any) -> None:  # noting the first pass meets a locked database
        nonlocal calls
        calls += 1
        if calls == 1:
            raise sqlite3.OperationalError("database is locked")
        real_note(*args)

    def sleep(seconds: float) -> None:
        clk.advance(seconds=int(seconds))
        store.beat(conn, "scheduler", 4242, clk.now(), started_at=clk.now())

    monkeypatch.setattr(keeper, "_note", locked_once)
    spawn = started(home, clk, left=False)
    assert keeper.run(home, clk, spawn=spawn, sleep=sleep, max_passes=2) == 0
    assert calls == 2
    assert store.get_setting(conn, "keeper.mode") == "stays"
    beat = store.heartbeat(conn, "keeper")
    assert beat is not None and beat.beat_at == clk.now()  # the second pass ran


def test_a_pass_that_fails_when_it_does_not_stay_is_raised(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    def locked(*args: Any) -> Any:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(keeper, "_pass", locked)
    with pytest.raises(sqlite3.OperationalError):
        keeper.run(home, FakeClock(NOW), spawn=started(home, FakeClock(NOW)), sleep=no_sleep)


def test_a_scheduler_that_never_beats_is_a_problem_and_a_later_healthy_pass_clears_it(home: Path):
    clk = FakeClock(NOW)
    conn = db.connect(home)
    keeper.run(
        home,
        clk,
        spawn=started(home, clk, beats=False),
        sleep=lambda s: clk.advance(seconds=int(s)),
    )
    assert store.get_setting(conn, "keeper.problem") == "the scheduler did not start"
    store.beat(conn, "scheduler", 1, clk.now(), started_at=clk.now())
    keeper.run(home, clk, spawn=started(home, clk))
    assert store.get_setting(conn, "keeper.problem") is None


def test_it_waits_up_to_thirty_seconds_for_the_first_beat(home: Path):
    clk = FakeClock(NOW)
    dashboard_running(home)  # still fresh after the thirty seconds
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clk.advance(seconds=int(seconds))

    keeper.run(home, clk, spawn=started(home, clk, beats=False), sleep=sleep)
    assert sleeps == [1] * keeper.START_WAIT_S


def test_a_beat_from_before_the_spawn_does_not_count(home: Path):
    clk = FakeClock(NOW)
    dashboard_running(home)
    keeper.run(home, clk, spawn=with_an_old_beat(home, clk, "scheduler"), sleep=no_sleep)
    with closing(db.connect(home)) as conn:
        assert store.get_setting(conn, keeper.PROBLEM) == keeper.DID_NOT_START


def test_a_scheduler_that_holds_the_lock_but_does_not_beat_is_not_started_twice(home: Path):
    clk = FakeClock(NOW)
    dashboard_running(home)
    held = proc.Lock.acquire(paths.lock_file(home))
    assert held is not None
    spawn = started(home, clk)
    keeper.run(home, clk, spawn=spawn, sleep=no_sleep)
    assert spawn.calls == []
    problem = store.get_setting(db.connect(home), "keeper.problem")
    assert problem == "the scheduler is running but not responding"
    held.release()


def test_a_lock_a_command_holds_for_a_moment_does_not_stop_the_start(home: Path):
    clk = FakeClock(NOW)
    dashboard_running(home)
    held = proc.Lock.acquire(paths.lock_file(home))
    assert held is not None
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 3:
            held.release()  # the command applied its request and let go

    spawn = started(home, clk)
    keeper.run(home, clk, spawn=spawn, sleep=sleep)
    assert len(spawn.calls) == 1
    assert store.get_setting(db.connect(home), "keeper.problem") is None
    assert len(sleeps) == 3 and all(0 < s <= 0.5 for s in sleeps)


def test_a_lock_held_throughout_is_a_scheduler_that_does_not_respond(home: Path):
    clk = FakeClock(NOW)
    dashboard_running(home)
    held = proc.Lock.acquire(paths.lock_file(home))
    assert held is not None
    sleeps: list[float] = []
    spawn = started(home, clk)
    try:
        keeper.run(home, clk, spawn=spawn, sleep=sleeps.append, send=lambda *a: None)
    finally:
        held.release()
    assert spawn.calls == []
    problem = store.get_setting(db.connect(home), "keeper.problem")
    assert problem == "the scheduler is running but not responding"
    assert sum(sleeps) == pytest.approx(5) and max(sleeps) <= 0.5


def a_pass_with_the_lock_held(home: Path, *, beats: bool) -> tuple[str | None, list[str]]:
    """A keeper pass after a wake from sleep, before the scheduler's first tick: the heartbeat
    is two hours old and the scheduler holds its lock throughout. With `beats`, it beats while
    the keeper waits for the lock. The keeper's problem afterwards, and the subjects it emailed."""
    clk = FakeClock(NOW)
    conn = db.connect(home)
    store.beat(conn, "scheduler", 1, NOW - timedelta(hours=2), started_at=NOW - timedelta(hours=2))
    dashboard_running(home)
    held = proc.Lock.acquire(paths.lock_file(home))
    assert held is not None
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if beats and len(sleeps) == 3:
            store.beat(
                conn, "scheduler", 1, clk.now(), started_at=clk.now()
            )  # its first tick after the wake

    sent: list[str] = []
    spawn = started(home, clk)
    try:
        keeper.run(home, clk, spawn=spawn, sleep=sleep, send=lambda c, s, b: sent.append(s))
    finally:
        held.release()
    assert spawn.calls == []
    problem = store.get_setting(conn, "keeper.problem")
    conn.close()
    return problem, sent


def test_a_scheduler_that_beats_while_the_keeper_waits_for_its_lock_is_running(home: Path):
    assert a_pass_with_the_lock_held(home, beats=True) == (None, [])


def test_a_scheduler_that_holds_its_lock_and_does_not_beat_is_still_reported(home: Path):
    assert a_pass_with_the_lock_held(home, beats=False) == (
        "the scheduler is running but not responding",
        ["cats-eye: the scheduler is running but not responding"],
    )


def test_a_failure_to_start_is_a_problem_not_an_error(home: Path):
    def cannot(args: list[str], log: Path) -> proc.Spawned:
        raise proc.CannotStart("no such program")

    assert keeper.run(home, FakeClock(NOW), spawn=cannot, sleep=no_sleep) == 0
    assert store.get_setting(db.connect(home), "keeper.problem") == "the scheduler did not start"


def test_the_lock_is_free_again_after_a_pass(home: Path):
    clk = FakeClock(NOW)
    keeper.run(home, clk, spawn=started(home, clk), sleep=no_sleep)
    again = proc.Lock.acquire(paths.lock_file(home))
    assert again is not None
    again.release()


def test_the_outcome_of_a_pass_is_logged(home: Path):
    clk = FakeClock(NOW)
    keeper.run(home, clk, spawn=started(home, clk), sleep=no_sleep)
    for handler in keeper.logs.setup(home, "keeper").handlers:
        handler.flush()
    assert "started the scheduler" in (paths.logs_dir(home) / "keeper.log").read_text()


def test_the_keeper_command_runs_one_pass(home: Path):
    clk = FakeClock(NOW)
    conn = db.connect(home)
    store.beat(conn, "scheduler", 1, NOW, started_at=NOW)
    dashboard_running(home)  # this spawn is the real one: it must start nothing
    assert cli.main(["keeper"], clock=clk) == 0
    assert store.heartbeat(conn, "keeper") is not None


# ---------------------------------------------------------------- the dashboard


def test_a_missing_dashboard_is_started(home: Path):
    clk = FakeClock(NOW)
    conn = db.connect(home)
    store.beat(conn, "scheduler", 1, NOW, started_at=NOW)
    spawn = started(home, clk)
    assert keeper.run(home, clk, spawn=spawn, sleep=no_sleep) == 0
    assert spawn.calls == [
        (
            [sys.executable, "-m", "cats_eye", "--home", str(home), DASHBOARD],
            paths.logs_dir(home) / "dashboard.out",
        )
    ]
    assert store.get_setting(conn, keeper.DASHBOARD_PROBLEM) is None


def test_a_stale_dashboard_heartbeat_counts_as_missing(home: Path):
    clk = FakeClock(NOW)
    conn = db.connect(home)
    store.beat(conn, "scheduler", 1, NOW, started_at=NOW)
    dashboard_running(home, NOW - timedelta(seconds=60))  # it died: an orderly end removes it
    spawn = started(home, clk)
    keeper.run(home, clk, spawn=spawn, sleep=no_sleep)
    assert [args[-1] for args, _ in spawn.calls] == [DASHBOARD]


def test_a_running_dashboard_is_left_alone(home: Path):
    clk = FakeClock(NOW)
    conn = db.connect(home)
    store.beat(conn, "scheduler", 1, NOW, started_at=NOW)
    dashboard_running(home)
    spawn = started(home, clk)
    assert keeper.run(home, clk, spawn=spawn, sleep=no_sleep) == 0
    assert spawn.calls == []


def test_the_scheduler_is_started_before_the_dashboard(home: Path):
    clk = FakeClock(NOW)
    spawn = started(home, clk)
    assert keeper.run(home, clk, spawn=spawn, sleep=no_sleep) == 0
    assert [args[-1] for args, _ in spawn.calls] == ["scheduler", DASHBOARD]
    conn = db.connect(home)
    assert store.get_setting(conn, keeper.PROBLEM) is None
    assert store.get_setting(conn, keeper.DASHBOARD_PROBLEM) is None


def test_a_dashboard_that_never_beats_is_noted_and_nothing_is_emailed(home: Path):
    clk = FakeClock(NOW)
    conn = db.connect(home)
    store.beat(conn, "scheduler", 1, NOW, started_at=NOW)
    sent: list[str] = []
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clk.advance(seconds=int(seconds))

    keeper.run(
        home,
        clk,
        spawn=started(home, clk, beats={DASHBOARD: False}),
        sleep=sleep,
        send=lambda c, s, b: sent.append(s),
    )
    assert sleeps == [1] * keeper.START_WAIT_S  # it waited, as it does for the scheduler
    assert store.get_setting(conn, keeper.DASHBOARD_PROBLEM) == keeper.DASHBOARD_DID_NOT_START
    assert store.get_setting(conn, keeper.PROBLEM) is None
    assert sent == []
    store.beat(
        conn, "scheduler", 1, clk.now(), started_at=clk.now()
    )  # a later pass finds both running
    dashboard_running(home, clk.now())
    keeper.run(
        home, clk, spawn=started(home, clk), sleep=sleep, send=lambda c, s, b: sent.append(s)
    )
    assert store.get_setting(conn, keeper.DASHBOARD_PROBLEM) is None
    assert sent == []


def test_a_dashboard_beat_from_before_the_spawn_does_not_count(home: Path):
    clk = FakeClock(NOW)
    with closing(db.connect(home)) as conn:
        store.beat(conn, "scheduler", 1, NOW, started_at=NOW)
    keeper.run(home, clk, spawn=with_an_old_beat(home, clk, DASHBOARD), sleep=no_sleep)
    with closing(db.connect(home)) as conn:
        assert store.get_setting(conn, keeper.DASHBOARD_PROBLEM) == keeper.DASHBOARD_DID_NOT_START


def test_a_dashboard_that_cannot_be_started_does_not_stop_the_scheduler_being_started(
    home: Path,
):
    clk = FakeClock(NOW)
    scheduler_only = started(home, clk)

    def spawn(args: list[str], log: Path) -> proc.Spawned:
        if args[-1] == DASHBOARD:
            raise OSError("this program is blocked")
        return scheduler_only(args, log)

    assert keeper.run(home, clk, spawn=spawn, sleep=no_sleep) == 0
    assert [args[-1] for args, _ in scheduler_only.calls] == ["scheduler"]
    conn = db.connect(home)
    assert store.get_setting(conn, keeper.PROBLEM) is None
    assert store.get_setting(conn, keeper.DASHBOARD_PROBLEM) == keeper.DASHBOARD_DID_NOT_START
    assert store.get_setting(conn, "keeper.mode") == "exits"
    for handler in keeper.logs.setup(home, "keeper").handlers:
        handler.flush()
    log = (paths.logs_dir(home) / "keeper.log").read_text()
    assert "could not start the dashboard (OSError)" in log and "blocked" not in log


def test_an_error_looking_at_the_dashboard_does_not_fail_the_pass(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    def locked(*args: Any) -> Any:
        raise sqlite3.OperationalError("database is locked: secret words")

    monkeypatch.setattr(keeper, "_dashboard_pass", locked)
    clk = FakeClock(NOW)
    spawn = started(home, clk)
    assert keeper.run(home, clk, spawn=spawn, sleep=no_sleep) == 0
    assert [args[-1] for args, _ in spawn.calls] == ["scheduler"]
    conn = db.connect(home)
    assert store.get_setting(conn, keeper.PROBLEM) is None
    assert store.get_setting(conn, "keeper.mode") == "exits"
    for handler in keeper.logs.setup(home, "keeper").handlers:
        handler.flush()
    log = (paths.logs_dir(home) / "keeper.log").read_text()
    assert "OperationalError" in log and "secret words" not in log


def test_it_stays_when_windows_would_not_let_the_dashboard_leave(home: Path):
    clk = FakeClock(NOW)
    conn = db.connect(home)
    store.beat(conn, "scheduler", 1, NOW, started_at=NOW)
    spawn = started(home, clk, left={DASHBOARD: False})
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:  # time passes, and both parts keep beating
        sleeps.append(seconds)
        clk.advance(seconds=int(seconds))
        store.beat(conn, "scheduler", 1, clk.now(), started_at=clk.now())
        store.beat(conn, DASHBOARD, 4242, clk.now(), started_at=clk.now())

    keeper.run(home, clk, spawn=spawn, sleep=sleep, max_passes=3)
    assert store.get_setting(conn, "keeper.mode") == "stays"
    assert sleeps == [60, 60] and [args[-1] for args, _ in spawn.calls] == [DASHBOARD]


def test_a_failure_noting_the_dashboard_that_made_it_stay_does_not_end_it(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    clk = FakeClock(NOW)
    conn = db.connect(home)
    store.beat(conn, "scheduler", 1, NOW, started_at=NOW)
    real_set = store.set_setting
    failed: list[str] = []

    def locked_once(c: sqlite3.Connection, key: str, value: str | None) -> None:
        if key == keeper.DASHBOARD_PROBLEM and not failed:
            failed.append(key)
            raise sqlite3.OperationalError("database is locked")
        real_set(c, key, value)

    def sleep(seconds: float) -> None:
        clk.advance(seconds=int(seconds))
        store.beat(conn, "scheduler", 1, clk.now(), started_at=clk.now())
        store.beat(conn, DASHBOARD, 4242, clk.now(), started_at=clk.now())

    monkeypatch.setattr(keeper.store, "set_setting", locked_once)
    spawn = started(home, clk, left={DASHBOARD: False})
    assert keeper.run(home, clk, spawn=spawn, sleep=sleep, max_passes=2) == 0
    assert failed == [keeper.DASHBOARD_PROBLEM]
    assert store.get_setting(conn, "keeper.mode") == "stays"
    beat = store.heartbeat(conn, "keeper")
    assert beat is not None and beat.beat_at == clk.now()  # the second pass ran


@pytest.fixture(autouse=True)
def _close_logs():
    yield
    for handler in list(logging.getLogger("cats_eye.keeper").handlers):
        handler.close()
        logging.getLogger("cats_eye.keeper").removeHandler(handler)


# ------------------------------------------------ an alert that could not be sent is tried again


def advance(clk: FakeClock):
    return lambda seconds: clk.advance(seconds=int(seconds))


def test_a_keeper_alert_that_could_not_be_sent_is_tried_on_the_next_pass(home: Path):
    clk = FakeClock(NOW)
    sent: list[str] = []
    mail_is_up = False

    def send(conn: sqlite3.Connection, subject: str, body: str) -> None:
        if not mail_is_up:  # the network is not up yet, just after the restart
            raise mail.SendFailed("could not connect to the mail server (OSError)")
        sent.append(subject)

    def a_pass() -> None:
        dashboard_running(home, clk.now())
        keeper.run(home, clk, spawn=started(home, clk, beats=False), sleep=advance(clk), send=send)

    a_pass()
    with closing(db.connect(home)) as conn:
        assert store.get_setting(conn, keeper.ALERTED) is None
    assert sent == []
    mail_is_up = True
    clk.advance(minutes=5)
    a_pass()
    assert sent == ["cats-eye: the scheduler did not start"]
    clk.advance(minutes=5)
    a_pass()
    assert sent == ["cats-eye: the scheduler did not start"]


def test_a_different_keeper_problem_is_emailed_again(home: Path):
    clk = FakeClock(NOW)
    sent: list[str] = []

    def send(conn: sqlite3.Connection, subject: str, body: str) -> None:
        sent.append(subject)

    dashboard_running(home, clk.now())
    keeper.run(home, clk, spawn=started(home, clk, beats=False), sleep=advance(clk), send=send)
    clk.advance(minutes=5)
    dashboard_running(home, clk.now())
    held = proc.Lock.acquire(paths.lock_file(home))
    assert held is not None
    try:  # now a scheduler holds the lock and does not answer
        keeper.run(home, clk, spawn=started(home, clk), sleep=advance(clk), send=send)
    finally:
        held.release()
    assert sent == [
        "cats-eye: the scheduler did not start",
        "cats-eye: the scheduler is running but not responding",
    ]
