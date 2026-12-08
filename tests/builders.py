"""Small builders for the jobs and start rules the tests need."""

from dataclasses import replace
from datetime import UTC, date, datetime, time, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

from cats_eye import durations
from cats_eye.model import ALL_DAYS, After, At, Every, Job

LA = ZoneInfo("America/Los_Angeles")
TUE = date(2026, 12, 8)
WED = date(2026, 12, 9)

_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def job(key: str, **settings: Any) -> Job:
    """A job named like its key with a capital, running `true` in `.`; settings replace fields."""
    return replace(Job(key, key.capitalize(), "true", "."), **settings)


def _days(names: str) -> frozenset[int]:
    return frozenset(_DAYS.index(name) for name in names.split()) or ALL_DAYS


def at(*times: str, days: str = "") -> At:
    return At(tuple(time.fromisoformat(t) for t in times), _days(days))


def every(text: str, *, start: str = "00:00", until_success: bool = False) -> Every:
    return Every(durations.parse(text) // 60, time.fromisoformat(start), ALL_DAYS, until_success)


def after(key: str, either_way: bool = False) -> After:
    return After(key, either_way)


def local(h: int, m: int = 0, s: int = 0, *, day: date = TUE, tz: tzinfo = LA) -> datetime:
    """That local clock time, as UTC (worked out by the standard library, not by cats-eye)."""
    return datetime(day.year, day.month, day.day, h, m, s, tzinfo=tz).astimezone(UTC)
