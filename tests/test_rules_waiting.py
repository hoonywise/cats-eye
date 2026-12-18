from dataclasses import replace

import pytest

from cats_eye import rules
from cats_eye.model import ACTIVE, Alert, AskCheck, Check, Run, RunState, StartTry
from tests.builders import LA, World, at, every, job, local

READY = Check("ready")  # every 5 minutes, for 45 minutes, then run anyway


def alerts(w: World) -> list[Alert]:
    return [e for e in w.effects if isinstance(e, Alert)]


# ---------------------------------------------------------------- from the brief


def test_a_check_is_asked_every_5_minutes_for_45():
    w = World(job("refresh", start=at("08:45"), waits_for=READY), start=local(8))
    w.to(local(9, 29))  # nobody answers yes
    assert sum(isinstance(e, AskCheck) for e in w.effects) == 9  # 8:45, 8:50 ... 9:25
    assert w.run("refresh").state == "waiting_check"
    w.to(local(9, 30))
    assert w.run("refresh").state == "running"


def test_when_the_time_is_up_it_can_skip_and_tell():
    w = World(
        job("refresh", start=at("08:45"), waits_for=Check("ready", then="skip")), start=local(8)
    )
    w.to(local(9, 30))
    r = w.run("refresh")
    assert (r.state, r.reason) == ("skipped", "its check did not pass in time")
    assert Alert("check", r.id, "refresh") in w.effects


def test_a_job_waiting_on_a_check_does_not_hold_what_it_shares():
    w = World(
        job("a", start=at("08:45"), shares=("token",), waits_for=READY),
        job("b", start=at("08:50"), shares=("token",)),
        start=local(8),
    )
    w.to(local(8, 50))
    assert w.states() == {"a": "waiting_check", "b": "running"}
    w.check("a", True)
    assert w.states()["a"] == "waiting_turn"


def test_turns_go_by_due_time_then_by_name():
    w = World(
        job("a", start=at("08:00"), shares=("token",)),
        job("c", start=at("08:05"), shares=("token",)),
        job("b", start=at("08:05"), shares=("token",)),
        start=local(7),
    )
    w.to(local(8, 5))
    assert w.states() == {"a": "running", "b": "waiting_turn", "c": "waiting_turn"}
    w.finish("a")
    assert w.states() == {"a": "succeeded", "b": "running", "c": "waiting_turn"}


def test_a_later_job_cannot_jump_ahead_for_one_of_two_things():
    w = World(
        job("holder", start=at("08:00"), shares=("y",)),
        job("first", start=at("08:01"), shares=("x", "y")),
        job("later", start=at("08:02"), shares=("x",)),
        start=local(7),
    )
    w.to(local(8, 2))
    assert w.states() == {"holder": "running", "first": "waiting_turn", "later": "waiting_turn"}


def test_a_retry_lets_go_of_what_it_shares_while_it_waits():
    w = World(
        job("a", start=at("08:45"), shares=("token",), tries=1, retry_wait_s=300),
        job("b", start=at("08:46"), shares=("token",)),
        start=local(8),
    )
    w.to(local(8, 46))
    w.finish("a", exit_code=1)
    assert w.states() == {"a": "retrying", "b": "running"} and w.run("a").retry_at == local(8, 51)
    w.finish("b")
    w.to(local(8, 51))
    assert (w.run("a").state, w.run("a").tries_used) == ("running", 2)
    w.finish("a", exit_code=1)
    assert w.run("a").state == "failed" and Alert("failed", w.run("a").id, "a") in w.effects


@pytest.mark.parametrize(
    "ending, state",
    [
        (dict(exit_code=0), "succeeded"),
        (dict(exit_code=75), "not_yet"),  # 75 is this job's "not yet" code
        (dict(exit_code=1), "retrying"),  # one try left
        (dict(exit_code=None), "retrying"),  # it could not start at all
        (dict(exit_code=1, timed_out=True), "timed_out"),  # never retried
        (dict(exit_code=1, stopped=True), "stopped"),  # never retried
    ],
)
def test_how_a_try_ends(ending, state):
    j = job("a", not_yet=frozenset({75}), tries=1, retry_wait_s=300)
    running = Run(
        1, "a", "schedule", local(8), RunState.RUNNING, local(8), started_at=local(8), tries_used=1
    )
    done = rules.finish_try(running, j, local(9), **ending)
    assert done.state == state and (done.ended_at is None) == (state == "retrying")


def test_a_late_start_is_told_once_and_the_job_keeps_waiting():  # 1 hour by default
    w = World(
        job("a", start=at("08:00"), shares=("token",)),
        job("b", start=at("08:05"), shares=("token",)),
        start=local(7),
    )
    w.to(local(9, 4))
    assert not any(isinstance(e, Alert) for e in w.effects)
    w.to(local(11))
    assert [e for e in w.effects if isinstance(e, Alert)] == [Alert("late", w.run("b").id, "b")]
    assert w.run("b").state == "waiting_turn"


def test_an_event_the_job_does_not_email_about():
    w = World(job("a", start=at("08:45"), email=frozenset({"late"})), start=local(8))
    w.to(local(8, 45))
    w.finish("a", exit_code=1)
    assert not any(isinstance(e, Alert) for e in w.effects)


def test_stop_a_run_that_is_still_waiting():
    w = World(
        job("a", start=at("08:00"), shares=("token",)),
        job("b", start=at("08:05"), shares=("token",)),
        start=local(7),
    )
    w.to(local(8, 5))
    assert w.request("stop", "b") is None
    assert w.run("b").state == "stopped"
    assert w.request("stop", "b") == "it is not running or waiting"


def test_a_vanished_runner_means_interrupted():
    w = World(job("a", start=at("08:45")), start=local(8))
    w.to(local(8, 45))
    w.runner_dies("a")
    w.to(local(8, 45, 59))
    assert w.run("a").state == "running"
    w.to(local(8, 46))
    r = w.run("a")
    assert r.state == "interrupted" and Alert("interrupted", r.id, "a") in w.effects


def test_a_run_beat_dated_ahead_is_interrupted():
    """The clock was set back 30 minutes after the last beat and the runner is gone: a beat dated
    ahead of now is as stale as an old one, once the heartbeat limit has passed."""
    w = World(job("a", start=at("08:45")), start=local(8))
    w.to(local(8, 45))
    w.runner_dies("a")
    w.state = replace(
        w.state,
        runs=tuple(replace(r, beat_at=local(9, 15)) for r in w.state.runs),
    )
    w.to(local(8, 46))
    r = w.run("a")
    assert r.state == "interrupted" and Alert("interrupted", r.id, "a") in w.effects


def test_run_again_if_interrupted_happens_once():
    w = World(job("a", start=at("08:45"), if_interrupted="run_again"), start=local(8))
    w.to(local(8, 45))
    w.runner_dies("a")
    w.to(local(8, 46))
    assert (w.run("a").state, w.run("a").tries_used) == ("running", 2)
    w.runner_dies("a")
    w.to(local(8, 47))
    r = w.run("a")
    assert r.state == "interrupted"
    # Alerts are kept once per kind and run, so the rerun has its own kind.
    assert alerts(w) == [Alert("rerun", r.id, "a"), Alert("interrupted", r.id, "a")]


def test_a_rerun_is_told_only_when_the_job_emails_about_interruptions():
    w = World(
        job("a", start=at("08:45"), if_interrupted="run_again", email=frozenset({"failed"})),
        start=local(8),
    )
    w.to(local(8, 45))
    w.runner_dies("a")
    w.to(local(8, 46))
    assert w.run("a").state == "running" and alerts(w) == []


def test_nothing_is_judged_in_the_first_minute_after_waking():  # the PC slept for two hours
    w = World(job("a", start=at("08:45")), start=local(8))
    w.to(local(8, 45))
    w.runner_dies("a")
    w.down_until(local(10, 45))
    assert w.run("a").state == "running"
    w.to(local(10, 46))
    assert w.run("a").state == "interrupted"


# ---------------------------------------------------------------- checks, beyond the brief


def test_a_check_uses_its_own_settings():
    ready = Check("ready", every_s=600, up_to_s=1200)  # every 10 minutes, for 20 minutes
    w = World(job("refresh", start=at("08:45"), waits_for=ready), start=local(8))
    w.to(local(9, 4))
    assert w.effects == [AskCheck(w.run("refresh").id)] * 2  # 8:45 and 8:55
    w.to(local(9, 5))
    assert w.run("refresh").state == "running"


def test_when_the_time_is_up_it_still_waits_its_turn():
    w = World(
        job("holder", start=at("08:00"), shares=("token",)),
        job("refresh", start=at("08:45"), shares=("token",), waits_for=READY),
        start=local(7),
    )
    w.to(local(9, 30))
    assert w.states() == {"holder": "running", "refresh": "waiting_turn"}


def test_a_skip_for_a_check_that_ran_out_is_told_only_when_asked_for():
    late_only = frozenset({"late"})
    w = World(
        job("refresh", start=at("08:45"), waits_for=Check("ready", then="skip"), email=late_only),
        start=local(8),
    )
    w.to(local(9, 30))
    assert w.run("refresh").state == "skipped" and alerts(w) == []


def test_a_run_whose_job_no_longer_has_a_check_waits_its_turn():
    w = World(job("refresh", start=at("08:45"), waits_for=READY), start=local(8))
    w.to(local(8, 45))
    w.state = replace(w.state, jobs={"refresh": replace(w.state.jobs["refresh"], waits_for=None)})
    w.to(local(8, 46))
    assert w.run("refresh").state == "running"


def test_a_check_that_passed_before_its_time_was_up_counts_when_read_after():
    """A check counts by when it ended: one that passed at 9:29:59, read at the 9:30 tick before
    the time is looked at, lets the job run though its time was up at 9:30."""
    w = World(
        job("refresh", start=at("08:45"), waits_for=Check("ready", then="skip")), start=local(8)
    )
    w.to(local(9, 29))
    waiting = w.run("refresh")
    w.state = rules.check_result(w.state, waiting.id, True, local(9, 29, 59))
    w.to(local(9, 30))
    assert w.run("refresh").state == "running" and alerts(w) == []


@pytest.mark.parametrize("ended_at", [local(9, 30), local(9, 30, 30)])
def test_a_check_that_passed_once_its_time_was_up_does_not_count(ended_at):
    """Its time was up at 9:30: a check that passed then or later is too late, even when it is
    read before the 9:30 tick, so the job is skipped as its check says."""
    w = World(
        job("refresh", start=at("08:45"), waits_for=Check("ready", then="skip")), start=local(8)
    )
    w.to(local(9, 29))
    waiting = w.run("refresh")
    assert rules.check_result(w.state, waiting.id, True, ended_at) == w.state
    w.to(local(9, 31))
    r = w.run("refresh")
    assert (r.state, r.reason) == ("skipped", "its check did not pass in time")


# ---------------------------------------------------------------- turns, beyond the brief


def test_what_a_waiting_run_claims_does_not_hold_up_other_things():
    w = World(
        job("holder", start=at("08:00"), shares=("y",)),
        job("first", start=at("08:01"), shares=("x", "y")),
        job("other", start=at("08:02"), shares=("z",)),
        job("free", start=at("08:02")),
        start=local(7),
    )
    w.to(local(8, 2))
    assert w.states() == {
        "holder": "running",
        "first": "waiting_turn",
        "other": "running",
        "free": "running",
    }


# ---------------------------------------------------------------- what a run holds


def test_a_run_holds_what_its_job_shares_while_it_runs():
    w = World(job("a", start=at("08:45"), shares=("t", "u")), start=local(8))
    w.to(local(8, 45))
    assert w.run("a").holds == ("t", "u")


@pytest.mark.parametrize(
    "ending, tries_used, state",
    [
        (dict(exit_code=0), 1, "succeeded"),
        (dict(exit_code=75), 1, "not_yet"),
        (dict(exit_code=1), 1, "retrying"),
        (dict(exit_code=1), 2, "failed"),
        (dict(exit_code=1, timed_out=True), 1, "timed_out"),
        (dict(exit_code=1, stopped=True), 1, "stopped"),
    ],
)
def test_a_run_holds_nothing_once_its_try_ends(ending, tries_used, state):
    j = job("a", not_yet=frozenset({75}), tries=1, retry_wait_s=300, shares=("t",))
    running = Run(
        1,
        "a",
        "schedule",
        local(8),
        RunState.RUNNING,
        local(8),
        started_at=local(8),
        tries_used=tries_used,
        holds=("t",),
    )
    done = rules.finish_try(running, j, local(9), **ending)
    assert (done.state, done.holds) == (state, ())


def test_an_interrupted_run_holds_nothing():
    w = World(job("a", start=at("08:45"), shares=("t",)), start=local(8))
    w.to(local(8, 45))
    w.runner_dies("a")
    w.to(local(8, 46))
    assert (w.run("a").state, w.run("a").holds) == ("interrupted", ())


def test_a_run_put_back_in_line_after_an_interruption_holds_nothing():
    w = World(
        job("a", shares=("t",), if_interrupted="run_again"),
        job("b", start=at("08:45"), shares=("t",), waits_for=READY),
        start=local(8, 40),
    )
    w.to(local(8, 45, 30))  # b waits for its check
    w.request("run_now", "a", with_followers=False)  # a takes t
    w.check("b", True)  # b waits its turn behind a, though it was due first
    w.runner_dies("a")
    w.to(local(8, 46, 30))
    assert w.states() == {"a": "waiting_turn", "b": "running"} and w.run("a").holds == ()
    assert alerts(w) == [Alert("rerun", w.run("a").id, "a")]


# ---------------------------------------------------------------- tries, beyond the brief


def test_tries_counts_the_tries_after_the_first():
    w = World(job("a", start=at("08:00"), tries=2, retry_wait_s=600), start=local(7))
    w.to(local(8))
    w.finish("a", exit_code=1)
    assert (w.run("a").state, w.run("a").retry_at) == ("retrying", local(8, 10))
    w.to(local(8, 10))
    w.finish("a", exit_code=1)
    assert (w.run("a").state, w.run("a").retry_at) == ("retrying", local(8, 20))
    w.to(local(8, 20))
    w.finish("a", exit_code=1)
    r = w.run("a")
    assert (r.state, r.tries_used, r.ended_at, r.started_at) == (
        "failed",
        3,
        local(8, 20),
        local(8),
    )
    assert w.effects.count(StartTry(r.id)) == 3


def _interrupted_and_started_again(tries: int) -> World:
    """The 8:00 run's first try is interrupted, and the run is started again at 8:01."""
    w = World(
        job("a", start=at("08:00"), tries=tries, retry_wait_s=300, if_interrupted="run_again"),
        start=local(7),
    )
    w.to(local(8))
    w.runner_dies("a")
    w.to(local(8, 1))
    assert (w.run("a").state, w.run("a").tries_used) == ("running", 2)
    return w


def test_an_interrupted_try_does_not_use_up_a_retry():
    w = _interrupted_and_started_again(tries=1)
    w.finish("a", exit_code=1)  # the first failure: its one retry is still there
    assert (w.run("a").state, w.run("a").retry_at) == ("retrying", local(8, 6))
    w.to(local(8, 6))
    assert (w.run("a").state, w.run("a").tries_used) == ("running", 3)
    w.finish("a", exit_code=1)
    r = w.run("a")
    assert (r.state, r.tries_used, r.ended_at) == ("failed", 3, local(8, 6))
    assert alerts(w) == [Alert("rerun", r.id, "a"), Alert("failed", r.id, "a")]


def test_with_no_retries_a_run_started_again_after_an_interruption_fails_at_once():
    w = _interrupted_and_started_again(tries=0)
    w.finish("a", exit_code=1)
    r = w.run("a")
    assert (r.state, r.tries_used, r.retry_at) == ("failed", 2, None)


@pytest.mark.parametrize(
    "tries, tries_used, rerun_after_interrupt, state",
    [
        (1, 1, False, "retrying"),  # no interruption: tries used are failures
        (1, 2, False, "failed"),
        (0, 1, False, "failed"),
        (1, 2, True, "retrying"),  # one of the tries used was interrupted, not failed
        (1, 3, True, "failed"),  # a retry interrupted and started again counts once
        (0, 2, True, "failed"),
    ],
)
def test_only_failed_tries_use_up_the_retries(tries, tries_used, rerun_after_interrupt, state):
    running = Run(
        1,
        "a",
        "schedule",
        local(8),
        RunState.RUNNING,
        local(8),
        tries_used=tries_used,
        rerun_after_interrupt=rerun_after_interrupt,
    )
    done = rules.finish_try(running, job("a", tries=tries, retry_wait_s=300), local(9), exit_code=1)
    assert done.state == state


def test_a_retry_whose_wait_is_over_still_waits_its_turn():
    w = World(
        job("a", start=at("08:45"), shares=("token",), tries=1, retry_wait_s=300),
        job("b", start=at("08:46"), shares=("token",)),
        start=local(8),
    )
    w.to(local(8, 46))
    w.finish("a", exit_code=1)
    w.to(local(8, 51))
    assert w.states() == {"a": "waiting_turn", "b": "running"}


@pytest.mark.parametrize("exit_code", [1, None])
def test_with_no_tries_left_a_failure_is_final(exit_code):
    running = Run(1, "a", "schedule", local(8), RunState.RUNNING, local(8), tries_used=1)
    done = rules.finish_try(running, job("a"), local(9), exit_code=exit_code)
    assert (done.state, done.ended_at, done.retry_at) == ("failed", local(9), None)


@pytest.mark.parametrize(
    "ending, state",
    [
        (dict(exit_code=0, timed_out=True, stopped=True), "stopped"),
        (dict(exit_code=0, timed_out=True), "timed_out"),
        (dict(exit_code=75, timed_out=True), "timed_out"),
        (dict(exit_code=75, stopped=True), "stopped"),
    ],
)
def test_stopped_wins_then_timed_out(ending, state):
    j = job("a", not_yet=frozenset({75}), tries=3)
    running = Run(1, "a", "schedule", local(8), RunState.RUNNING, local(8), tries_used=1)
    done = rules.finish_try(running, j, local(9), **ending)
    assert (done.state, done.ended_at) == (state, local(9))


# ---------------------------------------------------------------- the failure alert


def test_a_timed_out_run_sends_the_failure_alert_once():
    w = World(job("a", start=at("08:45")), start=local(8))
    w.to(local(8, 45))
    w.finish("a", exit_code=None, timed_out=True)
    w.to(local(12))
    assert alerts(w) == [Alert("failed", w.run("a").id, "a")]
    assert w.run("a").followers_done is True


@pytest.mark.parametrize(
    "ending",
    [dict(exit_code=0), dict(exit_code=75), dict(exit_code=1, stopped=True)],
)
def test_other_endings_send_no_failure_alert(ending):
    w = World(job("a", start=at("08:45"), not_yet=frozenset({75})), start=local(8))
    w.to(local(8, 45))
    w.finish("a", **ending)
    assert alerts(w) == []


# ---------------------------------------------------------------- late starts, beyond the brief


def test_a_run_waiting_for_its_check_can_be_late():
    patient = Check("ready", up_to_s=7200)
    w = World(job("refresh", start=at("08:45"), waits_for=patient), start=local(8))
    w.to(local(9, 45))
    r = w.run("refresh")
    assert (r.state, r.late_alerted) == ("waiting_check", True)
    assert alerts(w) == [Alert("late", r.id, "refresh")]


def test_a_run_that_already_started_is_not_late():
    w = World(
        job("holder", start=at("08:00"), shares=("token",)),
        job("a", shares=("token",)),
        start=local(7),
    )
    w.to(local(8))
    back_in_line = Run(
        -9,
        "a",
        "manual",
        local(7, 30),
        RunState.WAITING_TURN,
        local(7, 30),
        started_at=local(7, 30),
        tries_used=1,
        rerun_after_interrupt=True,
    )
    w.state = replace(w.state, runs=(*w.state.runs, back_in_line))
    w.to(local(10))
    assert w.run("a").state == "waiting_turn" and alerts(w) == []


def test_a_catch_up_run_is_late_only_an_hour_after_cats_eye_came_back():
    slow = Check("ready", every_s=7200, up_to_s=7200)  # asked at 8:00, then not before 10:00
    w = World(job("a", start=at("06:00"), waits_for=slow), start=local(5))
    w.down_until(local(8))  # 6:00 came due while cats-eye was down
    assert w.run("a").state == "waiting_check" and alerts(w) == []  # the downtime email tells
    assert rules.next_time(w.state, w.now, LA) == local(9)
    w.to(local(9))
    assert alerts(w) == [Alert("late", w.run("a").id, "a")]


def test_a_late_start_the_job_does_not_email_about_is_still_marked():
    w = World(
        job("a", start=at("08:00"), shares=("token",)),
        job("b", start=at("08:05"), shares=("token",), email=frozenset()),
        start=local(7),
    )
    w.to(local(9, 5))
    assert w.run("b").late_alerted is True and alerts(w) == []


# ---------------------------------------------------------------- stops, beyond the brief


def test_stop_a_running_run_asks_its_runner():
    w = World(job("a", start=at("08:45")), start=local(8))
    w.to(local(8, 45))
    assert w.request("stop", "a") is None
    assert (w.run("a").state, w.run("a").stop_requested) == ("running", True)  # the runner ends it
    w.finish("a", exit_code=1, stopped=True)
    assert w.run("a").state == "stopped" and alerts(w) == []


@pytest.mark.parametrize("waiting", ["for its check", "to try again"])
def test_stop_a_run_waiting_for_its_check_or_to_try_again(waiting):
    w = World(
        job("a", start=at("08:45"), waits_for=READY if waiting == "for its check" else None),
        job("b", start=at("08:45"), tries=1, retry_wait_s=300),
        start=local(8),
    )
    w.to(local(8, 45))
    key = "a" if waiting == "for its check" else "b"
    if key == "b":
        w.finish("b", exit_code=1)
    assert w.request("stop", key) is None
    r = w.run(key)
    assert (r.state, r.ended_at) == ("stopped", local(8, 45))
    w.to(local(9, 30))
    assert w.run(key).state == "stopped" and alerts(w) == []


def test_stop_a_job_that_does_not_exist():
    w = World(job("a", start=at("08:45")), start=local(8))
    assert w.request("stop", "nobody") == 'there is no job called "nobody"'


# ---------------------------------------------------------------- interrupted, beyond the brief


def test_an_interrupted_run_the_job_does_not_email_about():
    w = World(job("a", start=at("08:45"), email=frozenset({"failed"})), start=local(8))
    w.to(local(8, 45))
    w.runner_dies("a")
    w.to(local(8, 46))
    r = w.run("a")
    assert (r.state, r.ended_at) == ("interrupted", local(8, 46)) and alerts(w) == []


def test_runner_dies_stops_the_heartbeat_of_the_run_that_is_running():
    w = World(job("look", start=every("1h")), start=local(8, 59))
    w.to(local(10))  # the 9:00 run is still running, so the 10:00 start was skipped
    w.runner_dies("look")
    w.to(local(10, 1))
    assert [r.state for r in w.runs("look")] == ["interrupted", "skipped"]


def test_a_run_the_owner_asked_to_stop_is_not_run_again_when_interrupted():
    w = World(job("a", start=at("08:45"), if_interrupted="run_again"), start=local(8))
    w.to(local(8, 45))
    w.runner_dies("a")
    assert w.request("stop", "a") is None
    w.to(local(8, 46))
    r = w.run("a")
    assert (r.state, r.tries_used, r.ended_at) == ("interrupted", 1, local(8, 46))
    assert w.effects == [StartTry(r.id), Alert("interrupted", r.id, "a")]


def test_a_new_try_has_a_live_runner_again():
    w = World(job("a", start=at("08:45"), if_interrupted="run_again"), start=local(8))
    w.to(local(8, 45))
    w.runner_dies("a")
    w.to(local(9))
    assert (w.run("a").state, w.run("a").tries_used) == ("running", 2)


def test_the_world_fails_loudly_when_no_runner_can_die():
    w = World(job("a", start=at("08:45")), start=local(8))
    with pytest.raises(AssertionError, match='"a" has no running run'):
        w.runner_dies("a")


# ---------------------------------------------------------------- removed jobs


def remove(w: World, *keys: str) -> None:
    """The jobs are gone from the state, without a reload: what the phases do with the runs of a
    job that no longer exists."""
    w.state = replace(w.state, jobs={k: j for k, j in w.state.jobs.items() if k not in keys})


def test_nothing_of_a_removed_job_waits_and_its_running_run_goes_on():
    w = World(
        job("gone", start=at("08:00"), shares=("t",)),
        job("left", start=at("08:01"), shares=("t",)),
        job("stays", start=at("08:02"), shares=("t",)),
        job("checked", start=at("08:00"), waits_for=READY),
        job("again", start=at("08:00"), tries=1, retry_wait_s=3600),
        start=local(7),
    )
    w.to(local(8, 2))
    w.finish("again", exit_code=1)
    removed = ("gone", "left", "checked", "again")
    remove(w, *removed)
    w.to(local(8, 2))  # the first tick that sees them
    assert {k: (w.run(k).state, w.run(k).reason) for k in removed} == {
        "gone": ("running", None),  # its runner is still alive, and it still holds "t"
        "left": ("skipped", "the job was removed"),
        "checked": ("skipped", "the job was removed"),
        "again": ("failed", "the job was removed"),
    }
    active = [r.job_key for r in w.state.runs if r.job_key in removed and r.state in ACTIVE]
    assert active == ["gone"]
    w.to(local(11))
    assert w.run("stays").state == "waiting_turn"
    assert sum(isinstance(e, AskCheck) for e in w.effects) == 1  # 8:00, before it was removed
    assert alerts(w) == [Alert("late", w.run("stays").id, "stays")]  # none about removed jobs
    w.finish("gone")
    assert w.run("stays").started_at == local(11)
    assert rules.next_time(w.state, w.now, LA) == local(11, 1)  # only the heartbeats


def test_a_removed_jobs_run_whose_runner_is_gone_is_interrupted_without_an_alert():
    w = World(job("a", start=at("08:45"), if_interrupted="run_again"), start=local(8))
    w.to(local(8, 45))
    w.runner_dies("a")
    remove(w, "a")
    assert rules.next_time(w.state, w.now, LA) == local(8, 46)  # its heartbeat is still watched
    w.to(local(8, 46))
    r = w.run("a")
    assert (r.state, r.ended_at, r.tries_used) == ("interrupted", local(8, 46), 1)
    assert w.effects == [StartTry(r.id)]  # never started again, and nobody to email


def test_stop_a_waiting_run_of_a_removed_job():
    w = World(
        job("holder", start=at("08:00"), shares=("t",)),
        job("a", start=at("08:05"), shares=("t",)),
        start=local(7),
    )
    w.to(local(8, 5))
    remove(w, "a")
    assert w.request("stop", "a") is None
    assert (w.run("a").state, w.run("a").ended_at) == ("stopped", local(8, 5))
    assert w.request("stop", "a") == 'there is no job called "a"'  # no job and nothing active


def test_stop_a_running_run_of_a_removed_job():
    w = World(job("a", start=at("08:45")), start=local(8))
    w.to(local(8, 45))
    remove(w, "a")
    assert w.request("stop", "a") is None
    assert (w.run("a").state, w.run("a").stop_requested) == ("running", True)  # for its runner


# ---------------------------------------------------------------- next_time


def test_next_time_is_the_next_check_or_its_deadline():
    ready = Check("ready", every_s=600, up_to_s=900)  # asked at 8:45 and 8:55; time is up at 9:00
    w = World(job("refresh", start=at("08:45"), waits_for=ready), start=local(8))
    w.to(local(8, 45))
    assert rules.next_time(w.state, w.now, LA) == local(8, 55)
    w.to(local(8, 55))
    assert rules.next_time(w.state, w.now, LA) == local(9)


def test_next_time_is_the_retry():
    w = World(job("a", start=at("08:45"), tries=1, retry_wait_s=300), start=local(8))
    w.to(local(8, 45))
    w.finish("a", exit_code=1)
    assert rules.next_time(w.state, w.now, LA) == local(8, 50)


def test_next_time_is_the_late_start():
    slow = Check("ready", every_s=7200, up_to_s=7200)  # asked at 8:05, then not before 10:05
    w = World(job("b", start=at("08:05"), waits_for=slow), start=local(7))
    w.to(local(8, 5))
    assert rules.next_time(w.state, w.now, LA) == local(9, 5)
    w.to(local(9, 5))
    assert rules.next_time(w.state, w.now, LA) == local(10, 5)  # told once


def test_next_time_is_the_heartbeat_and_the_first_minute_after_waking():
    w = World(job("a", start=at("08:45")), start=local(8))
    w.to(local(8, 45))
    assert rules.next_time(w.state, w.now, LA) == local(8, 46)
    w.runner_dies("a")
    w.down_until(local(10, 45))
    assert rules.next_time(w.state, w.now, LA) == local(10, 46)


def test_turns_at_the_same_moment_go_alphabetically_ignoring_case():
    w = World(
        replace(
            job("refresh", start=at("06:00"), shares=("warehouse",)), name="Refresh dashboards"
        ),
        replace(job("build", start=at("06:00"), shares=("warehouse",)), name="build extract"),
        start=local(5),
    )
    w.to(local(6))
    assert w.states() == {"build": "running", "refresh": "waiting_turn"}
