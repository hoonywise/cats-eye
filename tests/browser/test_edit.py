"""The job form in a real browser: add a job, change one from its pane, a mistake shown on the
form, and removing a job."""

import re
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from cats_eye import db, jobsfile, store
from tests.builders import local

expect: Any = pytest.importorskip("playwright.sync_api").expect

if TYPE_CHECKING:
    from playwright.sync_api import Locator, Page


def requests_made(home: Path) -> int:
    with closing(db.connect(home)) as conn:
        return conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0]


def rule_line(page: "Page", label: str) -> "Locator":
    """The pane's rule line with this label."""
    labelled = page.locator(".ce-rule-label", has_text=re.compile(f"^{re.escape(label)}$"))
    return page.locator("#pane-rules .ce-rule").filter(has=labelled)


def saved_from_the_dialog(page: "Page", first_line: str, outcome: str) -> None:
    """The dialog opened by the form says `first_line` first; "Do it", then the outcome; Close."""
    dialog = page.locator("dialog[open]")
    expect(dialog.locator("#ask-lines li").first).to_have_text(first_line)
    dialog.get_by_role("button", name="Do it").click()
    expect(dialog.locator(".ce-outcome li")).to_have_text([outcome])
    dialog.get_by_role("button", name="Close").click()


def test_adding_a_job(served, page):
    url, _, home = served
    page.goto(url)
    page.get_by_role("link", name="+ Add job").click()
    expect(page).to_have_url(re.compile(r"/jobs/new$"))
    page.fill("#f-name", "Weekly extract")
    expect(page.locator("#f-key")).to_have_value("weekly-extract")
    page.fill("#f-command", "python extract.py")
    page.fill("#f-folder", str(home))
    page.check("input[name=start][value=at]")
    page.fill("#f-at", "11:00")
    page.get_by_role("button", name="Save").click()
    expect(page.locator("dialog[open] #ask-warning")).to_be_hidden()
    saved_from_the_dialog(page, "Weekly extract will be saved.", "Weekly extract is saved.")
    expect(page).to_have_url(re.compile(r"/#job=weekly-extract$"))
    row = page.locator(".ce-row[data-job=weekly-extract]")
    expect(row.locator(".ce-plan")).to_have_count(1)
    expect(row.locator(".ce-name small")).to_have_text("at 11:00 AM")
    expect(page.locator("#pane-name")).to_have_text("Weekly extract")
    with closing(db.connect(home)) as conn:
        job = store.get_job(conn, "weekly-extract")
    assert job is not None and (job.command, job.folder) == ("python extract.py", str(home))


def test_the_key_typed_over_is_kept(served, page):
    url, _, _ = served
    page.goto(f"{url}/jobs/new")
    page.fill("#f-name", "Weekly")
    expect(page.locator("#f-key")).to_have_value("weekly")
    page.fill("#f-key", "extract")
    page.fill("#f-name", "Weekly extract")
    page.fill("#f-command", "true")
    page.fill("#f-folder", ".")
    page.get_by_role("button", name="Save").click()
    saved_from_the_dialog(page, "Weekly extract will be saved.", "Weekly extract is saved.")
    expect(page).to_have_url(re.compile(r"/#job=extract$"))
    expect(page.locator("#pane-name")).to_have_text("Weekly extract")


def test_a_job_called_new_can_be_added_and_changed(served, page):
    """Its key is "new", and its form is filled with its own entry, not a new job's."""
    url, _, _ = served
    page.goto(f"{url}/jobs/new")
    page.fill("#f-name", "New")
    expect(page.locator("#f-key")).to_have_value("new")
    page.fill("#f-command", "python new.py")
    page.fill("#f-folder", ".")
    page.get_by_role("button", name="Save").click()
    saved_from_the_dialog(page, "New will be saved.", "New is saved.")
    expect(page).to_have_url(re.compile(r"/#job=new$"))
    page.goto(f"{url}/jobs/new/edit")
    expect(page.locator("#f-command")).to_have_value("python new.py")
    expect(page.locator("#f-key")).not_to_be_editable()
    expect(page.get_by_role("button", name="Remove this job")).to_have_count(1)


def test_a_folder_that_does_not_exist_is_said_in_the_dialog(served, page, tmp_path):
    url, _, _ = served
    page.goto(f"{url}/jobs/new")
    nowhere = str(tmp_path / "nowhere")
    page.fill("#f-name", "Extract")
    page.fill("#f-command", "true")
    page.fill("#f-folder", nowhere)
    page.get_by_role("button", name="Save").click()
    dialog = page.locator("dialog[open]")
    expect(dialog.locator("#ask-lines li").first).to_have_text("Extract will be saved.")
    expect(dialog.locator("#ask-warning")).to_have_text(
        f"The folder does not exist on this PC: {nowhere}"
    )
    dialog.get_by_role("button", name="Cancel").click()
    expect(page.locator("dialog[open]")).to_have_count(0)
    expect(page).to_have_url(re.compile(r"/jobs/new$"))


def test_changing_a_jobs_time(served, page):
    url, _, home = served
    page.goto(f"{url}/#job=report")
    expect(page.locator("#pane-name")).to_have_text("Report")
    row = page.locator(".ce-row[data-job=report]")
    expect(row.locator(".ce-name small")).to_have_text("after Publish")
    rule_line(page, "When").get_by_role("link", name="Change").click()
    expect(page).to_have_url(re.compile(r"/jobs/report/edit#when$"))
    # Its settings are filled in.
    expect(page.locator("#f-name")).to_have_value("Report")
    expect(page.locator("#f-key")).to_have_value("report")
    expect(page.locator("#f-key")).not_to_be_editable()
    expect(page.locator("#f-command")).to_have_value("true")
    expect(page.locator("#f-folder")).to_have_value(".")
    expect(page.locator("input[name=start][value=after]")).to_be_checked()
    expect(page.locator("#f-after")).to_have_value("publish")
    page.check("input[name=start][value=at]")
    page.fill("#f-at", "11:00")
    page.get_by_role("button", name="Save").click()
    saved_from_the_dialog(page, "Report will be saved.", "Report is saved.")
    expect(page).to_have_url(re.compile(r"/#job=report$"))
    expect(row.locator(".ce-name small")).to_have_text("at 11:00 AM")
    expect(rule_line(page, "When").locator(".ce-rule-text")).to_have_text("at 11:00 AM")


def test_every_setting_comes_back_as_it_was(served, page):
    """A job with a setting in each part: the form is filled from its entry, and saving it
    unchanged gives the same job."""
    url, _, home = served
    entry = {
        "name": "Publish",
        "command": "python publish.py",
        "folder": ".",
        "env": {"MODE": "full", "LEVEL": "2"},
        "start": {"every": "90m", "from": "06:15", "days": ["mon", "fri"], "until_success": True},
        "shares": ["mail", "bi-token"],
        "waits_for": {"command": "python ready.py", "every": "10m", "up_to": "1h", "then": "skip"},
        "not_yet": [75, 76],
        "if_fails": {"tries": 2, "wait": "90s"},
        "too_long": "2h",
        "if_missed": "30m",
        "late_start": "15m",
        "usual_length": "20m",
        "if_interrupted": "run_again",
        "email": ["failed", "check"],
    }
    with closing(db.connect(home)) as conn:
        store.replace_shared(conn, {"bi-token": None, "mail": None, "spare": None})
        state = store.load_state(conn, local(9, 30))
        was = state.jobs["publish"]
        publish = replace(jobsfile.job_from_dict("publish", entry), on_since=was.on_since)
        with db.transaction(conn):
            store.save_state(
                conn, state, replace(state, jobs={**state.jobs, "publish": publish}), local(9, 30)
            )
        before = store.get_job(conn, "publish")
    page.goto(f"{url}/jobs/publish/edit")
    expect(page.locator("#f-command")).to_have_value("python publish.py")
    expect(page.locator("input[name=start][value=every]")).to_be_checked()
    expect(page.locator("#f-every")).to_have_value("90m")
    expect(page.locator("#f-from")).to_have_value("06:15")
    expect(page.locator("input[name=check][value=command]")).to_be_checked()
    expect(page.locator("input[name=shares][value=spare]")).not_to_be_checked()
    assert sorted(page.locator("#f-env").input_value().splitlines()) == ["LEVEL=2", "MODE=full"]
    page.get_by_role("button", name="Save").click()
    saved_from_the_dialog(page, "Publish will be saved.", "Publish is saved.")
    with closing(db.connect(home)) as conn:
        after = store.get_job(conn, "publish")
    assert before is not None and after is not None
    assert after.changed_on_page and replace(after, changed_on_page=False) == before


def test_a_mistake_is_shown_on_the_form(served, page):
    url, _, home = served
    page.goto(f"{url}/jobs/report/edit")
    expect(page.locator("#f-command")).to_have_value("true")
    page.fill("#f-command", "")
    page.get_by_role("button", name="Save").click()
    expect(page.locator("#form-mistakes li")).to_have_text(["report: command cannot be empty"])
    expect(page.locator("#form-refusal")).to_be_visible()
    expect(page.locator("dialog[open]")).to_have_count(0)
    assert requests_made(home) == 0
    # Each mistake on a line of its own.
    page.fill("#f-folder", "")
    page.get_by_role("button", name="Save").click()
    expect(page.locator("#form-mistakes li")).to_have_text(
        ["report: command cannot be empty", "report: folder cannot be empty"]
    )
    assert requests_made(home) == 0


def test_a_mistake_that_holds_a_semicolon_is_one_line(served, page):
    """The jobs file's sentence for a time names what was typed and holds "; " itself; each
    mistake still has a line of its own."""
    url, _, home = served
    page.goto(f"{url}/jobs/report/edit")
    expect(page.locator("#f-name")).to_have_value("Report")
    page.check("input[name=start][value=at]")
    page.fill("#f-at", "9;10, 25:00")
    page.fill("#f-too-long", "2x")
    page.get_by_role("button", name="Save").click()
    expect(page.locator("#form-mistakes li")).to_have_text(
        [
            'report: "9;10" is not a time; use HH:MM from 00:00 to 23:59',
            'report: "25:00" is not a time; use HH:MM from 00:00 to 23:59',
            "report: too_long: '2x' is not a duration; write it like 90s, 5m, 2h or 1d",
        ]
    )
    expect(page.locator("dialog[open]")).to_have_count(0)
    assert requests_made(home) == 0


def test_removing_a_job(served, page):
    url, _, home = served
    page.goto(f"{url}/jobs/report/edit")
    expect(page.locator("#f-name")).to_have_value("Report")
    page.get_by_role("button", name="Remove this job").click()
    saved_from_the_dialog(
        page, "Report will be removed. Its past runs are kept.", "Report is removed."
    )
    expect(page).to_have_url(re.compile(r"/$"))
    expect(page.locator("#jobs tr[data-job=build]")).to_have_count(1)
    expect(page.locator("#jobs tr[data-job=report]")).to_have_count(0)
    assert requests_made(home) == 1


def test_a_job_another_starts_after_cannot_be_removed(served, page):
    url, _, home = served
    page.goto(f"{url}/jobs/download/edit")
    expect(page.locator("#f-name")).to_have_value("Download")
    page.get_by_role("button", name="Remove this job").click()
    expect(page.locator("#form-mistakes li")).to_have_text(
        ["Load starts after it; change or remove it first"]  # one sentence, one line
    )
    expect(page.locator("dialog[open]")).to_have_count(0)
    assert requests_made(home) == 0


def test_a_new_job_has_no_remove(served, page):
    url, _, _ = served
    page.goto(f"{url}/jobs/new")
    expect(page.locator("#f-key")).to_be_editable()
    expect(page.get_by_role("button", name="Remove this job")).to_have_count(0)
