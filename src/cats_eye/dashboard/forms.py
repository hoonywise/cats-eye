"""A job as the job form shows it: the entry a jobs file holds for it, a key made from a name,
the defaults the form's fields start at, and where each setting the pane shows is on the form.
Also the requests a drag on the timeline becomes: a move of today's run, or the job saved with
the dragged time changed from now on.

Whether a job can be saved is the rules' answer: they read the entry as a jobs file reads it, and
their refusal names every mistake. Two checks come before them, as the rules do not know what is
set up here: a job saved from the page may name only secrets and database connections set up here
(`unknown_secrets`, `unknown_connections`).
"""

import os
import re
from collections.abc import Collection, Mapping
from datetime import datetime, time, tzinfo
from typing import Any

from cats_eye import durations, rules, sql_files, times
from cats_eye.model import SECRET_NAME, Check, Job, Request, State

FOLDER_MISSING = "The folder does not exist on this PC: {folder}"
SECRET_UNKNOWN = '"{name}" is not set up here; add it on the settings page first'
CONNECTION_UNKNOWN = (
    'the database connection "{name}" is not set up here; add it on the settings page first'
)
ONLY_TODAY = "it can only be moved within today"
TWICE_TODAY = "that time comes twice today, and a drag can only choose the first"

# The id of the form's part that holds each setting, by the label of its line in the pane.
PART_OF_RULE = {
    "When": "when",
    "Shares": "shares",
    "Waits for": "check",
    "If it fails": "if-fails",
    "Too long": "too-long",
    "If missed": "if-missed",
    "Late start": "late-start",
    "If interrupted": "if-interrupted",
    "Not yet": "not-yet",
    "Email me": "email",
    "Runs": "runs",
    "Usual length": "usual-length",
}

# Each event a job can email about, with the form's words for it, in the jobs file's order.
EMAIL_EVENTS = (
    ("failed", "it fails"),
    ("interrupted", "it is interrupted"),
    ("late", "it starts late"),
    ("check", "its check runs out"),
)

_NOT_IN_A_KEY = re.compile(r"[^a-z0-9]+")


class Refused(Exception):
    """A drag that cannot become a request. Its text is the reason, in the rules' words where
    they have one."""


def entry_of(job: Job) -> dict[str, Any]:
    """The job's entry as a jobs file holds it, without "on" (`rules.entry_of`): the form is
    filled from it and sends it back as `was`, which the rules compare with the job as it is."""
    return rules.entry_of(job)


def key_from_name(name: str, taken: Collection[str]) -> str:
    """A key for a job called `name`: lowercase, each run of other characters than a-z and 0-9
    one hyphen, none at the ends; "job" when nothing is left; then "-2", "-3"... until it is
    not `taken`."""
    key = _NOT_IN_A_KEY.sub("-", name.lower()).strip("-") or "job"
    if key not in taken:
        return key
    number = 2
    while f"{key}-{number}" in taken:
        number += 1
    return f"{key}-{number}"


def folder_warning(entry: Mapping[str, Any]) -> str | None:
    """A warning when the entry's folder is text that names no folder on this PC; a job may be
    saved before its folder is made, so this is never a refusal. A SQL export's folder is the one
    in its `sql`. A folder that cannot be looked at (no permission, a name too long) is not known
    to exist, so it is warned about the same way: `os.path.isdir` says False for it, where
    `Path.is_dir` would raise."""
    sql = entry.get("sql")
    folder = sql.get("folder") if isinstance(sql, Mapping) else entry.get("folder")
    if isinstance(folder, str) and not os.path.isdir(folder):
        return FOLDER_MISSING.format(folder=folder)
    return None


def unknown_secrets(entry: Mapping[str, Any], defined: Collection[str]) -> list[str]:
    """One mistake for each secret name the entry gives the job that is not `defined`, each name
    once, in order of name. An entry whose secrets are not a mapping has none to check, nor a
    name no stored secret can have (empty, or `Report_Token`): the rules refuse those, saying
    what a name must be, where this would send the owner to add one the settings page refuses."""
    given = entry.get("secrets")
    if not isinstance(given, Mapping):
        return []
    names = sorted(
        {name for name in given.values() if isinstance(name, str) and SECRET_NAME.fullmatch(name)}
    )
    return [SECRET_UNKNOWN.format(name=name) for name in names if name not in defined]


def unknown_connections(entry: Mapping[str, Any], defined: Collection[str]) -> list[str]:
    """One mistake for each database connection name the entry's `sql` and `waits_for` give that
    is not `defined`, each name once, in order of name. A part that is not a mapping has none to
    check, nor has a name no connection can have: the rules refuse those, as for secrets."""
    names: set[str] = set()
    for part in (entry.get("sql"), entry.get("waits_for")):
        if isinstance(part, Mapping):
            name = part.get("connection")
            if isinstance(name, str) and SECRET_NAME.fullmatch(name):
                names.add(name)
    return [CONNECTION_UNKNOWN.format(name=name) for name in sorted(names - set(defined))]


def file_name_today(pattern: str, now: datetime, tz: tzinfo) -> dict[str, str | None]:
    """What a SQL export's file name pattern makes today: its name, or the sentence that says why
    it makes none."""
    problem = sql_files.file_name_problem(pattern)
    if problem is not None:
        return {"name": None, "problem": problem}
    return {"name": sql_files.file_name(pattern, now.astimezone(tz)), "problem": None}


def form_link(key: str) -> str:
    """Where the job's whole form is."""
    return f"/jobs/{key}/edit"


def edit_link(key: str, label: str) -> str:
    """Where the form holds the setting of the pane's line labelled `label`."""
    return f"{form_link(key)}#{PART_OF_RULE[label]}"


def defaults() -> dict[str, Any]:
    """The values a new job's fields start at: the jobs file's defaults, as it writes them."""
    job, check = Job("", "", "", ""), Check("")
    return {
        "if_missed": durations.text(job.if_missed_s),
        "late_start": durations.text(job.late_start_s),
        "tries": job.tries,
        "if_interrupted": job.if_interrupted,
        "email": job.email,
        "check_every": durations.text(check.every_s),
        "check_up_to": durations.text(check.up_to_s),
        "check_then": check.then,
    }


def move_request(
    job: Job, from_at: datetime, to_at: datetime, now: datetime, tz: tzinfo
) -> Request:
    """The move a drag of today's run from `from_at` (its slot) to `to_at` is sent as: both as
    local clock times, as the command line's `move` takes them. Refused when either moment is not
    on now's local day: `move` takes clock times for today, so a moment of another day would move
    the wrong run; and refused when `to_at` is the second of a repeated hour, which `move` would
    read as the first. `to_at` is taken to the minute (`_minute`). Whether the run can be moved
    there is for the rules' `move`."""
    to_at = _minute(to_at)
    day = times.local_day(now, tz)
    if times.local_day(from_at, tz) != day or times.local_day(to_at, tz) != day:
        raise Refused(ONLY_TODAY)
    clock = rules.clock_time(_clock(to_at, tz))
    assert clock is not None  # _clock writes HH:MM
    if times.local_to_utc(day, clock, tz) != to_at:
        raise Refused(TWICE_TODAY)  # `move` reads the clock time as the first of the two
    return Request("move", job.key, {"from": _clock(from_at, tz), "to": _clock(to_at, tz)})


def retime_request(
    state: State,
    job_key: str,
    from_at: datetime,
    to_at: datetime,
    now: datetime,
    tz: tzinfo,
    to_time: time | None = None,
) -> Request:
    """The job saved with its time `from_at` changed to `to_at` from now on: its entry
    (`rules.entry_of`, so it is left on or off as it is) with that one time replaced where it is
    and the days kept. The time replaced is the one whose run is at `from_at` (`rules.time_at`):
    a 02:30 dragged from its 3:00 run on the spring-forward day is 02:30. The new time is
    `to_time` when it was typed (`to_at` is then its moment today: a 02:30 typed on the
    spring-forward day is saved as 02:30, though it runs at 3:00 that day), else `to_at`'s clock
    time. `to_at` is taken to the minute (`_minute`). Refused with `rules.retime_refusal`'s reason,
    judged for `to_at`. Its `was` is the entry it was made from, as the job form sends it: a
    change to the job before the rules apply it refuses it."""
    to_at = _minute(to_at)
    refusal = rules.retime_refusal(state, job_key, from_at, to_at, now, tz)
    if refusal is not None:
        raise Refused(refusal)
    job = state.jobs[job_key]
    found = rules.time_at(job, from_at, tz)
    assert found is not None  # retime_refusal refuses a from_at that is none of its times
    entry = rules.entry_of(job)
    dragged = found.strftime("%H:%M")
    new = _clock(to_at, tz) if to_time is None else to_time.strftime("%H:%M")
    start = entry["start"]
    entry["start"] = {**start, "at": [new if at == dragged else at for at in start["at"]]}
    return Request("save_job", job_key, {"job": entry, "new": False, "was": rules.entry_of(job)})


def today_at(text: str, now: datetime, tz: tzinfo) -> datetime:
    """The moment of the clock time `text` (HH:MM) on now's local day, as `move` reads its times:
    the pane's Move dialog asks for "from now on" with clock times. Refused, in `move`'s words,
    for a text that is not HH:MM."""
    found = rules.clock_time(text)
    if found is None:
        raise Refused(rules.NOT_A_TIME.format(text=text))
    return times.local_to_utc(times.local_day(now, tz), found, tz)


def _minute(moment: datetime) -> datetime:
    """The moment with no seconds: the page sends whole minutes, as a jobs file and `move` hold
    times, so a moment with seconds is taken as the minute it is in."""
    return moment.replace(second=0, microsecond=0)


def _clock(moment: datetime, tz: tzinfo) -> str:
    """The moment's local clock time as HH:MM, as a jobs file and `move` write it."""
    return moment.astimezone(tz).strftime("%H:%M")
