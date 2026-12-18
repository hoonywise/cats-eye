"""Local clock times, daylight saving, and the times a job's rule gives. Pure: no system clock."""

import functools
from bisect import bisect_left, bisect_right
from datetime import UTC, date, datetime, time, timedelta, tzinfo

from cats_eye.model import At, Every, Job

_MINUTES_IN_DAY = 24 * 60
_SEARCH_LIMIT = _MINUTES_IN_DAY  # no real zone skips more than a day
_MIDNIGHT = time(0, 0)
_ONE_DAY = timedelta(days=1)
_ONE_HOUR = timedelta(hours=1)


def local_to_utc(day: date, t: time, tz: tzinfo) -> datetime:
    """The moment of that wall time. A time that does not exist runs at the next minute that
    does; a time that happens twice is the first of the two."""
    wall = datetime.combine(day, t)
    for step in range(_SEARCH_LIMIT + 1):
        moment = wall.replace(tzinfo=tz, fold=0).astimezone(UTC)
        if moment.astimezone(tz).replace(tzinfo=None) == wall:
            return moment
        if step == 0:
            wall = wall.replace(second=0, microsecond=0)
        wall += timedelta(minutes=1)
    raise ValueError(f"{day} {t} has no matching minute within a day in {tz}")


def local_day(moment: datetime, tz: tzinfo) -> date:
    return moment.astimezone(tz).date()


def day_bounds(day: date, tz: tzinfo) -> tuple[datetime, datetime]:
    """The moments of this local day's midnight and the next local day's midnight."""
    return (
        local_to_utc(day, time(0, 0), tz),
        local_to_utc(day + timedelta(days=1), time(0, 0), tz),
    )


def _wall_times(rule: At | Every) -> list[time]:
    if isinstance(rule, At):
        return list(rule.times)
    if rule.minutes <= 0:
        raise ValueError("a repeat needs a length above zero")
    first = rule.start.hour * 60 + rule.start.minute
    return [time(m // 60, m % 60) for m in range(first, _MINUTES_IN_DAY, rule.minutes)]


def slots(job: Job, after: datetime, until: datetime, tz: tzinfo) -> list[datetime]:
    """The job's rule times in (after, until], in UTC, sorted, with no repeats.

    Each is the moment local_to_utc gives for it, found with few lookups in the zone. A day that
    lasts as long in UTC as on the clock keeps one offset throughout, so each of its times is
    its midnight's moment plus the time since midnight. A day whose clock changes is taken hour
    by hour the same way, and only the times in the hour of the change go through local_to_utc
    one by one. A day or hour wholly outside the window is passed over, since its times fall
    between its own start's moment and its end's. This holds because no zone changes its offset
    twice in a day: in the time zone data the closest two changes are about a week apart.
    """
    rule = job.start
    if not isinstance(rule, At | Every) or until <= after:
        return []
    rule_times = _rule_times(rule)
    found: list[datetime] = []  # in order, in the window, without repeats
    alone: list[datetime] = []  # each converted alone: maybe repeats, maybe outside the window
    # One day of padding each side covers any shift between a wall time and its local day.
    day = local_day(after, tz) - _ONE_DAY
    last = local_day(until, tz) + _ONE_DAY
    start = local_to_utc(day, _MIDNIGHT, tz)
    while day <= last:
        end = local_to_utc(day + _ONE_DAY, _MIDNIGHT, tz)
        if day.weekday() in rule.days and after < end and start <= until:
            if end - start == _ONE_DAY:
                found += _steady(start, timedelta(0), _ONE_DAY, rule_times[1], after, until)
            else:
                steady, one_by_one = _changing_day(day, start, end, rule_times, after, until, tz)
                found += steady
                alone += one_by_one
        day += _ONE_DAY
        start = end
    if not alone:
        return found
    return sorted({moment for moment in (*found, *alone) if after < moment <= until})


@functools.lru_cache(maxsize=64)
def _rule_times(rule: At | Every) -> tuple[tuple[time, ...], tuple[timedelta, ...]]:
    """The rule's wall times, sorted and without repeats, and how long after midnight each is."""
    wall_times = tuple(sorted(set(_wall_times(rule))))
    return wall_times, tuple(_from_midnight(t) for t in wall_times)


def _from_midnight(t: time) -> timedelta:
    return timedelta(hours=t.hour, minutes=t.minute, seconds=t.second, microseconds=t.microsecond)


def _steady(
    midnight: datetime,
    lo: timedelta,
    hi: timedelta,
    from_midnight: tuple[timedelta, ...],
    after: datetime,
    until: datetime,
) -> list[datetime]:
    """The moments in (after, until] of the wall times from `lo` to before `hi` after midnight,
    in order, where the clock keeps one offset and `midnight` is midnight's moment by it."""
    first = max(bisect_left(from_midnight, lo), bisect_right(from_midnight, after - midnight))
    stop = min(bisect_left(from_midnight, hi), bisect_right(from_midnight, until - midnight))
    return [midnight + d for d in from_midnight[first:stop]]


def _changing_day(
    day: date,
    start: datetime,
    end: datetime,
    rule_times: tuple[tuple[time, ...], tuple[timedelta, ...]],
    after: datetime,
    until: datetime,
    tz: tzinfo,
) -> tuple[list[datetime], list[datetime]]:
    """A day whose clock changes, hour by hour, in the hours the window reaches: the moments of
    the hours that last an hour in UTC, in order and in the window, and the moments of the times
    in the hour of the change, each converted alone."""
    wall_times, from_midnight = rule_times
    hour_starts = [start, *(local_to_utc(day, time(h, 0), tz) for h in range(1, 24)), end]
    steady: list[datetime] = []
    alone: list[datetime] = []
    for h in range(24):
        begin, finish = hour_starts[h], hour_starts[h + 1]
        if finish <= after or until < begin:
            continue
        lo, hi = timedelta(hours=h), timedelta(hours=h + 1)
        if finish - begin == _ONE_HOUR:
            steady += _steady(begin - lo, lo, hi, from_midnight, after, until)
        else:
            first, stop = bisect_left(from_midnight, lo), bisect_left(from_midnight, hi)
            alone += (local_to_utc(day, t, tz) for t in wall_times[first:stop])
    return steady, alone


def next_slot(job: Job, after: datetime, tz: tzinfo, days_ahead: int = 8) -> datetime | None:
    found = slots(job, after, after + timedelta(days=days_ahead), tz)
    return found[0] if found else None
