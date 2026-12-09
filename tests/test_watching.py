"""cats-eye watching itself: the email after it was down, the watch on the keep-alive, the
keeper's own email, the daily clean-up of old runs and old output, and `restart`."""

import logging
import os
import signal
import sqlite3
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from cats_eye import (
    alerts,
    cli,
    db,
    keeper,
    mail,
    paths,
    proc,
    rules,
    scheduler,
    secrets,
    store,
    today,
)
from cats_eye.clock import FakeClock, SystemClock, to_text
from cats_eye.model import Job, Request, Run, RunState, State
from tests.builders import LA, WED, at, every, job, local
from tests.cli_helpers import a_scheduler, run_cli
from tests.conftest import FakeKeyring
from tests.helpers import fake_spawn, load, scheduler_again, scheduler_with
from tests.test_keeper import started

RESTARTING = "The scheduler is stopping. The keep-alive starts it again within 5 minutes.\n"


def alert_texts(home: Path, kind: str) -> list[tuple[str, str]]:
    """The subject and body of each alert of that kind, oldest first."""
    conn = db.connect(home)
    try:
        rows = conn.execute("SELECT subject, body FROM alerts WHERE kind = ? ORDER BY id", (kind,))
        return [(row["subject"], row["body"]) for row in rows]
    finally:
        conn.close()


def alert_kinds(home: Path) -> list[str]:
    conn = db.connect(home)
    try:
        return [row["kind"] for row in conn.execute("SELECT kind FROM alerts ORDER BY id")]
    finally:
        conn.close()


def saved_run(
    home: Path,
    *,
    ended: datetime | None,
    state: RunState = RunState.SUCCEEDED,
    output: bool = True,
) -> Run:
    """A run of "build" saved to the database with one try, started five minutes before it ended
    (or before 9:00 when it has not ended), and its output folder with try-1.log in it."""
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
        followers_done=ended is not None,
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
        "Started late: Dashboard refresh (due 8:45 AM)\n"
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
    clk.advance(minutes=10)
    again.tick()  # only the first tick after a start looks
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
            "Started late: Vendor load (due 5:01 AM)\n",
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
        "Started late: Weekly publish (due 8:30 AM), Dashboard refresh (due 8:45 AM)\n"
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
        due - timedelta(hours=1), local(9, 10, day=WED), [(build, missed)], [], LA
    )
    assert subject == "cats-eye was not running for 11h 10m"
    assert body == (
        "cats-eye was not running from Tue Dec 8, 10:00 PM to Wed Dec 9, 9:10 AM.\n"
        "Missed: Warehouse build (due Tue Dec 8, 11:00 PM)\n"
    )


# ---------------------------------------------------------------- the keep-alive is watched


def test_a_quiet_keep_alive_is_told_once_and_clears_when_it_returns(home):
    clk = FakeClock(local(8))
    s = scheduler_with(home, clock=clk)
    conn = db.connect(home)
    store.beat(conn, "keeper", 9, local(8))
    s.tick()
    clk.set(local(8, 19, 59))
    s.tick()
    assert alert_texts(home, "keepalive") == []
    clk.set(local(8, 20))
    s.tick()
    clk.set(local(9))
    s.tick()
    assert [t[0] for t in alert_texts(home, "keepalive")] == [
        "cats-eye: the keep-alive has stopped checking in"
    ]
    assert store.get_setting(conn, "keepalive.problem") is not None
    store.beat(conn, "keeper", 9, local(9, 1))
    clk.set(local(9, 1))
    s.tick()
    assert store.get_setting(conn, "keepalive.problem") is None
    conn.close()


def test_the_keep_alive_alert_says_when_it_last_checked_in(home):
    clk = FakeClock(local(8, 30))
    s = scheduler_with(home, clock=clk)
    conn = db.connect(home)
    store.beat(conn, "keeper", 9, local(8, 5))
    conn.close()
    s.tick()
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
    store.beat(conn, "scheduler", 1, local(9))
    assert "The keep-alive has stopped checking in." not in today.header(conn, local(9), LA)
    store.set_setting(conn, "keeper.problem", "the scheduler did not start")
    store.set_setting(conn, "keepalive.problem", "the keep-alive has stopped checking in")
    assert today.header(conn, local(9), LA)[1:] == [
        "The keep-alive reported a problem: the scheduler did not start.",
        "The keep-alive has stopped checking in.",
    ]
    conn.close()


# ---------------------------------------------------------------- the keeper's own email


def test_the_keeper_emails_by_itself_once_when_it_cannot_start_the_scheduler(home, mail_set_up):
    clk = FakeClock(local(8))
    sent = []
    for _ in range(2):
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
    sent: list[tuple[str, str]] = []

    def send(conn, subject, body):
        sent.append((subject, body))

    keeper.run(
        home, clk, spawn=started(home, clk, beats=False), sleep=advance(clk), send=send, tz=LA
    )
    store.beat(db.connect(home), "scheduler", 1, clk.now())
    keeper.run(home, clk, spawn=started(home, clk), send=send)  # healthy: told again next time

    def unreadable():
        raise LookupError("no zone")

    monkeypatch.setattr(keeper, "local_zone", unreadable)
    clk.advance(minutes=5)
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
    keeper.run(
        home, clk, spawn=started(home, clk, beats=False), sleep=advance(clk), send=lambda *a: None
    )
    assert store.get_setting(conn, "keeper.problem") == "the scheduler did not start"
    assert store.get_setting(conn, "keeper.alerted") is not None
    store.beat(conn, "scheduler", 1, clk.now())
    keeper.run(home, clk, spawn=started(home, clk), send=lambda *a: None)
    assert store.get_setting(conn, "keeper.problem") is None
    assert store.get_setting(conn, "keeper.alerted") is None
    conn.close()


def test_the_keepers_email_failing_does_not_raise_and_is_not_retried(home):
    clk = FakeClock(local(8))
    tried: list[str] = []

    def failing(conn, subject, body):
        tried.append(subject)
        raise mail.SendFailed("could not connect to the mail server (OSError)")

    for _ in range(2):
        code = keeper.run(
            home, clk, spawn=started(home, clk, beats=False), sleep=advance(clk), send=failing
        )
        assert code == 0
    assert tried == ["cats-eye: the scheduler did not start"]
    log = log_of(home, "keeper")
    assert log.count("could not connect to the mail server (OSError)") == 1
    assert "Traceback" not in log


def test_an_unexpected_mail_error_does_not_stop_the_keeper_and_its_text_is_not_logged(home):
    clk = FakeClock(local(8))

    def broken(conn, subject, body):
        raise RuntimeError("smtp said: password=hunter2")

    code = keeper.run(
        home, clk, spawn=started(home, clk, beats=False), sleep=advance(clk), send=broken
    )
    assert code == 0
    log = log_of(home, "keeper")
    assert "RuntimeError" in log and "hunter2" not in log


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
    assert alert_kinds(home) == ["scheduler_error"]
    clk.set(local(8, 59, 59))
    s.tick()
    s.tick()
    assert alert_kinds(home) == ["scheduler_error"]
    clk.set(local(9))
    s.tick()
    s.tick()
    assert alert_kinds(home) == ["scheduler_error", "scheduler_error"]
    conn.close()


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


def test_an_error_in_the_clean_up_does_not_stop_the_tick(home, monkeypatch):
    calls: list[int] = []

    def broken(conn, home, now):
        calls.append(1)
        raise RuntimeError("the clean-up broke")

    monkeypatch.setattr(store, "clean_up", broken)
    clk = FakeClock(local(8))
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
    with a_scheduler(home) as running:
        code, out = run_cli(home, "restart")
        assert running.wait(timeout=10) == 0
    assert (code, out) == (0, RESTARTING)


def test_after_restart_there_is_no_heartbeat_so_the_keeper_starts_the_scheduler_at_once(home):
    with a_scheduler(home) as running:
        assert run_cli(home, "restart") == (0, RESTARTING)
        assert running.wait(timeout=10) == 0
    conn = db.connect(home)
    assert store.heartbeat(conn, "scheduler") is None
    conn.close()
    clk = FakeClock(SystemClock().now())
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


def test_the_scheduler_ends_after_the_tick_that_accepts_a_shutdown(home):
    clk = FakeClock(local(8))
    conn = db.connect(home)
    asked = store.add_request(conn, Request("shutdown"), clk.now())
    sleeps: list[float] = []
    assert scheduler.run(home, clk, sleep=sleeps.append, max_ticks=10) == 0
    assert sleeps == []  # one tick, then it ended
    assert store.request_result(conn, asked) == ("done", None)
    assert store.heartbeat(conn, "scheduler") is None  # removed as it stopped for the restart
    assert store.get_setting(conn, "scheduler.stopped_at") == to_text(local(8))
    conn.close()
    again = proc.Lock.acquire(paths.lock_file(home))
    assert again is not None
    again.release()


def test_restart_with_no_scheduler_running_leaves_no_shutdown_behind(home):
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


def test_restart_that_no_scheduler_answers_is_cancelled(home, monkeypatch):
    monkeypatch.setattr(cli, "ANSWER_WAIT_S", 0.3)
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
