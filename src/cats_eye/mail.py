"""Mail settings and sending. The password lives only in the password store, under the name
`mail`: it is never in the database, a log line, an error text or anything printed."""

import base64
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


def _scrub(text: str, user: str, password: str) -> str:
    """The text with the password, and the encoded sign-in that holds it, taken out."""
    hidden = [password]
    for raw in (f"\0{user}\0{password}", f"{user}\0{user}\0{password}"):
        hidden.append(base64.b64encode(raw.encode()).decode())
    for secret in hidden:
        if secret:
            text = text.replace(secret, "***")
    return " ".join(text.split())


def send(
    settings: Settings,
    password: str,
    subject: str,
    body: str,
    *,
    smtp: Callable[..., Any] | None = None,
) -> None:
    """Send one plain-text email: protect the connection, then sign in, then send."""
    message = EmailMessage()
    message["From"] = settings.sender
    message["To"] = ", ".join(settings.to)
    message["Subject"] = subject
    message.set_content(body, charset="utf-8")
    connection = None
    try:
        connection = (smtp or smtplib.SMTP)(settings.server, settings.port, timeout=30)
        connection.starttls(context=ssl.create_default_context())
        connection.login(settings.user, password)
        connection.send_message(message)
    except Exception as error:
        # An error from the mail server can echo what was sent, so say it without the password.
        reason = _scrub(str(error), settings.user, password) or type(error).__name__
        raise SendFailed(reason) from None
    finally:
        if connection is not None:
            try:
                connection.quit()
            except Exception:
                pass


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
