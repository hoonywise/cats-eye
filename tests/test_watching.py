"""cats-eye watching itself: the email after it was down, the watch on the keep-alive, the
keeper's own email, the daily clean-up of old runs and old output, and `restart`."""

import logging
import os
import signal
import sqlite3
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, tzinfo
from pathlib import Path

import pytest

from cats_eye import (
    alerts,
    ask,
    cli,
    db,
    keeper,
    mail,
    paths,
    proc,
    rules,
    scheduler,
    store,
    today,
)
from cats_eye.clock import FakeClock, SystemClock, to_text
from cats_eye.model import Effect, Job, Request, Run, RunState, State
from tests.builders import LA, WED, at, every, job, local
from tests.cli_helpers import a_scheduler, run_cli
from tests.conftest import FakeKeyring
from tests.helpers import (
    SlowSMTP,
    WatchedClock,
    fake_spawn,
    latest,
    load,
    save_mail_settings,
    scheduler_again,
    scheduler_with,
    wait_until,
)
from tests.test_keeper import dashboard_running, started

RESTARTING = "The scheduler is stopping. The keep-alive starts it again within 5 minutes.\n"


def alert_texts(home: Path, kind: str) -> list[tuple[str, str]]:
    """The subject and body of each alert of that kind, oldest first."""
    conn = db.connect(home)
    try:
        rows = conn.execute("SELECT subject, body FROM alerts WHERE kind = ? ORDER BY id", (kind,))
        return [(row["subject"], row["body"]) for row in rows]
    finally:
        conn.close()


def saved_run(
    home: Path,
    *,
    ended: datetime | None,
    state: RunState = RunState.SUCCEEDED,
    output: bool = True,
    followers_done: bool | None = None,
) -> Run:
    """A run of "build" saved to the database with one try, started five minutes before it ended
    (or before 9:00 when it has not ended), and its output folder with try-1.log in it. Its jobs
    after it are handled once it has ended, unless `followers_done` says otherwise."""
    began = (ended or local(9)) - timedelta(minutes=5)
    run = Run(
        -1,
        "build",
        "schedule",
        began,
        state,
        began,
        started_at=began,
        ended_at=ended,
        tries_used=1,
        followers_done=ended is not None if followers_done is None else followers_done,
    )
    conn = db.connect(home)
    try:
        empty = State({}, (), (), began, began)
        with db.transaction(conn):
            ids = store.save_state(conn, empty, replace(empty, runs=(run,)), began)
        run = replace(run, id=ids[-1])
        try_id = store.add_try(conn, run.id, 1, began, f"output/{run.id}/try-1.log")
        if ended is not None:
            store.end_try(conn, try_id, ended, 0, state.value)
    finally:
        conn.close()
    if output:
        folder = paths.output_dir(home, run.id)
        folder.mkdir(parents=True)
        (folder / "try-1.log").write_text("what the job printed\n")
    return run


def log_of(home: Path, part: str) -> str:
    for handler in logging.getLogger(f"cats_eye.{part}").handlers:
        handler.flush()
    return (paths.logs_dir(home) / f"{part}.log").read_text()


@pytest.fixture
def mail_set_up(home: Path, fake_keyring: FakeKeyring) -> None:
    """Mail settings in the database and the mail password in a pretend password store."""
    save_mail_settings(home)


@pytest.fixture(autouse=True)
def _close_logs() -> Iterator[None]:
    yield
    for part in ("keeper", "scheduler"):
        logger = logging.getLogger(f"cats_eye.{part}")
        for handler in list(logger.handlers):
            handler.close()
            logger.removeHandler(handler)


def advance(clk: FakeClock):
    """A keeper's `sleep`: time passes on the pretend clock."""
    return lambda seconds: clk.advance(seconds=int(seconds))


def awake_until(s: scheduler.Scheduler, clk: FakeClock, moment: datetime) -> None:
    """Tick every 10 seconds up to `moment`, then at it: a scheduler awake all along, as opposed
    to a clock set straight to `moment`, which is a gap it slept through."""
    while clk.now() < moment:
        clk.set(min(clk.now() + scheduler.AWAKE_GAP, moment))
        s.tick()


def keeper_checked_in(home: Path, when: datetime | None = None) -> None:
    """A keep-alive heartbeat, just now unless `when` says otherwise."""
    conn = db.connect(home)
    store.beat(
        conn, "keeper", 1, when or SystemClock().now(), started_at=when or SystemClock().now()
    )
    conn.close()


def scheduler_ran_until(home: Path, moment: datetime) -> None:
    """The heartbeat a scheduler that ran until `moment` leaves: the next one to start has an
    earlier moment to check its clock against."""
    conn = db.connect(home)
    store.beat(conn, "scheduler", 1, moment, started_at=moment)
    conn.close()


# ---------------------------------------------------------------- after downtime


def test_after_downtime_one_email_lists_what_was_missed_and_what_started_late(home):
    clk = FakeClock(local(5))
    s = scheduler_with(
        home,
        job("build", name="Warehouse build", command="x", start=at("05:30"), if_missed_s=3600),
        job("refresh", name="Dashboard refresh", command="x", start=at("08:45")),
        clock=clk,
        spawn=fake_spawn,
    )
    s.tick()
    s.close()
    clk.set(local(9, 10))
    scheduler_again(home, clock=clk, spawn=fake_spawn).tick()
    ((subject, body),) = alert_texts(home, "was_down")
    assert subject == "cats-eye was not running for 4h 10m"
    assert body == (
        "cats-eye was not running from Tue Dec 8, 5:00 AM to Tue Dec 8, 9:10 AM.\n"
        "Missed: Warehouse build (due 5:30 AM)\n"
        "Starting late: Dashboard refresh (due 8:45 AM)\n"
    )


def test_a_short_restart_with_nothing_missed_sends_nothing(home):
    clk = FakeClock(local(5))
    s = scheduler_with(home, job("a", command="x", start=at("08:45")), clock=clk, spawn=fake_spawn)
    s.tick()
    s.close()
    clk.advance(minutes=4, seconds=59)
    scheduler_again(home, clock=clk, spawn=fake_spawn).tick()
    assert alert_texts(home, "was_down") == []


def test_five_minutes_down_is_told_even_with_nothing_missed(home):
    clk = FakeClock(local(5))
    s = scheduler_with(home, job("a", command="x", start=at("08:45")), clock=clk, spawn=fake_spawn)
    s.tick()
    s.close()
    clk.advance(minutes=5)
    again = scheduler_again(home, clock=clk, spawn=fake_spawn)
    again.tick()
    clk.advance(seconds=5)
    again.tick()  # the next tick does not tell it again
    assert alert_texts(home, "was_down") == [
        (
            "cats-eye was not running for 5m",
            "cats-eye was not running from Tue Dec 8, 5:00 AM to Tue Dec 8, 5:05 AM.\n",
        )
    ]


def test_a_short_restart_that_started_a_job_a_minute_late_is_told(home):
    clk = FakeClock(local(5))
    s = scheduler_with(
        home,
        job("a", name="Vendor load", command="x", start=at("05:01")),
        clock=clk,
        spawn=fake_spawn,
    )
    s.tick()
    s.close()
    clk.set(local(5, 2))  # due at 5:01, made at 5:02: 60 seconds late
    scheduler_again(home, clock=clk, spawn=fake_spawn).tick()
    assert alert_texts(home, "was_down") == [
        (
            "cats-eye was not running for 2m",
            "cats-eye was not running from Tue Dec 8, 5:00 AM to Tue Dec 8, 5:02 AM.\n"
            "Starting late: Vendor load (due 5:01 AM)\n",
        )
    ]


def test_the_lists_go_by_due_time_and_a_skipped_run_is_in_neither(home):
    clk = FakeClock(local(5))
    s = scheduler_with(
        home,
        job("vendor", name="Vendor download", command="x", start=at("06:00"), if_missed_s=3600),
        job("build", name="Warehouse build", command="x", start=at("05:30"), if_missed_s=3600),
        job("refresh", name="Dashboard refresh", command="x", start=at("08:45")),
        job("publish", name="Weekly publish", command="x", start=at("08:30")),
        job("report", name="Report", command="x", start=at("08:00")),
        clock=clk,
        spawn=fake_spawn,
    )
    s.tick()
    s.close()
    conn = db.connect(home)
    store.add_request(conn, Request("skip", "report"), local(5, 1))  # asked while it was down
    scheduler.handle_requests(conn, local(5, 1), LA, live=False)
    conn.close()
    clk.set(local(9, 10))
    scheduler_again(home, clock=clk, spawn=fake_spawn).tick()
    ((_, body),) = alert_texts(home, "was_down")
    assert body == (
        "cats-eye was not running from Tue Dec 8, 5:00 AM to Tue Dec 8, 9:10 AM.\n"
        "Missed: Warehouse build (due 5:30 AM), Vendor download (due 6:00 AM)\n"
        "Starting late: Weekly publish (due 8:30 AM), Dashboard refresh (due 8:45 AM)\n"
    )


def test_a_job_with_several_runs_is_listed_once_with_its_count(home):
    clk = FakeClock(local(5))
    s = scheduler_with(
        home,
        job(
            "vendor",
            name="Vendor download",
            command="x",
            start=every("15m", start="05:15"),
            if_missed_s=300,
        ),
        job("build", name="Warehouse build", command="x", start=at("05:30"), if_missed_s=3600),
        clock=clk,
        spawn=fake_spawn,
    )
    s.tick()
    s.close()
    clk.set(local(8, 10))  # every 15 minutes from 5:15 to 8:00: 12 runs, all missed
    scheduler_again(home, clock=clk, spawn=fake_spawn).tick()
    ((_, body),) = alert_texts(home, "was_down")
    assert body == (
        "cats-eye was not running from Tue Dec 8, 5:00 AM to Tue Dec 8, 8:10 AM.\n"
        "Missed: Vendor download (12 runs, last due 8:00 AM), Warehouse build (due 5:30 AM)\n"
    )


def test_the_first_start_ever_sends_nothing(home):
    load(home, job("a", command="x", start=at("08:45")), now=local(5))
    clk = FakeClock(local(9, 10))  # its 8:45 run starts late, but there was no scheduler before
    scheduler_again(home, clock=clk, spawn=fake_spawn).tick()
    assert alert_texts(home, "was_down") == []


def test_a_first_tick_that_is_undone_leaves_the_email_to_the_next(home, monkeypatch):
    clk = FakeClock(local(5))
    s = scheduler_with(
        home,
        job("build", name="Warehouse build", command="x", start=at("05:30"), if_missed_s=3600),
        clock=clk,
        spawn=fake_spawn,
    )
    s.tick()
    s.close()
    clk.set(local(9, 10))
    real = store.save_state
    calls: list[int] = []

    def busy_once(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(*args, **kwargs)

    monkeypatch.setattr(store, "save_state", busy_once)
    again = scheduler_again(home, clock=clk, spawn=fake_spawn)
    again.tick()  # rolled back: no runs made, no email
    assert alert_texts(home, "was_down") == []
    clk.advance(seconds=1)
    again.tick()
    clk.advance(seconds=1)
    again.tick()
    ((subject, body),) = alert_texts(home, "was_down")
    assert subject == "cats-eye was not running for 4h 10m"
    assert "Missed: Warehouse build (due 5:30 AM)\n" in body


def test_a_run_due_on_an_earlier_day_names_its_day():
    build = job("build", name="Warehouse build")
    due = local(23)  # Tuesday 11:00 PM, and it is back on Wednesday
    missed = Run(1, "build", "schedule", due, RunState.MISSED, local(9, 10, day=WED))
    subject, body = alerts.compose_downtime(
        [(due - timedelta(hours=1), local(9, 10, day=WED))], [(build, missed)], [], LA
    )
    assert subject == "cats-eye was not running for 11h 10m"
    assert body == (
        "cats-eye was not running from Tue Dec 8, 10:00 PM to Wed Dec 9, 9:10 AM.\n"
        "Missed: Warehouse build (due Tue Dec 8, 11:00 PM)\n"
    )


def test_runs_missed_while_the_pc_slept_are_told(home):
    clk = FakeClock(local(5))
    s = scheduler_with(
        home,
        job("build", name="Warehouse build", command="x", start=at("05:30"), if_missed_s=600),
        clock=clk,
        spawn=fake_spawn,
    )
    s.tick()
    clk.set(local(9, 10))  # the same process: the PC slept, or the clock was set forward
    s.tick()
    clk.advance(seconds=5)
    s.tick()
    assert alert_texts(home, "was_down") == [
        (
            "cats-eye was not running for 4h 10m",
            "cats-eye was not running from Tue Dec 8, 5:00 AM to Tue Dec 8, 9:10 AM.\n"
            "Missed: Warehouse build (due 5:30 AM)\n",
        )
    ]


def test_a_three_minute_gap_with_nothing_due_sends_nothing(home):
    clk = FakeClock(local(5))
    s = scheduler_with(home, job("a", command="x", start=at("08:45")), clock=clk, spawn=fake_spawn)
    s.tick()
    clk.set(local(5, 3))
    s.tick()
    assert alert_texts(home, "was_down") == []


def test_a_clock_set_back_arms_nothing(home, monkeypatch):
    # Armed by the step back, the downtime check would be told at the first tick whose rules do
    # not fail. They fail until a run has come due after 9:00, so that tick makes it late, and a
    # late run is told however short the gap: nothing told shows nothing was armed.
    clk = FakeClock(local(9))
    s = scheduler_with(
        home,
        job("a", name="Vendor load", command="x", start=at("09:01")),
        clock=clk,
        spawn=fake_spawn,
    )
    s.tick()
    broken = FailingRules(monkeypatch)
    clk.set(local(8))  # an hour back
    s.tick()
    awake_until(s, clk, local(9, 2))
    broken.failing = False
    awake_until(s, clk, local(9, 2, 10))
    made = latest(home, "a")
    assert (made.due_at, made.started_at) == (local(9, 1), local(9, 2, 10))  # 70 seconds late
    assert alert_texts(home, "was_down") == []


def rules_fail_for(monkeypatch: pytest.MonkeyPatch, ticks: int) -> None:
    """The rules raise for the next `ticks` calls, then work again."""
    real = rules.tick
    calls: list[int] = []

    def failing_at_first(state, now, tz):
        calls.append(1)
        if len(calls) <= ticks:
            raise RuntimeError("a rules bug")
        return real(state, now, tz)

    monkeypatch.setattr(rules, "tick", failing_at_first)


class FailingRules:
    """The rules raise while `failing` is true, as it is at first."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.failing = True
        real = rules.tick

        def tick(state: State, now: datetime, tz: tzinfo) -> tuple[State, list[Effect]]:
            if self.failing:
                raise RuntimeError("a rules bug")
            return real(state, now, tz)

        monkeypatch.setattr(rules, "tick", tick)


def test_a_gap_whose_first_tick_cannot_decide_is_told_when_the_rules_recover(home, monkeypatch):
    clk = FakeClock(local(5))
    s = scheduler_with(
        home,
        job("build", name="Warehouse build", command="x", start=at("05:30"), if_missed_s=600),
        clock=clk,
        spawn=fake_spawn,
    )
    s.tick()
    rules_fail_for(monkeypatch, 2)
    clk.set(local(9, 10))  # the PC slept
    s.tick()
    clk.advance(seconds=5)
    s.tick()
    assert alert_texts(home, "was_down") == []  # nothing can be said while the rules fail
    clk.advance(seconds=5)
    s.tick()  # they work again: the run is made, missed, and told
    clk.advance(seconds=5)
    s.tick()
    assert alert_texts(home, "was_down") == [
        (
            "cats-eye was not running for 4h 10m",
            "cats-eye was not running from Tue Dec 8, 5:00 AM to Tue Dec 8, 9:10 AM.\n"
            "Missed: Warehouse build (due 5:30 AM)\n",
        )
    ]


def test_runs_missed_while_the_rules_failed_after_a_start_are_told(home, monkeypatch):
    clk = FakeClock(local(5))
    s = scheduler_with(
        home,
        job("build", name="Warehouse build", command="x", start=at("05:30"), if_missed_s=600),
        clock=clk,
        spawn=fake_spawn,
    )
    s.tick()
    s.close()
    rules_fail_for(monkeypatch, 1)
    clk.set(local(9, 10))
    again = scheduler_again(home, clock=clk, spawn=fake_spawn)
    again.tick()  # the first tick after the start cannot decide
    clk.advance(seconds=5)
    again.tick()
    ((subject, body),) = alert_texts(home, "was_down")
    assert subject == "cats-eye was not running for 4h 10m"
    assert body.endswith("Missed: Warehouse build (due 5:30 AM)\n")


OFF_OVERNIGHT = (
    "cats-eye was not running for 9h",
    "cats-eye was not running from Tue Dec 8, 10:00 PM to Wed Dec 9, 7:00 AM.\n"
    "Missed: Warehouse build (due 5:30 AM)\n",
)


def off_overnight(home: Path, clk: FakeClock) -> None:
    """A scheduler for the 5:30 build that runs at 10:00 PM, then the PC is turned off: its
    heartbeat stays. The clock is set to 7:00 AM the next day, when the PC is back."""
    s = scheduler_with(
        home,
        job("build", name="Warehouse build", command="x", start=at("05:30"), if_missed_s=600),
        clock=clk,
        spawn=fake_spawn,
    )
    s.tick()
    s.close()
    clk.set(local(7, day=WED))


def test_untold_downtime_survives_a_scheduler_restart(home, monkeypatch):
    clk = FakeClock(local(22))
    off_overnight(home, clk)
    broken = FailingRules(monkeypatch)
    first = scheduler_again(home, clock=clk, spawn=fake_spawn)
    awake_until(first, clk, local(7, 20, day=WED))  # the rules raise from 7:00
    conn = db.connect(home)
    store.add_request(conn, Request("shutdown"), clk.now())  # `restart`, after pulling a fix
    conn.close()
    first.tick()
    assert first.shutdown_asked
    first.close()
    clk.set(local(7, 22, day=WED))  # the keep-alive starts it again
    again = scheduler_again(home, clock=clk, spawn=fake_spawn)
    again.tick()  # the rules still raise
    broken.failing = False
    clk.advance(seconds=5)
    again.tick()
    assert alert_texts(home, "was_down") == [OFF_OVERNIGHT]
    again.close()  # killed: a start after a downtime it told does not tell it again
    clk.advance(seconds=30)
    scheduler_again(home, clock=clk, spawn=fake_spawn).tick()
    assert alert_texts(home, "was_down") == [OFF_OVERNIGHT]


def test_untold_downtime_survives_a_restart_after_a_tick_that_was_undone(home, monkeypatch):
    clk = FakeClock(local(22))
    off_overnight(home, clk)
    real = store.save_state

    def locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(store, "save_state", locked)
    dying = scheduler_again(home, clock=clk, spawn=fake_spawn)
    dying.tick()  # 7:00: rolled back, yet it beats to show it is alive
    dying.close()  # and then it dies
    monkeypatch.setattr(store, "save_state", real)
    clk.advance(minutes=1)
    scheduler_again(home, clock=clk, spawn=fake_spawn).tick()
    assert alert_texts(home, "was_down") == [OFF_OVERNIGHT]


@pytest.mark.parametrize(
    "kept",
    [
        "not json",
        '[["x", "y"]]',
        '[["not a time", "2026-12-08T17:00:00Z", false]]',
        "[[1, 2, true]]",
        "7",
        '{"from": 1}',
        "null",
        pytest.param("[" * 100_000 + "]" * 100_000, id="nested too deep"),  # RecursionError
    ],
)
def test_a_downtime_setting_that_cannot_be_read_does_not_stop_the_scheduler(home, kept):
    scheduler_ran_until(home, local(8, 59))
    conn = db.connect(home)
    store.set_setting(conn, scheduler.DOWNTIME, kept)
    assert scheduler.run(home, FakeClock(local(9)), sleep=lambda s: None, max_ticks=1) == 0
    beat = store.heartbeat(conn, "scheduler")
    assert beat is not None and beat.beat_at == local(9)
    assert store.get_setting(conn, scheduler.DOWNTIME) is None  # put right by the tick that told
    conn.close()
    assert "scheduler.downtime could not be read (" in log_of(home, "scheduler")


def test_a_second_gap_while_rules_fail_is_in_the_email(home, monkeypatch):
    clk = FakeClock(local(22))
    s = scheduler_with(
        home,
        job("build", name="Warehouse build", command="x", start=at("05:30"), if_missed_s=600),
        job("report", name="Report", command="x", start=at("08:00"), if_missed_s=600),
        clock=clk,
        spawn=fake_spawn,
    )
    s.tick()
    s.close()  # the PC is turned off
    broken = FailingRules(monkeypatch)
    clk.set(local(7, day=WED))
    again = scheduler_again(home, clock=clk, spawn=fake_spawn)
    awake_until(again, clk, local(7, 30, day=WED))  # the rules raise from 7:00
    clk.set(local(9, day=WED))  # the PC slept from 7:30
    again.tick()
    broken.failing = False
    clk.advance(seconds=5)
    again.tick()
    assert alert_texts(home, "was_down") == [
        (
            "cats-eye was not running for 10h 30m",
            "cats-eye was not running from Tue Dec 8, 10:00 PM to Wed Dec 9, 7:00 AM.\n"
            "Missed: Warehouse build (due 5:30 AM)\n"
            "\n"
            "cats-eye was not running from Wed Dec 9, 7:30 AM to Wed Dec 9, 9:00 AM.\n"
            "Missed: Report (due 8:00 AM)\n",
        )
    ]


def test_a_slow_tick_is_not_reported_as_downtime(home):
    clk = FakeClock(local(7, 59, 55))

    def slow_start(args, log) -> proc.Spawned:  # a stand-in for any slow step of a tick
        clk.advance(seconds=70)
        return proc.Spawned(1, True)

    s = scheduler_with(
        home,
        job("build", name="Warehouse build", command="x", start=at("07:59")),
        job("refresh", name="Dashboard refresh", command="x", start=at("08:00")),
        clock=clk,
        spawn=slow_start,
    )
    s.tick()  # 7:59:55: starting the build takes until 8:01:05
    conn = db.connect(home)
    beat = store.heartbeat(conn, "scheduler")
    conn.close()
    clk.advance(seconds=1)
    s.tick()  # 8:01:06: the refresh, due at 8:00, starts more than a minute late
    assert alert_texts(home, "was_down") == []  # cats-eye was running all along
    refresh = latest(home, "refresh")
    assert (refresh.state, refresh.started_at) == (RunState.RUNNING, local(8, 1, 6))
    assert beat is not None and beat.beat_at == local(8, 1, 5)  # it beat as the slow tick ended


def test_runs_missed_while_the_pc_slept_inside_a_tick_are_told(home, monkeypatch):
    clk = FakeClock(local(22, 59, 59))
    s = scheduler_with(
        home,
        job("export", name="Nightly export", command="x", start=at("02:00"), if_missed_s=600),
        clock=clk,
        spawn=fake_spawn,
    )
    s.tick()
    real = s._watch_clock
    slept: list[datetime] = []

    def falls_asleep(now: datetime) -> None:
        real(now)
        if not slept:  # the PC sleeps in the middle of this tick, not between two ticks
            slept.append(now)
            clk.set(local(7, day=WED))

    monkeypatch.setattr(s, "_watch_clock", falls_asleep)
    clk.advance(seconds=1)
    s.tick()  # 11:00 PM, and it ends at 7:00 AM
    clk.advance(seconds=1)
    s.tick()  # 7:00:01: one second after the last tick ended, and the 2:00 run is missed
    assert latest(home, "export").state is RunState.MISSED
    assert alert_texts(home, "was_down") == [
        (
            "cats-eye was not running for 8h",
            "cats-eye was not running from Tue Dec 8, 11:00 PM to Wed Dec 9, 7:00 AM.\n"
            "Missed: Nightly export (due 2:00 AM)\n",
        )
    ]


def test_the_tick_that_accepts_a_shutdown_does_not_beat_as_it_ends(home):
    """`restart` takes a beat after the tick that accepted it for a scheduler still running
    (`cli._still_running`), so that tick beats no more, however long its slow steps take."""
    clk = FakeClock(local(7, 59, 57))
    conn = db.connect(home)
    answered: list[store.Heartbeat | None] = []

    def slow_start(args, log) -> proc.Spawned:  # after the shutdown was saved as done
        answered.append(store.heartbeat(conn, "scheduler"))  # what `restart` reads then
        clk.advance(seconds=6)
        return proc.Spawned(1, True)

    s = scheduler_with(
        home, job("build", command="x", start=at("08:00")), clock=clk, spawn=slow_start
    )
    s.tick()  # 7:59:57: it beats
    asked = store.add_request(conn, Request("shutdown"), clk.now())
    clk.set(local(8))  # 3 s later: no beat is due as the tick starts, and one is as it ends
    s.tick()
    assert s.shutdown_asked and store.request_result(conn, asked) == ("done", None)
    beat = store.heartbeat(conn, "scheduler")
    conn.close()
    assert answered == [beat] and beat is not None and beat.beat_at == local(7, 59, 57)


# ---------------------------------------------------------------- the keep-alive is watched


def test_a_quiet_keep_alive_is_told_once_and_clears_when_it_returns(home):
    clk = FakeClock(local(8))
    s = scheduler_with(home, clock=clk)
    conn = db.connect(home)
    store.beat(conn, "keeper", 9, local(8), started_at=local(8))
    s.tick()
    awake_until(s, clk, local(8, 19, 59))  # the scheduler awake all along (see the next test)
    assert alert_texts(home, "keepalive") == []
    awake_until(s, clk, local(8, 20))
    awake_until(s, clk, local(9))
    assert [t[0] for t in alert_texts(home, "keepalive")] == [
        "cats-eye: the keep-alive has stopped checking in"
    ]
    assert store.get_setting(conn, "keepalive.problem") is not None
    store.beat(conn, "keeper", 9, local(9, 1), started_at=local(9, 1))
    awake_until(s, clk, local(9, 1))
    assert store.get_setting(conn, "keepalive.problem") is None
    conn.close()


def test_a_keepalive_beat_dated_ahead_counts_as_silent(home):
    """The keep-alive's last beat is 3 hours ahead of now (the clock was set back): it counts as
    silent, so after the quiet limit awake the scheduler records the problem and tells it."""
    clk = FakeClock(local(8))
    s = scheduler_with(home, clock=clk)
    keeper_checked_in(home, local(11))
    s.tick()
    awake_until(s, clk, local(8, 19, 59))
    assert alert_texts(home, "keepalive") == []
    awake_until(s, clk, local(8, 20))
    assert [t[0] for t in alert_texts(home, "keepalive")] == [
        "cats-eye: the keep-alive has stopped checking in"
    ]
    conn = db.connect(home)
    assert store.get_setting(conn, "keepalive.problem") is not None
    conn.close()


def test_the_keep_alive_is_not_judged_right_after_a_wake(home):
    clk = FakeClock(local(8))
    s = scheduler_with(home, clock=clk)
    keeper_checked_in(home, local(8))
    s.tick()
    clk.set(local(8, 4))
    s.tick()
    clk.set(local(10))  # the PC slept for two hours, and Task Scheduler with it
    s.tick()
    assert alert_texts(home, "keepalive") == []
    awake_until(s, clk, local(10, 19, 59))
    assert alert_texts(home, "keepalive") == []
    awake_until(s, clk, local(10, 20))  # 20 minutes awake, and still no keep-alive
    assert [t[0] for t in alert_texts(home, "keepalive")] == [
        "cats-eye: the keep-alive has stopped checking in"
    ]


def test_a_keep_alive_problem_is_not_cleared_by_a_wake(home):
    clk = FakeClock(local(8))
    s = scheduler_with(home, clock=clk)
    keeper_checked_in(home, local(8))
    s.tick()
    awake_until(s, clk, local(8, 20))
    clk.set(local(11))  # it slept; the keep-alive is still silent
    s.tick()
    awake_until(s, clk, local(11, 30))
    conn = db.connect(home)
    assert store.get_setting(conn, "keepalive.problem") is not None
    conn.close()
    assert len(alert_texts(home, "keepalive")) == 1


def test_the_keep_alive_alert_says_when_it_last_checked_in(home):
    clk = FakeClock(local(8, 30))
    s = scheduler_with(home, clock=clk)
    keeper_checked_in(home, local(8, 5))
    s.tick()
    awake_until(s, clk, local(8, 50))  # 20 minutes of this scheduler awake
    assert alert_texts(home, "keepalive") == [
        (
            "cats-eye: the keep-alive has stopped checking in",
            "The keep-alive last checked in at Tue Dec 8, 8:05 AM. cats-eye will not come back "
            "after the next restart of this PC until it is fixed.\n"
            "Run: python -m cats_eye doctor\n",
        )
    ]


def test_no_keep_alive_was_ever_set_up_so_nothing_is_said(home):
    clk = FakeClock(local(8))
    s = scheduler_with(home, clock=clk)
    s.tick()
    clk.advance(hours=5)
    s.tick()
    clk.advance(seconds=61)
    s.tick()
    assert alert_texts(home, "keepalive") == []


def test_today_says_when_the_keep_alive_has_stopped_checking_in(home):
    conn = db.connect(home)
    store.beat(conn, "scheduler", 1, local(9), started_at=local(9))
    assert "The keep-alive has stopped checking in." not in today.header(conn, local(9), LA)
    store.set_setting(conn, "keeper.problem", "the scheduler did not start")
    store.set_setting(conn, "keepalive.problem", "the keep-alive has stopped checking in")
    assert today.header(conn, local(9), LA)[1:] == [
        "The keep-alive reported a problem: the scheduler did not start.",
        "The keep-alive has stopped checking in.",
    ]
    conn.close()


# ---------------------------------------------------------------- a clock behind what was planned

CLOCK_PROBLEM = (
    "the PC's clock is behind what cats-eye has already planned: "
    "no scheduled job will start until Thu Jan 7, 5:00 AM"
)


def ahead_then_set_right(
    home: Path, clk: FakeClock, ahead: timedelta = timedelta(days=30)
) -> tuple[scheduler.Scheduler, datetime]:
    """A scheduler for Warehouse build (7:00 every day) whose clock reads `ahead` (30 days: Thursday
    January 7 at 5:00:05 AM) ahead for one tick, and is then set right; that wrong moment."""
    s = scheduler_with(
        home,
        job("build", name="Warehouse build", command="x", start=at("07:00")),
        clock=clk,
        spawn=fake_spawn,
    )
    s.tick()
    clk.advance(seconds=5)
    s.tick()
    real = clk.now()
    wrong = real + ahead
    clk.set(wrong)
    s.tick()
    clk.set(real + timedelta(seconds=10))
    s.tick()
    return s, wrong


def clock_alert(now: str, until: str) -> tuple[str, str]:
    """The subject and body of the clock alert, for the moments as the alert shows them."""
    return (
        "cats-eye: the PC's clock went back, so scheduled jobs will not start",
        f"The PC's clock now reads {now}. cats-eye had already planned every job up to {until}, "
        "so no scheduled job will start until the clock reaches it. Either the clock was ahead "
        "before, or it is behind now.\n"
        "A job can still be started by hand: python -m cats_eye run-now <job>\n"
        "Run: python -m cats_eye doctor\n",
    )


def test_a_clock_that_was_ahead_is_told_until_it_passes_what_was_planned(home, fake_keyring):
    clk = FakeClock(local(5))
    s, wrong = ahead_then_set_right(home, clk)
    conn = db.connect(home)
    assert store.get_setting(conn, "clock.problem") == CLOCK_PROBLEM
    assert store.scheduled_through(conn) == wrong  # told, not repaired: that is the owner's call
    assert alert_texts(home, "clock") == [clock_alert("Tue Dec 8, 5:00 AM", "Thu Jan 7, 5:00 AM")]
    _, said = run_cli(home, "today", clk=clk)
    assert f"\nThe scheduler reported a problem: {CLOCK_PROBLEM}.\n" in said
    _, said = run_cli(home, "doctor", clk=clk)
    assert f"\nFAIL  The scheduler reported: {CLOCK_PROBLEM}\n" in said
    clk.advance(seconds=5)
    s.tick()
    clk.set(wrong - timedelta(days=2))  # still far behind: nothing new is said
    s.tick()
    assert store.get_setting(conn, "clock.problem") == CLOCK_PROBLEM
    assert len(alert_texts(home, "clock")) == 1
    clk.set(wrong - timedelta(minutes=5))  # under ten minutes behind, but still nothing starts
    s.tick()
    assert store.get_setting(conn, "clock.problem") == CLOCK_PROBLEM
    assert len(alert_texts(home, "clock")) == 1
    clk.set(wrong + timedelta(seconds=5))  # past what was planned
    s.tick()
    assert store.get_setting(conn, "clock.problem") is None
    assert len(alert_texts(home, "clock")) == 1
    conn.close()


def test_a_clock_set_back_23_hours_is_told_once(home):
    clk = FakeClock(local(9))
    s = scheduler_with(
        home,
        job("build", name="Warehouse build", command="x", start=at("07:00")),
        clock=clk,
        spawn=fake_spawn,
    )
    s.tick()
    clk.set(local(9) - timedelta(hours=23))  # Monday 10:00 AM: Tuesday's 7:00 AM run waits
    s.tick()
    clk.advance(seconds=5)
    s.tick()
    conn = db.connect(home)
    assert store.get_setting(conn, "clock.problem") == (
        "the PC's clock is behind what cats-eye has already planned: "
        "no scheduled job will start until Tue Dec 8, 9:00 AM"
    )
    conn.close()
    assert alert_texts(home, "clock") == [clock_alert("Mon Dec 7, 10:00 AM", "Tue Dec 8, 9:00 AM")]


@pytest.mark.parametrize("behind", [timedelta(minutes=5), timedelta(minutes=10)])
def test_a_clock_up_to_ten_minutes_behind_what_was_planned_is_not_told(home, behind):
    clk = FakeClock(local(9))
    s = scheduler_with(home, clock=clk, spawn=fake_spawn)
    s.tick()
    clk.set(local(9) - behind)  # as a time sync sets a clock that ran fast
    s.tick()
    conn = db.connect(home)
    assert store.get_setting(conn, "clock.problem") is None
    conn.close()
    assert alert_texts(home, "clock") == []


def test_a_clock_that_goes_ahead_again_after_catching_up_is_told_again(home):
    clk = FakeClock(local(5))
    s, wrong = ahead_then_set_right(home, clk)
    clk.set(wrong + timedelta(seconds=5))  # caught up: the first episode is over
    s.tick()
    clk.set(wrong + timedelta(days=30))  # ahead again, for one tick
    s.tick()
    clk.set(wrong + timedelta(seconds=15))  # and set right again
    s.tick()
    assert len(alert_texts(home, "clock")) == 2


@pytest.mark.parametrize("ahead", [timedelta(days=30), timedelta(hours=23)])
def test_a_job_can_still_be_started_by_hand_while_the_clock_is_behind(home, ahead):
    clk = FakeClock(local(5))
    s, _ = ahead_then_set_right(home, clk, ahead)
    conn = db.connect(home)
    asked = store.add_request(conn, Request("run_now", "build"), clk.now())  # what run-now asks
    s.tick()
    assert store.request_result(conn, asked) == ("done", None)
    by_hand = [r for r in store.recent_runs(conn, "build", 100) if r.origin == "manual"]
    assert [r.state for r in by_hand] == [RunState.RUNNING]
    conn.close()


# ---------------------------------------------------------------- the keeper's own email


def test_the_keeper_emails_by_itself_once_when_it_cannot_start_the_scheduler(home, mail_set_up):
    clk = FakeClock(local(8))
    sent = []
    for _ in range(2):
        dashboard_running(home, clk.now())  # each pass is about the scheduler only
        keeper.run(
            home,
            clk,
            spawn=started(home, clk, beats=False),
            sleep=advance(clk),
            send=lambda c, s, b: sent.append(s),
        )
    assert sent == ["cats-eye: the scheduler did not start"]


def test_the_keepers_email_says_what_and_when(home, monkeypatch):
    clk = FakeClock(local(8))
    dashboard_running(home, clk.now())  # so no wait for a dashboard moves the clock on
    sent: list[tuple[str, str]] = []

    def send(conn, subject, body):
        sent.append((subject, body))

    keeper.run(
        home, clk, spawn=started(home, clk, beats=False), sleep=advance(clk), send=send, tz=LA
    )
    scheduler_ran_until(home, clk.now())
    keeper.run(home, clk, spawn=started(home, clk), send=send)  # healthy: told again next time

    def unreadable():
        raise LookupError("no zone")

    monkeypatch.setattr(keeper, "local_zone", unreadable)
    clk.advance(minutes=5)
    dashboard_running(home, clk.now())
    keeper.run(home, clk, spawn=started(home, clk, beats=False), sleep=advance(clk), send=send)
    assert sent == [
        (
            "cats-eye: the scheduler did not start",
            "The keep-alive could not start the scheduler at Tue Dec 8, 8:00 AM: "
            "the scheduler did not start.\nRun: python -m cats_eye doctor\n",
        ),
        (
            "cats-eye: the scheduler did not start",
            "The keep-alive could not start the scheduler at 2026-12-08T16:06:00Z: "
            "the scheduler did not start.\nRun: python -m cats_eye doctor\n",
        ),
    ]


def test_a_healthy_keeper_pass_clears_both_settings(home):
    clk = FakeClock(local(8))
    conn = db.connect(home)
    dashboard_running(home, clk.now())  # still fresh at the second pass, 30 seconds on
    keeper.run(
        home, clk, spawn=started(home, clk, beats=False), sleep=advance(clk), send=lambda *a: None
    )
    assert store.get_setting(conn, "keeper.problem") == "the scheduler did not start"
    assert store.get_setting(conn, "keeper.alerted") is not None
    store.beat(conn, "scheduler", 1, clk.now(), started_at=clk.now())
    keeper.run(home, clk, spawn=started(home, clk), send=lambda *a: None)
    assert store.get_setting(conn, "keeper.problem") is None
    assert store.get_setting(conn, "keeper.alerted") is None
    conn.close()


def test_the_keepers_email_failing_does_not_raise_and_is_tried_again_next_pass(home):
    clk = FakeClock(local(8))
    tried: list[str] = []

    def failing(conn, subject, body):
        tried.append(subject)
        raise mail.SendFailed("could not connect to the mail server (OSError)")

    for _ in range(2):
        dashboard_running(home, clk.now())
        code = keeper.run(
            home, clk, spawn=started(home, clk, beats=False), sleep=advance(clk), send=failing
        )
        assert code == 0
    assert tried == ["cats-eye: the scheduler did not start"] * 2
    log = log_of(home, "keeper")
    assert log.count("could not connect to the mail server (OSError)") == 2
    assert "Traceback" not in log


def test_an_unexpected_mail_error_does_not_stop_the_keeper_and_its_text_is_not_logged(home):
    clk = FakeClock(local(8))

    def broken(conn, subject, body):
        raise RuntimeError("smtp said: password=hunter2")

    dashboard_running(home, clk.now())
    code = keeper.run(
        home, clk, spawn=started(home, clk, beats=False), sleep=advance(clk), send=broken
    )
    assert code == 0
    log = log_of(home, "keeper")
    assert "RuntimeError" in log and "hunter2" not in log


def test_the_keeper_does_not_call_a_busy_scheduler_not_responding(home, mail_set_up, monkeypatch):
    clk = WatchedClock(local(8))
    conn = db.connect(home)
    alerts.record(conn, "failed", None, "build", "cats-eye: Warehouse build failed", "b", clk.now())
    conn.close()
    server = SlowSMTP(clk, seconds=70)  # sending the alert takes 70 s
    monkeypatch.setattr("smtplib.SMTP", server.factory)
    problems: list[str | None] = []
    emailed: list[str] = []

    def time_passes(seconds: float) -> None:  # the scheduler's sleep between its ticks
        assert server.began.wait(10)
        clk.advance(seconds=int(seconds))
        if clk.now() >= local(8, 1, 5) and not problems:  # 65 s into the sending
            dashboard_running(home, clk.now())  # the pass is about the scheduler only
            keeper.run(
                home,
                clk,
                spawn=started(home, clk),
                sleep=lambda seconds: None,
                send=lambda c, subject, b: emailed.append(subject),
            )
            read = db.connect(home)
            problems.append(store.get_setting(read, keeper.PROBLEM))
            read.close()

    # The scheduler as it runs, holding its lock; the keeper's pass comes between two ticks.
    assert scheduler.run(home, clk, sleep=time_passes, max_ticks=75) == 0
    assert problems == [None] and emailed == []
    assert server.calls[-2:] == ["send_message", "quit"]  # the alert went out all the same


# ---------------------------------------------------------------- the scheduler's own alert


def test_a_scheduler_error_that_comes_and_goes_is_told_at_most_once_an_hour(home, monkeypatch):
    clk = FakeClock(local(8))
    s = scheduler_with(home, clock=clk, spawn=fake_spawn)
    conn = db.connect(home)
    real = rules.tick
    calls: list[int] = []

    def every_other(state, now, tz):
        calls.append(1)
        if len(calls) % 2:
            raise RuntimeError("a rules bug")
        return real(state, now, tz)

    monkeypatch.setattr(rules, "tick", every_other)
    problems = []
    for _ in range(20):
        s.tick()
        problems.append(store.get_setting(conn, "scheduler.problem") is not None)
        clk.advance(seconds=5)
    assert problems == [True, False] * 10  # set and cleared as before
    assert len(alert_texts(home, "scheduler_error")) == 1
    clk.set(local(8, 59, 59))  # a gap, so a was_down alert too; only scheduler_error counts here
    s.tick()
    s.tick()
    assert len(alert_texts(home, "scheduler_error")) == 1
    clk.set(local(9))
    s.tick()
    s.tick()
    assert len(alert_texts(home, "scheduler_error")) == 2
    conn.close()


def test_a_problem_that_returns_within_the_hour_is_told_once_the_hour_has_passed(home, monkeypatch):
    clk = FakeClock(local(9))
    s = scheduler_with(home, clock=clk, spawn=fake_spawn)
    broken = FailingRules(monkeypatch)
    s.tick()  # 9:00: the problem, and its alert
    broken.failing = False
    clk.set(local(9, 10))
    s.tick()  # 9:10: it can decide again
    conn = db.connect(home)
    assert store.get_setting(conn, "scheduler.problem") is None
    conn.close()
    broken.failing = True  # 9:40: the problem is back, and stays
    told: list[int] = []
    for moment in (local(9, 40), local(9, 59, 59), local(10), local(10, 0, 5), local(11, 30)):
        clk.set(moment)
        s.tick()
        told.append(len(alert_texts(home, "scheduler_error")))
    assert told == [1, 1, 2, 2, 2]  # held back by the hour, told at 10:00, and only once


# ---------------------------------------------------------------- the scheduler's lock


def test_the_scheduler_waits_for_a_lock_held_for_a_moment(home):
    held = proc.Lock.acquire(paths.lock_file(home))
    assert held is not None
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 3:
            held.release()  # a command applied its request and let go

    assert scheduler.run(home, FakeClock(local(8)), sleep=sleep, max_ticks=1) == 0
    assert len(sleeps) == 3 and all(0 < s <= 0.5 for s in sleeps)


def test_a_lock_held_throughout_is_another_scheduler(home, capsys: pytest.CaptureFixture[str]):
    held = proc.Lock.acquire(paths.lock_file(home))
    assert held is not None
    sleeps: list[float] = []
    try:
        assert scheduler.run(home, FakeClock(local(8)), sleep=sleeps.append, max_ticks=1) == 3
    finally:
        held.release()
    assert sum(sleeps) == pytest.approx(5) and max(sleeps) <= 0.5
    assert capsys.readouterr().out == "The scheduler is already running.\n"


# ---------------------------------------------------------------- clean-up


def test_old_runs_and_old_output_are_removed(home):
    conn = db.connect(home)
    old, recent_output, fresh = (
        saved_run(home, ended=local(9) - timedelta(days=91)),
        saved_run(home, ended=local(9) - timedelta(days=31)),
        saved_run(home, ended=local(9) - timedelta(days=29)),
    )
    store.clean_up(conn, home, local(9))
    assert store.get_run(conn, old.id) is None and not (home / "output" / str(old.id)).exists()
    assert store.tries(conn, old.id) == []
    assert (
        store.get_run(conn, recent_output.id) is not None
        and not (home / "output" / str(recent_output.id)).exists()
    )
    assert (home / "output" / str(fresh.id) / "try-1.log").exists()
    conn.close()


def test_clean_up_never_touches_a_run_that_has_not_ended(home):
    conn = db.connect(home)
    long_ago = local(9) - timedelta(days=200)
    running = saved_run(home, ended=None, state=RunState.RUNNING)
    waiting = saved_run(home, ended=None, state=RunState.WAITING_TURN)
    conn.execute(  # made, started and last seen 200 days ago: still not ended
        "UPDATE runs SET due_at = ?, created_at = ?, started_at = ?, beat_at = ?",
        (to_text(long_ago),) * 4,
    )
    saved_run(home, ended=local(9) - timedelta(days=1))  # the newest run
    store.clean_up(conn, home, local(9))
    for run in (running, waiting):
        assert store.get_run(conn, run.id) is not None
        assert (home / "output" / str(run.id) / "try-1.log").exists()
        assert len(store.tries(conn, run.id)) == 1
    conn.close()


def test_the_newest_run_is_kept_so_its_id_is_never_given_again(home):
    conn = db.connect(home)
    old = saved_run(home, ended=local(9) - timedelta(days=95))
    newest = saved_run(home, ended=local(9) - timedelta(days=91))
    # Its failure alert was never sent (mail was never set up), so clean-up keeps the alert.
    alerts.record(conn, "failed", newest.id, "build", "s", "b", local(9) - timedelta(days=91))
    store.clean_up(conn, home, local(9))
    assert store.get_run(conn, old.id) is None
    assert store.get_run(conn, newest.id) is not None  # its output is gone all the same
    assert not (home / "output" / str(newest.id)).exists()
    # Had its row gone, SQLite would give the next run the same id, and that run's failure
    # alert would be dropped as already recorded.
    later = saved_run(home, ended=local(9))
    assert later.id == newest.id + 1
    assert alerts.record(conn, "failed", later.id, "build", "s", "b", local(9)) is True
    conn.close()


def test_old_sent_alerts_and_old_finished_requests_are_removed(home):
    conn = db.connect(home)
    now = local(9)
    for run_id, days in ((1, 91), (2, 91), (3, 89)):
        alerts.record(conn, "failed", run_id, "build", "s", "b", now - timedelta(days=days))
    conn.execute("UPDATE alerts SET sent_at = created_at WHERE run_id IN (1, 3)")  # 2 never sent

    def asked(days: int, finished: int | None = None, cancelled: bool = False) -> int:
        request_id = store.add_request(conn, Request("skip", "build"), now - timedelta(days=days))
        if finished is not None:
            store.finish_request(conn, request_id, None, now - timedelta(days=finished))
        if cancelled:
            store.cancel_request(conn, request_id)
        return request_id

    asked(9, finished=8)
    recent = asked(9, finished=6)
    still_new = asked(30)
    asked(8, cancelled=True)
    store.clean_up(conn, home, now)
    assert [row["run_id"] for row in conn.execute("SELECT run_id FROM alerts ORDER BY id")] == [
        2,
        3,
    ]
    assert [row["id"] for row in conn.execute("SELECT id FROM requests ORDER BY id")] == [
        recent,
        still_new,
    ]
    conn.close()


def test_the_clean_up_removes_a_link_but_never_what_it_points_to(home, tmp_path):
    conn = db.connect(home)
    run = saved_run(home, ended=local(9) - timedelta(days=31), output=False)
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "keep.txt").write_text("not cats-eye's")
    link = home / "output" / str(run.id)
    link.parent.mkdir(exist_ok=True)
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("this PC does not let this account make links")
    store.clean_up(conn, home, local(9))
    assert not os.path.lexists(link)
    assert (outside / "keep.txt").read_text() == "not cats-eye's"
    conn.close()


def test_a_run_whose_jobs_after_it_are_not_handled_keeps_its_row(home):
    conn = db.connect(home)
    waiting = saved_run(home, ended=local(9) - timedelta(days=91), followers_done=False)
    handled = saved_run(home, ended=local(9) - timedelta(days=91))
    saved_run(home, ended=local(9) - timedelta(days=1))  # the newest run
    store.clean_up(conn, home, local(9))
    assert store.get_run(conn, waiting.id) is not None  # the rules still need it
    assert not (home / "output" / str(waiting.id)).exists()  # its output goes all the same
    assert store.get_run(conn, handled.id) is None
    conn.close()


def make_junction(target: Path, junction: Path) -> None:
    """A Windows directory junction: no special right is needed to make one."""
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(junction))
    else:
        raise AssertionError("junctions exist on Windows only")


@pytest.mark.skipif(sys.platform != "win32", reason="junctions exist on Windows only")
def test_the_clean_up_removes_junctions_but_never_what_they_point_to(home, tmp_path):
    conn = db.connect(home)
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "keep.txt").write_text("not cats-eye's")
    as_folder = saved_run(home, ended=local(9) - timedelta(days=31), output=False)
    (home / "output").mkdir(exist_ok=True)
    make_junction(outside, home / "output" / str(as_folder.id))  # output/<id> is a junction
    inside = saved_run(home, ended=local(9) - timedelta(days=31))  # a real folder holding one
    make_junction(outside, home / "output" / str(inside.id) / "a-junction")
    store.clean_up(conn, home, local(9))
    assert not os.path.lexists(home / "output" / str(as_folder.id))
    assert not os.path.lexists(home / "output" / str(inside.id))
    assert (outside / "keep.txt").read_text() == "not cats-eye's"
    conn.close()


def test_a_folder_that_cannot_be_removed_is_logged_and_its_run_kept(home, monkeypatch):
    conn = db.connect(home)
    old = saved_run(home, ended=local(9) - timedelta(days=91))
    saved_run(home, ended=local(9) - timedelta(days=1))
    scheduler_with(home, clock=FakeClock(local(9)))  # its log is the one clean-up writes to

    def refused(path, *args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(store.shutil, "rmtree", refused)
    store.clean_up(conn, home, local(9))
    assert store.get_run(conn, old.id) is not None  # kept, so the folder is tried again
    assert (home / "output" / str(old.id) / "try-1.log").exists()
    assert f"the output of run {old.id} could not be removed" in log_of(home, "scheduler")
    monkeypatch.undo()
    store.clean_up(conn, home, local(9))
    assert store.get_run(conn, old.id) is None
    assert not (home / "output" / str(old.id)).exists()
    conn.close()


def test_the_clean_up_runs_once_per_local_day_and_again_the_next(home, monkeypatch):
    days: list[datetime] = []
    monkeypatch.setattr(store, "clean_up", lambda conn, home, now: days.append(now))
    clk = FakeClock(local(8))
    scheduler_ran_until(home, local(7, 59))
    s = scheduler_with(home, clock=clk, spawn=fake_spawn)
    s.tick()
    clk.advance(seconds=5)
    s.tick()
    clk.set(local(23, 59, 59))
    s.tick()
    assert days == [local(8)]
    scheduler_again(home, clock=clk, spawn=fake_spawn).tick()  # a restart: today's has run
    assert days == [local(8)]
    clk.set(local(0, day=WED))
    s.tick()
    clk.advance(seconds=5)
    s.tick()
    assert days == [local(8), local(0, day=WED)]


def history(home: Path) -> list[Run]:
    """Three runs of "build" that ended 12, 11 and 10 days before Tuesday 9:00, each with its
    output: young enough to keep, but 200 days later every one is past its time."""
    return [saved_run(home, ended=local(9) - timedelta(days=days)) for days in (12, 11, 10)]


def kept(home: Path, runs: list[Run]) -> bool:
    """Every one of the runs still has its row and its output."""
    conn = db.connect(home)
    try:
        return all(
            store.get_run(conn, run.id) is not None
            and (home / "output" / str(run.id) / "try-1.log").exists()
            for run in runs
        )
    finally:
        conn.close()


def counting_clean_ups(monkeypatch: pytest.MonkeyPatch) -> list[datetime]:
    """The moment of each clean-up, which still runs."""
    moments: list[datetime] = []
    real = store.clean_up

    def counted(conn: sqlite3.Connection, home: Path, now: datetime) -> None:
        moments.append(now)
        real(conn, home, now)

    monkeypatch.setattr(store, "clean_up", counted)
    return moments


def test_a_clock_set_200_days_ahead_deletes_nothing_and_set_right_again_loses_nothing(
    home, monkeypatch
):
    runs = history(home)
    cleaned = counting_clean_ups(monkeypatch)
    clk = FakeClock(local(9))
    scheduler_ran_until(home, local(8, 59))
    s = scheduler_with(home, clock=clk, spawn=fake_spawn)
    s.tick()  # Tuesday's clean-up: nothing is old enough
    wrong = local(9) + timedelta(days=200)
    clk.set(wrong)  # the clock is set wrong, before a time sync
    s.tick()
    clk.set(wrong + timedelta(hours=20))  # a new local day, its clean-up time
    s.tick()
    assert kept(home, runs) and cleaned == [local(9)]
    clk.set(local(10))  # set right again within the day
    s.tick()
    clk.set(local(0, 0, 5, day=WED))
    s.tick()
    clk.set(local(9, 59, 59, day=WED))
    s.tick()
    assert kept(home, runs) and cleaned == [local(9)]  # still waiting: a day after the jump back
    clk.set(local(10, day=WED))
    s.tick()
    assert cleaned == [local(9), local(10, day=WED)]  # it resumes
    assert kept(home, runs)  # 11 to 13 days old: nothing was lost


def test_a_clock_set_ahead_inside_a_tick_deletes_nothing(home, monkeypatch):
    runs = history(home)
    cleaned = counting_clean_ups(monkeypatch)
    clk = FakeClock(local(9))
    scheduler_ran_until(home, local(8, 59))

    def set_ahead(args, log) -> proc.Spawned:  # the clock is set 400 days ahead meanwhile
        clk.advance(hours=24 * 400)
        return proc.Spawned(1, True)

    s = scheduler_with(home, job("a", command="x", start=at("09:00")), clock=clk, spawn=set_ahead)
    s.tick()  # 9:00: Tuesday's clean-up, then a's runner is started
    clk.advance(seconds=1)
    s.tick()  # another local day by the wrong clock
    assert kept(home, runs) and cleaned == [local(9)]


def test_after_a_real_200_day_gap_the_old_runs_go_a_day_later(home, monkeypatch):
    runs = history(home)
    clk = FakeClock(local(9))
    s = scheduler_with(home, clock=clk, spawn=fake_spawn)
    s.tick()
    s.close()
    back = local(9) + timedelta(days=200)  # the PC was off; the clock is right
    clk.set(back)
    again = scheduler_again(home, clock=clk, spawn=fake_spawn)
    again.tick()
    clk.set(back + timedelta(hours=23, minutes=59, seconds=59))
    again.tick()
    assert kept(home, runs)
    clk.set(back + timedelta(hours=24))
    again.tick()
    conn = db.connect(home)
    assert [store.get_run(conn, run.id) is None for run in runs] == [True, True, False]
    conn.close()  # the newest keeps its row (its id is not given again); every output goes
    assert not any((home / "output" / str(run.id)).exists() for run in runs)


def test_a_start_with_history_but_no_earlier_moment_deletes_nothing_on_a_wrong_clock(home):
    runs = [saved_run(home, ended=local(9) - timedelta(days=1)) for _ in range(2)]
    wrong = local(9) + timedelta(days=200)  # no heartbeat, no stopped_at: the clock is unchecked
    clk = FakeClock(wrong)
    scheduler_again(home, clock=clk, spawn=fake_spawn).tick()
    assert kept(home, runs)
    conn = db.connect(home)
    assert store.get_setting(conn, "cleanup.not_before") == to_text(wrong + timedelta(days=1))
    conn.close()


def test_the_very_first_start_cleans_up_at_once(home, monkeypatch):
    cleaned = counting_clean_ups(monkeypatch)
    scheduler_again(home, clock=FakeClock(local(9)), spawn=fake_spawn).tick()  # nothing saved yet
    assert cleaned == [local(9)]
    conn = db.connect(home)
    assert store.get_setting(conn, "cleanup.not_before") is None
    conn.close()


def test_a_wait_that_cannot_be_saved_still_holds_in_the_scheduler(home, monkeypatch):
    runs = history(home)
    clk = FakeClock(local(9))
    scheduler_ran_until(home, local(8, 59))
    s = scheduler_with(home, clock=clk, spawn=fake_spawn)
    s.tick()  # Tuesday's clean-up: nothing is old enough
    real = store.set_setting

    def busy_for_the_wait(conn: sqlite3.Connection, key: str, value: str | None) -> None:
        if key == "cleanup.not_before":
            raise sqlite3.OperationalError("database is locked")
        real(conn, key, value)

    monkeypatch.setattr(store, "set_setting", busy_for_the_wait)
    wrong = local(9) + timedelta(days=200)
    clk.set(wrong)  # the clock is set wrong, and the wait cannot be written
    s.tick()
    clk.set(wrong + timedelta(hours=20))  # a new local day
    s.tick()
    assert kept(home, runs)


def test_a_wait_that_could_not_be_saved_is_saved_later_and_holds_after_a_restart(home, monkeypatch):
    runs = history(home)
    clk = FakeClock(local(9))
    scheduler_ran_until(home, local(8, 59))
    s = scheduler_with(home, clock=clk, spawn=fake_spawn)
    s.tick()  # Tuesday's clean-up: nothing is old enough
    real = store.set_setting
    busy = True

    def busy_for_the_wait(conn: sqlite3.Connection, key: str, value: str | None) -> None:
        if key == "cleanup.not_before" and busy:
            raise sqlite3.OperationalError("database is locked")
        real(conn, key, value)

    monkeypatch.setattr(store, "set_setting", busy_for_the_wait)
    wrong = local(9) + timedelta(days=200)
    clk.set(wrong)  # the clock is set wrong, and the wait cannot be written at this tick
    s.tick()
    busy = False
    clk.advance(seconds=5)
    s.tick()
    conn = db.connect(home)
    assert store.get_setting(conn, "cleanup.not_before") == to_text(wrong + timedelta(days=1))
    conn.close()
    s.close()  # the process ends, its heartbeat stays
    clk.set(wrong + timedelta(hours=20))  # a new local day, and the clock is still wrong
    scheduler_again(home, clock=clk, spawn=fake_spawn).tick()
    assert kept(home, runs)


def test_a_wait_far_ahead_of_the_clock_is_brought_back_to_a_day(home):
    clk = FakeClock(local(9))
    scheduler_ran_until(home, local(8, 59))  # so the start itself notes no jump
    s = scheduler_with(home, clock=clk, spawn=fake_spawn)
    conn = db.connect(home)
    far = to_text(local(9) + timedelta(days=3))  # set before the clock was moved back
    store.set_setting(conn, "cleanup.not_before", far)
    s.tick()
    assert store.get_setting(conn, "cleanup.not_before") == to_text(local(9, day=WED))
    conn.close()


def test_an_error_in_the_clean_up_does_not_stop_the_tick(home, monkeypatch):
    calls: list[int] = []

    def broken(conn, home, now):
        calls.append(1)
        raise RuntimeError("the clean-up broke")

    monkeypatch.setattr(store, "clean_up", broken)
    clk = FakeClock(local(8))
    scheduler_ran_until(home, local(7, 59))
    s = scheduler_with(home, job("a", command="x", start=at("08:00")), clock=clk, spawn=fake_spawn)
    s.tick()
    clk.advance(seconds=5)
    s.tick()
    conn = db.connect(home)
    assert store.heartbeat(conn, "scheduler") is not None
    assert store.recent_runs(conn, "a", 1)[0].state is RunState.RUNNING
    conn.close()
    assert calls == [1]  # tried once today, not at every tick
    log = log_of(home, "scheduler")
    assert "the clean-up broke" in log and "Traceback" in log


# ---------------------------------------------------------------- restart


def test_restart_stops_the_scheduler_and_says_what_happens_next(home):
    keeper_checked_in(home)  # a keep-alive that works, to start it again
    with a_scheduler(home) as running:
        code, out = run_cli(home, "restart")
        assert running.wait(timeout=10) == 0
    assert (code, out) == (0, RESTARTING)


REFUSED = (
    "Not done: the keep-alive is not checking in, so nothing would start the scheduler again. "
    "Run: python -m cats_eye doctor\n"
)


def no_keeper(home: Path) -> None:
    pass


def keeper_ten_minutes_ago(home: Path) -> None:
    keeper_checked_in(home, local(9) - timedelta(minutes=10))


def keeper_with_a_problem(home: Path) -> None:
    keeper_checked_in(home, local(9))
    conn = db.connect(home)
    store.set_setting(conn, "keepalive.problem", "the keep-alive has stopped checking in")
    conn.close()


@pytest.mark.parametrize("keep_alive", [no_keeper, keeper_ten_minutes_ago, keeper_with_a_problem])
def test_restart_refuses_when_nothing_would_start_the_scheduler_again(home, keep_alive):
    keep_alive(home)
    held = proc.Lock.acquire(paths.lock_file(home))  # a scheduler is running
    assert held is not None
    try:
        assert run_cli(home, "restart", clk=FakeClock(local(9))) == (1, REFUSED)
    finally:
        held.release()
    conn = db.connect(home)
    assert conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 0
    conn.close()


def test_a_keep_alive_seen_under_ten_minutes_ago_is_enough_for_restart(home):
    keeper_checked_in(home, local(9) - timedelta(minutes=9, seconds=59))
    code, out = run_cli(home, "restart", clk=FakeClock(local(9)))
    assert (code, out) == (1, "The scheduler is not running.\n")  # past the check: no scheduler


def test_restart_force_stops_the_scheduler_with_no_keep_alive(home):
    with a_scheduler(home) as running:
        code, out = run_cli(home, "restart", "--force")
        assert running.wait(timeout=10) == 0
    assert (code, out) == (
        0,
        "The scheduler is stopping. Nothing will start it again until you start it or fix the "
        "keep-alive.\n",
    )


def test_a_leftover_shutdown_does_not_stop_a_scheduler_that_starts_later(home):
    conn = db.connect(home)
    left = store.add_request(conn, Request("shutdown"), local(7))  # its command was ended mid-wait
    sleeps: list[float] = []
    assert scheduler.run(home, FakeClock(local(8)), sleep=sleeps.append, max_ticks=3) == 0
    assert sleeps == [1, 1]  # all three ticks
    assert store.request_result(conn, left) == ("cancelled", None)
    conn.close()


def test_after_restart_there_is_no_heartbeat_so_the_keeper_starts_the_scheduler_at_once(home):
    keeper_checked_in(home)
    with a_scheduler(home) as running:
        assert run_cli(home, "restart") == (0, RESTARTING)
        assert running.wait(timeout=10) == 0
    conn = db.connect(home)
    assert store.heartbeat(conn, "scheduler") is None
    conn.close()
    clk = FakeClock(SystemClock().now())
    dashboard_running(home, clk.now())
    spawn = started(home, clk)
    keeper.run(home, clk, spawn=spawn, sleep=advance(clk), send=lambda *a: None)
    assert len(spawn.calls) == 1
    conn = db.connect(home)
    assert store.get_setting(conn, "keeper.problem") is None
    conn.close()


def test_a_scheduler_ended_by_a_signal_keeps_its_heartbeat(home):
    def sleep(seconds: float) -> None:
        signal.raise_signal(signal.SIGTERM)

    assert scheduler.run(home, FakeClock(local(8)), sleep=sleep) == 0
    conn = db.connect(home)
    assert store.heartbeat(conn, "scheduler") is not None
    conn.close()


def test_after_a_restart_the_downtime_email_still_comes(home):
    clk = FakeClock(local(5))
    s = scheduler_with(
        home,
        job("build", name="Warehouse build", command="x", start=at("05:30"), if_missed_s=600),
        clock=clk,
        spawn=fake_spawn,
    )
    conn = db.connect(home)
    store.add_request(conn, Request("shutdown"), clk.now())
    s.tick()
    s.close()
    assert store.heartbeat(conn, "scheduler") is None
    clk.set(local(7))  # the keep-alive did not bring it back for two hours
    scheduler_again(home, clock=clk, spawn=fake_spawn).tick()
    assert alert_texts(home, "was_down") == [
        (
            "cats-eye was not running for 2h",
            "cats-eye was not running from Tue Dec 8, 5:00 AM to Tue Dec 8, 7:00 AM.\n"
            "Missed: Warehouse build (due 5:30 AM)\n",
        )
    ]
    assert store.get_setting(conn, "scheduler.stopped_at") is None  # used, so cleared
    conn.close()


def stopped_for_a_restart(home: Path, clk: FakeClock, *jobs: Job) -> None:
    """A scheduler for these jobs that accepts a shutdown request at its first tick and stops,
    as `restart` makes it."""
    s = scheduler_with(home, *jobs, clock=clk, spawn=fake_spawn)
    conn = db.connect(home)
    store.add_request(conn, Request("shutdown"), clk.now())
    conn.close()
    s.tick()
    assert s.shutdown_asked
    s.close()


def test_a_restart_the_keeper_brings_back_after_five_minutes_sends_nothing(home):
    clk = FakeClock(local(5))
    stopped_for_a_restart(home, clk, job("a", command="x", start=at("08:45")))
    clk.set(local(5, 5))  # the keep-alive's next pass, five minutes later
    dashboard_running(home, clk.now())  # it brings back the scheduler only

    def brings_it_back(args: list[str], log: Path) -> proc.Spawned:
        scheduler_again(home, clock=clk, spawn=fake_spawn).tick()  # the scheduler it starts
        return proc.Spawned(4242, True)

    keeper.run(home, clk, spawn=brings_it_back, sleep=advance(clk), send=lambda *a: None)
    conn = db.connect(home)
    assert store.get_setting(conn, "keeper.problem") is None
    assert alert_texts(home, "was_down") == []
    assert store.get_setting(conn, "scheduler.stopped_at") is None
    conn.close()


def test_a_restart_that_takes_sixteen_minutes_is_told(home):
    clk = FakeClock(local(5))
    stopped_for_a_restart(home, clk, job("a", command="x", start=at("08:45")))
    clk.set(local(5, 16))  # the keep-alive did not do its part
    scheduler_again(home, clock=clk, spawn=fake_spawn).tick()
    assert alert_texts(home, "was_down") == [
        (
            "cats-eye was not running for 16m",
            "cats-eye was not running from Tue Dec 8, 5:00 AM to Tue Dec 8, 5:16 AM.\n",
        )
    ]


def test_a_short_restart_that_missed_a_run_is_told(home):
    clk = FakeClock(local(5))
    stopped_for_a_restart(
        home, clk, job("a", name="Vendor load", command="x", start=at("05:01"), if_missed_s=60)
    )
    clk.set(local(5, 3))  # due at 5:01, and 2 minutes is past its catch-up time
    scheduler_again(home, clock=clk, spawn=fake_spawn).tick()
    assert alert_texts(home, "was_down") == [
        (
            "cats-eye was not running for 3m",
            "cats-eye was not running from Tue Dec 8, 5:00 AM to Tue Dec 8, 5:03 AM.\n"
            "Missed: Vendor load (due 5:01 AM)\n",
        )
    ]


def test_a_start_that_dies_right_after_its_first_saved_tick_hides_nothing_missed_later(home):
    clk = FakeClock(local(5))
    stopped_for_a_restart(
        home,
        clk,
        job("build", name="Warehouse build", command="x", start=at("07:00"), if_missed_s=3600),
    )
    clk.advance(minutes=1)
    dying = scheduler_again(home, clock=clk, spawn=fake_spawn)
    dying.tick()  # its first tick; then the process dies
    clk.set(local(9, 10))
    scheduler_again(home, clock=clk, spawn=fake_spawn).tick()
    assert alert_texts(home, "was_down") == [
        (
            "cats-eye was not running for 4h 9m",
            "cats-eye was not running from Tue Dec 8, 5:01 AM to Tue Dec 8, 9:10 AM.\n"
            "Missed: Warehouse build (due 7:00 AM)\n",
        )
    ]


def test_a_downtime_told_by_a_start_that_dies_is_not_told_again_by_the_next(home):
    clk = FakeClock(local(5))
    s = scheduler_with(
        home,
        job("build", name="Warehouse build", command="x", start=at("05:30"), if_missed_s=600),
        clock=clk,
        spawn=fake_spawn,
    )
    s.tick()
    s.close()  # killed: its heartbeat stays
    clk.set(local(9, 10))
    dying = scheduler_again(home, clock=clk, spawn=fake_spawn)
    dying.tick()  # it tells the downtime, then the process dies
    clk.advance(seconds=30)
    scheduler_again(home, clock=clk, spawn=fake_spawn).tick()
    assert [subject for subject, _ in alert_texts(home, "was_down")] == [
        "cats-eye was not running for 4h 10m"
    ]


def test_the_heartbeat_is_saved_before_any_mail_is_sent(home, monkeypatch):
    clk = FakeClock(local(5))
    s = scheduler_with(home, clock=clk, spawn=fake_spawn)
    seen: list[store.Heartbeat | None] = []

    def sending(self: object, conn: sqlite3.Connection, now: datetime, **kwargs: object) -> int:
        other = db.connect(home)  # what the keeper, `today` and `doctor` would read
        seen.append(store.heartbeat(other, "scheduler"))
        other.close()
        return 0

    monkeypatch.setattr(alerts.Outbox, "send_pending", sending)
    s.tick()
    assert s.wait_for_mail(10)
    assert seen and all(beat is not None and beat.beat_at == local(5) for beat in seen)


def test_the_scheduler_ends_after_the_tick_that_accepts_a_shutdown(home):
    clk = FakeClock(local(8))
    conn = db.connect(home)
    asked: list[int] = []
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:  # `restart` is run while the scheduler runs
        sleeps.append(seconds)
        if not asked:
            asked.append(store.add_request(conn, Request("shutdown"), clk.now()))

    assert scheduler.run(home, clk, sleep=sleep, max_ticks=10) == 0
    assert sleeps == [1]  # the tick after it was asked accepted it, and the loop ended
    assert store.request_result(conn, asked[0]) == ("done", None)
    assert store.heartbeat(conn, "scheduler") is None  # removed as it stopped for the restart
    assert store.get_setting(conn, "scheduler.stopped_at") == to_text(local(8))
    conn.close()
    again = proc.Lock.acquire(paths.lock_file(home))
    assert again is not None
    again.release()


def test_restart_with_no_scheduler_running_leaves_no_shutdown_behind(home):
    keeper_checked_in(home)
    assert run_cli(home, "restart") == (1, "The scheduler is not running.\n")
    conn = db.connect(home)
    assert [(r["kind"], r["state"]) for r in conn.execute("SELECT kind, state FROM requests")] == [
        ("shutdown", "cancelled")
    ]
    assert store.pending_requests(conn) == []
    conn.close()
    sleeps: list[float] = []  # the next scheduler is not stopped by it
    assert scheduler.run(home, FakeClock(local(8)), sleep=sleeps.append, max_ticks=3) == 0
    assert sleeps == [1, 1]


STILL_RUNNING = (
    "Not done: the scheduler (process 4242) accepted the restart but is still running. It may be "
    "an older version of cats-eye that cannot restart itself. End that process, or restart the "
    "PC; the keep-alive then starts the current version.\n"
)


@contextmanager
def standing_in(home: Path, after: Callable[[sqlite3.Connection, int], None]) -> Iterator[None]:
    """A running scheduler, stood in for by a thread while the test runs a command: the lock is
    held for it and it beat as process 4242 at 9:00. Every 20 ms it accepts any shutdown request,
    as a scheduler does; once it has, `after(conn, step)` (step 1, 2, ...) does at each pass what
    that scheduler does next."""
    held = proc.Lock.acquire(paths.lock_file(home))
    assert held is not None
    conn = db.connect(home)
    store.beat(conn, "scheduler", 4242, local(9), started_at=local(9))
    conn.close()
    finished = threading.Event()

    def answering() -> None:
        conn = db.connect(home)
        try:
            step = 0
            while not finished.wait(0.02):
                if step:
                    step += 1
                    after(conn, step)
                    continue
                for request_id, req in store.pending_requests(conn):
                    if req.kind == "shutdown":
                        store.finish_request(conn, request_id, None, local(9))
                        step = 1
                        after(conn, step)
        finally:
            conn.close()

    thread = threading.Thread(target=answering)
    thread.start()
    try:
        yield
    finally:
        finished.set()
        thread.join()
        held.release()


def keeps_beating(conn: sqlite3.Connection, step: int) -> None:
    """An older version, which accepts a shutdown request but has no way to stop: it ticks on."""
    store.beat(
        conn,
        "scheduler",
        4242,
        local(9) + timedelta(seconds=step),
        started_at=local(9),
    )


def neither_stops_nor_beats(conn: sqlite3.Connection, step: int) -> None:
    pass


def stops(conn: sqlite3.Connection, step: int) -> None:
    """As `Scheduler.close` does after the tick that accepted."""
    if step == 1:
        with db.transaction(conn):
            store.clear_heartbeat(conn, "scheduler")
            store.set_setting(conn, "scheduler.stopped_at", to_text(local(9)))


def stops_and_the_keep_alive_starts_another_at_once(conn: sqlite3.Connection, step: int) -> None:
    stops(conn, step)
    store.beat(
        conn,
        "scheduler",
        5555,
        local(9) + timedelta(seconds=step),
        started_at=local(9),
    )


@pytest.mark.parametrize("after", [keeps_beating, neither_stops_nor_beats])
def test_restart_names_a_scheduler_that_accepts_but_does_not_stop(home, monkeypatch, after):
    monkeypatch.setattr(cli, "STOP_WAIT_S", 1.0)
    keeper_checked_in(home, local(9))
    with standing_in(home, after):
        assert run_cli(home, "restart", clk=FakeClock(local(9))) == (1, STILL_RUNNING)


def test_restart_force_names_a_scheduler_that_accepts_but_does_not_stop(home):
    with standing_in(home, keeps_beating):
        assert run_cli(home, "restart", "--force", clk=FakeClock(local(9))) == (
            1,
            "Not done: the scheduler (process 4242) accepted the restart but is still running. "
            "It may be an older version of cats-eye that cannot restart itself. End that "
            "process, or restart the PC; nothing will start the scheduler again until you start "
            "it or fix the keep-alive.\n",
        )


@pytest.mark.parametrize("after", [stops, stops_and_the_keep_alive_starts_another_at_once])
def test_restart_sees_the_scheduler_stop_even_when_another_starts_at_once(home, after):
    keeper_checked_in(home, local(9))
    with standing_in(home, after):
        assert run_cli(home, "restart", clk=FakeClock(local(9))) == (0, RESTARTING)


WAITING = "Waiting for the scheduler to stop...\n"


class PacedScheduler:
    """A running scheduler that takes its time, and the `time` the command waits with: each of
    the command's sleeps moves a pretend clock on, nothing really waits. The lock is held for
    it and it beat as process 4242 at 9:00. At the first sleep after a shutdown request is made it
    accepts it; `then_s` seconds later it does `then` once: "stops" (as `Scheduler.close` does),
    "beats" (an older version ticking on), or "nothing"."""

    def __init__(self, home: Path, then: str, then_s: float) -> None:
        self.conn = db.connect(home)
        store.beat(self.conn, "scheduler", 4242, local(9), started_at=local(9))
        self.lock = proc.Lock.acquire(paths.lock_file(home))
        assert self.lock is not None
        self.then, self.then_s = then, then_s
        self.seconds = 0.0
        self.accepted_at: float | None = None

    def monotonic(self) -> float:
        return self.seconds

    def sleep(self, seconds: float) -> None:
        self.seconds += seconds
        if self.accepted_at is None:
            for request_id, req in store.pending_requests(self.conn):
                if req.kind == "shutdown":
                    store.finish_request(self.conn, request_id, None, local(9))
                    self.accepted_at = self.seconds
        if self.accepted_at is not None and self.seconds - self.accepted_at >= self.then_s:
            if self.then == "stops":
                with db.transaction(self.conn):
                    store.clear_heartbeat(self.conn, "scheduler")
                    store.set_setting(self.conn, "scheduler.stopped_at", to_text(local(9)))
            elif self.then == "beats":
                store.beat(self.conn, "scheduler", 4242, local(9, 0, 5), started_at=local(9))
            self.then = "nothing"

    def close(self) -> None:
        assert self.lock is not None
        self.lock.release()
        self.conn.close()


def restart_with(
    home: Path, monkeypatch: pytest.MonkeyPatch, paced: PacedScheduler
) -> tuple[int, str]:
    """`restart`, waiting on the pretend clock of `paced`."""
    monkeypatch.setattr(cli, "time", paced)
    monkeypatch.setattr(ask, "time", paced)  # the request is sent with `ask.send`
    try:
        return run_cli(home, "restart", clk=FakeClock(local(9)))
    finally:
        paced.close()


@pytest.mark.parametrize(
    "then, then_s, said",
    [
        ("stops", 5, (0, WAITING + RESTARTING)),
        ("beats", 5, (1, WAITING + STILL_RUNNING)),
        ("nothing", 0, (1, WAITING + STILL_RUNNING)),  # the 60-second bound runs out
    ],
)
def test_restart_says_once_that_it_waits_for_a_scheduler_slow_to_answer(
    home, monkeypatch, then, then_s, said
):
    keeper_checked_in(home, local(9))
    paced = PacedScheduler(home, then, then_s)
    assert restart_with(home, monkeypatch, paced) == said
    assert paced.seconds > 3  # it did wait, on the pretend clock


def test_restart_says_nothing_of_waiting_for_a_scheduler_that_stops_at_once(home, monkeypatch):
    keeper_checked_in(home, local(9))
    paced = PacedScheduler(home, "stops", 0)
    assert restart_with(home, monkeypatch, paced) == (0, RESTARTING)


def test_a_restart_answered_by_another_command_with_no_scheduler_running_is_refused(home):
    # Two commands at once, no scheduler: `restart` adds its request while another command
    # holds the lock to carry out its own, and that command answers every pending request.
    keeper_checked_in(home, local(9))
    held = proc.Lock.acquire(paths.lock_file(home))
    assert held is not None

    def other_command() -> None:
        conn = db.connect(home)
        try:
            wait_until(lambda: store.pending_requests(conn))
            scheduler.handle_requests(conn, local(9), LA, live=False)
        finally:
            conn.close()
            held.release()

    thread = threading.Thread(target=other_command)
    thread.start()
    try:
        said = run_cli(home, "restart", clk=FakeClock(local(9)))
    finally:
        thread.join()
    assert said == (1, "Not done: the scheduler is not running.\n")


def test_restart_that_no_scheduler_answers_is_cancelled(home, monkeypatch):
    monkeypatch.setattr(ask, "ANSWER_WAIT_S", 0.3)
    keeper_checked_in(home)
    held = proc.Lock.acquire(paths.lock_file(home))
    assert held is not None
    try:
        assert run_cli(home, "restart") == (1, "Not done: the scheduler did not answer.\n")
    finally:
        held.release()
    conn = db.connect(home)
    assert [r["state"] for r in conn.execute("SELECT state FROM requests")] == ["cancelled"]
    assert store.pending_requests(conn) == []  # a scheduler that comes back does not obey it
    conn.close()
