"""Durations as text ("5m") and as seconds."""

import re
from datetime import datetime

_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
_PATTERN = re.compile(r"([1-9][0-9]*)([smhd])")


def parse(text: str) -> int:
    match = _PATTERN.fullmatch(text)
    if match is None:
        raise ValueError(f"{text!r} is not a duration; write it like 90s, 5m, 2h or 1d")
    return int(match.group(1)) * _UNITS[match.group(2)]


def text(seconds: int) -> str:
    """The form parse reads back: the largest unit that divides evenly."""
    for unit in ("d", "h", "m"):
        if seconds % _UNITS[unit] == 0:
            return f"{seconds // _UNITS[unit]}{unit}"
    return f"{seconds}s"


def show(seconds: int) -> str:
    """For people: hours and minutes, or minutes and seconds, dropping a zero part."""
    if seconds >= 3600:
        hours, rest = divmod(seconds, 3600)
        minutes = rest // 60
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    if seconds >= 60:
        minutes, rest = divmod(seconds, 60)
        return f"{minutes}m {rest}s" if rest else f"{minutes}m"
    return f"{seconds}s"


def between(start: datetime, end: datetime) -> int:
    """Whole seconds from start to end; 0 when the clock was set back and end is before start."""
    return max(0, int((end - start).total_seconds()))
