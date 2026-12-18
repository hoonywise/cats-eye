import json
import threading
from contextlib import closing
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import pytest

from cats_eye import ask, cli, db, jobsfile, paths, proc, store
from cats_eye.clock import FakeClock, to_text
from cats_eye.connections import Connection
from cats_eye.model import Request, Run, RunState
from tests.builders import LA, World, at, job, local
from tests.cli_helpers import (
    a_scheduler,
    file_with_folder,
    loaded,
    morning_in_the_database,
    run_cli,
    saved,
)
from tests.helpers import state_of, wait_until
from tests.test_jobsfile import EXAMPLE, an_export_file


def test_load_then_save_gives_the_same_jobs(home: Path, tmp_path: Path):
    source = loaded(home, tmp_path)
    code, out = run_cli(home, "jobs", "save", str(tmp_path / "out.toml"))
    assert (code, out) == (0, f"4 jobs saved to {tmp_path / 'out.toml'}.\n")
    saved = jobsfile.parse((tmp_path / "out.toml").read_text())
    assert saved == jobsfile.parse(source.read_text())


def test_a_file_with_mistakes_loads_nothing(home: Path, tmp_path: Path):
    bad = tmp_path / "jobs.toml"
    bad.write_text(EXAMPLE.replace("shares", "shars"))
    code, out = run_cli(home, "jobs", "load", str(bad))
    assert code == 2 and 'dashboard-refresh: "shars" is not a setting' in out
    assert store.jobs(db.connect(home)) == {}


def test_a_file_that_cannot_be_read_says_so(home: Path, tmp_path: Path):
    code, out = run_cli(home, "jobs", "load", str(tmp_path / "missing.toml"))
    assert code == 2 and out.startswith(f"The file {tmp_path / 'missing.toml'} could not be read")
    binary = tmp_path / "binary.toml"
    binary.write_bytes(b"\xff\xfe\x00")
    code, out = run_cli(home, "jobs", "load", str(binary))
    assert code == 2
    assert out == f"{binary} is not saved as UTF-8 text. Save it as UTF-8 and load it again.\n"


def test_a_file_with_a_byte_order_mark_loads(home: Path, tmp_path: Path):
    source = loaded(home, tmp_path)
    marked = tmp_path / "marked.toml"
    marked.write_bytes(b"\xef\xbb\xbf" + source.read_bytes())
    assert run_cli(home, "jobs", "load", str(marked)) == (0, "4 jobs loaded.\n")


def test_a_file_saved_as_utf16_is_named_as_such(home: Path, tmp_path: Path):
    source = loaded(home, tmp_path)
    wide = tmp_path / "wide.toml"
    wide.write_bytes(source.read_text().encode("utf-16"))
    code, out = run_cli(home, "jobs", "load", str(wide))
    assert (code, out) == (
        2,
        f"{wide} is not saved as UTF-8 text. Save it as UTF-8 and load it again.\n",
    )


@pytest.mark.parametrize("text", ["", "# nothing here\n", "[jobs]\n"])
def test_a_file_with_no_jobs_is_refused_unless_asked(home: Path, tmp_path: Path, text: str):
    loaded(home, tmp_path)
    empty = tmp_path / "empty.toml"
    empty.write_text(text)
    code, out = run_cli(home, "jobs", "load", str(empty))
    assert code == 2 and out == (
        f"{empty} has no jobs in it. Loading it would remove every job, so nothing was loaded. "
        "To remove them all on purpose, add --allow-empty.\n"
    )
    assert len(store.jobs(db.connect(home))) == 4
    assert run_cli(home, "jobs", "load", str(empty), "--allow-empty") == (0, "0 jobs loaded.\n")
    assert store.jobs(db.connect(home)) == {}


def test_a_missing_folder_is_a_warning_when_loading(home: Path, tmp_path: Path):
    code, out = run_cli(home, "jobs", "load", str(file_with_folder(tmp_path, "/nowhere/at/all")))
    assert code == 0
    assert "Warning: the folder of Warehouse build does not exist: /nowhere/at/all" in out
    assert out.count("Warning:") == 4 and out.endswith("4 jobs loaded.\n")


def test_loading_a_sql_export_whose_folder_is_missing_warns_and_loads(home: Path, tmp_path: Path):
    gone = tmp_path / "gone"
    file = tmp_path / "jobs.toml"
    file.write_text(an_export_file(gone))
    code, out = run_cli(home, "jobs", "load", str(file))
    assert (code, out) == (
        0,
        f"Warning: the folder of Orders export does not exist: {gone}\n"
        'Warning: Orders export uses the database connection "warehouse", '
        "which is not set up here.\n1 job loaded.\n",
    )


def test_loading_a_job_whose_secret_is_not_set_up_warns_and_loads(home: Path, tmp_path: Path):
    file = tmp_path / "jobs.toml"
    file.write_text(
        "[jobs.report-refresh]\n"
        'name = "Report refresh"\n'
        'command = "python -m refresh"\n'
        f"folder = '{tmp_path}'\n"
        'secrets = { REPORT_TOKEN = "report-token" }\n'
    )
    code, out = run_cli(home, "jobs", "load", str(file))
    assert (code, out) == (
        0,
        'Warning: Report refresh refers to the stored secret "report-token", '
        "which is not set up here.\n1 job loaded.\n",
    )


def test_loading_a_job_whose_connection_is_not_set_up_warns_and_loads(home: Path, tmp_path: Path):
    file = tmp_path / "jobs.toml"
    file.write_text(
        an_export_file(tmp_path) + "\n[jobs.orders-export.waits_for]\n"
        "connection = 'warehouse'\n"
        "query = 'SELECT 1'\n"
    )
    code, out = run_cli(home, "jobs", "load", str(file))
    assert (code, out) == (
        0,
        'Warning: Orders export uses the database connection "warehouse", '
        "which is not set up here.\n1 job loaded.\n",
    )
    with closing(db.connect(home)) as conn:
        store.put_connection(conn, Connection("warehouse", "sqlite", database=str(tmp_path / "w")))
    assert run_cli(home, "jobs", "load", str(file)) == (0, "1 job loaded.\n")


def test_loading_opens_the_database_once(home: Path, tmp_path: Path, monkeypatch):
    real = cli._database
    opened: list[bool] = []

    def counted(args):
        opened.append(True)
        return real(args)

    monkeypatch.setattr(cli, "_database", counted)
    loaded(home, tmp_path)
    assert len(opened) == 1


def test_with_no_scheduler_running_changes_still_take_effect(home: Path, tmp_path: Path):
    loaded(home, tmp_path)
    assert run_cli(home, "off", "dashboard-refresh") == (0, "Dashboard refresh is off.\n")
    assert store.jobs(db.connect(home))["dashboard-refresh"].on is False
    assert run_cli(home, "run-now", "dashboard-refresh") == (
        1,
        "Not done: the scheduler is not running.\n",
    )
    assert run_cli(home, "on", "dashboard-refresh") == (0, "Dashboard refresh is on.\n")
    assert store.jobs(db.connect(home))["dashboard-refresh"].on is True


def test_with_a_scheduler_running_it_waits_for_the_answer(home: Path, tmp_path: Path):
    loaded(home, tmp_path)
    with a_scheduler(home):  # a real scheduler in a child process
        code, out = run_cli(home, "run-now", "vendor-load")
        # Let the run it made end, so nothing it started is still going when the test ends.
        wait_until(lambda: state_of(home, "vendor-load") in ("failed", "succeeded"))
    assert (code, out) == (0, "Vendor load is starting.\n")


def test_an_unknown_job(home: Path, tmp_path: Path):
    loaded(home, tmp_path)
    assert run_cli(home, "skip", "nobody") == (1, 'Not done: there is no job called "nobody".\n')


def test_skip_and_move_say_what_will_happen(home: Path, tmp_path: Path):
    clk = FakeClock(local(8))
    loaded(home, tmp_path, clk=clk)
    assert (
        run_cli(home, "skip", "warehouse-build", clk=clk)[1]
        == "The next run of Warehouse build will be skipped (Wed Dec 9, 5:30 AM).\n"
    )
    assert (
        run_cli(home, "move", "dashboard-refresh", "--to", "10:30", clk=clk)[1]
        == "Today's 8:45 AM run of Dashboard refresh moves to 10:30 AM.\n"
    )


def test_skipping_a_job_that_starts_after_another_shows_no_time(home: Path, tmp_path: Path):
    clk = FakeClock(local(8))
    loaded(home, tmp_path, clk=clk)
    out = run_cli(home, "skip", "vendor-load", clk=clk)[1]
    assert out == "The next run of Vendor load will be skipped.\n"


def test_skipping_a_run_that_was_moved_shows_the_moved_time(home: Path, tmp_path: Path):
    clk = FakeClock(local(8))
    loaded(home, tmp_path, clk=clk)
    run_cli(home, "move", "dashboard-refresh", "--to", "10:30", clk=clk)
    out = run_cli(home, "skip", "dashboard-refresh", clk=clk)[1]
    assert out == "The next run of Dashboard refresh will be skipped (Tue Dec 8, 10:30 AM).\n"


def test_a_move_that_is_refused_says_why(home: Path, tmp_path: Path):
    clk = FakeClock(local(8))
    loaded(home, tmp_path, clk=clk)
    code, out = run_cli(home, "move", "dashboard-refresh", "--to", "07:00", clk=clk)
    assert (code, out) == (1, "Not done: that time has already passed.\n")


def test_stopping_a_run_that_is_waiting(home: Path, tmp_path: Path):
    clk = FakeClock(local(8))
    loaded(home, tmp_path, clk=clk)
    conn = db.connect(home)
    run = Run(-1, "vendor-load", "manual", local(8), RunState.WAITING_TURN, local(8))
    before = store.load_state(conn, local(8))
    with db.transaction(conn):
        store.save_state(conn, before, replace(before, runs=(run,)), local(8))
    assert run_cli(home, "stop", "vendor-load", clk=clk) == (0, "Vendor load is being stopped.\n")
    assert run_cli(home, "stop", "warehouse-build", clk=clk) == (
        1,
        "Not done: it is not running or waiting.\n",
    )


def test_turning_off_a_job_that_others_follow_warns(home: Path, tmp_path: Path):
    loaded(home, tmp_path)
    assert run_cli(home, "off", "vendor-download")[1] == (
        "Vendor download is off.\n"
        "Warning: Vendor load starts after it and will not start by itself until it is on again.\n"
    )
    run_cli(home, "off", "vendor-load")
    assert run_cli(home, "off", "vendor-download")[1] == "Vendor download is off.\n"


def test_jobs_list_shows_every_job_even_one_that_is_off(home: Path, tmp_path: Path):
    loaded(home, tmp_path)
    run_cli(home, "off", "vendor-load")
    out = run_cli(home, "jobs", "list")[1].splitlines()
    assert len(out) == 4  # in order of name
    assert (
        out[2]
        == "Vendor load (vendor-load)   off   after Vendor download   no estimate yet   never ran"
    )
    assert out[3] == (
        "Warehouse build (warehouse-build)   on   at 5:30 AM on mon tue wed thu fri"
        "   no estimate yet   never ran"
    )
    assert out[0].startswith("Dashboard refresh (dashboard-refresh)   on   at 8:45 AM   ")
    assert "every 6h from 12:00 AM, until it succeeds" in out[1]


def test_jobs_list_shows_the_usual_length_and_the_last_result(home: Path):
    morning_in_the_database(home).close()
    out = run_cli(home, "jobs", "list")[1].splitlines()
    build = next(line for line in out if line.startswith("Build (build)"))
    assert build.endswith("   42m   succeeded Tue Dec 8, 6:12 AM")


def test_a_reload_that_says_on_turns_a_job_back_on_and_one_that_does_not_leaves_it_off(
    home: Path, tmp_path: Path
):
    source = loaded(home, tmp_path)
    run_cli(home, "off", "warehouse-build")
    assert run_cli(home, "jobs", "load", str(source))[0] == 0  # the file does not say `on`
    assert store.jobs(db.connect(home))["warehouse-build"].on is False
    says_on = source.read_text().replace(
        'name = "Warehouse build"', 'name = "Warehouse build"\non = true'
    )
    source.write_text(says_on)
    assert run_cli(home, "jobs", "load", str(source))[0] == 0
    assert store.jobs(db.connect(home))["warehouse-build"].on is True


def test_load_refuses_to_undo_the_page_and_replace_goes_on(home: Path, tmp_path: Path):
    clk = FakeClock(local(8))
    source = loaded(home, tmp_path, clk=clk)
    conn = db.connect(home)
    build = jobsfile.job_to_dict(store.jobs(conn)["warehouse-build"])
    entry = {**build, "command": "python build_warehouse.py --full"}
    on_the_page = Request("save_job", "warehouse-build", {"job": entry, "new": False})
    assert ask.send(conn, home, on_the_page, clk, LA) == ("done", None)
    assert run_cli(home, "jobs", "load", str(source), clk=clk) == (
        1,
        "Not done: these jobs were last changed on the page, and this file would undo that: "
        "Warehouse build. To keep a copy of the jobs as they are now, run jobs save first; "
        "to load this file anyway, add --replace.\n",
    )
    assert store.jobs(conn)["warehouse-build"].command == "python build_warehouse.py --full"
    assert run_cli(home, "jobs", "load", str(source), "--replace", clk=clk) == (
        0,
        "4 jobs loaded.\n",
    )
    build_now = store.jobs(conn)["warehouse-build"]
    assert build_now.command == "python build_warehouse.py" and not build_now.changed_on_page
    conn.close()


def test_load_that_the_rules_would_refuse_is_not_saved_while_the_scheduler_does_not_answer(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    clk = FakeClock(local(8))
    source = loaded(home, tmp_path, clk=clk)
    conn = db.connect(home)
    build = jobsfile.job_to_dict(store.jobs(conn)["warehouse-build"])
    entry = {**build, "command": "python build_warehouse.py --full"}
    on_the_page = Request("save_job", "warehouse-build", {"job": entry, "new": False})
    assert ask.send(conn, home, on_the_page, clk, LA) == ("done", None)
    monkeypatch.setattr(ask, "ANSWER_WAIT_S", 0.3)
    held = proc.Lock.acquire(paths.lock_file(home))
    assert held is not None
    try:
        code, out = run_cli(home, "jobs", "load", str(source), clk=clk)
        assert code == 1
        assert out.startswith("Not done: these jobs were last changed on the page, ")
        kinds = [r["kind"] for r in conn.execute("SELECT kind FROM requests ORDER BY id")]
        assert "load_jobs" not in kinds[2:]  # the first load_jobs is from `loaded`
        assert run_cli(home, "jobs", "load", str(source), "--replace", clk=clk) == (
            1,
            "Not done: the scheduler did not answer.\n",
        )
        rows = conn.execute("SELECT kind, state FROM requests ORDER BY id").fetchall()
        assert [tuple(row) for row in rows][2:] == [("load_jobs", "cancelled")]
    finally:
        held.release()
        conn.close()


def test_a_load_no_scheduler_answers_in_time_is_not_done(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Cancelled, not "saved": carried out later, its refusal would be seen by no one."""
    clk = FakeClock(local(8))
    source = loaded(home, tmp_path, clk=clk)
    monkeypatch.setattr(ask, "ANSWER_WAIT_S", 0.3)
    held = proc.Lock.acquire(paths.lock_file(home))
    assert held is not None
    try:
        assert run_cli(home, "jobs", "load", str(source), clk=clk) == (
            1,
            "Not done: the scheduler did not answer.\n",
        )
    finally:
        held.release()
    with closing(db.connect(home)) as conn:
        rows = conn.execute("SELECT kind, state FROM requests ORDER BY id").fetchall()
    assert [tuple(row) for row in rows] == [("load_jobs", "done"), ("load_jobs", "cancelled")]


def test_saving_does_not_overwrite_a_file_without_force(home: Path, tmp_path: Path):
    loaded(home, tmp_path)
    target = tmp_path / "out.toml"
    target.write_text("keep me")
    code, out = run_cli(home, "jobs", "save", str(target))
    assert code == 1 and out == f"Not saved: {target} already exists. Use --force to replace it.\n"
    assert target.read_text() == "keep me"
    assert run_cli(home, "jobs", "save", str(target), "--force") == (
        0,
        f"4 jobs saved to {target}.\n",
    )
    assert target.read_text().startswith("[shared.bi-token]")


def test_a_scheduler_that_holds_the_lock_but_does_not_answer(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    loaded(home, tmp_path)
    monkeypatch.setattr(ask, "ANSWER_WAIT_S", 0.3)
    held = proc.Lock.acquire(paths.lock_file(home))
    assert held is not None
    try:
        assert run_cli(home, "run-now", "vendor-load", "--and-after") == (
            1,
            "Not done: the scheduler did not answer.\n",
        )
        saved = "Saved. The scheduler has not picked it up yet.\n"
        assert run_cli(home, "stop", "vendor-load") == (0, saved)
        assert run_cli(home, "skip", "vendor-load") == (0, saved)
        assert run_cli(home, "off", "vendor-load") == (0, saved)
        assert run_cli(home, "on", "vendor-load") == (0, saved)
        assert run_cli(home, "move", "warehouse-build", "--to", "10:30") == (0, saved)
    finally:
        held.release()
    conn = db.connect(home)
    rows = conn.execute("SELECT kind, state, args FROM requests ORDER BY id").fetchall()
    assert [(r["kind"], r["state"]) for r in rows][1:] == [  # the first is the jobs file
        ("run_now", "cancelled"),
        ("stop", "new"),
        ("skip", "new"),
        ("off", "new"),
        ("on", "new"),
        ("move", "new"),
    ]
    assert json.loads(rows[1]["args"]) == {"with_followers": True}


def test_today_prints_the_header_then_the_rows_in_columns(home: Path):
    morning_in_the_database(home).close()
    code, out = run_cli(home, "today", clk=FakeClock(local(9, 30)))
    lines = out.splitlines()
    assert code == 0
    assert lines[:3] == [
        "Tuesday, December 8. 1 running, 1 waiting.",
        "The scheduler is not running.",
        "",
    ]
    assert lines[3] == "5:30 AM to 6:12 AM  Build     succeeded (42m)"
    assert lines[-1] == "                    Load      after Download"
    assert len(lines) == 3 + 8


def test_runs_lists_the_history(home: Path):
    conn = morning_in_the_database(home)
    run_id = store.recent_runs(conn, "build", 1)[0].id
    code, out = run_cli(home, "runs", "build", clk=FakeClock(local(9, 30)))
    assert (code, out) == (
        0,
        f"succeeded   due 5:30 AM   started 5:30 AM   42m   output/{run_id}/try-1.log\n",
    )


def test_runs_without_a_job_names_the_job_and_lists_the_newest_first(home: Path):
    morning_in_the_database(home).close()
    code, out = run_cli(home, "runs", clk=FakeClock(local(9, 30)))
    assert code == 0
    assert [line.split("   ")[:3] for line in out.splitlines()] == [
        ["Publish", "waiting its turn", "due 9:00 AM"],
        ["Refresh", "running", "due 8:45 AM"],
        ["Download", "not yet", "due 6:00 AM"],
        ["Build", "succeeded", "due 5:30 AM"],
    ]


def test_runs_reaches_back_the_days_asked_for(home: Path):
    conn = morning_in_the_database(home)
    last_week = local(5, 30, day=date(2026, 12, 3))
    old = Run(-1, "build", "schedule", last_week, RunState.FAILED, last_week)
    before = store.load_state(conn, local(9, 30))
    with db.transaction(conn):
        store.save_state(conn, before, replace(before, runs=(*before.runs, old)), local(9, 30))
    clk = FakeClock(local(9, 30))
    assert len(run_cli(home, "runs", "build", clk=clk)[1].splitlines()) == 1  # Dec 4 to Dec 8
    longer = run_cli(home, "runs", "build", "--days", "6", clk=clk)[1].splitlines()
    assert len(longer) == 2
    assert longer[1] == "failed   due Thu Dec 3, 5:30 AM   never started   -   -"
    with pytest.raises(SystemExit):  # the command line's own refusal of a number below 1
        run_cli(home, "runs", "--days", "0", clk=clk)


def test_runs_of_an_unknown_job(home: Path):
    morning_in_the_database(home).close()
    assert run_cli(home, "runs", "nobody") == (1, 'There is no job called "nobody".\n')


def test_a_command_that_waits_applies_its_request_when_the_lock_frees(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    loaded(home, tmp_path)
    monkeypatch.setattr(ask, "ANSWER_WAIT_S", 5)
    held = proc.Lock.acquire(paths.lock_file(home))
    assert held is not None
    timer = threading.Timer(0.5, held.release)  # another command, done a moment later
    timer.start()
    try:
        assert run_cli(home, "off", "vendor-load") == (0, "Vendor load is off.\n")
    finally:
        timer.join()
    assert store.jobs(db.connect(home))["vendor-load"].on is False


def _a_refresh_whose_first_try_failed(home: Path, *, final: str) -> None:
    """One run of `refresh` whose first try failed with exit code 3; it then ended as `final`."""
    w = World(job("refresh", start=at("08:00")), start=local(7))
    w.to(local(8))
    w.finish("refresh", exit_code=3 if final == "failed" else 0)
    conn = saved(home, w)  # a try for the run, with exit code 0 and the run's state as its result
    run_id = store.recent_runs(conn, "refresh", 1)[0].id
    first = store.tries(conn, run_id)[0]
    assert first.started_at is not None and first.ended_at is not None
    store.end_try(conn, first.id, first.ended_at, 3, "failed")
    if final != "failed":
        starts = first.ended_at + timedelta(minutes=1)
        later = store.add_try(conn, run_id, 2, starts, f"output/{run_id}/try-2.log")
        store.end_try(conn, later, starts + timedelta(minutes=1), 0, final)
    conn.close()


def test_runs_shows_the_exit_code_of_a_failed_try(home: Path):
    _a_refresh_whose_first_try_failed(home, final="failed")
    code, out = run_cli(home, "runs", "refresh", clk=FakeClock(local(9)))
    assert code == 0
    assert out.startswith("failed (exit code 3)   due 8:00 AM")


def test_runs_shows_an_earlier_failed_try_of_a_run_that_succeeded(home: Path):
    _a_refresh_whose_first_try_failed(home, final="succeeded")
    out = run_cli(home, "runs", "refresh", clk=FakeClock(local(9)))[1]
    assert out.startswith("succeeded (an earlier try failed: exit code 3)   due 8:00 AM")


def test_jobs_list_shows_what_a_job_shares(home: Path, tmp_path: Path):
    loaded(home, tmp_path)
    out = run_cli(home, "jobs", "list")[1].splitlines()
    dashboard = next(line for line in out if line.startswith("Dashboard refresh"))
    warehouse = next(line for line in out if line.startswith("Warehouse build"))
    assert "   shares bi-token   " in dashboard
    assert "shares" not in warehouse


def test_jobs_list_shows_a_shared_things_name(home: Path, tmp_path: Path):
    folder = tmp_path / "work"
    folder.mkdir()
    text = EXAMPLE.replace("C:\\work\\warehouse", str(folder))
    text = text.replace("C:\\work\\dashboards", str(folder))
    text = text.replace("C:\\work\\vendor", str(folder))
    text = text.replace("[shared.bi-token]", '[shared.bi-token]\nname = "BI token"')
    path = tmp_path / "named.toml"
    path.write_text(text)
    assert run_cli(home, "jobs", "load", str(path))[0] == 0
    out = run_cli(home, "jobs", "list")[1].splitlines()
    dashboard = next(line for line in out if line.startswith("Dashboard refresh"))
    assert "   shares BI token   " in dashboard


def test_jobs_list_says_when_there_are_no_jobs(home: Path):
    assert run_cli(home, "jobs", "list") == (0, "No jobs are loaded.\n")


def test_runs_never_prints_a_negative_length(home: Path):
    conn = morning_in_the_database(home)
    (run,) = store.recent_runs(conn, "build", 1)
    assert run.started_at is not None
    set_back = to_text(run.started_at - timedelta(seconds=90))  # the clock was set back
    with db.transaction(conn):
        conn.execute("UPDATE runs SET ended_at = ? WHERE id = ?", (set_back, run.id))
        conn.execute("UPDATE tries SET ended_at = ? WHERE run_id = ?", (set_back, run.id))
    code, out = run_cli(home, "runs", "build", clk=FakeClock(local(9, 30)))
    assert code == 0
    assert "   0s   " in out
    assert "-" not in out.split("   output/")[0]
