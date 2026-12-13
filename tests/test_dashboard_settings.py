"""The settings page's routes: the mail settings with the password in the password store, a test
email, the shared things, and doctor's checks."""

import smtplib
from contextlib import closing

import pytest

from cats_eye import db, doctor, mail, paths, store
from cats_eye.dashboard.app import NOT_MAIL_SETTINGS, TOKEN_HEADER
from tests.builders import LA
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
    ):
        for headers in ({"Origin": ORIGIN}, {TOKEN_HEADER: "wrong", "Origin": ORIGIN}):
            assert client.post(path, json=body, headers=headers).status_code == 403
    assert fake_keyring.stored == {} and called == [] and saved_mail(home) is None


# ---------------------------------------------------------------- more of the same routes


def test_nothing_set_up_yet(home, fake_keyring):
    assert client_for(home).get("/api/settings").get_json() == {
        "mail": None,
        "shared": [],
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
