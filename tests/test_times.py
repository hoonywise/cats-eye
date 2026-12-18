import functools
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from zoneinfo import ZoneInfo

import pytest

from cats_eye import clock, times
from cats_eye.model import At, Every
from tests.builders import LA, TUE, WED, after, at, every, job, local

SYDNEY = ZoneInfo("Australia/Sydney")
LORD_HOWE = ZoneInfo("Australia/Lord_Howe")  # its clock moves by half an hour
SANTIAGO = ZoneInfo("America/Santiago")  # its clock moves at midnight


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


def test_slots_convert_a_day_with_few_zone_lookups(monkeypatch):
    calls: list[tuple[date, time]] = []
    real = times.local_to_utc

    def counting(day: date, t: time, tz: tzinfo) -> datetime:
        calls.append((day, t))
        return real(day, t, tz)

    monkeypatch.setattr(times, "local_to_utc", counting)
    tick = job("tick", start=every("1m"))
    got = times.slots(tick, local(0), local(0, day=WED), LA)
    assert len(got) == 24 * 60
    assert len(calls) <= 10


@functools.cache
def _one_time(day: date, t: time, tz: tzinfo) -> datetime:
    return times.local_to_utc(day, t, tz)


def _each_rule_time(rule: At | Every) -> list[time]:
    if isinstance(rule, At):
        return list(rule.times)
    first = rule.start.hour * 60 + rule.start.minute
    return [time(m // 60, m % 60) for m in range(first, 24 * 60, rule.minutes)]


def _slots_time_by_time(
    rule: At | Every, after: datetime, until: datetime, tz: tzinfo
) -> list[datetime]:
    """The plain way: each rule time of each day, from the day before to the day after, alone."""
    found: set[datetime] = set()
    day = times.local_day(after, tz) - timedelta(days=1)
    while day <= times.local_day(until, tz) + timedelta(days=1):
        if day.weekday() in rule.days:
            for t in _each_rule_time(rule):
                moment = _one_time(day, t, tz)
                if after < moment <= until:
                    found.add(moment)
        day += timedelta(days=1)
    return sorted(found)


_RULES_AROUND_A_CHANGE = [
    every("1m"),
    every("7m", start="00:03"),
    every("1h"),
    at("00:00", "00:30", "01:30", "01:45", "02:00", "02:15", "02:30", "02:59", "03:00", "23:30"),
    at("01:30", "02:30", "23:30", days="sat sun"),
]


@pytest.mark.parametrize(
    "tz, change_day",
    [
        pytest.param(LA, date(2027, 3, 14), id="los-angeles-forward"),
        pytest.param(LA, date(2027, 11, 7), id="los-angeles-back"),
        pytest.param(SYDNEY, date(2027, 10, 3), id="sydney-forward"),
        pytest.param(SYDNEY, date(2027, 4, 4), id="sydney-back"),
        pytest.param(LORD_HOWE, date(2027, 10, 3), id="lord-howe-forward-half-hour"),
        pytest.param(LORD_HOWE, date(2027, 4, 4), id="lord-howe-back-half-hour"),
        pytest.param(SANTIAGO, date(2027, 9, 5), id="santiago-forward-at-midnight"),
        pytest.param(SANTIAGO, date(2027, 4, 3), id="santiago-back-at-midnight"),
    ],
)
def test_slots_match_converting_each_time_alone_around_a_clock_change(tz, change_day):
    def midnight(day: date) -> datetime:
        return times.local_to_utc(day, time(0, 0), tz)

    one_day = timedelta(days=1)
    # The day must be a real change day, or the test passes without testing one (the zone rules
    # can change): one of the days around it is not 24 hours long. Santiago's clock moves at
    # midnight, so that day may be the one before or after.
    assert any(
        midnight(d + one_day) - midnight(d) != one_day
        for d in (change_day - one_day, change_day, change_day + one_day)
    ), f"{change_day} is not a clock change day in {tz}"
    windows = [(midnight(change_day - 2 * one_day), midnight(change_day + 3 * one_day))]
    windows += [
        (midnight(change_day + k * one_day), midnight(change_day + (k + 1) * one_day))
        for k in (-1, 0, 1)
    ]
    # Windows that start and end at odd moments all through the change, inside it too, and on
    # ordinary days a few days later, which reach no day of the change.
    for first, count in (
        (midnight(change_day) - timedelta(hours=3), 20),
        (midnight(change_day + 3 * one_day), 8),
    ):
        for k in range(count):
            start = first + timedelta(minutes=97 * k)
            windows += [(start, start + timedelta(hours=1)), (start, start + one_day)]
    for rule in _RULES_AROUND_A_CHANGE:
        tick = job("tick", start=rule)
        for start, end in windows:
            got = times.slots(tick, start, end, tz)
            assert got == _slots_time_by_time(rule, start, end, tz), (rule, start, end)
            assert all(moment.tzinfo is UTC for moment in got)
