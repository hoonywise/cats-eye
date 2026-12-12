"""The job form: a job as the entry a jobs file holds, the routes that give it, and saving or
removing a job from the page."""

import re
from dataclasses import replace

from cats_eye import jobsfile, store
from cats_eye.dashboard import forms, pane
from tests.builders import LA, local
from tests.cli_helpers import morning_in_the_database
from tests.dash_helpers import client_for, post
from tests.test_jobsfile import EXAMPLE

NAMES = {
    "build": "Build",
    "download": "Download",
    "load": "Load",
    "publish": "Publish",
    "refresh": "Refresh",
    "report": "Report",
}


def save(entry, *, key="report", new=False):
    return {"kind": "save_job", "job": key, "args": {"job": entry, "new": new}}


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
    }
    missing = client.get("/api/jobs/nothing/entry")
    assert missing.status_code == 404
    assert missing.get_json() == {"error": "There is no such job."}


def test_a_new_jobs_entry_is_empty_and_its_key_is_made_from_its_name(home):
    conn = morning_in_the_database(home)
    store.replace_shared(conn, {"bi-token": None})
    client = client_for(home)
    assert client.get("/api/jobs/new/entry").get_json() == {
        "key": "",
        "entry": {},
        "names": NAMES,
        "shared": ["bi-token"],
    }
    named = client.get("/api/jobs/new/entry", query_string={"name": "Weekly extract"})
    assert named.get_json()["key"] == "weekly-extract"
    taken = client.get("/api/jobs/new/entry", query_string={"name": "Build"})
    assert taken.get_json()["key"] == "build-2"
    # "new" names this route, so a key made from a name is never "new".
    assert client.get("/api/jobs/new/entry?name=New").get_json()["key"] == "new-2"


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
        "lines": [],
    }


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
