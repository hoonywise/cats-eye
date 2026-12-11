"""The clock tests control, moments as text, and how a moment is shown to a person."""

from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Protocol
from zoneinfo import ZoneInfo

import tzlocal

_TEXT_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


class Clock(Protocol):
    def now(self) -> datetime:
        """The current moment: timezone-aware UTC, no microseconds."""
        ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC).replace(microsecond=0)


class FakeClock:
    def __init__(self, start: datetime) -> None:
        self._now = start

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: int = 0, minutes: int = 0, hours: int = 0) -> None:
        self._now += timedelta(seconds=seconds, minutes=minutes, hours=hours)

    def set(self, moment: datetime) -> None:
        self._now = moment


def utc(y: int, mo: int, d: int, h: int = 0, mi: int = 0, s: int = 0) -> datetime:
    return datetime(y, mo, d, h, mi, s, tzinfo=UTC)


def to_text(moment: datetime) -> str:
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("a moment needs a timezone")
    return moment.astimezone(UTC).strftime(_TEXT_FORMAT)


def from_text(text: str) -> datetime:
    return datetime.strptime(text, _TEXT_FORMAT).replace(tzinfo=UTC)


def local_zone() -> ZoneInfo:
    return tzlocal.get_localzone()


def show_time(moment: datetime, tz: tzinfo) -> str:
    local = moment.astimezone(tz)
    hour = local.hour % 12 or 12
    return f"{hour}:{local.minute:02d} {'AM' if local.hour < 12 else 'PM'}"


def show_day(day: date) -> str:
    """The day as `show` writes it: "Tue Dec 8"."""
    return f"{_DAYS[day.weekday()]} {_MONTHS[day.month - 1]} {day.day}"


def show(moment: datetime, tz: tzinfo) -> str:
    return f"{show_day(moment.astimezone(tz).date())}, {show_time(moment, tz)}"
