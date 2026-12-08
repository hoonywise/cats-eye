"""Small builders for the jobs and start rules the tests need."""

from dataclasses import replace
from datetime import time
from typing import Any

from cats_eye import durations
from cats_eye.model import ALL_DAYS, After, At, Every, Job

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
