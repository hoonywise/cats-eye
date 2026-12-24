import itertools
import sqlite3
import time as timer
from dataclasses import replace
from datetime import date, datetime, tzinfo

import pytest

from cats_eye import db, forecast, rules, store, stored_secrets, today
from cats_eye.clock import to_text
from cats_eye.dashboard import day
from cats_eye.model import Check, Request, Run, RunState, State
from tests.builders import LA, TUE, WED, World, after, at, every, job, local
from tests.cli_helpers import ended_elsewhere, morning_in_the_database, save_try, saved
from tests.dash_helpers import client_for
from tests.test_forecast import USUAL, morning

MON = date(2026, 12, 7)


def morning_document(home, *, scheduler_beats=True):
    conn = morning_in_the_database(home)
    if scheduler_beats:
        store.beat(conn, "scheduler", 1, local(9, 29, 30), started_at=local(9, 29, 30))
    return day.document(conn, local(9, 30), LA, boot="test")


def test_the_mornings_rows_and_words(home):
    doc = morning_document(home)
    assert [row["key"] for row in doc["rows"]] == [
        "build",
        "download",
        "refresh",
        "publish",
        "report",
        "load",
    ]
    said = {
        row["key"]: [f"{p['symbol']} {p['words']}" for p in row["pieces"]] for row in doc["rows"]
    }
    assert said == {
        "build": ["✓ succeeded (42m)"],
        "download": [
            "◇ not yet (1m)",
            "○ planned, ends about 12:01 PM",
            "○ planned, ends about 6:01 PM",
        ],
        "refresh": ["● running, ends about 10:02 AM"],
        "publish": ["⏸ planned, waits its turn, ends about 10:04 AM"],
        "report": ["○ planned, no estimate yet"],
        "load": ["○ after Download"],
    }


def t(*hour_minute):
    return to_text(local(*hour_minute))


def marks_of(doc):
    """Each row's pieces, as the (look, start, end) of their marks."""
    return {
        row["key"]: [[(m["look"], m["start"], m["end"]) for m in p["marks"]] for p in row["pieces"]]
        for row in doc["rows"]
    }


def pieces_of(doc, key):
    (row,) = [row for row in doc["rows"] if row["key"] == key]
    return row["pieces"]


def test_the_mornings_marks(home):
    marks = marks_of(morning_document(home))
    assert marks["build"] == [[("ok", t(5, 30), t(6, 12))]]
    assert marks["refresh"] == [[("run", t(8, 45), "now"), ("expected", "now", t(10, 2))]]
    assert marks["publish"] == [[("wait", t(9), t(10, 2)), ("planned", t(10, 2), t(10, 4))]]
    assert marks["report"] == [[("planned", t(10, 4), None)]]
    assert marks["download"] == [
        [("not_yet", t(6), None)],
        [("not_yet_planned", t(12), None)],
        [("not_yet_planned", t(18), None)],
    ]
    assert marks["load"] == [[]]


def test_the_mornings_header(home):
    doc = morning_document(home)
    assert (doc["eye"], doc["eye_words"]) == ("busy", "running or waiting")
    assert doc["summary"] == "1 running, 1 waiting, no estimate yet for when all is done"
    assert (doc["title"], doc["is_today"], doc["now_label"]) == ("Tue Dec 8", True, "now, 9:30 AM")
    assert doc["day_before"] == {"day": "2026-12-07", "title": "Mon Dec 7"}
    assert doc["day_after"] is None and doc["oldest"] == "2026-09-10"
    assert doc["notices"] == []
    assert [d["title"] for d in doc["earlier"]] == [
        "Mon Dec 7",
        "Sun Dec 6",
        "Sat Dec 5",
        "Fri Dec 4",
        "Thu Dec 3",
    ]
    assert [r["label"] for r in doc["ranges"]] == ["5 AM to 7 PM", "Whole day"]


def test_the_eye_is_red_and_says_so_when_the_scheduler_is_not_running(home):
    doc = morning_document(home, scheduler_beats=False)
    assert doc["eye"] == "bad" and "The scheduler is not running." in doc["notices"]


def test_the_mornings_document_names_itself_and_its_moment(home):
    doc = morning_document(home)
    assert (doc["boot"], doc["now"], doc["day"]) == ("test", t(9, 30), "2026-12-08")
    assert [d["day"] for d in doc["earlier"]][:2] == ["2026-12-07", "2026-12-06"]


def test_the_mornings_tips_labels_and_runs(home):
    doc = morning_document(home)
    (refresh,) = pieces_of(doc, "refresh")
    assert refresh["tip"] == "Refresh, 8:45 AM: running, ends about 10:02 AM"
    assert refresh["state"] == "running" and isinstance(refresh["run"], int)
    assert refresh["label_at"] == t(10, 2)
    (publish,) = pieces_of(doc, "publish")
    assert (publish["state"], publish["label_at"]) == ("waiting_turn", t(10, 4))
    (report,) = pieces_of(doc, "report")
    assert (report["state"], report["run"], report["label_at"]) == ("planned", None, t(10, 4))
    (load,) = pieces_of(doc, "load")
    assert (load["tip"], load["run"], load["label_at"]) == ("Load: after Download", None, None)
    (build,) = pieces_of(doc, "build")
    assert build["tip"] == "Build, 5:30 AM to 6:12 AM: succeeded (42m)"


def test_a_rows_rule_says_how_it_starts_and_what_it_shares(home):
    rows = {row["key"]: row for row in morning_document(home)["rows"]}
    assert (rows["refresh"]["name"], rows["refresh"]["on"]) == ("Refresh", True)
    assert rows["refresh"]["rule"] == "at 8:45 AM · shares bi-token"
    assert rows["build"]["rule"] == "at 5:30 AM"
    assert rows["load"]["rule"] == "after Download"


def test_the_eye_is_red_after_a_failure_and_green_when_all_passed(home):
    failed = World(job("refresh", start=at("08:45")), start=local(8))
    failed.to(local(9))
    failed.finish("refresh", exit_code=3)  # no tries left: failed
    conn = saved(home / "failed", failed)
    store.beat(conn, "scheduler", 1, local(9, 29, 30), started_at=local(9, 29, 30))
    doc = day.document(conn, local(9, 30), LA)
    assert (doc["eye"], doc["eye_words"]) == ("bad", "needs attention")

    # A failure followed by a later run that worked: the latest ended run of the day decides.
    passed = World(job("build", start=at("07:00", "08:00")), start=local(6))
    passed.to(local(7, 10))
    passed.finish("build", exit_code=3)
    passed.to(local(8, 10))
    passed.finish("build")
    conn = saved(home / "passed", passed)
    store.beat(conn, "scheduler", 1, local(9, 29, 30), started_at=local(9, 29, 30))
    doc = day.document(conn, local(9, 30), LA)
    assert (doc["eye"], doc["eye_words"]) == ("good", "nothing needs attention")
    assert doc["summary"] == "nothing running, nothing more today"


def overnight_failure(home, *, exit_code=3):
    """ "Nightly build" is due 11:30 PM on Monday and ends at 12:40 AM on Tuesday."""
    w = World(job("nightly", name="Nightly build", start=at("23:30")), start=local(23, day=MON))
    w.to(local(23, 31, day=MON))
    w.to(local(0, 40))
    w.finish("nightly", exit_code=exit_code)
    conn = saved(home, w)
    store.beat(conn, "scheduler", 1, local(7, 59, 30), started_at=local(7, 59, 30))
    return conn


def test_a_run_due_yesterday_that_failed_today_turns_todays_eye_red(home):
    conn = overnight_failure(home)
    doc = day.document(conn, local(8), LA)
    assert (doc["eye"], doc["eye_words"]) == ("bad", "needs attention")
    assert "Nightly build (due yesterday) failed at 12:40 AM." in doc["notices"]
    # The run stays on the day it was due.
    yesterday = day.document(conn, local(8), LA, MON)
    assert [p["words"] for p in pieces_of(yesterday, "nightly")] == ["failed (1h 10m)"]
    assert "Nightly build (due yesterday) failed at 12:40 AM." not in yesterday["notices"]
    assert [p["state"] for p in pieces_of(doc, "nightly")] == ["planned"]  # only tonight's run


def test_a_failure_from_yesterday_gives_way_to_a_run_that_ended_today(home):
    w = World(
        job("nightly", name="Nightly build", start=at("23:30", "07:00")), start=local(23, day=MON)
    )
    w.to(local(23, 31, day=MON))
    w.to(local(0, 40))
    w.finish("nightly", exit_code=3)
    w.to(local(7, 1))
    w.finish("nightly")
    conn = saved(home, w)
    store.beat(conn, "scheduler", 1, local(7, 59, 30), started_at=local(7, 59, 30))
    doc = day.document(conn, local(8), LA)
    assert doc["eye"] == "good"
    assert not [n for n in doc["notices"] if "Nightly build" in n]


def test_a_failure_from_yesterday_is_red_after_a_skip_due_today_that_ended_before_it(home):
    w = World(job("sync", name="Hourly sync", start=every("1h")), start=local(22, 59, day=MON))
    w.to(local(23, 1, day=MON))
    w.to(local(0, 20))  # the midnight run is skipped: the 11:00 PM run is still busy
    w.finish("sync", exit_code=3)
    conn = saved(home, w)
    store.beat(conn, "scheduler", 1, local(0, 29, 30), started_at=local(0, 29, 30))
    doc = day.document(conn, local(0, 30), LA)
    assert (doc["eye"], doc["eye_words"]) == ("bad", "needs attention")
    assert "Hourly sync (due yesterday) failed at 12:20 AM." in doc["notices"]


def test_a_run_due_yesterday_and_missed_today_turns_todays_eye_red(home):
    export = job("export", name="Nightly export", start=at("23:00"), if_missed_s=600)
    w = World(export, start=local(21, day=MON))
    w.down_until(local(7))  # the PC was off: the 11:00 PM run is made missed at 7:00 AM
    conn = saved(home, w)
    store.beat(conn, "scheduler", 1, local(7, 59, 30), started_at=local(7, 59, 30))
    doc = day.document(conn, local(8), LA)
    assert (doc["eye"], doc["eye_words"]) == ("bad", "needs attention")
    assert "Nightly export (due yesterday) was missed." in doc["notices"]


def all_passed(home, *, beat_at=None):
    """ "Build" ran at 8:00 and succeeded; the scheduler last beat at `beat_at`, else just now."""
    w = World(job("build", start=at("08:00")), start=local(7))
    w.to(local(8, 10))
    w.finish("build")
    conn = saved(home, w)
    beat_at = beat_at or local(9, 29, 30)
    store.beat(conn, "scheduler", 1, beat_at, started_at=beat_at)
    return conn, local(9, 30)


def stale_scheduler(home):
    return all_passed(home, beat_at=local(8, 30))


def failed_today(home):
    w = World(job("refresh", start=at("08:45")), start=local(8))
    w.to(local(9))
    w.finish("refresh", exit_code=3)  # no tries left: failed
    conn = saved(home, w)
    store.beat(conn, "scheduler", 1, local(9, 29, 30), started_at=local(9, 29, 30))
    return conn, local(9, 30)


def one_running(home):
    w = World(job("build", start=at("09:00")), start=local(8))
    w.to(local(9, 1))
    conn = saved(home, w)
    store.beat(conn, "scheduler", 1, local(9, 29, 30), started_at=local(9, 29, 30))
    return conn, local(9, 30)


def carried_from_yesterday(home):
    return overnight_failure(home), local(8)


@pytest.mark.parametrize(
    ("set_up", "eye"),
    [
        (stale_scheduler, "bad"),
        (failed_today, "bad"),
        (one_running, "busy"),
        (all_passed, "good"),
        (carried_from_yesterday, "bad"),
    ],
)
def test_glance_says_what_the_home_header_says(home, set_up, eye):
    conn, now = set_up(home)
    g = day.glance(conn, now, LA)
    assert not conn.in_transaction
    doc = day.document(conn, now, LA)
    assert g.eye == eye
    assert (g.eye, g.words, g.summary) == (doc["eye"], doc["eye_words"], doc["summary"])


def test_a_glance_is_one_reading_of_the_database(home, monkeypatch):
    conn = morning_in_the_database(home)
    store.beat(conn, "scheduler", 1, local(9, 29, 30), started_at=local(9, 29, 30))
    before = day.glance(conn, local(9, 30), LA)
    real = today.shown

    def refresh_ends_first(*args, **kwargs):
        # Refresh fails after the glance loaded the state: read apart, the eye would turn red.
        ended_elsewhere(home, "refresh", local(9, 30), exit_code=3)
        return real(*args, **kwargs)

    monkeypatch.setattr(today, "shown", refresh_ends_first)
    assert before.eye == "busy"
    assert day.glance(conn, local(9, 30), LA) == before


def test_the_eye_is_red_while_a_run_tries_again(home):
    w = World(job("build", start=at("08:00"), tries=1, retry_wait_s=600), start=local(7))
    w.to(local(8, 10))
    w.finish("build", exit_code=3)  # tries again at 8:20
    conn = saved(home, w, {"build": 600})
    (run,) = store.recent_runs(conn, "build", 1)
    (first,) = store.tries(conn, run.id)
    store.end_try(conn, first.id, local(8, 10), 3, "failed")  # as the runner ends it
    store.beat(conn, "scheduler", 1, local(8, 11), started_at=local(8, 11))
    doc = day.document(conn, local(8, 11), LA)
    assert doc["eye"] == "bad"
    (piece,) = pieces_of(doc, "build")
    assert (piece["state"], piece["symbol"]) == ("retrying", "↻")
    assert marks_of(doc)["build"] == [[("bad", t(8), t(8, 10)), ("planned", t(8, 20), None)]]


def test_all_done_by_is_the_latest_expected_end(home):
    w = World(job("build", start=at("08:00")), start=local(7))
    w.to(local(8, 10))
    conn = saved(home, w, {"build": 3600})
    doc = day.document(conn, local(8, 10), LA)
    assert doc["summary"] == "1 running, 0 waiting, all done by about 9:00 AM"


def test_with_nothing_running_the_summary_names_what_comes_next(home):
    w = World(job("build", start=at("08:00")), job("refresh", start=at("08:45")), start=local(7))
    doc = day.document(saved(home, w, {"build": 600}), local(7), LA)
    assert doc["summary"] == "nothing running, next: Build at 8:00 AM"
    assert doc["eye"] == "bad"  # no scheduler beats here
    assert doc["notices"] == ["The scheduler is not running."]


def test_a_failed_try_then_a_retry_that_worked(home):
    w = World(job("build", start=at("08:00"), tries=1, retry_wait_s=300), start=local(7))
    w.to(local(8, 10))
    w.finish("build", exit_code=3)  # tries again at 8:15
    w.to(local(8, 40))
    w.finish("build")
    conn = saved(home, w)  # one try, 8:00 to 8:40: made into the two it was
    (run,) = store.recent_runs(conn, "build", 1)
    (first,) = store.tries(conn, run.id)
    store.end_try(conn, first.id, local(8, 10), 3, "failed")
    save_try(conn, replace(run, started_at=local(8, 15)), run.id, number=2)
    doc = day.document(conn, local(9), LA)
    (piece,) = pieces_of(doc, "build")
    assert marks_of(doc)["build"] == [[("bad", t(8), t(8, 10)), ("ok", t(8, 15), t(8, 40))]]
    assert (piece["symbol"], piece["words"]) == ("✓", "succeeded (40m)")


def test_a_try_whose_runner_was_gone_is_bad_up_to_what_came_next(home):
    # Only the runner ends a try: when the scheduler finds it gone, the try keeps no end.
    gone = World(job("refresh", start=at("08:45")), start=local(8))
    gone.to(local(8, 50))
    gone.runner_dies("refresh")
    gone.to(local(9))  # interrupted at 8:51
    conn = saved(home / "gone", gone)
    conn.execute("UPDATE tries SET ended_at = NULL, result = NULL")
    doc = day.document(conn, local(9), LA)
    assert marks_of(doc)["refresh"] == [[("bad", t(8, 45), t(8, 51))]]
    assert pieces_of(doc, "refresh")[0]["words"] == "interrupted (6m)"

    again = World(job("refresh", start=at("08:45"), if_interrupted="run_again"), start=local(8))
    again.to(local(8, 50))
    again.runner_dies("refresh")
    again.to(local(9))  # put back in line and started again at 8:51
    conn = saved(home / "again", again, {"refresh": 3600})  # its first try, with no end
    (run,) = store.recent_runs(conn, "refresh", 1)
    save_try(conn, replace(run, started_at=local(8, 51)), run.id, number=2)
    assert marks_of(day.document(conn, local(9), LA))["refresh"] == [
        [("bad", t(8, 45), t(8, 51)), ("run", t(8, 51), "now"), ("expected", "now", t(9, 51))]
    ]


def test_a_running_run_whose_try_just_ended_is_drawn_once(home):
    # The runner has written its try's end; the scheduler has not ticked yet, so the run runs.
    one = World(job("build", start=at("08:00")), start=local(7))
    one.to(local(8, 10))
    conn = saved(home / "one", one, {"build": 3600})
    (run,) = store.recent_runs(conn, "build", 1)
    (only,) = store.tries(conn, run.id)
    store.end_try(conn, only.id, local(8, 10), 3, "failed")  # not a success: no history
    assert marks_of(day.document(conn, local(8, 10), LA))["build"] == [
        [("run", t(8), "now"), ("expected", "now", t(9))]
    ]

    two = World(job("build", start=at("08:00"), tries=1, retry_wait_s=300), start=local(7))
    two.to(local(8, 10))
    two.finish("build", exit_code=3)  # tries again at 8:15
    two.to(local(8, 20))
    conn = saved(home / "two", two, {"build": 3600})
    (run,) = store.recent_runs(conn, "build", 1)
    (first,) = store.tries(conn, run.id)
    store.end_try(conn, first.id, local(8, 10), 3, "failed")
    save_try(conn, replace(run, started_at=local(8, 15)), run.id, number=2)
    second = store.tries(conn, run.id)[-1]
    store.end_try(conn, second.id, local(8, 20), 3, "failed")
    assert marks_of(day.document(conn, local(8, 20), LA))["build"] == [
        [("bad", t(8), t(8, 10)), ("run", t(8, 15), "now"), ("expected", "now", t(9, 15))]
    ]


def test_a_run_the_owner_stopped_and_a_try_that_timed_out(home):
    stopped = World(job("build", start=at("08:00")), start=local(7))
    stopped.to(local(8, 10))
    assert stopped.request("stop", "build") is None
    stopped.finish("build", stopped=True)
    doc = day.document(saved(home / "stopped", stopped), local(9), LA)
    (piece,) = pieces_of(doc, "build")
    assert (piece["state"], piece["symbol"], piece["words"]) == ("stopped", "■", "stopped (10m)")
    assert marks_of(doc)["build"] == [[("stopped", t(8), t(8, 10))]]

    slow = World(job("build", start=at("08:00"), too_long_s=1800), start=local(7))
    slow.to(local(8, 30))
    slow.finish("build", timed_out=True)
    doc = day.document(saved(home / "slow", slow), local(9), LA)
    (piece,) = pieces_of(doc, "build")
    assert (piece["state"], piece["symbol"], piece["words"]) == (
        "timed_out",
        "✕",
        "timed out (30m)",
    )
    assert marks_of(doc)["build"] == [[("bad", t(8), t(8, 30))]]


def test_a_given_state_is_drawn_in_place_of_the_database(home):
    conn = saved(home, World(job("build", start=at("08:00")), start=local(7)), {"build": 600})
    loaded = store.load_state(conn, local(7))
    moved = replace(loaded, jobs={"build": replace(loaded.jobs["build"], start=at("10:00"))})
    doc = day.document(conn, local(7), LA, state=moved)
    assert [row["rule"] for row in doc["rows"]] == ["at 10:00 AM"]
    assert [j["starts"] for j in doc["jobs"]] == ["at 10:00 AM"]
    assert marks_of(doc)["build"] == [[("planned", t(10), t(10, 10))]]
    assert doc["summary"] == "nothing running, next: Build at 10:00 AM"
    # The database is unchanged.
    assert store.jobs(conn)["build"].start == at("08:00")
    assert marks_of(day.document(conn, local(7), LA))["build"] == [[("planned", t(8), t(8, 10))]]


def test_a_wait_before_a_start_draws_a_line_only_when_it_is_a_minute_or_more(home):
    w = World(
        job("a", start=at("08:00"), shares=("t",)),
        job("b", start=at("08:00"), shares=("t",)),
        job("c", start=at("09:00"), shares=("u",)),
        job("d", start=at("09:00"), shares=("u",)),
        start=local(7),
    )
    w.to(local(8, 0, 59))
    w.finish("a")  # b starts 59 seconds after its due time
    w.to(local(8, 30))
    w.finish("b")
    w.to(local(9, 1))
    w.finish("c")  # d starts a minute after its due time
    w.to(local(9, 20))
    w.finish("d")
    marks = marks_of(day.document(saved(home, w), local(9, 30), LA))
    assert marks["b"] == [[("ok", t(8, 0, 59), t(8, 30))]]
    assert marks["d"] == [[("wait", t(9), t(9, 1)), ("ok", t(9, 1), t(9, 20))]]


def test_a_run_waiting_with_no_planned_start_waits_until_now(home):
    w = World(
        job("a", start=at("08:00"), shares=("t",)),
        job("b", start=at("08:00"), shares=("t",)),
        start=local(7),
    )
    w.to(local(8, 0, 30))  # a runs with no estimate, so the plan gives b no start
    conn = saved(home, w, {"b": 600})
    assert marks_of(day.document(conn, local(8, 0, 30), LA))["b"] == [[]]
    doc = day.document(conn, local(8, 5), LA)
    assert marks_of(doc)["b"] == [[("wait", t(8), "now")]]
    assert pieces_of(doc, "b")[0]["label_at"] == "now"


def test_a_run_that_never_started_has_a_none_mark_at_its_due_time(home):
    w = World(job("build", start=at("08:00")), start=local(7))
    assert w.request("skip", "build") is None
    w.to(local(8, 30))
    doc = day.document(saved(home, w), local(8, 30), LA)
    (piece,) = pieces_of(doc, "build")
    assert (piece["state"], piece["symbol"], piece["words"]) == (
        "skipped",
        "⤼",
        "skipped: skipped by the owner",
    )
    assert marks_of(doc)["build"] == [[("none", t(8), None)]]
    assert piece["label_at"] == t(8)


def test_a_run_the_plan_skips_has_a_none_mark_at_its_due_time(home):
    w = World(job("often", start=every("5m", start="07:00")), start=local(6, 58))
    w.to(local(7, 1))  # the 7:00 run is running, and takes 10 minutes
    doc = day.document(saved(home, w, {"often": 600}), local(7, 1), LA)
    pieces = pieces_of(doc, "often")
    assert [p["state"] for p in pieces[:4]] == ["running", "skipped", "planned", "skipped"]
    for piece, due in ((pieces[1], t(7, 5)), (pieces[3], t(7, 15))):
        assert (piece["run"], piece["words"]) == (None, "skipped: its earlier run had not finished")
        assert [(m["look"], m["start"], m["end"]) for m in piece["marks"]] == [("none", due, None)]
        assert piece["label_at"] == due


def test_a_waiting_run_the_plan_stops_is_drawn_as_stopped(home):
    w = World(
        job("a", start=at("08:00"), shares=("t",)),
        job("b", start=at("08:00"), shares=("t",)),
        start=local(7),
    )
    w.to(local(8, 10))  # A runs; B waits its turn
    assert w.run("b").state == "waiting_turn"
    # With no scheduler running, a request is answered at once and nothing ticks.
    w.state, refused = rules.request(w.state, Request("stop", "b"), local(8, 10), LA, live=False)
    assert refused is None and w.run("b").stop_requested
    doc = day.document(saved(home, w, {"a": 3600, "b": 600}), local(8, 10), LA)
    (piece,) = pieces_of(doc, "b")
    assert (piece["state"], f"{piece['symbol']} {piece['words']}") == ("stopped", "■ stopped")
    assert marks_of(doc)["b"] == [[("none", t(8), None)]]
    assert piece["label_at"] == t(8)


def test_a_run_whose_check_ran_out_while_nothing_ticked_is_drawn_as_skipped(home):
    check = Check("ready", up_to_s=1800, then="skip")
    w = World(job("a", start=at("08:00"), waits_for=check), start=local(7))
    w.to(local(8, 10))  # its check has not passed; its time runs out at 8:30
    assert w.run("a").state == "waiting_check"
    doc = day.document(saved(home, w, {"a": 600}), local(8, 45), LA)  # nothing ticked since
    (piece,) = pieces_of(doc, "a")
    assert (piece["state"], f"{piece['symbol']} {piece['words']}") == (
        "skipped",
        "⤼ skipped: its check did not pass in time",
    )
    assert marks_of(doc)["a"] == [[("none", t(8), None)]]


def test_a_planned_run_with_no_start_has_no_marks(home):
    w = World(
        job("a", start=at("08:00"), shares=("t",)),
        job("b", start=at("08:05"), shares=("t",)),
        start=local(7),
    )
    doc = day.document(saved(home, w, {"b": 60}), local(7), LA)  # A has no estimate: B waits
    (piece,) = pieces_of(doc, "b")
    assert (piece["state"], piece["symbol"], piece["words"]) == ("planned", "○", "waits its turn")
    assert (piece["marks"], piece["label_at"]) == ([], None)


def test_a_run_longer_than_usual_has_no_expected_mark(home):
    conn = morning_in_the_database(home)
    doc = day.document(conn, local(10, 30), LA)
    (piece,) = pieces_of(doc, "refresh")
    assert piece["words"] == "running longer than usual"
    assert marks_of(doc)["refresh"] == [[("run", t(8, 45), "now")]]
    assert piece["label_at"] == "now"


def test_a_run_being_stopped_has_no_expected_mark(home):
    w = morning()
    assert w.request("stop", "refresh") is None
    doc = day.document(saved(home, w, dict(USUAL)), local(9, 30), LA)
    (piece,) = pieces_of(doc, "refresh")
    assert (piece["state"], piece["words"]) == ("running", "running, being stopped")
    assert marks_of(doc)["refresh"] == [[("run", t(8, 45), "now")]]


def test_a_run_past_its_expected_end_gives_no_time_for_when_all_is_done(home):
    # The plan has it end a minute from now only so that what comes after it can be planned.
    late = World(job("build", start=at("08:00")), start=local(7))
    late.to(local(8, 10))
    doc = day.document(saved(home / "late", late, {"build": 600}), local(8, 30), LA)
    assert doc["summary"] == "1 running, 0 waiting, no estimate yet for when all is done"

    # Report has an estimate here: with none it would leave the summary with no time by itself.
    conn = saved(home / "morning", morning(), {**USUAL, "report": 3 * 60})
    doc = day.document(conn, local(10, 30), LA)  # Refresh was expected to end at 10:02
    assert doc["summary"] == "1 running, 1 waiting, no estimate yet for when all is done"

    # A run being stopped ends now in the plan, and that end is known.
    stopping = World(job("build", start=at("08:00")), start=local(7))
    stopping.to(local(8, 10))
    assert stopping.request("stop", "build") is None
    doc = day.document(saved(home / "stopping", stopping, {"build": 3600}), local(8, 10), LA)
    assert doc["summary"] == "1 running, 0 waiting, all done by about 8:10 AM"


def test_an_earlier_day_shows_what_happened_and_no_plan(home):
    w = World(job("build", start=at("05:30")), job("refresh", start=at("08:45")), start=local(5))
    w.to(local(6, 12))
    w.finish("build")
    w.to(local(9))
    w.finish("refresh", exit_code=3)
    w.to(local(23, 59))
    conn = saved(home, w)
    doc = day.document(conn, local(9, day=WED), LA, TUE)
    assert (doc["day"], doc["title"], doc["is_today"], doc["now_label"]) == (
        "2026-12-08",
        "Tue Dec 8",
        False,
        None,
    )
    assert doc["day_after"] == {"day": "2026-12-09", "title": "Wed Dec 9"}
    assert doc["earlier"][0] == {"day": "2026-12-08", "title": "Tue Dec 8"}  # before Wednesday
    assert doc["summary"] == "1 succeeded, 1 failed"
    assert doc["eye"] == "bad"  # the day's failure
    pieces = [p for row in doc["rows"] for p in row["pieces"]]
    assert [p["words"] for p in pieces] == ["succeeded (42m)", "failed (15m)"]
    assert not [p for p in pieces if p["state"] == "planned"]
    start, end = to_text(local(0)), to_text(local(0, day=WED))
    assert [(r["id"], r["label"]) for r in doc["ranges"]] == [
        ("busy", "5 AM to 1 PM"),
        ("day", "Whole day"),
    ]
    assert (doc["ranges"][1]["start"], doc["ranges"][1]["end"]) == (start, end)
    for found in doc["ranges"]:
        moments = [found["start"], found["end"], *(tick["at"] for tick in found["ticks"])]
        assert all(start <= moment <= end for moment in moments)

    # Monday had no runs, and the scheduler not running says nothing about an earlier day.
    doc = day.document(conn, local(9, day=WED), LA, MON)
    assert (doc["summary"], doc["eye"]) == ("no runs", "good")
    assert [r["id"] for r in doc["ranges"]] == ["day"]
    assert all(not row["pieces"] for row in doc["rows"])


def test_an_earlier_day_carries_the_notices_of_now(home):
    w = World(job("build", start=at("08:00")), start=local(7))
    w.to(local(8, 10))
    w.finish("build")
    conn = saved(home, w)  # no scheduler beats
    doc = day.document(conn, local(9, day=WED), LA, TUE)
    assert doc["notices"] == ["The scheduler is not running."]
    assert doc["eye"] == "good"  # the eye of an earlier day looks only at that day's runs
    store.beat(
        conn, "scheduler", 1, local(8, 59, 30, day=WED), started_at=local(8, 59, 30, day=WED)
    )
    assert day.document(conn, local(9, day=WED), LA, TUE)["notices"] == []


def test_the_job_list(home):
    conn = morning_in_the_database(home)
    (refresh,) = [j for j in day.document(conn, local(9, 30), LA)["jobs"] if j["key"] == "refresh"]
    assert (refresh["name"], refresh["on"]) == ("Refresh", True)
    assert (refresh["starts"], refresh["shares"], refresh["usual"], refresh["last"]) == (
        "at 8:45 AM",
        "shares bi-token",
        "1h 17m",
        "never ran",
    )
    assert [d["title"] for d in refresh["days"]] == [
        "Thu Dec 3",
        "Fri Dec 4",
        "Sat Dec 5",
        "Sun Dec 6",
        "Mon Dec 7",
    ]
    assert {(d["symbol"], d["words"]) for d in refresh["days"]} == {("–", "no run")}

    due = local(8, 45, day=MON)
    monday = Run(
        -1,
        "refresh",
        "schedule",
        due,
        RunState.SUCCEEDED,
        due,
        slot=due,
        followers_done=True,
        started_at=due,
        ended_at=local(10, 2, day=MON),
    )
    nothing = State({}, (), (), local(9, 30), local(9, 30))
    with db.transaction(conn):
        store.save_state(conn, nothing, replace(nothing, runs=(monday,)), local(9, 30))
    (refresh,) = [j for j in day.document(conn, local(9, 30), LA)["jobs"] if j["key"] == "refresh"]
    assert refresh["days"][-1] == {
        "day": "2026-12-07",
        "title": "Mon Dec 7",
        "symbol": "✓",
        "words": "succeeded",
    }
    assert refresh["last"] == "succeeded Mon Dec 7, 10:02 AM"
    report = [j for j in day.document(conn, local(9, 30), LA)["jobs"] if j["key"] == "report"]
    assert report[0]["usual"] == "no estimate yet" and report[0]["shares"] == ""


def test_a_job_that_is_off_and_a_job_with_no_runs_today_still_have_rows(home):
    w = World(
        job("build", start=at("08:00")),
        job("weekly", start=at("08:00", days="mon")),
        job("spare", start=at("09:00"), on=False),
        start=local(7),
    )
    doc = day.document(saved(home, w), local(7), LA)
    assert [(r["key"], r["on"], len(r["pieces"])) for r in doc["rows"]] == [
        ("build", True, 1),
        ("spare", False, 0),
        ("weekly", True, 0),
    ]
    assert doc["rows"][2]["rule"] == "at 8:00 AM on mon"
    assert [j["key"] for j in doc["jobs"]] == ["build", "spare", "weekly"]


def test_the_job_list_says_on_or_off_in_words(home):
    w = World(
        job("build", start=at("08:00")), job("spare", start=at("09:00"), on=False), start=local(7)
    )
    jobs = {j["key"]: j for j in day.document(saved(home, w), local(7), LA)["jobs"]}
    assert (jobs["build"]["on"], jobs["build"]["on_words"]) == (True, "on")
    assert (jobs["spare"]["on"], jobs["spare"]["on_words"]) == (False, "off")


def test_every_document_says_which_day_is_today(home):
    conn = morning_in_the_database(home)
    evening = local(20)
    assert evening.date() == WED  # in UTC it is Wednesday already
    assert day.document(conn, evening, LA)["today"] == "2026-12-08"
    assert day.document(conn, evening, LA, MON)["today"] == "2026-12-08"


def test_a_removed_job_with_a_run_today_has_a_row(home):
    w = World(job("build", start=at("08:00")), job("old", start=at("07:00")), start=local(6))
    w.to(local(7, 20))
    w.finish("old")
    conn = saved(home, w)
    before = store.load_state(conn, local(7, 20))
    after = replace(before, jobs={"build": before.jobs["build"]})
    with db.transaction(conn):
        store.save_state(conn, before, after, local(7, 20))  # "old" is removed
    doc = day.document(conn, local(7, 30), LA)
    rows = {row["key"]: row for row in doc["rows"]}
    assert list(rows) == ["old", "build"]
    assert (rows["old"]["name"], rows["old"]["on"]) == ("Old", False)
    assert [p["words"] for p in rows["old"]["pieces"]] == ["succeeded (20m)"]
    assert [j["key"] for j in doc["jobs"]] == ["build"]


def test_a_removed_jobs_row_says_removed_in_place_of_its_old_rule(home):
    w = World(job("build", start=at("08:00")), job("old", start=at("07:00")), start=local(6))
    w.to(local(7, 20))
    w.finish("old")
    conn = saved(home, w)
    before = store.load_state(conn, local(7, 20))
    after = replace(before, jobs={"build": before.jobs["build"]})
    with db.transaction(conn):
        store.save_state(conn, before, after, local(7, 20))  # "old" is removed
    rows = {row["key"]: row for row in day.document(conn, local(7, 30), LA)["rows"]}
    assert rows["old"]["rule"] == day.REMOVED == "removed"  # not "at 7:00 AM": it will not run
    assert rows["build"]["rule"] == "at 8:00 AM"


def test_days_of_23_and_25_hours(home):
    conn = db.connect(home)

    def ticks(shown):
        doc = day.document(conn, local(12, day=shown), LA, shown)
        (whole,) = [r for r in doc["ranges"] if r["id"] == "day"]
        assert all(a["at"] < b["at"] for a, b in itertools.pairwise(whole["ticks"]))
        return [tick["label"] for tick in whole["ticks"]]

    spring = ticks(date(2026, 3, 8))
    assert len(spring) == 24 and "2 AM" not in spring
    assert (spring[0], spring[2], spring[-1]) == ("12 AM", "3 AM", "12 AM")
    autumn = ticks(date(2026, 11, 1))
    assert len(autumn) == 26 and autumn.count("1 AM") == 2
    conn.close()


def test_the_busy_range_is_at_least_eight_hours_and_inside_the_day(home):
    late = World(job("build", start=at("22:30")), start=local(21))
    doc = day.document(saved(home / "late", late, {"build": 600}), local(21), LA)
    (busy,) = [r for r in doc["ranges"] if r["id"] == "busy"]
    # now (9 PM) to the planned end (10:40 PM) gives 9 PM to midnight: widened earlier, as the
    # day ends there
    assert busy["label"] == "4 PM to 12 AM"
    assert (busy["start"], busy["end"]) == (t(16), to_text(local(0, day=WED)))
    assert [tick["label"] for tick in busy["ticks"]][:2] == ["4 PM", "5 PM"]
    assert len(busy["ticks"]) == 9

    quiet = World(job("build", start=at("09:00"), on=False), start=local(7))
    doc = day.document(saved(home / "quiet", quiet), local(9, 30), LA)
    (busy,) = [r for r in doc["ranges"] if r["id"] == "busy"]
    assert busy["label"] == "9 AM to 5 PM"  # today: now counts, then widened later


def test_a_plan_that_cannot_be_made_still_shows_the_day(home, monkeypatch):
    monkeypatch.setattr(forecast, "_MAX_STEPS", 1)
    doc = morning_document(home)
    said = {row["key"]: [p["words"] for p in row["pieces"]] for row in doc["rows"]}
    assert said == {
        "build": ["succeeded (42m)"],
        "download": ["not yet (1m)"],
        "load": [],
        "publish": [],
        "refresh": [],
        "report": [],
    }
    assert today.PLAN_FAILED in doc["notices"]


def test_a_summary_claims_nothing_when_the_plan_could_not_be_made(home, monkeypatch):
    monkeypatch.setattr(forecast, "_MAX_STEPS", 1)
    assert morning_document(home)["summary"] == "1 running, 1 waiting"
    quiet = World(job("build", start=at("08:00")), start=local(7))
    doc = day.document(saved(home / "quiet", quiet, {"build": 600}), local(7), LA)
    assert doc["summary"] == "nothing running"
    assert today.PLAN_FAILED in doc["notices"]


def test_a_day_that_is_not_kept_is_refused(home):
    conn = morning_in_the_database(home)
    # Ended runs go 90 days after they end, at the scheduler's first tick of a day: the early
    # hours of the day 90 days back can be gone already, so the oldest day kept is the one after.
    oldest = day.document(conn, local(9, 30), LA)["oldest"]
    assert oldest == "2026-09-10"
    for shown in (WED, date(2026, 9, 9), date(1, 1, 1)):
        with pytest.raises(day.NoSuchDay) as refused:
            day.document(conn, local(9, 30), LA, shown)
        assert str(refused.value) == (day.NOT_YET if shown == WED else day.NOT_KEPT)
    assert day.document(conn, local(9, 30), LA, date(2026, 9, 10))["day"] == oldest


def test_the_oldest_kept_day_has_no_day_before(home):
    conn = morning_in_the_database(home)
    assert day.document(conn, local(9, 30), LA, date(2026, 9, 10))["day_before"] is None
    assert day.document(conn, local(9, 30), LA, date(2026, 9, 11))["day_before"] == {
        "day": "2026-09-10",
        "title": "Thu Sep 10",
    }


def test_rules_that_do_not_settle_are_a_plan_that_could_not_be_made(home, monkeypatch):
    conn = morning_in_the_database(home)
    monkeypatch.setattr(rules, "_MAX_PASSES", -100)  # no pass is allowed, so the guard trips
    shown = today.shown(conn, local(9, 30), LA)
    assert shown.plan_failed
    assert [entry.job for entry in shown.entries] == ["Build", "Download"]
    doc = day.document(conn, local(9, 30), LA)
    assert today.PLAN_FAILED in doc["notices"]
    assert doc["summary"] == "1 running, 1 waiting"


def test_a_busy_day_is_made_in_a_few_seconds(home):
    """It catches a plan that takes minutes; it does not time the machine."""
    jobs = [
        job(f"job{n:02d}", start=at(f"{6 + n // 2:02d}:{n % 2 * 30:02d}"), usual_length_s=600)
        for n in range(20)
    ]
    often = job("often", start=every("15m"), usual_length_s=120)
    conn = saved(home, World(*jobs, often, start=local(5)))
    began = timer.perf_counter()
    doc = day.document(conn, local(5), LA)
    assert timer.perf_counter() - began < 5.0
    assert len(pieces_of(doc, "often")) == 75  # 5:15 AM to 11:45 PM


def test_a_document_is_one_reading_of_the_database(home, monkeypatch):
    conn = morning_in_the_database(home)
    (refresh,) = store.recent_runs(conn, "refresh", 1)
    real = today.shown

    def refresh_ends_first(*args, **kwargs):
        # Its runner ends Refresh after the document loaded the state and before `today.shown`
        # reads anything: only the document's own reading keeps the two at one moment.
        ended_elsewhere(home, "refresh", local(9, 30))
        return real(*args, **kwargs)

    monkeypatch.setattr(today, "shown", refresh_ends_first)
    doc = day.document(conn, local(9, 30), LA)
    assert not conn.in_transaction
    ended = store.get_run(conn, refresh.id)
    assert ended is not None and ended.state is RunState.SUCCEEDED  # it did end meanwhile
    # The document is the moment its reading began: Refresh is drawn once, running.
    found = [p for row in doc["rows"] for p in row["pieces"] if p["run"] == refresh.id]
    assert [p["state"] for p in found] == ["running"]


def test_a_document_that_fails_ends_its_reading(home, monkeypatch):
    conn = morning_in_the_database(home)
    reading: list[bool] = []

    def broken(found: sqlite3.Connection) -> None:
        reading.append(found.in_transaction)
        raise NotImplementedError

    monkeypatch.setattr(store, "shared", broken)
    with pytest.raises(NotImplementedError):
        day.document(conn, local(9, 30), LA)
    assert reading == [True]
    assert not conn.in_transaction


def test_the_day_route(home, monkeypatch):
    conn = morning_in_the_database(home)
    opened: list[sqlite3.Connection] = []
    connect = db.connect

    def counted(folder):
        opened.append(connect(folder))
        return opened[-1]

    monkeypatch.setattr(db, "connect", counted)
    client = client_for(home)
    answer = client.get("/api/day")
    assert answer.status_code == 200
    assert answer.get_json() == day.document(conn, local(9, 30), LA, boot="test")
    assert opened
    for each in opened:  # every request's own connection is closed
        with pytest.raises(sqlite3.ProgrammingError):
            each.execute("SELECT 1")

    earlier = client.get("/api/day?day=2026-12-07")
    assert earlier.status_code == 200
    assert (earlier.get_json()["day"], earlier.get_json()["is_today"]) == ("2026-12-07", False)
    for asked in ("tomorrow", "2026-12-09", "", "2026-W50-1"):
        refused = client.get(f"/api/day?day={asked}")
        assert refused.status_code == 400
        assert refused.get_json()["error"]


def test_the_day_route_refuses_a_day_that_is_not_kept(home):
    morning_in_the_database(home).close()
    client = client_for(home)
    for asked, why in (
        ("0001-01-01", day.NOT_KEPT),
        ("2026-09-09", day.NOT_KEPT),
        ("2026-12-09", day.NOT_YET),
    ):
        refused = client.get(f"/api/day?day={asked}")
        assert (refused.status_code, refused.get_json()) == (400, {"error": why})
    assert day.NOT_KEPT == "That day is no longer kept."
    assert client.get("/api/day?day=2026-09-10").status_code == 200


# ---------------------------------------------------------------- what can be dragged (Task 20)

ALREADY_RUNNING = "Already running. You can stop it, but not move it."
ALREADY_DUE = "Already due. You can stop it, but not move it."
ALREADY_DONE = "Already done. A finished run cannot be moved."


def drags_of(doc):
    """Each row's pieces, as their (drag, no_drag)."""
    return {
        row["key"]: [(p.get("drag"), p.get("no_drag")) for p in row["pieces"]]
        for row in doc["rows"]
    }


def a_drag_world():
    return World(
        job("a", start=at("08:00")),
        job("b", start=at("10:00")),
        job("c", start=after("b")),
        job("d", start=every("6h")),
        start=local(7),
    )


DRAG_USUAL: dict[str, int | None] = {"a": 3600, "b": 600, "c": 60, "d": 60}


def test_what_can_be_dragged_and_why_not(home):
    w = a_drag_world()
    w.to(local(8, 10))  # a is running; d's first run in this world is at noon
    doc = day.document(saved(home, w, DRAG_USUAL), local(8, 10), LA)
    drag = drags_of(doc)
    assert drag["a"] == [(None, "Already running. You can stop it, but not move it.")]
    assert drag["b"] == [({"from_at": t(10), "at": t(10), "min_at": t(8, 10), "step_s": 300}, None)]
    assert drag["c"] == [(None, "It starts after B, so it follows that job. Drag B instead.")]
    assert drag["d"][0][1].startswith("It repeats, so it has no set time to drag.")


def test_a_piece_has_either_drag_or_no_drag(home):
    w = a_drag_world()
    w.to(local(8, 10))
    doc = day.document(saved(home, w, DRAG_USUAL), local(8, 10), LA)
    pieces = [p for row in doc["rows"] for p in row["pieces"]]
    assert pieces and all(("drag" in p) != ("no_drag" in p) for p in pieces)
    repeats = (
        'It repeats, so it has no set time to drag. Use "Move today\'s run", or change its rule.'
    )
    assert drags_of(doc)["d"] == [(None, repeats), (None, repeats)]


def test_min_at_is_the_next_five_minutes(home):
    w = a_drag_world()
    w.to(local(8, 12, 30))
    doc = day.document(saved(home, w, DRAG_USUAL), local(8, 12, 30), LA)
    assert drags_of(doc)["b"] == [
        ({"from_at": t(10), "at": t(10), "min_at": t(8, 15), "step_s": 300}, None)
    ]


def test_an_ended_and_a_waiting_piece_say_why(home):
    drag = drags_of(morning_document(home))
    assert drag["build"] == [(None, ALREADY_DONE)]
    assert drag["refresh"] == [(None, ALREADY_RUNNING)]
    assert drag["publish"] == [(None, ALREADY_DUE)]
    # Download's look at 6:00 has ended; its two runs still to come repeat.
    assert drag["download"][0] == (None, ALREADY_DONE)
    repeats = [(d, n.startswith("It repeats, so")) for d, n in drag["download"][1:]]
    assert repeats == [(None, True), (None, True)]
    assert drag["load"] == [
        (None, "It starts after Download, so it follows that job. Drag Download instead.")
    ]


def test_every_piece_of_an_earlier_day_has_ended(home):
    w = a_drag_world()
    ends = {"a": local(8, 1), "b": local(10, 1), "c": local(10, 2), "d": local(12, 1)}
    for key, moment in [*ends.items(), ("d", local(18, 1))]:  # c starts when b ends
        w.to(moment)
        w.finish(key)
    w.to(local(23, 59))
    conn = saved(home, w, DRAG_USUAL)
    doc = day.document(conn, local(9, day=WED), LA, TUE)
    pieces = [p for row in doc["rows"] for p in row["pieces"]]
    assert pieces and {p.get("no_drag") for p in pieces} == {ALREADY_DONE}


def test_the_earliest_new_time_is_worked_out_only_for_today(home, monkeypatch):
    """An earlier day has nothing to drag: its document does not work out the earliest time."""
    w = a_drag_world()
    w.to(local(23, 59))
    conn = saved(home, w, DRAG_USUAL)
    asked: list[datetime] = []
    worked_out = rules.earliest_new_time

    def earliest(now: datetime, tz: tzinfo) -> datetime:
        asked.append(now)
        return worked_out(now, tz)

    monkeypatch.setattr(rules, "earliest_new_time", earliest)
    day.document(conn, local(9, day=WED), LA, TUE)
    assert asked == []
    day.document(conn, local(9, day=WED), LA)
    assert asked == [local(9, day=WED)]


def test_a_day_as_it_would_be(home):
    w = a_drag_world()
    w.to(local(8, 10))
    conn = saved(home, w, DRAG_USUAL)
    before = store.load_state(conn, local(8, 10))
    after_move, refused = rules.request(
        before, Request("move", "b", {"from": "10:00", "to": "11:00"}), local(8, 10), LA, live=True
    )
    assert refused is None
    doc = day.document(conn, local(8, 10), LA, state=after_move)
    marks = marks_of(doc)
    assert marks["b"] == [[("planned", t(11), t(11, 10))]]
    assert marks["c"] == [[("planned", t(11, 10), t(11, 11))]]
    assert store.load_state(conn, local(8, 10)) == before  # nothing was written
    assert marks_of(day.document(conn, local(8, 10), LA))["b"] == [[("planned", t(10), t(10, 10))]]


def test_a_run_moved_today_drags_from_its_slot(home):
    """Its slot is its original time: that is what move and from now on take. It is dragged
    from where it is drawn, its new time (`at`)."""
    w = a_drag_world()
    w.to(local(8, 10))
    assert w.request("move", "b", to="11:00") is None
    doc = day.document(saved(home, w, DRAG_USUAL), local(8, 10), LA)
    assert drags_of(doc)["b"] == [
        ({"from_at": t(10), "at": t(11), "min_at": t(8, 10), "step_s": 300}, None)
    ]
    assert marks_of(doc)["b"] == [[("planned", t(11), t(11, 10))]]


def test_each_time_of_a_job_is_dragged_from_where_its_run_is_drawn(home):
    """A job with two times, one of them moved today: each piece keeps its own slot, and only
    the moved one starts somewhere else."""
    w = World(job("b", start=at("10:00", "14:00")), start=local(7))
    w.to(local(8, 10))
    assert w.request("move", "b", **{"from": "14:00", "to": "12:00"}) is None
    doc = day.document(saved(home, w, {"b": 600}), local(8, 10), LA)
    drags = sorted((drag["from_at"], drag["at"]) for drag, _ in drags_of(doc)["b"])
    assert drags == [(t(10), t(10)), (t(14), t(12))]


def test_a_time_that_passed_with_no_scheduler_ticking_cannot_be_moved(home):
    """No tick has made b's 10:00 run yet: the plan makes it, but no run is left to move."""
    w = a_drag_world()
    w.to(local(9))
    conn = saved(home, w, DRAG_USUAL)
    doc = day.document(conn, local(10, 5), LA)
    (piece,) = pieces_of(doc, "b")
    assert piece["run"] is None
    assert (piece.get("drag"), piece.get("no_drag")) == (
        None,
        "Its time has passed, so it cannot be moved.",
    )


def test_the_secret_notice_is_on_the_home_page(home):
    w = World(
        job("report", name="Report refresh", secrets={"REPORT_TOKEN": "report-token"}),
        start=local(7),
    )
    conn = saved(home, w)
    secret = stored_secrets.Secret("report-token", True, r"C:\work\.env", "REPORT_TOKEN")
    store.put_stored_secret(conn, secret)
    one = stored_secrets.Given("REPORT_TOKEN", "report-token", stored_secrets.FILE, "no copy", "x")
    store.record_secret_uses(conn, "report", [one], local(8, 45), None)
    doc = day.document(conn, local(9), LA, boot="test")
    assert (
        "Report refresh did not get the kept copy of report-token when it last started "
        "(Tue Dec 8, 8:45 AM); it used the file."
    ) in doc["notices"]


def test_a_run_missed_yesterday_says_yesterday_on_the_dashboard(home):
    world = World(job("export", start=at("23:00")), start=local(22))
    conn = saved(home, world)
    doc = day.document(conn, local(7, day=WED), LA, boot="test")
    (row,) = [r for r in doc["rows"] if r["key"] == "export"]
    tips = [piece["tip"] for piece in row["pieces"]]
    assert "Export, yesterday, 11:00 PM: missed: cats-eye was not running" in tips, tips
