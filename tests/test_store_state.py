import json
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

from cats_eye import db, jobsfile, paths, store
from cats_eye.clock import from_text, to_text
from cats_eye.model import Change, Check, Request, Run, RunState, SqlExport, State
from tests.builders import WED, after, at, every, job, local

NOW = local(9)
EMPTY = State({}, (), (), NOW, NOW)


def a_state():
    build = replace(job("build", start=at("08:45"), shares=("t",)), on_since=local(7))
    first = Run(
        -1,
        "build",
        "schedule",
        local(8, 45),
        RunState.SUCCEEDED,
        local(8, 45),
        slot=local(8, 45),
        ended_at=local(8, 50),
    )
    follower = Run(
        -2, "load", "after", local(8, 50), RunState.WAITING_TURN, local(8, 50), parent_run_id=-1
    )
    move = Change(
        -1, "build", "move", local(8, 45, day=WED), local(10, 30, day=WED), local(23, 59, day=WED)
    )
    return State(
        {"build": build, "load": replace(job("load", start=after("build")), on_since=local(7))},
        (first, follower),
        (move,),
        NOW,
        NOW,
    )


def without_ids(state: State) -> State:
    """The state with run and change ids replaced by the position in a stable order."""
    ordered = sorted(state.runs, key=lambda r: (r.due_at, r.job_key, r.origin))
    position = {r.id: n for n, r in enumerate(ordered, start=1)}
    runs = tuple(
        replace(
            r,
            id=position[r.id],
            parent_run_id=None if r.parent_run_id is None else position[r.parent_run_id],
        )
        for r in ordered
    )
    changes = tuple(
        replace(c, id=n)
        for n, c in enumerate(
            sorted(state.changes, key=lambda c: (c.job_key, c.kind, str(c.slot))), start=1
        )
    )
    return replace(state, runs=runs, changes=changes)


def a_run(**fields):
    base = Run(-1, "build", "schedule", local(8, 45), RunState.WAITING_TURN, local(8, 45))
    return replace(base, **fields)


def save_one(conn, run):
    with db.transaction(conn):
        ids = store.save_state(conn, EMPTY, replace(EMPTY, runs=(run,)), NOW)
    return ids[run.id]


def test_what_is_saved_loads_back_with_real_ids(home):
    conn = db.connect(home)
    state = a_state()
    with db.transaction(conn):
        ids = store.save_state(conn, EMPTY, state, NOW)
    loaded = store.load_state(conn, NOW)
    assert ids[-1] > 0 and ids[-2] > 0
    assert loaded.jobs == state.jobs and loaded.scheduled_through == NOW
    assert {r.id: r.parent_run_id for r in loaded.runs}[ids[-2]] == ids[-1]
    assert without_ids(loaded) == without_ids(state)


def test_nothing_is_written_when_nothing_changed(home):
    conn = db.connect(home)
    with db.transaction(conn):
        store.save_state(conn, EMPTY, a_state(), NOW)
    same = store.load_state(conn, NOW)
    before = conn.total_changes
    with db.transaction(conn):
        store.save_state(conn, same, same, NOW)
    assert conn.total_changes == before


def test_one_run_per_job_and_rule_time(home):
    """A new run for a rule time that already has a run is left unsaved, with the runs made
    after it, rather than failing the save: the rest of what changed is still written."""
    conn = db.connect(home)
    state = a_state()
    with db.transaction(conn):
        store.save_state(conn, EMPTY, state, NOW)
    loaded = store.load_state(conn, NOW)
    twin = replace(state.runs[0], id=-3)
    twins_follower = replace(state.runs[1], id=-4, parent_run_id=-3)
    other = a_run(id=-5, slot=local(9, 45), due_at=local(9, 45))
    used = tuple(replace(c, used=True) for c in loaded.changes)
    after = replace(loaded, runs=(*loaded.runs, twin, twins_follower, other), changes=used)
    with db.transaction(conn):
        ids = store.save_state(conn, loaded, after, NOW)
    assert set(ids) == {-5}
    assert len(store.recent_runs(conn, "build", 10)) == 2
    assert len(store.recent_runs(conn, "load", 10)) == 1
    assert [c.used for c in store.load_state(conn, NOW).changes] == [True]


def test_a_removed_job_keeps_its_row_for_its_history(home):
    conn = db.connect(home)
    state = a_state()
    with db.transaction(conn):
        store.save_state(conn, EMPTY, state, NOW)
        loaded = store.load_state(conn, NOW)
        store.save_state(conn, loaded, replace(loaded, jobs={"build": loaded.jobs["build"]}), NOW)
    removed = store.get_job(conn, "load")
    assert list(store.jobs(conn)) == ["build"] and removed is not None and removed.name == "Load"


def test_a_removed_job_that_comes_back_is_not_removed_any_more(home):
    conn = db.connect(home)
    state = a_state()
    state = replace(state, runs=(), changes=())
    only_build = replace(state, jobs={"build": state.jobs["build"]})
    with db.transaction(conn):
        store.save_state(conn, EMPTY, state, NOW)
        store.save_state(conn, state, only_build, NOW)
        store.save_state(conn, only_build, state, NOW)
    assert set(store.jobs(conn)) == {"build", "load"}


def test_only_live_runs_are_loaded(home):
    conn = db.connect(home)
    handled = a_run(
        id=-1, state=RunState.SUCCEEDED, slot=local(6), due_at=local(6), followers_done=True
    )
    unhandled = a_run(id=-2, state=RunState.SUCCEEDED, slot=local(7), due_at=local(7))
    waiting = a_run(id=-3, state=RunState.WAITING_TURN, slot=local(8), due_at=local(8))
    moved = a_run(
        id=-4,
        state=RunState.SKIPPED,
        slot=local(9, 30),
        due_at=local(9, 30),
        followers_done=True,
    )
    state = replace(EMPTY, runs=(handled, unhandled, waiting, moved))
    with db.transaction(conn):
        ids = store.save_state(conn, EMPTY, state, NOW)
    loaded = store.load_state(conn, NOW)
    assert {r.id for r in loaded.runs} == {ids[-2], ids[-3], ids[-4]}


def test_after_the_clock_was_set_back_the_runs_planned_ahead_of_it_are_loaded(home):
    """The rules planned up to 09:30 and the clock now reads 08:30: a run whose rule time is
    between the two is given to the rules, or they would take its time as still to come."""
    conn = db.connect(home)
    ran = a_run(
        id=-1,
        state=RunState.SUCCEEDED,
        slot=local(9),
        due_at=local(9),
        ended_at=local(9, 10),
        followers_done=True,
    )
    with db.transaction(conn):
        ids = store.save_state(
            conn, EMPTY, replace(EMPTY, runs=(ran,), scheduled_through=local(9, 30)), NOW
        )
    assert store.load_state(conn, local(9, 30)).runs == ()
    assert [r.id for r in store.load_state(conn, local(8), now=local(8, 30)).runs] == [ids[-1]]
    assert [r.id for r in store.load_state(conn, local(8, 30)).runs] == [ids[-1]]


def test_scheduled_through_is_saved_and_an_empty_database_starts_at_awake_since(home):
    conn = db.connect(home)
    assert store.load_state(conn, local(5)).scheduled_through == local(5)
    later = replace(EMPTY, scheduled_through=local(9, 5))
    with db.transaction(conn):
        store.save_state(conn, EMPTY, later, NOW)
    assert store.load_state(conn, local(5)).scheduled_through == local(9, 5)


def test_a_changed_run_is_updated_and_a_change_that_is_gone_is_deleted(home):
    conn = db.connect(home)
    with db.transaction(conn):
        store.save_state(conn, EMPTY, a_state(), NOW)
    loaded = store.load_state(conn, NOW)
    waiting = next(r for r in loaded.runs if r.state is RunState.WAITING_TURN)
    started = replace(waiting, state=RunState.RUNNING, started_at=NOW, tries_used=1, holds=("t",))
    runs = tuple(started if r.id == waiting.id else r for r in loaded.runs)
    with db.transaction(conn):
        store.save_state(conn, loaded, replace(loaded, runs=runs, changes=()), NOW)
    assert store.get_run(conn, waiting.id) == started
    assert store.load_state(conn, NOW).changes == ()


def test_a_used_change_is_updated(home):
    conn = db.connect(home)
    with db.transaction(conn):
        store.save_state(conn, EMPTY, a_state(), NOW)
    loaded = store.load_state(conn, NOW)
    used = replace(loaded.changes[0], used=True)
    with db.transaction(conn):
        store.save_state(conn, loaded, replace(loaded, changes=(used,)), NOW)
    assert store.load_state(conn, NOW).changes == (used,)


def test_save_state_leaves_alone_what_the_scheduler_did_not_change(home):
    conn, other = db.connect(home), db.connect(home)
    rid = save_one(conn, a_run())
    loaded = store.load_state(conn, NOW)
    store.beat_run(other, rid, local(9, 1))
    with db.transaction(other):
        other.execute("UPDATE runs SET stop_requested = 1 WHERE id = ?", (rid,))
    started = replace(loaded.runs[0], state=RunState.RUNNING, tries_used=1)
    with db.transaction(conn):
        store.save_state(conn, loaded, replace(loaded, runs=(started,)), NOW)
    stored = store.get_run(conn, rid)
    assert stored is not None
    assert stored.state is RunState.RUNNING and stored.tries_used == 1
    assert stored.stop_requested is True and stored.beat_at == local(9, 1)


def test_a_run_keeps_every_field_and_the_things_it_holds(home):
    conn = db.connect(home)
    full = a_run(
        state=RunState.RETRYING,
        reason="a reason",
        with_followers=False,
        followers_done=True,
        started_at=local(8, 46),
        ended_at=local(8, 47),
        tries_used=2,
        check_next_at=local(8, 50),
        check_deadline=local(9, 30),
        retry_at=local(8, 55),
        stop_requested=True,
        late_alerted=True,
        rerun_after_interrupt=True,
        beat_at=local(8, 47),
        holds=("bi-token", "t"),
        slot=None,
    )
    assert store.get_run(conn, save_one(conn, full)) == replace(full, id=1)
    assert store.get_run(conn, 99) is None


def test_a_database_part_1_made_takes_a_run_that_holds_things(home):
    """Part 1 made its database at schema version 1, with no `holds`: opening it upgrades it."""
    part_1 = sqlite3.connect(paths.db_file(home))
    part_1.executescript(db._SCHEMA_V1)
    part_1.execute("PRAGMA user_version = 1")
    assert "holds" not in [row[1] for row in part_1.execute("PRAGMA table_info(runs)")]
    part_1.close()
    conn = db.connect(home)
    running = a_run(state=RunState.RUNNING, tries_used=1, holds=("t",))
    assert store.get_run(conn, save_one(conn, running)) == replace(running, id=1)


def test_the_columns_win_over_the_spec_for_on_and_on_since(home):
    conn = db.connect(home)
    with db.transaction(conn):
        store.save_state(conn, EMPTY, a_state(), NOW)
        conn.execute(
            "UPDATE jobs SET enabled = 0, on_since = ? WHERE key = 'build'", (to_text(NOW),)
        )
    build = store.get_job(conn, "build")
    assert build is not None and build.on is False and build.on_since == NOW


def test_jobs_come_in_order_of_name_without_the_removed_ones(home):
    conn = db.connect(home)
    names = {
        "b": replace(job("b"), name="beta", on_since=NOW),
        "a": replace(job("a"), name="Zulu", on_since=NOW),
        "c": replace(job("c"), name="alpha", on_since=NOW),
    }
    with db.transaction(conn):
        store.save_state(conn, EMPTY, replace(EMPTY, jobs=names), NOW)
    assert list(store.jobs(conn)) == ["c", "b", "a"]
    assert store.get_job(conn, "nobody") is None


def test_changed_on_page_and_removed_on_page_survive_a_save_and_a_load(home):
    conn = db.connect(home)
    jobs = {
        "build": replace(job("build"), on_since=NOW, changed_on_page=True),
        "load": replace(job("load"), on_since=NOW),
        "mail": replace(job("mail"), on_since=NOW, changed_on_page=True),
    }
    with db.transaction(conn):
        store.save_state(conn, EMPTY, replace(EMPTY, jobs=jobs), NOW)
    loaded = store.load_state(conn, NOW)
    assert loaded.jobs == jobs and loaded.removed_on_page == frozenset()

    # load is removed by a file, mail on the page: only mail's key is kept as removed on the page.
    removed = replace(loaded, jobs={"build": jobs["build"]}, removed_on_page=frozenset({"mail"}))
    with db.transaction(conn):
        store.save_state(conn, loaded, removed, NOW)
    loaded = store.load_state(conn, NOW)
    assert loaded.jobs == {"build": jobs["build"]} and loaded.removed_on_page == {"mail"}

    # A key that leaves the set is cleared on its removed row; build is saved as changed by a file.
    by_file = replace(jobs["build"], changed_on_page=False)
    cleared = replace(loaded, jobs={"build": by_file}, removed_on_page=frozenset())
    with db.transaction(conn):
        store.save_state(conn, loaded, cleared, NOW)
    loaded = store.load_state(conn, NOW)
    assert loaded.jobs == {"build": by_file} and loaded.removed_on_page == frozenset()

    # A job saved again on the page comes back from its removed row and leaves the set.
    removed_again = replace(loaded, jobs={}, removed_on_page=frozenset({"build"}))
    with db.transaction(conn):
        store.save_state(conn, loaded, removed_again, NOW)
    loaded = store.load_state(conn, NOW)
    assert loaded.jobs == {} and loaded.removed_on_page == {"build"}
    back = replace(loaded, jobs={"build": jobs["build"]}, removed_on_page=frozenset())
    with db.transaction(conn):
        store.save_state(conn, loaded, back, NOW)
    loaded = store.load_state(conn, NOW)
    assert loaded.jobs == {"build": jobs["build"]} and loaded.removed_on_page == frozenset()


def test_a_jobs_file_never_holds_changed_on_page(home):
    build = replace(job("build", start=at("08:45")), on_since=NOW, changed_on_page=True)
    assert "changed_on_page" not in jobsfile.job_to_dict(build)
    conn = db.connect(home)
    with db.transaction(conn):
        store.save_state(conn, EMPTY, replace(EMPTY, jobs={"build": build}), NOW)
    (spec,) = conn.execute("SELECT spec FROM jobs").fetchone()
    assert json.loads(spec) == jobsfile.job_to_dict(build)


def test_shared_things_are_added_with_no_name_and_those_there_are_kept(home):
    conn = db.connect(home)
    store.replace_shared(conn, {"bi-token": "The token"})
    store.add_shared(conn, ["bi-token", "t", "t"])
    assert store.shared(conn) == {"bi-token": "The token", "t": None}


def test_the_shared_things_are_replaced_as_a_whole(home):
    conn = db.connect(home)
    assert store.shared(conn) == {}
    store.replace_shared(conn, {"bi-token": "The token", "t": None})
    assert store.shared(conn) == {"bi-token": "The token", "t": None}
    store.replace_shared(conn, {"t": "Tee"})
    assert store.shared(conn) == {"t": "Tee"}


def test_a_runner_cannot_overwrite_a_run_that_is_no_longer_running(home):
    conn = db.connect(home)
    rid = save_one(conn, a_run(state=RunState.RUNNING, tries_used=1))
    ended = replace(a_run(id=rid, state=RunState.SUCCEEDED, tries_used=1), ended_at=local(8, 50))
    with db.transaction(conn):
        conn.execute("UPDATE runs SET state = 'interrupted' WHERE id = ?", (rid,))
    assert store.save_run(conn, ended, only_if_try=1) is False
    stored = store.get_run(conn, rid)
    assert stored is not None and stored.state is RunState.INTERRUPTED and stored.ended_at is None


def test_a_runner_cannot_overwrite_a_run_that_has_started_a_later_try(home):
    conn = db.connect(home)
    rid = save_one(conn, a_run(state=RunState.RUNNING, tries_used=2))
    old_runner = a_run(id=rid, state=RunState.FAILED, tries_used=1, ended_at=local(8, 50))
    assert store.save_run(conn, old_runner, only_if_try=1) is False
    stored = store.get_run(conn, rid)
    assert stored is not None and stored.state is RunState.RUNNING and stored.tries_used == 2


def test_a_runner_writes_its_run_while_it_is_still_that_try(home):
    conn = db.connect(home)
    rid = save_one(conn, a_run(state=RunState.RUNNING, tries_used=1, holds=("t",)))
    ended = a_run(id=rid, state=RunState.SUCCEEDED, tries_used=1, ended_at=local(8, 50))
    assert store.save_run(conn, ended, only_if_try=1) is True
    assert store.get_run(conn, rid) == ended


def test_without_a_try_number_save_run_always_writes(home):
    conn = db.connect(home)
    rid = save_one(conn, a_run(state=RunState.INTERRUPTED))
    stopped = a_run(id=rid, state=RunState.STOPPED, ended_at=local(8, 50))
    assert store.save_run(conn, stopped) is True
    assert store.get_run(conn, rid) == stopped


def test_a_heartbeat_and_a_stop_request_of_a_run(home):
    conn = db.connect(home)
    rid = save_one(conn, a_run(state=RunState.RUNNING, tries_used=1))
    assert store.stop_requested(conn, rid) is False
    store.beat_run(conn, rid, local(9, 2))
    with db.transaction(conn):
        conn.execute("UPDATE runs SET stop_requested = 1 WHERE id = ?", (rid,))
    run = store.get_run(conn, rid)
    assert run is not None and run.beat_at == local(9, 2)
    assert store.stop_requested(conn, rid) is True


def test_tries_are_kept_in_order_with_their_results(home):
    conn = db.connect(home)
    rid = save_one(conn, a_run())
    second = store.add_try(conn, rid, 2, local(9, 10), "")
    first = store.add_try(conn, rid, 1, local(8, 50), "hello")
    store.end_try(conn, first, local(8, 55), 1, "failed")
    store.end_try(conn, second, local(9, 12), None, "stopped")
    one, two = store.tries(conn, rid)
    assert (one.id, one.number, one.output, one.exit_code, one.result) == (
        first,
        1,
        "hello",
        1,
        "failed",
    )
    assert one.ended_at == local(8, 55) and one.started_at == local(8, 50)
    assert (two.number, two.exit_code, two.result) == (2, None, "stopped")


def test_a_request_from_start_to_finish(home):
    conn = db.connect(home)
    rid = store.add_request(conn, Request("run_now", "build", {"with_followers": True}), NOW)
    assert store.pending_requests(conn) == [
        (rid, Request("run_now", "build", {"with_followers": True}))
    ]
    assert store.request_result(conn, rid) == ("new", None)
    store.finish_request(conn, rid, "it is already running or waiting", NOW)
    assert store.request_result(conn, rid) == ("refused", "it is already running or waiting")
    assert store.pending_requests(conn) == [] and store.cancel_request(conn, rid) is False


def test_a_request_that_is_accepted_is_done_and_the_oldest_comes_first(home):
    conn = db.connect(home)
    first = store.add_request(conn, Request("run_now", "a"), NOW)
    second = store.add_request(conn, Request("run_now", "b"), NOW)
    assert [rid for rid, _ in store.pending_requests(conn)] == [first, second]
    store.finish_request(conn, first, None, NOW)
    assert store.request_result(conn, first) == ("done", None)
    assert [rid for rid, _ in store.pending_requests(conn)] == [second]


def test_a_request_can_be_cancelled_only_while_new(home):
    conn = db.connect(home)
    rid = store.add_request(conn, Request("stop", "a"), NOW)
    assert store.cancel_request(conn, rid) is True
    assert store.request_result(conn, rid) == ("cancelled", None)
    assert store.pending_requests(conn) == []
    store.finish_request(conn, rid, None, NOW)
    assert store.request_result(conn, rid) == ("cancelled", None)


def test_runs_between_and_recent_runs(home):
    conn = db.connect(home)
    runs = tuple(
        a_run(id=-n, due_at=local(h), slot=local(h), state=RunState.SUCCEEDED, followers_done=True)
        for n, h in ((1, 8), (2, 10), (3, 9), (4, 12))
    )
    other = a_run(id=-5, job_key="load", due_at=local(9), slot=local(9))
    with db.transaction(conn):
        store.save_state(conn, EMPTY, replace(EMPTY, runs=(*runs, other)), NOW)
    between = store.runs_between(conn, local(9), local(12))
    assert [(r.job_key, r.due_at) for r in between] == [
        ("build", local(9)),
        ("load", local(9)),
        ("build", local(10)),
    ]
    assert [r.due_at for r in store.recent_runs(conn, "build", 3)] == [
        local(12),
        local(10),
        local(9),
    ]


def test_usual_lengths_come_from_successful_tries(home):
    conn = db.connect(home)
    rid = save_one(conn, a_run())
    for number, start, end, result in (
        (1, local(7), local(7, 1), "succeeded"),
        (2, local(8), local(8, 2), "failed"),
        (3, local(9), local(9, 3), "succeeded"),
    ):
        store.end_try(conn, store.add_try(conn, rid, number, start, ""), end, 0, result)
    assert store.success_lengths(conn, "build") == [180, 60]
    assert store.success_lengths(conn, "build", limit=1) == [180]
    assert store.success_lengths(conn, "load") == []


def test_a_moment_survives_the_database_as_text(home: Path):
    conn = db.connect(home)
    rid = save_one(conn, a_run())
    text = conn.execute("SELECT due_at FROM runs WHERE id = ?", (rid,)).fetchone()[0]
    assert from_text(text) == local(8, 45)


def test_the_id_map_has_runs_only_and_points_at_the_right_rows(home):
    conn = db.connect(home)
    for n in (1, 2):  # two runs already stored, and no change yet
        save_one(conn, a_run(id=-1, slot=local(6 + n), due_at=local(6 + n)))
    state = a_state()
    with db.transaction(conn):
        ids = store.save_state(conn, EMPTY, state, NOW)
    assert set(ids) == {-1, -2}
    parent = store.get_run(conn, ids[-1])
    child = store.get_run(conn, ids[-2])
    assert parent is not None and parent.state is RunState.SUCCEEDED
    assert child is not None and child.parent_run_id == ids[-1]
    assert ids[-1] != store.load_state(conn, NOW).changes[0].id


def test_a_stop_request_set_after_the_copy_was_taken_survives_save_run(home):
    conn, other = db.connect(home), db.connect(home)
    for only_if_try in (None, 1):
        rid = save_one(
            conn, a_run(state=RunState.RUNNING, tries_used=1, slot=local(5 + (only_if_try or 0)))
        )
        copy = store.get_run(conn, rid)
        assert copy is not None
        with db.transaction(other):
            other.execute(
                "UPDATE runs SET stop_requested = 1, late_alerted = 1 WHERE id = ?", (rid,)
            )
        retrying = replace(copy, state=RunState.RETRYING, retry_at=local(9, 5))
        assert store.save_run(conn, retrying, only_if_try=only_if_try) is True
        stored = store.get_run(conn, rid)
        assert stored is not None and stored.state is RunState.RETRYING
        assert stored.stop_requested is True and stored.late_alerted is True


def test_save_run_can_still_turn_a_flag_on(home):
    conn = db.connect(home)
    rid = save_one(conn, a_run())
    assert store.save_run(conn, a_run(id=rid, stop_requested=True, late_alerted=True))
    stored = store.get_run(conn, rid)
    assert stored is not None and stored.stop_requested and stored.late_alerted


def beat_of(conn, rid):
    run = store.get_run(conn, rid)
    assert run is not None
    return run.beat_at


def test_a_beat_for_a_try_the_run_has_moved_on_from_writes_nothing(home):
    conn = db.connect(home)
    rid = save_one(conn, a_run(state=RunState.RUNNING, tries_used=2, beat_at=local(9, 0)))
    assert store.beat_run(conn, rid, local(9, 1), only_if_try=1) is False  # the run is on try 2
    assert beat_of(conn, rid) == local(9, 0)
    assert store.beat_run(conn, rid, local(9, 2), only_if_try=2) is True
    assert beat_of(conn, rid) == local(9, 2)
    with db.transaction(conn):
        conn.execute("UPDATE runs SET state = 'interrupted' WHERE id = ?", (rid,))
    assert store.beat_run(conn, rid, local(9, 3), only_if_try=2) is False
    assert beat_of(conn, rid) == local(9, 2)


def test_tries_of_gives_each_runs_tries_in_order_in_one_query(home):
    conn = db.connect(home)
    first_run = save_one(conn, a_run(slot=local(8)))
    second_run = save_one(conn, a_run(slot=local(9)))
    empty_run = save_one(conn, a_run(slot=local(10)))
    store.add_try(conn, first_run, 2, local(8, 10), "")
    store.add_try(conn, first_run, 1, local(8, 0), "")
    store.add_try(conn, second_run, 1, local(9, 0), "")
    got = store.tries_of(conn, [first_run, second_run, empty_run])
    assert {run_id: [t.number for t in tries] for run_id, tries in got.items()} == {
        first_run: [1, 2],
        second_run: [1],
        empty_run: [],
    }
    assert got[first_run] == store.tries(conn, first_run)
    assert store.tries_of(conn, []) == {}
    seen: list[str] = []
    conn.set_trace_callback(seen.append)
    store.tries_of(conn, [first_run, second_run])
    assert len([q for q in seen if q.lstrip().upper().startswith("SELECT")]) == 1


def a_running_run(conn, a_job) -> Run:
    """A run of the job that has taken its turn, saved with the job."""
    run = Run(-1, a_job.key, "manual", NOW, RunState.RUNNING, NOW, tries_used=1, holds=a_job.shares)
    with db.transaction(conn):
        ids = store.save_state(
            conn, EMPTY, replace(EMPTY, jobs={a_job.key: a_job}, runs=(run,)), NOW
        )
    saved = store.get_run(conn, ids[-1])
    assert saved is not None
    return saved


def test_the_job_kept_at_a_runs_turn_reads_back_exactly_as_it_was(home, tmp_path):
    """Every setting a job can have, its moment on and whether it was changed on the page: the
    copy the run keeps reads back as the same job, whatever becomes of the job afterwards."""
    conn = db.connect(home)
    command = replace(
        job("nightly-export", command="python export.py --all", folder=str(tmp_path)),
        name="Nightly export",
        on=False,
        env={"REGION": "west", "MODE": "full"},
        secrets={"REPORT_TOKEN": "report-token"},
        start=every("2h", start="06:30"),
        shares=("warehouse", "token"),
        waits_for=Check("python ready.py", 120, 1800, "skip"),
        not_yet=frozenset({75, 76}),
        tries=2,
        retry_wait_s=600,
        too_long_s=5400,
        if_missed_s=600,
        late_start_s=900,
        if_interrupted="run_again",
        email=frozenset({"failed", "late"}),
        usual_length_s=1200,
        on_since=local(7, 15),
        changed_on_page=True,
    )
    export = replace(
        job("sales-export", command="", folder=""),
        name="Sales export",
        sql=SqlExport("warehouse", "select * from sales", str(tmp_path), "sales-{date}.csv"),
        start=at("05:00", days="mon tue"),
        waits_for=Check("", 300, 2700, "run", "warehouse", "select 1 from ready"),
        on_since=local(6),
    )
    for a_job in (command, export):
        run = a_running_run(conn, a_job)
        with db.transaction(conn):
            store.keep_job_at_turn(conn, run.id, a_job)
        changed = replace(a_job, name="Changed", shares=("other",), not_yet=frozenset())
        with db.transaction(conn):
            store.save_state(
                conn,
                replace(EMPTY, jobs={a_job.key: a_job}),
                replace(EMPTY, jobs={a_job.key: changed}),
                NOW,
            )
        assert store.get_job(conn, a_job.key) == changed
        assert store.job_at_turn(conn, run) == a_job


def test_each_turn_keeps_a_fresh_copy(home):
    conn = db.connect(home)
    first = job("nightly-export", command="python export.py", shares=("warehouse",), on_since=NOW)
    run = a_running_run(conn, first)
    with db.transaction(conn):
        store.keep_job_at_turn(conn, run.id, first)
    again = replace(first, command="python export.py --again")
    with db.transaction(conn):
        store.keep_job_at_turn(conn, run.id, again)
    assert store.job_at_turn(conn, run) == again


def test_a_run_with_no_copy_of_its_job_reads_the_job_as_it_is(home):
    conn = db.connect(home)
    a_job = job("nightly-export", command="python export.py", on_since=NOW)
    run = a_running_run(conn, a_job)
    assert store.job_at_turn(conn, run) == a_job
    assert store.job_at_turn(conn, replace(run, job_key="nobody")) is None


def test_a_copy_that_cannot_be_read_is_never_the_job_as_it_is(home):
    """Text that is not JSON, JSON of another shape, and a job that no longer reads: each is an
    error, never the job as it is now."""
    conn = db.connect(home)
    a_job = job("nightly-export", command="python export.py", on_since=NOW)
    run = a_running_run(conn, a_job)
    for text in (
        "{not json",
        "[]",
        '{"job": {"name": "Nightly export"}, "on_since": null, "changed_on_page": false}',
        '{"job": {"name": "N", "command": "x", "folder": "."}, "on_since": "noon"}',
    ):
        with db.transaction(conn):
            conn.execute("UPDATE runs SET job_at_turn = ? WHERE id = ?", (text, run.id))
        with pytest.raises(store.JobAtTurnUnreadable):
            store.job_at_turn(conn, run)
