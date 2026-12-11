import pytest

from cats_eye import ask, rules, said, store
from cats_eye.clock import FakeClock
from cats_eye.model import Request
from tests.builders import LA, World, after, at, job, local
from tests.cli_helpers import morning_in_the_database


def test_with_no_scheduler_running_the_request_is_answered_here(home):
    conn = morning_in_the_database(home)
    request = Request("skip", "refresh")
    assert ask.send(conn, home, request, FakeClock(local(9, 30)), LA) == ("done", None)


def test_a_run_now_nobody_can_carry_out_is_refused(home):
    conn = morning_in_the_database(home)
    outcome = ask.send(conn, home, Request("run_now", "build"), FakeClock(local(9, 30)), LA)
    assert outcome == ("refused", rules.NOT_LIVE)


def test_the_scheduler_is_live_while_its_heartbeat_is_fresh(home):
    conn = morning_in_the_database(home)
    assert not ask.scheduler_is_live(conn, local(9, 30))
    store.beat(conn, "scheduler", 1, local(9, 29, 30))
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
    sentence = "Today's run of Name moves to 11:30 AM."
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
