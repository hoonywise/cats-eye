"""The settings page's routes: the mail settings with the password in the password store, a test
email, the shared things, the stored secrets (their states read within a time limit, their values
sent one way only, the keys of a file), and doctor's checks."""

import smtplib
import sqlite3
import threading
import time
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from cats_eye import db, doctor, mail, paths, secret_files, store, stored_secrets
from cats_eye.clock import utc
from cats_eye.dashboard.app import NOT_MAIL_SETTINGS, TOKEN_HEADER
from cats_eye.model import State
from tests.builders import LA, job
from tests.cli_helpers import morning_in_the_database
from tests.conftest import RaisingKeyring
from tests.dash_helpers import ORIGIN, app_for, client_for, client_of, post
from tests.helpers import FakeSMTP

MAIL = {
    "server": "mail.example",
    "port": 587,
    "user": "",
    "from": "a@example.com",
    "to": "b@example.com, c@example.com",
    "password": "s3cret-xyz",
}


TO = ("b@example.com", "c@example.com")


def saved_mail(home):
    with closing(db.connect(home)) as conn:
        return mail.load(conn)


def dashboard_log(home):
    return (paths.logs_dir(home) / "dashboard.log").read_text(encoding="utf-8")


def set_shared(things):
    return {"kind": "set_shared", "job": "", "args": {"things": things}}


# ---------------------------------------------------------------- from the brief


def test_saving_the_mail_settings_stores_the_password_and_never_shows_it(home, fake_keyring):
    client = client_for(home)
    saved_answer = post(client, "/api/settings/mail", MAIL)
    assert saved_answer.get_json() == {
        "ok": True,
        "lines": ["Mail is set up to send from a@example.com."],
    }
    assert fake_keyring.stored[("cats-eye", "mail")] == "s3cret-xyz"
    shown = client.get("/api/settings")
    assert shown.get_json()["mail"] == {
        "server": "mail.example",
        "port": 587,
        "user": "",
        "from": "a@example.com",
        "to": "b@example.com, c@example.com",
        "password": "stored",
    }
    everything = shown.get_data(as_text=True) + client.get("/settings").get_data(as_text=True)
    log = (home / "logs" / "dashboard.log").read_text(encoding="utf-8")
    assert "s3cret-xyz" not in everything + saved_answer.get_data(as_text=True) + log
    for file in home.glob("cats-eye.db*"):  # the database and its write-ahead log
        assert b"s3cret-xyz" not in file.read_bytes()


def test_the_other_settings_can_change_without_typing_the_password_again(home, fake_keyring):
    client = client_for(home)
    post(client, "/api/settings/mail", MAIL)
    assert (
        post(client, "/api/settings/mail", {**MAIL, "port": 465, "password": ""}).status_code == 200
    )
    assert fake_keyring.stored[("cats-eye", "mail")] == "s3cret-xyz"


def test_sign_in_as_left_empty_keeps_following_send_from(home, fake_keyring):
    client = client_for(home)
    post(client, "/api/settings/mail", {**MAIL, "from": "reports@example.com"})
    shown = client.get("/api/settings").get_json()["mail"]
    assert shown["user"] == ""
    post(
        client, "/api/settings/mail", {**MAIL, "from": "alerts@example.com", "user": shown["user"]}
    )
    saved = saved_mail(home)
    assert saved is not None
    assert saved.user == "alerts@example.com"
    assert client.get("/api/settings").get_json()["mail"]["user"] == ""


def test_a_sign_in_name_that_differs_from_send_from_is_given_back_as_it_is(home, fake_keyring):
    client = client_for(home)
    post(client, "/api/settings/mail", {**MAIL, "user": "login@example.com"})
    assert client.get("/api/settings").get_json()["mail"]["user"] == "login@example.com"


def test_a_first_save_needs_a_password(home, fake_keyring):
    answer = post(client_for(home), "/api/settings/mail", {**MAIL, "password": ""})
    assert answer.status_code == 400
    assert answer.get_json() == {"error": "No password was given, so nothing was changed."}


@pytest.mark.parametrize(
    "setting, value, sentence",
    [
        ("to", "b@example.com, oops", "'oops' is not an email address, so nothing was changed."),
        (
            "from",
            "a at example.com",
            "'a at example.com' is not an email address, so nothing was changed.",
        ),
        ("to", " , ", "Give at least one address to send to."),
    ],
)
def test_an_address_that_is_not_one_is_refused_and_nothing_is_saved(
    home, fake_keyring, setting, value, sentence
):
    answer = post(client_for(home), "/api/settings/mail", {**MAIL, setting: value})
    assert answer.status_code == 400
    assert answer.get_json() == {"error": sentence}
    assert saved_mail(home) is None and fake_keyring.stored == {}


def test_a_password_store_that_cannot_be_used_is_said_safely(home, failing_keyring):
    answer = post(client_for(home), "/api/settings/mail", MAIL)
    assert answer.status_code == 400
    assert answer.get_json() == {
        "error": "The password was not saved: the password store failed: KeyringError."
    }
    assert saved_mail(home) is None


def test_an_unexpected_error_from_the_password_store_names_only_its_class(home, raising_keyring):
    answer = post(client_for(home), "/api/settings/mail", MAIL)
    assert answer.status_code == 400
    assert answer.get_json() == {
        "error": "The password was not saved: the password store failed: Exception."
    }
    log = dashboard_log(home)
    assert "the password store failed: Exception" in log
    for said in (answer.get_data(as_text=True), log):
        assert RaisingKeyring.SAID not in said and "CredWrite" not in said
        assert "s3cret-xyz" not in said
    assert saved_mail(home) is None


def test_send_a_test(home, fake_keyring, monkeypatch):
    server = FakeSMTP()
    monkeypatch.setattr("smtplib.SMTP", server.factory)  # no real server is reached
    client = client_for(home)
    assert post(client, "/api/settings/mail/test", {}).get_json() == {
        "ok": False,
        "lines": ["Not sent: mail is not set up."],
    }
    assert server.calls == []
    post(client, "/api/settings/mail", MAIL)
    answer = post(client, "/api/settings/mail/test", {})
    assert answer.get_json() == {
        "ok": True,
        "lines": ["Sent a test email to b@example.com, c@example.com."],
    }
    assert server.address == ("mail.example", 587)
    assert server.sent is not None and server.sent["Subject"] == "cats-eye: test"


def test_a_test_send_says_which_recipient_was_refused(home, fake_keyring, monkeypatch):
    server = FakeSMTP()
    server.refused = {"c@example.com": (550, b"relay denied")}
    monkeypatch.setattr("smtplib.SMTP", server.factory)
    client = client_for(home)
    post(client, "/api/settings/mail", MAIL)
    assert post(client, "/api/settings/mail/test", {}).get_json() == {
        "ok": False,
        "lines": ["Sent to b@example.com. The mail server refused c@example.com (code 550)."],
    }


def test_the_checks_are_doctors_own_words(home, fake_keyring):
    commands: list[list[str]] = []
    returned: list[doctor.Result] = []

    def run(args):
        commands.append(list(args))
        return 1, b""

    def checks(given_home, clock):
        found = doctor.checks(
            given_home, clock, tz=LA, run=run, platform="win32", smtp=FakeSMTP().factory
        )
        returned.extend(found)
        return found

    app = app_for(home)
    assert app.config["CHECKS"] is doctor.checks
    app.config["CHECKS"] = checks
    answer = post(client_of(app), "/api/settings/checks", {})
    assert answer.status_code == 200
    assert answer.get_json() == {
        "checks": [{"level": result.level, "text": result.text} for result in returned]
    }
    assert {result.level for result in returned} == {"ok", "warn", "fail"}
    assert commands != []  # doctor's commands went to the stand-in


def test_shared_things_and_who_uses_them(home, fake_keyring):
    with closing(morning_in_the_database(home)) as conn:
        store.replace_shared(conn, {"bi-token": "BI token", "spare": None})
    assert client_for(home).get("/api/settings").get_json()["shared"] == [
        {"key": "bi-token", "name": "BI token", "used_by": ["Publish", "Refresh"]},
        {"key": "spare", "name": None, "used_by": []},
    ]


def test_removing_a_shared_thing_in_use_is_refused(home, request):
    conn = morning_in_the_database(home)
    request.addfinalizer(conn.close)
    store.replace_shared(conn, {"bi-token": None, "spare": None})
    client = client_for(home)
    body = set_shared({"spare": None})
    refusal = '"bi-token" is shared by Publish, Refresh; change those jobs first'
    assert post(client, "/api/preview", body).get_json() == {
        "refusal": refusal,
        "mistakes": [refusal],
        "lines": [],
    }
    assert post(client, "/api/requests", body).get_json() == {
        "outcome": "refused",
        "lines": [f"Not done: {refusal}."],
    }
    assert store.shared(conn) == {"bi-token": None, "spare": None}


def test_the_settings_routes_need_the_token(home, fake_keyring):
    called = []
    app = app_for(home)
    app.config["CHECKS"] = lambda *given: called.append(given) or []
    client = client_of(app)
    for path, body in (
        ("/api/settings/mail", MAIL),
        ("/api/settings/mail/test", {}),
        ("/api/settings/checks", {}),
        ("/api/settings/secrets/preview", {"act": "set", "name": "report-token"}),
        ("/api/settings/secrets", {"act": "set", "name": "report-token", "value": "tok-123"}),
        ("/api/settings/secrets/keys", {"path": "/x/.env"}),
    ):
        for headers in ({"Origin": ORIGIN}, {TOKEN_HEADER: "wrong", "Origin": ORIGIN}):
            assert client.post(path, json=body, headers=headers).status_code == 403
    assert fake_keyring.stored == {} and called == [] and saved_mail(home) is None


# ---------------------------------------------------------------- more of the same routes


def test_nothing_set_up_yet(home, fake_keyring):
    assert client_for(home).get("/api/settings").get_json() == {
        "mail": None,
        "shared": [],
        "secrets": [],
        "connections": [],
        "address": "http://127.0.0.1:2287",
    }


def test_a_password_that_cannot_be_checked_is_said_so(home, raising_keyring):
    with closing(db.connect(home)) as conn:
        mail.save(conn, mail.Settings("mail.example", 587, "a@example.com", "a@example.com", TO))
    client = client_for(home)
    why = "the password store failed: Exception"
    assert client.get("/api/settings").get_json()["mail"]["password"] == (
        f"cannot be checked ({why})"
    )
    answer = post(client, "/api/settings/mail", {**MAIL, "port": 465, "password": ""})
    assert answer.status_code == 400
    assert answer.get_json() == {
        "error": f"The stored password cannot be checked ({why}), so nothing was changed."
    }
    assert saved_mail(home).port == 587  # type: ignore[union-attr]
    assert RaisingKeyring.SAID not in dashboard_log(home)


@pytest.mark.parametrize(
    "body, sentence",
    [
        ({**MAIL, "port": "587"}, "The port must be a number from 1 to 65535."),
        ({**MAIL, "port": 0}, "The port must be a number from 1 to 65535."),
        ({**MAIL, "port": True}, "The port must be a number from 1 to 65535."),
        ({**MAIL, "server": " "}, "Give the name of the mail server."),
        ({**MAIL, "server": None}, NOT_MAIL_SETTINGS),
        ({k: v for k, v in MAIL.items() if k != "to"}, NOT_MAIL_SETTINGS),
        ({**MAIL, "extra": 1}, NOT_MAIL_SETTINGS),
        ([MAIL], NOT_MAIL_SETTINGS),
    ],
)
def test_mail_settings_of_the_wrong_shape_are_refused(home, fake_keyring, body, sentence):
    answer = post(client_for(home), "/api/settings/mail", body)
    assert answer.status_code == 400
    assert answer.get_json() == {"error": sentence}
    assert saved_mail(home) is None and fake_keyring.stored == {}


def test_a_test_that_fails_says_why_safely(home, fake_keyring, monkeypatch):
    server = FakeSMTP(login_error=smtplib.SMTPAuthenticationError(535, b"no, s3cret-xyz"))
    monkeypatch.setattr("smtplib.SMTP", server.factory)
    client = client_for(home)
    post(client, "/api/settings/mail", MAIL)
    answer = post(client, "/api/settings/mail/test", {})
    reason = "Not sent: the mail server refused the sign-in (code 535)."
    assert answer.get_json() == {"ok": False, "lines": [reason]}
    log = dashboard_log(home)
    assert "the mail server refused the sign-in (code 535)" in log and "s3cret-xyz" not in log


def test_a_shared_thing_is_renamed_through_the_rules(home, request):
    conn = morning_in_the_database(home)
    request.addfinalizer(conn.close)
    store.replace_shared(conn, {"bi-token": "BI token", "spare": None})
    client = client_for(home)
    body = set_shared({"bi-token": "BI token", "spare": "Spare seat"})
    assert post(client, "/api/preview", body).get_json() == {
        "refusal": None,
        "mistakes": [],
        "lines": ["The shared things will be saved.", "spare will be renamed Spare seat."],
    }
    assert post(client, "/api/requests", body).get_json() == {
        "outcome": "done",
        "lines": ["The shared things are saved."],
    }
    assert store.shared(conn) == {"bi-token": "BI token", "spare": "Spare seat"}


def test_saving_shared_things_that_are_already_so_says_nothing_was_changed(home, request):
    conn = morning_in_the_database(home)
    request.addfinalizer(conn.close)
    store.replace_shared(conn, {"bi-token": "BI token", "spare": None})
    client = client_for(home)
    body = set_shared({"spare": None, "bi-token": "BI token"})
    assert post(client, "/api/preview", body).get_json()["lines"] == ["Nothing would change."]
    assert post(client, "/api/requests", body).get_json() == {
        "outcome": "done",
        "lines": ["Nothing was changed."],
    }
    assert store.shared(conn) == {"bi-token": "BI token", "spare": None}


def test_shared_things_sent_with_no_table_are_refused_not_a_server_error(home, request):
    conn = morning_in_the_database(home)
    request.addfinalizer(conn.close)
    store.replace_shared(conn, {"bi-token": "BI token"})
    body = {"kind": "set_shared", "job": "", "args": {}}
    answer = post(client_for(home), "/api/requests", body)
    assert answer.status_code == 200
    assert answer.get_json() == {
        "outcome": "refused",
        "lines": ["Not done: the request has no shared things."],
    }
    assert store.shared(conn) == {"bi-token": "BI token"}


def test_the_shared_things_are_sent_as_an_object(home):
    morning_in_the_database(home).close()
    answer = post(client_for(home), "/api/preview", set_shared(["bi-token"]))
    assert answer.status_code == 400
    assert answer.get_json() == {"error": "things must be an object."}


def test_the_page_shows_where_the_dashboard_is_and_no_password(home, fake_keyring):
    client = client_for(home)
    post(client, "/api/settings/mail", MAIL)
    page = client.get("/settings")
    assert page.status_code == 200
    text = page.get_data(as_text=True)
    assert "http://127.0.0.1:2287" in text and "s3cret-xyz" not in text
    assert 'href="/settings"' in client.get("/").get_data(as_text=True)


# ---------------------------------------------------------------- stored secrets

SECRETS = "/api/settings/secrets"
NOT_A_CHANGE = {"error": "That is not a stored secret change."}


def secrets_of(client):
    return client.get("/api/settings").get_json()["secrets"]


def env_file(tmp_path: Path, text: str = "A=one-value\nB=two-value\n") -> Path:
    path = tmp_path / "reports" / ".env"
    path.parent.mkdir()
    path.write_text(text, encoding="utf-8")
    return path


def test_a_secret_kept_from_the_page_is_never_sent_back_or_logged(home, fake_keyring):
    client = client_for(home)
    body = {"act": "set", "name": "report-token", "value": "tok-123"}
    assert post(client, SECRETS, body).get_json() == {
        "outcome": "done",
        "lines": ["report-token is added."],
    }
    document = client.get("/api/settings")
    assert document.get_json()["secrets"] == [
        {
            "name": "report-token",
            "kept": "stored",
            "file": None,
            "key": None,
            "found": None,
            "used_by": [],
        }
    ]
    assert "tok-123" not in document.get_data(as_text=True)
    assert "tok-123" not in dashboard_log(home)
    with closing(db.connect(home)) as conn:
        requests = conn.execute("SELECT * FROM requests").fetchall()
    assert "tok-123" not in repr([tuple(row) for row in requests])
    for path in home.glob("cats-eye.db*"):
        assert b"tok-123" not in path.read_bytes(), path.name


def test_the_preview_never_needs_the_value(home, fake_keyring):
    answer = post(
        client_for(home),
        SECRETS + "/preview",
        {"act": "set", "name": "report-token", "has_value": True},
    )
    assert answer.get_json() == {
        "refusal": None,
        "lines": ["report-token will be added, with a kept copy."],
    }
    assert fake_keyring.stored == {}


def test_a_preview_that_holds_a_value_is_not_a_change(home, fake_keyring):
    body = {"act": "set", "name": "report-token", "value": "tok-123"}
    answer = post(client_for(home), SECRETS + "/preview", body)
    assert answer.status_code == 400 and answer.get_json() == NOT_A_CHANGE
    assert "tok-123" not in dashboard_log(home)


def test_a_refused_change_is_said(home, fake_keyring):
    client = client_for(home)
    post(client, SECRETS, {"act": "set", "name": "report-token", "value": "tok-123"})
    now = utc(2026, 12, 13, 16)
    used = job("report", name="Report refresh", secrets={"REPORT_TOKEN": "report-token"})
    with closing(db.connect(home)) as conn, db.transaction(conn):
        empty = State({}, (), (), now, now)
        store.save_state(conn, empty, State({used.key: used}, (), (), now, now), now)
    reason = '"report-token" is used by Report refresh; change that job first'
    body = {"act": "remove", "name": "report-token"}
    assert post(client, SECRETS + "/preview", body).get_json() == {"refusal": reason, "lines": []}
    assert post(client, SECRETS, body).get_json() == {
        "outcome": "refused",
        "lines": [f"Not done: {reason}."],
    }
    (one,) = secrets_of(client)
    assert one["name"] == "report-token" and one["used_by"] == ["Report refresh"]


def test_a_secret_a_connection_names_is_used_by_that_connection(home, fake_keyring, tmp_path):
    """Not "No job uses it": removing it is refused while the connection names it."""
    from cats_eye.connections import Connection

    path = env_file(tmp_path, "WH_PASSWORD=x\n")
    with closing(db.connect(home)) as conn:
        secret = stored_secrets.Secret("warehouse-password", False, str(path), "WH_PASSWORD")
        store.put_stored_secret(conn, secret)
        c = Connection("warehouse", "oracle", password="warehouse-password", tns="WH")
        store.put_connection(conn, c)
    (one,) = secrets_of(client_for(home))
    assert one["name"] == "warehouse-password"
    assert one["used_by"] == ["the database connection warehouse"]


def test_a_set_that_gives_no_value_is_refused_not_an_error(home, fake_keyring):
    body = {"act": "set", "name": "report-token", "value": "  "}
    assert post(client_for(home), SECRETS, body).get_json() == {
        "outcome": "refused",
        "lines": ["Not done: no value was given."],
    }


def test_each_state_of_a_secret_is_read_on_its_own(home, fake_keyring, tmp_path):
    path = env_file(tmp_path, "TOKEN=tok-123\n")
    client = client_for(home)
    body = {"act": "set", "name": "report-token", "value": "v-1", "file": str(path), "key": "NOPE"}
    assert post(client, SECRETS, body).get_json()["outcome"] == "done"
    (one,) = secrets_of(client)
    assert one["kept"] == "stored"  # the kept copy does not hide the file's state
    assert one["file"] == str(path) and one["key"] == "NOPE"
    assert one["found"] == "the file has no key NOPE"
    fake_keyring.stored.clear()
    assert secrets_of(client)[0]["kept"] == "missing"


def test_a_store_that_fails_is_said_in_the_document(home, fake_keyring, request):
    client = client_for(home)
    post(client, SECRETS, {"act": "set", "name": "report-token", "value": "tok-123"})
    request.getfixturevalue("failing_keyring")
    assert secrets_of(client)[0]["kept"] == (
        "cannot be read (the password store failed: KeyringError)"
    )


def test_the_keys_route_lists_names_only(home, tmp_path):
    answer = post(client_for(home), SECRETS + "/keys", {"path": str(env_file(tmp_path))})
    assert answer.status_code == 200
    assert answer.get_json() == {"keys": ["A", "B"]}
    assert "one-value" not in answer.get_data(as_text=True)


def test_the_keys_route_takes_a_quoted_path(home, tmp_path):
    path = env_file(tmp_path)
    answer = post(client_for(home), SECRETS + "/keys", {"path": f' "{path}" '})
    assert answer.get_json() == {"keys": ["A", "B"]}


def test_the_keys_route_wants_a_full_path(home):
    answer = post(client_for(home), SECRETS + "/keys", {"path": "reports/.env"})
    assert answer.status_code == 400
    assert answer.get_json() == {
        "error": "The keys cannot be read: the file must be given as a full path."
    }


def test_the_keys_route_says_a_file_problem_in_its_words(home, tmp_path):
    answer = post(client_for(home), SECRETS + "/keys", {"path": str(tmp_path / "none.env")})
    assert answer.status_code == 400
    error = answer.get_json()["error"]
    assert error.startswith("The keys cannot be read: the file ") and error.endswith(".")


def test_the_keys_route_names_any_other_failure_by_its_kind_only(home, monkeypatch):
    def broken(path):
        raise RecursionError("one-value is too deep")

    monkeypatch.setattr("cats_eye.secret_files.keys", broken)
    answer = post(client_for(home), SECRETS + "/keys", {"path": str(Path.home() / "x.env")})
    assert answer.status_code == 400
    assert answer.get_json() == {"error": "The keys cannot be read: RecursionError."}
    assert "one-value" not in dashboard_log(home)


@pytest.mark.parametrize("body", [{"path": None}, {"path": 3}, {"path": ["x"]}, {}, ["/x/.env"]])
def test_the_keys_route_wants_a_path_that_is_text(home, body):
    answer = post(client_for(home), SECRETS + "/keys", body)
    assert answer.status_code == 400
    assert answer.get_json() == {"error": "The keys cannot be read: no path was given."}


BAD_BODIES = [
    [{"act": "set", "name": "report-token"}],
    "set",
    {"act": "unknown", "name": "report-token"},
    {"act": 3, "name": "report-token"},
    {"name": "report-token"},
    {"act": "set"},
    {"act": "set", "name": 3},
    {"act": "set", "name": "report-token", "value": 5},
    {"act": "set", "name": "report-token", "file": ["x"]},
    {"act": "set", "name": "report-token", "key": 1},
    {"act": "set", "name": "report-token", "has_value": "yes"},
]


@pytest.mark.parametrize("path", [SECRETS, SECRETS + "/preview"])
@pytest.mark.parametrize("body", BAD_BODIES)
def test_a_body_of_the_wrong_shape_is_not_a_change(home, fake_keyring, path, body):
    answer = post(client_for(home), path, body)
    assert answer.status_code == 400 and answer.get_json() == NOT_A_CHANGE
    assert fake_keyring.stored == {}


def test_a_null_field_is_the_same_as_a_missing_one(home, fake_keyring):
    body = {"act": "set", "name": "report-token", "value": "tok-123", "file": None, "key": None}
    assert post(client_for(home), SECRETS, body).get_json()["outcome"] == "done"


def test_a_failure_while_changing_logs_no_value(home, fake_keyring, monkeypatch):
    def broken(conn, act):
        raise RuntimeError("tok-123 leaked")

    monkeypatch.setattr(stored_secrets, "change", broken)
    body = {"act": "set", "name": "report-token", "value": "tok-123"}
    assert post(client_for(home), SECRETS, body).status_code == 500
    assert "tok-123" not in dashboard_log(home)


# ---------------------------------------------------------------- states that do not answer

SHORT_S = 0.05  # the time limit these tests give the settings document


@pytest.mark.parametrize(
    "reader, keep, field, late, answered",
    [
        ("kept_state", True, "kept", "did not answer within 0.05 seconds", "stored"),
        ("file_state", False, "found", "the file did not answer within 0.05 seconds", "found"),
    ],
)
def test_a_state_that_does_not_answer_is_said_and_read_only_once(
    home, fake_keyring, monkeypatch, tmp_path, reader, keep, field, late, answered
):
    """A file on a share that does not answer, or a password store waiting on a dialog: the
    document answers within its time limit all the same, and asking again while that read still
    hangs starts no second read, so a page that keeps asking never ties up more threads."""
    file = None if keep else str(tmp_path / "reports" / ".env")
    with closing(db.connect(home)) as conn:
        store.put_stored_secret(
            conn, stored_secrets.Secret("report-token", keep, file, None if keep else "TOKEN")
        )
    release = threading.Event()
    reads: list[str] = []

    def hangs(secret):
        reads.append(secret.name)
        release.wait(30)  # bounded, so a failing test never hangs the run
        return answered

    monkeypatch.setattr(stored_secrets, reader, hangs)
    app = app_for(home)
    assert app.config["SECRET_STATES_WAIT_S"] == 5
    app.config["SECRET_STATES_WAIT_S"] = SHORT_S
    client = client_of(app)
    try:
        for _ in range(2):
            began = time.monotonic()
            (one,) = secrets_of(client)
            assert time.monotonic() - began < 5
            assert one[field] == late
        assert reads == ["report-token"]  # the second document started no second read
    finally:
        release.set()
    app.config["SECRET_STATES_WAIT_S"] = 5
    assert secrets_of(client)[0][field] == answered


def test_a_changed_file_is_read_while_a_read_of_the_old_one_still_hangs(
    home, fake_keyring, monkeypatch, tmp_path
):
    """The file was changed because a read of the old one hangs: the new one is read on its own,
    and the old read is left to end, not started again."""
    old, new = str(tmp_path / "old.env"), str(tmp_path / "new.env")
    with closing(db.connect(home)) as conn:
        store.put_stored_secret(conn, stored_secrets.Secret("report-token", False, old, "TOKEN"))
    release = threading.Event()
    reads: list[str | None] = []

    def hangs_on_the_old_one(secret):
        reads.append(secret.file)
        if secret.file == old:
            release.wait(30)
        return "found"

    monkeypatch.setattr(stored_secrets, "file_state", hangs_on_the_old_one)
    app = app_for(home)
    app.config["SECRET_STATES_WAIT_S"] = SHORT_S
    client = client_of(app)
    try:
        assert secrets_of(client)[0]["found"] == "the file did not answer within 0.05 seconds"
        with closing(db.connect(home)) as conn:
            store.put_stored_secret(
                conn, stored_secrets.Secret("report-token", False, new, "TOKEN")
            )
        app.config["SECRET_STATES_WAIT_S"] = 5
        assert secrets_of(client)[0]["found"] == "found"
        assert reads == [old, new]
    finally:
        release.set()


def test_a_kept_copy_read_that_hangs_is_not_started_again_when_the_file_changes(
    home, fake_keyring, monkeypatch, tmp_path
):
    """The kept copy is the same copy whatever the file: its read under way is waited for."""
    with closing(db.connect(home)) as conn:
        secret = stored_secrets.Secret("report-token", True, str(tmp_path / "old.env"), "TOKEN")
        store.put_stored_secret(conn, secret)
    release = threading.Event()
    reads: list[str] = []

    def hangs(secret):
        reads.append(secret.name)
        release.wait(30)
        return "stored"

    monkeypatch.setattr(stored_secrets, "kept_state", hangs)
    app = app_for(home)
    app.config["SECRET_STATES_WAIT_S"] = SHORT_S
    client = client_of(app)
    try:
        assert secrets_of(client)[0]["kept"] == "did not answer within 0.05 seconds"
        with closing(db.connect(home)) as conn:
            store.put_stored_secret(conn, replace(secret, file=str(tmp_path / "new.env")))
        assert secrets_of(client)[0]["kept"] == "did not answer within 0.05 seconds"
        assert reads == ["report-token"]
    finally:
        release.set()


def test_a_read_whose_thread_cannot_start_is_said_and_tried_again(
    home, fake_keyring, monkeypatch, tmp_path
):
    """A PC out of threads: the document still answers, naming the kind of error, and the next
    one reads the state again."""
    path = env_file(tmp_path, "TOKEN=tok-123\n")
    with closing(db.connect(home)) as conn:
        store.put_stored_secret(
            conn, stored_secrets.Secret("report-token", False, str(path), "TOKEN")
        )
    client = client_for(home)
    real_start = threading.Thread.start

    def cannot_start(thread):
        if thread.name == "secret-state":
            raise RuntimeError("can't start new thread")
        real_start(thread)

    monkeypatch.setattr(threading.Thread, "start", cannot_start)
    answer = client.get("/api/settings")
    assert answer.status_code == 200
    assert answer.get_json()["secrets"][0]["found"] == "the file cannot be read: RuntimeError"
    monkeypatch.setattr(threading.Thread, "start", real_start)
    assert secrets_of(client)[0]["found"] == "found"


def test_the_keys_of_a_file_that_does_not_answer_are_said_not_to_and_read_only_once(
    home, monkeypatch, tmp_path
):
    """A file on a share that does not answer: the keys route answers within the time limit, and
    asking again while the read hangs starts no second read, so it never ties up more threads."""
    release = threading.Event()
    reads: list[str] = []

    def hangs(path):
        reads.append(path)
        release.wait(30)
        return ["A"]

    monkeypatch.setattr("cats_eye.secret_files.keys", hangs)
    app = app_for(home)
    app.config["SECRET_STATES_WAIT_S"] = SHORT_S
    client = client_of(app)
    path = str(tmp_path / "reports" / ".env")
    try:
        for typed in (path, f' "{path}" '):  # the same file, however it is pasted
            began = time.monotonic()
            answer = post(client, SECRETS + "/keys", {"path": typed})
            assert time.monotonic() - began < 5
            assert answer.status_code == 400
            assert answer.get_json() == {
                "error": "The keys cannot be read: the file did not answer within 0.05 seconds."
            }
        assert reads == [path]
    finally:
        release.set()
    app.config["SECRET_STATES_WAIT_S"] = 5
    assert post(client, SECRETS + "/keys", {"path": path}).get_json() == {"keys": ["A"]}


def test_the_keys_route_refuses_a_file_too_large_to_hold_keys(home, tmp_path):
    path = env_file(tmp_path, "A=1\n" + "#" * secret_files.MAX_FILE_BYTES)
    answer = post(client_for(home), SECRETS + "/keys", {"path": str(path)})
    assert answer.status_code == 400
    assert answer.get_json() == {
        "error": "The keys cannot be read: the file is too large to read (over 1 MB)."
    }


def test_the_states_of_many_secrets_share_one_time_limit(home, fake_keyring, monkeypatch, tmp_path):
    """Each secret's file is read at the same time as the others: three that hang take one time
    limit, not three."""
    with closing(db.connect(home)) as conn:
        for name in ("report-token", "export-key", "mail-token"):
            secret = stored_secrets.Secret(name, False, str(tmp_path / f"{name}.env"), "TOKEN")
            store.put_stored_secret(conn, secret)
    release = threading.Event()
    monkeypatch.setattr(stored_secrets, "file_state", lambda secret: release.wait(30) and "found")
    app = app_for(home)
    app.config["SECRET_STATES_WAIT_S"] = 1
    client = client_of(app)
    try:
        began = time.monotonic()
        found = [one["found"] for one in secrets_of(client)]
        assert time.monotonic() - began < 2.5  # one after another would take 3
        assert found == ["the file did not answer within 1 second"] * 3
    finally:
        release.set()


def test_the_mail_form_that_fails_to_save_keeps_the_old_password(
    home, fake_keyring, monkeypatch: pytest.MonkeyPatch
):
    client = client_for(home)
    assert post(client, "/api/settings/mail", MAIL).status_code == 200
    real = store.set_setting

    def refuse(conn, key, value):
        if key == "mail.to":
            raise sqlite3.OperationalError("database is locked")
        real(conn, key, value)

    monkeypatch.setattr(store, "set_setting", refuse)
    client.application.testing = False  # the failure is answered, not raised into the test
    post(client, "/api/settings/mail", {**MAIL, "server": "other.example", "password": "new-pw"})
    monkeypatch.undo()
    assert fake_keyring.stored[("cats-eye", "mail")] == "s3cret-xyz"
    kept = saved_mail(home)
    assert kept is not None and kept.server == "mail.example"
