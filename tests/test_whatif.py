from cats_eye import forecast, rules, store, today, whatif
from cats_eye.model import Request
from tests.builders import LA, World, after, at, job, local
from tests.cli_helpers import morning_in_the_database, saved
from tests.test_forecast import USUAL, morning

REPORT = {"name": "Report", "command": "true", "folder": "."}


def lines(conn, kind, key, now, *, live=True, **args):
    found = whatif.preview(conn, Request(kind, key, args), now, LA, live=live)
    assert found.refusal is None
    return found.lines


def test_turning_off_a_job_while_it_runs(home):
    w = World(job("a", start=at("08:00", "12:00")), job("b", start=after("a")), start=local(7))
    w.to(local(8, 10))
    conn = saved(home, w, {"a": 3600, "b": 60})
    said = lines(conn, "off", "a", local(8, 10))
    assert said[:2] == (
        "A will be off until it is turned on again.",
        "Warning: B starts after it and will not start by itself until it is on again.",
    )
    assert "A's 12:00 PM run is no longer planned." in said
    assert "Its run going now is not stopped, but it gets no more tries." in said
    assert "Still planned after it: B." not in said
    assert "B's 9:00 AM run is no longer planned." in said


def test_skipping_a_job_that_is_off(home):
    w = World(job("a", start=at("08:00"), on=False), start=local(7))
    conn = saved(home, w)
    assert lines(conn, "skip", "a", local(7)) == (
        "The next run of A will be skipped (Tue Dec 8, 8:00 AM).",
        "A is off, so this only matters if it is turned on before then.",
    )


def test_turning_off_a_job_whose_run_was_asked_for_by_hand(home):
    w = World(job("y", start=at("08:00"), shares=("t",)), job("x", shares=("t",)), start=local(7))
    w.to(local(8, 10))
    assert w.request("run_now", "x") is None  # it waits its turn behind y
    conn = saved(home, w, {"y": 3600, "x": 60})
    said = lines(conn, "off", "x", local(8, 10))
    assert said == ("X will be off until it is turned on again.",)


def test_a_move_takes_the_jobs_after_it_along(home):
    w = World(job("a", start=at("10:00")), job("b", start=after("a")), start=local(9))
    conn = saved(home, w, {"a": 600, "b": 60})
    assert lines(conn, "move", "a", local(9), to="11:00") == (
        "Today's 10:00 AM run of A moves to 11:00 AM.",
        "B moves from about 10:10 AM to about 11:10 AM.",
    )


def test_a_move_past_another_run_moves_only_the_run_after_it(home):
    # B's runs have no slot. Its 2:10 PM run stays where it is; only the run after A's moved
    # run moves.
    w = World(job("a", start=at("10:00", "14:00")), job("b", start=after("a")), start=local(9))
    conn = saved(home, w, {"a": 600, "b": 60})
    assert lines(conn, "move", "a", local(9), to="15:00") == (
        "Today's 10:00 AM run of A moves to 3:00 PM.",
        "B moves from about 10:10 AM to about 3:10 PM.",
    )


def test_run_now(home):
    conn = morning_in_the_database(home)
    assert lines(conn, "run_now", "build", local(9, 30)) == (
        "Build will be asked to run now.",
        "Build starts about 9:30 AM, and ends about 10:12 AM.",
    )


def test_a_refusal_is_the_rules_own_reason(home):
    conn = morning_in_the_database(home)
    asked = Request("run_now", "build")
    assert whatif.preview(conn, asked, local(9, 30), LA, live=False) == whatif.Preview(
        rules.NOT_LIVE, (), None
    )
    busy = whatif.preview(conn, Request("run_now", "publish"), local(9, 30), LA, live=True)
    assert busy.refusal == "it is already running or waiting"


def test_a_request_that_changes_nothing_says_so(home):
    conn = morning_in_the_database(home)
    assert lines(conn, "on", "build", local(9, 30)) == (whatif.NOTHING,)


def test_saving_the_shared_things_is_said_though_the_state_does_not_change(home):
    """The rules only check the shared things; the scheduler saves them outside the state. What
    the table changes is said by comparing it with the one stored (none here)."""
    conn = morning_in_the_database(home)
    things = {"bi-token": "BI token", "spare": None}
    found = whatif.preview(
        conn, Request("set_shared", None, {"things": things}), local(9, 30), LA, live=True
    )
    assert found.refusal is None and found.lines == (
        "The shared things will be saved.",
        "bi-token will be added, named BI token.",
        "spare will be added.",
    )


def shared_lines(home, stored, things):
    """The lines for set_shared with `things`, in the morning with `stored` as the shared things."""
    conn = morning_in_the_database(home)
    store.replace_shared(conn, stored)
    return lines(conn, "set_shared", None, local(9, 30), things=things)


def test_shared_things_that_change_nothing_say_so(home):
    """A Rename with the name as it was, or an Add of a key with its name: nothing changes."""
    table = {"bi-token": "BI token", "spare": None}
    assert shared_lines(home, table, dict(table)) == (whatif.NOTHING,)


def test_shared_things_say_each_change_in_key_order(home):
    stored = {"bi-token": "BI token", "db-a": "Database A", "old": None, "spare": "Spare"}
    things = {
        "bi-token": "BI token",
        "spare": None,
        "printer": "Printer",
        "new": None,
        "db-a": "Database B",
    }
    assert shared_lines(home, stored, things) == (
        "The shared things will be saved.",
        "db-a will be renamed Database B.",
        "new will be added.",
        "old will be removed.",
        "printer will be added, named Printer.",
        "spare will lose its name.",
    )


def test_a_table_from_an_older_page_says_the_thing_it_drops(home):
    # The page was filled when there were a and b; c was added since. Its Rename of a sends the
    # table it has, which has no c.
    stored = {"a": None, "b": None, "bi-token": None, "c": None}
    things = {"a": "Renamed A", "b": None, "bi-token": None}
    assert shared_lines(home, stored, things) == (
        "The shared things will be saved.",
        "a will be renamed Renamed A.",
        "c will be removed.",
    )


def test_an_add_of_a_key_there_already_is_said_to_rename_it(home):
    stored = {"bi-token": None, "db-a": "Database A"}
    assert shared_lines(home, stored, {"bi-token": None, "db-a": "Database Z"}) == (
        "The shared things will be saved.",
        "db-a will be renamed Database Z.",
    )


def test_an_add_of_a_key_there_already_with_no_name_is_said_to_lose_its_name(home):
    stored = {"bi-token": None, "db-a": "Database A"}
    assert shared_lines(home, stored, {"bi-token": None, "db-a": None}) == (
        "The shared things will be saved.",
        "db-a will lose its name.",
    )


def test_saving_a_new_time_says_what_moves(home):
    # A changed time is a new slot: the job's own runs to come are matched in order, so the run
    # at 10:00 is said to move to 11:00 rather than to go and come back.
    w = World(job("a", start=at("10:00")), job("b", start=after("a")), start=local(9))
    conn = saved(home, w, {"a": 600, "b": 60})
    entry = {
        "name": "A",
        "command": "true",
        "folder": ".",
        "start": {"at": ["11:00"]},
        "usual_length": "10m",
    }
    assert lines(conn, "save_job", "a", local(9), job=entry, new=False) == (
        "A will be saved.",
        "A moves from about 10:00 AM to about 11:00 AM.",
        "B moves from about 10:10 AM to about 11:10 AM.",
    )


def test_a_new_time_that_will_be_skipped_too_is_said(home):
    # The run that started at 8:00 is expected to run to noon, so the 10:00 run will be skipped.
    # Its time changed to 11:00, it will be skipped too: the two skipped runs are matched across
    # slots, and the new time, which will not run, is said.
    w = World(job("a", start=at("08:00", "10:00")), start=local(7))
    w.to(local(9))
    conn = saved(home, w, {"a": 4 * 3600})
    entry = {
        "name": "A",
        "command": "true",
        "folder": ".",
        "start": {"at": ["08:00", "11:00"]},
        "usual_length": "4h",
    }
    assert lines(conn, "save_job", "a", local(9), job=entry, new=False) == (
        "A will be saved.",
        "A's 11:00 AM run will be skipped: its earlier run had not finished.",
        "Its run going now is not stopped.",
    )


def test_saving_a_job_with_one_time_fewer_says_which_run_goes(home):
    w = World(job("a", start=at("10:00", "14:00")), start=local(9))
    conn = saved(home, w, {"a": 600})
    entry = {
        "name": "A",
        "command": "true",
        "folder": ".",
        "start": {"at": ["14:00"]},
        "usual_length": "10m",
    }
    assert lines(conn, "save_job", "a", local(9), job=entry, new=False) == (
        "A will be saved.",
        "A's 10:00 AM run is no longer planned.",
    )


def test_saving_a_new_job_says_when_it_starts(home):
    w = World(job("a", start=at("10:00")), start=local(9))
    conn = saved(home, w, {"a": 600})
    entry = {"name": "Report", "command": "true", "folder": ".", "start": {"at": ["12:00"]}}
    assert lines(conn, "save_job", "report", local(9), job=entry, new=True) == (
        "Report will be saved.",
        "Report starts about 12:00 PM, with no estimate yet for when it ends.",
    )


def test_removing_a_job_says_which_runs_go(home):
    w = World(job("a", start=at("10:00", "14:00")), job("b", start=at("12:00")), start=local(9))
    conn = saved(home, w, {"a": 600, "b": 60})
    assert lines(conn, "remove_job", "a", local(9)) == (
        "A will be removed. Its past runs are kept.",
        "A's 10:00 AM run is no longer planned.",
        "A's 2:00 PM run is no longer planned.",
    )


def test_stopping_a_run_names_the_jobs_after_it(home):
    w = World(job("a", start=at("08:00")), job("b", start=after("a")), start=local(7))
    w.to(local(8, 10))
    conn = saved(home, w, {"a": 3600, "b": 60})
    assert lines(conn, "stop", "a", local(8, 10)) == (
        "A will be stopped.",
        "B's 9:00 AM run will be skipped: A was stopped.",
    )


_TABLES = ("jobs", "runs", "changes", "requests", "settings")


def _everything(conn):
    return {
        table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY rowid")]
        for table in _TABLES
    }


def test_a_preview_writes_nothing(home):
    conn = morning_in_the_database(home)
    was, changes_were = _everything(conn), conn.total_changes
    asked = [
        Request("run_now", "build"),
        Request("stop", "refresh"),
        Request("skip", "publish"),
        Request("move", "download", {"to": "13:00"}),
        Request("on", "build"),
        Request("off", "refresh"),
        Request(
            "save_job", "report", {"job": {**REPORT, "start": {"at": ["11:00"]}}, "new": False}
        ),
        Request("save_job", "extract", {"job": {**REPORT, "name": "Extract"}, "new": True}),
        Request("remove_job", "report"),
    ]
    for request in asked:
        found = whatif.preview(conn, request, local(9, 30), LA, live=True)
        assert found.refusal is None, request
        assert found.lines and found.after is not None
    assert _everything(conn) == was
    assert conn.total_changes == changes_were
    assert not conn.in_transaction


def test_a_plan_that_cannot_be_made_is_said(home, monkeypatch):
    conn = morning_in_the_database(home)
    monkeypatch.setattr(forecast, "_MAX_STEPS", 1)
    assert lines(conn, "run_now", "build", local(9, 30)) == (
        "Build will be asked to run now.",
        today.PLAN_FAILED,
    )


def test_the_state_after_is_the_one_the_rules_give(home):
    conn = morning_in_the_database(home)
    found = whatif.preview(conn, Request("off", "build"), local(9, 30), LA, live=True)
    assert found.after is not None and not found.after.jobs["build"].on


# ---------------------------------------------------------------- more lines from the plan


def test_a_run_that_would_wait_its_turn_says_so(home):
    w = World(job("y", start=at("08:00"), shares=("t",)), job("x", shares=("t",)), start=local(7))
    w.to(local(8, 10))
    conn = saved(home, w, {"y": 3600, "x": 60})
    assert lines(conn, "run_now", "x", local(8, 10)) == (
        "X will be asked to run now.",
        "X waits its turn, starts about 9:00 AM, and ends about 9:01 AM.",
    )


def test_a_shift_under_a_minute_has_no_move_line(home):
    # A takes 30 seconds and holds what B shares: B's 9:30:00 start becomes 9:30:20, and both
    # show as 9:30 AM.
    w = World(
        job("a", shares=("t",)),
        job("b", start=at("09:30"), shares=("t",)),
        start=local(9, 29, 50),
    )
    conn = saved(home, w, {"a": 30, "b": 600})
    assert lines(conn, "run_now", "a", local(9, 29, 50)) == (
        "A will be asked to run now.",
        "A starts about 9:29 AM, and ends about 9:30 AM.",
    )


def test_a_new_run_with_no_estimate_is_not_taken_for_one_already_planned(home):
    # Report (no usual length) is planned after Publish at 10:04; the run asked for now is new,
    # and the 10:04 run stays where it was.
    conn = morning_in_the_database(home)
    assert lines(conn, "run_now", "report", local(9, 30)) == (
        "Report will be asked to run now.",
        "Report starts about 9:30 AM, with no estimate yet for when it ends.",
    )


def test_a_job_planned_with_no_time_of_its_own(home):
    w = morning()
    assert w.request("off", "load") is None
    conn = saved(home, w, dict(USUAL))
    assert lines(conn, "on", "load", local(9, 30)) == (
        "Load will be on. Its times count from now.",
        "Load is planned, after Download.",
    )


def test_a_new_run_that_would_end_without_starting(home):
    w = World(job("a", start=at("10:00")), job("b", start=after("a"), on=False), start=local(9))
    assert w.request("skip", "a") is None
    conn = saved(home, w, {"a": 600, "b": 60})
    assert lines(conn, "on", "b", local(9)) == (
        "B will be on. Its times count from now.",
        "B's run will be skipped: A was skipped.",
    )


def test_runs_that_go_and_a_job_no_longer_planned_today(home):
    conn = morning_in_the_database(home)
    assert lines(conn, "off", "download", local(9, 30)) == (
        "Download will be off until it is turned on again.",
        "Warning: Load starts after it and will not start by itself until it is on again.",
        "Download's 12:00 PM run is no longer planned.",
        "Download's 6:00 PM run is no longer planned.",
        "Load is no longer planned today.",
    )


def test_a_job_with_a_run_after_is_not_said_to_be_no_longer_planned(home):
    # Before, Load is planned with no time, after Download; once it has a run of its own, the
    # plan has no such item for it, and it is still planned.
    conn = morning_in_the_database(home)
    assert lines(conn, "run_now", "load", local(9, 30)) == (
        "Load will be asked to run now.",
        "Load starts about 9:30 AM, and ends about 9:35 AM.",
    )


def test_the_own_job_comes_first_then_the_others_by_time_and_name(home):
    w = World(
        job("a", start=at("10:00", "14:00")),
        job("c", start=after("a")),
        job("b", start=after("a")),
        start=local(9),
    )
    conn = saved(home, w, {"a": 600, "b": 60, "c": 60})
    assert lines(conn, "off", "a", local(9))[3:] == (
        "A's 10:00 AM run is no longer planned.",
        "A's 2:00 PM run is no longer planned.",
        "B's 10:10 AM run is no longer planned.",
        "C's 10:10 AM run is no longer planned.",
        "B's 2:10 PM run is no longer planned.",
        "C's 2:10 PM run is no longer planned.",
    )


def test_a_waiting_run_asked_to_stop(home):
    # The owner's stop gives the run no reason, so its line has none.
    w = World(job("y", start=at("08:00"), shares=("t",)), job("x", shares=("t",)), start=local(7))
    w.to(local(8, 10))
    assert w.request("run_now", "x") is None
    conn = saved(home, w, {"y": 3600, "x": 60})
    assert lines(conn, "stop", "x", local(8, 10)) == (
        "X will be stopped.",
        "X's 9:00 AM run will be stopped.",
    )


def test_a_skip_while_the_job_runs(home):
    w = World(job("a", start=at("08:00", "12:00")), job("b", start=after("a")), start=local(7))
    w.to(local(8, 10))
    conn = saved(home, w, {"a": 3600, "b": 60})
    assert lines(conn, "skip", "a", local(8, 10)) == (
        "The next run of A will be skipped (Tue Dec 8, 12:00 PM).",
        "B's 1:00 PM run will be skipped: A was skipped.",
        "Its run going now is not stopped.",
        "Still planned after it: B.",
    )


def test_the_jobs_after_a_run_by_hand_without_them_are_not_said_to_follow_it(home):
    # A's run going now was asked for by hand without the jobs after it: B follows A's 2:00 PM
    # run, not this one.
    w = World(job("a", start=at("10:00", "14:00")), job("b", start=after("a")), start=local(8))
    w.to(local(9))
    assert w.request("run_now", "a") is None  # it starts at once
    conn = saved(home, w, {"a": 1800, "b": 60})
    said = lines(conn, "skip", "a", local(9))
    assert said == (
        "The next run of A will be skipped (Tue Dec 8, 10:00 AM).",
        "B's 10:30 AM run will be skipped: A was skipped.",
        "Its run going now is not stopped.",
    )
    assert "Still planned after it: B." not in said


def test_the_jobs_after_a_run_by_hand_with_them_are_said_to_follow_it(home):
    w = World(job("a", start=at("10:00", "14:00")), job("b", start=after("a")), start=local(8))
    w.to(local(9))
    assert w.request("run_now", "a", with_followers=True) is None
    conn = saved(home, w, {"a": 1800, "b": 60})
    assert lines(conn, "skip", "a", local(9))[-2:] == (
        "Its run going now is not stopped.",
        "Still planned after it: B.",
    )


def test_skipping_a_job_that_starts_after_another_gives_its_time(home):
    # Its skip has no slot, so no run is named by the own sentence: the plan gives the time.
    w = World(job("a", start=at("10:00")), job("b", start=after("a")), start=local(9))
    conn = saved(home, w, {"a": 600, "b": 60})
    assert lines(conn, "skip", "b", local(9)) == (
        "The next run of B will be skipped.",
        "B's 10:10 AM run will be skipped: skipped by the owner.",
    )


def test_turning_off_a_job_while_it_runs_says_exactly_this(home):
    w = World(job("a", start=at("08:00", "12:00")), job("b", start=after("a")), start=local(7))
    w.to(local(8, 10))
    conn = saved(home, w, {"a": 3600, "b": 60})
    assert lines(conn, "off", "a", local(8, 10)) == (
        "A will be off until it is turned on again.",
        "Warning: B starts after it and will not start by itself until it is on again.",
        "A's 12:00 PM run is no longer planned.",
        "B's 9:00 AM run is no longer planned.",
        "B's 1:00 PM run is no longer planned.",
        "Its run going now is not stopped, but it gets no more tries.",
    )


def test_skipping_a_job_that_another_starts_after(home):
    conn = morning_in_the_database(home)
    assert lines(conn, "skip", "download", local(9, 30)) == (
        "The next run of Download will be skipped (Tue Dec 8, 12:00 PM).",
        "Load's run will be skipped: Download was skipped.",
    )


def test_a_plan_that_cannot_be_made_keeps_the_off_warnings(home, monkeypatch):
    conn = morning_in_the_database(home)
    monkeypatch.setattr(forecast, "_MAX_STEPS", 1)
    assert lines(conn, "off", "download", local(9, 30)) == (
        "Download will be off until it is turned on again.",
        "Warning: Load starts after it and will not start by itself until it is on again.",
        today.PLAN_FAILED,
    )


def test_a_moved_run_that_will_be_skipped_says_so(home):
    # A's 8:00 run is expected to end about 11:00, so at 10:00 A is still busy and its moved run
    # is dropped.
    w = World(job("a", start=at("08:00", "12:00")), start=local(7))
    w.to(local(8, 10))
    conn = saved(home, w, {"a": 3 * 3600})
    assert lines(conn, "move", "a", local(8, 10), to="10:00") == (
        "Today's 12:00 PM run of A moves to 10:00 AM.",
        "A's 10:00 AM run will be skipped: its earlier run had not finished.",
        "Its run going now is not stopped.",
    )


def test_a_moved_run_that_will_wait_its_turn_says_so(home):
    # Y holds the shared thing until about 11:00, so A's run moved to 10:00 waits for it.
    w = World(
        job("y", start=at("08:00"), shares=("t",)),
        job("a", start=at("12:00"), shares=("t",)),
        start=local(7),
    )
    w.to(local(8, 10))
    conn = saved(home, w, {"y": 3 * 3600, "a": 600})
    assert lines(conn, "move", "a", local(8, 10), to="10:00") == (
        "Today's 12:00 PM run of A moves to 10:00 AM.",
        "A waits its turn, starts about 11:00 AM, and ends about 11:10 AM.",
    )


def test_a_moved_run_with_no_estimate_that_will_wait_its_turn_says_so(home):
    w = World(
        job("y", start=at("08:00"), shares=("t",)),
        job("a", start=at("12:00"), shares=("t",)),
        start=local(7),
    )
    w.to(local(8, 10))
    conn = saved(home, w, {"y": 3 * 3600, "a": None})
    assert lines(conn, "move", "a", local(8, 10), to="10:00") == (
        "Today's 12:00 PM run of A moves to 10:00 AM.",
        "A waits its turn, starts about 11:00 AM, with no estimate yet for when it ends.",
    )


def test_a_moved_run_that_starts_within_the_minute_of_its_new_time_is_not_said_again(home):
    # Y ends at 10:00:30, so A's run moved to 10:00 starts at 10:00:30: shown as 10:00 AM.
    w = World(
        job("y", start=at("08:00"), shares=("t",)),
        job("a", start=at("12:00"), shares=("t",)),
        start=local(7),
    )
    w.to(local(8, 10))
    conn = saved(home, w, {"y": 2 * 3600 + 30, "a": 600})
    assert lines(conn, "move", "a", local(8, 10), to="10:00") == (
        "Today's 12:00 PM run of A moves to 10:00 AM.",
    )


def test_a_move_names_the_run_it_moves(home):
    conn = morning_in_the_database(home)
    # Download runs every 6 hours from 12:00 AM: at 9:30 its runs left today are 12:00 and 18:00.
    request = Request("move", "download", {"from": "18:00", "to": "19:00"})
    found = whatif.preview(conn, request, local(9, 30), LA, live=True)
    assert found.refusal is None
    assert found.lines[0] == "Today's 6:00 PM run of Download moves to 7:00 PM."
