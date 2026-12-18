import sqlite3
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from cats_eye import alerts, db, mail
from cats_eye.clock import FakeClock
from cats_eye.model import Run, RunState, Try
from tests.builders import LA, job, local
from tests.conftest import FakeKeyring

FAILED = Run(
    7,
    "refresh",
    "schedule",
    local(8, 45),
    RunState.FAILED,
    local(8, 45),
    ended_at=local(10, 2),
    tries_used=2,
)
REFRESH = job("refresh", name="Dashboard refresh")
TRIES = [
    Try(1, 7, 1, local(8, 45), local(9), 3, "failed", "x"),
    Try(2, 7, 2, local(9, 5), local(10, 2), 3, "failed", "y"),
]


def test_what_a_failure_email_says():
    subject, body = alerts.compose("failed", REFRESH, FAILED, TRIES, LA, not_run_after=2)
    assert subject == "cats-eye: Dashboard refresh failed"
    assert body == (
        "Dashboard refresh failed.\n"
        "When: Tue Dec 8, 10:02 AM\n"
        "Exit code: 3\n"
        "Tries: 2\n"
        "2 jobs after it did not run.\n"
    )


@pytest.mark.parametrize(
    "kind, state, subject, first_line",
    [
        (
            "failed",
            RunState.TIMED_OUT,
            "cats-eye: Dashboard refresh timed out",
            "Dashboard refresh ran longer than its limit and was stopped.",
        ),
        (
            "interrupted",
            RunState.INTERRUPTED,
            "cats-eye: Dashboard refresh was interrupted",
            "Dashboard refresh was interrupted. Its result is unknown, and it was not run again.",
        ),
        (
            "rerun",
            RunState.WAITING_TURN,
            "cats-eye: Dashboard refresh was interrupted",
            "Dashboard refresh was interrupted. It is being run again.",
        ),
        (
            "late",
            RunState.WAITING_TURN,
            "cats-eye: Dashboard refresh has not started",
            "Dashboard refresh was due at 8:45 AM and is still waiting its turn.",
        ),
        (
            "late",
            RunState.WAITING_CHECK,
            "cats-eye: Dashboard refresh has not started",
            "Dashboard refresh was due at 8:45 AM and is still waiting for a check.",
        ),
        (
            "check",
            RunState.SKIPPED,
            "cats-eye: Dashboard refresh was skipped",
            "Dashboard refresh was skipped because its check did not pass in time.",
        ),
    ],
)
def test_what_the_other_emails_say(kind: str, state: RunState, subject: str, first_line: str):
    got_subject, body = alerts.compose(kind, REFRESH, replace(FAILED, state=state), [], LA)
    assert got_subject == subject and body.splitlines()[0] == first_line


def test_the_jobs_after_it_line_is_in_the_right_emails_only():
    def lines(kind: str, state: RunState, count: int) -> list[str]:
        return alerts.compose(
            kind, REFRESH, replace(FAILED, state=state), [], LA, not_run_after=count
        )[1].splitlines()

    assert "1 job after it did not run." in lines("failed", RunState.TIMED_OUT, 1)
    assert "3 jobs after it did not run." in lines("interrupted", RunState.INTERRUPTED, 3)
    assert "1 job after it did not run." in lines("check", RunState.SKIPPED, 1)
    assert not any("after it" in line for line in lines("failed", RunState.FAILED, 0))
    assert not any("after it" in line for line in lines("rerun", RunState.WAITING_TURN, 2))
    assert not any("after it" in line for line in lines("late", RunState.WAITING_TURN, 2))


def test_lines_that_do_not_apply_are_left_out():
    one_try = replace(FAILED, tries_used=1)
    _, body = alerts.compose("failed", REFRESH, one_try, TRIES[:1], LA)
    assert body == "Dashboard refresh failed.\nWhen: Tue Dec 8, 10:02 AM\nExit code: 3\n"
    no_code = [replace(TRIES[0], exit_code=None)]
    _, body = alerts.compose("failed", REFRESH, one_try, no_code, LA)
    assert "Exit code" not in body
    not_ended = replace(FAILED, ended_at=None)
    _, body = alerts.compose(
        "rerun", REFRESH, replace(not_ended, state=RunState.WAITING_TURN), [], LA
    )
    assert body == "Dashboard refresh was interrupted. It is being run again.\n"


def test_the_moment_of_the_event_can_be_given():
    waiting = replace(FAILED, state=RunState.WAITING_TURN, ended_at=None)
    _, body = alerts.compose("late", REFRESH, waiting, [], LA, when=local(9, 45))
    assert body.splitlines()[1] == "When: Tue Dec 8, 9:45 AM"


def test_an_email_never_carries_output():
    noisy = [replace(t, output="secret rows") for t in TRIES]
    subject, body = alerts.compose("failed", REFRESH, FAILED, noisy, LA)
    assert "secret rows" not in subject + body


def test_a_job_name_cannot_break_the_subject_line():
    odd = job("refresh", name="Dashboard\r\nBcc: someone@example.com")
    subject, _ = alerts.compose("failed", odd, FAILED, [], LA)
    assert "\n" not in subject and "\r" not in subject


def test_an_unknown_kind_is_refused():
    with pytest.raises(ValueError):
        alerts.compose("party", REFRESH, FAILED, [], LA)


def test_one_email_per_event_for_one_run(home: Path):
    conn = db.connect(home)
    assert alerts.record(conn, "failed", 7, "refresh", "s", "b", local(10, 2)) is True
    assert alerts.record(conn, "failed", 7, "refresh", "s", "b", local(10, 3)) is False
    assert alerts.waiting(conn) == (1, None)


def test_different_events_or_runs_are_each_recorded(home: Path):
    conn = db.connect(home)
    assert alerts.record(conn, "failed", 7, "refresh", "s", "b", local(10, 2))
    assert alerts.record(conn, "late", 7, "refresh", "s", "b", local(10, 2))
    assert alerts.record(conn, "failed", 8, "refresh", "s", "b", local(10, 2))
    assert alerts.waiting(conn) == (3, None)


def test_alerts_with_no_run_are_always_recorded(home: Path):
    conn = db.connect(home)
    assert alerts.record(conn, "down", None, None, "s", "b", local(10, 2))
    assert alerts.record(conn, "down", None, None, "s", "b", local(10, 3))
    assert alerts.waiting(conn) == (2, None)


def test_a_send_that_fails_is_tried_again_later(home: Path):
    conn = db.connect(home)
    alerts.record(conn, "failed", 7, "refresh", "s", "b", local(10, 2))

    def broken(conn: object, subject: str, body: str) -> None:
        raise mail.SendFailed("no route to the mail server")

    assert alerts.send_pending(conn, local(10, 2), send=broken) == 0
    assert alerts.waiting(conn) == (1, "no route to the mail server")
    sent: list[str] = []
    assert alerts.send_pending(conn, local(10, 6), send=lambda c, s, b: sent.append(s)) == 0
    assert alerts.send_pending(conn, local(10, 7), send=lambda c, s, b: sent.append(s)) == 1
    assert sent == ["s"] and alerts.waiting(conn) == (0, None)
    row = conn.execute("SELECT attempts, sent_at FROM alerts").fetchone()
    assert row["attempts"] == 1 and row["sent_at"] is not None


def test_a_sent_alert_is_never_sent_again(home: Path):
    conn = db.connect(home)
    alerts.record(conn, "failed", 7, "refresh", "s", "b", local(10, 2))
    sent: list[str] = []
    assert alerts.send_pending(conn, local(10, 2), send=lambda c, s, b: sent.append(s)) == 1
    assert alerts.send_pending(conn, local(11), send=lambda c, s, b: sent.append(s)) == 0
    assert alerts.record(conn, "failed", 7, "refresh", "s", "b", local(11)) is False
    assert sent == ["s"]


def next_tries(conn) -> list[str | None]:
    return [
        row["next_try_at"] for row in conn.execute("SELECT next_try_at FROM alerts ORDER BY id")
    ]


def test_alerts_go_oldest_first_and_the_first_failure_ends_the_pass(home: Path):
    conn = db.connect(home)
    for run_id, subject in [(1, "first"), (2, "second"), (3, "third")]:
        alerts.record(conn, "failed", run_id, "refresh", subject, "b", local(10, run_id))
    tried: list[str] = []

    def send(c: object, subject: str, body: str) -> None:
        tried.append(subject)
        if subject == "second":
            raise mail.SendFailed("rejected")

    assert alerts.send_pending(conn, local(11), send=send) == 1
    assert tried == ["first", "second"] and alerts.waiting(conn) == (2, "rejected")
    assert next_tries(conn) == [None, "2026-12-08T19:05:00Z", "2026-12-08T19:05:00Z"]  # 11:05 AM


def test_an_alert_the_server_keeps_refusing_drops_behind_newer_ones(home: Path):
    conn = db.connect(home)
    for run_id, subject in [(1, "refused"), (2, "newer"), (3, "newest")]:
        alerts.record(conn, "failed", run_id, "refresh", subject, "b", local(10))
    sent: list[str] = []

    def send(c: object, subject: str, body: str) -> None:
        if subject == "refused":
            raise mail.SendFailed("message refused")
        sent.append(subject)

    moment = local(10)
    for _ in range(3):  # each pass 5 minutes after the failure before it
        alerts.send_pending(conn, moment, send=send)
        moment += timedelta(seconds=alerts.RETRY_S)
    assert sent == ["newer", "newest"] and alerts.waiting(conn) == (1, "message refused")


def test_a_slow_failure_puts_every_waiting_alert_off_from_the_moment_it_failed(home: Path):
    conn = db.connect(home)
    for n in range(10):
        alerts.record(conn, "failed", None, f"old{n}", f"subject {n}", "b", local(10))
    clk = FakeClock(local(10))
    tried: list[str] = []

    def dropped(c: object, subject: str, body: str) -> None:
        tried.append(subject)
        clk.advance(seconds=30)  # a mail server whose packets are dropped: the timeout
        raise TimeoutError("timed out")

    assert alerts.send_pending(conn, local(10), send=dropped, clock=clk) == 0
    assert tried == ["subject 0"]
    assert set(next_tries(conn)) == {"2026-12-08T18:05:30Z"}  # 10:00:30 AM, plus 5 minutes
    row = conn.execute("SELECT SUM(attempts) FROM alerts").fetchone()
    assert row[0] == 1


def test_an_alert_recorded_while_mail_is_down_waits_with_the_others(home: Path):
    conn = db.connect(home)
    alerts.record(conn, "failed", 1, "refresh", "first", "b", local(8))
    clk = FakeClock(local(8))
    tried: list[str] = []

    def dropped(c: object, subject: str, body: str) -> None:
        tried.append(subject)
        clk.advance(seconds=30)  # the 30 s timeout of a server whose packets are dropped
        raise TimeoutError("timed out")

    assert alerts.send_pending(conn, local(8), send=dropped, clock=clk) == 0
    assert tried == ["first"]  # tried again at 08:05:30
    alerts.record(conn, "failed", 2, "export", "new", "b", local(8, 1))
    clk.set(local(8, 1))
    assert alerts.send_pending(conn, local(8, 1), send=dropped, clock=clk) == 0
    clk.set(local(8, 5, 29))
    assert alerts.send_pending(conn, local(8, 5, 29), send=dropped, clock=clk) == 0
    assert tried == ["first"]  # not one more slow failure while the wait is in force
    sent: list[str] = []
    clk.set(local(8, 5, 30))
    assert alerts.send_pending(conn, clk.now(), send=lambda c, s, b: sent.append(s)) == 2
    assert sent == ["new", "first"]  # fewest tries first


def test_a_wait_from_before_the_clock_was_set_back_holds_nothing_back(home: Path):
    """A failure at 10:00 puts the alerts off to 10:05. Set back to 09:00, the clock would hold
    them for an hour and five minutes: as when the clock steps back elsewhere, the wait is over."""
    conn = db.connect(home)
    alerts.record(conn, "failed", 1, "refresh", "old", "b", local(10))

    def broken(c: object, subject: str, body: str) -> None:
        raise OSError("no route to the mail server")

    assert alerts.send_pending(conn, local(10), send=broken) == 0
    alerts.record(conn, "failed", 2, "export", "new", "b", local(9))
    sent: list[str] = []
    assert alerts.send_pending(conn, local(9), send=lambda c, s, b: sent.append(s)) == 2
    assert sent == ["new", "old"]


def test_what_the_fallback_and_scheduler_error_alerts_say():
    subject, body = alerts.fallback("late", "refresh", "Dashboard\nrefresh", local(10, 2), LA)
    assert subject == "cats-eye: Dashboard refresh needs attention"
    assert body == (
        "Something happened to Dashboard refresh (late) at Tue Dec 8, 10:02 AM, "
        "but cats-eye could not describe it.\n"
        "Run: python -m cats_eye runs refresh\n"
    )
    assert alerts.scheduler_error(local(10, 2), LA) == (
        "cats-eye: the scheduler hit an error",
        "The scheduler could not work out what to start at Tue Dec 8, 10:02 AM. "
        "Jobs may not start until this is fixed.\n"
        "Run: python -m cats_eye doctor\n",
    )


def test_the_last_error_is_always_a_line_of_text(home: Path):
    conn = db.connect(home)
    alerts.record(conn, "failed", 7, "refresh", "s", "b", local(10, 2))

    def silent(c: object, subject: str, body: str) -> None:
        raise RuntimeError()

    alerts.send_pending(conn, local(10, 2), send=silent)
    assert alerts.waiting(conn) == (1, "the email could not be sent (RuntimeError)")


def test_an_unexpected_error_keeps_its_kind_and_never_its_text(home: Path):
    conn = db.connect(home)
    alerts.record(conn, "failed", 7, "refresh", "s", "b", local(10, 2))

    def leaky(c: object, subject: str, body: str) -> None:
        raise RuntimeError("the server said: password=app-password-123")

    alerts.send_pending(conn, local(10, 2), send=leaky)
    assert alerts.waiting(conn) == (1, "the email could not be sent (RuntimeError)")


def test_with_no_mail_settings_the_alert_is_kept(home: Path, fake_keyring: FakeKeyring):
    conn = db.connect(home)
    alerts.record(conn, "failed", 7, "refresh", "s", "b", local(10, 2))
    assert alerts.send_pending(conn, local(10, 2)) == 0
    assert alerts.waiting(conn) == (1, "mail is not set up")


def test_the_unsent_notice_shows_the_latest_error(home: Path):
    conn = db.connect(home)
    alerts.record(conn, "failed", 5, "refresh", "five", "b", local(8, 30))
    alerts.record(conn, "failed", 6, "refresh", "six", "b", local(8, 31))

    def fail_with(reason: str, only: str):
        def send(c: object, subject: str, body: str) -> None:
            if subject == only:
                raise mail.SendFailed(reason)

        return send

    # alert #6 (id 2) fails first, at 8:35; then #5 (id 1) fails at 8:40
    conn.execute("UPDATE alerts SET attempts = 1 WHERE id = 1")  # so #6 is tried first
    alerts.send_pending(conn, local(8, 35), send=fail_with("could not connect", "six"))
    conn.execute("UPDATE alerts SET attempts = 0, next_try_at = NULL WHERE id = 1")
    conn.execute("UPDATE alerts SET attempts = 5 WHERE id = 2")
    alerts.send_pending(conn, local(8, 40), send=fail_with("refused the sign-in", "five"))
    assert alerts.waiting(conn) == (2, "refused the sign-in")


def test_an_alert_whose_sent_mark_failed_is_not_sent_again(home: Path):
    conn = db.connect(home)
    alerts.record(conn, "failed", 7, "refresh", "s", "b", local(10, 2))
    alerts.record(conn, "failed", 8, "refresh", "t", "b", local(10, 2))
    sent: list[str] = []
    outbox = alerts.Outbox()

    class Locked:
        """The connection, but its writes fail until `works` is set."""

        works = False

        def __getattr__(self, name: str):
            return getattr(conn, name)

        def execute(self, sql: str, *args: Any):
            if not self.works and sql.startswith("UPDATE alerts SET sent_at"):
                raise sqlite3.OperationalError("database is locked")
            return conn.execute(sql, *args)

    held = Locked()
    send = lambda c, s, b: sent.append(s)  # noqa: E731
    assert outbox.send_pending(held, local(10, 3), send=send) == 1  # type: ignore[arg-type]
    held.works = True
    assert outbox.send_pending(held, local(10, 4), send=send) == 1  # type: ignore[arg-type]
    assert outbox.send_pending(held, local(10, 5), send=send) == 0  # type: ignore[arg-type]
    assert sent == ["s", "t"]
    assert alerts.waiting(conn) == (0, None)


@pytest.mark.parametrize("state", [RunState.TIMED_OUT, RunState.STOPPED])
def test_an_email_for_a_try_cats_eye_ended_has_no_exit_code_line(state):
    # Rows written before the fix still hold the kill's code (1 on Windows, -15 on a Mac).
    ended = replace(FAILED, state=state, tries_used=1)
    killed = [replace(TRIES[0], exit_code=1, result=state.value)]
    _, body = alerts.compose("failed", REFRESH, ended, killed, LA)
    assert "Exit code" not in body
