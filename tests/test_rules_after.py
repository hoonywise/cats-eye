from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from cats_eye import jobsfile, rules
from cats_eye.model import Alert, Check, JobsFile, Request, RunState
from tests.builders import LA, TUE, WED, World, after, at, every, job, local

READY = Check("ready")  # every 5 minutes, for 45 minutes, then run anyway

ENDINGS: dict[str, dict[str, Any]] = {
    "succeeded": {},
    "failed": {"exit_code": 1},
    "timed_out": {"timed_out": True},
    "stopped": {"stopped": True},
    "not_yet": {"exit_code": 75},
}


def alerts(w: World) -> list[Alert]:
    return [e for e in w.effects if isinstance(e, Alert)]


def end_as(w: World, key: str, how: str) -> None:
    """Drive the job's 08:00 run to the given ending."""
    if how == "skipped":
        assert w.request("skip", key) is None
        w.to(local(8))
    elif how == "missed":
        w.down_until(local(12, 1))
    else:
        w.to(local(8))
        if how == "interrupted":
            w.runner_dies(key)
            w.to(local(8, 1))
        else:
            w.finish(key, **ENDINGS[how])
    assert w.run(key).state == how


def outcome(w: World, key: str, first: str) -> str:
    """What the job did when the first job's run ended: "starts", "skipped" or "waits"."""
    runs = w.runs(key)
    if not runs:
        return "waits"
    (run,) = runs
    earlier = w.run(first)
    assert (run.origin, run.parent_run_id, run.due_at) == ("after", earlier.id, earlier.ended_at)
    if run.state is RunState.SKIPPED:
        return "skipped"
    assert run.state is RunState.RUNNING
    return "starts"


# ---------------------------------------------------------------- from the brief


@pytest.mark.parametrize(
    "ends_as, only_if_it_succeeded, either_way",
    [
        ("succeeded", "starts", "starts"),
        ("failed", "skipped", "starts"),
        ("timed_out", "skipped", "starts"),
        ("skipped", "skipped", "starts"),
        ("missed", "skipped", "starts"),
        ("stopped", "skipped", "skipped"),
        ("interrupted", "skipped", "skipped"),
        ("not_yet", "waits", "waits"),
    ],
)
def test_what_the_jobs_after_it_do(ends_as, only_if_it_succeeded, either_way):  # spec 6.9
    w = World(
        job("first", start=at("08:00"), not_yet=frozenset({75})),
        job("strict", start=after("first")),
        job("easy", start=after("first", either_way=True)),
        start=local(7),
    )
    end_as(w, "first", ends_as)
    assert outcome(w, "strict", "first") == only_if_it_succeeded
    assert outcome(w, "easy", "first") == either_way


def test_a_following_job_is_due_when_the_earlier_run_ended():
    w = World(job("first", start=at("08:00")), job("next", start=after("first")), start=local(7))
    w.to(local(8, 42))
    w.finish("first")
    assert (w.run("next").origin, w.run("next").due_at, w.run("next").parent_run_id) == (
        "after",
        local(8, 42),
        w.run("first").id,
    )


def test_a_skip_travels_down_the_chain_and_the_alert_counts_it():
    w = World(
        job("a", start=at("08:00")),
        job("b", start=after("a")),
        job("c", start=after("b")),
        job("d", start=after("b", either_way=True)),
        start=local(7),
    )
    w.to(local(8))
    w.finish("a", exit_code=1)
    assert (w.run("b").state, w.run("b").reason) == ("skipped", "A failed")
    assert (w.run("c").state, w.run("c").reason) == ("skipped", "B was skipped")
    assert w.run("d").state == "running"
    assert Alert("failed", w.run("a").id, "a", not_run_after=2) in w.effects


def test_a_chain_of_150_jobs_settles_when_its_first_fails():
    keys = [f"j{n:03d}" for n in range(150)]
    jobs = [job(keys[0], start=at("08:00"))]
    jobs += [job(key, start=after(before)) for before, key in zip(keys, keys[1:], strict=False)]
    w = World(*jobs, start=local(7))
    w.to(local(8))
    w.finish(keys[0], exit_code=1)
    assert [w.run(key).state for key in keys[1:]] == ["skipped"] * 149


def test_rules_that_never_settle_still_raise_with_many_jobs(monkeypatch):
    keys = [f"j{n:03d}" for n in range(150)]
    w = World(*[job(key, start=at("08:00")) for key in keys], start=local(7))

    def always_new(state, now, tz):
        return replace(state, scheduled_through=state.scheduled_through + timedelta(seconds=1)), []

    monkeypatch.setattr(rules, "_PHASES", (*rules._PHASES, always_new))
    with pytest.raises(rules.DidNotSettle):
        rules.tick(w.state, local(8), w.tz)


def test_the_failure_email_counts_only_skipped_followers():
    w = World(
        job("extract", start=at("08:00")),
        job("load", start=after("extract")),
        job("report", start=after("load")),
        start=local(7),
    )
    assert w.request("run_now", "load", with_followers=True) is None  # "load" is busy
    w.to(local(8))
    w.finish("extract", exit_code=1)
    skipped = [r for r in w.runs("load") if r.state is RunState.SKIPPED]
    assert [r.reason for r in skipped] == ["Extract failed"]
    assert [r.state for r in w.runs("report")] == []  # not skipped: it follows the busy run
    assert Alert("failed", w.run("extract").id, "extract", not_run_after=1) in w.effects


def test_run_now_leaves_the_jobs_after_it_alone_unless_asked():
    w = World(job("a", start=at("08:00")), job("b", start=after("a")), start=local(9))
    assert w.request("run_now", "a", with_followers=False) is None
    assert (w.run("a").origin, w.run("a").state) == ("manual", "running")
    w.finish("a", exit_code=1)
    assert w.runs("b") == []  # not started, and not skipped either
    assert w.request("run_now", "a", with_followers=True) is None
    w.finish("a")
    assert w.run("b").state == "running"


def test_run_now_is_refused_while_the_job_is_running_or_when_nothing_is_live():
    # The brief starts this World at 8:00, which never makes the 8:00 run: slots are taken from
    # (scheduled_through, now]. Starting at 7:00 gives the running run the test is about.
    w = World(job("a", start=at("08:00")), start=local(7))
    w.to(local(8))
    assert w.request("run_now", "a", with_followers=False) == "it is already running or waiting"
    _, reason = rules.request(
        w.state, Request("run_now", "a", {"with_followers": False}), w.now, LA, live=False
    )
    assert reason == "the scheduler is not running"


def test_run_now_works_on_a_job_that_is_off_and_does_not_wait_for_its_check():
    w = World(job("a", start=at("08:00"), on=False, waits_for=Check("ready")), start=local(9))
    w.request("run_now", "a", with_followers=False)
    assert w.run("a").state == "running"


def test_a_watcher_switches_itself_off_when_it_succeeds():  # spec 6.5
    w = World(
        job("download", start=every("6h", until_success=True), not_yet=frozenset({75})),
        job("load", start=after("download")),
        start=local(5),
    )
    w.to(local(6))
    w.finish("download", exit_code=75)
    assert w.run("download").state == "not_yet" and w.runs("load") == []
    assert not any(isinstance(e, Alert) for e in w.effects)
    w.to(local(12))
    w.finish("download")
    assert w.run("load").state == "running" and w.state.jobs["download"].on is False
    w.finish("load")
    w.to(local(18))
    assert len(w.runs("download")) == 2


def test_a_plain_run_now_leaves_the_watcher_on():
    w = World(
        job("download", start=every("6h", until_success=True)),
        job("load", start=after("download")),
        start=local(5),
    )
    w.request("run_now", "download", with_followers=False)
    w.finish("download")
    assert w.state.jobs["download"].on is True and w.runs("load") == []


def test_a_following_job_that_is_off_or_still_busy():
    w = World(
        job("a", start=every("1h")),
        job("off", start=after("a"), on=False),
        job("slow", start=after("a")),
        start=local(7, 59),
    )
    w.to(local(8))
    w.finish("a")
    w.to(local(9))
    w.finish("a")  # "slow" is still running from 8:00
    assert w.runs("off") == []
    assert [(r.state, r.reason) for r in w.runs("slow")] == [
        ("running", None),
        ("skipped", "its earlier run had not finished"),
    ]


def test_skip_the_next_run_of_a_job_that_starts_after_another():
    w = World(
        job("a", start=at("08:00")),
        job("b", start=after("a")),
        job("c", start=after("b", either_way=True)),
        start=local(7),
    )
    assert w.request("skip", "b") is None
    w.to(local(8))
    w.finish("a")
    assert (w.run("b").state, w.run("b").reason) == ("skipped", "skipped by the owner")
    assert w.run("c").state == "running"


def test_turned_back_on_it_waits_for_its_next_time():
    w = World(job("build", start=at("08:45"), on=False), start=local(8))
    w.to(local(9))
    assert w.request("on", "build") is None
    w.to(local(23, 59))
    assert w.runs("build") == []
    w.to(local(8, 45, day=WED))
    assert w.run("build").state == "running"


def test_a_run_now_that_fails_still_emails():
    w = World(job("a"), start=local(9))
    w.request("run_now", "a", with_followers=False)
    w.finish("a", exit_code=1)
    assert Alert("failed", w.run("a").id, "a") in w.effects


def test_turning_a_job_off_skips_its_waiting_run_but_not_its_running_one():
    w = World(
        job("a", start=at("08:00"), shares=("t",)),
        job("b", start=at("08:00"), shares=("t",)),
        start=local(7),
    )
    w.to(local(8))
    w.request("off", "b")
    w.request("off", "a")
    assert (w.run("b").state, w.run("b").reason) == ("skipped", "the job was turned off")
    assert w.run("a").state == "running"


def test_after_downtime_only_the_latest_missed_run_reaches_the_jobs_after_it():
    w = World(
        job("look", start=every("1h"), if_missed_s=60),
        job("next", start=after("look", either_way=True)),
        start=local(5, 30),
    )
    w.down_until(local(9, 10))  # 6, 7, 8 and 9 o'clock were all missed
    assert [r.state for r in w.runs("look")] == ["missed"] * 4 and len(w.runs("next")) == 1


def test_reloading_jobs_while_one_runs_keeps_its_result():  # Review Focus 5
    w = World(
        job("a", start=at("08:00")),
        job("b", start=at("08:00"), shares=("t",)),
        job("c", start=at("08:00"), shares=("t",)),
        start=local(7),
    )
    w.to(local(8))  # a and b run, c waits its turn
    # a and c are removed, b has a new time
    assert w.load(job("b", start=at("09:00"), shares=("t",))) is None
    assert (w.run("c").state, w.run("c").reason) == ("skipped", "the job was removed")
    w.finish("a")
    w.finish("b")
    assert w.run("a").state == "succeeded" and w.run("b").state == "succeeded"
    w.to(local(9))
    assert len(w.runs("b")) == 2  # the new time counts from the reload


def test_a_reload_with_a_mistake_changes_nothing():
    w = World(job("a", start=at("08:00")), start=local(7))
    reason = w.load(job("b", start=after("nobody")))
    assert reason is not None
    assert "which is not a job" in reason and list(w.state.jobs) == ["a"]


# ---------------------------------------------------------------- followers, beyond the brief


@pytest.mark.parametrize(
    "ends_as, reason",
    [
        ("failed", "First failed"),
        ("timed_out", "First timed out"),
        ("skipped", "First was skipped"),
        ("missed", "First was missed"),
        ("stopped", "First was stopped"),
        ("interrupted", "First was interrupted"),
    ],
)
def test_a_job_skipped_after_the_earlier_run_says_why(ends_as, reason):
    w = World(job("first", start=at("08:00")), job("strict", start=after("first")), start=local(7))
    end_as(w, "first", ends_as)
    r = w.run("strict")
    assert (r.state, r.reason, r.ended_at) == ("skipped", reason, w.now)
    assert all(a.job_key == "first" for a in alerts(w))  # nothing about "strict"


def test_a_following_job_with_a_check_waits_for_it():
    w = World(
        job("first", start=at("08:00")),
        job("next", start=after("first"), waits_for=READY),
        start=local(7),
    )
    w.to(local(8, 10))
    w.finish("first")
    r = w.run("next")
    assert (r.state, r.check_next_at, r.check_deadline) == (
        "waiting_check",
        local(8, 15),  # asked at 8:10, as soon as it was due
        local(8, 55),
    )


@pytest.mark.parametrize("back_at, state", [((12, 30), "running"), ((12, 31), "missed")])
def test_a_following_job_whose_earlier_run_ended_while_cats_eye_was_down(back_at, state):
    w = World(job("first", start=at("08:00")), job("next", start=after("first")), start=local(7))
    w.to(local(8))
    ended = rules.finish_try(w.run("first"), w.state.jobs["first"], local(8, 30), exit_code=0)
    w._put(ended)  # its runner recorded the end; cats-eye was down from then on
    w.down_until(local(*back_at))
    r = w.run("next")
    assert (r.due_at, r.state) == (local(8, 30), state)
    assert r.reason == (None if state == "running" else "cats-eye was not running")


def test_a_missed_following_job_passes_it_on():
    w = World(
        job("first", start=at("08:00")),
        job("next", start=after("first")),
        job("last", start=after("next", either_way=True)),
        start=local(7),
    )
    w.to(local(8))
    w._put(rules.finish_try(w.run("first"), w.state.jobs["first"], local(8), exit_code=0))
    w.down_until(local(12, 31))
    assert (w.run("next").state, w.run("last").state) == ("missed", "running")
    assert w.run("last").due_at == local(12, 31)  # the moment "next" was marked


@pytest.mark.parametrize("with_followers, count", [(False, 0), (True, 1)])
def test_a_run_now_counts_the_jobs_after_it_only_when_it_reaches_them(with_followers, count):
    w = World(job("a"), job("b", start=after("a")), start=local(9))
    w.request("run_now", "a", with_followers=with_followers)
    w.finish("a", exit_code=1)
    assert alerts(w) == [Alert("failed", w.run("a").id, "a", not_run_after=count)]
    assert len(w.runs("b")) == count


def test_a_failure_the_job_does_not_email_about_still_skips_the_jobs_after_it():
    w = World(
        job("a", start=at("08:00"), email=frozenset()), job("b", start=after("a")), start=local(7)
    )
    w.to(local(8))
    w.finish("a", exit_code=1)
    assert alerts(w) == [] and w.run("b").reason == "A failed"


def test_a_run_whose_job_was_removed_reaches_no_one():
    w = World(job("a", start=at("08:00")), job("b", start=after("a")), start=local(7))
    w.to(local(8))
    assert w.load(job("b", start=at("09:00"))) is None  # "a" is gone, "b" now has its own time
    w.finish("a", exit_code=1)
    assert (w.run("a").state, w.run("a").followers_done) == ("failed", True)
    assert w.runs("b") == [] and alerts(w) == []


def test_a_watcher_that_fails_stays_on():
    w = World(job("download", start=every("6h", until_success=True)), start=local(5))
    w.to(local(6))
    w.finish("download", exit_code=1)
    assert w.state.jobs["download"].on is True


def test_run_now_with_the_jobs_after_it_switches_a_watcher_off():
    w = World(
        job("download", start=every("6h", until_success=True)),
        job("load", start=after("download")),
        start=local(5),
    )
    w.request("run_now", "download", with_followers=True)
    w.finish("download")
    assert w.state.jobs["download"].on is False and w.run("load").state == "running"


@pytest.mark.parametrize("seen", ["when_it_ends", "with_its_next_time"])
def test_a_watcher_that_succeeds_just_before_its_next_time_runs_no_more(seen):  # spec 6.5
    w = World(
        job("download", start=every("6h", until_success=True)),
        job("load", start=after("download")),
        start=local(5),
    )
    w.to(local(6))
    if seen == "when_it_ends":
        w.to(local(11, 58))
        w.finish("download")
        w.to(local(12, 1))
    else:  # its runner records the end at 11:58; cats-eye is down until after the 12:00 time
        done = rules.finish_try(
            w.run("download"), w.state.jobs["download"], local(11, 58), exit_code=0
        )
        w._put(done)
        w.down_until(local(12, 1))
    assert w.state.jobs["download"].on is False
    assert [r.due_at for r in w.runs("download")] == [local(6)]  # no 12:00 run at all
    assert [(r.state, r.parent_run_id) for r in w.runs("load")] == [
        ("running", w.run("download").id)
    ]
    w.finish("load")
    w.to(local(18, 1))
    assert len(w.runs("download")) == 1 and len(w.runs("load")) == 1


def test_a_watcher_that_switches_itself_off_leaves_a_run_now_alone_as_off_does():
    w = World(
        job("download", start=every("6h", until_success=True)),
        job("load", start=after("download")),
        start=local(5),
    )
    w.to(local(6, 30))
    done = rules.finish_try(w.run("download"), w.state.jobs["download"], w.now, exit_code=0)
    w._put(done)  # its runner records the success, and a Run now comes before the next tick
    assert w.request("run_now", "download", with_followers=False) is None
    manual = w.run("download")
    assert (manual.origin, manual.state, manual.reason) == ("manual", "running", None)
    assert w.state.jobs["download"].on is False
    assert [r.parent_run_id for r in w.runs("load")] == [done.id]


def test_a_skip_is_used_only_by_a_run_that_would_start():
    w = World(job("a", start=every("1h")), job("b", start=after("a")), start=local(7, 59))
    assert w.request("skip", "b") is None
    w.to(local(8))
    w.finish("a", exit_code=1)  # "b" is skipped because "a" failed; the owner's skip is kept
    assert w.run("b").reason == "A failed" and [c.used for c in w.state.changes] == [False]
    w.to(local(9))
    w.finish("a")
    assert w.run("b").reason == "skipped by the owner" and [c.used for c in w.state.changes] == [
        True
    ]
    w.to(local(10))
    w.finish("a")
    assert w.run("b").state == "running"


def test_a_start_dropped_while_busy_does_not_use_up_the_skip():
    w = World(
        job("a", start=every("1h")),
        job("b", start=after("a")),
        job("c", start=after("b", either_way=True)),
        start=local(7, 59),
    )
    w.to(local(8))
    w.finish("a")  # b runs from 8:00
    assert w.request("skip", "b") is None
    w.to(local(9))
    w.finish("a")  # b is still running, so this start is dropped, skip or no skip
    assert [(r.state, r.reason, r.followers_done) for r in w.runs("b")] == [
        ("running", None, False),
        ("skipped", "its earlier run had not finished", True),
    ]
    assert w.runs("c") == [] and [c.used for c in w.state.changes] == [False]
    w.finish("b")  # its 8:00 run ends, and c follows that one
    w.finish("c")
    w.to(local(10))
    w.finish("a")  # b's next real start uses the skip
    assert w.run("b").reason == "skipped by the owner" and [c.used for c in w.state.changes] == [
        True
    ]
    assert w.run("c").parent_run_id == w.run("b").id


def test_after_downtime_a_following_job_still_busy_passes_nothing_on_missed_included():
    w = World(
        job("a"),
        job("b", start=after("a")),
        job("c", start=after("b", either_way=True)),
        start=local(8),
    )
    w.request("run_now", "a", with_followers=True)
    w.finish("a")  # b runs from 8:00, and its runner outlives cats-eye
    w.request("run_now", "a", with_followers=True)
    w._put(rules.finish_try(w.run("a"), w.state.jobs["a"], local(8, 30), exit_code=0))
    w.down_until(local(12, 31))  # past the catch-up time of b's new start
    assert [(r.state, r.reason) for r in w.runs("b")] == [
        ("running", None),
        ("skipped", "its earlier run had not finished"),
    ]
    assert w.runs("c") == []


def test_a_missed_start_does_not_use_up_the_skip():
    w = World(job("first", start=at("08:00")), job("next", start=after("first")), start=local(7))
    assert w.request("skip", "next") is None
    w.to(local(8))
    w._put(rules.finish_try(w.run("first"), w.state.jobs["first"], local(8), exit_code=0))
    w.down_until(local(12, 1))  # "first" ended at 8:00, past the catch-up time of "next"
    assert (w.run("next").state, w.run("next").reason) == ("missed", "cats-eye was not running")
    assert [c.used for c in w.state.changes] == [False]


@pytest.mark.parametrize(
    "ended, seen, skipped",
    [
        (local(0, 10, day=WED), "when_it_ends", False),
        (local(0, 10, day=WED), "after_downtime", False),  # Tuesday's skip has expired by then
        (local(0, 0, day=WED), "after_downtime", False),  # due as Wednesday begins
        (local(23, 45, day=TUE), "after_downtime", True),  # due on Tuesday, seen on Wednesday
    ],
)
def test_the_skip_of_a_job_that_starts_after_another_covers_starts_due_that_day(
    ended, seen, skipped
):
    w = World(job("a", start=at("23:00")), job("b", start=after("a")), start=local(22))
    assert w.request("skip", "b") is None  # it lasts until Tuesday ends
    w.to(local(23))
    if seen == "when_it_ends":
        w.to(ended)
        w.finish("a")
    else:  # its runner records the end; cats-eye is down until 00:30 Wednesday
        w._put(rules.finish_try(w.run("a"), w.state.jobs["a"], ended, exit_code=0))
        w.down_until(local(0, 30, day=WED))
    r = w.run("b")
    assert r.due_at == ended
    assert (r.state, r.reason) == (
        ("skipped", "skipped by the owner") if skipped else ("running", None)
    )


def test_a_following_job_that_is_still_busy_passes_nothing_on():
    w = World(
        job("a", start=every("1h")),
        job("slow", start=after("a")),
        job("last", start=after("slow", either_way=True)),
        start=local(7, 59),
    )
    w.to(local(8))
    w.finish("a")
    w.to(local(9))
    w.finish("a")
    assert w.run("slow").reason == "its earlier run had not finished" and w.runs("last") == []


@pytest.mark.parametrize(
    "f_ends, easy, strict",
    [
        ("succeeded", "starts", "starts"),
        ("failed", "starts", "F failed"),
        ("stopped", "F was stopped", "F was stopped"),
    ],
)
def test_a_job_still_busy_and_skipped_by_the_run_before_passes_nothing_on(f_ends, easy, strict):
    w = World(
        job("a", start=every("1h")),
        job("f", start=after("a")),
        job("easy", start=after("f", either_way=True)),
        job("strict", start=after("f")),
        start=local(7, 59),
    )
    w.to(local(8))
    w.finish("a")  # f runs from 8:00
    w.to(local(9))
    w.finish("a", exit_code=1)  # f is skipped by the "skipped" row while its 8:00 run goes on
    assert [(r.state, r.reason, r.followers_done) for r in w.runs("f")] == [
        ("running", None, False),
        ("skipped", "A failed", True),
    ]
    assert w.runs("easy") == [] and w.runs("strict") == []
    w.finish("f", **ENDINGS[f_ends])  # the jobs after f follow its 8:00 run, by spec 6.9
    eight = w.runs("f")[0]
    for key, expected in (("easy", easy), ("strict", strict)):
        (r,) = w.runs(key)
        assert (r.parent_run_id, r.due_at) == (eight.id, eight.ended_at)
        assert (r.state, r.reason) == (
            ("running", None) if expected == "starts" else ("skipped", expected)
        )


def test_a_run_made_earlier_in_the_same_pass_counts_as_still_busy():
    w = World(
        job("a", start=at("08:00")),
        job("b", start=after("a")),
        job("c", start=after("b", either_way=True)),
        start=local(7),
    )
    w.to(local(8, 30))
    # a's runner records its success. Before the next tick a Run now of a is accepted (a has no
    # run going) and then stopped, so that tick handles both of a's ended runs in one pass.
    w._put(rules.finish_try(w.run("a"), w.state.jobs["a"], w.now, exit_code=0))
    for req in (Request("run_now", "a", {"with_followers": True}), Request("stop", "a")):
        w.state, refused = rules.request(w.state, req, w.now, LA, live=True)
        assert refused is None
    w.to(w.now)
    assert [(r.state, r.reason, r.followers_done) for r in w.runs("b")] == [
        ("running", None, False),  # after a's 8:00 run
        ("skipped", "A was stopped", True),  # b has a run going already, so it passes nothing on
    ]
    assert w.runs("c") == []


# ---------------------------------------------------------------- turns within one tick


def test_a_run_for_the_job_after_a_skipped_run_takes_its_turn_by_name():  # spec 6.3
    w = World(
        job("x", start=at("08:00")),
        job("y", start=after("x", either_way=True), shares=("t",)),
        job("z", start=at("08:00"), shares=("t",)),
        start=local(7),
    )
    assert w.request("skip", "x") is None
    w.to(local(8))  # y and z are both due at 8:00, and y comes first by name
    assert w.states() == {"x": "skipped", "y": "running", "z": "waiting_turn"}


def test_a_run_for_the_job_after_a_check_that_ran_out_takes_its_turn_by_name():  # spec 6.3
    w = World(
        job("x", start=at("08:00"), waits_for=Check("ready", then="skip")),
        job("y", start=after("x", either_way=True), shares=("t",)),
        job("z", start=at("08:45"), shares=("t",)),
        start=local(7),
    )
    w.to(local(8, 45))  # x's check runs out as z comes due: y and z are both due at 8:45
    assert w.states() == {"x": "skipped", "y": "running", "z": "waiting_turn"}


def test_a_run_two_jobs_down_the_chain_takes_its_turn_by_name():  # spec 6.3
    w = World(
        job("x", start=at("08:00")),
        job("y", start=after("x")),
        job("w", start=after("y", either_way=True), shares=("t",)),
        job("z", start=at("08:00"), shares=("t",)),
        start=local(7),
    )
    assert w.request("skip", "x") is None
    w.to(local(8))  # y is skipped because x was; w and z are both due at 8:00
    assert (w.run("y").reason, w.run("w").due_at) == ("X was skipped", local(8))
    assert w.states() == {"x": "skipped", "y": "skipped", "w": "running", "z": "waiting_turn"}


def test_a_run_that_starts_in_the_tick_its_late_start_comes_is_not_late():
    w = World(
        job("holder", start=at("07:00"), shares=("t",)),
        job("r", start=at("07:00"), shares=("t",)),  # it waits its turn; late from 8:00
        job("x", start=at("08:00")),
        start=local(6, 59),
    )
    assert w.request("skip", "x") is None  # so the 8:00 tick also has an ended run to handle
    w.to(local(7, 59))
    holder = w.run("holder")
    w._put(rules.finish_try(holder, w.state.jobs["holder"], local(8), exit_code=0))
    w.to(local(8))  # the holder's end, r's late start and x's skipped run, in one tick
    assert w.run("r").state == "running" and alerts(w) == []


# ---------------------------------------------------------------- not_run_after


def test_not_run_after_counts_down_the_chain_and_stops_where_a_job_starts():
    jobs = {
        j.key: j
        for j in (
            job("a"),
            job("b", start=after("a")),
            job("c", start=after("b")),
            job("d", start=after("b", either_way=True)),
            job("e", start=after("d")),  # "d" starts, so what "e" does is not known yet
            job("f", start=after("c", either_way=True)),  # after a skipped run, it starts
            job("g", start=after("a"), on=False),  # off, so it never hears
            job("h", start=after("g")),
        )
    }
    assert rules.not_run_after(jobs, "a", RunState.FAILED) == 2  # b and c, not g or h
    assert rules.not_run_after(jobs, "a", RunState.SUCCEEDED) == 0
    assert rules.not_run_after(jobs, "a", RunState.NOT_YET) == 0
    assert rules.not_run_after(jobs, "b", RunState.STOPPED) == 3  # c, d and e
    # "d" is busy: its run is skipped, and the job after it ("e") is not
    assert rules.not_run_after(jobs, "b", RunState.STOPPED, busy={"d"}) == 2  # c and d
    # "d" would start after a failure, but it is busy: its run is skipped as still busy
    assert rules.not_run_after(jobs, "b", RunState.FAILED, busy={"d"}) == 2  # c and d
    assert rules.not_run_after(jobs, "b", RunState.NOT_YET, busy={"d"}) == 0  # nothing is made


def test_a_busy_job_that_would_start_after_a_failure_is_counted_as_not_run():
    w = World(
        job("a", start=at("08:00", "09:00")),
        job("b", start=after("a", either_way=True)),
        start=local(7),
    )
    w.to(local(8))
    w.finish("a")  # b starts at 8:00 and is still running at 9:00
    w.to(local(9))
    w.finish("a", exit_code=1)
    assert [(r.state, r.reason) for r in w.runs("b")] == [
        (RunState.RUNNING, None),
        (RunState.SKIPPED, rules.STILL_BUSY),
    ]
    assert alerts(w) == [Alert("failed", w.run("a").id, "a", not_run_after=1)]


# ---------------------------------------------------------------- what a run holds


def test_a_job_whose_shares_a_reload_takes_away_still_holds_them_while_it_runs():
    w = World(
        job("a", start=at("08:00"), shares=("t",)),
        job("b", start=at("08:01"), shares=("t",)),
        start=local(7),
    )
    w.to(local(8, 1))
    assert w.load(job("a", start=at("08:00")), job("b", start=at("08:01"), shares=("t",))) is None
    w.to(local(8, 30))
    assert w.states() == {"a": "running", "b": "waiting_turn"}
    w.finish("a")
    assert w.run("b").state == "running"


def test_a_removed_jobs_running_run_still_holds_what_it_took():
    w = World(
        job("a", start=at("08:00"), shares=("t",)),
        job("b", start=at("08:01"), shares=("t",)),
        start=local(7),
    )
    w.to(local(8, 1))
    assert w.load(job("b", start=at("08:01"), shares=("t",))) is None
    w.to(local(8, 30))
    assert w.states() == {"a": "running", "b": "waiting_turn"}
    w.finish("a")
    assert w.run("b").state == "running"


# ---------------------------------------------------------------- run now, beyond the brief


@pytest.mark.parametrize("kind", ["run_now", "on", "off"])
def test_a_request_about_a_job_that_does_not_exist(kind):
    w = World(job("a"), start=local(9))
    assert w.request(kind, "nobody", with_followers=False) == 'there is no job called "nobody"'


def test_run_now_is_due_now_and_waits_its_turn():
    w = World(
        job("holder", start=at("08:00"), shares=("t",)), job("a", shares=("t",)), start=local(7)
    )
    w.to(local(8, 30))
    assert w.request("run_now", "a", with_followers=True) is None
    r = w.run("a")
    assert (r.origin, r.due_at, r.created_at, r.state, r.with_followers, r.slot) == (
        "manual",
        local(8, 30),
        local(8, 30),
        "waiting_turn",
        True,
        None,
    )


def test_with_followers_is_false_unless_given_and_must_be_true_or_false():
    w = World(job("a"), job("b", start=after("a")), start=local(9))
    assert w.request("run_now", "a", with_followers="yes") == "with_followers must be true or false"
    assert w.runs("a") == []
    assert w.request("run_now", "a") is None
    assert w.run("a").with_followers is False


@pytest.mark.parametrize("waiting", ["waiting_turn", "waiting_check", "retrying"])
def test_a_run_that_waits_or_tries_again_is_still_the_jobs_run_going(waiting):  # spec 6.2
    w = World(
        job("holder", start=at("07:59"), shares=("t",)),  # it runs all morning
        job(
            "a",
            start=every("1h"),
            shares=("t",) if waiting == "waiting_turn" else (),
            waits_for=Check("ready", up_to_s=7200) if waiting == "waiting_check" else None,
            tries=1,
            retry_wait_s=7200,
        ),
        start=local(7, 58),
    )
    w.to(local(8))
    if waiting == "retrying":
        w.finish("a", exit_code=1)
    assert w.run("a").state == waiting
    assert w.request("run_now", "a", with_followers=False) == "it is already running or waiting"
    w.to(local(9))
    assert [(r.state, r.reason) for r in w.runs("a")][1:] == [
        ("skipped", "its earlier run had not finished")
    ]


# ---------------------------------------------------------------- on and off, beyond the brief


def test_on_counts_from_the_moment_it_is_turned_on():
    w = World(job("build", start=at("08:45"), on=False), start=local(8))
    w.to(local(8, 44))
    w.now = local(8, 46)  # the request is read just before the tick at 8:46
    assert w.request("on", "build") is None
    assert w.state.jobs["build"].on_since == local(8, 46) and w.runs("build") == []


def test_on_and_off_again_change_nothing():
    w = World(
        job("holder", start=at("08:00"), shares=("t",)),
        job("hand", on=False, shares=("t",)),
        start=local(7),
    )
    w.to(local(8))
    w.request("run_now", "hand", with_followers=False)  # it waits its turn
    before = w.state
    assert w.request("on", "holder") is None and w.request("off", "hand") is None
    assert w.state == before and w.run("hand").state == "waiting_turn"


def test_turning_a_job_off_skips_a_run_waiting_for_its_check_and_fails_one_waiting_to_try_again():
    w = World(
        job("a", start=at("08:00"), waits_for=READY),
        job("b", start=at("08:00"), tries=1, retry_wait_s=600),
        start=local(7),
    )
    w.to(local(8))
    w.finish("b", exit_code=1)
    assert w.request("off", "a") is None and w.request("off", "b") is None
    assert (w.run("a").state, w.run("a").reason, w.run("a").ended_at) == (
        "skipped",
        "the job was turned off",
        local(8),
    )
    assert (w.run("b").state, w.run("b").reason, w.run("b").ended_at) == (
        "failed",
        "the job was turned off",
        local(8),
    )
    w.to(local(9))
    assert w.states() == {"a": "skipped", "b": "failed"}
    assert alerts(w) == [Alert("failed", w.run("b").id, "b", not_run_after=0)]


def _a_ended_at_8_30_while_cats_eye_was_down(ending: str, *, b_on_at: tuple[int, int] | None):
    """A's 8:00 run ended at 8:30 (its runner recorded it) while cats-eye was down. B starts
    after A; it was off, and turned on at `b_on_at` if given, while A's run was still going.
    cats-eye is back at 10:00 and has not ticked yet."""
    w = World(job("a", start=at("08:00")), job("b", start=after("a"), on=False), start=local(7))
    w.to(local(8))
    if b_on_at is not None:
        w.now = local(*b_on_at)
        assert w.request("on", "b") is None
    how = {"exit_code": 0, **ENDINGS[ending]}
    w._put(rules.finish_try(w.run("a"), w.state.jobs["a"], local(8, 30), **how))
    w.now = local(10)
    w.state = replace(w.state, awake_since=local(10))
    return w


@pytest.mark.parametrize("ending", ["succeeded", "failed"])
@pytest.mark.parametrize("turned_on_by", ["on", "reload"])
def test_a_job_turned_on_after_the_run_before_it_ended_gets_no_run_for_it(ending, turned_on_by):
    w = _a_ended_at_8_30_while_cats_eye_was_down(ending, b_on_at=None)
    if turned_on_by == "on":  # the request is read just before the tick at 10:00
        assert w.request("on", "b") is None
    else:
        jobs = (job("a", start=at("08:00")), job("b", start=after("a")))
        assert w.load(*jobs, says_on=("b",)) is None
    assert w.state.jobs["b"].on and w.run("a").followers_done
    assert w.runs("b") == []  # as for a job that is off: no start, and no skipped run either
    if ending == "failed":
        assert alerts(w) == [Alert("failed", w.run("a").id, "a", not_run_after=0)]
    w.to(local(8, day=WED))  # spec 6.2: it first runs at its next due time
    w.finish("a")
    assert [(r.due_at, r.state) for r in w.runs("b")] == [(local(8, day=WED), "running")]


@pytest.mark.parametrize("ending, state", [("succeeded", "running"), ("failed", "skipped")])
def test_a_job_turned_on_before_the_run_before_it_ended_follows_it(ending, state):
    w = _a_ended_at_8_30_while_cats_eye_was_down(ending, b_on_at=(8, 10))
    w.down_until(local(10))
    assert [(r.due_at, r.state) for r in w.runs("b")] == [(local(8, 30), state)]
    if ending == "failed":
        assert alerts(w) == [Alert("failed", w.run("a").id, "a", not_run_after=1)]


def test_further_down_the_chain_a_job_counts_from_when_the_run_before_it_was_skipped():
    w = World(
        job("a", start=at("08:00")),
        job("b", start=after("a")),
        job("c", start=after("b"), on=False),
        start=local(7),
    )
    w.to(local(8))
    w._put(rules.finish_try(w.run("a"), w.state.jobs["a"], local(8, 30), exit_code=1))
    # cats-eye is down; at 9:00 the command line turns c on itself
    w.state, refused = rules.request(w.state, Request("on", "c"), local(9), LA, live=False)
    assert refused is None
    w.down_until(local(10))  # b is skipped at 10:00, when c was on
    assert [(r.job_key, r.state, r.reason) for r in (w.run("b"), w.run("c"))] == [
        ("b", "skipped", "A failed"),
        ("c", "skipped", "B was skipped"),
    ]
    assert alerts(w) == [Alert("failed", w.run("a").id, "a", not_run_after=2)]


def test_turning_a_job_off_leaves_the_jobs_after_it_alone():  # spec 6.9: they wait for it
    w = World(
        job("a", start=at("08:00"), shares=("t",)),
        job("b", start=at("08:00"), shares=("t",)),
        job("strict", start=after("b")),
        job("easy", start=after("b", either_way=True)),
        start=local(7),
    )
    w.to(local(8))  # a runs, b waits its turn
    w.request("off", "b")
    assert w.run("b").state == "skipped" and w.runs("strict") == [] and w.runs("easy") == []


# ------------------------------------ Off turns off the schedule, not what the owner starts by hand


@pytest.mark.parametrize("off_while", ["trying", "waiting to try again"])
def test_a_job_turned_off_ends_its_run_the_same_whichever_moment(off_while):
    w = World(
        job("a", start=at("08:00"), tries=1, retry_wait_s=600),
        job("next", start=after("a", either_way=True)),
        start=local(7),
    )
    w.to(local(8))
    if off_while == "trying":
        assert w.request("off", "a") is None
        w.finish("a", exit_code=1)
    else:
        w.finish("a", exit_code=1)
        assert w.request("off", "a") is None
    w.to(local(9))
    r = w.run("a")
    assert (r.state, r.reason, r.tries_used) == ("failed", "the job was turned off", 1)
    assert w.runs("next") == []
    assert alerts(w) == [Alert("failed", r.id, "a", not_run_after=0)]


def test_turning_a_job_off_fails_a_retry_that_waits_its_turn():
    w = World(
        job("holder", start=at("08:05"), shares=("t",)),
        job("a", start=at("08:00"), shares=("t",), tries=1, retry_wait_s=600),
        job("next", start=after("a", either_way=True)),
        start=local(7),
    )
    w.to(local(8))
    w.finish("a", exit_code=1)  # a tries again at 8:10
    w.to(local(8, 20))  # holder took t at 8:05, so a's retry waits its turn
    assert (w.run("a").state, w.run("a").tries_used) == ("waiting_turn", 1)
    assert w.request("off", "a") is None
    r = w.run("a")
    assert (r.state, r.reason) == ("failed", "the job was turned off")
    assert w.runs("next") == []
    assert alerts(w) == [Alert("failed", r.id, "a", not_run_after=0)]


def test_a_try_that_could_not_start_after_off_is_not_tried_again():
    w = World(job("a", start=at("08:00"), tries=2, retry_wait_s=60), start=local(7))
    w.to(local(8))
    w.request("off", "a")
    w.finish("a", exit_code=None)
    assert (w.run("a").state, w.run("a").reason) == ("failed", "the job was turned off")


def test_the_jobs_after_a_run_whose_job_was_turned_off_while_it_ran_do_not_start():
    w = World(job("a", start=at("08:00")), job("next", start=after("a")), start=local(7))
    w.to(local(8))
    w.request("off", "a")
    w.finish("a")
    assert w.run("a").state == "succeeded" and w.runs("next") == []


def test_a_job_turned_off_and_on_again_while_it_runs_ends_as_a_job_that_is_on():
    w = World(
        job("a", start=at("08:00"), tries=1, retry_wait_s=600),
        job("next", start=after("a", either_way=True)),
        start=local(7),
    )
    w.to(local(8))
    w.request("off", "a")
    w.request("on", "a")
    w.finish("a", exit_code=1)
    assert w.run("a").state == "retrying"
    w.to(local(8, 10))
    w.finish("a", exit_code=1)
    assert w.run("a").state == "failed" and w.run("next").state == "running"


def test_a_run_whose_job_was_turned_off_is_not_run_again_when_interrupted():
    w = World(
        job("a", start=at("08:45"), if_interrupted="run_again"),
        job("next", start=after("a")),
        start=local(8),
    )
    w.to(local(8, 45))
    w.request("off", "a")
    w.runner_dies("a")
    w.to(local(8, 46))
    r = w.run("a")
    assert (r.state, r.tries_used) == ("interrupted", 1)
    assert w.runs("next") == []
    assert alerts(w) == [Alert("interrupted", r.id, "a", not_run_after=0)]


def test_the_jobs_after_a_run_follow_it_as_its_job_was_when_it_ended():
    w = World(job("a", start=at("08:00")), job("b", start=after("a")), start=local(7))
    w.to(local(8))
    w._put(rules.finish_try(w.run("a"), w.state.jobs["a"], local(8, 30), exit_code=0))
    # cats-eye is down; at 8:32 the command line turns a off itself
    w.state, refused = rules.request(w.state, Request("off", "a"), local(8, 32), LA, live=False)
    assert refused is None
    w.down_until(local(8, 35))
    assert [(r.due_at, r.state) for r in w.runs("b")] == [(local(8, 30), "running")]


def test_a_run_that_ended_while_its_job_was_off_reaches_no_one_when_the_job_is_on_again():
    w = World(
        job("a", start=at("08:00"), tries=1, retry_wait_s=600),
        job("b", start=after("a", either_way=True)),
        start=local(7),
    )
    w.to(local(8))
    w.request("off", "a")
    w._put(rules.finish_try(w.run("a"), w.state.jobs["a"], local(8, 30), exit_code=1))
    # cats-eye is down; at 8:32 the command line turns a on again
    w.state, refused = rules.request(w.state, Request("on", "a"), local(8, 32), LA, live=False)
    assert refused is None
    w.down_until(local(8, 35))
    r = w.run("a")
    assert (r.state, r.reason) == ("failed", "the job was turned off")
    assert w.runs("b") == []
    assert alerts(w) == [Alert("failed", r.id, "a", not_run_after=0)]


def test_turning_a_job_off_leaves_a_run_now_alone():
    w = World(
        job("holder", start=at("08:00"), shares=("t",)),
        job("a", start=at("10:00"), shares=("t",), tries=1, retry_wait_s=300),
        job("next", start=after("a")),
        start=local(7),
    )
    w.to(local(8))
    assert w.request("run_now", "a", with_followers=True) is None  # waits behind holder
    assert w.request("off", "a") is None
    assert w.run("a").state == "waiting_turn"
    w.finish("holder")
    w.finish("a", exit_code=1)
    assert w.run("a").state == "retrying"  # a run by hand keeps its tries
    w.to(local(8, 5))
    w.finish("a")
    assert w.run("a").state == "succeeded" and w.run("next").state == "running"


def test_a_reload_that_turns_a_job_off_fails_its_retry_and_leaves_a_run_now_alone():
    jobs_on = (
        job("holder", start=at("08:00"), shares=("t",)),
        job("a", start=at("08:00"), tries=1, retry_wait_s=600),
        job("h", shares=("t",)),
    )
    w = World(*jobs_on, start=local(7))
    w.to(local(8))
    w.finish("a", exit_code=1)  # a waits to try again
    assert w.request("run_now", "h", with_followers=False) is None  # h waits behind holder
    off = (jobs_on[0], replace(jobs_on[1], on=False), replace(jobs_on[2], on=False))
    assert w.load(*off) is None
    assert (w.run("a").state, w.run("a").reason) == ("failed", "the job was turned off")
    assert alerts(w) == [Alert("failed", w.run("a").id, "a", not_run_after=0)]
    assert w.run("h").state == "waiting_turn"


# ---------------------------------------------------------------- loading jobs, beyond the brief


def test_the_world_loads_every_setting_as_it_was_given():
    given = (
        job(
            "full",
            name="Full job",
            command="python run.py --all",
            folder="C:/work/full",
            on=False,
            env={"MODE": "test"},
            start=every("90m", start="06:30", until_success=True),
            shares=("bi-token", "printer"),
            waits_for=Check("python ready.py", every_s=600, up_to_s=3600, then="skip"),
            not_yet=frozenset({75, 76}),
            tries=2,
            retry_wait_s=300,
            too_long_s=7200,
            if_missed_s=600,
            late_start_s=1800,
            if_interrupted="run_again",
            email=frozenset({"failed", "late"}),
            usual_length_s=900,
        ),
        job("week", start=at("05:30", "17:00", days="mon wed fri")),
        job("next", start=after("week", either_way=True)),
        job("hand"),
    )
    w = World(job("old"), start=local(7))
    assert w.load(*given) is None
    assert list(w.state.jobs) == ["full", "week", "next", "hand"]
    assert [w.state.jobs[j.key] for j in given] == [replace(j, on_since=local(7)) for j in given]


def test_a_reload_sets_on_since_only_for_a_job_that_is_new_changed_or_turned_on():
    w = World(
        job("same", start=at("08:00")),
        job("moved", start=at("08:00")),
        job("woken", start=at("08:00"), on=False),
        job("slept", start=at("08:00")),
        start=local(7),
    )
    a_day_before = local(7) - timedelta(days=1)
    w.to(local(7, 30))
    assert (
        w.load(
            job("same", start=at("08:00"), shares=("t",)),  # what it shares is not its start rule
            job("moved", start=at("09:00")),
            job("woken", start=at("08:00")),
            job("slept", start=at("08:00"), on=False),
            job("new", start=at("08:00")),
            says_on=("woken",),
        )
        is None
    )
    assert {k: (j.on, j.on_since) for k, j in w.state.jobs.items()} == {
        "same": (True, a_day_before),
        "moved": (True, local(7, 30)),
        "woken": (True, local(7, 30)),
        "slept": (False, a_day_before),
        "new": (True, local(7, 30)),
    }


@pytest.mark.parametrize("was_on", [True, False])
@pytest.mark.parametrize("file_says", [None, True, False])  # None: the entry has no `on`
def test_a_reload_takes_on_or_off_from_the_file_only_when_the_file_says(was_on, file_says):
    w = World(job("a", start=at("08:00"), on=was_on), start=local(7))
    w.to(local(7, 30))
    given = job("a", start=at("08:00"), on=file_says is not False)
    assert w.load(given, says_on=("a",) if file_says else ()) is None
    is_on = was_on if file_says is None else file_says
    since = local(7, 30) if is_on and not was_on else local(7) - timedelta(days=1)
    assert (w.state.jobs["a"].on, w.state.jobs["a"].on_since) == (is_on, since)
    w.to(local(8))
    assert len(w.runs("a")) == (1 if is_on else 0)


@pytest.mark.parametrize("file_says_on", [False, True])
def test_a_reload_leaves_a_watcher_that_switched_itself_off_off_unless_the_file_says_on(
    file_says_on,
):
    jobs = (
        job("download", start=every("6h", until_success=True)),
        job("load", start=after("download")),
    )
    w = World(*jobs, start=local(5))
    w.to(local(6))
    w.finish("download")
    w.finish("load")
    assert w.state.jobs["download"].on is False
    w.to(local(7))
    assert w.load(*jobs, says_on=("download",) if file_says_on else ()) is None
    download = w.state.jobs["download"]
    assert (download.on, download.on_since) == (
        (True, local(7)) if file_says_on else (False, local(5) - timedelta(days=1))
    )
    w.to(local(12, 1))
    assert len(w.runs("download")) == (2 if file_says_on else 1)


def test_a_reload_drops_the_unused_changes_of_removed_and_changed_jobs():
    w = World(
        job("kept", start=at("09:00")),
        job("moved", start=at("09:00")),
        job("gone", start=at("09:00")),
        job("next", start=after("kept")),
        start=local(8),
    )
    for key in ("kept", "moved", "gone", "next"):
        assert w.request("skip", key) is None
    w.load(
        job("kept", start=at("09:00")),
        job("moved", start=at("10:00")),
        job("next", start=after("kept")),
    )
    assert [c.job_key for c in w.state.changes] == ["kept", "next"]


def test_a_reload_ends_every_waiting_run_of_a_removed_job():
    w = World(
        job("checked", start=at("08:00"), waits_for=READY),
        job("again", start=at("08:00"), tries=1, retry_wait_s=600),
        job("stays", start=at("09:00")),
        start=local(7),
    )
    w.to(local(8))
    w.finish("again", exit_code=1)
    assert w.load(job("stays", start=at("09:00"))) is None
    assert [(r.state, r.reason, r.ended_at) for r in (w.run("checked"), w.run("again"))] == [
        ("skipped", "the job was removed", local(8)),
        ("failed", "the job was removed", local(8)),  # a try had failed, and none is left
    ]
    w.to(local(10))
    assert alerts(w) == [] and len(w.runs("again")) == 1


def test_a_reload_ends_them_by_itself_before_any_tick():
    w = World(
        job("a", start=at("08:00"), shares=("t",)),
        job("b", start=at("08:00"), shares=("t",)),
        start=local(7),
    )
    w.to(local(8))  # a runs, b waits its turn
    file = jobsfile.to_dict(JobsFile(jobs={"a": w.state.jobs["a"]}, shared={"t": None}))
    state, reason = rules.request(
        w.state, Request("load_jobs", None, {"file": file}), w.now, LA, live=False
    )
    assert reason is None
    assert [(r.job_key, r.state, r.reason) for r in state.runs] == [
        ("a", "running", None),
        ("b", "skipped", "the job was removed"),
    ]


def test_a_removed_jobs_run_that_fails_with_a_try_left_is_failed():
    w = World(job("a", start=at("08:00"), tries=1, retry_wait_s=600), start=local(7))
    w.to(local(8))
    assert w.load() is None  # "a" is removed while it runs
    w.to(local(8, 30))
    w.finish("a", exit_code=1)
    r = w.run("a")
    assert (r.state, r.reason, r.ended_at, r.followers_done) == (
        "failed",
        "the job was removed",
        local(8, 30),
        True,
    )
    assert alerts(w) == [] and rules.next_time(w.state, w.now, LA) is None


# ---------------------------------------------------------------- what an alert counts


@pytest.mark.parametrize("run_now, count", [(False, 2), (True, 0)])
def test_the_final_interruption_counts_the_jobs_after_it_and_a_rerun_does_not(run_now, count):
    w = World(
        job("a", start=None if run_now else at("08:00"), if_interrupted="run_again"),
        job("b", start=after("a")),
        job("c", start=after("a", either_way=True)),
        start=local(7, 59),
    )
    if run_now:  # without the jobs after it: they are left alone, so none is counted
        w.request("run_now", "a", with_followers=False)
    else:  # b and c: "either way" does not go past a run whose result is unknown
        w.to(local(8))
    w.runner_dies("a")
    w.to(w.now + timedelta(minutes=1))
    w.runner_dies("a")
    w.to(w.now + timedelta(minutes=1))
    r = w.run("a")
    assert r.state == "interrupted"
    assert alerts(w) == [Alert("rerun", r.id, "a"), Alert("interrupted", r.id, "a", count)]


def test_a_check_that_ran_out_counts_the_jobs_after_it():
    w = World(
        job("a", start=at("08:00"), waits_for=Check("ready", then="skip")),
        job("b", start=after("a")),
        job("c", start=after("a", either_way=True)),
        start=local(7),
    )
    w.to(local(8, 45))
    r = w.run("a")
    assert (r.state, r.reason) == ("skipped", "its check did not pass in time")
    assert alerts(w) == [Alert("check", r.id, "a", not_run_after=1)]  # b; c starts
    assert (w.run("b").state, w.run("c").state) == ("skipped", "running")


def test_two_runs_of_one_chain_interrupted_in_one_tick_count_from_after_both():
    """Load is no longer busy once its own run is interrupted in the same tick, so the skip after
    extract travels on to report: two jobs do not run after extract, not one."""
    w = World(
        job("extract", start=at("08:00")),
        job("load", start=after("extract")),
        job("report", start=after("load")),
        start=local(7),
    )
    assert w.request("run_now", "load", with_followers=True) is None
    w.to(local(8))
    w.runner_dies("load")
    w.runner_dies("extract")
    w.to(local(8, 1))
    load = next(r for r in w.runs("load") if r.origin == "manual")
    assert [r.reason for r in w.runs("load") if r.state is RunState.SKIPPED] == [
        "Extract was interrupted"
    ]
    assert alerts(w) == [
        Alert("interrupted", load.id, "load", not_run_after=1),
        Alert("interrupted", w.runs("extract")[0].id, "extract", not_run_after=2),
    ]


def test_two_checks_of_one_chain_running_out_in_one_tick_count_from_after_both():
    """Load's check and extract's 8:15 check both run out at 9:00: load is skipped then too, so
    the skip after extract travels on to report."""
    w = World(
        job("extract", start=at("08:00", "08:15"), waits_for=Check("ready", then="skip")),
        job("load", start=after("extract"), waits_for=Check("ready", then="skip", up_to_s=3600)),
        job("report", start=after("load")),
        start=local(7),
    )
    w.to(local(8))
    w.check("extract", True)
    w.finish("extract")  # load waits for its check until 9:00
    w.to(local(8, 15))  # extract's 8:15 run waits for its check until 9:00
    w.to(local(9))
    load, extract = w.runs("load")[0], w.runs("extract")[1]
    assert (load.state, extract.state) == ("skipped", "skipped")
    assert alerts(w) == [
        Alert("check", load.id, "load", not_run_after=1),
        Alert("check", extract.id, "extract", not_run_after=2),
    ]


def test_a_reload_that_turns_a_job_off_skips_its_waiting_run():
    w = World(
        job("a", start=at("08:00"), shares=("t",)),
        job("b", start=at("08:00"), shares=("t",)),
        job("easy", start=after("b", either_way=True)),
        start=local(7),
    )
    w.to(local(8))  # a runs, b waits its turn
    assert (
        w.load(
            job("a", start=at("08:00"), shares=("t",)),
            job("b", start=at("08:00"), shares=("t",), on=False),
            job("easy", start=after("b", either_way=True)),
        )
        is None
    )
    assert (w.run("b").state, w.run("b").reason) == ("skipped", "the job was turned off")
    assert w.runs("easy") == []


def test_a_reload_names_every_mistake():
    w = World(job("a", start=at("08:00")), start=local(7))
    reason = w.load(job("b", start=after("nobody")), job("c", start=after("nobody")))
    assert reason == (
        'b: it starts after "nobody", which is not a job; '
        'c: it starts after "nobody", which is not a job'
    )


def test_a_reload_with_no_jobs_file_is_refused():
    w = World(job("a", start=at("08:00")), start=local(7))
    state, reason = rules.request(w.state, Request("load_jobs"), w.now, LA, live=True)
    assert (state, reason) == (w.state, "the request has no jobs file")


def test_shutdown_is_accepted_and_changes_nothing():
    w = World(job("a", start=at("08:00")), start=local(7))
    assert rules.request(w.state, Request("shutdown"), w.now, LA, live=True) == (w.state, None)


def test_shutdown_is_refused_when_no_scheduler_is_running():
    # A command that carries out the requests itself must not answer another command's restart.
    w = World(job("a", start=at("08:00")), start=local(7))
    assert rules.request(w.state, Request("shutdown"), w.now, LA, live=False) == (
        w.state,
        "the scheduler is not running",
    )
