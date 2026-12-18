import logging
import os
from dataclasses import replace
from logging.handlers import RotatingFileHandler
from pathlib import Path

import pytest

from cats_eye import ask, logs, paths, rules, said, store
from cats_eye.clock import FakeClock
from cats_eye.model import Change, Request
from tests.builders import LA, WED, World, after, at, every, job, local
from tests.cli_helpers import morning_in_the_database


def test_with_no_scheduler_running_the_request_is_answered_here(home):
    conn = morning_in_the_database(home)
    request = Request("skip", "refresh")
    assert ask.send(conn, home, request, FakeClock(local(9, 30)), LA) == ("done", None)


def test_a_run_now_nobody_can_carry_out_is_refused(home):
    conn = morning_in_the_database(home)
    outcome = ask.send(conn, home, Request("run_now", "build"), FakeClock(local(9, 30)), LA)
    assert outcome == ("refused", rules.NOT_LIVE)


def scheduler_handlers() -> list[logging.Handler]:
    return list(logging.getLogger("cats_eye.scheduler").handlers)


def test_answering_here_leaves_the_scheduler_logger_as_it_found_it(home):
    """The dashboard answers requests here and lives on: a handler left behind would hold the
    scheduler's log open, and a second one would write every line twice."""
    conn = morning_in_the_database(home)
    before = scheduler_handlers()
    assert ask.send(conn, home, Request("skip", "refresh"), FakeClock(local(9, 30)), LA) == (
        "done",
        None,
    )
    assert scheduler_handlers() == before


def test_after_answering_here_the_scheduler_log_can_be_rotated(home):
    """Rotating renames the file. Windows refuses to rename a file another process holds open, so
    a dashboard that kept it open would stop the scheduler's log from rotating."""
    conn = morning_in_the_database(home)
    ask.send(conn, home, Request("skip", "refresh"), FakeClock(local(9, 30)), LA)
    log = paths.logs_dir(home) / "scheduler.log"
    assert log.exists()
    os.replace(log, log.with_name("scheduler.log.1"))


def test_a_refusal_answered_here_is_in_the_scheduler_log(home):
    conn = morning_in_the_database(home)
    outcome = ask.send(conn, home, Request("run_now", "build"), FakeClock(local(9, 30)), LA)
    assert outcome == ("refused", rules.NOT_LIVE)
    log = (paths.logs_dir(home) / "scheduler.log").read_text(encoding="utf-8")
    assert f"(run_now): {rules.NOT_LIVE}" in log


def test_a_scheduler_log_handler_that_was_there_before_is_left_alone(home):
    conn = morning_in_the_database(home)
    logger = logs.setup(home, "scheduler")
    target = paths.logs_dir(home) / "scheduler.log"
    (mine,) = [
        h
        for h in logger.handlers
        if isinstance(h, RotatingFileHandler) and Path(h.baseFilename) == target
    ]
    try:
        ask.send(conn, home, Request("skip", "refresh"), FakeClock(local(9, 30)), LA)
        assert [h for h in logger.handlers if h is mine] == [mine]
        assert mine.stream is not None and not mine.stream.closed
    finally:
        logger.removeHandler(mine)
        mine.close()


def test_the_scheduler_is_live_while_its_heartbeat_is_fresh(home):
    conn = morning_in_the_database(home)
    assert not ask.scheduler_is_live(conn, local(9, 30))
    store.beat(conn, "scheduler", 1, local(9, 29, 30), started_at=local(9, 29, 30))
    assert ask.scheduler_is_live(conn, local(9, 30))


def a_world() -> World:
    return World(
        job("build", start=at("08:45")),
        job("publish", start=at("09:00", "15:00")),
        job("report", start=after("publish")),
        job("mail", start=at("11:00")),
        job("extra", start=after("publish")),
        start=local(7),
    )


def asked(w: World, kind: str, key: str, **args):
    """The request, the state before it and the state after it."""
    before = w.state
    assert w.request(kind, key, **args) is None
    return Request(kind, key, args), before, w.state


def test_the_sentences():
    w = a_world()
    name = "Name"

    def done(request, before, after):
        return said.done(request, name, before, after, LA)

    def will(request, before, after):
        return said.will(request, name, before, after, LA)

    run_now = Request("run_now", "build")
    with_followers = Request("run_now", "build", {"with_followers": True})
    stop = Request("stop", "build")
    on, off = Request("on", "build"), Request("off", "build")
    state = w.state
    assert done(run_now, state, state) == ["Name is starting."]
    assert will(run_now, state, state) == "Name will be asked to run now."
    assert will(with_followers, state, state) == (
        "Name will be asked to run now, and then the jobs that start after it."
    )
    assert done(stop, state, state) == ["Name is being stopped."]
    assert will(stop, state, state) == "Name will be stopped."
    assert done(on, state, state) == ["Name is on."]
    assert will(on, state, state) == "Name will be on. Its times count from now."
    assert will(off, state, state) == "Name will be off until it is turned on again."

    skip, before, after_skip = asked(w, "skip", "publish")
    sentence = "The next run of Name will be skipped (Tue Dec 8, 9:00 AM)."
    assert done(skip, before, after_skip) == [sentence]
    assert will(skip, before, after_skip) == sentence

    skip_follower, before, after_skip = asked(w, "skip", "report")
    sentence = "The next run of Name will be skipped."
    assert done(skip_follower, before, after_skip) == [sentence]
    assert will(skip_follower, before, after_skip) == sentence

    move, before, after_move = asked(w, "move", "mail", to="11:30")
    sentence = "Today's 11:00 AM run of Name moves to 11:30 AM."
    assert done(move, before, after_move) == [sentence]
    assert will(move, before, after_move) == sentence
    assert (
        said.moved("Name", "mail", "noon", state, state, LA) == "Today's run of Name moves to noon."
    )

    # A skip of a run that was moved says the moment it was moved to.
    moved_then_skipped, before, after_both = asked(w, "skip", "mail")
    assert done(moved_then_skipped, before, after_both) == [
        "The next run of Name will be skipped (Tue Dec 8, 11:30 AM)."
    ]

    w2 = a_world()
    off_publish, before, after_off = asked(w2, "off", "publish")
    assert done(off_publish, before, after_off) == [
        "Name is off.",
        "Warning: Report starts after it and will not start by itself until it is on again.",
        "Warning: Extra starts after it and will not start by itself until it is on again.",
    ]
    assert said.off_warnings(after_off.jobs, "build") == []


def test_the_sentences_for_one_job_and_for_the_shared_things():
    state = a_world().state
    save = Request("save_job", "report", {"job": {}, "new": True})
    remove = Request("remove_job", "report")
    shared = Request("set_shared", None, {"things": {}})
    assert said.done(save, "Report", state, state, LA) == ["Report is saved."]
    assert said.will(save, "Report", state, state, LA) == "Report will be saved."
    assert said.done(remove, "Report", state, state, LA) == ["Report is removed."]
    assert said.will(remove, "Report", state, state, LA) == (
        "Report will be removed. Its past runs are kept."
    )
    assert said.done(shared, "", state, state, LA) == ["The shared things are saved."]
    assert said.will(shared, "", state, state, LA) == "The shared things will be saved."


def test_a_move_finds_its_own_change_when_a_tick_changed_another_move_too():
    # Between the two readings a live scheduler moved the 6:00 PM run again, editing move 5 in
    # place, and in the same tick used move 6 to make the 12:00 PM run. Both differ, and move 6
    # has the higher id.
    w = World(job("download", start=every("6h")), start=local(7))
    ends = local(0, day=WED)
    before = replace(
        w.state,
        changes=(
            Change(5, "download", "move", local(18), local(19), ends),
            Change(6, "download", "move", local(12), local(12, 30), ends),
        ),
    )
    after_both = replace(
        before,
        changes=(
            Change(5, "download", "move", local(18), local(20), ends),
            Change(6, "download", "move", local(12), local(12, 30), ends, used=True),
        ),
    )
    sentence = "Today's 6:00 PM run of Download moves to 8:00 PM."
    from_and_to = Request("move", "download", {"from": "18:00", "to": "20:00"})
    assert said.done(from_and_to, "Download", before, after_both, LA) == [sentence]
    only_to = Request("move", "download", {"to": "20:00"})
    assert said.done(only_to, "Download", before, after_both, LA) == [sentence]
    # Move 5 is not of the 12:00 PM run and move 6 does not move to 8:00 PM: with no move that
    # matches, the newest that differs.
    neither = Request("move", "download", {"from": "12:00", "to": "20:00"})
    assert said.done(neither, "Download", before, after_both, LA) == [
        "Today's 12:00 PM run of Download moves to 12:30 PM."
    ]


def test_a_request_with_no_sentence_is_an_error():
    w = a_world()
    for kind in ("load_jobs", "shutdown"):
        for say in (said.done, said.will):
            with pytest.raises(ValueError):
                say(Request(kind), "Name", w.state, w.state, LA)


def test_why_a_request_is_not_done():
    run_now, skip = Request("run_now", "build"), Request("skip", "build")
    assert said.not_done(skip, "refused", "no such run") == ("Not done: no such run.", 1)
    assert said.not_done(skip, "refused", "no such run.") == ("Not done: no such run.", 1)
    assert said.not_done(skip, "not running", None) == ("The scheduler is not running.", 1)
    assert said.not_done(run_now, "cancelled", None) == (
        "Not done: the scheduler did not answer.",
        1,
    )
    assert said.not_done(skip, "new", None) == (
        "Saved. The scheduler has not picked it up yet.",
        0,
    )


@pytest.mark.parametrize("kind", ["save_job", "remove_job", "set_shared", "load_jobs"])
def test_a_change_to_the_jobs_or_the_shared_things_is_now_or_never(kind):
    """The rules can refuse these when the scheduler reads them: saved for later, the refusal
    would be seen by no one, so a request no scheduler answers in time is cancelled."""
    assert kind in ask.NOW_OR_NEVER
    assert said.not_done(Request(kind), "cancelled", None) == (
        "Not done: the scheduler did not answer.",
        1,
    )
