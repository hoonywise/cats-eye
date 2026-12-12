"""A job as the job form shows it: the entry a jobs file holds for it, a key made from a name,
the defaults the form's fields start at, and where each setting the pane shows is on the form.

Nothing here decides whether a job can be saved: the rules read the entry as a jobs file reads
it, and their refusal names every mistake.
"""

import os
import re
from collections.abc import Collection, Mapping
from typing import Any

from cats_eye import durations, jobsfile
from cats_eye.model import Check, Job

FOLDER_MISSING = "The folder does not exist on this PC: {folder}"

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


def entry_of(job: Job) -> dict[str, Any]:
    """The job's entry as a jobs file holds it, without "on": the form does not turn a job on
    or off, so a saved entry leaves that as it is."""
    entry = jobsfile.job_to_dict(job)
    entry.pop("on", None)
    return entry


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
    saved before its folder is made, so this is never a refusal. A folder that cannot be looked
    at (no permission, a name too long) is not known to exist, so it is warned about the same
    way: `os.path.isdir` says False for it, where `Path.is_dir` would raise."""
    folder = entry.get("folder")
    if isinstance(folder, str) and not os.path.isdir(folder):
        return FOLDER_MISSING.format(folder=folder)
    return None


def edit_link(key: str, label: str) -> str:
    """Where the form holds the setting of the pane's line labelled `label`."""
    return f"/jobs/{key}/edit#{PART_OF_RULE[label]}"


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
