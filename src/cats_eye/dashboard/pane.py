"""The job pane's document: what the page shows of one job.

Its state today, today's changes, the runs a move can take, the controls, the standing rules and
the recent runs, each already in words. Nothing here decides anything: whether a control can be
used now is the rules' own answer to its request, today's pieces are those of `today.shown`, and
the words of a piece or a run are those the day document and the command line use.

A removed job keeps its pane for its history. It says when the job was removed, and shows no
control but Stop, and Stop only while the rules still accept it: while its run goes on.
"""

import os
import sqlite3
from collections.abc import Iterable, Mapping
from datetime import datetime, tzinfo
from typing import Any

from cats_eye import durations, forecast, rules, store, times, today
from cats_eye.clock import show, show_day, show_time
from cats_eye.dashboard import day, forms
from cats_eye.model import ACTIVE, Change, Check, Job, Request, Run, State, Try

RECENT_RUNS = 10
NOTHING_TODAY = "nothing today"

# A piece in one of these states has not ended: it is going on, or still to come.
_NOT_ENDED = frozenset({forecast.PLANNED, *(state.value for state in ACTIVE)})
# The controls whose `off` is the rules' answer to a request of the same kind.
_ASKED = ("run_now", "skip", "stop", "on", "off")
# Each event a job can email about, as "Email me" says it, in the order it says them.
_EVENT_WORDS = (
    ("failed", "fails"),
    ("interrupted", "is interrupted"),
    ("late", "starts late"),
    ("check", "its check runs out"),
)


def document(
    conn: sqlite3.Connection, key: str, now: datetime, tz: tzinfo, *, live: bool
) -> dict[str, Any] | None:
    """The pane of the job `key`, a removed job's too; None when there is no such job. `live`
    says a scheduler is running (`ask.scheduler_is_live`): Run now is refused without one.

    Everything in it is read at one moment (`store.one_reading`)."""
    with store.one_reading(conn):
        return _document(conn, key, now, tz, live)


def _document(
    conn: sqlite3.Connection, key: str, now: datetime, tz: tzinfo, live: bool
) -> dict[str, Any] | None:
    job = store.get_job(conn, key)
    if job is None:
        return None
    state = store.load_state(conn, now)
    removed = key not in state.jobs
    on = not removed and job.on  # a removed job is never on
    names = {other.key: other.name for other in state.jobs.values()}
    recent = store.recent_runs(conn, key, RECENT_RUNS)
    lengths = store.success_lengths(conn, key)
    usual = forecast.usual_length(lengths, job.usual_length_s)
    if usual is None:
        usual_words = length_words = today.NO_ESTIMATE
    else:
        usual_words = durations.show(usual)
        length_words = f"{usual_words}, {'from its last good runs' if lengths else 'your estimate'}"
    return {
        "key": key,
        "name": job.name,
        "on": on,
        "removed": _removed_words(store.removed_at(conn, key), tz) if removed else None,
        "state": _state_today(today.shown(conn, now, tz, state=state).entries, key),
        "today": _changes_today(state.changes, key, now, tz),
        "moves": _moves(rules.runs_to_come_today(state, key, now, tz), tz),
        "controls": _controls(state, key, now, tz, live, on, recent, removed=removed),
        "rules": _rules(job, names, store.shared(conn), length_words, editable=not removed),
        "secrets": [text for owner, text in today.secret_notices(conn, tz) if owner == key],
        "edit": None if removed else forms.form_link(key),
        "usual": usual_words,
        "runs": _runs(conn, recent, tz),
    }


def _removed_words(at: datetime | None, tz: tzinfo) -> str:
    """The word "removed", then when, as the page writes a day and a time."""
    return day.REMOVED if at is None else f"{day.REMOVED} {show(at, tz)}"


def _state_today(entries: Iterable[today.Entry], key: str) -> str:
    """The job's first piece today that has not ended, else its last, as the day's row shows it:
    its symbol, then its words."""
    pieces = [(day.piece_state(entry), entry.row.what) for entry in entries if entry.job_key == key]
    if not pieces:
        return NOTHING_TODAY
    state, words = next((piece for piece in pieces if piece[0] in _NOT_ENDED), pieces[-1])
    return f"{day.SYMBOLS[state]} {words}"


def _changes_today(changes: Iterable[Change], key: str, now: datetime, tz: tzinfo) -> list[str]:
    """Each change of the job still to be used, in the order made. A change that has expired is
    left out: only no tick has dropped it yet."""
    mine = rules.changes_to_come(changes, key, now)
    lines: list[str] = []
    for change in mine:
        if change.kind == "skip" and change.slot is None:  # a job that starts after another
            lines.append("Its next run will be skipped.")
        elif change.kind == "skip" and change.slot is not None:
            due = rules.due_after_moves(mine, key, change.slot)
            lines.append(f"Its next run ({show(due, tz)}) will be skipped.")
        elif change.slot is not None and change.new_due_at is not None:
            old, new = show_time(change.slot, tz), show_time(change.new_due_at, tz)
            lines.append(f"Its {old} run is moved to {new}.")
    return lines


def _moves(to_come: Mapping[datetime, datetime], tz: tzinfo) -> list[dict[str, str]]:
    """The runs the Move control can take, in the order they would start: `from` is what a move
    request takes to name one (its slot's local time); a run already moved says so."""
    found: list[dict[str, str]] = []
    for slot, due in sorted(to_come.items(), key=lambda pair: (pair[1], pair[0])):
        label = show_time(slot, tz)
        if due != slot:
            label += f", moved to {show_time(due, tz)}"
        found.append({"from": slot.astimezone(tz).strftime("%H:%M"), "label": label})
    return found


def _controls(
    state: State,
    key: str,
    now: datetime,
    tz: tzinfo,
    live: bool,
    on: bool,
    recent: Iterable[Run],
    *,
    removed: bool,
) -> dict[str, dict[str, Any]]:
    """Whether each control is shown, and the rules' reason when it cannot be used now. Run again
    is Run now, shown when the job's run that ended last (by its end, then its id) failed or
    timed out: a run due later can end first, dropped while an earlier one still went. A removed
    job shows Stop alone, and only when the rules accept it: the rest it can no longer do."""
    off = {kind: rules.request(state, Request(kind, key), now, tz, live=live)[1] for kind in _ASKED}
    latest = max(
        (run for run in recent if run.state not in ACTIVE),
        key=lambda run: (run.ended_at or run.due_at, run.id),
        default=None,
    )
    failed = latest is not None and latest.state in rules.FAILED
    controls = {
        "run_now": _control(True, off["run_now"]),
        "rerun": _control(failed, off["run_now"]),
        "skip": _control(True, off["skip"]),
        "move": _control(True, rules.move_refusal(state, key, now, tz)),
        "stop": _control(True, off["stop"]),
        "on": _control(not on, off["on"]),
        "off": _control(on, off["off"]),
    }
    if removed:
        stops = off["stop"] is None
        return {kind: _control(kind == "stop" and stops, None) for kind in controls}
    return controls


def _control(shown: bool, off: str | None) -> dict[str, Any]:
    """A control not shown has no reason to give."""
    return {"shown": shown, "off": off if shown else None}


# ---------------------------------------------------------------- the standing rules


def _rules(
    job: Job,
    names: dict[str, str],
    shared: Mapping[str, str | None],
    length: str,
    *,
    editable: bool,
) -> list[dict[str, str]]:
    """The job's rules, one plain sentence each, in the order the pane shows them. When the job
    can be changed (it is not removed), each says where the form holds its setting (`edit`)."""
    lines = [
        _line("When", today.start_words(job, names)),
        _line("Shares", _shares(job, shared)),
        _line("Waits for", _waits_for(job.waits_for)),
        _line("If it fails", _if_it_fails(job)),
        _line(
            "Too long",
            "no limit"
            if job.too_long_s is None
            else f"it is stopped after {durations.show(job.too_long_s)}",
        ),
        _line("If missed", f"it may still start up to {durations.show(job.if_missed_s)} late"),
        _line("Late start", _late_start(job)),
        _line(
            "If interrupted",
            "it runs again, once" if job.if_interrupted == "run_again" else "it is left as it is",
        ),
    ]
    if job.not_yet:
        codes = [str(code) for code in sorted(job.not_yet)]
        if len(codes) == 1:
            lines.append(_line("Not yet", f"exit code {codes[0]} means not yet"))
        else:
            lines.append(_line("Not yet", f"exit codes {_listed(codes, 'and')} mean not yet"))
    lines += [
        _line("Email me", _email(job.email)),
        _runs_line(job),
        _line("Usual length", length),
    ]
    if editable:
        for line in lines:
            line["edit"] = forms.edit_link(job.key, line["label"])
    return lines


def _runs_line(job: Job) -> dict[str, str]:
    """A command's line says what runs and where; a SQL export's says where its file is saved."""
    if job.sql is None:
        return {"label": "Runs", "text": job.command, "more": _runs_more(job)}
    return {
        "label": "Runs",
        "text": f"a SQL export on {job.sql.connection}",
        "more": "saved to " + os.path.join(job.sql.folder, job.sql.file),
    }


def _runs_more(job: Job) -> str:
    """Where the command runs, then the stored secrets it is given, each by the name it has in
    the job's environment."""
    more = f"in {job.folder}"
    if not job.secrets:
        return more
    named = [f"{secret} as {env}" for env, secret in job.secrets.items()]
    noun = "secret" if len(named) == 1 else "secrets"
    return f"{more}, with the stored {noun} {_listed(named, 'and')}"


def _line(label: str, text: str) -> dict[str, str]:
    return {"label": label, "text": text}


def _shares(job: Job, shared: Mapping[str, str | None]) -> str:
    if not job.shares:
        return "nothing"
    return ", ".join(f"{shared.get(key) or key}: one job at a time" for key in job.shares)


def _waits_for(check: Check | None) -> str:
    if check is None:
        return "nothing"
    then = "it is skipped" if check.then == "skip" else "it runs anyway"
    every, up_to = durations.show(check.every_s), durations.show(check.up_to_s)
    what = (
        f"a query on {check.connection}"
        if check.query is not None
        else f'the check "{check.command}"'
    )
    return f"{what}, asked every {every} for up to {up_to}, then {then}"


def _if_it_fails(job: Job) -> str:
    wait = durations.show(job.retry_wait_s)
    if job.tries == 0:
        return "it does not try again"
    if job.tries == 1:
        return f"it tries again once, {wait} later"
    return f"it tries again {job.tries} times, {wait} apart"


def _late_start(job: Job) -> str:
    """The late-start time does nothing but send that email, so without it there is no alert."""
    if "late" not in job.email:
        return "no alert: late starts are not emailed"
    return f"an alert after {durations.show(job.late_start_s)} of waiting"


def _email(events: frozenset[str]) -> str:
    """When the job emails, with only the events it emails about; "it" before the first one
    that needs it."""
    said = [words for event, words in _EVENT_WORDS if event in events]
    if not said:
        return "never"
    if not said[0].startswith("its "):
        said[0] = f"it {said[0]}"
    return f"when {_listed(said, 'or')}"


def _listed(items: list[str], last: str) -> str:
    """`a`, `a and b`, `a, b and c` (or `or`)."""
    if len(items) == 1:
        return items[0]
    return f"{', '.join(items[:-1])} {last} {items[-1]}"


# ---------------------------------------------------------------- the recent runs


def _runs(conn: sqlite3.Connection, runs: list[Run], tz: tzinfo) -> list[dict[str, Any]]:
    """The recent runs, their tries asked for in one query."""
    tries = store.tries_of(conn, [run.id for run in runs])
    return [_run(run, tries[run.id], tz) for run in runs]


def _run(run: Run, tries: list[Try], tz: tzinfo) -> dict[str, Any]:
    """A recent run: its day, its start and end, its state in a symbol and in words (as `today`
    words a run with no plan item), the exit codes of its failed tries as `runs` says them
    (`today.exit_note`), and where its output is shown."""
    if run.started_at is None:
        span = ""
    elif run.ended_at is None:
        span = show_time(run.started_at, tz)
    else:
        span = f"{show_time(run.started_at, tz)} to {show_time(run.ended_at, tz)}"
    return {
        "id": run.id,
        "day": show_day(times.local_day(run.started_at or run.due_at, tz)),
        "span": span,
        "symbol": day.SYMBOLS[run.state.value],
        "words": today.run_words(run),
        "exit": today.exit_note(run, tries),
        "output": f"/runs/{run.id}",
    }
