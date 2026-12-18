import os
from dataclasses import replace
from datetime import date

import pytest

from cats_eye import db, paths, rules, store, stored_secrets
from cats_eye.clock import FakeClock, SystemClock, to_text
from cats_eye.dashboard import app, pane
from cats_eye.dashboard.app import TOKEN_HEADER
from cats_eye.model import Check, SqlExport
from cats_eye.proc import Lock
from tests.builders import LA, WED, World, after, at, every, job, local
from tests.cli_helpers import a_scheduler, loaded, morning_in_the_database, removed, saved
from tests.dash_helpers import ORIGIN, TOKEN, client_for, post
from tests.helpers import state_of, wait_until


def requests_made(conn):
    return conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0]


def without_edit(lines):
    """The rule lines without the link to the form's part for each."""
    return [{name: value for name, value in line.items() if name != "edit"} for line in lines]


def shown(doc):
    """The controls the pane shows."""
    return {name for name, control in doc["controls"].items() if control["shown"]}


# ---------------------------------------------------------------- from the brief


def test_the_pane_of_a_job_that_waits_its_turn(home):
    conn = morning_in_the_database(home)
    doc = pane.document(conn, "publish", local(9, 30), LA, live=True)
    assert doc is not None
    assert doc["state"] == "⏸ planned, waits its turn, ends about 10:04 AM"
    assert doc["removed"] is None
    off = {name: control["off"] for name, control in doc["controls"].items() if control["shown"]}
    assert off == {
        "run_now": "it is already running or waiting",
        "skip": None,
        "move": "it has no run left today",
        "stop": None,
        "off": None,
    }
    assert doc["rules"][0] == {
        "label": "When",
        "text": "at 9:00 AM",
        "edit": "/jobs/publish/edit#when",
    }
    assert doc["rules"][1] == {
        "label": "Shares",
        "text": "bi-token: one job at a time",
        "edit": "/jobs/publish/edit#shares",
    }


def test_run_now_is_switched_off_while_the_scheduler_is_not_running(home):
    conn = morning_in_the_database(home)
    doc = pane.document(conn, "build", local(9, 30), LA, live=False)
    assert doc is not None and doc["controls"]["run_now"]["off"] == rules.NOT_LIVE


def test_a_control_asks_first_and_then_acts(home):
    conn = morning_in_the_database(home)
    client = client_for(home)
    body = {"kind": "skip", "job": "publish", "args": {}}
    asked = post(client, "/api/preview", body).get_json()
    assert asked == {
        "refusal": None,
        "mistakes": [],
        "lines": ["The next run of Publish will be skipped (Wed Dec 9, 9:00 AM)."],
    }
    assert conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 0
    done = post(client, "/api/requests", body).get_json()
    assert done == {
        "outcome": "done",
        "lines": ["The next run of Publish will be skipped (Wed Dec 9, 9:00 AM)."],
    }


def test_a_control_pressed_on_a_page_that_is_out_of_date_shows_the_rules_reason(home):
    morning_in_the_database(home)
    client = client_for(home)
    body = {"kind": "skip", "job": "publish", "args": {}}
    assert post(client, "/api/requests", body).get_json()["outcome"] == "done"
    again = post(client, "/api/requests", body).get_json()  # the page had not caught up
    assert again == {
        "outcome": "refused",
        "lines": ["Not done: that run is already going to be skipped."],
    }


# ---------------------------------------------------------------- the pane


def test_the_pane_names_the_job_and_whether_it_is_on(home):
    conn = morning_in_the_database(home)
    doc = pane.document(conn, "publish", local(9, 30), LA, live=True)
    assert doc is not None
    assert (doc["key"], doc["name"], doc["on"], doc["usual"]) == ("publish", "Publish", True, "2m")
    assert pane.document(conn, "nothing", local(9, 30), LA, live=True) is None


def test_the_pane_says_where_the_whole_job_form_is(home):
    conn = morning_in_the_database(home)
    doc = pane.document(conn, "publish", local(9, 30), LA, live=True)
    assert doc is not None and doc["edit"] == "/jobs/publish/edit"


def test_the_state_is_the_first_piece_that_has_not_ended_else_the_last(home):
    conn = morning_in_the_database(home)

    def state(key):
        doc = pane.document(conn, key, local(9, 30), LA, live=True)
        assert doc is not None
        return doc["state"]

    assert state("download") == "○ planned, ends about 12:01 PM"  # after its 6:00 AM "not yet"
    assert state("build") == "✓ succeeded (42m)"  # its last: nothing more today
    assert state("refresh") == "● running, ends about 10:02 AM"


def test_a_job_with_nothing_today(home):
    w = World(job("hand"), start=local(8))
    conn = saved(home, w)
    doc = pane.document(conn, "hand", local(9), LA, live=True)
    assert doc is not None and doc["state"] == "nothing today"


EVERY_SETTING = job(
    "publish",
    command="python publish.py",
    folder="work",
    start=at("09:00"),
    shares=("bi-token",),
    waits_for=Check("python ready.py", every_s=300, up_to_s=2700, then="skip"),
    not_yet=frozenset({75}),
    tries=2,
    retry_wait_s=300,
    too_long_s=7200,
    if_missed_s=7200,
    late_start_s=1800,
    if_interrupted="run_again",
    usual_length_s=1200,
)


def test_each_rule_line(home):
    conn = saved(home, World(EVERY_SETTING, job("plain", email=frozenset()), start=local(8)))
    full = pane.document(conn, "publish", local(8), LA, live=True)
    bare = pane.document(conn, "plain", local(8), LA, live=True)
    assert full is not None and bare is not None
    assert without_edit(full["rules"]) == [
        {"label": "When", "text": "at 9:00 AM"},
        {"label": "Shares", "text": "bi-token: one job at a time"},
        {
            "label": "Waits for",
            "text": 'the check "python ready.py", asked every 5m for up to 45m, then it is skipped',
        },
        {"label": "If it fails", "text": "it tries again 2 times, 5m apart"},
        {"label": "Too long", "text": "it is stopped after 2h"},
        {"label": "If missed", "text": "it may still start up to 2h late"},
        {"label": "Late start", "text": "an alert after 30m of waiting"},
        {"label": "If interrupted", "text": "it runs again, once"},
        {"label": "Not yet", "text": "exit code 75 means not yet"},
        {
            "label": "Email me",
            "text": "when it fails, is interrupted, starts late or its check runs out",
        },
        {"label": "Runs", "text": "python publish.py", "more": "in work"},
        {"label": "Usual length", "text": "20m, your estimate"},
    ]
    assert [line["edit"] for line in full["rules"]] == [
        f"/jobs/publish/edit#{part}"
        for part in (
            "when",
            "shares",
            "check",
            "if-fails",
            "too-long",
            "if-missed",
            "late-start",
            "if-interrupted",
            "not-yet",
            "email",
            "runs",
            "usual-length",
        )
    ]
    assert without_edit(bare["rules"]) == [
        {"label": "When", "text": "by hand"},
        {"label": "Shares", "text": "nothing"},
        {"label": "Waits for", "text": "nothing"},
        {"label": "If it fails", "text": "it does not try again"},
        {"label": "Too long", "text": "no limit"},
        {"label": "If missed", "text": "it may still start up to 4h late"},
        {"label": "Late start", "text": "no alert: late starts are not emailed"},
        {"label": "If interrupted", "text": "it is left as it is"},
        {"label": "Email me", "text": "never"},
        {"label": "Runs", "text": "true", "more": "in ."},
        {"label": "Usual length", "text": "no estimate yet"},
    ]


def test_rule_lines_with_some_of_each_setting(home):
    some = job(
        "load",
        start=after("publish", either_way=True),
        shares=("bi-token", "mail"),
        waits_for=Check("python ready.py", every_s=600, up_to_s=5400),
        not_yet=frozenset({76, 75}),
        tries=1,
        retry_wait_s=90,
    )
    conn = saved(home, World(job("publish", start=at("09:00")), some, start=local(8)))
    store.replace_shared(conn, {"bi-token": "BI token", "mail": None})
    doc = pane.document(conn, "load", local(8), LA, live=True)
    assert doc is not None
    said = {line["label"]: line["text"] for line in doc["rules"]}
    assert said["When"] == "after Publish, either way"
    assert said["Shares"] == "BI token: one job at a time, mail: one job at a time"
    assert said["Waits for"] == (
        'the check "python ready.py", asked every 10m for up to 1h 30m, then it runs anyway'
    )
    assert said["If it fails"] == "it tries again once, 1m 30s later"
    assert said["Not yet"] == "exit codes 75 and 76 mean not yet"


@pytest.mark.parametrize(
    "events, words",
    [
        ({"failed"}, "when it fails"),
        ({"interrupted", "late"}, "when it is interrupted or starts late"),
        ({"check"}, "when its check runs out"),
        ({"late", "check"}, "when it starts late or its check runs out"),
    ],
)
def test_email_me_names_only_the_events_the_job_has(home, events, words):
    conn = saved(home, World(job("build", email=frozenset(events)), start=local(8)))
    doc = pane.document(conn, "build", local(8), LA, live=True)
    assert doc is not None
    assert {line["label"]: line["text"] for line in doc["rules"]}["Email me"] == words


def test_the_usual_length_says_where_it_comes_from(home):
    conn = morning_in_the_database(home)

    def usual(key):
        doc = pane.document(conn, key, local(9, 30), LA, live=True)
        assert doc is not None
        return doc["usual"], without_edit(doc["rules"])[-1]

    assert usual("build") == (
        "42m",
        {"label": "Usual length", "text": "42m, from its last good runs"},
    )
    assert usual("refresh") == (
        "1h 17m",
        {"label": "Usual length", "text": "1h 17m, your estimate"},
    )
    assert usual("report") == (
        "no estimate yet",
        {"label": "Usual length", "text": "no estimate yet"},
    )


@pytest.mark.parametrize(
    "ending, shown",
    [({"exit_code": 1}, True), ({"timed_out": True}, True), ({"exit_code": 0}, False)],
)
def test_rerun_is_offered_after_a_failure(home, ending, shown):
    w = World(job("build", start=at("08:45")), start=local(8))
    w.to(local(8, 50))
    w.finish("build", **ending)
    conn = saved(home, w)
    doc = pane.document(conn, "build", local(9), LA, live=True)
    assert doc is not None
    assert doc["controls"]["rerun"] == {"shown": shown, "off": None}
    assert doc["controls"]["run_now"] == {"shown": True, "off": None}


def test_rerun_follows_the_run_that_ended_last(home):
    # The 9:00 run is dropped at 9:00 while the 8:00 run still goes; the 8:00 run fails at 10:00.
    # The 9:00 run is due later, but the failure ended last.
    w = World(job("build", start=at("08:00", "09:00")), start=local(7))
    w.to(local(9))
    assert w.run("build").reason == rules.STILL_BUSY
    w.to(local(10))
    w.finish("build", exit_code=1)
    conn = saved(home, w)
    doc = pane.document(conn, "build", local(10, 5), LA, live=True)
    assert doc is not None
    assert doc["controls"]["rerun"] == {"shown": True, "off": None}


def test_on_is_offered_for_a_job_that_is_off_and_off_for_one_that_is_on(home):
    w = World(job("build", start=at("08:45")), job("hand", on=False), start=local(8))
    conn = saved(home, w)

    def shown(key):
        doc = pane.document(conn, key, local(8), LA, live=True)
        assert doc is not None
        return doc["on"], doc["controls"]["on"]["shown"], doc["controls"]["off"]["shown"]

    assert shown("build") == (True, False, True)
    assert shown("hand") == (False, True, False)


def test_skip_says_it_is_off_for_a_job_that_is_off(home):
    w = World(job("build", start=at("08:45"), on=False), start=local(8))
    conn = saved(home, w)
    doc = pane.document(conn, "build", local(8), LA, live=True)
    assert doc is not None
    assert doc["controls"]["skip"] == {"shown": True, "off": "it is off"}


def test_recent_runs_show_exit_codes_and_link_to_their_output(home):
    w = World(job("build", start=at("08:45")), start=local(8))
    w.to(local(8, 50))
    w.finish("build", exit_code=3)
    conn = saved(home, w)
    (run,) = store.recent_runs(conn, "build", 10)
    (tried,) = store.tries(conn, run.id)
    store.end_try(conn, tried.id, local(8, 50), 3, "failed")  # `saved` wrote exit code 0
    doc = pane.document(conn, "build", local(9), LA, live=True)
    assert doc is not None
    assert doc["runs"] == [
        {
            "id": run.id,
            "day": "Tue Dec 8",
            "span": "8:45 AM to 8:50 AM",
            "symbol": "✕",
            "words": "failed (5m)",
            "exit": "exit code 3",
            "output": f"/runs/{run.id}",
        }
    ]


def test_a_recent_run_that_succeeded_after_a_failed_try_says_the_try_was_earlier(home):
    # As `runs` says it: the exit code is an earlier try's, not the run's.
    w = World(job("build", start=at("08:45")), start=local(8))
    w.to(local(8, 50))
    w.finish("build")
    conn = saved(home, w)
    (run,) = store.recent_runs(conn, "build", 10)
    (first,) = store.tries(conn, run.id)
    store.end_try(conn, first.id, local(8, 47), 1, "failed")  # `saved` wrote exit code 0
    second = store.add_try(conn, run.id, 2, local(8, 48), f"output/{run.id}/try-2.log")
    store.end_try(conn, second, local(8, 50), 0, "succeeded")
    doc = pane.document(conn, "build", local(9), LA, live=True)
    assert doc is not None
    (shown,) = doc["runs"]
    assert (shown["words"], shown["exit"]) == (
        "succeeded (5m)",
        "an earlier try failed: exit code 1",
    )


def test_recent_runs_still_going_or_never_started(home):
    conn = morning_in_the_database(home)

    def first_run(key):
        doc = pane.document(conn, key, local(9, 30), LA, live=True)
        assert doc is not None
        found = doc["runs"][0]
        return found["span"], found["symbol"], found["words"], found["exit"]

    assert first_run("publish") == ("", "⏸", "waiting its turn", "")
    assert first_run("refresh") == ("8:45 AM", "●", "running", "")


def test_only_the_latest_ten_runs_newest_first(home):
    w = World(job("look", start=every("1h")), start=local(0, 30))
    for hour in range(1, 13):  # twelve runs, 1:00 AM to 12:00 PM, five minutes each
        w.to(local(hour, 5))
        w.finish("look")
    conn = saved(home, w)
    doc = pane.document(conn, "look", local(12, 30), LA, live=True)
    assert doc is not None
    newest = [run.id for run in store.recent_runs(conn, "look", 10)]
    assert len(newest) == 10 and [run["id"] for run in doc["runs"]] == newest
    assert [run["span"] for run in doc["runs"]][::9] == [
        "12:00 PM to 12:05 PM",
        "3:00 AM to 3:05 AM",
    ]


def test_todays_changes_are_listed_in_words(home):
    w = World(
        job("build", start=at("08:45", "12:00")), job("load", start=after("build")), start=local(8)
    )
    assert w.request("move", "build", to="10:15") is None  # the 8:45 run
    assert w.request("skip", "build") is None  # the run that starts first: 8:45, now at 10:15
    assert w.request("skip", "load") is None
    conn = saved(home, w)

    def changes(key):
        doc = pane.document(conn, key, local(8), LA, live=True)
        assert doc is not None
        return doc["today"]

    assert changes("build") == [
        "Its 8:45 AM run is moved to 10:15 AM.",
        "Its next run (Tue Dec 8, 10:15 AM) will be skipped.",
    ]
    assert changes("load") == ["Its next run will be skipped."]


def test_a_used_change_is_not_listed(home):
    w = World(job("build", start=at("08:45")), start=local(8))
    assert w.request("move", "build", to="08:15") is None
    w.to(local(8, 20))  # the move made its run
    conn = saved(home, w)
    doc = pane.document(conn, "build", local(8, 20), LA, live=True)
    assert doc is not None and doc["today"] == []


def test_the_runs_a_move_can_take(home):
    w = World(job("build", start=at("08:45", "12:00")), start=local(8))
    assert w.request("move", "build", to="13:00") is None  # the 8:45 run
    conn = saved(home, w)
    doc = pane.document(conn, "build", local(8), LA, live=True)
    assert doc is not None
    assert doc["moves"] == [
        {"from": "12:00", "label": "12:00 PM"},
        {"from": "08:45", "label": "8:45 AM, moved to 1:00 PM"},
    ]
    assert doc["controls"]["move"] == {"shown": True, "off": None}


def test_a_removed_job_still_has_its_pane(home):
    w = World(job("build", start=at("08:45")), job("hand"), start=local(8))
    w.to(local(8, 50))
    conn = saved(home, w)
    removed(conn, "build", local(8, 50))  # its run goes on
    doc = pane.document(conn, "build", local(9), LA, live=True)
    assert doc is not None
    assert (doc["name"], doc["on"]) == ("Build", False)
    assert doc["removed"] == "removed Tue Dec 8, 8:50 AM"
    assert doc["state"] == "● running, no estimate yet"  # as its row on the timeline says
    assert shown(doc) == {"stop"}  # all it can still do
    assert doc["controls"]["stop"] == {"shown": True, "off": None}
    assert doc["controls"]["run_now"] == {"shown": False, "off": None}
    assert doc["rules"] and all("edit" not in line for line in doc["rules"])  # nothing to change
    assert doc["edit"] is None


def test_a_removed_job_says_when_it_was_removed_and_offers_nothing_to_do(home):
    conn = morning_in_the_database(home)
    removed(conn, "build", local(9, 30))  # Build is done for the day
    doc = pane.document(conn, "build", local(9, 31), LA, live=True)
    assert doc is not None
    assert doc["removed"] == "removed Tue Dec 8, 9:30 AM"
    assert shown(doc) == set()
    assert all(control["off"] is None for control in doc["controls"].values())
    assert doc["rules"][0]["label"] == "When" and doc["runs"]  # what it did stays


def test_a_removed_job_has_the_same_controls_as_any_job(home):
    """The page looks each control up by name: a removed job's pane names every one, too."""
    conn = morning_in_the_database(home)
    existing = pane.document(conn, "download", local(9, 30), LA, live=True)
    removed(conn, "build", local(9, 30))
    gone = pane.document(conn, "build", local(9, 31), LA, live=True)
    assert existing is not None and gone is not None
    assert list(gone["controls"]) == list(existing["controls"])


def test_a_removed_job_whose_last_run_failed_has_no_run_again(home):
    w = World(job("build", start=at("08:45")), job("hand"), start=local(8))
    w.to(local(8, 50))
    w.finish("build", exit_code=1)  # no retries: failed
    conn = saved(home, w)
    before = pane.document(conn, "build", local(8, 55), LA, live=True)
    assert before is not None and "rerun" in shown(before)
    removed(conn, "build", local(8, 55))
    doc = pane.document(conn, "build", local(9), LA, live=True)
    assert doc is not None and shown(doc) == set()


def test_a_job_brought_back_has_its_whole_pane_again(home):
    conn = morning_in_the_database(home)
    removed(conn, "build", local(9, 30))
    before = store.load_state(conn, local(9, 40))
    back = store.get_job(conn, "build")
    assert back is not None
    after = replace(before, jobs={**before.jobs, "build": back})
    with db.transaction(conn):
        store.save_state(conn, before, after, local(9, 40))
    doc = pane.document(conn, "build", local(9, 41), LA, live=True)
    assert doc is not None and doc["removed"] is None
    assert shown(doc) >= {"run_now", "skip", "move", "stop"}
    assert all("edit" in line for line in doc["rules"])


# ---------------------------------------------------------------- the routes


def test_an_unknown_job_is_not_found(home):
    morning_in_the_database(home)
    client = client_for(home)
    missing = client.get("/api/jobs/nothing")
    assert missing.status_code == 404
    assert missing.get_json() == {"error": "There is no such job."}
    found = client.get("/api/jobs/publish")
    assert found.status_code == 200 and found.get_json()["key"] == "publish"


def test_the_routes_know_whether_the_scheduler_runs(home):
    conn = morning_in_the_database(home)
    client = client_for(home)
    run_now = {"kind": "run_now", "job": "build", "args": {"with_followers": True}}
    assert client.get("/api/jobs/build").get_json()["controls"]["run_now"]["off"] == rules.NOT_LIVE
    assert post(client, "/api/preview", run_now).get_json() == {
        "refusal": rules.NOT_LIVE,
        "mistakes": [rules.NOT_LIVE],
        "lines": [],
    }
    store.beat(conn, "scheduler", 1, local(9, 29, 30), started_at=local(9, 29, 30))
    assert client.get("/api/jobs/build").get_json()["controls"]["run_now"]["off"] is None
    lines = post(client, "/api/preview", run_now).get_json()["lines"]
    assert lines[0] == "Build will be asked to run now, and then the jobs that start after it."


NOT_SENT = [
    {"kind": "shutdown", "job": "publish", "args": {}},
    {"kind": "load_jobs", "job": "publish", "args": {}},
    {"kind": "nonsense", "job": "publish", "args": {}},
    {"kind": "skip", "job": "publish", "args": {"to": "10:00"}},  # skip takes no time
    {"kind": "run_now", "job": "build", "args": {"with_followers": "yes"}},
    {"kind": "move", "job": "download", "args": {"to": 1300}},
    {"kind": "move", "job": "download", "args": {"to": "13:00", "from": None}},
    {"kind": "skip", "job": 5, "args": {}},
    {"kind": "skip", "args": {}},
    {"kind": "skip", "job": "publish", "args": ["to"]},
    {"kind": "skip", "job": "publish", "args": {}, "more": True},
    ["skip", "publish"],
    "skip publish",
    None,
]


@pytest.mark.parametrize("body", NOT_SENT)
def test_only_the_six_controls_can_be_sent(home, body):
    conn = morning_in_the_database(home)
    client = client_for(home)
    for path in ("/api/preview", "/api/requests"):
        answer = post(client, path, body)
        assert answer.status_code == 400, path
        assert isinstance(answer.get_json()["error"], str)
    assert requests_made(conn) == 0


def test_a_body_that_is_not_json_is_refused(home):
    conn = morning_in_the_database(home)
    client = client_for(home)
    for path in ("/api/preview", "/api/requests"):
        answer = client.post(
            path, data="kind=skip&job=publish", headers={TOKEN_HEADER: TOKEN, "Origin": ORIGIN}
        )
        assert answer.status_code == 400
    assert requests_made(conn) == 0


def test_the_routes_that_act_need_the_token(home):
    conn = morning_in_the_database(home)
    client = client_for(home)
    body = {"kind": "skip", "job": "publish", "args": {}}
    for path in ("/api/preview", "/api/requests"):
        assert client.post(path, json=body, headers={"Origin": ORIGIN}).status_code == 403
    assert requests_made(conn) == 0


def test_run_now_with_a_scheduler_running(home, tmp_path):
    loaded(home, tmp_path)
    client = client_for(home, SystemClock())
    body = {"kind": "run_now", "job": "vendor-load", "args": {}}
    with a_scheduler(home):  # a real scheduler in a child process
        answer = post(client, "/api/requests", body)
        # Let the run it made end, so nothing it started is still going when the test ends.
        wait_until(lambda: state_of(home, "vendor-load") in ("failed", "succeeded"))
    assert answer.get_json() == {"outcome": "done", "lines": ["Vendor load is starting."]}


def test_move_with_a_time_from_the_page(home):
    morning_in_the_database(home)
    client = client_for(home)
    moved = post(
        client, "/api/requests", {"kind": "move", "job": "download", "args": {"to": "13:00"}}
    )
    assert moved.get_json() == {
        "outcome": "done",
        "lines": ["Today's 12:00 PM run of Download moves to 1:00 PM."],
    }
    late = post(
        client, "/api/requests", {"kind": "move", "job": "download", "args": {"to": "25:00"}}
    )
    assert late.get_json() == {
        "outcome": "refused",
        "lines": ['Not done: "25:00" is not a time; use HH:MM.'],
    }


def test_a_request_nobody_picks_up_is_saved(home, monkeypatch):
    morning_in_the_database(home).close()
    client = client_for(home)
    monkeypatch.setattr(app, "PAGE_WAIT_S", 0.2)
    lock = Lock.acquire(paths.lock_file(home))  # a scheduler that never answers
    assert lock is not None
    try:
        saved_ = post(client, "/api/requests", {"kind": "skip", "job": "download", "args": {}})
    finally:
        lock.release()
    assert saved_.get_json() == {
        "outcome": "new",
        "lines": ["Saved. The scheduler has not picked it up yet."],
    }


def test_move_with_a_from_time_from_the_page(home):
    conn = morning_in_the_database(home)
    client = client_for(home)
    moved = post(
        client,
        "/api/requests",
        {"kind": "move", "job": "download", "args": {"from": "18:00", "to": "19:00"}},
    )
    assert moved.get_json() == {
        "outcome": "done",
        "lines": ["Today's 6:00 PM run of Download moves to 7:00 PM."],
    }
    after = [c for c in store.load_state(conn, local(9, 30)).changes if c.kind == "move"]
    assert [(c.slot, c.new_due_at) for c in after] == [(local(18), local(19))]  # not the 12:00 run


# ---------------------------------------------------------------- a drag (Task 20)

MOMENT = "a moment written as YYYY-MM-DDTHH:MM:SSZ"


def t(*hour_minute, **day):
    return to_text(local(*hour_minute, **day))


def a_drag_client(home):
    """At 8:10 a is running, b is at 10:00 and c starts after b: the database and a client whose
    clock says 8:10."""
    w = World(
        job("a", start=at("08:00")),
        job("b", start=at("10:00")),
        job("c", start=after("b")),
        start=local(7),
    )
    w.to(local(8, 10))
    conn = saved(home, w, {"a": 3600, "b": 600, "c": 60})
    return conn, client_for(home, FakeClock(local(8, 10)))


def planned_marks(doc, key):
    (row,) = [row for row in doc["rows"] if row["key"] == key]
    return [(m["start"], m["end"]) for p in row["pieces"] for m in p["marks"]]


def drag(kind, key, from_at, to_at):
    return {"kind": kind, "job": key, "args": {"from_at": from_at, "to_at": to_at}}


def test_a_preview_of_a_drag_carries_the_day_as_it_would_be(home):
    conn, client = a_drag_client(home)
    asked = post(client, "/api/preview", drag("move", "b", t(10), t(11))).get_json()
    assert asked["refusal"] is None and asked["mistakes"] == []
    assert asked["lines"] == [
        "Today's 10:00 AM run of B moves to 11:00 AM.",
        "C moves from about 10:10 AM to about 11:10 AM.",
    ]
    assert asked["to_label"] == "11:00 AM"
    assert asked["question"] == "Move B from 10:00 AM to 11:00 AM?"
    assert planned_marks(asked["day"], "c") == [(t(11, 10), t(11, 11))]
    assert asked["day"]["boot"] == "test"
    assert requests_made(conn) == 0 and store.load_state(conn, local(8, 10)).changes == ()

    past = post(client, "/api/preview", drag("move", "b", t(10), t(8))).get_json()
    assert past == {
        "refusal": "that time has already passed",
        "mistakes": ["that time has already passed"],
        "lines": [],
        "day": None,
        "to_label": "8:00 AM",
        "question": None,
    }


def test_the_question_names_the_run_where_it_is_drawn(home):
    """A run moved today to 11:00 is dragged from 11:00, though its slot is 10:00."""
    conn, client = a_drag_client(home)
    moved = {"kind": "move", "job": "b", "args": {"from": "10:00", "to": "11:00"}}
    assert post(client, "/api/requests", moved).get_json()["outcome"] == "done"
    asked = post(client, "/api/preview", drag("move", "b", t(10), t(12))).get_json()
    assert (asked["refusal"], asked["question"]) == (None, "Move B from 11:00 AM to 12:00 PM?")


def test_a_preview_of_from_now_on_carries_the_day_as_it_would_be(home):
    conn, client = a_drag_client(home)
    asked = post(client, "/api/preview", drag("retime", "b", t(10), t(11, 15))).get_json()
    assert asked["refusal"] is None and "warning" not in asked
    assert asked["lines"] == [
        "B will be saved.",
        "B moves from about 10:00 AM to about 11:15 AM.",
        "C moves from about 10:10 AM to about 11:25 AM.",
    ]
    assert asked["to_label"] == "11:15 AM"
    assert asked["question"] == "Move B from 10:00 AM to 11:15 AM?"
    assert planned_marks(asked["day"], "b") == [(t(11, 15), t(11, 25))]
    assert requests_made(conn) == 0


def test_a_move_with_clock_times_carries_no_day(home):
    """The pane's Move dialog asks with clock times, and needs no document each time."""
    _, client = a_drag_client(home)
    body = {"kind": "move", "job": "b", "args": {"from": "10:00", "to": "11:00"}}
    asked = post(client, "/api/preview", body).get_json()
    assert asked["refusal"] is None
    assert not asked.keys() & {"day", "to_label", "question"}


def test_a_drag_the_page_refuses_before_the_rules(home):
    """A moment of another day is refused by the page: `move` takes clock times for today."""
    conn, client = a_drag_client(home)
    tomorrow = to_text(local(11, day=WED))
    asked = post(client, "/api/preview", drag("move", "b", t(10), tomorrow)).get_json()
    assert asked == {
        "refusal": "it can only be moved within today",
        "mistakes": ["it can only be moved within today"],
        "lines": [],
        "day": None,
        "to_label": "11:00 AM",
        "question": None,
    }
    sent = post(client, "/api/requests", drag("move", "b", t(10), tomorrow)).get_json()
    assert sent == {"outcome": "refused", "lines": ["Not done: it can only be moved within today."]}
    assert requests_made(conn) == 0


def test_a_drag_is_sent_as_a_move(home):
    conn, client = a_drag_client(home)
    sent = post(client, "/api/requests", drag("move", "b", t(10), t(11))).get_json()
    assert sent == {"outcome": "done", "lines": ["Today's 10:00 AM run of B moves to 11:00 AM."]}
    moves = [c for c in store.load_state(conn, local(8, 10)).changes if c.kind == "move"]
    assert [(c.slot, c.new_due_at) for c in moves] == [(local(10), local(11))]
    kinds = [row[0] for row in conn.execute("SELECT kind FROM requests")]
    assert kinds == ["move"]


def test_a_drag_of_no_job_is_refused_by_the_rules(home):
    _, client = a_drag_client(home)
    nope = 'there is no job called "nope"'
    asked = post(client, "/api/preview", drag("move", "nope", t(10), t(11))).get_json()
    assert (asked["refusal"], asked["day"], asked["to_label"]) == (nope, None, "11:00 AM")
    sent = post(client, "/api/requests", drag("move", "nope", t(10), t(11))).get_json()
    assert sent == {"outcome": "refused", "lines": [f"Not done: {nope}."]}
    retimed = post(client, "/api/requests", drag("retime", "nope", t(10), t(11))).get_json()
    assert retimed == {"outcome": "refused", "lines": [f"Not done: {nope}."]}


def test_retime_is_sent_as_a_saved_job(home):
    conn, client = a_drag_client(home)
    sent = post(client, "/api/requests", drag("retime", "b", t(10), t(11, 15))).get_json()
    assert sent == {"outcome": "done", "lines": ["B is saved."]}
    kinds = [row[0] for row in conn.execute("SELECT kind FROM requests")]
    assert kinds == ["save_job"]  # the scheduler never sees a retime
    found = store.load_state(conn, local(8, 10)).jobs["b"]
    assert (found.start, found.on, found.changed_on_page) == (at("11:15"), True, True)


def test_a_retime_the_rules_refuse_is_not_sent(home):
    conn, client = a_drag_client(home)
    sent = post(client, "/api/requests", drag("retime", "c", t(10), t(11))).get_json()
    assert sent == {
        "outcome": "refused",
        "lines": ["Not done: it starts after another job, so it has no time of its own."],
    }
    asked = post(client, "/api/preview", drag("retime", "b", t(9), t(11))).get_json()
    assert (asked["refusal"], asked["day"], asked["to_label"]) == (
        "it has no run at that time",
        None,
        "11:00 AM",
    )
    assert requests_made(conn) == 0


@pytest.mark.parametrize(
    "args, error",
    [
        (
            {"from": "10:00", "to_at": "2026-12-08T19:00:00Z"},
            'A move takes "from" and "to", or "from_at" and "to_at", never a mix.',
        ),
        (
            {"from_at": "2026-12-08T18:00:00Z", "to": "11:00"},
            'A move takes "from" and "to", or "from_at" and "to_at", never a mix.',
        ),
        ({"to_at": "2026-12-08T19:00:00Z"}, 'move needs both "from_at" and "to_at".'),
        ({"from_at": "2026-12-08T18:00:00Z"}, 'move needs both "from_at" and "to_at".'),
        ({"from_at": "10:00", "to_at": "2026-12-08T19:00:00Z"}, f"from_at must be {MOMENT}."),
        ({"from_at": "2026-12-08T18:00:00Z", "to_at": 1900}, f"to_at must be {MOMENT}."),
        # Text a moment is read from, but the PC cannot show it in its own time.
        (
            {"from_at": "0001-01-01T00:00:00Z", "to_at": "2026-12-08T19:00:00Z"},
            f"from_at must be {MOMENT}.",
        ),
        (
            {"from_at": "2026-12-08T18:00:00Z", "to_at": "0001-01-01T00:00:00Z"},
            f"to_at must be {MOMENT}.",
        ),
    ],
)
def test_a_move_by_moments_is_checked_for_its_shape(home, args, error):
    conn, client = a_drag_client(home)
    for path in ("/api/preview", "/api/requests"):
        answer = post(client, path, {"kind": "move", "job": "b", "args": args})
        assert (answer.status_code, answer.get_json()) == (400, {"error": error}), path
    assert requests_made(conn) == 0


@pytest.mark.parametrize(
    "args, error",
    [
        ({"from_at": "2026-12-08T18:00:00Z"}, 'retime needs both "from_at" and "to_at".'),
        ({}, 'retime needs both "from_at" and "to_at".'),
        ({"from": "10:00"}, 'retime needs both "from" and "to".'),
        ({"to": "11:00"}, 'retime needs both "from" and "to".'),
        (
            {"from": "10:00", "to_at": "2026-12-08T19:00:00Z"},
            'A retime takes "from" and "to", or "from_at" and "to_at", never a mix.',
        ),
        ({"from": 10, "to": "11:00"}, "from must be a time written as HH:MM."),
        ({"from_at": "2026-12-08T18:00:00Z", "to_at": "tomorrow"}, f"to_at must be {MOMENT}."),
        # More than 400 days from now: the page never sends it, and near year 9999 the rules'
        # own times on that day could not be worked out.
        (
            {"from_at": "2026-12-08T18:00:00Z", "to_at": "9999-12-31T23:00:00Z"},
            f"to_at must be {MOMENT}.",
        ),
        (
            {"from_at": "2026-12-08T18:00:00Z", "to_at": "2028-01-13T18:00:00Z"},
            f"to_at must be {MOMENT}.",
        ),
        (
            {"from_at": "2025-11-02T18:00:00Z", "to_at": "2026-12-08T19:00:00Z"},
            f"from_at must be {MOMENT}.",
        ),
        (
            {"from": "10:00", "to": "11:00", "with_followers": True},
            'retime takes no argument "with_followers".',
        ),
    ],
)
def test_a_retime_is_checked_for_its_shape(home, args, error):
    conn, client = a_drag_client(home)
    for path in ("/api/preview", "/api/requests"):
        answer = post(client, path, {"kind": "retime", "job": "b", "args": args})
        assert (answer.status_code, answer.get_json()) == (400, {"error": error}), path
    assert requests_made(conn) == 0


# ---------------------------------------------------------------- from now on with clock times


def by_clock(key, from_, to):
    """From now on as the pane's Move dialog asks for it, with clock times."""
    return {"kind": "retime", "job": key, "args": {"from": from_, "to": to}}


def test_from_now_on_with_clock_times_is_previewed_with_no_day(home):
    conn, client = a_drag_client(home)
    asked = post(client, "/api/preview", by_clock("b", "10:00", "11:15")).get_json()
    assert asked == {
        "refusal": None,
        "mistakes": [],
        "lines": [
            "B will be saved.",
            "B moves from about 10:00 AM to about 11:15 AM.",
            "C moves from about 10:10 AM to about 11:25 AM.",
        ],
    }
    assert requests_made(conn) == 0


def test_from_now_on_with_clock_times_is_sent_as_a_saved_job(home):
    conn, client = a_drag_client(home)
    sent = post(client, "/api/requests", by_clock("b", "10:00", "11:15")).get_json()
    assert sent == {"outcome": "done", "lines": ["B is saved."]}
    kinds = [row[0] for row in conn.execute("SELECT kind FROM requests")]
    assert kinds == ["save_job"]
    found = store.load_state(conn, local(8, 10)).jobs["b"]
    assert (found.start, found.on) == (at("11:15"), True)


@pytest.mark.parametrize(
    "from_, to, reason",
    [
        ("10:00", "25:00", '"25:00" is not a time; use HH:MM'),
        ("noon", "11:00", '"noon" is not a time; use HH:MM'),
        ("09:00", "11:00", "it has no run at that time"),
        ("10:00", "08:00", "that time has already passed"),
    ],
)
def test_from_now_on_with_clock_times_is_refused_in_the_rules_words(home, from_, to, reason):
    conn, client = a_drag_client(home)
    asked = post(client, "/api/preview", by_clock("b", from_, to)).get_json()
    assert asked == {"refusal": reason, "mistakes": [reason], "lines": []}
    sent = post(client, "/api/requests", by_clock("b", from_, to)).get_json()
    assert sent == {"outcome": "refused", "lines": [f"Not done: {reason}."]}
    assert requests_made(conn) == 0


def test_a_time_typed_for_from_now_on_is_saved_as_typed(home):
    """On a made-up spring-forward day in LA 02:30 does not exist: today its run would be at 3:00,
    but the job is saved at 02:30, as typed."""
    spring = date(2027, 3, 14)
    w = World(job("a", start=at("04:00")), start=local(0, day=spring))
    w.to(local(1, day=spring))
    conn = saved(home, w, {"a": 60})
    client = client_for(home, FakeClock(local(1, day=spring)))
    sent = post(client, "/api/requests", by_clock("a", "04:00", "02:30")).get_json()
    assert sent == {"outcome": "done", "lines": ["A is saved."]}
    assert store.load_state(conn, local(1, day=spring)).jobs["a"].start == at("02:30")


def test_from_now_on_for_a_job_that_repeats_says_why_not(home):
    w = World(job("d", start=every("6h")), start=local(7))
    w.to(local(8, 10))
    conn = saved(home, w, {"d": 60})
    client = client_for(home, FakeClock(local(8, 10)))
    asked = post(client, "/api/preview", by_clock("d", "12:00", "13:00")).get_json()
    assert asked["refusal"] == "it repeats, so it has no set time to change"
    assert requests_made(conn) == 0


def test_a_drag_into_the_second_of_a_repeated_hour_is_refused_by_the_preview(home):
    """On the night the clocks go back, a drop at the second 1:15 AM would be moved to the first."""
    fall = date(2026, 11, 1)
    w = World(job("b", start=at("01:00")), start=local(0, day=fall))
    w.to(local(0, 50, day=fall))
    saved(home, w, {"b": 600})
    client = client_for(home, FakeClock(local(0, 50, day=fall)))
    second = "2026-11-01T09:15:00Z"
    asked = post(client, "/api/preview", drag("move", "b", t(1, day=fall), second)).get_json()
    assert asked["refusal"] == "that time comes twice today, and a drag can only choose the first"
    assert asked["day"] is None


# ---------------------------------------------------------------- stored secrets


def a_job_with_secrets(home, secrets):
    conn = saved(home, World(job("report", name="Report refresh", secrets=secrets), start=local(7)))
    store.put_stored_secret(
        conn,
        stored_secrets.Secret("report-token", True, r"C:\work\reports\.env", "REPORT_TOKEN"),
    )
    return conn


def runs_line(doc):
    return next(line for line in doc["rules"] if line["label"] == "Runs")


def test_the_runs_line_of_a_sql_export(home, tmp_path):
    export = SqlExport("warehouse", "select 1", str(tmp_path), "orders_{date}.csv")
    conn = saved(home, World(job("orders", command="", folder="", sql=export), start=local(8)))
    doc = pane.document(conn, "orders", local(8), LA, live=True)
    assert doc is not None
    assert without_edit([runs_line(doc)]) == [
        {
            "label": "Runs",
            "text": "a SQL export on warehouse",
            "more": f"saved to {os.path.join(str(tmp_path), 'orders_{date}.csv')}",
        }
    ]
    assert runs_line(doc)["edit"] == "/jobs/orders/edit#runs"


def test_the_waits_for_line_of_a_query_check(home):
    check = Check(
        "", every_s=300, up_to_s=2700, then="skip", connection="warehouse", query="select 1"
    )
    conn = saved(home, World(job("orders", waits_for=check), start=local(8)))
    doc = pane.document(conn, "orders", local(8), LA, live=True)
    assert doc is not None
    waits = next(line for line in doc["rules"] if line["label"] == "Waits for")
    assert waits["text"] == (
        "a query on warehouse, asked every 5m for up to 45m, then it is skipped"
    )
    assert waits["edit"] == "/jobs/orders/edit#check"


def test_the_runs_line_names_the_jobs_secrets(home):
    conn = a_job_with_secrets(home, {"REPORT_TOKEN": "report-token"})
    doc = pane.document(conn, "report", local(9), LA, live=True)
    assert doc is not None
    assert runs_line(doc)["more"] == "in ., with the stored secret report-token as REPORT_TOKEN"
    many = {"A": "a", "B": "b", "C": "c"}
    conn = a_job_with_secrets(home, many)
    doc = pane.document(conn, "report", local(9), LA, live=True)
    assert doc is not None
    assert runs_line(doc)["more"] == "in ., with the stored secrets a as A, b as B and c as C"


def test_a_jobs_fallback_sentence_is_on_its_pane(home):
    conn = a_job_with_secrets(home, {"REPORT_TOKEN": "report-token"})
    one = stored_secrets.Given(
        "REPORT_TOKEN", "report-token", stored_secrets.FILE, "it has no kept copy here", "line"
    )
    store.record_secret_uses(conn, "report", [one], local(8, 45), None)
    doc = pane.document(conn, "report", local(9), LA, live=True)
    assert doc is not None
    assert doc["secrets"] == [
        "Report refresh did not get the kept copy of report-token when it last started "
        "(Tue Dec 8, 8:45 AM); it used the file."
    ]


def test_a_job_without_secrets_has_none_on_its_pane(home):
    conn = morning_in_the_database(home)
    doc = pane.document(conn, "publish", local(9, 30), LA, live=True)
    assert doc is not None
    assert doc["secrets"] == []
    assert "stored secret" not in runs_line(doc)["more"]
