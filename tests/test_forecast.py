import copy
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from cats_eye import db, forecast, rules, store
from cats_eye.model import ACTIVE, Check, Every, Job, Run, RunState, State
from tests.builders import LA, World, after, at, every, job, local

# ---------------------------------------------------------------- usual length


@pytest.mark.parametrize(
    "lengths, estimate, usual",
    [
        ([100, 300, 200], None, 200),  # the middle value
        ([100, 200, 300, 400], None, 250),
        ([60] * 10 + [9000], None, 60),  # only the newest 10 count; the list is newest first
        ([], 2400, 2400),  # the owner's estimate until there is history
        ([120], 2400, 120),
        ([], None, None),
        ([100, 201], None, 150),  # the mean of the two middle values, in whole seconds
    ],
)
def test_usual_length(lengths, estimate, usual):
    assert forecast.usual_length(lengths, estimate) == usual


# ---------------------------------------------------------------- the plan, from the brief

MIN = 60
JOBS = (
    job("build", start=at("05:30")),
    job("refresh", start=at("08:45"), shares=("bi-token",)),
    job("publish", start=at("09:00"), shares=("bi-token",)),
    job("download", start=every("6h", until_success=True), not_yet=frozenset({75})),
    job("load", start=after("download")),
    job("report", start=after("publish")),
)
USUAL = {
    "build": 42 * MIN,
    "refresh": 77 * MIN,
    "publish": 2 * MIN,
    "download": 1 * MIN,
    "load": 5 * MIN,
    "report": None,
}


def morning() -> World:
    """9:30: build is done, refresh is running, publish waits its turn."""
    w = World(*JOBS, start=local(5))
    w.to(local(6, 1))
    w.finish("download", exit_code=75)  # looked at 6:00 for a minute: not yet
    w.to(local(6, 12))
    w.finish("build")  # 5:30 to 6:12
    w.to(local(9, 30))
    return w


def test_the_plan_for_the_rest_of_the_day():
    w = morning()
    plan = {
        (i.job_key, i.start): i
        for i in forecast.plan(w.state, local(9, 30), local(23, 59), LA, USUAL)
    }
    refresh, publish = plan["refresh", local(8, 45)], plan["publish", local(10, 2)]
    assert (refresh.state, refresh.end, refresh.note) == ("running", local(10, 2), "")
    assert (publish.state, publish.end, publish.note) == ("planned", local(10, 4), "waits its turn")
    assert [(i.state, i.end) for k, i in plan.items() if k[0] == "download"] == [
        ("planned", local(12, 1)),
        ("planned", local(18, 1)),
    ]
    assert plan["load", None].note == "after Download"  # a watcher is assumed to say "not yet"
    assert (plan["report", local(10, 4)].end, plan["report", local(10, 4)].note) == (
        None,
        "no estimate yet",
    )


def test_running_longer_than_usual():
    w = morning()
    (refresh,) = [
        i
        for i in forecast.plan(w.state, local(10, 30), local(23, 59), LA, USUAL)
        if i.job_key == "refresh"
    ]
    assert (refresh.end, refresh.note) == (local(10, 31), "running longer than usual")


def test_a_job_with_no_estimate_hides_the_times_of_what_waits_on_it():
    w = World(
        job("a", start=at("08:00"), shares=("t",)),
        job("b", start=at("08:05"), shares=("t",)),
        job("c", start=after("a")),
        start=local(7),
    )
    plan = {
        i.job_key: i
        for i in forecast.plan(w.state, local(7), local(23, 59), LA, {"a": None, "b": 60, "c": 60})
    }
    assert (plan["a"].start, plan["a"].end, plan["a"].note) == (local(8), None, "no estimate yet")
    assert (plan["b"].start, plan["b"].note) == (None, "waits its turn") and (
        plan["c"].start,
        plan["c"].note,
    ) == (None, "after A")


def test_a_job_waiting_on_a_check_is_planned_at_its_due_time():
    w = World(job("a", start=at("08:45"), waits_for=Check("ready")), start=local(7))
    (item,) = forecast.plan(w.state, local(7), local(23, 59), LA, {"a": 600})
    assert (item.start, item.end, item.state) == (local(8, 45), local(8, 55), "planned")


def test_the_plan_does_not_change_the_state_it_is_given():
    w = morning()
    before = copy.deepcopy(w.state)  # a copy: the state's jobs are a dict that could change
    forecast.plan(w.state, local(9, 30), local(23, 59), LA, USUAL)
    assert w.state == before


def test_the_day_goes_the_way_the_plan_said():
    # the anti-goal: a plan the scheduler would not follow
    usual = {**USUAL, "report": 3 * MIN}
    w = World(*JOBS, start=local(5))
    planned = [
        (i.job_key, i.start, i.end)
        for i in forecast.plan(w.state, local(5), local(23, 59), LA, usual)
        if i.start
    ]
    # end each run after exactly its usual length; watchers say "not yet"
    happened = live_the_day(w, usual, until=local(23, 59))
    assert planned == happened


# ---------------------------------------------------------------- the plan, more cases


def test_the_day_goes_the_way_the_plan_said_with_a_chain_a_shared_thing_and_a_move():
    jobs = (
        job("extract", start=at("07:00")),
        job("transform", start=after("extract"), shares=("db",)),
        job("backup", start=at("07:40", "13:00"), shares=("db",)),
        job("mail", start=at("09:00")),
    )
    usual = {"extract": 30 * MIN, "transform": 20 * MIN, "backup": 15 * MIN, "mail": 5 * MIN}
    w = World(*jobs, start=local(6))
    assert w.request("move", "mail", to="10:15") is None
    items = forecast.plan(w.state, local(6), local(23, 59), LA, usual)
    assert [(i.job_key, i.start, i.end, i.note) for i in items] == [
        ("extract", local(7), local(7, 30), ""),
        ("transform", local(7, 30), local(7, 50), ""),  # after extract
        ("backup", local(7, 50), local(8, 5), "waits its turn"),  # due 7:40; transform has db
        ("mail", local(10, 15), local(10, 20), ""),  # moved from 9:00
        ("backup", local(13), local(13, 15), ""),
    ]
    planned = [(i.job_key, i.start, i.end) for i in items if i.start]
    assert planned == live_the_day(w, usual, until=local(23, 59))


def test_a_run_that_ends_at_a_due_time_ends_before_that_moments_tick():
    jobs = (
        job("extract", start=at("07:00")),
        job("copy", start=after("extract"), shares=("db",)),
        job("export", start=at("07:30"), shares=("db",)),
    )
    usual = {"extract": 30 * MIN, "copy": 10 * MIN, "export": 10 * MIN}
    w = World(*jobs, start=local(6))
    items = forecast.plan(w.state, local(6), local(23, 59), LA, usual)
    # Both are due at 7:30, so Copy goes first by name. Had the 7:30 tick come before extract
    # ended, Export would have started alone at 7:30.
    assert [(i.job_key, i.start, i.note) for i in items] == [
        ("extract", local(7), ""),
        ("copy", local(7, 30), ""),
        ("export", local(7, 40), "waits its turn"),
    ]
    planned = [(i.job_key, i.start, i.end) for i in items]
    assert planned == live_the_day(w, usual, until=local(23, 59))


def test_runs_that_end_at_one_moment_all_end_before_its_tick():
    jobs = (
        job("first", start=at("07:50")),
        job("second", start=at("07:50")),
        job("zed", start=after("first"), shares=("t",)),
        job("alpha", start=after("second"), shares=("t",)),
    )
    usual = {"first": 10 * MIN, "second": 10 * MIN, "zed": 10 * MIN, "alpha": 10 * MIN}
    w = World(*jobs, start=local(7))
    items = forecast.plan(w.state, local(7), local(23, 59), LA, usual)
    # Both end at 8:00, so Alpha and Zed are both due at 8:00 and Alpha goes first by name. Had
    # First ended and the rules ticked before Second ended, Zed would have gone first.
    assert [(i.job_key, i.start, i.note) for i in items] == [
        ("first", local(7, 50), ""),
        ("second", local(7, 50), ""),
        ("alpha", local(8), ""),
        ("zed", local(8, 10), "waits its turn"),
    ]
    planned = [(i.job_key, i.start, i.end) for i in items]
    assert planned == live_the_day(w, usual, until=local(23, 59))


def test_a_job_after_one_that_has_run_for_the_day_has_no_item():
    w = World(job("build", start=at("05:30")), job("report", start=after("build")), start=local(5))
    w.to(local(6, 12))
    w.finish("build")  # 5:30 to 6:12
    w.to(local(6, 20))
    w.finish("report")  # 6:12 to 6:20: it will not run again today
    w.to(local(9, 30))
    assert (
        forecast.plan(w.state, local(9, 30), local(23, 59), LA, {"build": 60, "report": 60}) == []
    )


def test_a_job_after_one_that_is_off_or_runs_by_hand_has_no_item():
    w = World(
        job("off", start=at("10:00"), on=False),
        job("after-off", start=after("off")),
        job("by-hand"),
        job("after-by-hand", start=after("by-hand")),
        start=local(7),
    )
    assert forecast.plan(w.state, local(7), local(23, 59), LA, {}) == []


def test_a_job_after_a_run_whose_job_was_turned_off_has_no_item():
    w = World(job("a", start=at("08:00")), job("next", start=after("a")), start=local(7))
    w.to(local(8))
    w.request("off", "a")
    plan = forecast.plan(w.state, local(8), local(23, 59), LA, {})  # a has no estimate
    assert [i.job_key for i in plan] == ["a"]


def test_after_items_go_down_the_chain():
    w = World(
        job("a", start=at("08:00")),
        job("c", start=after("a")),
        job("d", start=after("c")),
        start=local(7),
    )
    plan = {
        i.job_key: i
        for i in forecast.plan(w.state, local(7), local(23, 59), LA, {"c": 60, "d": 60})
    }
    assert (plan["c"].start, plan["c"].note) == (None, "after A")  # A has no estimate
    assert (plan["d"].start, plan["d"].note) == (None, "after C")  # C has no time either


def test_a_run_past_its_time_limit_times_out_in_the_plan():
    jobs = (
        job("a", start=at("08:00"), too_long_s=3600),
        job("b", start=after("a")),  # only if it succeeded
        job("c", start=after("a", either_way=True)),
    )
    usual = {"a": 2 * 60 * MIN, "b": 10 * MIN, "c": 10 * MIN}
    w = World(*jobs, start=local(7))
    items = forecast.plan(w.state, local(7), local(23, 59), LA, usual)
    expected = [
        ("a", "planned", local(8), local(9), ""),  # stopped at its limit, not at its estimate
        ("c", "planned", local(9), local(9, 10), ""),
        ("b", "skipped", None, None, "A timed out"),
    ]
    assert [(i.job_key, i.state, i.start, i.end, i.note) for i in items] == expected
    planned = [(i.job_key, i.start, i.end) for i in items if i.start]
    assert planned == live_the_day(w, usual, until=local(23, 59))


def test_a_job_with_no_usual_length_is_planned_to_end_by_its_time_limit():
    w = World(
        job("a", start=at("08:00"), shares=("warehouse",), too_long_s=3600),
        job("b", start=every("30m", start="08:30"), shares=("warehouse",)),
        start=local(7),
    )
    usual = {"a": None, "b": 60}
    items = forecast.plan(w.state, local(7), local(11), LA, usual)
    a = [i for i in items if i.job_key == "a"]
    assert [(i.start, i.end, i.note) for i in a] == [(local(8), local(9), "no estimate yet")]
    b = [i for i in items if i.job_key == "b"]
    # B's 8:30 run waits for A and starts when A ends at 9:00, so the rules skip B's 9:00 slot,
    # which finds it still busy (as with a known length). Nothing later is skipped: A is not
    # planned to run all day.
    assert [(i.state, i.slot) for i in b if i.state == "skipped"] == [("skipped", local(9))]
    assert {i.start for i in b if i.state == "planned"} >= {local(9), local(9, 30), local(10)}


def test_the_jobs_after_a_job_with_only_a_time_limit_are_not_planned_as_skipped():
    """With no usual length, A is planned to end at its limit as a run ends in the plan, with its
    expected exit code: the scheduler does not know A will time out, so neither does the plan.
    The jobs after it show the latest time they can start."""
    w = World(
        job("a", start=at("08:00"), too_long_s=3600),
        job("b", start=after("a")),
        job("c", start=after("b")),
        start=local(7),
    )
    usual = {"a": None, "b": 10 * MIN, "c": 10 * MIN}
    items = forecast.plan(w.state, local(7), local(23, 59), LA, usual)
    assert [(i.job_key, i.state, i.start, i.end, i.note) for i in items] == [
        ("a", "planned", local(8), local(9), "no estimate yet"),
        ("b", "planned", local(9), local(9, 10), ""),
        ("c", "planned", local(9, 10), local(9, 20), ""),
    ]


@pytest.mark.parametrize("now", [local(7), local(8, 1)], ids=["before it starts", "while it runs"])
def test_a_job_with_only_a_time_limit_has_its_own_later_runs_planned(now):
    """Note 6.3: the plan does not skip a later run of a job only because an earlier run of the
    same job has no length to go on, even when that run is planned to end at its time limit."""
    w = World(job("vendor", start=every("15m", start="08:00"), too_long_s=3600), start=local(7))
    w.to(now)
    items = forecast.plan(w.state, now, local(10), LA, {"vendor": None})
    assert [i for i in items if i.state == "skipped"] == []
    planned = {i.due: (i.state, i.start, i.note) for i in items if i.due and i.due > local(8)}
    for due in (local(8, 15), local(8, 30), local(8, 45), local(9, 15)):
        assert planned[due] == ("planned", due, "no estimate yet")


def test_a_real_try_with_no_usual_length_past_its_limit_is_not_longer_than_usual():
    w = World(job("a", start=at("08:00"), too_long_s=3600), start=local(7))
    w.to(local(9, 30))
    (item,) = forecast.plan(w.state, local(9, 30), local(23, 59), LA, {"a": None})
    assert (item.state, item.note) == ("running", "no estimate yet")


def test_a_real_run_past_its_time_limit_times_out_in_the_plan():
    w = World(
        job("a", start=at("08:00"), too_long_s=3600), job("b", start=after("a")), start=local(7)
    )
    w.to(local(8, 30))
    items = forecast.plan(w.state, local(8, 30), local(23, 59), LA, {"a": 2 * 60 * MIN, "b": 60})
    assert [(i.job_key, i.state, i.start, i.end, i.note) for i in items] == [
        ("a", "running", local(8), local(9), ""),
        ("b", "skipped", None, None, "A timed out"),
    ]


def test_the_plan_for_a_state_with_nothing_in_it_is_empty():
    assert forecast.plan(World(start=local(7)).state, local(7), local(23, 59), LA, {}) == []


def test_a_job_that_is_off_has_no_item():
    w = World(
        job("a", start=at("10:00"), on=False),
        job("b", start=after("a"), on=False),
        job("c", start=at("11:00")),
        start=local(7),
    )
    items = forecast.plan(w.state, local(7), local(23, 59), LA, {"a": 60, "b": 60, "c": 60})
    assert [i.job_key for i in items] == ["c"]


def test_a_move_and_a_skip_made_for_today_show_in_the_plan():
    w = World(
        job("build", start=at("08:45")), job("publish", start=at("09:00", "15:00")), start=local(7)
    )
    assert w.request("move", "build", to="10:30") is None
    assert w.request("skip", "publish") is None  # the 9:00 run
    items = forecast.plan(w.state, local(7), local(23, 59), LA, {"build": 60, "publish": 60})
    assert [(i.job_key, i.state, i.start, i.end, i.note, i.due) for i in items] == [
        ("build", "planned", local(10, 30), local(10, 31), "", local(10, 30)),
        ("publish", "planned", local(15), local(15, 1), "", local(15)),
        ("publish", "skipped", None, None, "skipped by the owner", local(9)),  # never starts
    ]


def test_a_run_that_will_not_run_says_why():
    w = World(
        job("slow", start=at("08:00", "09:00")), job("early", start=at("08:00")), start=local(7)
    )
    # cats-eye has not ticked since 7:00, so at 13:00 Early's 8:00 run is past its 4 hours
    items = forecast.plan(w.state, local(13), local(23, 59), LA, {"slow": 90 * MIN, "early": 60})
    assert [(i.job_key, i.state, i.start, i.note, i.due) for i in items] == [
        ("slow", "planned", local(13), "", local(9)),  # caught up: 9:00 is the latest, 4h ago
        ("early", "missed", None, "cats-eye was not running", local(8)),
        ("slow", "missed", None, "cats-eye was not running", local(8)),  # not the latest
    ]
    items = forecast.plan(w.state, local(7), local(23, 59), LA, {"slow": 90 * MIN, "early": 60})
    assert [(i.job_key, i.state, i.start, i.note, i.due) for i in items] == [
        ("early", "planned", local(8), "", local(8)),
        ("slow", "planned", local(8), "", local(8)),  # until 9:30
        ("slow", "skipped", None, "its earlier run had not finished", local(9)),
    ]


def test_a_run_waiting_for_its_check_when_the_plan_is_made_says_so():
    w = World(job("a", start=at("08:45"), waits_for=Check("ready")), start=local(8))
    w.to(local(8, 50))  # asked at 8:45 and 8:50, and not passed yet; asked next at 8:55
    assert w.run("a").state == "waiting_check"
    (item,) = forecast.plan(w.state, local(8, 50), local(23, 59), LA, {"a": 600})
    assert (item.state, item.start, item.end, item.note, item.due) == (
        "waiting_check",
        local(8, 55),  # its next ask passes
        local(9, 5),
        "",
        local(8, 45),
    )


def test_a_run_trying_again_is_planned_to_try_again():
    w = World(job("refresh", start=at("08:45"), tries=1, retry_wait_s=600), start=local(8))
    w.to(local(8, 50))
    w.finish("refresh", exit_code=1)  # the first try failed; it tries again at 9:00
    assert w.run("refresh").state == "retrying"
    (item,) = forecast.plan(w.state, local(8, 55), local(23, 59), LA, {"refresh": 600})
    assert (item.state, item.start, item.end, item.note, item.due) == (
        "retrying",
        local(8, 45),  # when the run started
        local(9, 10),  # its next try, 9:00, plus its usual length
        "",
        local(8, 45),
    )


def test_a_running_try_is_counted_from_its_own_start():
    w = World(job("refresh", start=at("08:45"), tries=1, retry_wait_s=600), start=local(8))
    w.to(local(8, 50))
    w.finish("refresh", exit_code=1)
    w.to(local(9, 5))  # the second try started at 9:00
    run = w.run("refresh")
    assert (run.state, run.started_at) == ("running", local(8, 45))
    usual = {"refresh": 600}

    since = {run.id: local(9)}
    (item,) = forecast.plan(w.state, local(9, 5), local(23, 59), LA, usual, running_since=since)
    assert (item.state, item.start, item.end, item.note) == (
        "running",
        local(8, 45),
        local(9, 10),
        "",
    )

    (item,) = forecast.plan(w.state, local(9, 5), local(23, 59), LA, usual)  # from 8:45
    assert (item.end, item.note) == (local(9, 6), "running longer than usual")


def test_ties_and_items_with_no_start_go_by_job_name():
    w = World(
        job("first", name="Zebra", start=at("09:00")),
        job("second", name="Apple", start=at("09:00")),
        job("third", name="Mango", start=after("first")),
        job("fourth", name="Kiwi", start=after("first")),
        start=local(7),
    )
    usual = {"second": 60, "third": 60, "fourth": 60}  # Zebra has no estimate, so it never ends
    items = forecast.plan(w.state, local(7), local(23, 59), LA, usual)
    assert [(i.job_key, i.start, i.due) for i in items] == [
        ("second", local(9), local(9)),
        ("first", local(9), local(9)),
        ("fourth", None, None),  # a job that gets no run has no due time
        ("third", None, None),
    ]


def test_no_estimate_yet_comes_before_waits_its_turn_and_after():
    w = World(
        job("a", start=at("08:00"), shares=("t",)),
        job("b", start=at("08:05"), shares=("t",)),
        job("c", start=after("a")),
        start=local(7),
    )
    plan = {i.job_key: i for i in forecast.plan(w.state, local(7), local(23, 59), LA, {})}
    assert (plan["b"].start, plan["b"].note) == (None, "no estimate yet")  # it also waits its turn
    assert (plan["c"].start, plan["c"].note) == (None, "no estimate yet")  # it also comes after A


def test_the_plan_stops_after_its_step_limit(monkeypatch):
    monkeypatch.setattr(forecast, "_MAX_STEPS", 10)
    w = World(job("often", start=every("15m")), start=local(7))
    with pytest.raises(RuntimeError):
        forecast.plan(w.state, local(7), local(23, 59), LA, {"often": 60})


# ---------------------------------------------------------------- a job's first day


def test_a_later_run_of_a_job_with_no_length_is_planned_not_skipped():
    w = World(job("a", start=at("07:00", "12:00")), start=local(6))
    items = forecast.plan(w.state, local(6), local(23, 59), LA, {"a": None})
    assert [(i.state, i.start, i.end, i.note, i.due) for i in items] == [
        ("planned", local(7), None, "no estimate yet", local(7)),
        ("planned", local(12), None, "no estimate yet", local(12)),
    ]


def test_a_later_run_is_still_skipped_when_the_earlier_run_has_an_expected_end():
    w = World(job("a", start=every("5m", start="07:00")), start=local(6, 58))
    items = forecast.plan(w.state, local(6, 58), local(7, 6), LA, {"a": 600})
    assert [(i.state, i.note, i.due) for i in items] == [
        ("planned", "", local(7)),
        ("skipped", rules.STILL_BUSY, local(7, 5)),
    ]


def test_a_later_run_is_still_skipped_when_the_earlier_run_is_waiting():
    w = World(
        job("x", start=at("06:30"), shares=("t",)),
        job("a", start=at("07:00", "12:00"), shares=("t",)),
        start=local(6),
    )
    # X holds the shared thing until noon. In the noon tick A's noon run is dropped while A's 7:00
    # run still waits its turn, as the scheduler would drop it whatever A's length; only then
    # does the 7:00 run start, in the same tick.
    items = forecast.plan(w.state, local(6), local(23, 59), LA, {"x": 330 * MIN, "a": None})
    assert [(i.state, i.start, i.note, i.due) for i in items if i.job_key == "a"] == [
        ("planned", local(12), "no estimate yet", local(7)),
        ("skipped", None, rules.STILL_BUSY, local(12)),
    ]


def test_a_later_run_is_still_skipped_when_the_earlier_run_is_waiting_and_the_plan_ticks_again():
    w = World(
        job("x", start=at("06:30"), shares=("t",)),
        job("a", start=at("07:00", "12:00"), shares=("t",)),
        job("z", start=at("13:00")),
        start=local(6),
    )
    # As the test above, plus a run that is due after noon: the plan ticks again once A's 7:00
    # run is running with no expected end, and the noon run, dropped in an earlier tick, must not
    # be counted as planned anyway then.
    items = forecast.plan(
        w.state, local(6), local(23, 59), LA, {"x": 330 * MIN, "a": None, "z": 60}
    )
    assert [(i.state, i.start, i.note, i.due) for i in items if i.job_key == "a"] == [
        ("planned", local(12), "no estimate yet", local(7)),
        ("skipped", None, rules.STILL_BUSY, local(12)),
    ]


def test_a_later_run_is_planned_while_the_earlier_run_with_no_length_is_running():
    w = World(job("a", start=at("07:00", "12:00")), start=local(6))
    w.to(local(9, 30))
    items = forecast.plan(w.state, local(9, 30), local(23, 59), LA, {"a": None})
    assert [(i.state, i.start, i.end, i.note, i.run_id) for i in items] == [
        ("running", local(7), None, "no estimate yet", w.run("a").id),
        ("planned", local(12), None, "no estimate yet", None),
    ]


def test_a_later_run_after_another_job_is_planned_while_its_earlier_run_has_no_length():
    w = World(job("a", start=at("07:00", "08:00")), job("b", start=after("a")), start=local(6))
    items = forecast.plan(w.state, local(6), local(23, 59), LA, {"a": 5 * MIN, "b": None})
    assert [(i.state, i.start, i.end, i.note, i.slot) for i in items if i.job_key == "b"] == [
        ("planned", local(7, 5), None, "no estimate yet", None),
        ("planned", local(8, 5), None, "no estimate yet", None),  # a run after a job has no slot
    ]


def test_a_later_run_the_owner_asked_to_skip_stays_skipped_on_a_first_day():
    w = World(job("report", start=at("07:00", "12:00")), start=local(6))
    w.to(local(9, 30))  # the 7:00 run is running, with no length to go on
    items = forecast.plan(w.state, local(9, 30), local(23, 59), LA, {"report": None})
    assert [(i.state, i.start, i.note, i.due) for i in items] == [
        ("running", local(7), "no estimate yet", local(7)),
        ("planned", local(12), "no estimate yet", local(12)),
    ]
    # The rules drop the noon run while the 7:00 run is busy, and keep the skip for no one. The
    # run is not planned anyway: the owner asked for it not to run.
    assert w.request("skip", "report") is None
    items = forecast.plan(w.state, local(9, 30), local(23, 59), LA, {"report": None})
    assert [(i.state, i.start, i.note, i.due) for i in items] == [
        ("running", local(7), "no estimate yet", local(7)),
        ("skipped", None, rules.STILL_BUSY, local(12)),
    ]


def test_a_later_run_after_another_job_the_owner_asked_to_skip_stays_skipped():
    w = World(
        job("a", start=at("07:00", "12:00", "17:00")), job("b", start=after("a")), start=local(6)
    )
    w.to(local(7, 5))
    w.finish("a")  # B starts at 7:05, with no length to go on
    w.to(local(9, 30))
    assert w.run("b").state == "running"
    assert w.request("skip", "b") is None  # B's next start today
    items = forecast.plan(w.state, local(9, 30), local(23, 59), LA, {"a": 5 * MIN, "b": None})
    # The skip is for one start: the 12:05 run. The 5:05 PM run is planned as before.
    assert [(i.state, i.start, i.note, i.due) for i in items if i.job_key == "b"] == [
        ("running", local(7, 5), "no estimate yet", local(7, 5)),
        ("planned", local(17, 5), "no estimate yet", local(17, 5)),
        ("skipped", None, rules.STILL_BUSY, local(12, 5)),
    ]


def test_a_job_after_a_first_day_job_still_has_no_time():
    w = World(job("a", start=at("07:00", "12:00")), job("b", start=after("a")), start=local(6))
    plan = forecast.plan(w.state, local(6), local(23, 59), LA, {"a": None, "b": 60})
    assert [(i.job_key, i.start, i.note) for i in plan if i.job_key == "b"] == [
        ("b", None, "after A")
    ]


def test_a_job_that_shares_with_a_first_day_job_still_waits():
    w = World(
        job("a", start=at("07:00", "12:00"), shares=("t",)),
        job("c", start=at("08:00"), shares=("t",)),
        start=local(6),
    )
    plan = forecast.plan(w.state, local(6), local(23, 59), LA, {"a": None, "c": 60})
    assert [(i.start, i.note) for i in plan if i.job_key == "c"] == [(None, "waits its turn")]


# ---------------------------------------------------------------- the run an item names


def test_an_item_names_its_run_once_the_run_exists():
    w = morning()
    by_job = {i.job_key: i for i in forecast.plan(w.state, local(9, 30), local(9, 31), LA, USUAL)}
    assert by_job["refresh"].run_id == w.run("refresh").id
    assert by_job["refresh"].slot == local(8, 45)


def test_a_run_the_plan_makes_has_no_run_id():
    w = World(job("a", start=at("07:00", "12:00")), start=local(6))
    items = forecast.plan(w.state, local(6), local(23, 59), LA, {"a": None})
    assert [(i.run_id, i.slot, i.due) for i in items] == [
        (None, local(7), local(7)),
        (None, local(12), local(12)),
    ]


# ---------------------------------------------------------------- a stop request


def test_a_run_asked_to_stop_ends_now_in_the_plan():
    w = morning()
    assert w.request("stop", "refresh") is None
    plan = {i.job_key: i for i in forecast.plan(w.state, local(9, 30), local(11), LA, USUAL)}
    refresh, publish = plan["refresh"], plan["publish"]
    assert (refresh.state, refresh.end, refresh.note) == ("running", local(9, 30), "being stopped")
    assert (publish.start, publish.end) == (local(9, 30), local(9, 32))  # the token is free


def test_the_jobs_after_a_run_asked_to_stop_are_skipped_in_the_plan():
    w = World(job("a", start=at("08:00")), job("b", start=after("a")), start=local(7))
    w.to(local(8, 10))
    assert w.request("stop", "a") is None
    plan = {i.job_key: i for i in forecast.plan(w.state, local(8, 10), local(9), LA, {"a": 3600})}
    assert (plan["b"].state, plan["b"].note) == ("skipped", "A was stopped")


def test_being_stopped_comes_before_no_estimate_yet():
    w = morning()
    assert w.request("stop", "refresh") is None
    unknown = forecast.plan(w.state, local(9, 30), local(11), LA, {**USUAL, "refresh": None})
    assert [(i.end, i.note) for i in unknown if i.job_key == "refresh"] == [
        (local(9, 30), "being stopped")
    ]


def test_a_run_past_its_usual_length_that_is_asked_to_stop_ends_now():
    w = morning()
    assert w.request("stop", "refresh") is None
    # At 10:30 Refresh is past its usual end.
    late = forecast.plan(w.state, local(10, 30), local(11), LA, USUAL)
    assert [(i.end, i.note) for i in late if i.job_key == "refresh"] == [
        (local(10, 30), "being stopped")
    ]


def test_a_run_of_a_removed_job_asked_to_stop_is_left_as_it_was():
    # The plan has no job to end the run with, so it plans it as before the request.
    w = World(job("a", start=at("08:00")), job("b", start=at("09:00")), start=local(7))
    w.to(local(8, 10))
    assert w.load(job("b", start=at("09:00"))) is None  # A is removed while it runs
    assert w.request("stop", "a") is None
    items = forecast.plan(w.state, local(8, 10), local(9), LA, {"a": 3600, "b": 60})
    assert [(i.state, i.end, i.note) for i in items if i.job_key == "a"] == [
        ("running", None, "no estimate yet")
    ]


# ---------------------------------------------------------------- living the day


def live_the_day(
    w: World, usual: Mapping[str, int | None], *, until: datetime
) -> list[tuple[str, datetime, datetime | None]]:
    """Drive the World through the day the way the plan expects it to go.

    Each run ends exactly its usual length after it started; a watcher (a repeat "until it
    succeeds" with "not yet" codes) ends with its lowest "not yet" code. As the runner does, a
    run whose time limit is shorter is stopped at the limit and times out. A run with no usual
    length never ends. Runs that end at the same moment end together, before the tick at that
    moment. Returns the (job_key, start, end) of each run that started, in the plan's order.
    """
    while True:
        ends = sorted(
            (end, r.id)
            for r in w.state.runs
            if r.state is RunState.RUNNING and (end := _lived_end(w, r, usual)) is not None
        )
        moment = rules.next_time(w.state, w.now, w.tz)
        soonest = ends[0][0] if ends else None
        if soonest is not None and soonest <= until and (moment is None or soonest <= moment):
            ending = {run_id for end, run_id in ends if end == soonest}
            runs = tuple(
                rules.finish_try(
                    r,
                    w.state.jobs[r.job_key],
                    soonest,
                    exit_code=_exit_code(w.state.jobs[r.job_key]),
                    timed_out=_times_out(w.state.jobs[r.job_key], usual),
                )
                if r.id in ending
                else r
                for r in w.state.runs
            )
            w.state = replace(w.state, runs=runs)
            w.to(soonest)
        elif moment is not None and moment <= until:
            w.to(moment)
        else:
            break

    started = sorted(
        ((r.started_at, w.state.jobs[r.job_key].name, r) for r in w.state.runs if r.started_at),
        key=lambda found: found[:2],
    )
    # an ended run's end; for one still running at `until`, when it is due to end
    return [
        (r.job_key, start, r.ended_at if r.state not in ACTIVE else _lived_end(w, r, usual))
        for start, _, r in started
    ]


def _lived_end(w: World, r: Run, usual: Mapping[str, int | None]) -> datetime | None:
    """A running run's end: its usual length, or its job's time limit when that is shorter."""
    job = w.state.jobs[r.job_key]
    length = usual.get(r.job_key)
    if length is None or r.started_at is None:
        return None
    if job.too_long_s is not None and length > job.too_long_s:
        length = job.too_long_s
    return r.started_at + timedelta(seconds=length)


def _times_out(j: Job, usual: Mapping[str, int | None]) -> bool:
    length = usual.get(j.key)
    return length is not None and j.too_long_s is not None and length > j.too_long_s


def _exit_code(j: Job) -> int:
    if isinstance(j.start, Every) and j.start.until_success and j.not_yet:
        return min(j.not_yet)
    return 0


def test_the_plan_orders_ties_by_name_as_the_scheduler_does():
    """At one moment the rules give turns by job name, case ignored, and the plan lists ties
    the same way. Each key sorts apart from its job's name, so an order by key would show."""
    w = World(
        replace(
            job("refresh", start=at("06:00"), shares=("warehouse",)), name="Refresh dashboards"
        ),
        replace(job("x_build", start=at("06:00"), shares=("warehouse",)), name="build extract"),
        replace(job("a_zeta", start=at("06:00")), name="Zeta load"),
        replace(job("alpha", start=at("06:00")), name="alpha load"),
        start=local(5),
    )
    usual = {"refresh": 600, "x_build": 600, "a_zeta": 60, "alpha": 60}
    items = forecast.plan(w.state, local(5), local(23, 59), LA, usual)
    starts = {i.job_key: i.start for i in items}
    assert starts["x_build"] == local(6) and starts["refresh"] == local(6, 10)
    assert [i.job_key for i in items if i.start == local(6)] == ["alpha", "x_build", "a_zeta"]
    planned = [(i.job_key, i.start, i.end) for i in items if i.start]
    assert sorted(planned) == sorted(live_the_day(w, usual, until=local(23, 59)))


def test_a_try_that_ended_before_it_began_counts_as_zero(home):
    # A time sync set the clock back 90 s during a successful try of a new job.
    conn = db.connect(home)
    with db.transaction(conn):
        ids = store.save_state(
            conn,
            State({}, (), (), local(9), local(9)),
            State(
                {},
                (
                    Run(-1, "build", "schedule", local(7), RunState.SUCCEEDED, local(7)),
                    Run(-2, "build", "schedule", local(8), RunState.SUCCEEDED, local(8)),
                ),
                (),
                local(9),
                local(9),
            ),
            local(9),
        )
    first, second = ids[-1], ids[-2]
    for run_id, start, end in (
        (first, local(7), local(7) - timedelta(seconds=90)),
        (second, local(8), local(8, 1)),
    ):
        store.end_try(conn, store.add_try(conn, run_id, 1, start, ""), end, 0, "succeeded")
    lengths = store.success_lengths(conn, "build")
    assert min(lengths) == 0
    usual = forecast.usual_length(lengths, None)
    assert usual is not None and usual >= 0
