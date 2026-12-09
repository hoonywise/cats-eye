import io
import smtplib
import sqlite3
from pathlib import Path

import pytest

from cats_eye import cli, db, mail, secrets, store
from tests.conftest import FakeKeyring
from tests.helpers import FakeSMTP

GMAIL = mail.Settings(
    "smtp.gmail.com", 587, "reports@example.com", "reports@example.com", ("pat@example.com",)
)
SET_GMAIL = [
    "mail",
    "set",
    "--server",
    "smtp.gmail.com",
    "--port",
    "587",
    "--user",
    "reports@example.com",
    "--from",
    "reports@example.com",
    "--to",
    "pat@example.com",
]


def set_up_mail(home: Path, monkeypatch: pytest.MonkeyPatch) -> sqlite3.Connection:
    conn = db.connect(home)
    monkeypatch.setattr("sys.stdin", io.StringIO("app-password\n"))
    code = cli.main(["--home", str(home), *SET_GMAIL, "--password-stdin"])
    assert code == 0
    return conn


def test_it_signs_in_only_after_the_connection_is_protected():
    server = FakeSMTP()
    mail.send(GMAIL, "app-password", "subject", "body", smtp=server.factory)
    assert server.address == ("smtp.gmail.com", 587)
    assert server.calls == ["starttls", "login reports@example.com", "send_message", "quit"]
    assert server.sent is not None
    assert (server.sent["From"], server.sent["To"], server.sent["Subject"]) == (
        "reports@example.com",
        "pat@example.com",
        "subject",
    )


def test_every_recipient_is_addressed():
    server = FakeSMTP()
    two = mail.Settings("s", 25, "u", "me@example.com", ("a@example.com", "b@example.com"))
    mail.send(two, "pw", "subject", "body", smtp=server.factory)
    assert server.sent is not None
    assert server.sent["To"] == "a@example.com, b@example.com"


def test_a_failed_sign_in_never_says_the_password():
    server = FakeSMTP(smtplib.SMTPAuthenticationError(535, b"rejected app-password for you"))
    with pytest.raises(mail.SendFailed) as failure:
        mail.send(GMAIL, "app-password", "s", "b", smtp=server.factory)
    assert "app-password" not in str(failure.value) and "535" in str(failure.value)
    assert failure.value.__cause__ is None and failure.value.__suppress_context__
    assert "send_message" not in server.calls and server.calls[-1] == "quit"


def test_the_password_in_its_encoded_form_is_not_said_either():
    import base64

    encoded = base64.b64encode(b"\0reports@example.com\0app-password").decode()
    server = FakeSMTP(smtplib.SMTPException(f"echoed {encoded}"))
    with pytest.raises(mail.SendFailed) as failure:
        mail.send(GMAIL, "app-password", "s", "b", smtp=server.factory)
    assert encoded not in str(failure.value)


def test_an_unreachable_server_is_a_plain_reason():
    def refuse(server: str, port: int, timeout: float | None = None) -> FakeSMTP:
        raise OSError("no route to the mail server")

    with pytest.raises(mail.SendFailed, match="no route to the mail server"):
        mail.send(GMAIL, "pw", "s", "b", smtp=refuse)


def test_settings_round_trip_in_the_database(home: Path):
    conn = db.connect(home)
    assert mail.load(conn) is None
    mail.save(conn, GMAIL)
    assert mail.load(conn) == GMAIL
    assert store.get_setting(conn, "mail.to") == "pat@example.com"


@pytest.mark.parametrize("missing", ["mail.server", "mail.port", "mail.sender", "mail.to"])
def test_settings_without_a_required_part_are_not_mail_settings(home: Path, missing: str):
    conn = db.connect(home)
    mail.save(conn, GMAIL)
    store.set_setting(conn, missing, None)
    assert mail.load(conn) is None


def test_the_sign_in_name_falls_back_to_the_sender(home: Path):
    conn = db.connect(home)
    mail.save(conn, GMAIL)
    store.set_setting(conn, "mail.user", None)
    loaded = mail.load(conn)
    assert loaded is not None and loaded.user == "reports@example.com"


def test_send_now_needs_settings_and_a_password(home: Path, fake_keyring: FakeKeyring):
    conn = db.connect(home)
    with pytest.raises(mail.NotSetUp, match="^mail is not set up$"):
        mail.send_now(conn, "s", "b", smtp=FakeSMTP().factory)
    mail.save(conn, GMAIL)
    with pytest.raises(mail.NotSetUp, match="^mail is not set up$"):
        mail.send_now(conn, "s", "b", smtp=FakeSMTP().factory)


def test_send_now_uses_the_stored_password(home: Path, fake_keyring: FakeKeyring):
    conn = db.connect(home)
    mail.save(conn, GMAIL)
    secrets.put("mail", "app-password")
    server = FakeSMTP()
    mail.send_now(conn, "s", "b", smtp=server.factory)
    assert "send_message" in server.calls


def test_the_password_is_never_in_the_database(
    home: Path, fake_keyring: FakeKeyring, monkeypatch: pytest.MonkeyPatch
):
    conn = set_up_mail(home, monkeypatch)
    assert mail.load(conn) == GMAIL and secrets.get("mail") == "app-password"
    assert "app-password" not in "\n".join(conn.iterdump())


def test_mail_set_asks_without_showing_when_not_told_otherwise(
    home: Path,
    fake_keyring: FakeKeyring,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    prompts: list[str] = []
    monkeypatch.setattr("getpass.getpass", lambda prompt="": prompts.append(prompt) or "typed-pw")
    code = cli.main(["--home", str(home), *SET_GMAIL])
    out = capsys.readouterr()
    assert code == 0 and secrets.get("mail") == "typed-pw" and len(prompts) == 1
    assert "typed-pw" not in out.out + out.err
    assert "reports@example.com" in out.out


def test_mail_set_defaults_and_several_recipients(
    home: Path, fake_keyring: FakeKeyring, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr("sys.stdin", io.StringIO("pw\n"))
    args = ["mail", "set", "--server", "smtp.example.com", "--from", "me@example.com"]
    code = cli.main(
        ["--home", str(home), *args, "--to", "a@example.com, b@example.com", "--password-stdin"]
    )
    assert code == 0
    assert mail.load(db.connect(home)) == mail.Settings(
        "smtp.example.com",
        587,
        "me@example.com",
        "me@example.com",
        ("a@example.com", "b@example.com"),
    )


def test_mail_set_refuses_an_empty_password_and_keeps_the_old_settings(
    home: Path,
    fake_keyring: FakeKeyring,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    conn = set_up_mail(home, monkeypatch)
    monkeypatch.setattr("sys.stdin", io.StringIO("\n"))
    other = ["mail", "set", "--server", "other.example.com", "--from", "x@example.com"]
    code = cli.main(["--home", str(home), *other, "--to", "y@example.com", "--password-stdin"])
    assert code == 1 and "password" in capsys.readouterr().err
    assert mail.load(conn) == GMAIL and secrets.get("mail") == "app-password"


def test_mail_set_says_when_the_password_store_fails(
    home: Path,
    failing_keyring: object,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    monkeypatch.setattr("sys.stdin", io.StringIO("app-password\n"))
    code = cli.main(["--home", str(home), *SET_GMAIL, "--password-stdin"])
    out = capsys.readouterr()
    assert code == 1 and "password store" in out.err and "app-password" not in out.out + out.err
    assert mail.load(db.connect(home)) is None


def test_mail_show_never_prints_the_password(
    home: Path,
    fake_keyring: FakeKeyring,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    set_up_mail(home, monkeypatch)
    capsys.readouterr()
    code = cli.main(["--home", str(home), "mail", "show"])
    out = capsys.readouterr().out
    assert code == 0 and "smtp.gmail.com" in out and "password: stored" in out
    assert "app-password" not in out


def test_mail_show_says_when_no_password_is_stored(
    home: Path, fake_keyring: FakeKeyring, capsys: pytest.CaptureFixture[str]
):
    mail.save(db.connect(home), GMAIL)
    assert cli.main(["--home", str(home), "mail", "show"]) == 0
    assert "password: not stored" in capsys.readouterr().out


def test_mail_show_with_nothing_set_up(
    home: Path, fake_keyring: FakeKeyring, capsys: pytest.CaptureFixture[str]
):
    assert cli.main(["--home", str(home), "mail", "show"]) == 1
    assert "not set up" in capsys.readouterr().out


def test_mail_test_sends_one_test_email(
    home: Path,
    fake_keyring: FakeKeyring,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    set_up_mail(home, monkeypatch)
    server = FakeSMTP()
    monkeypatch.setattr("smtplib.SMTP", server.factory)
    capsys.readouterr()
    code = cli.main(["--home", str(home), "mail", "test"])
    assert code == 0
    assert capsys.readouterr().out.strip() == "Sent a test email to pat@example.com."
    assert server.sent is not None
    assert server.sent["Subject"] == "cats-eye: test"
    assert server.sent.get_content().strip() == "This is a test from cats-eye."


def test_mail_test_says_why_it_was_not_sent(
    home: Path,
    fake_keyring: FakeKeyring,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    set_up_mail(home, monkeypatch)
    server = FakeSMTP(smtplib.SMTPAuthenticationError(535, b"no, app-password"))
    monkeypatch.setattr("smtplib.SMTP", server.factory)
    capsys.readouterr()
    code = cli.main(["--home", str(home), "mail", "test"])
    out = capsys.readouterr()
    assert code == 1 and out.out.startswith("Not sent: ") and out.out.rstrip().endswith(".")
    assert "app-password" not in out.out + out.err


def test_mail_test_with_nothing_set_up(
    home: Path, fake_keyring: FakeKeyring, capsys: pytest.CaptureFixture[str]
):
    assert cli.main(["--home", str(home), "mail", "test"]) == 1
    assert capsys.readouterr().out.strip() == "Not sent: mail is not set up."
