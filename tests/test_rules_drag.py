"""The rules a drag on the page's timeline follows: the earliest time it may choose, and why a
job's time cannot become another from now on."""

from datetime import date, timedelta

import pytest

from cats_eye import rules
from tests.builders import LA, WED, World, after, at, every, job, local

ALREADY = "it already has a run at that time"
NO_RUN = "it has no run at that time"
PASSED = "that time has already passed"


@pytest.mark.parametrize(
    "now, earliest",
    [
        (local(8, 10), local(8, 10)),
        (local(8, 10, 20), local(8, 15)),
        (local(8, 12, 30), local(8, 15)),
        (local(8, 15), local(8, 15)),  # a whole 5 minutes stays
        (local(8, 15) + timedelta(microseconds=1), local(8, 20)),
        (local(23, 58), local(0, 0, day=WED)),
    ],
)
def test_the_earliest_new_time_is_the_next_whole_five_minutes(now, earliest):
    assert rules.earliest_new_time(now, LA) == earliest


def a_world():
    return World(
        job("a", start=at("09:00", "15:00", days="mon tue")),
        job("b", start=after("a")),
        job("d", start=every("6h")),
        job("h"),
        start=local(7),
    )


@pytest.mark.parametrize(
    "key, refusal",
    [
        ("nope", 'there is no job called "nope"'),
        ("h", "it only runs by hand"),
        ("b", "it starts after another job, so it has no time of its own"),
        ("d", "it repeats, so it has no set time to change"),
    ],
)
def test_a_job_with_no_set_time_has_none_to_change(key, refusal):
    w = a_world()
    assert rules.retime_refusal(w.state, key, local(9), local(10), local(8), w.tz) == refusal


def test_a_time_that_is_not_one_of_its_own_has_no_run():
    w = a_world()
    assert rules.retime_refusal(w.state, "a", local(9, 30), local(10), local(8), w.tz) == NO_RUN


def test_a_new_time_already_past_is_refused():
    w = a_world()
    assert rules.retime_refusal(w.state, "a", local(15), local(7, 55), local(8), w.tz) == PASSED


@pytest.mark.parametrize("to", [local(15), local(9)])
def test_a_time_it_already_has_is_refused(to):
    w = a_world()
    assert rules.retime_refusal(w.state, "a", local(9), to, local(8), w.tz) == ALREADY


def test_a_time_another_of_todays_runs_is_moved_to_is_refused():
    """Today's 15:00 run was moved to 9:30: 09:00 cannot become 09:30 from now on, as it could
    not be moved there for today, or two runs would start at one moment."""
    w = a_world()
    w.to(local(8))
    assert w.request("move", "a", **{"from": "15:00", "to": "09:30"}) is None
    assert rules.retime_refusal(w.state, "a", local(9), local(9, 30), local(8), w.tz) == ALREADY
    # The run being given a new time does not count against itself.
    assert rules.retime_refusal(w.state, "a", local(15), local(9, 30), local(8), w.tz) is None


def test_a_time_that_can_change():
    w = a_world()
    assert rules.retime_refusal(w.state, "a", local(9), local(10, 15), local(8), w.tz) is None
    # Now itself has not passed, and the clock time is all that counts: a run whose time has
    # gone today can still be given a new time from now on.
    assert rules.retime_refusal(w.state, "a", local(9), local(9, 30), local(9, 30), w.tz) is None


def test_the_days_do_not_count():
    """From now on changes the rule, whatever the day: Wednesday is not one of its days."""
    w = a_world()
    wed_9, wed_10 = local(9, day=WED), local(10, day=WED)
    assert rules.retime_refusal(w.state, "a", wed_9, wed_10, local(8, day=WED), w.tz) is None


def test_the_reasons_are_checked_in_order():
    w = a_world()
    # A repeating job, with a time that is not its own, already past: it repeats.
    repeats = rules.retime_refusal(w.state, "d", local(9, 30), local(7), local(8), w.tz)
    assert repeats == "it repeats, so it has no set time to change"
    # Not one of its times, and already past: no run at that time.
    assert rules.retime_refusal(w.state, "a", local(9, 30), local(7), local(8), w.tz) == NO_RUN
    # Already past, and a time it has: already past.
    assert rules.retime_refusal(w.state, "a", local(15), local(9), local(9, 30), w.tz) == PASSED


# Made-up days in LA when the clocks change: 2:00 becomes 3:00 on the first, 2:00 becomes 1:00
# on the second.
SPRING = date(2027, 3, 14)
FALL = date(2026, 11, 1)


def test_a_time_in_the_spring_forward_gap_is_found_by_its_moment():
    """02:30 does not exist that day: its run is at 3:00, and that slot is its time."""
    w = World(job("a", start=at("02:30", "15:00")), start=local(0, day=SPRING))
    from_at, now = local(3, day=SPRING), local(1, day=SPRING)
    assert rules.time_at(w.state.jobs["a"], from_at, w.tz) == at("02:30").times[0]
    assert rules.retime_refusal(w.state, "a", from_at, local(4, day=SPRING), now, w.tz) is None


def test_the_time_whose_clock_shows_the_moment_is_found_first():
    """02:30 and 03:00 both run at 3:00 that day; the timeline shows one run there, and the time
    found for it is the one its clock shows, whatever their order."""
    for times in (("02:30", "03:00"), ("03:00", "02:30")):
        a = job("a", start=at(*times))
        assert rules.time_at(a, local(3, day=SPRING), LA) == at("03:00").times[0]


def test_a_new_time_on_the_moment_of_a_time_in_the_gap_is_taken():
    w = World(job("a", start=at("02:30", "09:00")), start=local(0, day=SPRING))
    to_at, now = local(3, day=SPRING), local(1, day=SPRING)
    assert rules.retime_refusal(w.state, "a", local(9, day=SPRING), to_at, now, w.tz) == ALREADY


def test_a_new_time_whose_clock_time_it_has_is_taken_in_the_hour_that_comes_twice():
    """The second 1:30 is another moment than its 1:30 run, but the rule holds clock times: it
    would say 01:30 twice."""
    w = World(job("a", start=at("01:30", "09:00")), start=local(0, day=FALL))
    second_130 = local(1, 30, day=FALL) + timedelta(hours=1)
    now = local(1, day=FALL)
    assert rules.retime_refusal(w.state, "a", local(9, day=FALL), second_130, now, w.tz) == ALREADY
