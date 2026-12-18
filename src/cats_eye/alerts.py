"""What an alert says, and the store of alerts waiting to be sent. An alert carries the job's
name, what happened, when and the exit code, and never a job's output or data."""

import logging
import sqlite3
from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta, tzinfo

from cats_eye import db, durations, mail, secrets
from cats_eye.clock import Clock, from_text, show, show_time, to_text
from cats_eye.model import WORDS, Job, Run, RunState, Try

_log = logging.getLogger("cats_eye.scheduler")  # alerts are sent by the scheduler
RETRY_S = 300
KINDS = frozenset({"failed", "interrupted", "rerun", "late", "check"})
_WITH_JOBS_AFTER = frozenset({"failed", "interrupted", "check"})


def _first_line(kind: str, name: str, run: Run, tz: tzinfo) -> tuple[str, str]:
    """The subject's ending and the first line of the body."""
    if kind == "failed":
        if run.state is RunState.TIMED_OUT:
            return "timed out", f"{name} ran longer than its limit and was stopped."
        return "failed", f"{name} failed."
    if kind == "interrupted":
        return (
            "was interrupted",
            f"{name} was interrupted. Its result is unknown, and it was not run again.",
        )
    if kind == "rerun":
        return "was interrupted", f"{name} was interrupted. It is being run again."
    if kind == "late":
        state = (
            RunState.WAITING_CHECK if run.state is RunState.WAITING_CHECK else RunState.WAITING_TURN
        )
        due = show_time(run.due_at, tz)
        return "has not started", f"{name} was due at {due} and is still {WORDS[state]}."

    return "was skipped", f"{name} was skipped because its check did not pass in time."


# A try cats-eye ended itself: its row may hold the kill's code (older rows do), not the job's.
_ENDED_BY_US = (RunState.TIMED_OUT.value, RunState.STOPPED.value)


def compose(
    kind: str,
    job: Job,
    run: Run,
    tries: Sequence[Try],
    tz: tzinfo,
    *,
    not_run_after: int = 0,
    when: datetime | None = None,
) -> tuple[str, str]:
    """The subject and body of one alert. It reads nothing but its arguments."""
    if kind not in KINDS:
        raise ValueError(f"unknown alert kind: {kind}")
    name = " ".join(job.name.split())  # one line, so a name cannot add mail headers
    ending, first = _first_line(kind, name, run, tz)
    lines = [first]
    moment = when or run.ended_at
    if moment is not None:
        lines.append(f"When: {show(moment, tz)}")
    if tries and tries[-1].exit_code is not None and tries[-1].result not in _ENDED_BY_US:
        lines.append(f"Exit code: {tries[-1].exit_code}")
    if len(tries) > 1:
        lines.append(f"Tries: {len(tries)}")
    if kind in _WITH_JOBS_AFTER and not_run_after > 0:
        noun = "job" if not_run_after == 1 else "jobs"
        lines.append(f"{not_run_after} {noun} after it did not run.")
    return f"cats-eye: {name} {ending}", "\n".join(lines) + "\n"


def fallback(kind: str, job_key: str, job_name: str, when: datetime, tz: tzinfo) -> tuple[str, str]:
    """The subject and body for an alert `compose` could not write, or whose job or run could
    not be found, so the event is still told. Built from safe parts only."""
    name = " ".join(job_name.split()) or job_key  # one line, so a name cannot add mail headers
    return (
        f"cats-eye: {name} needs attention",
        f"Something happened to {name} ({kind}) at {show(when, tz)}, "
        "but cats-eye could not describe it.\n"
        f"Run: python -m cats_eye runs {job_key}\n",
    )


def scheduler_error(when: datetime, tz: tzinfo) -> tuple[str, str]:
    """The subject and body of the one alert sent when the scheduler starts failing to work out
    what to start."""
    return (
        "cats-eye: the scheduler hit an error",
        f"The scheduler could not work out what to start at {show(when, tz)}. "
        "Jobs may not start until this is fixed.\n"
        "Run: python -m cats_eye doctor\n",
    )


def period_of(periods: Sequence[tuple[datetime, datetime]], due: datetime) -> int:
    """Which of the periods cats-eye was not running, each (from, to) in order, a run missed or
    starting late is told under: the last one that began at or before its due time, else the
    first. A run that came due while cats-eye ran but could not work out what to start is told
    under the period before it."""
    found = 0
    for index, (down_from, _) in enumerate(periods):
        if down_from <= due:
            found = index
    return found


def compose_downtime(
    periods: Sequence[tuple[datetime, datetime]],
    missed: Sequence[tuple[Job, Run]],
    late: Sequence[tuple[Job, Run]],
    tz: tzinfo,
) -> tuple[str, str]:
    """The subject and body of the one alert after the scheduler was not running, for each period
    it was not, (from, to) in order: how long in all, then each period with what was missed and
    what is starting late, which may still wait for its check or its turn; a run is told under
    the period it came due in (`period_of`). A blank line comes between periods, and a list that
    is empty has no line. Each job is named once in a list, in order of its earliest due time:
    `<name> (due <time>)` for one run, `<name> (<N> runs, last due <time>)` for several. A time
    on another day than the one its period ended on shows its day."""

    def listed(pairs: Sequence[tuple[Job, Run]], back_day: date) -> str:
        def due(moment: datetime) -> str:
            same_day = moment.astimezone(tz).date() == back_day
            return show_time(moment, tz) if same_day else show(moment, tz)

        by_job: dict[str, tuple[Job, list[datetime]]] = {}
        for job, run in pairs:
            by_job.setdefault(job.key, (job, []))[1].append(run.due_at)
        ordered = sorted(
            by_job.values(),
            key=lambda entry: (min(entry[1]), entry[0].name.casefold(), entry[0].key),
        )
        parts = []
        for job, dues in ordered:
            name = " ".join(job.name.split())  # one line, so a name cannot add mail headers
            if len(dues) == 1:
                parts.append(f"{name} (due {due(dues[0])})")
            else:
                parts.append(f"{name} ({len(dues)} runs, last due {due(max(dues))})")
        return ", ".join(parts)

    paragraphs = []
    for index, (down_from, back_at) in enumerate(periods):
        back_day = back_at.astimezone(tz).date()
        missed_here = [p for p in missed if period_of(periods, p[1].due_at) == index]
        late_here = [p for p in late if period_of(periods, p[1].due_at) == index]
        lines = [f"cats-eye was not running from {show(down_from, tz)} to {show(back_at, tz)}."]
        if missed_here:
            lines.append(f"Missed: {listed(missed_here, back_day)}")
        if late_here:
            lines.append(f"Starting late: {listed(late_here, back_day)}")
        paragraphs.append("\n".join(lines) + "\n")
    seconds = sum(
        max(0, int((back_at - down_from).total_seconds())) for down_from, back_at in periods
    )
    return f"cats-eye was not running for {durations.show(seconds)}", "\n".join(paragraphs)


def keepalive_quiet(last: datetime, tz: tzinfo) -> tuple[str, str]:
    """The subject and body of the one alert sent when the keep-alive stops checking in."""
    return (
        "cats-eye: the keep-alive has stopped checking in",
        f"The keep-alive last checked in at {show(last, tz)}. cats-eye will not come back after "
        "the next restart of this PC until it is fixed.\n"
        "Run: python -m cats_eye doctor\n",
    )


def clock_behind(through: datetime, now: datetime, tz: tzinfo) -> tuple[str, str]:
    """The subject and body of the one alert sent when the PC's clock is found behind what
    cats-eye has already planned. It says what is known, not which of the two causes it is: the
    clock was ahead before, or it is behind now."""
    return (
        "cats-eye: the PC's clock went back, so scheduled jobs will not start",
        f"The PC's clock now reads {show(now, tz)}. cats-eye had already planned every job up to "
        f"{show(through, tz)}, so no scheduled job will start until the clock reaches it. Either "
        "the clock was ahead before, or it is behind now.\n"
        "A job can still be started by hand: python -m cats_eye run-now <job>\n"
        "Run: python -m cats_eye doctor\n",
    )


def record(
    conn: sqlite3.Connection,
    kind: str,
    run_id: int | None,
    job_key: str | None,
    subject: str,
    body: str,
    now: datetime,
) -> bool:
    """Keep an alert to send. False when that event was already recorded for that run."""
    with db.transaction(conn):
        added = conn.execute(
            "INSERT OR IGNORE INTO alerts (kind, run_id, job_key, created_at, subject, body) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (kind, run_id, job_key, to_text(now), subject, body),
        )
    return added.rowcount == 1


def _reason(error: Exception) -> str:
    """What is kept of a failure to send, on one line: the sentence of an error that is built
    to be safe (mail's own and the password store's); of any other only its kind, since its text
    could echo a password."""
    if isinstance(error, mail.NotSetUp | mail.SendFailed | secrets.Unavailable):
        text = " ".join(str(error).split())[:300]
        if text:
            return text
    return f"the email could not be sent ({type(error).__name__})"


class Outbox:
    """Sends the waiting alerts, and remembers an alert it sent but could not mark sent (the
    database was locked or the disk failed), so the next pass retries only the mark and the email
    does not go out again. The memory is this object's, so whoever sends owns one. A process that
    dies in between may send that alert once more: a duplicate is better than a lost alert."""

    def __init__(self) -> None:
        self._unmarked: dict[int, datetime] = {}  # alert id -> when it was sent

    def _mark(self, conn: sqlite3.Connection, alert_id: int, sent_at: datetime) -> bool:
        """Mark one alert sent; False (kept to retry) when the database cannot take it."""
        try:
            with db.transaction(conn):
                conn.execute(
                    "UPDATE alerts SET sent_at = ?, last_error = NULL, error_at = NULL, "
                    "next_try_at = NULL WHERE id = ? AND sent_at IS NULL",
                    (to_text(sent_at), alert_id),
                )
        except Exception as error:  # only its kind is logged: its text could quote a password
            self._unmarked[alert_id] = sent_at
            _log.error(
                "alert %d was sent but could not be marked sent (%s); the mark is tried again",
                alert_id,
                type(error).__name__,
            )
            return False
        self._unmarked.pop(alert_id, None)
        return True

    def send_pending(
        self,
        conn: sqlite3.Connection,
        now: datetime,
        *,
        send: Callable[[sqlite3.Connection, str, str], None] = mail.send_now,
        clock: Clock | None = None,
    ) -> int:
        """Send each alert that is waiting, fewest tries first, then oldest. Returns how many were
        sent.

        The first failure ends the pass and is kept on that alert, with when it happened. Every
        alert still waiting gets its next try RETRY_S after the moment of the failure (the clock's
        time when one is given, else `now`). Until then no alert is tried, one recorded since
        included, so a mail server that does not answer costs at most one slow failure per
        RETRY_S. A wait whose failure is later than `now` is over: the clock was set back. An
        alert the server keeps refusing drops behind newer ones instead of holding them back. An
        alert that was sent but could not be marked sent is not sent again: only its mark is
        retried. A failure to send never raises."""
        for alert_id, sent_at in list(self._unmarked.items()):
            if not self._mark(conn, alert_id, sent_at):
                return 0
        due = conn.execute(
            "SELECT * FROM alerts WHERE sent_at IS NULL ORDER BY attempts, id"
        ).fetchall()
        waits = {from_text(row["next_try_at"]) for row in due if row["next_try_at"] is not None}
        if any(wait - timedelta(seconds=RETRY_S) <= now < wait for wait in waits):
            return 0
        sent = 0
        for row in due:
            try:
                send(conn, row["subject"], row["body"])
            except Exception as error:
                failed_at = clock.now() if clock is not None else now
                next_try = to_text(failed_at + timedelta(seconds=RETRY_S))
                with db.transaction(conn):
                    conn.execute(
                        "UPDATE alerts SET attempts = attempts + 1, last_error = ?, error_at = ? "
                        "WHERE id = ?",
                        (_reason(error), to_text(failed_at), row["id"]),
                    )
                    conn.execute(
                        "UPDATE alerts SET next_try_at = ? WHERE sent_at IS NULL", (next_try,)
                    )
                return sent
            sent += 1
            if not self._mark(conn, row["id"], now):
                break  # the database is not taking writes: the rest waits for the next pass
        return sent


def send_pending(
    conn: sqlite3.Connection,
    now: datetime,
    *,
    send: Callable[[sqlite3.Connection, str, str], None] = mail.send_now,
    clock: Clock | None = None,
) -> int:
    """`Outbox.send_pending` with an outbox that forgets: for a caller that sends once."""
    return Outbox().send_pending(conn, now, send=send, clock=clock)


def waiting(conn: sqlite3.Connection) -> tuple[int, str | None]:
    """How many alerts are unsent, and the latest error of any of them."""
    count = conn.execute("SELECT COUNT(*) FROM alerts WHERE sent_at IS NULL").fetchone()[0]
    error = conn.execute(
        "SELECT last_error FROM alerts WHERE sent_at IS NULL AND last_error IS NOT NULL "
        "ORDER BY error_at DESC, id DESC LIMIT 1"
    ).fetchone()
    return count, None if error is None else error["last_error"]


def unsent_sentence(count: int, error: str | None) -> str:
    """`1 alert has not been sent: <error>`, saying how many are waiting and the latest error."""
    many = "1 alert has" if count == 1 else f"{count} alerts have"
    return f"{many} not been sent" + (f": {error}" if error else "")
