"""The settings page's Database connections section and the job form's SQL export and query
check in a real browser: add, test, change and remove a connection, the fields each kind shows
and sends, a connection a job uses, and the form's choices, hints and file name line."""

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from cats_eye import db, sql_files, store, stored_secrets
from cats_eye.connections import Connection
from cats_eye.dashboard import forms
from cats_eye.model import SqlExport
from tests.browser.test_edit import (
    requests_made,
    saved_from_the_dialog,
    saved_unchanged,
    stored,
)
from tests.builders import LA
from tests.dash_helpers import START

expect: Any = pytest.importorskip("playwright.sync_api").expect

if TYPE_CHECKING:
    from playwright.sync_api import Page, Route


@pytest.fixture
def with_secret(settings_served):
    """The stored secret warehouse-password, as the settings page lists it."""
    with closing(db.connect(settings_served.home)) as conn:
        stored_secrets.change(
            conn, stored_secrets.Act("set", "warehouse-password", "pw-123", None, None)
        )
    return settings_served


def a_sqlite_file(folder: Path) -> Path:
    file = folder / "local.db"
    with closing(sqlite3.connect(file)) as conn:
        conn.execute("CREATE TABLE t (a INTEGER)")
    return file


def open_settings(page: "Page", settings_served) -> None:
    page.goto(f"{settings_served.url}/settings")
    expect(page.locator("#connection-parts")).to_be_enabled()


def test_a_sqlite_connection_is_added_tested_changed_and_removed(settings_served, page, tmp_path):
    file = a_sqlite_file(tmp_path)
    open_settings(page, settings_served)
    expect(page.locator("#connections-none")).to_have_text("There are no database connections.")
    page.fill("#c-name", "local")
    page.select_option("#c-kind", "sqlite")
    page.fill("#c-file", str(file))
    page.locator("#c-save").click()
    saved_from_the_dialog(page, f"local will be added: SQLite, {file}.", "local is added.")
    row = page.locator("#connections-list tr[data-name=local]")
    expect(row.locator(".ce-used-by li")).to_have_text(["No job uses it."])
    expect(row.locator(".ce-conn-where")).not_to_contain_text("password")
    row.get_by_role("button", name="Test").click()
    expect(page.locator("#connections-said li")).to_have_text(
        re.compile(r'^local: Connected to "local" in \d+\.\d s\.$')
    )
    expect(page.locator("#connections-waiting")).to_be_hidden()
    row.get_by_role("button", name="Change").click()
    expect(page.locator("#c-name")).to_have_value("local")
    expect(page.locator("#c-name")).to_have_attribute("readonly", "")
    expect(page.locator("#c-kind")).to_have_value("sqlite")
    expect(page.locator("#c-file")).to_have_value(str(file))
    expect(page.locator("#c-save")).to_have_text("Save")
    row.get_by_role("button", name="Remove").click()
    saved_from_the_dialog(page, "local will be removed.", "local is removed.")
    expect(page.locator("#connections-none")).to_be_visible()
    expect(page.locator("#c-name")).to_have_value("")  # the editor was open on it
    expect(page.locator("#c-save")).to_have_text("Add")


def test_an_oracle_connection_by_tns_name_in_thick_mode(
    settings_served, with_secret, page, tmp_path
):
    open_settings(page, settings_served)
    page.fill("#c-name", "warehouse")
    page.select_option("#c-kind", "oracle")
    expect(page.locator("input[name=c-oracle-by][value=tns]")).to_be_checked()
    page.fill("#c-tns", "WH")
    page.fill("#c-user", "report_user")
    page.select_option("#c-password", "warehouse-password")
    page.check("#c-thick")
    page.fill("#c-client-folder", str(tmp_path))
    page.locator("#c-save").click()
    saved_from_the_dialog(
        page,
        f"warehouse will be added: Oracle, TNS name WH, thick mode (client {tmp_path}), "
        "as report_user.",
        "warehouse is added.",
    )
    row = page.locator("#connections-list tr[data-name=warehouse]")
    expect(row.locator(".ce-conn-where")).to_contain_text(
        "password: the stored secret warehouse-password"
    )
    secret = page.locator("#secrets-list tr[data-name=warehouse-password]")
    expect(secret.locator(".ce-used-by li")).to_have_text(["the database connection warehouse"])
    row.get_by_role("button", name="Change").click()
    expect(page.locator("input[name=c-oracle-by][value=tns]")).to_be_checked()
    expect(page.locator("#c-tns")).to_have_value("WH")
    expect(page.locator("#c-password")).to_have_value("warehouse-password")
    expect(page.locator("#c-thick")).to_be_checked()
    expect(page.locator("#c-client-folder")).to_have_value(str(tmp_path))


def test_an_oracle_connection_by_server_keeps_its_port_as_text(settings_served, page):
    with closing(db.connect(settings_served.home)) as conn:
        store.put_connection(
            conn,
            Connection("wh", "oracle", server="db.example.com", port=1522, database="WH"),
        )
    open_settings(page, settings_served)
    page.locator("#connections-list tr[data-name=wh]").get_by_role("button", name="Change").click()
    expect(page.locator("input[name=c-oracle-by][value=server]")).to_be_checked()
    expect(page.locator("#c-server")).to_have_value("db.example.com")
    expect(page.locator("#c-port")).to_have_value("1522")
    expect(page.locator("#c-service")).to_have_value("WH")
    expect(page.locator("#c-tns")).to_be_hidden()
    page.fill("#c-port", "15x")
    page.locator("#c-save").click()
    dialog = page.locator("dialog[open]")
    expect(dialog.locator("#ask-reason")).to_have_text(
        "the port must be a whole number from 1 to 65535"
    )
    dialog.get_by_role("button", name="Close").click()


def test_fields_of_another_kind_are_not_sent(settings_served, with_secret, page):
    previews: list[str] = []
    page.on(
        "request",
        lambda request: (
            previews.append(request.post_data or "")
            if request.url.endswith("/api/settings/connections/preview")
            else None
        ),
    )
    open_settings(page, settings_served)
    page.fill("#c-name", "warehouse")
    page.select_option("#c-kind", "oracle")
    page.fill("#c-tns", "WH")
    page.select_option("#c-kind", "postgresql")
    expect(page.locator("#c-tns")).to_be_hidden()
    expect(page.locator("#c-database")).to_be_visible()
    expect(page.locator("#c-port")).to_have_attribute("placeholder", "5432")
    page.fill("#c-server", "db.example.com")
    page.fill("#c-database", "reports")
    page.fill("#c-user", "report_user")
    page.select_option("#c-password", "warehouse-password")
    page.locator("#c-save").click()
    saved_from_the_dialog(
        page,
        "warehouse will be added: PostgreSQL, db.example.com:5432/reports, as report_user.",
        "warehouse is added.",
    )
    assert previews
    sent = json.loads(previews[0])
    assert "tns" not in sent and "tns_folder" not in sent
    assert (sent["kind"], sent["server"], sent["database"]) == (
        "postgresql",
        "db.example.com",
        "reports",
    )


def test_a_connection_a_job_uses_cannot_be_removed_on_the_page(settings_served, page, tmp_path):
    file = a_sqlite_file(tmp_path)
    with closing(db.connect(settings_served.home)) as conn:
        store.put_connection(conn, Connection("warehouse", "sqlite", database=str(file)))
    entry = {
        "name": "Publish",
        "command": "true",
        "folder": ".",
        "start": {"at": ["10:00"]},
        "waits_for": {"connection": "warehouse", "query": "SELECT 1"},
    }
    stored(settings_served.home, "publish", entry)
    open_settings(page, settings_served)
    row = page.locator("#connections-list tr[data-name=warehouse]")
    expect(row.locator(".ce-used-by li")).to_have_text(["Publish (check)"])
    row.get_by_role("button", name="Remove").click()
    dialog = page.locator("dialog[open]")
    expect(dialog.locator("#ask-reason")).to_have_text(
        '"warehouse" is used by Publish; change that job first'
    )
    dialog.get_by_role("button", name="Close").click()
    expect(row).to_have_count(1)


def test_a_test_that_fails_is_shown_as_a_failure(settings_served, page, tmp_path):
    with closing(db.connect(settings_served.home)) as conn:
        store.put_connection(conn, Connection("local", "sqlite", database=str(tmp_path / "no.db")))
    open_settings(page, settings_served)
    row = page.locator("#connections-list tr[data-name=local]")
    row.get_by_role("button", name="Test").click()
    expect(page.locator("#connections-error")).to_be_visible()
    expect(page.locator("#connections-error")).to_have_text(re.compile(r"^local: "))
    expect(page.locator("#connections-said")).to_be_hidden()
    expect(page.locator("#connections-waiting")).to_be_hidden()


def test_a_held_test_disables_only_the_test_buttons_even_after_a_redraw(
    settings_served, page, let_go, tmp_path
):
    with closing(db.connect(settings_served.home)) as conn:
        for name in ("local", "other"):
            store.put_connection(conn, Connection(name, "sqlite", database=str(tmp_path / "a.db")))
    open_settings(page, settings_served)
    held: list[Route] = []
    page.route("**/api/settings/connections/test", lambda route: held.append(route))
    local = page.locator("#connections-list tr[data-name=local]")
    local.get_by_role("button", name="Test").click()
    expect(page.locator("#connections-waiting")).to_be_visible()
    # another row removed while the Test is held: the rows are drawn again
    page.locator("#connections-list tr[data-name=other]").get_by_role(
        "button", name="Remove"
    ).click()
    saved_from_the_dialog(page, "other will be removed.", "other is removed.")
    expect(page.locator("#connections-list tr[data-name=other]")).to_have_count(0)  # drawn again
    expect(page.locator("#connections-waiting")).to_be_visible()
    expect(local.get_by_role("button", name="Test")).to_be_disabled()
    expect(local.get_by_role("button", name="Change")).to_be_enabled()
    expect(local.get_by_role("button", name="Remove")).to_be_enabled()
    assert len(held) == 1
    held[0].fulfill(json={"ok": True, "lines": ["local: Connected."]})
    expect(page.locator("#connections-waiting")).to_be_hidden()
    expect(local.get_by_role("button", name="Test")).to_be_enabled()
    expect(local.get_by_role("button", name="Change")).to_be_enabled()
    expect(local.get_by_role("button", name="Remove")).to_be_enabled()
    expect(page.locator("#connections-said li")).to_have_text(["local: Connected."])


def test_a_sqlite_connection_is_changed_to_another_file(settings_served, page, tmp_path):
    with closing(db.connect(settings_served.home)) as conn:
        store.put_connection(conn, Connection("local", "sqlite", database=str(tmp_path / "a.db")))
    new = tmp_path / "b.db"
    open_settings(page, settings_served)
    row = page.locator("#connections-list tr[data-name=local]")
    row.get_by_role("button", name="Change").click()
    page.fill("#c-file", str(new))
    page.locator("#c-save").click()
    saved_from_the_dialog(page, f"local will become: SQLite, {new}.", "local is changed.")
    expect(row.locator(".ce-conn-where")).to_contain_text(str(new))
    expect(page.locator("#c-name")).to_have_value("")
    expect(page.locator("#c-name")).not_to_have_attribute("readonly", "")
    expect(page.locator("#c-save")).to_have_text("Add")


QUERY = "select 'a;b' as x,\n  100 % 7 as y -- café\nfrom dual;\n"


@pytest.fixture
def warehouse(served, tmp_path):
    """The database connection warehouse, set up here (a SQLite file), on the served dashboard."""
    _, _, home = served
    with closing(db.connect(home)) as conn:
        store.put_connection(
            conn, Connection("warehouse", "sqlite", database=str(tmp_path / "w.db"))
        )
    return served


def test_a_sql_export_is_added_from_the_form(served, warehouse, page, tmp_path):
    url, _, home = served
    page.goto(f"{url}/jobs/new")
    expect(page.locator("#form-parts")).to_be_enabled()
    expect(page.locator("input[name=runs][value=command]")).to_be_checked()
    expect(page.locator("#f-sql-connection option")).to_have_text(["warehouse"])
    page.fill("#f-name", "Orders export")
    expect(page.locator("#f-key")).to_have_value("orders-export")
    page.select_option("#f-sql-connection", "warehouse")
    page.fill("#f-sql-query", QUERY)
    expect(page.locator("input[name=runs][value=sql]")).to_be_checked()  # typing chose it
    page.fill("#f-sql-folder", str(tmp_path))
    page.fill("#f-sql-file", "orders_{date}.csv")
    today = sql_files.file_name("orders_{date}.csv", START.astimezone(LA))
    expect(page.locator("#f-sql-today")).to_have_text(f"Today that is {today}.")
    page.fill("#f-sql-file", "")
    expect(page.locator("#f-sql-today")).to_have_text("")
    page.fill("#f-sql-file", "orders_{date}.csv")
    expect(page.locator("#f-sql-today")).to_have_text(f"Today that is {today}.")
    page.get_by_role("button", name="Save").click()
    saved_from_the_dialog(page, "Orders export will be saved.", "Orders export is saved.")
    with closing(db.connect(home)) as conn:
        job = store.get_job(conn, "orders-export")
    assert job is not None
    assert job.sql == SqlExport("warehouse", QUERY, str(tmp_path), "orders_{date}.csv")
    assert (job.command, job.folder, dict(job.secrets)) == ("", "", {})


def test_a_file_name_that_cannot_be_used_is_said(served, warehouse, page):
    url, _, _ = served
    page.goto(f"{url}/jobs/new")
    expect(page.locator("#form-parts")).to_be_enabled()
    page.fill("#f-sql-file", "a/b.csv")
    problem = sql_files.file_name_problem("a/b.csv")
    assert problem is not None
    expect(page.locator("#f-sql-today")).to_have_text(f"That name cannot be used: {problem}.")


def test_the_form_says_when_there_are_no_connections(served, page):
    url, _, _ = served
    page.goto(f"{url}/jobs/new")
    expect(page.locator("#form-parts")).to_be_enabled()
    expect(page.locator("#f-connections-known")).to_have_text(
        "There are no database connections yet. Add them on the settings page."
    )


def test_the_form_says_when_there_are_no_connections_beside_both_choices(served, page):
    url, _, _ = served
    page.goto(f"{url}/jobs/new")
    expect(page.locator("#form-parts")).to_be_enabled()
    words = "There are no database connections yet. Add them on the settings page."
    expect(page.locator("#f-connections-known")).to_have_text(words)
    expect(page.locator("#f-check-connections-known")).to_have_text(words)


def test_the_file_name_line_asks_with_the_trimmed_name(served, warehouse, page):
    url, _, _ = served
    page.goto(f"{url}/jobs/new")
    expect(page.locator("#form-parts")).to_be_enabled()
    page.fill("#f-sql-file", "orders_{date}.csv ")
    today = sql_files.file_name("orders_{date}.csv", START.astimezone(LA))
    expect(page.locator("#f-sql-today")).to_have_text(f"Today that is {today}.")
    page.fill("#f-sql-file", "   ")
    expect(page.locator("#f-sql-today")).to_have_text("")


def test_a_query_is_kept_exactly_as_pasted(served, warehouse, page, tmp_path):
    url, _, home = served
    sql = {
        "connection": "warehouse",
        "query": QUERY,
        "folder": str(tmp_path),
        "file": "orders_{date:%Y%m%d}.csv",
    }
    stored(home, "report", {"name": "Report", "sql": sql})
    page.goto(f"{url}/jobs/report/edit")
    expect(page.locator("input[name=runs][value=sql]")).to_be_checked()
    expect(page.locator("#f-sql-query")).to_have_value(QUERY)
    expect(page.locator("#f-connections-known")).to_have_text("")
    page.fill("#f-name", "Report two")
    page.get_by_role("button", name="Save").click()
    saved_from_the_dialog(page, "Report two will be saved.", "Report two is saved.")
    with closing(db.connect(home)) as conn:
        job = store.get_job(conn, "report")
    assert job is not None and job.name == "Report two"
    assert job.sql == SqlExport("warehouse", QUERY, str(tmp_path), "orders_{date:%Y%m%d}.csv")


def test_a_query_check_comes_back_as_it_was(served, warehouse, page):
    url, _, home = served
    query = {
        "connection": "warehouse",
        "query": QUERY,
        "every": "10m",
        "up_to": "1h",
        "then": "skip",
    }
    before = stored(
        home, "report", {"name": "Report", "command": "true", "folder": ".", "waits_for": query}
    )
    page.goto(f"{url}/jobs/report/edit")
    expect(page.locator("input[name=check][value=query]")).to_be_checked()
    expect(page.locator("#f-check-connection")).to_have_value("warehouse")
    expect(page.locator("#f-check-query")).to_have_value(QUERY)
    expect(page.locator("#f-check-command")).to_have_value("")
    expect(page.locator("#f-check-every")).to_have_value("10m")
    expect(page.locator("#f-check-up-to")).to_have_value("1h")
    expect(page.locator("input[name=check-then][value=skip]")).to_be_checked()
    saved_unchanged(page, home, "report", before)


def test_a_command_check_still_comes_back_as_it_was(served, page):
    url, _, home = served
    check = {"command": "true", "every": "10m", "up_to": "1h", "then": "skip"}
    before = stored(
        home, "report", {"name": "Report", "command": "true", "folder": ".", "waits_for": check}
    )
    page.goto(f"{url}/jobs/report/edit")
    expect(page.locator("input[name=check][value=command]")).to_be_checked()
    expect(page.locator("#f-check-command")).to_have_value("true")
    saved_unchanged(page, home, "report", before)


def test_a_connection_not_set_up_here_is_kept_and_refused(served, page):
    url, _, home = served
    query = {"connection": "gone", "query": "select 1"}
    before = stored(
        home, "report", {"name": "Report", "command": "true", "folder": ".", "waits_for": query}
    )
    page.goto(f"{url}/jobs/report/edit")
    expect(page.locator("#f-check-connection option:checked")).to_have_text(
        "gone (not set up here)"
    )
    page.get_by_role("button", name="Save").click()
    expect(page.locator("#form-mistakes li")).to_have_text(
        [forms.CONNECTION_UNKNOWN.format(name="gone")]
    )
    assert requests_made(home) == 0
    with closing(db.connect(home)) as conn:
        assert store.get_job(conn, "report") == before


def test_a_sql_export_whose_connection_is_gone_is_kept_and_refused(served, page, tmp_path):
    url, _, home = served
    sql = {"connection": "gone", "query": "select 1", "folder": str(tmp_path), "file": "a.csv"}
    stored(home, "report", {"name": "Report", "sql": sql})
    page.goto(f"{url}/jobs/report/edit")
    expect(page.locator("#f-sql-connection option:checked")).to_have_text("gone (not set up here)")
    page.get_by_role("button", name="Save").click()
    expect(page.locator("#form-mistakes li")).to_have_text(
        [forms.CONNECTION_UNKNOWN.format(name="gone")]
    )
    assert requests_made(home) == 0


def test_a_command_job_switched_to_a_sql_export_leaves_its_command_behind(
    served, warehouse, page, tmp_path
):
    url, _, home = served
    with closing(db.connect(home)) as conn:
        stored_secrets.change(
            conn, stored_secrets.Act("set", "report-token", "tok-123", None, None)
        )
    stored(
        home,
        "report",
        {
            "name": "Report",
            "command": "python report.py",
            "folder": ".",
            "secrets": {"REPORT_TOKEN": "report-token"},
        },
    )
    page.goto(f"{url}/jobs/report/edit")
    expect(page.locator("#f-secrets")).to_have_value("REPORT_TOKEN=report-token")
    page.check("input[name=runs][value=sql]")
    page.select_option("#f-sql-connection", "warehouse")
    page.fill("#f-sql-query", "select 1")
    page.fill("#f-sql-folder", str(tmp_path))
    page.fill("#f-sql-file", "report.csv")
    page.get_by_role("button", name="Save").click()
    saved_from_the_dialog(page, "Report will be saved.", "Report is saved.")
    with closing(db.connect(home)) as conn:
        job = store.get_job(conn, "report")
    assert job is not None
    assert (job.command, job.folder, dict(job.secrets)) == ("", "", {})
    assert job.sql == SqlExport("warehouse", "select 1", str(tmp_path), "report.csv")


def test_a_sql_export_cannot_wait_for_a_command(served, warehouse, page, tmp_path):
    url, _, home = served
    page.goto(f"{url}/jobs/new")
    expect(page.locator("#form-parts")).to_be_enabled()
    page.fill("#f-name", "Orders export")
    page.select_option("#f-sql-connection", "warehouse")
    page.fill("#f-sql-query", "select 1")
    page.fill("#f-sql-folder", str(tmp_path))
    page.fill("#f-sql-file", "orders.csv")
    page.fill("#f-check-command", "true")
    page.get_by_role("button", name="Save").click()
    expect(page.locator("#form-mistakes")).to_contain_text("a SQL export can wait only for a query")
    assert requests_made(home) == 0


TIMING = ("#f-check-every", "#f-check-up-to", "input[name=check-then]")


def timing_is(page: "Page", state: str) -> None:
    for selector in TIMING:
        for control in page.locator(selector).all():
            expect(control).to_be_disabled() if state == "off" else expect(control).to_be_enabled()


def test_the_check_timing_is_off_while_no_check_is_chosen(served, page):
    url, _, _ = served
    page.goto(f"{url}/jobs/new")
    expect(page.locator("#form-parts")).to_be_enabled()
    expect(page.locator("input[name=check][value=none]")).to_be_checked()
    timing_is(page, "off")
    page.check("input[name=check][value=command]")
    timing_is(page, "on")
    page.fill("#f-check-every", "5m")
    expect(page.locator("#f-check-every")).to_have_value("5m")
    page.check("input[name=check][value=none]")
    timing_is(page, "off")
    expect(page.locator("#f-check-every")).to_have_value("5m")  # kept while off


def test_typing_a_check_turns_the_timing_on(served, page):
    url, _, _ = served
    page.goto(f"{url}/jobs/new")
    expect(page.locator("#form-parts")).to_be_enabled()
    page.fill("#f-check-command", "true")
    expect(page.locator("input[name=check][value=command]")).to_be_checked()
    timing_is(page, "on")


def test_a_job_with_a_query_check_opens_with_the_timing_on(served, warehouse, page):
    url, _, home = served
    query = {"connection": "warehouse", "query": "select 1", "every": "10m"}
    stored(home, "report", {"name": "Report", "command": "true", "folder": ".", "waits_for": query})
    page.goto(f"{url}/jobs/report/edit")
    expect(page.locator("input[name=check][value=query]")).to_be_checked()
    timing_is(page, "on")


def test_an_export_folder_pasted_with_quotes_is_saved_without_them(
    served, warehouse, page, tmp_path
):
    url, _, home = served
    page.goto(f"{url}/jobs/new")
    expect(page.locator("#form-parts")).to_be_enabled()
    page.fill("#f-name", "Orders export")
    page.select_option("#f-sql-connection", "warehouse")
    page.fill("#f-sql-query", "select 1")
    page.fill("#f-sql-folder", f'"{tmp_path}"')
    page.fill("#f-sql-file", "orders.csv")
    page.get_by_role("button", name="Save").click()
    saved_from_the_dialog(page, "Orders export will be saved.", "Orders export is saved.")
    with closing(db.connect(home)) as conn:
        job = store.get_job(conn, "orders-export")
    assert job is not None and job.sql is not None
    assert job.sql.folder == str(tmp_path)


def test_a_test_line_goes_when_its_connection_is_changed_but_not_for_another_add(
    settings_served, page, tmp_path
):
    with closing(db.connect(settings_served.home)) as conn:
        store.put_connection(
            conn, Connection("local", "sqlite", database=str(a_sqlite_file(tmp_path)))
        )
    other = tmp_path / "b.db"
    open_settings(page, settings_served)
    row = page.locator("#connections-list tr[data-name=local]")
    row.get_by_role("button", name="Test").click()
    expect(page.locator("#connections-said li")).to_have_count(1)
    # another connection added: the line stays
    page.fill("#c-name", "second")
    page.select_option("#c-kind", "sqlite")
    page.fill("#c-file", str(other))
    page.locator("#c-save").click()
    saved_from_the_dialog(page, f"second will be added: SQLite, {other}.", "second is added.")
    expect(page.locator("#connections-said li")).to_have_count(1)
    # the tested connection changed: the line goes
    row.get_by_role("button", name="Change").click()
    page.fill("#c-file", str(other))
    page.locator("#c-save").click()
    saved_from_the_dialog(page, f"local will become: SQLite, {other}.", "local is changed.")
    expect(page.locator("#connections-said li")).to_have_count(0)
    expect(page.locator("#connections-error")).to_be_hidden()


def test_changing_a_sqlite_connection_focuses_its_file(settings_served, page, tmp_path):
    with closing(db.connect(settings_served.home)) as conn:
        store.put_connection(conn, Connection("local", "sqlite", database=str(tmp_path / "a.db")))
    open_settings(page, settings_served)
    page.locator("#connections-list tr[data-name=local]").get_by_role(
        "button", name="Change"
    ).click()
    expect(page.locator("#c-file")).to_be_focused()


def test_a_secret_not_stored_here_is_not_kept_in_the_list_after_cancel(settings_served, page):
    with closing(db.connect(settings_served.home)) as conn:
        store.put_connection(
            conn,
            Connection(
                "warehouse",
                "postgresql",
                server="db.example.com",
                database="r",
                user="u",
                password="missing-secret",
            ),
        )
    open_settings(page, settings_served)
    page.locator("#connections-list tr[data-name=warehouse]").get_by_role(
        "button", name="Change"
    ).click()
    expect(page.locator("#c-password")).to_have_value("missing-secret")
    page.locator("#c-cancel").click()
    expect(page.locator("#c-password option[value=missing-secret]")).to_have_count(0)
