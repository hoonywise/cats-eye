"""The settings page's Database connections section in a real browser: add, test, change and
remove a connection, the fields each kind shows and sends, and a connection a job uses."""

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from cats_eye import db, store, stored_secrets
from cats_eye.connections import Connection
from tests.browser.test_edit import saved_from_the_dialog, stored

expect: Any = pytest.importorskip("playwright.sync_api").expect

if TYPE_CHECKING:
    from playwright.sync_api import Page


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
