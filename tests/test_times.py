from datetime import date, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from cats_eye import clock, times
from tests.builders import LA, TUE, WED, after, at, every, job, local

SYDNEY = ZoneInfo("Australia/Sydney")


@pytest.mark.parametrize(
    "tz, day, t, expected",
    [
        (LA, date(2026, 12, 8), time(8, 45), "2026-12-08T16:45:00Z"),  # winter
        (
            LA,
            date(2027, 7, 1),
            time(8, 45),
            "2027-07-01T15:45:00Z",
        ),  # summer: still 8:45
        (
            LA,
            date(2027, 3, 14),
            time(1, 59),
            "2027-03-14T09:59:00Z",
        ),  # minute before the jump
        (LA, date(2027, 3, 14), time(2, 30), "2027-03-14T10:00:00Z"),  # does not exist: 3:00
        (LA, date(2027, 11, 7), time(1, 30), "2027-11-07T08:30:00Z"),  # happens twice: the first
        (
            SYDNEY,
            date(2027, 10, 3),
            time(2, 30),
            "2027-10-02T16:00:00Z",
        ),  # southern: missing
        (SYDNEY, date(2027, 4, 4), time(2, 30), "2027-04-03T15:30:00Z"),  # southern: twice, first
    ],
)
def test_local_clock_time(tz, day, t, expected):
    assert clock.to_text(times.local_to_utc(day, t, tz)) == expected


def test_a_time_on_its_days_only():
    weekdays = job("build", start=at("05:30", days="mon tue wed thu fri"))
    week = times.slots(
        weekdays, local(0, day=date(2026, 12, 7)), local(0, day=date(2026, 12, 14)), LA
    )
    assert [times.local_day(s, LA).isoformat() for s in week] == [
        f"2026-12-{d:02}" for d in (7, 8, 9, 10, 11)
    ]


def test_every_6_hours_means_midnight_6_noon_and_6():
    look = job("look", start=every("6h"))
    got = times.slots(look, local(0) - timedelta(seconds=1), local(23, 59), LA)
    assert got == [local(0), local(6), local(12), local(18)]


def test_a_repeat_starts_again_each_day_from_its_time():
    look = job("look", start=every("5h", start="07:00"))
    assert times.slots(look, local(0), local(23, 59, day=WED), LA) == [
        local(7),
        local(12),
        local(17),
        local(22),
        local(7, day=WED),
        local(12, day=WED),
        local(17, day=WED),
        local(22, day=WED),
    ]


def test_the_window_excludes_its_start_and_includes_its_end():
    build = job("build", start=at("08:45"))
    assert times.slots(build, local(8, 45), local(9), LA) == []
    assert times.slots(build, local(8, 44), local(8, 45), LA) == [local(8, 45)]


def test_an_empty_or_reversed_window_gives_nothing():
    build = job("build", start=at("08:45"))
    assert times.slots(build, local(9), local(9), LA) == []
    assert times.slots(build, local(12), local(6), LA) == []


def test_a_window_over_several_days_gives_every_day_in_order():
    build = job("build", start=at("08:45", "17:00"))
    got = times.slots(build, local(0), local(23, 59, day=date(2026, 12, 10)), LA)
    assert got == [
        local(8, 45),
        local(17),
        local(8, 45, day=WED),
        local(17, day=WED),
        local(8, 45, day=date(2026, 12, 10)),
        local(17, day=date(2026, 12, 10)),
    ]


def test_a_late_evening_time_is_found_when_its_utc_date_is_the_next_day():
    # 9:30 PM in Los Angeles on Dec 8 is 05:30 UTC on Dec 9.
    late = job("late", start=at("21:30"))
    assert times.slots(late, local(21), local(22), LA) == [local(21, 30)]


def test_a_repeat_runs_once_through_the_missing_hour():
    look = job("look", start=every("30m"))
    got = times.slots(look, clock.utc(2027, 3, 14, 9, 30), clock.utc(2027, 3, 14, 10, 30), LA)
    assert got == [clock.utc(2027, 3, 14, 10, 0), clock.utc(2027, 3, 14, 10, 30)]


def test_a_repeat_runs_once_through_the_repeated_hour():
    look = job("look", start=every("30m"))
    got = times.slots(look, clock.utc(2027, 11, 7, 8, 0), clock.utc(2027, 11, 7, 10, 0), LA)
    assert got == [clock.utc(2027, 11, 7, 8, 30), clock.utc(2027, 11, 7, 10, 0)]


def test_next_slot():
    build = job("build", start=at("08:45", days="mon"))
    assert times.next_slot(build, local(9), LA) == local(8, 45, day=date(2026, 12, 14))
    assert times.next_slot(job("load", start=after("build")), local(9), LA) is None


def test_next_slot_is_none_when_the_rule_gives_nothing_in_the_span():
    build = job("build", start=at("08:45", days="mon"))
    assert times.next_slot(build, local(9), LA, days_ahead=3) is None
    assert times.next_slot(job("hand"), local(9), LA) is None


def test_local_day_is_the_local_calendar_day():
    assert times.local_day(local(21, 30), LA) == TUE
    assert times.local_day(clock.utc(2026, 12, 9, 5, 30), LA) == TUE


def test_a_day_that_loses_an_hour_is_23_hours_long():
    start, end = times.day_bounds(date(2027, 3, 14), LA)
    assert (clock.to_text(start), clock.to_text(end)) == (
        "2027-03-14T08:00:00Z",
        "2027-03-15T07:00:00Z",
    )
    assert end - start == timedelta(hours=23)


def test_a_day_that_gains_an_hour_is_25_hours_long():
    start, end = times.day_bounds(date(2027, 11, 7), LA)
    assert (clock.to_text(start), clock.to_text(end)) == (
        "2027-11-07T07:00:00Z",
        "2027-11-08T08:00:00Z",
    )
    assert end - start == timedelta(hours=25)


def test_an_ordinary_day_is_24_hours_long():
    start, end = times.day_bounds(TUE, LA)
    assert (start, end) == (local(0), local(0, day=WED))
