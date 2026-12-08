from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from cats_eye import clock


def test_moments_are_stored_as_utc_text():
    assert clock.to_text(clock.utc(2026, 12, 8, 16, 45)) == "2026-12-08T16:45:00Z"
    assert clock.from_text("2026-12-08T16:45:00Z") == clock.utc(2026, 12, 8, 16, 45)


def test_a_moment_without_a_zone_is_refused():
    with pytest.raises(ValueError):
        clock.to_text(datetime(2026, 12, 8, 16, 45))


def test_a_moment_in_another_zone_is_stored_as_utc():
    la = datetime(2026, 12, 8, 8, 45, tzinfo=ZoneInfo("America/Los_Angeles"))
    assert clock.to_text(la) == "2026-12-08T16:45:00Z"


def test_shown_in_local_time_the_same_on_every_system():
    la = ZoneInfo("America/Los_Angeles")
    assert clock.show(clock.utc(2026, 12, 8, 18, 2), la) == "Tue Dec 8, 10:02 AM"
    assert clock.show_time(clock.utc(2026, 12, 8, 16, 45), la) == "8:45 AM"


def test_noon_and_midnight_are_shown_as_12():
    la = ZoneInfo("America/Los_Angeles")
    assert clock.show_time(clock.utc(2026, 12, 8, 20, 0), la) == "12:00 PM"
    assert clock.show_time(clock.utc(2026, 12, 8, 8, 0), la) == "12:00 AM"


def test_the_fake_clock_moves_only_when_told():
    fake = clock.FakeClock(clock.utc(2026, 12, 8, 9))
    assert fake.now() == clock.utc(2026, 12, 8, 9)
    fake.advance(hours=1, minutes=30, seconds=15)
    assert fake.now() == clock.utc(2026, 12, 8, 10, 30, 15)
    fake.set(clock.utc(2026, 12, 9))
    assert fake.now() == clock.utc(2026, 12, 9)


def test_the_system_clock_is_utc_without_microseconds():
    got = clock.SystemClock().now()
    assert got.utcoffset() == timedelta(0) and got.microsecond == 0
    assert abs(got - datetime.now(UTC)) < timedelta(seconds=5)


def test_the_local_zone_is_a_zone_info():
    assert isinstance(clock.local_zone(), ZoneInfo)
