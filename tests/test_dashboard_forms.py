"""The job form: a job as the entry a jobs file holds, the routes that give it, and saving or
removing a job from the page."""

import os
import re
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta

import pytest

from cats_eye import db, jobsfile, paths, sql_files, store, stored_secrets
from cats_eye.clock import FakeClock
from cats_eye.connections import Connection
from cats_eye.dashboard import app, forms, pane
from cats_eye.model import Check, Job, Request, SqlExport
from cats_eye.proc import Lock
from tests.builders import LA, WED, World, after, at, every, job, local
from tests.cli_helpers import morning_in_the_database, saved
from tests.dash_helpers import START, client_for, post
from tests.test_jobsfile import EXAMPLE

NAMES = {
    "build": "Build",
    "download": "Download",
    "load": "Load",
    "publish": "Publish",
    "refresh": "Refresh",
    "report": "Report",
}


def save(entry, *, key="report", new=False, **more):
    """The body of a save_job; `more` adds arguments (`was`)."""
    return {"kind": "save_job", "job": key, "args": {"job": entry, "new": new, **more}}


# ---------------------------------------------------------------- from the brief


def test_a_key_from_a_name():
    assert forms.key_from_name("Dashboard refresh", ()) == "dashboard-refresh"
    assert forms.key_from_name("  Año 2026: Q1!  ", ()) == "a-o-2026-q1"
    assert forms.key_from_name("!!!", ()) == "job"
    assert forms.key_from_name("Build", ("build", "build-2")) == "build-3"


def test_the_entry_of_a_job_reads_back_as_the_same_job():
    refresh = jobsfile.parse(EXAMPLE).jobs["dashboard-refresh"]
    entry = forms.entry_of(replace(refresh, on=False))
    assert "on" not in entry
    assert jobsfile.job_from_dict("dashboard-refresh", entry) == refresh


def test_saving_a_job_from_the_page(home, tmp_path):
    morning_in_the_database(home)
    client = client_for(home)
    entry = {
        "name": "Report",
        "command": "true",
        "folder": str(tmp_path),
        "start": {"at": ["11:00"]},
    }
    body = {"kind": "save_job", "job": "report", "args": {"job": entry, "new": False}}
    asked = post(client, "/api/preview", body).get_json()
    assert asked["refusal"] is None and asked["warning"] is None
    assert asked["lines"][0] == "Report will be saved."
    assert post(client, "/api/requests", body).get_json() == {
        "outcome": "done",
        "lines": ["Report is saved."],
    }


def test_a_form_opened_before_the_job_changed_cannot_save_over_the_change(home):
    """The form sends the entry it was filled from as `was`; the rules refuse it once the job
    has changed since, and accept it from a form filled after."""
    morning_in_the_database(home)
    client = client_for(home)
    opened = client.get("/api/jobs/report/entry").get_json()["entry"]
    elsewhere = {**opened, "command": "python report2.py"}  # another tab
    assert post(client, "/api/requests", save(elsewhere)).get_json()["outcome"] == "done"
    stale = save({**opened, "start": {"at": ["11:00"]}}, was=opened)
    stale_said = "Report was changed since this form was opened. Open it again to see the change"
    assert post(client, "/api/preview", stale).get_json()["refusal"] == stale_said
    assert post(client, "/api/requests", stale).get_json() == {
        "outcome": "refused",
        "lines": [f"Not done: {stale_said}."],
    }
    with closing(db.connect(home)) as conn:
        found = store.get_job(conn, "report")
    assert found is not None and found.command == "python report2.py"
    fresh = client.get("/api/jobs/report/entry").get_json()["entry"]
    again = save({**fresh, "start": {"at": ["11:00"]}}, was=fresh)
    assert post(client, "/api/requests", again).get_json() == {
        "outcome": "done",
        "lines": ["Report is saved."],
    }
    not_an_entry = post(client, "/api/preview", save(fresh, was=["report"]))
    assert not_an_entry.status_code == 400
    assert not_an_entry.get_json() == {"error": "was must be an object."}


def test_a_save_no_scheduler_answers_in_time_is_not_done(home, monkeypatch):
    """Cancelled, not "saved": carried out later, its refusal would be seen by no one."""
    morning_in_the_database(home).close()
    client = client_for(home)
    monkeypatch.setattr(app, "PAGE_WAIT_S", 0.2)
    lock = Lock.acquire(paths.lock_file(home))  # a scheduler that never answers
    assert lock is not None
    entry = {"name": "Report", "command": "true", "folder": ".", "start": {"at": ["11:00"]}}
    try:
        answer = post(client, "/api/requests", save(entry))
    finally:
        lock.release()
    assert answer.get_json() == {
        "outcome": "cancelled",
        "lines": ["Not done: the scheduler did not answer."],
    }
    with closing(db.connect(home)) as conn:
        rows = conn.execute("SELECT kind, state FROM requests").fetchall()
        assert [tuple(row) for row in rows] == [("save_job", "cancelled")]
        report = store.get_job(conn, "report")
    assert report is not None and report.start != jobsfile.job_from_dict("report", entry).start


def test_a_folder_that_does_not_exist_is_a_warning_not_a_refusal(home, tmp_path):
    conn = morning_in_the_database(home)
    client = client_for(home)
    nowhere = str(tmp_path / "nowhere")
    entry = {"name": "Report", "command": "true", "folder": nowhere}
    asked = post(client, "/api/preview", save(entry)).get_json()
    assert asked["refusal"] is None
    assert asked["warning"] == f"The folder does not exist on this PC: {nowhere}"
    assert asked["lines"][0] == "Report will be saved."
    assert post(client, "/api/requests", save(entry)).get_json()["outcome"] == "done"
    saved_job = store.get_job(conn, "report")
    assert saved_job is not None and saved_job.folder == nowhere


def test_a_folder_that_cannot_be_looked_at_is_a_warning_not_an_error(home, tmp_path, monkeypatch):
    """A folder the dashboard cannot look at (no permission, a name too long) is not known to
    exist: it is warned about like a missing one, and the job can still be saved."""
    morning_in_the_database(home)
    client = client_for(home)
    locked = str(tmp_path / "locked" / "work")
    looking = os.stat

    def stat(path, *args, **kwargs):
        if os.fspath(path) == locked:
            raise PermissionError(13, "Permission denied", locked)
        return looking(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)
    too_long = str(tmp_path / ("x" * 300))  # a name longer than any file system allows
    for folder in (locked, too_long):
        entry = {"name": "Report", "command": "true", "folder": folder}
        answer = post(client, "/api/preview", save(entry))
        assert answer.status_code == 200, folder
        asked = answer.get_json()
        assert asked["refusal"] is None
        assert asked["warning"] == f"The folder does not exist on this PC: {folder}"
        assert asked["lines"][0] == "Report will be saved."


def test_a_mistake_in_the_form_is_the_refusal(home, tmp_path):
    conn = morning_in_the_database(home)
    client = client_for(home)
    entry = {
        "name": "Report",
        "command": "true",
        "folder": str(tmp_path),
        "start": {"at": ["25:00"]},
    }
    asked = post(client, "/api/preview", save(entry)).get_json()
    assert asked["refusal"].startswith("report: ")
    assert asked["refusal"] == 'report: "25:00" is not a time; use HH:MM from 00:00 to 23:59'
    assert asked["lines"] == []
    assert conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 0


def test_saving_a_job_with_an_unknown_secret_is_refused_by_name(home, tmp_path, fake_keyring):
    conn = morning_in_the_database(home)
    stored_secrets.change(conn, stored_secrets.Act("set", "report-token", "tok-123", None, None))
    client = client_for(home)
    entry = {
        "name": "Report",
        "command": "true",
        "folder": str(tmp_path),
        "secrets": {"REPORT_TOKEN": "report-token", "OTHER": "no-such", "AGAIN": "no-such-2"},
    }
    mistakes = [
        '"no-such" is not set up here; add it on the settings page first',
        '"no-such-2" is not set up here; add it on the settings page first',
    ]
    asked = post(client, "/api/preview", save(entry)).get_json()
    assert asked == {"refusal": "; ".join(mistakes), "mistakes": mistakes, "lines": []}
    sent = post(client, "/api/requests", save(entry)).get_json()
    assert sent == {"outcome": "refused", "lines": [f"Not done: {'; '.join(mistakes)}."]}
    assert conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 0
    del entry["secrets"]["OTHER"], entry["secrets"]["AGAIN"]
    assert post(client, "/api/preview", save(entry)).get_json()["refusal"] is None


def test_a_secret_named_twice_is_one_mistake(home, tmp_path, fake_keyring):
    morning_in_the_database(home).close()
    entry = {
        "name": "Report",
        "command": "true",
        "folder": str(tmp_path),
        "secrets": {"REPORT_TOKEN": "no-such", "OLD_REPORT_TOKEN": "no-such"},
    }
    mistake = '"no-such" is not set up here; add it on the settings page first'
    asked = post(client_for(home), "/api/preview", save(entry)).get_json()
    assert asked == {"refusal": mistake, "mistakes": [mistake], "lines": []}


def _warehouse(home, tmp_path):
    """The connection `warehouse` is set up here."""
    with closing(db.connect(home)) as conn:
        store.put_connection(
            conn, Connection("warehouse", "sqlite", database=str(tmp_path / "w.db"))
        )


def _make_it_run_sql(home, tmp_path, how: str) -> Job:
    """The job report runs SQL, as a jobs file would have it: an export, or a wait for a query.
    Gives it as stored."""
    with closing(db.connect(home)) as conn:
        state = store.load_state(conn, local(9, 30))
        report = state.jobs["report"]
        if how == "export":
            spec = SqlExport("warehouse", "select 1", str(tmp_path), "orders_{date}.csv")
            changed = replace(report, command="", folder="", sql=spec)
        else:
            changed = replace(report, waits_for=Check("", connection="warehouse", query="select 1"))
        jobs = {**state.jobs, "report": changed}
        with db.transaction(conn):
            store.save_state(conn, state, replace(state, jobs=jobs), local(9, 30))
        found = store.get_job(conn, "report")
    assert found is not None
    return found


@pytest.mark.parametrize("how", ["export", "query check"])
def test_a_job_that_runs_sql_is_saved_from_the_page_as_it_came(home, tmp_path, how):
    morning_in_the_database(home).close()
    _warehouse(home, tmp_path)
    before = _make_it_run_sql(home, tmp_path, how)
    client = client_for(home)
    opened = client.get("/api/jobs/report/entry").get_json()["entry"]
    body = save({**opened, "name": "Renamed"}, was=opened)
    assert post(client, "/api/preview", body).get_json()["refusal"] is None
    assert post(client, "/api/requests", body).get_json()["outcome"] == "done"
    with closing(db.connect(home)) as conn:
        assert store.get_job(conn, "report") == replace(
            before, name="Renamed", changed_on_page=True
        )


def test_a_new_sql_export_is_added_from_the_page(home, tmp_path):
    morning_in_the_database(home).close()
    _warehouse(home, tmp_path)
    client = client_for(home)
    sql = {
        "connection": "warehouse",
        "query": "select 1",
        "folder": str(tmp_path),
        "file": "orders_{date}.csv",
    }
    body = save({"name": "Orders export", "sql": sql}, key="orders-export", new=True)
    assert post(client, "/api/requests", body).get_json()["outcome"] == "done"
    with closing(db.connect(home)) as conn:
        found = store.get_job(conn, "orders-export")
    assert found is not None
    assert found.sql == SqlExport("warehouse", "select 1", str(tmp_path), "orders_{date}.csv")
    assert found.command == ""


def test_a_connection_not_set_up_here_is_refused(home, tmp_path):
    morning_in_the_database(home).close()
    client = client_for(home)
    sql = {"connection": "gone", "query": "select 1", "folder": str(tmp_path), "file": "o.csv"}
    entry = {
        "name": "Orders export",
        "sql": sql,
        "waits_for": {"connection": "gone", "query": "select 1"},
    }
    body = save(entry, key="orders-export", new=True)
    mistake = 'the database connection "gone" is not set up here; add it on the settings page first'
    asked = post(client, "/api/preview", body).get_json()
    assert asked == {"refusal": mistake, "mistakes": [mistake], "lines": []}
    assert post(client, "/api/requests", body).get_json() == {
        "outcome": "refused",
        "lines": [f"Not done: {mistake}."],
    }
    with closing(db.connect(home)) as conn:
        assert store.get_job(conn, "orders-export") is None
        assert conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 0


def test_unknown_connections_names_each_once_in_order():
    entry = {"sql": {"connection": "zeta"}, "waits_for": {"connection": "alpha"}}
    assert forms.unknown_connections(entry, {"warehouse"}) == [
        forms.CONNECTION_UNKNOWN.format(name="alpha"),
        forms.CONNECTION_UNKNOWN.format(name="zeta"),
    ]
    same = {"sql": {"connection": "zeta"}, "waits_for": {"connection": "zeta"}}
    assert len(forms.unknown_connections(same, set())) == 1
    assert (
        forms.unknown_connections({"sql": "x", "waits_for": {"connection": "Ware_House"}}, set())
        == []
    )


def test_the_folder_warning_looks_at_an_exports_folder(tmp_path):
    missing = str(tmp_path / "missing")
    assert forms.folder_warning({"sql": {"folder": missing}}) == forms.FOLDER_MISSING.format(
        folder=missing
    )
    assert forms.folder_warning({"sql": {"folder": str(tmp_path)}}) is None


def test_the_form_documents_offer_the_connections(home, tmp_path):
    morning_in_the_database(home).close()
    _warehouse(home, tmp_path)
    client = client_for(home)
    assert client.get("/api/new-job").get_json()["connections"] == ["warehouse"]
    assert client.get("/api/jobs/report/entry").get_json()["connections"] == ["warehouse"]


def test_the_file_name_for_today(home):
    client = client_for(home)
    found = client.get("/api/file-name", query_string={"pattern": "orders_{date}.csv"})
    assert found.get_json() == {
        "name": sql_files.file_name("orders_{date}.csv", START.astimezone(LA)),
        "problem": None,
    }
    bad = client.get("/api/file-name", query_string={"pattern": "orders_{time}.csv"})
    assert bad.get_json() == {
        "name": None,
        "problem": "the file name may hold only {date} or {date:FORMAT}",
    }


@pytest.mark.parametrize("typed", ["Report_Token", ""])
def test_a_secret_name_that_cannot_be_one_is_refused_in_the_rules_words(
    home, tmp_path, fake_keyring, typed
):
    """A name no stored secret can have is not sent to the settings page, which would refuse it
    too: the rules say what a name must be."""
    conn = morning_in_the_database(home)
    stored_secrets.change(conn, stored_secrets.Act("set", "report-token", "tok-123", None, None))
    conn.close()
    entry = {
        "name": "Report",
        "command": "true",
        "folder": str(tmp_path),
        "secrets": {"REPORT_TOKEN": typed},
    }
    mistake = 'report: secrets "REPORT_TOKEN" must name a stored secret, like report-token'
    asked = post(client_for(home), "/api/preview", save(entry)).get_json()
    assert asked["refusal"] == mistake


@pytest.mark.parametrize("path", ["/api/preview", "/api/requests"])
def test_a_new_time_from_now_on_keeps_a_secret_not_set_up_here(home, fake_keyring, path):
    """A drag's "From now on" saves the job with only its time changed: a secret the job names
    that is not set up here (its jobs file came from another PC) does not stop it (ruling R6)."""
    w = World(job("b", start=at("10:00"), secrets={"REPORT_TOKEN": "report-token"}), start=local(7))
    w.to(local(8, 10))
    conn = saved(home, w, {"b": 600})
    client = client_for(home, FakeClock(local(8, 10)))
    body = {"kind": "retime", "job": "b", "args": {"from": "10:00", "to": "11:15"}}
    answer = post(client, path, body).get_json()
    if path == "/api/preview":
        assert answer["refusal"] is None and answer["mistakes"] == []
    else:
        assert answer == {"outcome": "done", "lines": ["B is saved."]}
        found = store.load_state(conn, local(8, 10)).jobs["b"]
        assert found.start == at("11:15")
        assert dict(found.secrets) == {"REPORT_TOKEN": "report-token"}
    conn.close()


def test_the_form_document_lists_the_stored_secrets(home, fake_keyring):
    conn = morning_in_the_database(home)
    for name in ("report-token", "another-token"):
        stored_secrets.change(conn, stored_secrets.Act("set", name, "tok-123", None, None))
    client = client_for(home)
    assert client.get("/api/jobs/publish/entry").get_json()["secrets"] == [
        "another-token",
        "report-token",
    ]
    assert client.get("/api/new-job").get_json()["secrets"] == ["another-token", "report-token"]


def test_the_entry_route(home):
    conn = morning_in_the_database(home)
    store.replace_shared(conn, {"bi-token": "BI token", "spare": None})
    client = client_for(home)
    found = client.get("/api/jobs/publish/entry")
    assert found.status_code == 200
    assert found.get_json() == {
        "key": "publish",
        "entry": {
            "name": "Publish",
            "command": "true",
            "folder": ".",
            "start": {"at": ["09:00"]},
            "shares": ["bi-token"],
            "usual_length": "2m",
        },
        "names": {key: name for key, name in NAMES.items() if key != "publish"},
        "shared": ["bi-token", "spare"],
        "secrets": [],
        "connections": [],
    }
    missing = client.get("/api/jobs/nothing/entry")
    assert missing.status_code == 404
    assert missing.get_json() == {"error": "There is no such job."}


def test_a_new_jobs_entry_is_empty_and_its_key_is_made_from_its_name(home):
    conn = morning_in_the_database(home)
    store.replace_shared(conn, {"bi-token": None})
    client = client_for(home)
    assert client.get("/api/new-job").get_json() == {
        "key": "",
        "entry": {},
        "names": NAMES,
        "shared": ["bi-token"],
        "secrets": [],
        "connections": [],
    }
    named = client.get("/api/new-job", query_string={"name": "Weekly extract"})
    assert named.get_json()["key"] == "weekly-extract"
    taken = client.get("/api/new-job", query_string={"name": "Build"})
    assert taken.get_json()["key"] == "build-2"
    assert client.get("/api/new-job?name=New").get_json()["key"] == "new"


def test_a_key_made_from_a_name_is_never_a_removed_jobs(home):
    """A removed job's runs stay under its key: a new job given it would take them over. A key
    typed by hand may still bring a removed job's key back, on purpose."""
    morning_in_the_database(home).close()
    client = client_for(home)
    for key in ("load", "download"):  # Load starts after Download
        removed = post(client, "/api/requests", {"kind": "remove_job", "job": key, "args": {}})
        assert removed.get_json()["outcome"] == "done"
    assert client.get("/api/new-job?name=Download").get_json()["key"] == "download-2"
    entry = {"name": "Download", "command": "true", "folder": "."}
    typed = post(client, "/api/requests", save(entry, key="download", new=True))
    assert typed.get_json()["outcome"] == "done"


def test_a_job_keyed_new_is_changed_like_any_other(home):
    """A new job's empty entry is at a path no job's key can take, so a job whose key is "new"
    gets its own entry and its own form."""
    conn = morning_in_the_database(home)
    client = client_for(home)
    entry = {"name": "New", "command": "python new.py", "folder": "."}
    body = {"kind": "save_job", "job": "new", "args": {"job": entry, "new": True}}
    assert post(client, "/api/requests", body).get_json()["outcome"] == "done"
    found = client.get("/api/jobs/new/entry")
    assert found.status_code == 200
    assert found.get_json() == {
        "key": "new",
        "entry": entry,
        "names": NAMES,
        "shared": [],
        "secrets": [],
        "connections": [],
    }
    form = client.get("/jobs/new/edit").get_data(as_text=True)
    assert 'data-key="new"' in form and 'data-new="false"' in form
    assert 'data-new="true"' in client.get("/jobs/new").get_data(as_text=True)
    assert client.get("/api/new-job?name=New").get_json()["key"] == "new-2"
    assert conn.execute("SELECT COUNT(*) FROM jobs WHERE key = 'new'").fetchone()[0] == 1


def test_the_form_pages(home):
    morning_in_the_database(home)
    client = client_for(home)
    added = client.get("/jobs/new")
    assert added.status_code == 200
    body = added.get_data(as_text=True)
    assert '<script type="module" src="/static/form.js"></script>' in body
    assert 'data-new="true"' in body
    changed = client.get("/jobs/build/edit")
    assert changed.status_code == 200
    body = changed.get_data(as_text=True)
    assert 'data-key="build"' in body and 'data-new="false"' in body
    assert "Remove this job" in body
    assert client.get("/jobs/nothing/edit").status_code == 404


def test_the_two_day_pickers_are_told_apart(home):
    """A screen reader names each group: the days of "at these times" and those of "every"."""
    morning_in_the_database(home).close()
    form = client_for(home).get("/jobs/new").get_data(as_text=True)
    labels = re.findall(r'role="group" aria-label="(On these days[^"]*)"', form)
    assert labels == ["On these days, at these times", "On these days, every"]


def test_removing_a_job_from_the_page(home):
    morning_in_the_database(home)
    client = client_for(home)
    body = {"kind": "remove_job", "job": "report", "args": {}}
    asked = post(client, "/api/preview", body).get_json()
    assert asked["refusal"] is None
    assert asked["lines"][0] == "Report will be removed. Its past runs are kept."
    assert "warning" not in asked  # only a saved job has a folder to look at
    assert post(client, "/api/requests", body).get_json() == {
        "outcome": "done",
        "lines": ["Report is removed."],
    }
    # A removed job cannot be changed on the page, and its pane offers no change.
    assert client.get("/jobs/report/edit").status_code == 404
    assert client.get("/api/jobs/report/entry").status_code == 404
    doc = client.get("/api/jobs/report").get_json()
    assert doc["rules"] and all("edit" not in line for line in doc["rules"])


def test_a_job_another_starts_after_cannot_be_removed(home):
    morning_in_the_database(home)
    client = client_for(home)
    body = {"kind": "remove_job", "job": "download", "args": {}}
    assert post(client, "/api/preview", body).get_json() == {
        "refusal": "Load starts after it; change or remove it first",
        "mistakes": ["Load starts after it; change or remove it first"],  # one sentence, one line
        "lines": [],
    }


# ---------------------------------------------------------------- a refusal's mistakes, one a line


def test_a_refusal_comes_with_each_of_its_mistakes(home):
    """The page shows a refusal one mistake a line, and the dashboard gives the lines: the jobs
    file's own sentences hold "; ", so the refusal's text cannot be split into them."""
    morning_in_the_database(home)
    client = client_for(home)
    entry = {"name": "Report", "command": "true", "folder": ".", "start": {"at": ["25:00"]}}
    asked = post(client, "/api/preview", save(entry)).get_json()
    assert asked["mistakes"] == ['report: "25:00" is not a time; use HH:MM from 00:00 to 23:59']
    fine = post(client, "/api/preview", save({**entry, "start": {"at": ["11:00"]}})).get_json()
    assert fine["refusal"] is None and fine["mistakes"] == []


def test_a_value_typed_with_a_semicolon_stays_in_one_mistake(home):
    morning_in_the_database(home)
    entry = {"name": "Report", "command": "true", "folder": ".", "start": {"at": ["9; 10"]}}
    asked = post(client_for(home), "/api/preview", save(entry)).get_json()
    assert asked["mistakes"] == ['report: "9; 10" is not a time; use HH:MM from 00:00 to 23:59']


def test_two_mistakes_are_two_lines(home):
    morning_in_the_database(home)
    entry = {
        "name": "Report",
        "command": "true",
        "folder": ".",
        "start": {"at": ["25:00"]},
        "too_long": "2x",
    }
    asked = post(client_for(home), "/api/preview", save(entry)).get_json()
    assert asked["mistakes"] == [
        'report: "25:00" is not a time; use HH:MM from 00:00 to 23:59',
        "report: too_long: '2x' is not a duration; write it like 90s, 5m, 2h or 1d",
    ]


def test_a_name_and_a_command_with_a_semicolon(home):
    """Both are saved as typed; a mistake that quotes such a name is still one line."""
    conn = morning_in_the_database(home)
    client = client_for(home)
    entry = {"name": "Nightly; full", "command": "echo one; echo two", "folder": "."}
    assert post(client, "/api/requests", save(entry, key="nightly", new=True)).get_json() == {
        "outcome": "done",
        "lines": ["Nightly; full is saved."],
    }
    nightly = store.get_job(conn, "nightly")
    assert nightly is not None
    assert (nightly.name, nightly.command) == ("Nightly; full", "echo one; echo two")
    again = post(client, "/api/preview", save(entry, key="nightly-2", new=True)).get_json()
    assert again["mistakes"] == ['"Nightly; full" is the name of two jobs: nightly, nightly-2']


# ---------------------------------------------------------------- the page's links and fields


def test_each_rule_line_links_to_its_part_of_the_form(home):
    conn = morning_in_the_database(home)
    doc = pane.document(conn, "download", local(9, 30), LA, live=True)
    assert doc is not None
    form = client_for(home).get("/jobs/download/edit").get_data(as_text=True)
    edits = {line["label"]: line["edit"] for line in doc["rules"]}
    assert edits["When"] == "/jobs/download/edit#when"
    assert edits["Not yet"] == "/jobs/download/edit#not-yet"
    for label, link in edits.items():
        path, part = link.split("#")
        assert path == "/jobs/download/edit", label
        assert f'id="{part}"' in form, label


def test_the_form_page_has_no_inline_script_or_style(home):
    morning_in_the_database(home)
    for path in ("/jobs/new", "/jobs/build/edit"):
        body = client_for(home).get(path).get_data(as_text=True)
        assert [tag for tag in re.findall(r"<script\b[^>]*>", body) if "src=" not in tag] == []
        assert "<style" not in body and 'style="' not in body and "onclick=" not in body


def test_the_form_starts_at_each_settings_default(home):
    """The fields hold the jobs file's defaults, so the script leaves out a setting left at its
    default."""
    morning_in_the_database(home)
    body = client_for(home).get("/jobs/new").get_data(as_text=True)
    assert re.search(r'id="f-if-missed"[^>]*value="4h"', body)
    assert re.search(r'id="f-late-start"[^>]*value="1h"', body)
    assert re.search(r'id="f-check-every"[^>]*value="5m"', body)
    assert re.search(r'id="f-check-up-to"[^>]*value="45m"', body)
    for day in jobsfile.DAY_NAMES:
        assert f'name="at-days" value="{day}" checked' in body
    for event in jobsfile.EVENT_NAMES:
        assert f'name="email" value="{event}" checked' in body


def test_the_page_kinds_take_only_their_own_args(home):
    conn = morning_in_the_database(home)
    client = client_for(home)
    for body, error in (
        (save("an entry"), "job must be an object."),
        ({**save({}), "args": {"job": {}, "new": "yes"}}, "new must be true or false."),
        (
            {**save({}), "args": {"job": {}, "new": False, "on": True}},
            'save_job takes no argument "on".',
        ),
        (
            {"kind": "remove_job", "job": "report", "args": {"new": True}},
            'remove_job takes no argument "new".',
        ),
    ):
        for path in ("/api/preview", "/api/requests"):
            answer = post(client, path, body)
            assert (answer.status_code, answer.get_json()) == (400, {"error": error}), body
    assert conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 0


def test_a_job_with_no_key_is_refused_plainly(home):
    morning_in_the_database(home)
    entry = {"name": "Extract", "command": "true", "folder": "."}
    asked = post(client_for(home), "/api/preview", save(entry, key="", new=True)).get_json()
    assert asked["refusal"] == "the job needs a key"


def test_the_home_page_offers_to_add_a_job(home):
    body = client_for(home).get("/").get_data(as_text=True)
    assert re.search(r'<a [^>]*href="/jobs/new"[^>]*>\+ Add job</a>', body)


# ---------------------------------------------------------------- a drag (Task 20)


def test_from_now_on_replaces_only_the_time_that_was_dragged():
    twice = job("a", start=at("09:00", "15:00", days="mon tue"))
    w = World(twice, start=local(7))
    asked = forms.retime_request(w.state, "a", local(9), local(10, 15), local(8), LA)
    assert (asked.kind, asked.job_key, asked.args["new"]) == ("save_job", "a", False)
    assert asked.args["job"]["start"] == {"at": ["10:15", "15:00"], "days": ["mon", "tue"]}


def test_a_drag_becomes_a_move_in_local_clock_times():
    asked = forms.move_request(job("a", start=at("09:00")), local(9), local(10, 15), local(8), LA)
    assert asked == Request("move", "a", {"from": "09:00", "to": "10:15"})


def test_a_drag_to_a_moment_with_seconds_is_a_drag_to_its_minute():
    """The page sends whole minutes; a moment with seconds is taken as its minute, not refused as
    the second of a repeated hour (in UTC no hour comes twice)."""
    day = date(2026, 12, 12)
    eight, nine = (datetime.combine(day, time(h), tzinfo=UTC) for h in (8, 9))
    a = job("a", start=at("08:00"))
    asked = forms.move_request(a, eight, nine + timedelta(seconds=30), eight, UTC)
    assert asked == Request("move", "a", {"from": "08:00", "to": "09:00"})
    w = World(a, start=eight - timedelta(hours=1), tz=UTC)
    with_seconds = nine + timedelta(seconds=30, microseconds=5)
    retimed = forms.retime_request(w.state, "a", eight, with_seconds, eight, UTC)
    assert retimed.args["job"]["start"] == {"at": ["09:00"]}


def test_a_clock_time_of_the_move_dialog_is_todays_moment():
    assert forms.today_at("10:15", local(8), LA) == local(10, 15)
    for text in ("25:00", "10:3", "noon", ""):
        with pytest.raises(forms.Refused) as refused:
            forms.today_at(text, local(8), LA)
        assert str(refused.value) == f'"{text}" is not a time; use HH:MM'


def test_from_now_on_keeps_the_times_in_their_order_and_leaves_on_or_off_alone():
    """The time is replaced where it is, and the entry says nothing of on or off: a job that is
    off stays off once saved. Its `was` is the entry it was made from."""
    w = World(job("a", start=at("09:00", "15:00"), on=False), start=local(7))
    asked = forms.retime_request(w.state, "a", local(9), local(16), local(8), LA)
    assert asked.args["job"]["start"] == {"at": ["16:00", "15:00"]}
    assert "on" not in asked.args["job"]
    assert asked.args["job"] == {
        **forms.entry_of(w.state.jobs["a"]),
        "start": {"at": ["16:00", "15:00"]},
    }
    assert asked.args["was"] == forms.entry_of(w.state.jobs["a"])


def test_from_now_on_is_refused_when_the_job_changed_meanwhile():
    """The request is made from the job as it was when the drag was sent; by the time the rules
    apply it, its folder was changed (another tab, a jobs file): it is refused in the form's
    words, and the change stays."""
    w = World(job("a", start=at("09:00")), start=local(7))
    w.to(local(8))
    asked = forms.retime_request(w.state, "a", local(9), local(10), local(8), LA)
    w.state = replace(w.state, jobs={"a": replace(w.state.jobs["a"], folder="elsewhere")})
    refused = w.request(asked.kind, asked.job_key, **asked.args)
    assert refused == "A was changed since this form was opened. Open it again to see the change"
    assert w.state.jobs["a"].folder == "elsewhere" and w.state.jobs["a"].start == at("09:00")


def test_from_now_on_from_a_slot_in_the_spring_forward_gap_replaces_its_own_time():
    """On a made-up spring-forward day in LA 02:30 does not exist, so its run is at 3:00. Dragged
    from that slot, it is 02:30 that is replaced."""
    spring = date(2027, 3, 14)
    w = World(job("a", start=at("02:30", "15:00")), start=local(0, day=spring))
    asked = forms.retime_request(
        w.state, "a", local(3, day=spring), local(4, day=spring), local(1, day=spring), LA
    )
    assert asked.args["job"]["start"] == {"at": ["04:00", "15:00"]}


def test_from_now_on_from_a_slot_two_times_share_replaces_the_one_its_clock_shows():
    """02:30 and 03:00 both run at 3:00 on the spring-forward day: the run dragged from there is
    03:00's, and 02:30 is kept."""
    spring = date(2027, 3, 14)
    w = World(job("a", start=at("02:30", "03:00")), start=local(0, day=spring))
    asked = forms.retime_request(
        w.state, "a", local(3, day=spring), local(4, day=spring), local(1, day=spring), LA
    )
    assert asked.args["job"]["start"] == {"at": ["02:30", "04:00"]}


@pytest.mark.parametrize(
    "key, from_at, to_at, refusal",
    [
        ("d", local(12), local(13), "it repeats, so it has no set time to change"),
        ("b", local(9), local(10), "it starts after another job, so it has no time of its own"),
        ("a", local(9, 30), local(10), "it has no run at that time"),
        ("a", local(9), local(7), "that time has already passed"),
        ("a", local(9), local(15), "it already has a run at that time"),
        ("nope", local(9), local(10), 'there is no job called "nope"'),
        ("h", local(9), local(10), "it only runs by hand"),
    ],
)
def test_retime_refusals(key, from_at, to_at, refusal):
    w = World(
        job("a", start=at("09:00", "15:00")),
        job("b", start=after("a")),
        job("d", start=every("6h")),
        job("h"),
        start=local(7),
    )
    with pytest.raises(forms.Refused) as refused:
        forms.retime_request(w.state, key, from_at, to_at, local(8), LA)
    assert str(refused.value) == refusal


@pytest.mark.parametrize(
    "from_at, to_at",
    [
        (local(9, day=WED), local(10, day=WED)),
        (local(9), local(10, day=WED)),
        (local(23, 55) - timedelta(days=1), local(9)),
    ],
)
def test_a_move_is_only_within_today(from_at, to_at):
    """`move` takes clock times for today: a moment of another day would move the wrong run."""
    with pytest.raises(forms.Refused) as refused:
        forms.move_request(job("a", start=at("09:00")), from_at, to_at, local(8), LA)
    assert str(refused.value) == "it can only be moved within today"


def test_a_drag_from_a_slot_in_the_spring_forward_gap_moves_that_run():
    """On a made-up spring-forward day in LA 02:30 does not exist, so its run is at 3:00. Dragged
    from there to 4:00 for today, it is sent as a move from 03:00, which `move` takes as that
    run."""
    spring = date(2027, 3, 14)
    a = job("a", start=at("02:30"))
    asked = forms.move_request(
        a, local(3, day=spring), local(4, day=spring), local(1, day=spring), LA
    )
    assert asked == Request("move", "a", {"from": "03:00", "to": "04:00"})
    w = World(a, start=local(0, day=spring))
    w.to(local(1, day=spring))
    assert w.request(asked.kind, asked.job_key, **asked.args) is None
    moved = [(c.kind, c.slot, c.new_due_at) for c in w.state.changes]
    assert moved == [("move", local(3, day=spring), local(4, day=spring))]


FALL = date(2026, 11, 1)  # the clocks go back at 2:00 PDT: 1:00 to 1:59 comes twice


def test_a_drag_into_the_second_of_a_repeated_hour_is_refused():
    """1:15 AM PST (09:15Z) is the second 1:15; `move` reads "01:15" as the first (08:15Z), an
    hour earlier than where it was dropped."""
    a = job("a", start=at("01:00"))
    now = local(0, 50, day=FALL)
    second = datetime(2026, 11, 1, 9, 15, tzinfo=UTC)
    with pytest.raises(forms.Refused) as refused:
        forms.move_request(a, local(1, day=FALL), second, now, LA)
    assert str(refused.value) == "that time comes twice today, and a drag can only choose the first"
    first = datetime(2026, 11, 1, 8, 15, tzinfo=UTC)
    asked = forms.move_request(a, local(1, day=FALL), first, now, LA)
    assert asked == Request("move", "a", {"from": "01:00", "to": "01:15"})
