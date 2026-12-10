"""Mail settings and sending. The password lives only in the password store, under the name
`mail`: it is never in the database, a log line, an error text or anything printed."""

import smtplib
import sqlite3
import ssl
from collections.abc import Callable
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Any

from cats_eye import db, secrets, store

PASSWORD_NAME = "mail"


class NotSetUp(Exception):
    """Mail settings or the mail password are missing."""


class SendFailed(Exception):
    """An email could not be sent. The text never holds the password."""


@dataclass(frozen=True)
class Settings:
    server: str
    port: int
    user: str
    sender: str
    to: tuple[str, ...]


def load(conn: sqlite3.Connection) -> Settings | None:
    """The saved settings, or None unless server, port, sender and a recipient are all there."""
    server = store.get_setting(conn, "mail.server")
    port = store.get_setting(conn, "mail.port")
    sender = store.get_setting(conn, "mail.sender")
    recipients = tuple(
        part.strip()
        for part in (store.get_setting(conn, "mail.to") or "").split(",")
        if part.strip()
    )
    if not server or not port or not sender or not recipients:
        return None
    try:
        number = int(port)
    except ValueError:
        return None
    return Settings(
        server, number, store.get_setting(conn, "mail.user") or sender, sender, recipients
    )


def save(conn: sqlite3.Connection, settings: Settings) -> None:
    """Save the settings (not the password: that goes to the password store)."""
    with db.transaction(conn):
        store.set_setting(conn, "mail.server", settings.server)
        store.set_setting(conn, "mail.port", str(settings.port))
        store.set_setting(conn, "mail.user", settings.user)
        store.set_setting(conn, "mail.sender", settings.sender)
        store.set_setting(conn, "mail.to", ",".join(settings.to))


def _code(error: BaseException) -> str:
    """` (code 535)` for an SMTP reply that carries a number, else nothing."""
    code = getattr(error, "smtp_code", None)
    return f" (code {code})" if isinstance(code, int) else ""


def _failure(step: str, error: BaseException) -> SendFailed:
    """A sentence about a failed step, built only from the step, the exception's class and an
    SMTP reply's number. The exception's own text is never used: it can echo the password."""
    kind = type(error).__name__
    if step == "connect":
        return SendFailed(f"could not connect to the mail server ({kind})")
    if step == "starttls":
        return SendFailed(f"the mail server did not accept a protected connection ({kind})")
    if step == "login":
        if isinstance(error, UnicodeError):
            return SendFailed("the password has a character the mail server cannot accept")
        if isinstance(error, smtplib.SMTPException):
            return SendFailed(f"the mail server refused the sign-in{_code(error)}")
        return SendFailed(f"the sign-in could not be completed ({kind})")
    return SendFailed(f"the email could not be sent ({kind}){_code(error)}")


def _session(
    settings: Settings,
    password: str,
    timeout: float,
    smtp: Callable[..., Any] | None,
    message: EmailMessage | None,
) -> None:
    """Connect, protect the connection, sign in, send `message` when there is one, and quit. Any
    failure is a SendFailed whose text is safe to store and print."""
    connection = None
    step = "connect"
    try:
        connection = (smtp or smtplib.SMTP)(settings.server, settings.port, timeout=timeout)
        step = "starttls"
        connection.starttls(context=ssl.create_default_context())
        step = "login"
        connection.login(settings.user, password)
        if message is not None:
            step = "send"
            connection.send_message(message)
    except Exception as error:
        raise _failure(step, error) from None
    finally:
        if connection is not None:
            try:
                connection.quit()
            except Exception:
                pass


def send(
    settings: Settings,
    password: str,
    subject: str,
    body: str,
    *,
    smtp: Callable[..., Any] | None = None,
) -> None:
    """Send one plain-text email: protect the connection, then sign in, then send. Any failure
    is a SendFailed whose text is safe to store and print."""
    message = EmailMessage()
    message["From"] = settings.sender
    message["To"] = ", ".join(settings.to)
    message["Subject"] = subject
    message.set_content(body, charset="utf-8")
    _session(settings, password, 30, smtp, message)


def check_sign_in(
    settings: Settings,
    password: str,
    *,
    smtp: Callable[..., Any] | None = None,
) -> None:
    """Connect, protect the connection and sign in, sending nothing (15-second limit). A failure
    is a SendFailed with the same safe sentences as `send`."""
    _session(settings, password, 15, smtp, None)


def send_now(
    conn: sqlite3.Connection,
    subject: str,
    body: str,
    *,
    smtp: Callable[..., Any] | None = None,
) -> None:
    """Send with the saved settings and the stored password."""
    settings = load(conn)
    password = secrets.get(PASSWORD_NAME) if settings is not None else None
    if settings is None or not password:
        raise NotSetUp("mail is not set up")
    send(settings, password, subject, body, smtp=smtp)
