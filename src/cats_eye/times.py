"""Local clock times, daylight saving, and the times a job's rule gives. Pure: no system clock."""

from datetime import UTC, date, datetime, time, timedelta, tzinfo

from cats_eye.model import At, Every, Job

_MINUTES_IN_DAY = 24 * 60
_SEARCH_LIMIT = _MINUTES_IN_DAY  # no real zone skips more than a day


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
    """The job's rule times in (after, until], in UTC, sorted, with no repeats."""
    rule = job.start
    if not isinstance(rule, At | Every) or until <= after:
        return []
    wall_times = _wall_times(rule)
    found: set[datetime] = set()
    # One day of padding each side covers any shift between a wall time and its local day.
    day = local_day(after, tz) - timedelta(days=1)
    last = local_day(until, tz) + timedelta(days=1)
    while day <= last:
        if day.weekday() in rule.days:
            for t in wall_times:
                moment = local_to_utc(day, t, tz)
                if after < moment <= until:
                    found.add(moment)
        day += timedelta(days=1)
    return sorted(found)


def next_slot(job: Job, after: datetime, tz: tzinfo, days_ahead: int = 8) -> datetime | None:
    found = slots(job, after, after + timedelta(days=days_ahead), tz)
    return found[0] if found else None
