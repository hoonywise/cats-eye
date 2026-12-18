from dataclasses import replace
from datetime import date, timedelta

import pytest

from cats_eye import alerts, db, forecast, store, stored_secrets, today
from cats_eye.clock import FakeClock, to_text
from cats_eye.model import Check, Run, RunState, State, Try
from tests.builders import LA, TUE, WED, World, at, every, job, local
from tests.cli_helpers import (
    ended_elsewhere,
    morning_in_the_database,
    run_cli,
    save_try,
    saved,
)
from tests.test_forecast import USUAL, morning

MON = date(2026, 12, 7)


def test_todays_rows(home):  # the morning from the forecast tests, saved to the database
    conn = morning_in_the_database(home)
    assert today.rows(conn, local(9, 30), LA) == [
        today.Row("5:30 AM to 6:12 AM", "Build", "succeeded (42m)"),
        today.Row("6:00 AM to 6:01 AM", "Download", "not yet (1m)"),
        today.Row("8:45 AM", "Refresh", "running, ends about 10:02 AM"),
        today.Row("10:02 AM", "Publish", "planned, waits its turn, ends about 10:04 AM"),
        today.Row("10:04 AM", "Report", "planned, no estimate yet"),
        today.Row("12:00 PM", "Download", "planned, ends about 12:01 PM"),
        today.Row("6:00 PM", "Download", "planned, ends about 6:01 PM"),
        today.Row("", "Load", "after Download"),
    ]


def test_shown_is_the_rows_with_their_runs_and_items(home):
    conn = morning_in_the_database(home)
    shown = today.shown(conn, local(9, 30), LA)
    assert [entry.row for entry in shown.entries] == today.rows(conn, local(9, 30), LA)
    assert not shown.plan_failed
    (refresh,) = [entry for entry in shown.entries if entry.job_key == "refresh"]
    assert refresh.run is not None and refresh.run.state is RunState.RUNNING
    assert refresh.item is not None and refresh.item.run_id == refresh.run.id
    assert (refresh.job, refresh.moment) == ("Refresh", local(8, 45))
    (report,) = [entry for entry in shown.entries if entry.job_key == "report"]
    assert report.run is None and report.item is not None
    (build,) = [entry for entry in shown.entries if entry.job_key == "build"]
    assert build.run is not None and build.item is None  # it had ended: no plan item
    (load,) = [entry for entry in shown.entries if entry.job_key == "load"]
    assert load.moment is None


def test_today_says_when_the_plan_could_not_be_made(home, monkeypatch):
    conn = morning_in_the_database(home)
    monkeypatch.setattr(forecast, "_MAX_STEPS", 1)
    shown = today.shown(conn, local(9, 30), LA)
    assert shown.plan_failed
    assert [(entry.job, entry.row.what, entry.item) for entry in shown.entries] == [
        ("Build", "succeeded (42m)", None),
        ("Download", "not yet (1m)", None),
    ]
    code, out = run_cli(home, "today", clk=FakeClock(local(9, 30)))
    assert code == 0
    assert out.splitlines()[:4] == [
        "Tuesday, December 8. 1 running, 1 waiting.",
        "The scheduler is not running.",
        today.PLAN_FAILED,
        "",
    ]


def test_only_a_plan_too_long_is_said_any_other_error_goes_on_up(home, monkeypatch):
    conn = morning_in_the_database(home)

    def broken(*args, **kwargs):
        raise NotImplementedError  # a RuntimeError, but not the forecast's own

    monkeypatch.setattr(forecast, "plan", broken)
    with pytest.raises(NotImplementedError):
        today.shown(conn, local(9, 30), LA)


def test_shown_reads_the_database_at_one_moment(home, monkeypatch):
    conn = morning_in_the_database(home)
    real = store.load_state
    calls = []

    def refresh_ends_first(*args, **kwargs):
        if not calls:  # its runner ends Refresh after the day's runs were read
            ended_elsewhere(home, "refresh", local(9, 30))
        calls.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(store, "load_state", refresh_ends_first)
    shown = today.shown(conn, local(9, 30), LA)
    assert calls and not conn.in_transaction
    assert [entry.row for entry in shown.entries if entry.job_key == "refresh"] == [
        today.Row("8:45 AM", "Refresh", "running, ends about 10:02 AM")
    ]


def test_shown_inside_a_transaction_leaves_it_to_its_owner(home):
    conn = morning_in_the_database(home)
    with db.transaction(conn):
        assert today.shown(conn, local(9, 30), LA).entries
        assert conn.in_transaction
    assert not conn.in_transaction


def test_an_earlier_day_is_its_runs_and_no_plan(home):
    w = World(job("build", start=at("07:00")), job("late", start=at("23:30")), start=local(6))
    w.to(local(7, 20))
    w.finish("build")
    w.to(local(23, 45))  # "late" is still running after midnight
    conn = saved(home, w, {"build": 600, "late": 600})
    shown = today.shown(conn, local(0, 15, day=WED), LA, TUE)
    assert not shown.plan_failed
    assert [(e.row, e.item, e.run is not None) for e in shown.entries] == [
        (today.Row("7:00 AM to 7:20 AM", "Build", "succeeded (20m)"), None, True),
        (today.Row("11:30 PM", "Late", "running"), None, True),
    ]


def test_shown_plans_from_a_given_state(home):
    conn = saved(home, World(job("build", start=at("08:00")), start=local(7)), {"build": 600})
    loaded = store.load_state(conn, local(7))
    moved = replace(loaded, jobs={"build": replace(loaded.jobs["build"], start=at("10:00"))})
    shown = today.shown(conn, local(7), LA, state=moved)
    assert [entry.row for entry in shown.entries] == [
        today.Row("10:00 AM", "Build", "planned, ends about 10:10 AM")
    ]
    assert store.jobs(conn)["build"].start == at("08:00")  # the database is unchanged
    assert today.rows(conn, local(7), LA) == [
        today.Row("8:00 AM", "Build", "planned, ends about 8:10 AM")
    ]


def test_a_run_being_stopped_says_so(home):
    w = morning()
    assert w.request("stop", "refresh") is None
    conn = saved(home, w, dict(USUAL))
    rows = today.rows(conn, local(9, 30), LA)
    assert [row for row in rows if row.job == "Refresh"] == [
        today.Row("8:45 AM", "Refresh", "running, being stopped")
    ]


def test_the_header_says_what_needs_attention(home):
    conn = morning_in_the_database(home)
    alerts.record(conn, "failed", 1, "refresh", "s", "b", local(9))
    alerts.send_pending(conn, local(9))
    lines = today.header(conn, local(9, 30), LA)
    assert lines[0] == "Tuesday, December 8. 1 running, 1 waiting."
    assert "The scheduler is not running." in lines
    assert "1 alert has not been sent: mail is not set up." in lines


def test_a_refused_address_is_a_notice_with_its_time(home):
    conn = morning_in_the_database(home)
    store.set_setting(conn, "mail.refused", "b@example.com (code 550)")
    store.set_setting(conn, "mail.refused_at", to_text(local(8, 40)))
    assert (
        "The mail server refused alerts to b@example.com (code 550) at 8:40 AM. "
        "Check the address: python -m cats_eye mail set"
    ) in today.header(conn, local(9, 30), LA)
    store.set_setting(conn, "mail.refused", None)
    assert not any("refused" in line for line in today.header(conn, local(9, 30), LA))


def test_a_refused_address_from_an_earlier_day_says_its_day(home):
    conn = morning_in_the_database(home)
    store.set_setting(conn, "mail.refused", "b@example.com (code 550)")
    store.set_setting(conn, "mail.refused_at", to_text(local(15, 5, day=MON)))
    assert (
        "The mail server refused alerts to b@example.com (code 550) at Mon Dec 7, 3:05 PM. "
        "Check the address: python -m cats_eye mail set"
    ) in today.header(conn, local(9, 30), LA)


def test_several_unsent_alerts_are_counted(home):
    conn = morning_in_the_database(home)
    for run_id in (1, 2):
        alerts.record(conn, "failed", run_id, "refresh", "s", "b", local(9))
    alerts.send_pending(conn, local(9))
    assert "2 alerts have not been sent: mail is not set up." in today.header(
        conn, local(9, 30), LA
    )


def test_a_scheduler_that_beat_a_moment_ago_is_running(home):
    conn = morning_in_the_database(home)
    store.beat(conn, "scheduler", 1, local(9, 29, 1), started_at=local(9, 29, 1))
    assert "The scheduler is not running." not in today.header(conn, local(9, 30), LA)
    store.beat(conn, "scheduler", 1, local(9, 29), started_at=local(9, 29))  # 60 seconds old
    assert "The scheduler is not running." in today.header(conn, local(9, 30), LA)


def test_a_scheduler_heartbeat_ahead_of_the_clock_is_running_only_when_a_moment_ahead(home):
    conn = morning_in_the_database(home)  # the clock was set back after these beats
    store.beat(conn, "scheduler", 1, local(9, 30, 5), started_at=local(9, 30, 5))
    assert "The scheduler is not running." not in today.header(conn, local(9, 30), LA)
    store.beat(conn, "scheduler", 1, local(10, 30), started_at=local(10, 30))
    assert "The scheduler is not running." in today.header(conn, local(9, 30), LA)


def test_the_header_names_the_problems_the_parts_reported(home):
    conn = morning_in_the_database(home)
    store.beat(conn, "scheduler", 1, local(9, 30), started_at=local(9, 30))
    store.set_setting(conn, "scheduler.problem", "the scheduler could not work out what to start")
    store.set_setting(conn, "keeper.problem", "the scheduler did not start")
    assert today.header(conn, local(9, 30), LA) == [
        "Tuesday, December 8. 1 running, 1 waiting.",
        "The scheduler reported a problem: the scheduler could not work out what to start.",
        "The keep-alive reported a problem: the scheduler did not start.",
    ]


def test_a_skipped_run_shows_its_due_time_and_why(home):
    w = World(job("build", start=at("08:00")), start=local(7))
    assert w.request("skip", "build") is None
    conn = saved(home, w)
    assert today.rows(conn, local(7), LA) == [
        today.Row("8:00 AM", "Build", "skipped: skipped by the owner")
    ]


def test_a_first_day_shows_its_later_run_as_planned(home):
    w = World(job("a", start=at("07:00", "12:00")), start=local(6))
    conn = saved(home, w)  # no estimate and no runs yet
    assert today.rows(conn, local(6), LA) == [
        today.Row("7:00 AM", "A", "planned, no estimate yet"),
        today.Row("12:00 PM", "A", "planned, no estimate yet"),
    ]


def test_a_run_waiting_for_its_check_shows_its_due_time(home):
    w = World(job("a", start=at("08:45"), waits_for=Check("ready")), start=local(7))
    w.to(local(8, 45))
    conn = saved(home, w, {"a": 600})
    assert today.rows(conn, local(8, 46), LA) == [today.Row("8:45 AM", "A", "waiting for a check")]
    assert today.header(conn, local(8, 46), LA)[0] == "Tuesday, December 8. 0 running, 1 waiting."


def test_a_run_on_its_second_try_is_judged_from_that_try(home):
    a = replace(job("a", start=at("08:00"), usual_length_s=600), on_since=local(7))
    run = Run(
        -1,
        "a",
        "schedule",
        local(8),
        RunState.RUNNING,
        local(8),
        slot=local(8),
        started_at=local(8),
        tries_used=2,
        beat_at=local(8, 25),
    )
    conn = db.connect(home)
    with db.transaction(conn):
        ids = store.save_state(
            conn,
            State({}, (), (), local(7), local(7)),
            State({"a": a}, (run,), (), local(8), local(8)),
            local(8),
        )
    first = store.add_try(conn, ids[-1], 1, local(8), "output/1/try-1.log")
    store.end_try(conn, first, local(8, 15), 3, "failed")
    save_try(conn, replace(run, started_at=local(8, 20)), ids[-1], number=2)
    # Judged from 8:00 it has run 25 minutes of a 10-minute job; from 8:20 it ends at 8:30.
    assert today.rows(conn, local(8, 25), LA) == [
        today.Row("8:00 AM", "A", "running, ends about 8:30 AM")
    ]


def _try(number, result, exit_code):
    return Try(number, 1, number, local(9), local(9, 1), exit_code, result, "o")


def test_exit_words():
    assert today.exit_words([_try(1, "succeeded", 0)]) == ""
    assert today.exit_words([_try(1, "failed", 3)]) == "exit code 3"
    assert today.exit_words([_try(1, "failed", 3), _try(2, "failed", 3)]) == "exit code 3"
    assert today.exit_words([_try(1, "failed", 3), _try(2, "failed", 1)]) == "exit codes 3, 1"
    assert today.exit_words([_try(1, "failed", None)]) == "no exit code"
    assert today.exit_words([_try(1, "timed_out", None)]) == ""


def test_exit_words_when_some_tries_have_no_exit_code():
    # Each failed try is named, in order.
    no_code_then_1 = [_try(1, "failed", None), _try(2, "failed", 1)]
    assert today.exit_words(no_code_then_1) == "no exit code, then exit code 1"
    mixed = [_try(1, "failed", 3), _try(2, "succeeded", 0), _try(3, "failed", None)]
    assert today.exit_words(mixed) == "exit code 3, then no exit code"
    three = [_try(1, "failed", None), _try(2, "failed", 1), _try(3, "failed", 1)]
    assert today.exit_words(three) == "no exit code, then exit code 1, then exit code 1"
    assert today.exit_words([_try(1, "failed", None), _try(2, "failed", None)]) == "no exit code"


def test_exit_note_says_whose_exit_code_it_is():
    def note(state, *tries):
        return today.exit_note(Run(1, "a", "schedule", local(9), state, local(9)), tries)

    failed, good = _try(1, "failed", 3), _try(2, "succeeded", 0)
    assert note(RunState.FAILED, failed) == "exit code 3"
    assert note(RunState.SUCCEEDED, failed, good) == "an earlier try failed: exit code 3"
    assert note(RunState.RUNNING, failed) == "an earlier try failed: exit code 3"
    assert note(RunState.SUCCEEDED, _try(1, "succeeded", 0)) == ""
    assert note(RunState.FAILED) == ""


def test_try_exit_words_give_each_try_its_own_code():
    assert today.try_exit_words(_try(1, "succeeded", 0)) == "exit code 0"
    assert today.try_exit_words(_try(1, "not_yet", 75)) == "exit code 75"
    assert today.try_exit_words(_try(1, "failed", 3)) == "exit code 3"
    assert today.try_exit_words(_try(1, "failed", None)) == "no exit code"
    assert today.try_exit_words(_try(1, None, None)) == ""  # still running
    assert today.try_exit_words(_try(1, "timed_out", None)) == ""
    assert today.try_exit_words(_try(1, "stopped", None)) == ""


def test_a_try_cats_eye_ended_shows_no_code_even_when_its_row_holds_one():
    assert today.try_exit_words(_try(1, "timed_out", 1)) == ""
    assert today.try_exit_words(_try(1, "stopped", -15)) == ""


def test_shares_words():
    plain, sharing = job("a"), job("b", shares=("bi-token", "disk"))
    assert today.shares_words(plain, {}) == ""
    assert today.shares_words(sharing, {"bi-token": "BI token", "disk": None}) == (
        "shares BI token, disk"
    )


def test_the_last_run_is_the_one_that_ended_last_not_the_one_due_last(home):
    # A run due at 8:00 ran long and ended at 9:30; a later one, due at 9:00, was skipped at 9:00.
    conn = db.connect(home)
    with db.transaction(conn):
        for due, state, ended in (
            (local(8), "succeeded", local(9, 30)),
            (local(9), "skipped", local(9)),
        ):
            conn.execute(
                "INSERT INTO runs (job_key, origin, due_at, state, created_at, ended_at)"
                " VALUES ('build', 'schedule', ?, ?, ?, ?)",
                (to_text(due), state, to_text(local(7)), to_text(ended)),
            )
    assert today.last_words(conn, "build", LA) == "succeeded Tue Dec 8, 9:30 AM"


def refresh_with_a_secret(home):
    """Report refresh names report-token as REPORT_TOKEN; the secret keeps a copy, and a file."""
    w = World(
        job("report", name="Report refresh", secrets={"REPORT_TOKEN": "report-token"}),
        start=local(7),
    )
    conn = saved(home, w)
    store.put_stored_secret(
        conn,
        stored_secrets.Secret("report-token", True, r"C:\work\reports\.env", "REPORT_TOKEN"),
    )
    return conn


def record(conn, source, reason, when):
    one = stored_secrets.Given("REPORT_TOKEN", "report-token", source, reason, "line")
    store.record_secret_uses(conn, "report", [one], when, None)


def test_a_secret_that_fell_back_is_a_notice(home):
    conn = refresh_with_a_secret(home)
    record(conn, stored_secrets.FILE, "it has no kept copy here", local(8, 45))
    assert today.header(conn, local(9), LA)[-1] == (
        "Report refresh did not get the kept copy of report-token when it last started "
        "(Tue Dec 8, 8:45 AM); it used the file."
    )
    assert today.secret_notices(conn, LA)[0][0] == "report"


def test_a_secret_given_no_value_is_a_notice_with_its_reason(home):
    conn = refresh_with_a_secret(home)
    record(conn, stored_secrets.NONE, "the file is missing", local(8, 45))
    assert today.header(conn, local(9), LA)[-1] == (
        "Report refresh was not given REPORT_TOKEN when it last started "
        "(Tue Dec 8, 8:45 AM): the file is missing."
    )


def test_a_secret_from_its_usual_source_is_no_notice(home):
    conn = refresh_with_a_secret(home)
    record(conn, stored_secrets.KEPT, None, local(8, 45))
    assert today.secret_notices(conn, LA) == []
    assert today.header(conn, local(9), LA)[1:] == ["The scheduler is not running."]


def test_the_notice_goes_at_the_next_start_from_the_usual_source(home):
    conn = refresh_with_a_secret(home)
    record(conn, stored_secrets.FILE, "it has no kept copy here", local(8, 45))
    assert today.secret_notices(conn, LA)
    record(conn, stored_secrets.KEPT, None, local(8, 50))
    assert today.secret_notices(conn, LA) == []


def test_a_connections_password_is_noticed_only_while_the_job_still_looks_it_up(home):
    """A query check's password that fell back to its file is a notice; once its connection
    names no password, the record of the last ask is not read."""
    from cats_eye.connections import Connection

    check = Check("", connection="warehouse", query="select 1")
    conn = saved(home, World(job("report", name="Report refresh", waits_for=check), start=local(7)))
    c = Connection("warehouse", "sqlite", password="warehouse-password", database="/w.db")
    store.put_connection(conn, c)  # stored as is: SQLite ignores the password
    one = stored_secrets.Given(
        "CATS_EYE_DB_PASSWORD_WAREHOUSE",
        "warehouse-password",
        stored_secrets.FILE,
        "it has no kept copy here",
        "line",
    )
    store.record_secret_uses(conn, "report", [one], local(8, 45), None)
    assert today.secret_notices(conn, LA) == [
        (
            "report",
            "Report refresh did not get the kept copy of warehouse-password when it last "
            "started (Tue Dec 8, 8:45 AM); it used the file.",
        )
    ]
    store.put_connection(conn, Connection("warehouse", "sqlite", database="/w.db"))
    assert today.secret_notices(conn, LA) == []


def test_a_connections_password_not_given_is_named_by_its_connection(home):
    """Spec 5.3: worded with the connection's name; the record keeps the environment name."""
    from cats_eye.connections import Connection

    check = Check("", connection="warehouse", query="select 1")
    conn = saved(home, World(job("report", name="Report refresh", waits_for=check), start=local(7)))
    c = Connection("warehouse", "sqlite", password="warehouse-password", database="/w.db")
    store.put_connection(conn, c)  # stored as is: SQLite ignores the password
    reason = 'the stored secret "warehouse-password" has no kept copy here'
    one = stored_secrets.Given(
        "CATS_EYE_DB_PASSWORD_WAREHOUSE", "warehouse-password", stored_secrets.NONE, reason, "line"
    )
    store.record_secret_uses(conn, "report", [one], local(8, 45), None)
    assert today.secret_notices(conn, LA) == [
        (
            "report",
            'Report refresh was not given the password of the database connection "warehouse" '
            f"when it last started (Tue Dec 8, 8:45 AM): {reason}.",
        )
    ]


def _down_since_evening(home, *, days_down: int = 1):
    """A nightly job at 11:00 PM, the scheduler last ticking at 10:00 PM, then down for a while."""
    w = World(job("export", start=at("23:00")), start=local(22))
    return saved(home, w), local(7, day=TUE + timedelta(days=days_down))


def test_a_run_missed_yesterday_says_yesterday(home):
    conn, morning_after = _down_since_evening(home)
    rows = today.rows(conn, morning_after, LA)
    assert today.Row("yesterday, 11:00 PM", "Export", "missed: cats-eye was not running") in rows
    assert today.Row("11:00 PM", "Export", "planned, no estimate yet") in rows  # tonight's own run


def test_a_run_missed_days_ago_says_its_date(home):
    conn, later = _down_since_evening(home, days_down=3)
    rows = today.rows(conn, later, LA)
    assert today.Row("Tue Dec 8, 11:00 PM", "Export", "missed: cats-eye was not running") in rows


def test_the_header_names_a_run_due_yesterday_that_failed_today(home):
    w = World(job("nightly", name="Nightly build", start=at("23:30")), start=local(23, day=MON))
    w.to(local(23, 31, day=MON))
    w.to(local(0, 40))
    w.finish("nightly", exit_code=3)
    conn = saved(home, w)
    store.beat(conn, "scheduler", 1, local(7, 59, 30), started_at=local(7, 59, 30))
    assert "Nightly build (due yesterday) failed at 12:40 AM." in today.header(conn, local(8), LA)
    earlier = today.header(conn, local(8, day=WED), LA)  # a day on, it is no longer today's
    assert not [line for line in earlier if "Nightly build" in line]


def carried(conn, now) -> list[tuple[str, RunState, str]]:
    return [
        (name, run.state, today.carried_notice(run, name, LA))
        for run, name in today.carried_over(conn, now, LA)
    ]


def test_a_failure_from_yesterday_is_not_settled_by_a_run_due_today_that_ended_before_it(home):
    """The 11:00 PM run runs long, so the midnight run is skipped as still busy at 12:00 AM; the
    11:00 PM run then fails at 12:20 AM. The skip ended first: it says nothing of the failure."""
    w = World(job("sync", name="Hourly sync", start=every("1h")), start=local(22, 59, day=MON))
    w.to(local(23, 1, day=MON))
    w.to(local(0, 20))
    assert [r.state for r in w.runs("sync")] == [RunState.RUNNING, RunState.SKIPPED]
    w.finish("sync", exit_code=3)  # no tries left: failed
    conn = saved(home, w)
    assert carried(conn, local(0, 30)) == [
        ("Hourly sync", RunState.FAILED, "Hourly sync (due yesterday) failed at 12:20 AM.")
    ]
    w.to(local(1, 1))
    w.finish("sync")  # the 1:00 AM run works: a run that ended after the failure settles it
    assert carried(saved(home / "later", w), local(1, 5)) == []


def test_a_run_due_yesterday_and_missed_today_is_carried(home):
    """cats-eye is not running from 9:00 PM to 7:00 AM: the 11:00 PM run is made missed at 7:00
    AM, as it ends, so today's notices name it."""
    export = job("export", name="Nightly export", start=at("23:00"), if_missed_s=600)
    w = World(export, start=local(21, day=MON))
    w.down_until(local(7))
    conn = saved(home, w)
    store.beat(conn, "scheduler", 1, local(7, 59, 30), started_at=local(7, 59, 30))
    assert carried(conn, local(8)) == [
        ("Nightly export", RunState.MISSED, "Nightly export (due yesterday) was missed.")
    ]
    assert "Nightly export (due yesterday) was missed." in today.header(conn, local(8), LA)


def test_a_failure_from_yesterday_gives_way_to_a_later_run_of_yesterday_that_worked(home):
    """Two runs due yesterday ended today: the 11:30 PM one timed out at 12:10 AM, the 11:45 PM
    one succeeded at 12:20 AM. The run that ended last decides. (Built in the database: the
    rules give one job no second run while its first goes on.)"""
    w = World(job("sync", name="Half-hourly sync", start=at("23:30", "23:45")), start=local(0, 30))
    timed_out = Run(
        -1,
        "sync",
        "schedule",
        local(23, 30, day=MON),
        RunState.TIMED_OUT,
        local(23, 30, day=MON),
        slot=local(23, 30, day=MON),
        started_at=local(23, 30, day=MON),
        ended_at=local(0, 10),
        tries_used=1,
        followers_done=True,
    )
    succeeded = replace(
        timed_out,
        id=-2,
        due_at=local(23, 45, day=MON),
        state=RunState.SUCCEEDED,
        slot=local(23, 45, day=MON),
        started_at=local(0, 10),
        ended_at=local(0, 20),
    )
    w.state = replace(w.state, runs=(timed_out, succeeded))
    assert carried(saved(home, w), local(0, 30)) == []
