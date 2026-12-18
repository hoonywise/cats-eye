from dataclasses import replace
from datetime import date, time

import pytest

from cats_eye import rules
from cats_eye.model import Alert, At, Change, Check, Request, Run, RunState, StartTry
from tests.builders import LA, WED, World, after, at, every, job, local

FALL_BACK = date(2027, 11, 7)  # 25 hours long in Los Angeles

# ---------------------------------------------------------------- from the brief


def test_it_starts_at_its_time():
    w = World(job("build", start=at("08:45")), start=local(8))
    w.to(local(8, 44))
    assert w.runs("build") == []
    w.to(local(8, 45))
    r = w.run("build")
    assert (r.state, r.origin, r.due_at, r.slot, r.tries_used) == (
        "running",
        "schedule",
        local(8, 45),
        local(8, 45),
        1,
    )
    assert w.effects == [StartTry(r.id)]


def test_not_on_other_days():  # 2026-12-08 is a Tuesday
    w = World(job("build", start=at("08:45", days="mon")), start=local(0))
    w.to(local(23, 59))
    assert w.runs("build") == []


def test_a_job_never_overlaps_its_own_earlier_run():
    w = World(job("look", start=every("1h")), job("load", start=after("look")), start=local(8, 59))
    w.to(local(10))  # the 9:00 run is still running at 10:00
    first, second = w.runs("look")
    assert (first.state, second.state, second.reason) == (
        "running",
        "skipped",
        "its earlier run had not finished",
    )
    assert w.runs("load") == [] and not any(isinstance(e, Alert) for e in w.effects)


def test_times_from_before_it_was_turned_on_do_not_count():
    w = World(replace(job("build", start=at("08:45")), on_since=local(9)), start=local(8))
    w.to(local(23, 59))
    assert w.runs("build") == []
    w.to(local(8, 45, day=WED))
    assert w.run("build").state == "running"


def test_a_job_that_is_off_does_not_start():
    w = World(job("build", start=at("08:45"), on=False), start=local(8))
    w.to(local(23, 59))
    assert w.runs("build") == []


def test_skip_the_next_run():
    w = World(job("build", start=at("08:45")), start=local(8))
    assert w.request("skip", "build") is None
    w.to(local(8, 45))
    r = w.run("build")
    assert (r.state, r.reason) == ("skipped", "skipped by the owner")
    w.to(local(8, 45, day=WED))
    assert w.run("build").state == "running"


def test_move_todays_run_only():
    w = World(job("build", start=at("08:45")), start=local(8))
    assert w.request("move", "build", to="10:30") is None
    w.to(local(10, 29))
    assert w.runs("build") == []
    w.to(local(10, 30))
    r = w.run("build")
    assert (r.slot, r.due_at, r.state) == (local(8, 45), local(10, 30), "running")
    w.finish("build")
    w.to(local(8, 45, day=WED))
    assert w.run("build").due_at == local(8, 45, day=WED)


@pytest.mark.parametrize(
    "key, when, to, reason",
    [
        ("build", local(8), "07:00", "that time has already passed"),
        ("build", local(9), "10:30", "it has no run left today"),
        ("load", local(8), "10:30", "it starts after another job, so it has no time of its own"),
        ("hand", local(8), "10:30", "it only runs by hand"),
    ],
)
def test_a_move_that_cannot_be_done(key, when, to, reason):
    w = World(
        job("build", start=at("08:45")), job("load", start=after("build")), job("hand"), start=when
    )
    assert w.request("move", key, to=to) == reason


def test_after_downtime_only_the_latest_run_starts():
    w = World(job("look", start=every("1h")), start=local(5, 30))
    w.down_until(local(9, 10))
    assert [(r.due_at, r.state) for r in w.runs("look")] == [
        (local(6), "missed"),
        (local(7), "missed"),
        (local(8), "missed"),
        (local(9), "running"),
    ]
    assert w.runs("look")[0].reason == "cats-eye was not running"


@pytest.mark.parametrize("back_at, state", [((9, 30), "running"), ((9, 31), "missed")])
def test_catch_up_within_4_hours(back_at, state):
    w = World(job("build", start=at("05:30")), start=local(5))
    w.down_until(local(*back_at))
    assert w.run("build").state == state


def test_a_moved_run_is_not_started_twice():
    w = World(job("build", start=at("08:45")), start=local(8))
    w.request("move", "build", to="08:15")
    w.to(local(8, 15))
    w.finish("build")
    w.to(local(9))
    assert len(w.runs("build")) == 1


# ---------------------------------------------------------------- due runs, beyond the brief


def test_runs_that_end_as_they_are_made_reach_the_jobs_after_them_only_when_latest():
    w = World(
        job("look", start=every("1h"), if_missed_s=60),
        job("next", start=after("look", either_way=True)),
        start=local(5, 30),
    )
    w.down_until(local(9, 10))  # 9:00 is past its one minute of catch-up too
    assert [(r.state, r.ended_at) for r in w.runs("look")] == [("missed", local(9, 10))] * 4
    assert [r.parent_run_id for r in w.runs("next")] == [w.runs("look")[-1].id]


def test_a_skipped_run_that_is_not_the_latest_of_its_pass_owes_nothing():
    w = World(job("look", start=every("1h")), start=local(5, 30))
    assert w.request("skip", "look") is None  # the 6:00 run
    w.down_until(local(9, 10))
    assert [(r.due_at, r.state, r.followers_done) for r in w.runs("look")] == [
        (local(6), "skipped", True),
        (local(7), "missed", True),
        (local(8), "missed", True),
        (local(9), "running", False),
    ]


def test_a_run_that_starts_after_downtime_keeps_its_followers_over_a_later_skip():
    w = World(job("build", start=at("08:45", "12:00")), start=local(8))
    w.request("move", "build", to="13:00")  # 8:45 now starts at 13:00 ...
    w.request("skip", "build")  # ... so this skips the 12:00 run
    w.request("move", "build", to="11:00", **{"from": "08:45"})  # then 8:45 moves before it
    w.down_until(local(12, 10))
    assert [(r.slot, r.due_at, r.state, r.followers_done) for r in w.runs("build")] == [
        (local(8, 45), local(11), "running", False),
        (local(12), local(12), "skipped", True),
    ]


def test_a_start_dropped_while_busy_leaves_the_skip_of_its_slot_to_expire():
    w = World(
        job("look", start=every("1h")),
        job("next", start=after("look", either_way=True)),
        start=local(8, 59),
    )
    w.to(local(9))  # the 9:00 run starts, and it will still be running at 10:00
    assert w.request("skip", "look") is None  # for the 10:00 run
    w.to(local(10))
    assert [(r.state, r.reason, r.followers_done) for r in w.runs("look")] == [
        ("running", None, False),
        ("skipped", "its earlier run had not finished", True),
    ]
    assert w.runs("next") == []
    (skip,) = w.state.changes
    assert (skip.slot, skip.used, skip.expires_at) == (local(10), False, local(10, day=WED))
    w.finish("look")
    w.to(local(11))
    assert (w.run("look").due_at, w.run("look").state) == (local(11), "running")


def test_after_downtime_a_job_still_busy_passes_nothing_on_missed_included():
    w = World(
        job("look", start=every("1h"), if_missed_s=60),
        job("next", start=after("look", either_way=True)),
        start=local(8, 59),
    )
    w.to(local(9))  # the 9:00 run starts, and its runner outlives cats-eye
    w.down_until(local(12, 10))  # 12:00 is past its one minute of catch-up too
    assert [(r.due_at, r.state, r.reason, r.followers_done) for r in w.runs("look")] == [
        (local(9), "running", None, False),
        (local(10), "missed", "cats-eye was not running", True),
        (local(11), "missed", "cats-eye was not running", True),
        (local(12), "skipped", "its earlier run had not finished", True),
    ]
    assert w.runs("next") == []


def test_while_busy_no_run_of_a_catch_up_pass_uses_a_skip():
    w = World(job("look", start=every("1h")), start=local(8, 59))
    w.to(local(9))  # the 9:00 run starts, and its runner outlives cats-eye
    assert w.request("skip", "look") is None  # for the 10:00 run
    w.down_until(local(11, 10))
    assert [(r.due_at, r.state, r.reason) for r in w.runs("look")] == [
        (local(9), "running", None),
        (local(10), "missed", "cats-eye was not running"),
        (local(11), "skipped", "its earlier run had not finished"),
    ]
    assert [c.used for c in w.state.changes] == [False]


def test_a_skipped_run_past_its_catch_up_time_is_missed_and_leaves_the_skip():
    w = World(job("build", start=at("08:45")), start=local(8))
    assert w.request("skip", "build") is None
    w.down_until(local(12, 46))
    r = w.run("build")
    assert (r.state, r.reason, r.followers_done) == ("missed", "cats-eye was not running", True)
    (skip,) = w.state.changes
    assert (skip.used, skip.expires_at) == (False, local(8, 45, day=WED))


def test_a_start_dropped_for_overlap_ends_at_once_and_owes_nothing():
    w = World(job("look", start=every("1h")), start=local(8, 59))
    w.to(local(10))
    dropped = w.run("look")
    assert (dropped.ended_at, dropped.followers_done) == (local(10), True)


def test_a_moved_run_that_came_due_while_cats_eye_was_down_still_starts():
    w = World(job("build", start=at("08:45")), start=local(8))
    w.request("move", "build", to="10:30")
    w.down_until(local(11))
    assert [(r.slot, r.due_at, r.state) for r in w.runs("build")] == [
        (local(8, 45), local(10, 30), "running")
    ]


def test_catch_up_counts_a_moved_run_with_the_others():
    w = World(job("build", start=at("08:45", "12:00")), start=local(8))
    w.request("move", "build", to="10:30")
    w.down_until(local(12, 10))
    assert [(r.slot, r.due_at, r.state, r.reason) for r in w.runs("build")] == [
        (local(8, 45), local(10, 30), "missed", "cats-eye was not running"),
        (local(12), local(12), "running", None),
    ]


def test_skip_is_refused_for_a_job_that_is_off():
    w = World(
        job("a", start=at("08:00"), on=False),
        job("next", start=after("a"), on=False),
        job("hand", on=False),
        start=local(7),
    )
    assert w.request("skip", "a") == "it is off"
    assert w.request("skip", "next") == "it is off"
    assert w.request("skip", "hand") == "it only runs by hand"
    assert w.state.changes == ()


def test_a_skip_for_a_time_the_job_was_off_is_never_used_and_expires():
    w = World(job("build", start=at("08:45")), start=local(8))
    assert w.request("skip", "build") is None  # for 8:45 today, kept until 8:45 tomorrow
    w.state = replace(w.state, jobs={"build": replace(w.state.jobs["build"], on=False)})
    w.to(local(12))
    assert w.runs("build") == [] and [c.used for c in w.state.changes] == [False]
    turned_on = replace(w.state.jobs["build"], on=True, on_since=local(12))
    w.state = replace(w.state, jobs={"build": turned_on})
    w.to(local(8, 44, day=WED))
    assert len(w.state.changes) == 1
    w.to(local(8, 45, day=WED))
    assert w.run("build").state == "running" and w.state.changes == ()


def test_a_move_to_a_time_when_the_job_was_off_does_not_count():
    w = World(job("build", start=at("08:45")), start=local(8))
    w.request("move", "build", to="08:15")
    w.state = replace(w.state, jobs={"build": replace(w.state.jobs["build"], on=False)})
    w.to(local(8, 20))
    turned_on = replace(w.state.jobs["build"], on=True, on_since=local(8, 20))
    w.state = replace(w.state, jobs={"build": turned_on})
    w.to(local(9))
    assert w.request("move", "build", to="11:00") == "it has no run left today"
    w.to(local(23, 59))
    assert w.runs("build") == []  # 8:15 was before it was turned on, and 8:45 had moved
    w.to(local(9, day=WED))
    assert [(r.slot, r.state) for r in w.runs("build")] == [(local(8, 45, day=WED), "running")]


def test_a_move_to_the_moment_a_job_was_turned_on_is_refused():
    w = World(job("report", start=at("10:00"), on=False), start=local(8))
    w.to(local(9))
    assert w.request("on", "report") is None  # on_since is exactly 9:00
    refused = w.request("move", "report", to="09:00")
    w.to(local(9, 1))
    # The rules count only a time later than the moment it was turned on, so it is refused, in
    # words true of that moment too.
    assert refused == "the job was not on yet then"
    assert w.state.changes == ()
    w.to(local(10))
    assert [(r.slot, r.due_at, r.state) for r in w.runs("report")] == [
        (local(10), local(10), "running")
    ]


def _moved_while_off() -> World:
    """8:45 was moved to 8:15, and the job was off from 8:10 to 8:20. It is now 8:21."""
    w = World(job("build", start=at("08:45")), start=local(8))
    w.request("move", "build", to="08:15")
    w.state = replace(w.state, jobs={"build": replace(w.state.jobs["build"], on=False)})
    w.to(local(8, 20))
    turned_on = replace(w.state.jobs["build"], on=True, on_since=local(8, 20))
    w.state = replace(w.state, jobs={"build": turned_on})
    w.to(local(8, 21))
    return w


@pytest.mark.parametrize("way", ["straight to Wednesday", "a tick at 9:00 first", "down"])
def test_a_move_that_did_not_count_never_comes_back_as_a_missed_run(way):
    w = _moved_while_off()
    if way == "a tick at 9:00 first":
        w.to(local(9))
    if way == "down":
        w.down_until(local(9, day=WED))
    else:
        w.to(local(9, day=WED))
    assert [(r.slot, r.state) for r in w.runs("build")] == [(local(8, 45, day=WED), "running")]
    assert w.state.changes == ()


def test_how_often_tick_runs_does_not_change_the_result():
    straight, with_a_stop = _moved_while_off(), _moved_while_off()
    with_a_stop.to(local(9))
    straight.to(local(9, day=WED))
    with_a_stop.to(local(9, day=WED))
    assert straight.state == with_a_stop.state


def test_a_skip_takes_todays_moved_run_even_after_its_rule_time():
    w = World(
        job("build", start=at("08:45")),
        job("load", start=after("build", either_way=True)),
        start=local(8),
    )
    w.request("move", "build", to="10:30")
    w.to(local(9))
    assert w.request("skip", "build") is None
    w.to(local(10, 30))
    assert [(r.slot, r.due_at, r.state, r.reason) for r in w.runs("build")] == [
        (local(8, 45), local(10, 30), "skipped", "skipped by the owner")
    ]
    assert w.run("load").parent_run_id == w.run("build").id  # it reaches the jobs after it
    w.to(local(8, 45, day=WED))
    assert w.run("build").state == "running"


def test_a_skip_takes_the_run_that_starts_first():
    w = World(job("build", start=at("08:45", "12:00")), start=local(8))
    w.request("move", "build", to="13:00")
    assert w.request("skip", "build") is None
    w.to(local(13))
    assert [(r.slot, r.due_at, r.state) for r in w.runs("build")] == [
        (local(12), local(12), "skipped"),
        (local(8, 45), local(13), "running"),
    ]


def test_a_skip_passes_over_a_run_whose_move_will_never_count():
    w = _moved_while_off()  # 8:45 was moved to 8:15, which passed while the job was off
    assert w.request("skip", "build") is None  # so the run that starts next is Wednesday's
    w.to(local(9, day=WED))
    assert [(r.slot, r.state, r.reason) for r in w.runs("build")] == [
        (local(8, 45, day=WED), "skipped", "skipped by the owner")
    ]


def test_a_move_passes_over_a_run_whose_move_will_never_count():
    w = _moved_while_off()
    assert w.request("move", "build", to="11:00") == "it has no run left today"


def test_a_skip_takes_a_moved_run_that_came_due_before_its_tick():
    w = World(job("build", start=at("08:45", "12:00")), start=local(8))
    w.request("move", "build", to="10:30")
    w.to(local(10, 29))
    w.now = local(10, 30)  # the request is read just before the tick at 10:30
    assert w.request("skip", "build") is None
    assert [(r.slot, r.due_at, r.state) for r in w.runs("build")] == [
        (local(8, 45), local(10, 30), "skipped")
    ]


def test_a_skip_lasts_to_the_end_of_a_25_hour_day():
    w = World(job("build", start=at("00:30")), start=local(0, 10, day=FALL_BACK))
    w.request("move", "build", to="23:45")
    w.to(local(9, day=FALL_BACK))
    assert w.request("skip", "build") is None  # the 00:30 run, which now starts at 23:45
    (skip,) = (c for c in w.state.changes if c.kind == "skip")
    assert skip.expires_at == local(0, day=date(2027, 11, 8))
    w.to(local(23, 40, day=FALL_BACK))  # one more tick, 24 hours and 10 minutes after 00:30
    w.to(local(23, 45, day=FALL_BACK))
    assert [(r.state, r.reason) for r in w.runs("build")] == [("skipped", "skipped by the owner")]


def test_a_skipped_run_that_was_moved_is_still_skipped():
    w = World(job("build", start=at("08:45")), start=local(8))
    w.request("move", "build", to="10:30")
    w.request("skip", "build")
    w.to(local(10, 30))
    r = w.run("build")
    assert (r.slot, r.due_at, r.state, r.reason) == (
        local(8, 45),
        local(10, 30),
        "skipped",
        "skipped by the owner",
    )
    assert len(w.runs("build")) == 1


def test_runs_due_together_start_in_order_of_job_name():
    w = World(
        job("a", name="Zeta", start=at("08:45")),
        job("b", name="Alpha", start=at("08:45")),
        start=local(8),
    )
    w.to(local(8, 45))
    assert w.effects == [StartTry(w.run("b").id), StartTry(w.run("a").id)]


def test_a_job_with_a_check_waits_for_it():
    w = World(job("build", start=at("08:45"), waits_for=Check("ready")), start=local(8))
    w.to(local(8, 45))
    r = w.run("build")
    assert (r.state, r.check_next_at, r.check_deadline) == (
        "waiting_check",
        local(8, 50),  # asked at 8:45, as soon as it was due
        local(9, 30),
    )
    w.check("build", False)
    assert w.run("build").state == "waiting_check"
    w.check("build", True)
    assert w.run("build").state == "running"


def test_a_check_result_for_a_run_that_no_longer_waits_changes_nothing():
    w = World(job("build", start=at("08:45")), start=local(8))
    w.to(local(8, 45))
    running = w.run("build")
    assert rules.check_result(w.state, running.id, True, w.now) == w.state
    assert rules.check_result(w.state, 999, True, w.now) == w.state


@pytest.mark.parametrize("lowest, first_new", [(7, -1), (-3, -4)])
def test_new_runs_count_down_from_below_the_lowest_id(lowest, first_new):
    w = World(job("hand"), job("build", start=at("08:45")), start=local(8))
    old = Run(lowest, "hand", "manual", local(7), RunState.SUCCEEDED, local(7))
    w.state = replace(w.state, runs=(old,))
    w.to(local(8, 45))
    assert w.run("build").id == first_new


def test_the_world_fails_loudly_when_there_is_nothing_to_finish_or_answer():
    w = World(job("build", start=at("08:45")), start=local(8))
    with pytest.raises(AssertionError, match='"build" has no running run'):
        w.finish("build")
    with pytest.raises(AssertionError, match='"build" has no run waiting for a check'):
        w.check("build", True)


def test_scheduled_through_never_moves_back():
    w = World(job("build", start=at("08:45")), start=local(8))
    earlier, _ = rules.tick(w.state, local(7), LA)
    later, _ = rules.tick(w.state, local(9), LA)
    assert (earlier.scheduled_through, later.scheduled_through) == (local(8), local(9))


# ---------------------------------------------------------------- next_time


def test_next_time_is_the_next_rule_time():
    w = World(job("build", start=at("08:45")), job("look", start=every("1h")), start=local(8))
    assert rules.next_time(w.state, w.now, LA) == local(8, 45)
    w.to(local(8, 45))
    w.finish("build")  # while it runs, its heartbeat is due every minute
    assert rules.next_time(w.state, w.now, LA) == local(9)


def test_next_time_ignores_jobs_that_are_off_or_have_no_time():
    w = World(
        job("off", start=at("08:45"), on=False),
        job("hand"),
        job("load", start=after("hand")),
        start=local(8),
    )
    assert rules.next_time(w.state, w.now, LA) is None


def test_next_time_is_the_moved_time():
    w = World(job("build", start=at("08:45")), start=local(8))
    w.request("move", "build", to="10:30")
    assert rules.next_time(w.state, w.now, LA) == local(10, 30)


def test_next_time_after_an_earlier_move_leaves_out_the_time_that_already_ran():
    w = World(job("build", start=at("08:45")), start=local(8))
    w.request("move", "build", to="08:15")
    assert rules.next_time(w.state, w.now, LA) == local(8, 15)
    w.to(local(8, 15))
    w.finish("build")
    assert rules.next_time(w.state, w.now, LA) == local(8, 45, day=WED)


# ---------------------------------------------------------------- requests


def test_a_request_about_a_job_that_does_not_exist():
    w = World(job("build", start=at("08:45")), start=local(8))
    assert w.request("skip", "nobody") == 'there is no job called "nobody"'
    assert w.state.changes == ()


def test_a_request_cats_eye_does_not_know():
    w = World(job("build", start=at("08:45")), start=local(8))
    assert w.request("dance", "build") == '"dance" is not something cats-eye can do'


@pytest.mark.parametrize(
    "rule, reason",
    [
        (None, "it only runs by hand"),
        (At((time(8, 45),), frozenset()), "it has no run coming up"),  # on no day of the week
    ],
)
def test_a_skip_that_cannot_be_done(rule, reason):
    w = World(job("build", start=rule), start=local(8))
    assert w.request("skip", "build") == reason
    assert w.state.changes == ()


def test_the_same_run_cannot_be_skipped_twice():
    w = World(job("build", start=at("08:45")), job("load", start=after("build")), start=local(8))
    assert w.request("skip", "build") is None
    assert w.request("skip", "build") == "that run is already going to be skipped"
    assert w.request("skip", "load") is None
    assert w.request("skip", "load") == "that run is already going to be skipped"
    assert len(w.state.changes) == 2


def test_a_skip_is_kept_a_day_after_its_time():
    w = World(job("build", start=at("08:45")), start=local(8))
    w.request("skip", "build")
    (change,) = w.state.changes
    assert (change.id, change.kind, change.slot, change.new_due_at, change.expires_at) == (
        -1,
        "skip",
        local(8, 45),
        None,
        local(8, 45, day=WED),
    )


def test_skipping_a_job_that_starts_after_another_lasts_to_the_end_of_the_day():
    w = World(job("build", start=at("08:45")), job("load", start=after("build")), start=local(8))
    assert w.request("skip", "load") is None
    (change,) = w.state.changes
    assert (change.slot, change.expires_at) == (None, local(0, day=WED))


def test_after_an_earlier_move_ran_a_skip_is_for_the_next_run_still_to_come():
    w = World(job("build", start=at("08:45")), start=local(8))
    w.request("move", "build", to="08:15")
    w.to(local(8, 15))
    w.finish("build")
    assert w.request("move", "build", to="10:00") == "it has no run left today"
    assert w.request("skip", "build") is None
    w.to(local(8, 45, day=WED))
    assert (w.run("build").due_at, w.run("build").state) == (local(8, 45, day=WED), "skipped")


@pytest.mark.parametrize(
    "args, reason",
    [
        ({"to": "10:3"}, '"10:3" is not a time; use HH:MM'),
        ({"to": "24:00"}, '"24:00" is not a time; use HH:MM'),
        ({}, '"" is not a time; use HH:MM'),
        ({"to": "10:30", "from": "noon"}, '"noon" is not a time; use HH:MM'),
        ({"to": "10:30", "from": "09:00"}, "it has no run at 09:00 left today"),
    ],
)
def test_a_move_with_a_time_that_does_not_fit(args, reason):
    w = World(job("build", start=at("08:45", "12:00")), start=local(8))
    assert w.request("move", "build", **args) == reason
    assert w.state.changes == ()


@pytest.mark.parametrize("pick", [{}, {"from": "08:45"}])
def test_a_moved_run_still_to_come_can_be_moved_again(pick):
    w = World(job("build", start=at("08:45")), start=local(8))
    w.request("move", "build", to="10:30")
    w.to(local(9))  # 8:45 has passed, but its run is still to come at 10:30
    assert w.request("move", "build", to="11:00", **pick) is None
    w.to(local(10, 30))
    assert w.runs("build") == []
    w.to(local(11))
    assert [(r.slot, r.due_at, r.state) for r in w.runs("build")] == [
        (local(8, 45), local(11), "running")
    ]


def test_a_move_picks_the_run_that_would_start_first():
    w = World(job("build", start=at("08:45", "12:00")), start=local(8))
    w.request("move", "build", to="13:00")  # the 8:45 run now starts at 13:00
    assert w.request("move", "build", to="11:00") is None  # so this one is the 12:00 run
    assert {(c.slot, c.new_due_at) for c in w.state.changes} == {
        (local(8, 45), local(13)),
        (local(12), local(11)),
    }


@pytest.mark.parametrize(
    "rule, first, then",
    [
        (at("08:45", "10:30"), None, {"to": "10:30"}),  # onto its own 10:30 run
        (at("08:45", "12:00"), {"to": "10:00", "from": "12:00"}, {"to": "10:00"}),  # onto a move
    ],
)
def test_a_move_onto_the_jobs_own_run_is_refused(rule, first, then):
    w = World(job("build", start=rule), start=local(8))
    if first is not None:
        assert w.request("move", "build", **first) is None
    before = w.state.changes
    assert w.request("move", "build", **then) == "it already has a run at that time"
    assert w.state.changes == before


def test_a_move_onto_a_time_whose_run_moved_away_is_allowed():
    w = World(job("build", start=at("08:45", "10:30")), start=local(8))
    assert w.request("move", "build", to="12:00", **{"from": "10:30"}) is None
    assert w.request("move", "build", to="10:30") is None  # nothing starts at 10:30 any more
    w.to(local(10, 30))
    w.finish("build")
    w.to(local(12))
    assert [(r.slot, r.due_at, r.state) for r in w.runs("build")] == [
        (local(8, 45), local(10, 30), "succeeded"),
        (local(10, 30), local(12), "running"),
    ]


def test_midnight_is_not_left_today():
    w = World(job("night", start=at("00:00")), start=local(8))
    assert w.request("move", "night", to="10:30") == "it has no run left today"


def test_move_from_picks_which_run():
    w = World(job("build", start=at("08:45", "12:00")), start=local(8))
    assert w.request("move", "build", to="13:00", **{"from": "12:00"}) is None
    w.to(local(8, 45))
    w.finish("build")
    w.to(local(13))
    assert [(r.slot, r.due_at) for r in w.runs("build")] == [
        (local(8, 45), local(8, 45)),
        (local(12), local(13)),
    ]


def _yesterdays_move_unused_and_no_tick_since() -> World:
    """Tuesday's 8:45 run was moved to 10:00, and cats-eye stopped at 9:00, so the move was
    never used. It is 8:00 on Wednesday and nothing has ticked since: the move has expired, but
    no tick has dropped it."""
    w = World(job("build", start=at("08:45")), start=local(8))
    assert w.request("move", "build", to="10:00") is None
    w.to(local(9))
    w.now = local(8, day=WED)
    return w


def _apply_with_no_scheduler(w: World, kind: str, **args: str) -> None:
    """The command line applies the request itself (`live=False`), before any tick."""
    w.state, refused = rules.request(w.state, Request(kind, "build", args), w.now, w.tz, live=False)
    assert refused is None


def test_a_move_with_no_scheduler_running_ignores_a_move_that_has_expired():
    w = _yesterdays_move_unused_and_no_tick_since()
    _apply_with_no_scheduler(w, "move", to="11:00")
    assert {(c.slot, c.new_due_at) for c in w.state.changes} == {
        (local(8, 45), local(10)),  # Tuesday's, left as it was
        (local(8, 45, day=WED), local(11, day=WED)),
    }
    w.down_until(local(8, 5, day=WED))
    w.to(local(11, day=WED))
    assert [(r.slot, r.due_at, r.state) for r in w.runs("build")] == [
        (local(8, 45), local(10), "missed"),
        (local(8, 45, day=WED), local(11, day=WED), "running"),  # once on Wednesday, at 11:00
    ]


def test_a_skip_with_no_scheduler_running_ignores_a_move_that_has_expired():
    w = _yesterdays_move_unused_and_no_tick_since()
    _apply_with_no_scheduler(w, "skip")
    (skip,) = (c for c in w.state.changes if c.kind == "skip")
    assert skip.slot == local(8, 45, day=WED)
    w.down_until(local(8, 5, day=WED))
    w.to(local(8, 45, day=WED))
    assert [(r.slot, r.state, r.reason) for r in w.runs("build")] == [
        (local(8, 45), "missed", "cats-eye was not running"),
        (local(8, 45, day=WED), "skipped", "skipped by the owner"),
    ]


def test_a_second_move_of_the_same_run_replaces_the_first():
    w = World(job("build", start=at("08:45")), start=local(8))
    w.request("move", "build", to="10:30")
    w.request("move", "build", to="11:00")
    assert w.request("move", "build", to="11:00") is None  # its own time is not another run
    (change,) = w.state.changes
    assert (change.slot, change.new_due_at, change.expires_at) == (
        local(8, 45),
        local(11),
        local(0, day=WED),
    )
    w.to(local(11))
    assert [(r.due_at, r.state) for r in w.runs("build")] == [(local(11), "running")]


# ---------------------------------------------------------------- what the page asks of the rules


def test_move_refusal_is_the_reason_move_gives():
    w = World(
        job("build", start=at("08:45")),
        job("load", start=after("build")),
        job("hand"),
        job("night", start=at("22:00")),
        start=local(8),
    )
    w.to(local(9))  # build's 8:45 run has started, so it has no run left today
    for key in ("hand", "load", "build", "nobody"):
        refusal = rules.move_refusal(w.state, key, w.now, LA)
        assert refusal is not None and refusal == w.request("move", key, to="23:00"), key
    assert rules.move_refusal(w.state, "night", w.now, LA) is None


def test_runs_to_come_today():
    w = World(job("build", start=at("08:45", "12:00")), job("hand"), start=local(8))
    assert rules.runs_to_come_today(w.state, "build", w.now, LA) == {
        local(8, 45): local(8, 45),
        local(12): local(12),
    }
    assert w.request("move", "build", to="13:00") is None  # the 8:45 run
    w.to(local(12, 30))  # the 12:00 run has started; the 8:45 run waits for 1:00 PM
    assert rules.runs_to_come_today(w.state, "build", w.now, LA) == {local(8, 45): local(13)}
    assert rules.runs_to_come_today(w.state, "hand", w.now, LA) == {}
    assert rules.runs_to_come_today(w.state, "nobody", w.now, LA) == {}


def _change(id, kind, slot, *, new=None, expires=None, used=False, key="a"):
    return Change(id, key, kind, slot, new, expires or local(23, 59), used)


def test_changes_to_come():
    now = local(9)
    mine = [
        _change(1, "skip", local(10)),
        _change(2, "skip", local(11), used=True),
        _change(3, "move", local(12), new=local(13), expires=local(8)),  # expired
        _change(4, "move", local(14), new=local(15)),
        _change(5, "skip", local(16), key="b"),  # another job's
    ]
    assert [c.id for c in rules.changes_to_come(mine, "a", now)] == [1, 4]
    assert rules.changes_to_come(mine, "a", local(23, 59)) == []  # expiry is not "after now"


def test_due_after_moves():
    changes = [
        _change(1, "move", local(10), new=local(11)),
        _change(2, "skip", local(12)),
        _change(3, "move", local(14), new=local(15), key="b"),
    ]
    assert rules.due_after_moves(changes, "a", local(10)) == local(11)
    assert rules.due_after_moves(changes, "a", local(12)) == local(12)  # a skip is no move
    assert rules.due_after_moves(changes, "a", local(14)) == local(14)  # another job's move
