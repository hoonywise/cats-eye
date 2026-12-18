import base64
import io
import logging
import smtplib
import sqlite3
import ssl
from pathlib import Path

import pytest

from cats_eye import alerts, cli, db, mail, secrets, store
from tests.builders import local
from tests.conftest import FakeKeyring, RaisingKeyring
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


PASSWORDS = ["plain-pw-1", "q\"uo'te\\back-2", "p\u00e4ssw\u00f6rd-\u65e5\u672c"]


def _leaks(password: str, text: str) -> list[str]:
    forms = [password, base64.b64encode(password.encode()).decode()]
    forms += [c for c in password if ord(c) > 127]
    return [form for form in forms if form in text]


def _failing_server(password: str, how: str) -> FakeSMTP:
    echo = f"{password} {base64.b64encode(password.encode()).decode()} {password!r}"
    server = FakeSMTP()
    if how == "refused":
        server.login_error = smtplib.SMTPAuthenticationError(535, echo.encode())
    elif how == "unicode":
        server.login_error = UnicodeEncodeError("ascii", password, 1, 2, echo)
    elif how == "other-login":
        server.login_error = OSError(echo)
    elif how == "tls":
        server.starttls_error = smtplib.SMTPException(echo)
    else:
        server.send_error = smtplib.SMTPDataError(554, echo.encode())
    return server


HOWS = ["refused", "unicode", "other-login", "tls", "send"]


@pytest.mark.parametrize("password", PASSWORDS)
@pytest.mark.parametrize("how", HOWS)
def test_no_error_text_can_hold_the_password(password: str, how: str):
    server = _failing_server(password, how)
    with pytest.raises(mail.SendFailed) as failure:
        mail.send(GMAIL, password, "s", "b", smtp=server.factory)
    assert _leaks(password, str(failure.value)) == []
    assert failure.value.__cause__ is None and failure.value.__suppress_context__
    assert server.calls[-1] == "quit"


@pytest.mark.parametrize("password", PASSWORDS)
@pytest.mark.parametrize("how", HOWS)
def test_the_stored_error_and_the_printed_reason_never_hold_the_password(
    home: Path,
    fake_keyring: FakeKeyring,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    password: str,
    how: str,
):
    conn = db.connect(home)
    mail.save(conn, GMAIL)
    secrets.put("mail", password)
    server = _failing_server(password, how)
    alerts.record(conn, "failed", 7, "refresh", "s", "b", local(10, 2))
    alerts.send_pending(
        conn, local(10, 2), send=lambda c, s, b: mail.send_now(c, s, b, smtp=server.factory)
    )
    stored = "\n".join(conn.iterdump())
    assert _leaks(password, stored) == []
    monkeypatch.setattr("smtplib.SMTP", server.factory)
    assert cli.main(["--home", str(home), "mail", "test"]) == 1
    out = capsys.readouterr()
    assert out.out.startswith("Not sent: ") and _leaks(password, out.out + out.err) == []


def test_the_sentences_say_what_failed():
    def failure(server: FakeSMTP) -> str:
        with pytest.raises(mail.SendFailed) as caught:
            mail.send(GMAIL, "pw", "s", "b", smtp=server.factory)
        return str(caught.value)

    assert (
        failure(_failing_server("pw", "refused"))
        == "the mail server refused the sign-in (code 535)"
    )
    assert "cannot accept" in failure(_failing_server("p\u00e4", "unicode"))
    assert (
        failure(_failing_server("pw", "send"))
        == "the email could not be sent (SMTPDataError) (code 554)"
    )


def test_the_connection_is_protected_and_checked():
    server = FakeSMTP()
    mail.send(GMAIL, "pw", "s", "b", smtp=server.factory)
    assert server.context is not None
    assert server.context.verify_mode == ssl.CERT_REQUIRED and server.context.check_hostname


def test_an_unreachable_server_is_a_plain_reason():
    def refuse(server: str, port: int, timeout: float | None = None) -> FakeSMTP:
        raise OSError("no route to the mail server")

    with pytest.raises(
        mail.SendFailed, match=r"^could not connect to the mail server \(OSError\)$"
    ):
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


def test_an_alert_the_password_store_will_not_let_out_keeps_a_safe_reason(
    home: Path, raising_keyring: RaisingKeyring
):
    conn = db.connect(home)
    mail.save(conn, GMAIL)
    alerts.record(conn, "failed", 7, "refresh", "s", "b", local(10, 2))
    assert alerts.send_pending(conn, local(10, 2)) == 0
    assert alerts.waiting(conn) == (1, "the password store failed: Exception")
    assert RaisingKeyring.SAID not in "\n".join(conn.iterdump())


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


@pytest.mark.parametrize(
    "sender, to",
    [
        ("no-at-sign", "pat@example.com"),
        ("", "pat@example.com"),
        ("me@example.com", "pat at example.com"),
        ("me@example.com", "pat@example.com,bad"),
        ("me@example.com", "pat@exa mple.com"),
        ("me@example.com", "pat@example.com\nBcc: x@example.com"),
        ("me@exam\nple.com", "pat@example.com"),
        ("me@example.com", ""),
        ("me@example.com", " , "),
    ],
)
def test_mail_set_refuses_a_bad_address_and_saves_nothing(
    home: Path,
    fake_keyring: FakeKeyring,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    sender: str,
    to: str,
):
    monkeypatch.setattr("sys.stdin", io.StringIO("pw\n"))
    args = ["mail", "set", "--server", "s.example.com", "--from", sender, "--to", to]
    assert cli.main(["--home", str(home), *args, "--password-stdin"]) == 2
    assert capsys.readouterr().err != ""
    assert mail.load(db.connect(home)) is None and secrets.get("mail") is None


def test_the_message_names_the_bad_address(
    home: Path, fake_keyring: FakeKeyring, capsys: pytest.CaptureFixture[str]
):
    args = [
        "mail",
        "set",
        "--server",
        "s",
        "--from",
        "me@example.com",
        "--to",
        "pat@example.com,oops",
    ]
    cli.main(["--home", str(home), *args, "--password-stdin"])
    assert "oops" in capsys.readouterr().err


def test_mail_set_with_no_address_to_send_to(
    home: Path, fake_keyring: FakeKeyring, capsys: pytest.CaptureFixture[str]
):
    args = ["mail", "set", "--server", "s", "--from", "me@example.com", "--to", " , "]
    assert cli.main(["--home", str(home), *args, "--password-stdin"]) == 2
    assert capsys.readouterr().err.strip() == "Give at least one address to send to."


def test_read_makes_the_settings_the_command_and_the_page_save():
    assert mail.read(" s.example.com ", 25, None, "me@example.com", "a@example.com, b@x.org") == (
        mail.Settings(
            "s.example.com", 25, "me@example.com", "me@example.com", ("a@example.com", "b@x.org")
        )
    )
    assert mail.read("s", 587, "signin", "me@example.com", "a@example.com").user == "signin"
    assert mail.read("s", 587, "", "me@example.com", "a@example.com").user == "me@example.com"


@pytest.mark.parametrize(
    "server, port, sender, to, sentence",
    [
        ("", 587, "me@example.com", "a@example.com", "Give the name of the mail server."),
        ("s", 0, "me@example.com", "a@example.com", "The port must be a number from 1 to 65535."),
        (
            "s",
            65536,
            "me@example.com",
            "a@example.com",
            "The port must be a number from 1 to 65535.",
        ),
        ("s", 587, "me@example.com", " , ", "Give at least one address to send to."),
        ("s", 587, "me", "a@example.com", "'me' is not an email address, so nothing was changed."),
        (
            "s",
            587,
            "me@example.com",
            "a@example.com,b",
            "'b' is not an email address, so nothing was changed.",
        ),
    ],
)
def test_read_says_what_is_wrong(server: str, port: int, sender: str, to: str, sentence: str):
    with pytest.raises(ValueError) as refused:
        mail.read(server, port, None, sender, to)
    assert str(refused.value) == sentence


@pytest.mark.parametrize("port", ["0", "65536", "-1", "abc"])
def test_mail_set_refuses_a_bad_port(
    home: Path, fake_keyring: FakeKeyring, port: str, capsys: pytest.CaptureFixture[str]
):
    args = [
        "mail",
        "set",
        "--server",
        "s",
        "--port",
        port,
        "--from",
        "me@example.com",
        "--to",
        "p@example.com",
    ]
    with pytest.raises(SystemExit) as stop:
        cli.main(["--home", str(home), *args, "--password-stdin"])
    assert stop.value.code == 2 and "port" in capsys.readouterr().err
    assert mail.load(db.connect(home)) is None


@pytest.mark.parametrize("port", ["1", "65535"])
def test_mail_set_accepts_the_edges_of_the_port_range(
    home: Path, fake_keyring: FakeKeyring, monkeypatch: pytest.MonkeyPatch, port: str
):
    monkeypatch.setattr("sys.stdin", io.StringIO("pw\n"))
    args = [
        "mail",
        "set",
        "--server",
        "s",
        "--port",
        port,
        "--from",
        "me@example.com",
        "--to",
        "p@example.com",
    ]
    assert cli.main(["--home", str(home), *args, "--password-stdin"]) == 0


def test_the_two_sentences_the_command_line_and_the_page_share():
    assert mail.password_not_saved(ValueError("locked")) == "The password was not saved: locked."
    assert mail.set_up_words("me@example.org") == "Mail is set up to send from me@example.org."


TWO = mail.Settings("s", 25, "u", "me@example.com", ("a@example.com", "b@example.com"))


def test_a_partly_refused_send_returns_the_refused_addresses():
    server = FakeSMTP()
    server.refused = {"b@example.com": (550, b"relay denied for secret-text")}
    assert mail.send(TWO, "pw", "s", "b", smtp=server.factory) == {"b@example.com": 550}
    assert server.calls[-1] == "quit"
    assert mail.send(TWO, "pw", "s", "b", smtp=FakeSMTP().factory) == {}


def test_every_recipient_refused_is_named_too():
    server = FakeSMTP()
    server.send_error = smtplib.SMTPRecipientsRefused(
        {"a@example.com": (550, b"x"), "b@example.com": (553, b"y")}
    )
    with pytest.raises(mail.SendFailed) as failure:
        mail.send(TWO, "pw", "s", "b", smtp=server.factory)
    assert "a@example.com" in str(failure.value) and "b@example.com" in str(failure.value)


def _two_set_up(home: Path, server: FakeSMTP, monkeypatch: pytest.MonkeyPatch):
    conn = db.connect(home)
    mail.save(conn, TWO)
    secrets.put("mail", "pw")
    monkeypatch.setattr("smtplib.SMTP", server.factory)
    return conn


def test_mail_test_says_which_recipient_was_refused(
    home: Path,
    fake_keyring: FakeKeyring,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    server = FakeSMTP()
    server.refused = {"b@example.com": (550, b"relay denied")}
    _two_set_up(home, server, monkeypatch)
    assert cli.main(["--home", str(home), "mail", "test"]) == 1
    out = capsys.readouterr().out.strip()
    assert out == "Sent to a@example.com. The mail server refused b@example.com (code 550)."


def test_a_partly_refused_alert_is_sent_and_the_refusal_is_a_standing_problem(
    home: Path, fake_keyring: FakeKeyring
):
    conn = db.connect(home)
    mail.save(conn, TWO)
    secrets.put("mail", "pw")
    server = FakeSMTP()
    server.refused = {"b@example.com": (550, b"relay denied")}
    alerts.record(conn, "failed", 7, "refresh", "s", "b", local(10, 2))
    send = lambda c, s, b: mail.send_now(c, s, b, smtp=server.factory)  # noqa: E731
    assert alerts.send_pending(conn, local(10, 2), send=send) == 1
    assert alerts.waiting(conn) == (0, None)
    assert store.get_setting(conn, mail.REFUSED) == "b@example.com (code 550)"
    assert store.get_setting(conn, mail.REFUSED_AT) is not None
    # a send every address accepts clears it
    server.refused = {}
    alerts.record(conn, "failed", 8, "refresh", "s2", "b2", local(10, 3))
    assert alerts.send_pending(conn, local(10, 3), send=send) == 1
    assert store.get_setting(conn, mail.REFUSED) is None
    assert store.get_setting(conn, mail.REFUSED_AT) is None


def test_changing_the_mail_settings_clears_the_refused_problem(home: Path):
    conn = db.connect(home)
    store.set_setting(conn, mail.REFUSED, "b@example.com (code 550)")
    store.set_setting(conn, mail.REFUSED_AT, "2026-12-17T16:40:00Z")
    mail.save(conn, TWO)
    assert store.get_setting(conn, mail.REFUSED) is None
    assert store.get_setting(conn, mail.REFUSED_AT) is None


def test_an_alert_with_every_recipient_refused_stays_unsent(home: Path, fake_keyring: FakeKeyring):
    conn = db.connect(home)
    mail.save(conn, TWO)
    secrets.put("mail", "pw")
    server = FakeSMTP()
    server.send_error = smtplib.SMTPRecipientsRefused(
        {"a@example.com": (550, b"x"), "b@example.com": (553, b"y")}
    )
    alerts.record(conn, "failed", 7, "refresh", "s", "b", local(10, 2))
    alerts.send_pending(
        conn, local(10, 2), send=lambda c, s, b: mail.send_now(c, s, b, smtp=server.factory)
    )
    count, error = alerts.waiting(conn)
    assert count == 1 and error is not None and "b@example.com" in error


def test_a_non_ascii_sign_in_name_is_not_blamed_on_the_password():
    server = _failing_server("plain-pw", "unicode")
    accented = mail.Settings("s", 25, "r\u00e9ports", "me@example.com", ("a@example.com",))
    with pytest.raises(mail.SendFailed) as failure:
        mail.send(accented, "plain-pw", "s", "b", smtp=server.factory)
    text = str(failure.value)
    assert "sign-in name" in text and "password" not in text


def test_mail_set_refuses_a_non_ascii_sign_in_name():
    with pytest.raises(ValueError) as failure:
        mail.read("s", 25, "r\u00e9ports", "me@example.com", "a@example.com")
    assert "sign-in name" in str(failure.value) and "nothing was changed" in str(failure.value)
    with pytest.raises(ValueError):
        mail.read("s", 25, "me@example.com\u200b", "me@example.com", "a@example.com")


def test_a_failed_note_of_a_refusal_does_not_undo_a_sent_alert(
    home: Path,
    fake_keyring: FakeKeyring,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    conn = db.connect(home)
    mail.save(conn, TWO)
    secrets.put("mail", "pw")
    server = FakeSMTP()
    server.refused = {"b@example.com": (550, b"relay denied secret-text")}

    def locked(*args: object, **kwargs: object) -> None:
        raise sqlite3.OperationalError("database is locked: secret-text")

    monkeypatch.setattr(store, "set_setting", locked)
    mail.send_now(conn, "s", "b", smtp=server.factory)  # does not raise
    assert server.sent is not None
    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
        (
            logging.ERROR,
            "could not record which addresses the mail server refused (OperationalError)",
        )
    ]
    assert "secret-text" not in caplog.text


def _failing_settings_write(monkeypatch: pytest.MonkeyPatch) -> None:
    """The database refuses the settings write (locked past its wait, a full disk)."""
    real = store.set_setting

    def refuse(conn: sqlite3.Connection, key: str, value: str | None) -> None:
        if key == "mail.to":
            raise sqlite3.OperationalError("database is locked")
        real(conn, key, value)

    monkeypatch.setattr(store, "set_setting", refuse)


def test_mail_set_that_fails_to_save_keeps_the_old_password(
    home: Path, fake_keyring: FakeKeyring, monkeypatch: pytest.MonkeyPatch
):
    conn = set_up_mail(home, monkeypatch)
    _failing_settings_write(monkeypatch)
    monkeypatch.setattr("sys.stdin", io.StringIO("new-password\n"))
    other = ["mail", "set", "--server", "other.example.com", "--from", "x@example.com"]
    with pytest.raises(sqlite3.OperationalError):
        cli.main(["--home", str(home), *other, "--to", "y@example.com", "--password-stdin"])
    monkeypatch.undo()
    assert mail.load(conn) == GMAIL and secrets.get("mail") == "app-password"


def test_a_password_that_cannot_be_saved_puts_the_old_settings_back(
    home: Path,
    fake_keyring: FakeKeyring,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    conn = set_up_mail(home, monkeypatch)
    store.set_setting(conn, mail.REFUSED, "gone@example.com")
    conn.commit()

    def refuse(name: str, value: str) -> None:
        raise secrets.Unavailable("the password store failed: KeyringError")

    monkeypatch.setattr(secrets, "put", refuse)
    monkeypatch.setattr("sys.stdin", io.StringIO("new-password\n"))
    other = ["mail", "set", "--server", "other.example.com", "--from", "x@example.com"]
    code = cli.main(["--home", str(home), *other, "--to", "y@example.com", "--password-stdin"])
    assert code == 1 and "password" in capsys.readouterr().err
    assert mail.load(conn) == GMAIL
    assert store.get_setting(conn, mail.REFUSED) == "gone@example.com"
