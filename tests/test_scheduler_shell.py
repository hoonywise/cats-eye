import hashlib
import os
import signal
import threading
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from cats_eye import cli, db, paths, proc, scheduler, secrets, store
from cats_eye.clock import FakeClock, utc
from tests.conftest import FakeKeyring, RaisingKeyring


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def run_one_tick(home: Path) -> bool:
    sched = scheduler.Scheduler(home, FakeClock(utc(2026, 12, 8, 16)))
    sched.tick()
    sched.close()
    return True


def test_it_beats_while_it_runs(home: Path):
    clk = FakeClock(utc(2026, 12, 8, 16))
    assert scheduler.run(home, clk, sleep=lambda s: clk.advance(seconds=int(s)), max_ticks=12) == 0
    beat = store.heartbeat(db.connect(home), "scheduler")
    assert beat is not None
    assert beat.pid == os.getpid() and beat.beat_at >= utc(2026, 12, 8, 16, 0, 10)


def test_a_scheduler_with_an_old_heartbeat_under_its_pid_gets_its_own_start_time(home: Path):
    conn = db.connect(home)
    old = utc(2026, 12, 8, 14)
    store.beat(conn, "scheduler", os.getpid(), old, started_at=old)  # a process before a restart
    clk = FakeClock(utc(2026, 12, 8, 16))
    sched = scheduler.Scheduler(home, clk, lock_taken_at=utc(2026, 12, 8, 15, 59, 58))
    clk.advance(seconds=2)
    sched.tick()
    sched.close()
    beat = store.heartbeat(conn, "scheduler")
    assert beat is not None and beat.pid == os.getpid()
    assert beat.started_at == utc(2026, 12, 8, 15, 59, 58)


def test_a_second_scheduler_exits(home: Path, capsys: pytest.CaptureFixture[str]):
    held = proc.Lock.acquire(paths.lock_file(home))
    assert held is not None
    clk = FakeClock(utc(2026, 12, 8, 16))
    assert scheduler.run(home, clk, sleep=lambda s: None, max_ticks=1) == 3  # no real waiting
    assert "The scheduler is already running." in capsys.readouterr().out
    held.release()


def test_the_lock_is_free_again_after_it_ends(home: Path):
    assert scheduler.run(home, FakeClock(utc(2026, 12, 8, 16)), max_ticks=1) == 0
    again = proc.Lock.acquire(paths.lock_file(home))
    assert again is not None
    again.release()


def test_it_records_whether_it_can_read_the_password_store(home: Path, fake_keyring: FakeKeyring):
    conn = db.connect(home)
    assert run_one_tick(home)
    assert store.get_setting(conn, "selfcheck.password_store") == "no probe yet"
    secrets.put("probe", "token-1")
    store.set_setting(conn, "probe.sha256", sha256("token-1"))
    assert run_one_tick(home) and store.get_setting(conn, "selfcheck.password_store") == "ok"
    secrets.put("probe", "something else")
    assert (
        run_one_tick(home)
        and store.get_setting(conn, "selfcheck.password_store") == "cannot read the probe"
    )


def test_a_store_that_fails_in_its_own_words_is_recorded_once_as_unavailable(
    home: Path, raising_keyring: RaisingKeyring
):
    conn = db.connect(home)
    store.set_setting(conn, "probe.sha256", sha256("token-1"))
    store.set_setting(conn, "selfcheck.password_store", "ok")  # from a start by hand
    clk = FakeClock(utc(2026, 12, 8, 16))
    sched = scheduler.Scheduler(home, clk, tz=ZoneInfo("America/Los_Angeles"))
    for _ in range(5):
        sched.tick()
        clk.advance(seconds=1)
    sched.close()
    assert store.get_setting(conn, "selfcheck.password_store") == "unavailable"
    assert store.get_setting(conn, "selfcheck.time_zone") == "America/Los_Angeles"
    assert raising_keyring.asked == 1  # not again at every tick
    log = (paths.logs_dir(home) / "scheduler.log").read_text()
    assert "could not check itself" not in log and RaisingKeyring.SAID not in log


def test_a_self_check_that_fails_is_tried_again_an_hour_later_not_at_every_tick(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    tried: list[int] = []

    def broken(self: scheduler.Scheduler) -> str:
        tried.append(1)
        raise RuntimeError("the self-check broke")

    monkeypatch.setattr(scheduler.Scheduler, "_password_store_state", broken)
    clk = FakeClock(utc(2026, 12, 8, 16))
    sched = scheduler.Scheduler(home, clk, tz=ZoneInfo("America/Los_Angeles"))
    for _ in range(5):
        sched.tick()
        clk.advance(seconds=1)
    assert tried == [1]
    clk.advance(hours=1)
    sched.tick()
    sched.close()
    assert tried == [1, 1]
    conn = db.connect(home)
    assert store.get_setting(conn, "selfcheck.time_zone") == "America/Los_Angeles"
    log = (paths.logs_dir(home) / "scheduler.log").read_text()
    assert log.count("could not check itself") == 2


def test_the_self_check_records_the_time_and_zone(home: Path):
    sched = scheduler.Scheduler(
        home, FakeClock(utc(2026, 12, 8, 16)), tz=ZoneInfo("America/Los_Angeles")
    )
    sched.tick()
    sched.close()
    conn = db.connect(home)
    assert store.get_setting(conn, "selfcheck.time_zone") == "America/Los_Angeles"
    assert store.get_setting(conn, "selfcheck.at") == "2026-12-08T16:00:00Z"


def test_the_self_check_repeats_hourly_and_the_beat_every_five_seconds(home: Path):
    clk = FakeClock(utc(2026, 12, 8, 16))
    sched = scheduler.Scheduler(home, clk)
    conn = db.connect(home)
    sched.tick()
    clk.advance(seconds=3)
    sched.tick()
    beat = store.heartbeat(conn, "scheduler")
    assert beat is not None and beat.beat_at == utc(2026, 12, 8, 16)
    clk.advance(seconds=2)
    sched.tick()
    beat = store.heartbeat(conn, "scheduler")
    assert beat is not None and beat.beat_at == utc(2026, 12, 8, 16, 0, 5)
    clk.advance(minutes=59)
    sched.tick()
    assert store.get_setting(conn, "selfcheck.at") == "2026-12-08T16:00:00Z"
    clk.advance(minutes=1)
    sched.tick()
    assert store.get_setting(conn, "selfcheck.at") == "2026-12-08T17:00:05Z"
    sched.close()


def test_sigterm_ends_the_loop_and_handlers_are_put_back(home: Path):
    before = signal.getsignal(signal.SIGTERM)
    clk = FakeClock(utc(2026, 12, 8, 16))
    ticks: list[int] = []

    def sleep(seconds: float) -> None:
        ticks.append(1)
        if len(ticks) == 3:
            signal.raise_signal(signal.SIGTERM)

    assert scheduler.run(home, clk, sleep=sleep) == 0
    assert len(ticks) == 3
    assert signal.getsignal(signal.SIGTERM) == before


def test_it_runs_outside_the_main_thread(home: Path):
    result: list[int] = []
    thread = threading.Thread(
        target=lambda: result.append(
            scheduler.run(home, FakeClock(utc(2026, 12, 8, 16)), max_ticks=2, sleep=lambda s: None)
        )
    )
    thread.start()
    thread.join()
    assert result == [0]


def test_the_scheduler_command_runs_it(home: Path, monkeypatch: pytest.MonkeyPatch):
    seen: list[tuple[Path, object]] = []
    monkeypatch.setattr(scheduler, "run", lambda h, c: seen.append((h, c)) or 0)
    clk = FakeClock(utc(2026, 12, 8, 16))
    assert cli.main(["scheduler"], clock=clk) == 0
    assert seen == [(home, clk)]


def test_a_clock_that_steps_back_does_not_stall_the_beat(home: Path):
    clk = FakeClock(utc(2026, 12, 8, 16))
    sched = scheduler.Scheduler(home, clk)
    sched.tick()
    clk.set(utc(2026, 12, 8, 15))
    sched.tick()
    beat = store.heartbeat(db.connect(home), "scheduler")
    assert beat is not None and beat.beat_at == utc(2026, 12, 8, 15)
    sched.close()


@pytest.mark.parametrize(
    ("seconds", "fresh"),
    [(0, True), (-59, True), (-60, False), (59, True), (60, False), (3600, False)],
)
def test_a_heartbeat_is_fresh_within_the_limit_on_either_side_of_now(seconds: int, fresh: bool):
    # Negative: the heartbeat is in the past. Positive: it is ahead of now (the clock stepped back).
    now = utc(2026, 12, 8, 16)
    assert scheduler.heartbeat_is_fresh(now + timedelta(seconds=seconds), now) is fresh
