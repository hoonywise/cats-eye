"""The dashboard's routes for database connections: the preview, the change, Test, and the
settings document's list."""

import re
import sqlite3
from contextlib import closing

import pytest

from cats_eye import db, sql_launch, store, stored_secrets
from cats_eye.connections import Connection
from cats_eye.dashboard.app import TOKEN_HEADER
from cats_eye.model import Check, SqlExport
from tests.builders import World, job, local
from tests.cli_helpers import morning_in_the_database, saved
from tests.dash_helpers import ORIGIN, app_for, client_for, client_of, post

PREVIEW = "/api/settings/connections/preview"
CHANGE = "/api/settings/connections"
TEST = "/api/settings/connections/test"
WRONG = "That is not a database connection change."
WAREHOUSE = {
    "act": "add",
    "name": "warehouse",
    "kind": "oracle",
    "tns": "WH",
    "user": "report_user",
    "password": "warehouse-password",
}


def with_secret(conn):
    stored_secrets.change(
        conn, stored_secrets.Act("set", "warehouse-password", "pw-123", None, None)
    )


def test_a_connection_is_added_after_its_preview(home, fake_keyring):
    with closing(morning_in_the_database(home)) as conn:
        with_secret(conn)
        client = client_for(home)
        assert post(client, PREVIEW, WAREHOUSE).get_json() == {
            "refusal": None,
            "lines": ["warehouse will be added: Oracle, TNS name WH, as report_user."],
        }
        assert store.connections(conn) == {}
        assert post(client, CHANGE, WAREHOUSE).get_json() == {
            "outcome": "done",
            "lines": ["warehouse is added."],
        }
        assert store.connections(conn)["warehouse"] == Connection(
            "warehouse", "oracle", user="report_user", password="warehouse-password", tns="WH"
        )


def test_the_settings_document_lists_each_connection_and_who_uses_it(home, fake_keyring, tmp_path):
    orders = job(
        "orders",
        command="",
        folder="",
        sql=SqlExport("warehouse", "select 1", str(tmp_path), "orders_{date}.csv"),
    )
    report = job("report", waits_for=Check("", connection="warehouse", query="select 1"))
    world = World(orders, report, start=local(9, 30))
    with closing(saved(home, world)) as conn:
        with_secret(conn)
        store.put_connection(
            conn,
            Connection(
                "warehouse",
                "oracle",
                user="report_user",
                password="warehouse-password",
                tns="WH",
                thick=True,
                client_folder=str(tmp_path),
            ),
        )
    response = client_for(home).get("/api/settings")
    assert response.get_json()["connections"] == [
        {
            "name": "warehouse",
            "kind": "oracle",
            "description": f"Oracle, TNS name WH, thick mode (client {tmp_path}), as report_user",
            "password": "warehouse-password",
            "used_by": ["Orders (export)", "Report (check)"],
            "fields": {
                "kind": "oracle",
                "user": "report_user",
                "password": "warehouse-password",
                "tns": "WH",
                "thick": True,
                "client_folder": str(tmp_path),
            },
        }
    ]
    assert "pw-123" not in response.get_data(as_text=True)


def test_a_connection_a_job_uses_cannot_be_removed(home, fake_keyring, tmp_path):
    orders = job(
        "orders",
        command="",
        folder="",
        sql=SqlExport("warehouse", "select 1", str(tmp_path), "orders.csv"),
    )
    with closing(saved(home, World(orders, start=local(9, 30)))) as conn:
        with_secret(conn)
        store.put_connection(
            conn, Connection("warehouse", "oracle", tns="WH", password="warehouse-password")
        )
        client = client_for(home)
        body = {"act": "remove", "name": "warehouse"}
        reason = '"warehouse" is used by Orders; change that job first'
        assert post(client, PREVIEW, body).get_json() == {"refusal": reason, "lines": []}
        assert post(client, CHANGE, body).get_json() == {
            "outcome": "refused",
            "lines": [f"Not done: {reason}."],
        }
        assert "warehouse" in store.connections(conn)


@pytest.mark.parametrize("port", ["15x", "1 521", "-1", "1.5", "1" * 5000, "70000"])
def test_a_port_typed_as_text_is_refused_in_words(home, fake_keyring, port):
    with closing(morning_in_the_database(home)) as conn:
        with_secret(conn)
        client = client_for(home)
        body = {
            **WAREHOUSE,
            "kind": "postgresql",
            "tns": None,
            "server": "db.example.com",
            "database": "reports",
            "port": port,
        }
        assert post(client, PREVIEW, body).get_json() == {
            "refusal": "the port must be a whole number from 1 to 65535",
            "lines": [],
        }
        assert post(client, CHANGE, body).get_json()["outcome"] == "refused"
        assert store.connections(conn) == {}


def test_a_port_typed_as_digits_or_left_blank_is_read(home, fake_keyring):
    with closing(morning_in_the_database(home)) as conn:
        with_secret(conn)
        client = client_for(home)
        body = {
            **WAREHOUSE,
            "kind": "postgresql",
            "tns": None,
            "server": "db.example.com",
            "database": "reports",
        }
        typed = post(client, PREVIEW, {**body, "port": " 5433 "}).get_json()
        assert typed["refusal"] is None and "db.example.com:5433/reports" in typed["lines"][0]
        blank = post(client, PREVIEW, {**body, "port": ""}).get_json()
        assert blank["refusal"] is None and "db.example.com:5432/reports" in blank["lines"][0]
        padded = post(client, PREVIEW, {**body, "port": "000080"}).get_json()
        assert padded["refusal"] is None and "db.example.com:80/reports" in padded["lines"][0]
        post(client, CHANGE, {**body, "port": " 5433 "})
        assert store.connections(conn)["warehouse"].port == 5433


@pytest.mark.parametrize(
    "body",
    [
        [],
        {"act": "rename", "name": "warehouse"},
        {"act": "add", "name": 5},
        {**WAREHOUSE, "user": 5},
        {**WAREHOUSE, "thick": "yes"},
        {**WAREHOUSE, "port": True},
        {**WAREHOUSE, "value": "pw-123"},
        {**WAREHOUSE, "kind": None},
    ],
)
def test_a_body_of_the_wrong_shape_is_not_a_change(home, fake_keyring, body):
    client = client_for(home)
    for route in (PREVIEW, CHANGE):
        answer = post(client, route, body)
        assert answer.status_code == 400
        assert answer.get_json() == {"error": WRONG}


def test_test_answers_with_the_sql_programs_sentence(home, monkeypatch):
    with closing(db.connect(home)) as conn:
        store.put_connection(conn, Connection("warehouse", "sqlite", database="/x/w.db"))
    asked = []

    def stand_in(given_home, name):
        asked.append((given_home, name))
        return True, 'connected to "warehouse" as report_user in 1.2 s'

    monkeypatch.setattr(sql_launch, "test", stand_in)
    answer = post(client_for(home), TEST, {"name": "warehouse"}).get_json()
    assert answer == {
        "ok": True,
        "lines": ['warehouse: Connected to "warehouse" as report_user in 1.2 s.'],
    }
    assert asked == [(home, "warehouse")]


def test_test_of_a_connection_not_set_up_here_does_not_start_the_program(home, monkeypatch):
    asked = []
    monkeypatch.setattr(sql_launch, "test", lambda *args: asked.append(args) or (True, "fine"))
    answer = post(client_for(home), TEST, {"name": "nosuch"}).get_json()
    assert answer == {
        "ok": False,
        "lines": ['nosuch: There is no database connection "nosuch" here.'],
    }
    assert asked == []


def test_test_reaches_a_real_sqlite_database(home, tmp_path):
    file = tmp_path / "local.db"
    sqlite3.connect(file).close()
    with closing(db.connect(home)) as conn:
        store.put_connection(conn, Connection("local", "sqlite", database=str(file)))
    answer = post(client_for(home), TEST, {"name": "local"}).get_json()
    assert answer["ok"] is True
    assert re.fullmatch(r'local: Connected to "local" in \d+\.\d s\.', answer["lines"][0])


@pytest.mark.parametrize("body", [[], {}, {"name": 5}])
def test_test_wants_a_name(home, body):
    answer = post(client_for(home), TEST, body)
    assert answer.status_code == 400
    assert answer.get_json() == {"error": WRONG}


@pytest.mark.parametrize("name", ["--help", "Ware_House"])
def test_test_refuses_a_name_that_is_not_a_secret_name(home, monkeypatch, name):
    asked = []
    monkeypatch.setattr(sql_launch, "test", lambda *args: asked.append(args) or (True, "fine"))
    answer = post(client_for(home), TEST, {"name": name})
    assert answer.status_code == 400
    assert answer.get_json() == {"error": WRONG}
    assert asked == []


def test_the_connection_routes_need_the_token(home, fake_keyring):
    client = client_of(app_for(home))
    for path, body in (
        (PREVIEW, WAREHOUSE),
        (CHANGE, WAREHOUSE),
        (TEST, {"name": "warehouse"}),
    ):
        for headers in ({"Origin": ORIGIN}, {TOKEN_HEADER: "wrong", "Origin": ORIGIN}):
            assert client.post(path, json=body, headers=headers).status_code == 403
    with closing(db.connect(home)) as conn:
        assert store.connections(conn) == {}
