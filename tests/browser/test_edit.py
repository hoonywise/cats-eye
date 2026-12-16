"""The job form in a real browser: add a job, change one from its pane, a mistake shown on the
form, and removing a job. And the settings page: mail, the shared things, the theme and the
checks."""

import re
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import pytest

from cats_eye import ask, db, doctor, jobsfile, mail, store, stored_secrets
from cats_eye.dashboard import forms
from cats_eye.model import Job, Request
from tests.builders import LA, after, at, local
from tests.cli_helpers import morning_in_the_database
from tests.dash_helpers import served_from
from tests.helpers import FakeSMTP

expect: Any = pytest.importorskip("playwright.sync_api").expect

if TYPE_CHECKING:
    from playwright.sync_api import Locator, Page, Route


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
    expect(dialog.locator("#ask-warning")).to_have_count(1)  # the check below looks at something
    expect(dialog.locator("#ask-warning")).to_be_hidden()  # an existing folder: no warning
    dialog.get_by_role("button", name="Do it").click()
    expect(dialog.locator(".ce-outcome li")).to_have_text([outcome])
    dialog.get_by_role("button", name="Close").click()


def stored(home: Path, key: str, entry: dict[str, Any]) -> Job:
    """The job `key` is changed to this jobs-file entry in the database (as if it had been loaded);
    gives it as stored."""
    with closing(db.connect(home)) as conn:
        state = store.load_state(conn, local(9, 30))
        was = state.jobs[key]
        job = replace(jobsfile.job_from_dict(key, entry), on_since=was.on_since)
        with db.transaction(conn):
            store.save_state(
                conn, state, replace(state, jobs={**state.jobs, key: job}), local(9, 30)
            )
        found = store.get_job(conn, key)
    assert found is not None
    return found


def saved_unchanged(page: "Page", home: Path, key: str, before: Job) -> None:
    """Save the form as it is filled; the job's settings are the same as `before`."""
    page.get_by_role("button", name="Save").click()
    saved_from_the_dialog(page, f"{before.name} will be saved.", f"{before.name} is saved.")
    with closing(db.connect(home)) as conn:
        after = store.get_job(conn, key)
    assert after is not None
    assert after.changed_on_page and replace(after, changed_on_page=False) == before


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


def test_edit_job_opens_the_whole_form(served, page):
    url, _, _ = served
    page.goto(f"{url}/#job=report")
    expect(page.locator("#pane-name")).to_have_text("Report")
    page.locator("#pane-cols").get_by_role("link", name="Edit job").click()
    expect(page).to_have_url(re.compile(r"/jobs/report/edit$"))
    expect(page.locator("#f-name")).to_have_value("Report")
    expect(page.locator("#f-command")).to_have_value("true")


def test_a_removed_job_has_no_edit_job(served, page):
    """The button is shown for a job, and goes once the job is removed (here from another tab),
    on the same page: the pane drawn again says the job can no longer be changed."""
    url, _, _ = served
    page.goto(f"{url}/#job=report")
    expect(page.locator("#pane-edit")).to_be_visible()
    other = page.context.new_page()
    other.goto(f"{url}/jobs/report/edit")
    expect(other.locator("#f-name")).to_have_value("Report")
    other.get_by_role("button", name="Remove this job").click()
    saved_from_the_dialog(
        other, "Report will be removed. Its past runs are kept.", "Report is removed."
    )
    other.close()
    expect(page.locator("#pane-edit")).to_be_hidden(timeout=10_000)  # the next ask draws it
    expect(page.locator("#pane-edit")).not_to_have_attribute("href", re.compile("."))
    expect(page.locator("#pane-name")).to_have_text("Report")
    expect(rule_line(page, "When").get_by_role("link", name="Change")).to_have_count(0)


def test_a_form_opened_before_the_job_changed_cannot_save_over_the_change(served, page):
    """The form sends the entry it was filled from: Report changed meanwhile (another tab), so
    its Save is refused as any refusal is, and nothing is saved."""
    url, clock, home = served
    page.goto(f"{url}/jobs/report/edit")
    expect(page.locator("#f-command")).to_have_value("true")
    with closing(db.connect(home)) as conn:
        entry = {**forms.entry_of(store.jobs(conn)["report"]), "command": "python report2.py"}
        elsewhere = Request("save_job", "report", {"job": entry, "new": False})
        assert ask.send(conn, home, elsewhere, clock, LA) == ("done", None)
    asked = requests_made(home)
    page.check("input[name=start][value=at]")
    page.fill("#f-at", "11:00")
    page.get_by_role("button", name="Save").click()
    expect(page.locator("#form-mistakes li")).to_have_text(
        ["Report was changed since this form was opened. Open it again to see the change"]
    )
    expect(page.locator("dialog[open]")).to_have_count(0)
    assert requests_made(home) == asked
    with closing(db.connect(home)) as conn:
        report = store.get_job(conn, "report")
    assert report is not None
    assert (report.command, report.start) == ("python report2.py", after("publish"))


def test_a_value_with_a_line_break_is_kept_when_only_the_time_changes(served, page):
    """The values box holds one NAME=value a line, so it cannot show a value with a line break
    as it is: the form sends the values as they came unless the box was changed."""
    url, _, home = served
    env = {"X": "first\nY=second", "MODE": "full"}
    entry = {"name": "Report", "command": "true", "folder": ".", "env": env}
    stored(home, "report", {**entry, "start": {"at": ["10:00"]}})
    page.goto(f"{url}/jobs/report/edit")
    expect(page.locator("#f-at")).to_have_value("10:00")
    page.fill("#f-at", "11:00")
    page.get_by_role("button", name="Save").click()
    saved_from_the_dialog(page, "Report will be saved.", "Report is saved.")
    with closing(db.connect(home)) as conn:
        report = store.get_job(conn, "report")
    assert report is not None
    assert (dict(report.env), report.start) == (env, at("11:00"))
    # A box that was changed is sent as typed.
    page.goto(f"{url}/jobs/report/edit")
    expect(page.locator("#f-at")).to_have_value("11:00")
    page.fill("#f-env", "MODE=quick")
    page.get_by_role("button", name="Save").click()
    saved_from_the_dialog(page, "Report will be saved.", "Report is saved.")
    with closing(db.connect(home)) as conn:
        report = store.get_job(conn, "report")
    assert report is not None and dict(report.env) == {"MODE": "quick"}


def test_a_jobs_secrets_are_kept_when_its_form_is_saved(served, page):
    """An untouched secrets box sends them as they came."""
    url, _, home = served
    with closing(db.connect(home)) as conn:
        for name in ("report-token", "export-key"):
            stored_secrets.change(conn, stored_secrets.Act("set", name, "tok-123", None, None))
    secrets = {"REPORT_TOKEN": "report-token", "EXPORT_KEY": "export-key"}
    entry = {"name": "Report", "command": "true", "folder": ".", "secrets": secrets}
    stored(home, "report", entry)
    page.goto(f"{url}/jobs/report/edit")
    expect(page.locator("#f-command")).to_have_value("true")
    page.fill("#f-command", "python report2.py")
    page.get_by_role("button", name="Save").click()
    saved_from_the_dialog(page, "Report will be saved.", "Report is saved.")
    with closing(db.connect(home)) as conn:
        report = store.get_job(conn, "report")
    assert report is not None
    assert (report.command, dict(report.secrets)) == ("python report2.py", secrets)


def test_the_shared_things_sentence_reads_right_when_there_are_none(home, page):
    db.connect(home).close()
    with served_from(home) as (url, _, _):
        page.goto(f"{url}/jobs/new")
        expect(page.locator("#shares p")).to_have_text(
            "It uses a shared thing, one job at a time, called", use_inner_text=True
        )
        expect(page.locator("input[name=shares]")).to_have_count(0)
        expect(page.get_by_text("and a new one called")).to_be_hidden()


def test_the_shared_things_sentence_offers_the_ones_there_are(served, page):
    url, _, home = served
    with closing(db.connect(home)) as conn:
        store.replace_shared(conn, {"bi-token": None})
    page.goto(f"{url}/jobs/new")
    expect(page.locator("#shares p")).to_have_text(
        "It uses these shared things, one job at a time: bi-token and a new one called",
        use_inner_text=True,
    )
    expect(page.locator("input[name=shares]")).to_have_count(1)
    expect(page.get_by_text("It uses a shared thing, one job at a time, called")).to_be_hidden()


def test_a_shared_thing_typed_that_is_already_ticked_is_sent_once(served, page):
    url, _, home = served
    page.goto(f"{url}/jobs/publish/edit")
    expect(page.locator("input[name=shares][value=bi-token]")).to_be_checked()
    page.fill("#f-new-share", "bi-token")
    with page.expect_request(lambda sent: urlparse(sent.url).path == "/api/preview") as asked:
        page.get_by_role("button", name="Save").click()
    assert asked.value.post_data_json["args"]["job"]["shares"] == ["bi-token"]
    saved_from_the_dialog(page, "Publish will be saved.", "Publish is saved.")
    with closing(db.connect(home)) as conn:
        publish = store.get_job(conn, "publish")
    assert publish is not None and publish.shares == ("bi-token",)


def test_every_setting_comes_back_as_it_was(served, page):
    """A job with a setting in each part: the form is filled from its entry, and saving it
    unchanged gives the same job."""
    url, _, home = served
    entry = {
        "name": "Publish",
        "command": "python publish.py",
        "folder": ".",
        "env": {"MODE": "full", "LEVEL": "2"},
        "secrets": {"REPORT_TOKEN": "report-token"},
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
        stored_secrets.change(
            conn, stored_secrets.Act("set", "report-token", "tok-123", None, None)
        )
    before = stored(home, "publish", entry)
    page.goto(f"{url}/jobs/publish/edit")
    expect(page.locator("#f-command")).to_have_value("python publish.py")
    expect(page.locator("input[name=start][value=every]")).to_be_checked()
    expect(page.locator("#f-every")).to_have_value("90m")
    expect(page.locator("#f-from")).to_have_value("06:15")
    expect(page.locator("input[name=check][value=command]")).to_be_checked()
    expect(page.locator("input[name=shares][value=spare]")).not_to_be_checked()
    assert sorted(page.locator("#f-env").input_value().splitlines()) == ["LEVEL=2", "MODE=full"]
    expect(page.locator("#f-secrets")).to_have_value("REPORT_TOKEN=report-token")
    expect(page.locator("#f-secrets-known")).to_have_text("Stored secrets here: report-token.")
    saved_unchanged(page, home, "publish", before)


def test_a_jobs_secrets_are_filled_and_saved_from_the_form(served, page):
    url, _, home = served
    with closing(db.connect(home)) as conn:
        stored_secrets.change(
            conn, stored_secrets.Act("set", "report-token", "tok-123", None, None)
        )
    page.goto(f"{url}/jobs/publish/edit")
    expect(page.locator("#f-secrets")).to_have_value("")
    page.locator("#f-secrets").fill("REPORT_TOKEN=report-token")
    page.get_by_role("button", name="Save").click()
    dialog = page.locator("dialog[open]")
    dialog.get_by_role("button", name="Do it").click()
    expect(dialog.locator(".ce-outcome li")).to_have_text(["Publish is saved."])
    with closing(db.connect(home)) as conn:
        job = store.get_job(conn, "publish")
    assert job is not None and dict(job.secrets) == {"REPORT_TOKEN": "report-token"}
    page.goto(f"{url}/jobs/publish/edit")
    expect(page.locator("#f-secrets")).to_have_value("REPORT_TOKEN=report-token")


@pytest.mark.parametrize(
    "typed",
    ["REPORT_TOKEN = report-token", 'REPORT_TOKEN = "report-token" ', "REPORT_TOKEN=report-token "],
)
def test_a_secrets_box_written_loosely_or_as_a_jobs_file_is_saved(served, page, typed):
    """Spaces around the names, and quotes around the secret's name as a jobs file writes it."""
    url, _, home = served
    with closing(db.connect(home)) as conn:
        stored_secrets.change(
            conn, stored_secrets.Act("set", "report-token", "tok-123", None, None)
        )
    page.goto(f"{url}/jobs/publish/edit")
    expect(page.locator("#f-command")).not_to_have_value("")
    page.locator("#f-secrets").fill(typed)
    page.get_by_role("button", name="Save").click()
    saved_from_the_dialog(page, "Publish will be saved.", "Publish is saved.")
    with closing(db.connect(home)) as conn:
        job = store.get_job(conn, "publish")
    assert job is not None and dict(job.secrets) == {"REPORT_TOKEN": "report-token"}


def test_a_secret_not_set_up_is_refused_on_the_form(served, page):
    url, _, home = served
    page.goto(f"{url}/jobs/publish/edit")
    expect(page.locator("#f-secrets-known")).to_have_text(
        "There are no stored secrets yet. Add them on the settings page."
    )
    page.locator("#f-secrets").fill("REPORT_TOKEN=report-token")
    page.get_by_role("button", name="Save").click()
    expect(page.locator("#form-mistakes")).to_have_text(
        '"report-token" is not set up here; add it on the settings page first'
    )
    with closing(db.connect(home)) as conn:
        job = store.get_job(conn, "publish")
    assert job is not None and not job.secrets


def test_a_job_that_waits_for_a_query_is_not_changed_by_its_form(served, page):
    """The form does not know a query check yet: its command box is left empty, not "undefined",
    and saving is refused, so the check is not turned into a command."""
    url, _, home = served
    query = {"connection": "warehouse", "query": "select 1", "every": "5m", "up_to": "1h"}
    before = stored(
        home, "report", {"name": "Report", "command": "true", "folder": ".", "waits_for": query}
    )
    page.goto(f"{url}/jobs/report/edit")
    expect(page.locator("#f-name")).to_have_value("Report")
    expect(page.locator("#f-check-command")).to_have_value("")
    page.get_by_role("button", name="Save").click()
    expect(page.locator("#form-mistakes")).to_have_text(
        "This job runs SQL; the page cannot change it yet. Change it in a jobs file."
    )
    assert requests_made(home) == 0
    with closing(db.connect(home)) as conn:
        assert store.get_job(conn, "report") == before


def test_an_at_start_on_some_days_comes_back_as_it_was(served, page):
    url, _, home = served
    before = stored(
        home,
        "publish",
        {
            "name": "Publish",
            "command": "true",
            "folder": ".",
            "start": {"at": ["08:30", "13:15"], "days": ["mon", "wed"]},
        },
    )
    page.goto(f"{url}/jobs/publish/edit")
    expect(page.locator("input[name=start][value=at]")).to_be_checked()
    expect(page.locator("#f-at")).to_have_value("08:30, 13:15")
    saved_unchanged(page, home, "publish", before)


def test_an_after_start_that_runs_either_way_comes_back_as_it_was(served, page):
    url, _, home = served
    before = stored(
        home,
        "report",
        {
            "name": "Report",
            "command": "true",
            "folder": ".",
            "start": {"after": "publish", "only_if": "either_way"},
        },
    )
    page.goto(f"{url}/jobs/report/edit")
    expect(page.locator("input[name=start][value=after]")).to_be_checked()
    expect(page.locator("input[name=only-if][value=either_way]")).to_be_checked()
    saved_unchanged(page, home, "report", before)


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


def test_a_value_the_field_would_drop_is_sent_as_typed_and_refused_in_the_files_words(served, page):
    """A tries value such as `1e` (a number field reads it as empty) and a half-typed time in
    "counted from" (a time field reads it as empty) reach the jobs file's rules as typed."""
    url, _, home = served
    page.goto(f"{url}/jobs/report/edit")
    expect(page.locator("#f-name")).to_have_value("Report")
    page.fill("#f-tries", "1e")
    page.fill("#f-retry-wait", "5m")
    page.get_by_role("button", name="Save").click()
    expect(page.locator("#form-mistakes li")).to_have_text(
        ["report: tries must be a whole number from 0 to 10"]
    )
    page.fill("#f-tries", "0")
    page.fill("#f-retry-wait", "")
    page.check("input[name=start][value=every]")
    page.fill("#f-every", "6h")
    page.fill("#f-from", "8:4")
    page.get_by_role("button", name="Save").click()
    expect(page.locator("#form-mistakes li")).to_have_text(
        ['report: "8:4" is not a time; use HH:MM from 00:00 to 23:59']
    )
    expect(page.locator("dialog[open]")).to_have_count(0)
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


# ---------------------------------------------------------------- the settings page


@dataclass
class Settings:
    """What `settings_served` gives: the dashboard's address and data folder, the stand-in mail
    server, and the results the checks gave the last time they ran."""

    url: str
    home: Path
    smtp: FakeSMTP
    checked: list[doctor.Result]


@pytest.fixture
def settings_served(home, fake_keyring, monkeypatch):
    """The morning, with mail set up and its password stored, the shared things bi-token (named
    "BI token", shared by Publish and Refresh) and spare (no name, no job), served by a real
    dashboard whose checks are doctor's with stand-ins for its commands, its platform and its
    mail server. Nothing reaches a mail server: smtplib.SMTP is the stand-in too."""
    from cats_eye.dashboard import app as app_module

    smtp = FakeSMTP()
    monkeypatch.setattr("smtplib.SMTP", smtp.factory)
    checked: list[doctor.Result] = []

    def no_command(args):
        raise AssertionError(f"doctor ran {args!r}")

    def checks(given_home, clock):
        found = doctor.checks(
            given_home, clock, tz=LA, run=no_command, platform="linux", smtp=smtp.factory
        )
        checked[:] = found
        return found

    made_by = app_module.create_app

    def create_app(*args, **kwargs):
        made = made_by(*args, **kwargs)
        made.config["CHECKS"] = checks
        return made

    monkeypatch.setattr(app_module, "create_app", create_app)
    with closing(morning_in_the_database(home)) as conn:
        mail.save(conn, mail.read("mail.example", 587, None, "a@example.com", "b@example.com"))
        store.replace_shared(conn, {"bi-token": "BI token", "spare": None})
    fake_keyring.stored[("cats-eye", "mail")] = "s3cret-xyz"
    with served_from(home) as (url, _, _):
        yield Settings(url, home, smtp, checked)


def test_the_settings_page(settings_served, page):
    served = settings_served
    page.goto(served.url)
    page.get_by_role("link", name="Settings").click()
    expect(page).to_have_url(re.compile(r"/settings$"))
    expect(page.locator("#address")).to_have_text(served.url)
    expect(page.locator("main section")).to_have_count(5)
    for title in ("Mail", "Shared things", "Stored secrets", "Theme", "Checks"):
        expect(page.get_by_role("heading", name=title, exact=True)).to_be_visible()
    expect(page.locator("#m-server")).to_have_value("mail.example")
    expect(page.locator("#m-password")).to_have_value("")  # though one is stored
    expect(page.locator("#m-password-state")).to_have_text("stored")
    assert "s3cret-xyz" not in page.content()

    page.get_by_role("button", name="Dark").click()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")

    page.get_by_role("button", name="Run the checks").click()
    lines = page.locator("#checks-list li")
    expect(lines.first).to_be_visible()
    expect(page.locator("#checks-waiting")).to_be_hidden()
    expect(lines).to_have_text(
        [f"{doctor.LABELS[result.level]} {result.text}" for result in served.checked]
    )
    for line in lines.all_text_contents():
        assert re.match(r"(ok|WARN|FAIL) ", line)


def test_mail_saved_and_tested_from_the_settings_page(
    settings_served, page, page_errors, fake_keyring
):
    served = settings_served
    page.goto(f"{served.url}/settings")
    expect(page.locator("#m-password-state")).to_have_text("stored")
    page.fill("#m-from", "nope")
    page.get_by_role("button", name="Save").click()
    expect(page.locator("#mail-error")).to_have_text(
        "'nope' is not an email address, so nothing was changed."
    )
    page_errors.clear()  # the refusal's 400, which the browser logs
    page.fill("#m-from", "a@example.com")
    page.fill("#m-to", "b@example.com, c@example.com")
    page.fill("#m-password", "n3w-pass")
    page.get_by_role("button", name="Save").click()
    expect(page.locator("#mail-said li")).to_have_text(
        ["Mail is set up to send from a@example.com."]
    )
    expect(page.locator("#mail-error")).to_be_hidden()
    expect(page.locator("#m-password")).to_have_value("")
    assert fake_keyring.stored[("cats-eye", "mail")] == "n3w-pass"
    assert "n3w-pass" not in page.content()

    page.get_by_role("button", name="Send a test").click()
    expect(page.locator("#mail-said li")).to_have_text(
        ["Sent a test email to b@example.com, c@example.com."]
    )
    expect(page.locator("#mail-waiting")).to_be_hidden()
    assert served.smtp.sent is not None


def test_a_test_email_that_was_not_sent_is_shown_as_a_failure(settings_served, page):
    page.route(
        "**/api/settings/mail/test",
        lambda route: route.fulfill(
            json={"ok": False, "lines": ["Not sent: the mail server did not answer."]}
        ),
    )
    page.goto(f"{settings_served.url}/settings")
    expect(page.locator("#m-password-state")).to_have_text("stored")
    page.get_by_role("button", name="Send a test").click()
    failure = page.get_by_role("alert").filter(has_text="Not sent")
    expect(failure).to_have_text("Not sent: the mail server did not answer.")
    expect(failure).to_have_class(re.compile(r"\bce-form-error\b"))
    expect(page.locator("#mail-said")).to_be_hidden()


def test_the_settings_page_asks_again_when_the_first_ask_fails(settings_served, page, page_errors):
    asked: list[int] = []

    def answer(route: "Route") -> None:
        asked.append(1)
        if len(asked) == 1:
            route.abort()
        else:
            route.continue_()

    page.route("**/api/settings", answer)
    page.goto(f"{settings_served.url}/settings")
    expect(page.locator("#settings-error")).to_have_text("The dashboard is not answering.")
    expect(page.locator("#m-server")).to_have_value("mail.example", timeout=8000)
    expect(page.locator("#settings-error")).to_be_hidden()
    expect(page.locator("#mail-parts")).to_be_enabled()
    assert len(asked) == 2
    page_errors.clear()  # the browser logs the ask that failed


def test_a_test_email_waits_longer_than_the_usual_answer_time(settings_served, page):
    page.goto(f"{settings_served.url}/settings")
    expect(page.locator("#m-password-state")).to_have_text("stored")
    page.evaluate("document.documentElement.dataset.answerWithinMs = '400'")
    held: list[Route] = []
    page.route("**/api/settings/mail/test", lambda route: held.append(route))
    page.get_by_role("button", name="Send a test").click()
    expect(page.locator("#mail-waiting")).to_have_text("Sending…")
    expect(page.locator("#mail-waiting")).to_be_visible()
    page.wait_for_timeout(1500)  # well past the usual answer time
    expect(page.locator("#mail-waiting")).to_be_visible()
    expect(page.locator("#mail-error")).to_be_hidden()
    assert len(held) == 1
    held[0].fulfill(json={"ok": True, "lines": ["Sent a test email to b@example.com."]})
    expect(page.locator("#mail-said li")).to_have_text(["Sent a test email to b@example.com."])
    expect(page.locator("#mail-waiting")).to_be_hidden()


def test_running_the_checks_waits_longer_than_the_usual_answer_time(settings_served, page):
    page.goto(f"{settings_served.url}/settings")
    expect(page.locator("#m-password-state")).to_have_text("stored")
    page.evaluate("document.documentElement.dataset.answerWithinMs = '400'")
    held: list[Route] = []
    page.route("**/api/settings/checks", lambda route: held.append(route))
    page.get_by_role("button", name="Run the checks").click()
    expect(page.locator("#checks-waiting")).to_have_text("Running the checks…")
    page.wait_for_timeout(1500)
    expect(page.locator("#checks-waiting")).to_be_visible()
    expect(page.locator("#checks-error")).to_be_hidden()
    assert len(held) == 1
    held[0].fulfill(json={"checks": [{"level": "ok", "text": "Everything is fine."}]})
    expect(page.locator("#checks-list li")).to_have_count(1)
    expect(page.locator("#checks-waiting")).to_be_hidden()


RESTARTED = "Not done: the dashboard has restarted. This page will reload."


@pytest.mark.parametrize(
    "button, said",
    [("Save", "#mail-error"), ("Send a test", "#mail-error"), ("Run the checks", "#checks-error")],
)
def test_a_settings_page_left_open_across_a_restart_says_so_and_reloads(
    settings_served, page, page_errors, button, said
):
    """The dashboard has restarted: the page's token is an old one, so the request is refused
    (403), and the day's document comes from a later start. As the dialog does, the page says so
    and reloads."""
    page.route("**/api/day", lambda route: route.fulfill(json={"boot": "a later start"}))
    page.goto(f"{settings_served.url}/settings")
    expect(page.locator("#m-password-state")).to_have_text("stored")
    page.locator('meta[name="cats-eye-token"]').evaluate("meta => { meta.content = 'old'; }")
    page.evaluate("window.kept = true")
    with page.expect_event("load", timeout=8000):
        page.get_by_role("button", name=button).click()
        expect(page.locator(said)).to_have_text(RESTARTED)
    assert page.evaluate("window.kept") is None
    assert page_errors and all("403" in error for error in page_errors)  # the refusal
    page_errors.clear()


def test_a_refusal_with_no_restart_is_not_said_to_be_one_on_the_settings_page(
    settings_served, page, page_errors
):
    """While the start that gave the page its token still answers, a refused request keeps its
    own sentence, and the page does not reload."""
    page.goto(f"{settings_served.url}/settings")
    expect(page.locator("#m-password-state")).to_have_text("stored")
    page.locator('meta[name="cats-eye-token"]').evaluate("meta => { meta.content = 'old'; }")
    page.evaluate("window.kept = true")
    page.get_by_role("button", name="Save").click()
    expect(page.locator("#mail-error")).to_have_text("The dashboard is not answering.")
    page.wait_for_timeout(3500)  # past the moment a restart would have reloaded the page
    assert page.evaluate("window.kept") is True
    assert page_errors and all("403" in error for error in page_errors)  # the refusal
    page_errors.clear()


def test_shared_things_on_the_settings_page(settings_served, page):
    served = settings_served
    page.goto(f"{served.url}/settings")
    in_use = page.locator("#shared-list tr[data-key=bi-token]")
    expect(in_use.locator(".ce-used-by li")).to_have_text(["Publish", "Refresh"])
    spare = page.locator("#shared-list tr[data-key=spare]")
    expect(spare.locator(".ce-used-by li")).to_have_text(["No job uses it."])

    spare.locator("input").fill("Spare seat")
    spare.get_by_role("button", name="Rename").click()
    saved_from_the_dialog(page, "The shared things will be saved.", "The shared things are saved.")
    expect(spare.locator("input")).to_have_value("Spare seat")
    assert shared_things(served.home) == {"bi-token": "BI token", "spare": "Spare seat"}

    asked = requests_made(served.home)
    in_use.get_by_role("button", name="Remove").click()
    expect(page.locator("dialog[open] #ask-refusal")).to_have_text(
        'Not possible: "bi-token" is shared by Publish, Refresh; change those jobs first.'
    )
    page.locator("dialog[open]").get_by_role("button", name="Close").click()
    assert requests_made(served.home) == asked

    page.fill("#s-key", "printer")
    page.locator("#shared-add-button").click()
    saved_from_the_dialog(page, "The shared things will be saved.", "The shared things are saved.")
    expect(page.locator("#shared-list tr[data-key=printer]")).to_have_count(1)

    spare.get_by_role("button", name="Remove").click()
    saved_from_the_dialog(page, "The shared things will be saved.", "The shared things are saved.")
    expect(spare).to_have_count(0)
    assert shared_things(served.home) == {"bi-token": "BI token", "printer": None}


def shared_things(home: Path) -> dict[str, str | None]:
    with closing(db.connect(home)) as conn:
        return store.shared(conn)


# ---------------------------------------------------------------- stored secrets on the page


def add_secret(page: "Page", name: str, **typed: str) -> None:
    """The editor filled with `name` and what is typed (value, file) is saved as a new secret."""
    page.fill("#se-name", name)
    if "value" in typed:
        page.fill("#se-value", typed["value"])
    if "file" in typed:
        page.fill("#se-file", typed["file"])


def test_a_secret_is_kept_from_the_settings_page_and_never_shown(settings_served, page):
    page.goto(f"{settings_served.url}/settings")
    expect(page.locator("#secrets-none")).to_be_visible()
    add_secret(page, "report-token", value="tok-123")
    page.locator("#se-save").click()
    saved_from_the_dialog(
        page, "report-token will be added, with a kept copy.", "report-token is added."
    )
    row = page.locator("#secrets-list tr[data-name=report-token]")
    expect(row.locator(".ce-kept")).to_have_text("kept copy: stored")
    expect(row.locator(".ce-used-by li")).to_have_text(["No job uses it."])
    expect(page.locator("#secrets-none")).to_be_hidden()
    expect(page.locator("#se-value")).to_have_value("")
    assert "tok-123" not in page.content()
    with closing(db.connect(settings_served.home)) as conn:
        assert "tok-123" not in repr(conn.execute("SELECT * FROM requests").fetchall())


def test_a_value_is_not_sent_with_the_preview_and_is_emptied_when_cancelled(settings_served, page):
    page.goto(f"{settings_served.url}/settings")
    sent: list[tuple[str, str]] = []
    page.on(
        "request", lambda r: sent.append((r.url, r.post_data or "")) if r.method == "POST" else 0
    )
    add_secret(page, "report-token", value="tok-123")
    page.locator("#se-save").click()
    dialog = page.locator("dialog[open]")
    expect(dialog.locator("#ask-lines li").first).to_be_visible()
    dialog.get_by_role("button", name="Cancel").click()
    expect(page.locator("#se-value")).to_have_value("")
    previews = [data for url, data in sent if url.endswith("/api/settings/secrets/preview")]
    assert previews and all(
        "tok-123" not in data and '"has_value":true' in data for data in previews
    )
    assert not [1 for url, _ in sent if url.endswith("/api/settings/secrets")]


def test_a_secret_read_from_a_file_lists_the_files_keys(settings_served, page, tmp_path):
    env = tmp_path / "reports.env"
    env.write_text("A=1\nB=2\n", encoding="utf-8")
    page.goto(f"{settings_served.url}/settings")
    add_secret(page, "report-token", file=str(env))
    page.get_by_role("button", name="Read its keys").click()
    expect(page.locator("#se-key option")).to_have_text(["A", "B"])
    page.locator("#se-key").select_option("B")
    page.locator("#se-save").click()
    page.locator("dialog[open]").get_by_role("button", name="Do it").click()
    page.locator("dialog[open]").get_by_role("button", name="Close").click()
    row = page.locator("#secrets-list tr[data-name=report-token]")
    expect(row.locator(".ce-file")).to_have_text(f"read from: {env} \u2192 B (found)")
    expect(row.locator(".ce-kept")).to_have_text("kept copy: none")


def test_a_file_that_cannot_be_read_says_why_beside_its_key_list(
    settings_served, page, page_errors, tmp_path
):
    page.goto(f"{settings_served.url}/settings")
    page.fill("#se-file", str(tmp_path / "missing.env"))
    page.get_by_role("button", name="Read its keys").click()
    expect(page.locator("#se-keys-error")).to_contain_text("The keys cannot be read")
    assert page_errors and all("400" in error for error in page_errors)  # the refusal
    page_errors.clear()


def test_removing_a_secret_a_job_uses_is_refused(settings_served, page):
    home = settings_served.home
    with closing(db.connect(home)) as conn:
        stored_secrets.change(
            conn, stored_secrets.Act("set", "report-token", "tok-123", None, None)
        )
    stored(
        home,
        "publish",
        {
            "name": "Publish",
            "command": "true",
            "folder": ".",
            "start": {"at": ["08:30"]},
            "secrets": {"REPORT_TOKEN": "report-token"},
        },
    )
    page.goto(f"{settings_served.url}/settings")
    row = page.locator("#secrets-list tr[data-name=report-token]")
    expect(row.locator(".ce-used-by li")).to_have_text(["Publish"])
    asked = requests_made(home)
    row.get_by_role("button", name="Remove", exact=True).click()
    expect(page.locator("dialog[open] #ask-refusal")).to_have_text(
        'Not possible: "report-token" is used by Publish; change that job first.'
    )
    page.locator("dialog[open]").get_by_role("button", name="Close").click()
    expect(row).to_have_count(1)
    assert requests_made(home) == asked


def test_forgetting_the_only_source_is_refused(settings_served, page):
    page.goto(f"{settings_served.url}/settings")
    add_secret(page, "report-token", value="tok-123")
    page.locator("#se-save").click()
    saved_from_the_dialog(
        page, "report-token will be added, with a kept copy.", "report-token is added."
    )
    row = page.locator("#secrets-list tr[data-name=report-token]")
    row.get_by_role("button", name="Forget copy").click()
    expect(page.locator("dialog[open] #ask-refusal")).to_have_text(
        "Not possible: it would have nothing left to give; remove it instead."
    )
    page.locator("dialog[open]").get_by_role("button", name="Close").click()
    expect(row.locator(".ce-kept")).to_have_text("kept copy: stored")


def test_a_row_opens_the_editor_on_its_name(settings_served, page, tmp_path):
    page.goto(f"{settings_served.url}/settings")
    add_secret(page, "report-token", value="tok-123")
    page.locator("#se-save").click()
    page.locator("dialog[open]").get_by_role("button", name="Do it").click()
    page.locator("dialog[open]").get_by_role("button", name="Close").click()
    row = page.locator("#secrets-list tr[data-name=report-token]")
    expect(row.get_by_role("button", name="Replace copy")).to_have_count(1)
    row.get_by_role("button", name="Replace copy").click()
    expect(page.locator("#se-name")).to_have_value("report-token")
    expect(page.locator("#se-name")).to_have_attribute("readonly", "")
    expect(page.locator("#se-value")).to_be_focused()
    expect(page.locator("#se-save")).to_have_text("Save")
    page.fill("#se-value", "tok-456")
    page.locator("#se-save").click()
    saved_from_the_dialog(
        page,
        "The kept copy of report-token will be replaced.",
        "The kept copy of report-token is saved.",
    )
    expect(page.locator("#se-value")).to_have_value("")


def test_run_the_checks_reads_the_secrets_again(settings_served, page, tmp_path):
    env = tmp_path / "reports.env"
    env.write_text("A=1\n", encoding="utf-8")
    with closing(db.connect(settings_served.home)) as conn:
        stored_secrets.change(conn, stored_secrets.Act("set", "report-token", None, str(env), "A"))
    page.goto(f"{settings_served.url}/settings")
    file_state = page.locator("#secrets-list tr[data-name=report-token] .ce-file")
    expect(file_state).to_have_text(f"read from: {env} \u2192 A (found)")
    env.write_text("B=2\n", encoding="utf-8")
    page.get_by_role("button", name="Run the checks").click()
    expect(page.locator("#checks-list li").first).to_be_visible()
    expect(file_state).not_to_contain_text("(found)")
    expect(file_state).to_contain_text(str(env))


def a_secret_with_a_copy_and_a_file(home: Path, tmp_path: Path) -> Path:
    """report-token, with a kept copy and the file reports.env → A."""
    env = tmp_path / "reports.env"
    env.write_text("A=1\nB=2\n", encoding="utf-8")
    with closing(db.connect(home)) as conn:
        stored_secrets.change(
            conn, stored_secrets.Act("set", "report-token", "tok-123", str(env), "A")
        )
    return env


def test_replacing_the_copy_of_a_secret_with_a_file_leaves_its_file_alone(
    settings_served, page, tmp_path
):
    env = a_secret_with_a_copy_and_a_file(settings_served.home, tmp_path)
    page.goto(f"{settings_served.url}/settings")
    row = page.locator("#secrets-list tr[data-name=report-token]")
    row.get_by_role("button", name="Replace copy").click()
    page.fill("#se-value", "tok-456")
    page.locator("#se-save").click()
    dialog = page.locator("dialog[open]")
    expect(dialog.locator("#ask-lines li")).to_have_text(
        ["The kept copy of report-token will be replaced."]
    )
    dialog.get_by_role("button", name="Do it").click()
    expect(dialog.locator(".ce-outcome li")).to_have_text(
        ["The kept copy of report-token is saved."]
    )
    with closing(db.connect(settings_served.home)) as conn:
        after = store.stored_secrets(conn)["report-token"]
    assert (after.keep, after.file, after.file_key) == (True, str(env), "A")


def test_a_row_changed_while_the_editor_is_open_on_it_closes_the_editor(
    settings_served, page, tmp_path
):
    """The editor holds the secret as it was drawn: once the secret is removed, a Save would add
    it again with that file."""
    a_secret_with_a_copy_and_a_file(settings_served.home, tmp_path)
    page.goto(f"{settings_served.url}/settings")
    row = page.locator("#secrets-list tr[data-name=report-token]")
    row.get_by_role("button", name="Replace copy").click()
    expect(page.locator("#se-name")).to_have_value("report-token")
    row.get_by_role("button", name="Remove", exact=True).click()
    saved_from_the_dialog(
        page, "report-token will be removed, with its kept copy.", "report-token is removed."
    )
    expect(row).to_have_count(0)
    expect(page.locator("#se-name")).to_have_value("")
    expect(page.locator("#se-name")).not_to_have_attribute("readonly", "")
    expect(page.locator("#se-file")).to_have_value("")
    expect(page.locator("#se-key option")).to_have_count(0)
    expect(page.locator("#se-save")).to_have_text("Add")


def test_a_value_of_only_spaces_is_no_value(settings_served, page):
    """The preview is not told a value will be kept that "Do it" would refuse as empty."""
    page.goto(f"{settings_served.url}/settings")
    sent: list[str] = []
    page.on(
        "request",
        lambda r: sent.append(r.post_data or "") if r.url.endswith("/secrets/preview") else 0,
    )
    add_secret(page, "report-token", value="   ")
    page.locator("#se-save").click()
    expect(page.locator("dialog[open] #ask-refusal")).to_have_text(
        "Not possible: give a value to keep, or a file and the key to read in it."
    )
    page.locator("dialog[open]").get_by_role("button", name="Close").click()
    assert sent and all("has_value" not in data for data in sent)


def test_a_path_put_back_as_it_was_gets_its_key_back(settings_served, page, tmp_path):
    env = a_secret_with_a_copy_and_a_file(settings_served.home, tmp_path)
    page.goto(f"{settings_served.url}/settings")
    row = page.locator("#secrets-list tr[data-name=report-token]")
    row.get_by_role("button", name="Change file").click()
    page.fill("#se-file", f"{env}.bak")
    expect(page.locator("#se-key option")).to_have_count(0)
    page.fill("#se-file", str(env))
    expect(page.locator("#se-key option")).to_have_text(["A"])
    expect(page.locator("#se-key")).to_have_value("A")


def test_keys_read_for_a_path_since_changed_are_not_listed(settings_served, page, let_go, tmp_path):
    """The answer for the path asked about is no list for the one typed since; and while it is
    awaited, Read its keys cannot be pressed again."""
    page.goto(f"{settings_served.url}/settings")
    held: list[Route] = []
    page.route("**/api/settings/secrets/keys", lambda route: held.append(route))
    page.fill("#se-file", str(tmp_path / "old.env"))
    page.get_by_role("button", name="Read its keys").click()
    expect(page.locator("#se-read-keys")).to_be_disabled()
    page.fill("#se-file", str(tmp_path / "new.env"))
    assert len(held) == 1
    held[0].fulfill(json={"keys": ["OLD_KEY"]})
    expect(page.locator("#se-read-keys")).to_be_enabled()
    expect(page.locator("#se-key option")).to_have_count(0)


def test_a_failed_reload_after_the_checks_is_not_said_to_be_the_checks(
    settings_served, page, page_errors
):
    asked: list[int] = []

    def answer(route: "Route") -> None:
        asked.append(1)
        if len(asked) == 1:
            route.continue_()
        else:
            route.abort()

    page.route("**/api/settings", answer)
    page.goto(f"{settings_served.url}/settings")
    expect(page.locator("#m-server")).to_have_value("mail.example")
    page.get_by_role("button", name="Run the checks").click()
    expect(page.locator("#checks-list li").first).to_be_visible()
    expect(page.locator("#settings-error")).to_have_text("The dashboard is not answering.")
    expect(page.locator("#checks-error")).to_be_hidden()
    expect(page.locator("#checks-run")).to_be_enabled()
    page_errors.clear()  # the browser logs the ask that failed


def test_a_changed_path_lets_go_of_the_old_files_key(settings_served, page, page_errors, tmp_path):
    """The key chosen was read from the file before: a new path cannot be saved with it."""
    a_secret_with_a_copy_and_a_file(settings_served.home, tmp_path)
    page.goto(f"{settings_served.url}/settings")
    row = page.locator("#secrets-list tr[data-name=report-token]")
    row.get_by_role("button", name="Change file").click()
    expect(page.locator("#se-key option")).to_have_text(["A"])
    page.fill("#se-file", str(tmp_path / "missing.env"))
    expect(page.locator("#se-key option")).to_have_count(0)
    page.get_by_role("button", name="Read its keys").click()
    expect(page.locator("#se-keys-error")).to_be_visible()
    assert page_errors and all("400" in error for error in page_errors)  # the refusal
    page_errors.clear()
    page.fill("#se-file", str(tmp_path / "other.env"))
    expect(page.locator("#se-keys-error")).to_be_hidden()
    page.locator("#se-save").click()
    expect(page.locator("dialog[open] #ask-refusal")).to_have_text(
        "Not possible: a file needs the key to read in it."
    )


def test_a_value_is_emptied_after_a_refused_save(settings_served, page, tmp_path):
    page.goto(f"{settings_served.url}/settings")
    add_secret(page, "report-token", value="tok-123", file=str(tmp_path / "reports.env"))
    page.locator("#se-save").click()
    expect(page.locator("dialog[open] #ask-refusal")).to_have_text(
        "Not possible: a file needs the key to read in it."
    )
    page.locator("dialog[open]").get_by_role("button", name="Close").click()
    expect(page.locator("#se-value")).to_have_value("")
