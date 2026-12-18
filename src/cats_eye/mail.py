"""Mail settings and sending. The password lives only in the password store, under the name
`mail`: it is never in the database, a log line, an error text or anything printed."""

import logging
import re
import smtplib
import sqlite3
import ssl
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.message import EmailMessage
from typing import Any

from cats_eye import db, secrets, store
from cats_eye.clock import to_text

_log = logging.getLogger("cats_eye.scheduler")  # sending is done by the scheduler

PASSWORD_NAME = "mail"
REFUSED = "mail.refused"  # the addresses a server refused while taking others; unset when none
REFUSED_AT = "mail.refused_at"  # when, as a stored moment
NO_SERVER = "Give the name of the mail server."
BAD_PORT = "The port must be a number from 1 to 65535."
NO_RECIPIENT = "Give at least one address to send to."
BAD_USER = "The sign-in name has a character the mail server cannot accept, so nothing was changed."
NO_PASSWORD = "No password was given, so nothing was changed."
TEST_SUBJECT = "cats-eye: test"
TEST_BODY = "This is a test from cats-eye."


def password_not_saved(error: BaseException) -> str:
    """The sentence for a password the password store would not take."""
    return f"The password was not saved: {error}."


def set_up_words(sender: str) -> str:
    """The sentence for mail that is set up."""
    return f"Mail is set up to send from {sender}."


_ADDRESS = re.compile(r"[^@\s]+@[^@\s]+")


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


def read(server: str, port: int, user: str | None, sender: str, to: str) -> Settings:
    """The settings as `mail set` and the settings page give them: `to` is one or more addresses
    separated by commas, and the sign-in name is the sender's address when none is given. Raises
    ValueError with a sentence both can show when a part is missing or is not an address."""
    server, sender = server.strip(), sender.strip()
    if not server:
        raise ValueError(NO_SERVER)
    if not 1 <= port <= 65535:
        raise ValueError(BAD_PORT)
    recipients = tuple(part.strip() for part in to.split(",") if part.strip())
    if not recipients:
        raise ValueError(NO_RECIPIENT)
    for address in (sender, *recipients):
        if not _ADDRESS.fullmatch(address):
            raise ValueError(f"{address!r} is not an email address, so nothing was changed.")
    sign_in = (user or "").strip() or sender
    if not sign_in.isascii():
        raise ValueError(BAD_USER)
    return Settings(server, port, sign_in, sender, recipients)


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
        store.set_setting(conn, REFUSED, None)
        store.set_setting(conn, REFUSED_AT, None)


_KEPT = ("mail.server", "mail.port", "mail.user", "mail.sender", "mail.to", REFUSED, REFUSED_AT)


def save_with_password(conn: sqlite3.Connection, settings: Settings, password: str | None) -> None:
    """Save the settings, then the password (none: the stored one stays). The settings go first so
    a failed database write leaves the old password with the old settings. If the password store
    then fails, the old settings are put back and secrets.Unavailable is raised."""
    old = {key: store.get_setting(conn, key) for key in _KEPT}
    save(conn, settings)
    if not password:
        return
    try:
        secrets.put(PASSWORD_NAME, password)
    except secrets.Unavailable:
        with db.transaction(conn):
            for key, value in old.items():
                store.set_setting(conn, key, value)
        raise


def _code(error: BaseException) -> str:
    """` (code 535)` for an SMTP reply that carries a number, else nothing."""
    code = getattr(error, "smtp_code", None)
    return f" (code {code})" if isinstance(code, int) else ""


def _codes(recipients: dict[str, tuple[int, Any]]) -> dict[str, int | None]:
    """Each refused address and its reply's number (None when it has none), never the server's
    own words."""
    return {
        address: reply[0] if isinstance(reply[0], int) else None
        for address, reply in recipients.items()
    }


def refused_words(refused: dict[str, int | None]) -> str:
    """`b@x (code 550), c@y`: the refused addresses with their reply numbers."""
    return ", ".join(
        address if code is None else f"{address} (code {code})" for address, code in refused.items()
    )


def _refused(recipients: dict[str, tuple[int, Any]]) -> SendFailed:
    """The failure for a send every recipient of which was refused."""
    named = refused_words(_codes(recipients))
    return SendFailed(f"the mail server refused these addresses: {named}")


def _failure(step: str, error: BaseException, user: str = "") -> SendFailed:
    """A sentence about a failed step, built only from the step, the exception's class and an
    SMTP reply's number. The exception's own text is never used: it can echo the password."""
    kind = type(error).__name__
    if step == "connect":
        return SendFailed(f"could not connect to the mail server ({kind})")
    if step == "starttls":
        return SendFailed(f"the mail server did not accept a protected connection ({kind})")
    if step == "login":
        if isinstance(error, UnicodeError):
            part = "sign-in name" if not user.isascii() else "password"
            return SendFailed(f"the {part} has a character the mail server cannot accept")
        if isinstance(error, smtplib.SMTPException):
            return SendFailed(f"the mail server refused the sign-in{_code(error)}")
        return SendFailed(f"the sign-in could not be completed ({kind})")
    if isinstance(error, smtplib.SMTPRecipientsRefused):
        return _refused(error.recipients)
    return SendFailed(f"the email could not be sent ({kind}){_code(error)}")


def _session(
    settings: Settings,
    password: str,
    timeout: float,
    smtp: Callable[..., Any] | None,
    message: EmailMessage | None,
) -> dict[str, int | None]:
    """Connect, protect the connection, sign in, send `message` when there is one, and quit. The
    result is the recipients the server refused while taking the others (empty when it took them
    all). Any failure, one where every recipient was refused included, is a SendFailed whose text
    is safe to store and print."""
    connection = None
    refused: dict[str, int | None] = {}
    step = "connect"
    try:
        connection = (smtp or smtplib.SMTP)(settings.server, settings.port, timeout=timeout)
        step = "starttls"
        connection.starttls(context=ssl.create_default_context())
        step = "login"
        connection.login(settings.user, password)
        if message is not None:
            step = "send"
            refused = _codes(connection.send_message(message))
    except Exception as error:
        raise _failure(step, error, settings.user) from None
    finally:
        if connection is not None:
            try:
                connection.quit()
            except Exception:
                pass
    return refused


def send(
    settings: Settings,
    password: str,
    subject: str,
    body: str,
    *,
    smtp: Callable[..., Any] | None = None,
) -> dict[str, int | None]:
    """Send one plain-text email: protect the connection, then sign in, then send. Returns the
    recipients the server refused while taking the others (empty when none). Any failure is a
    SendFailed whose text is safe to store and print."""
    message = EmailMessage()
    message["From"] = settings.sender
    message["To"] = ", ".join(settings.to)
    message["Subject"] = subject
    message.set_content(body, charset="utf-8")
    return _session(settings, password, 30, smtp, message)


def check_sign_in(
    settings: Settings,
    password: str,
    *,
    smtp: Callable[..., Any] | None = None,
) -> None:
    """Connect, protect the connection and sign in, sending nothing (15-second limit). A failure
    is a SendFailed with the same safe sentences as `send`."""
    _session(settings, password, 15, smtp, None)


def password_words() -> str:
    """Whether the mail password is stored, in words: `stored`, `not stored`, or `cannot be
    checked (<why>)` with the password store's safe sentence. Never the password."""
    try:
        return "stored" if secrets.get(PASSWORD_NAME) else "not stored"
    except secrets.Unavailable as error:
        return f"cannot be checked ({error})"


def _send_saved(
    conn: sqlite3.Connection,
    subject: str,
    body: str,
    smtp: Callable[..., Any] | None,
) -> dict[str, int | None]:
    """Send with the saved settings and the stored password. A refused address is kept as a
    standing problem (REFUSED, REFUSED_AT); a send every address accepted clears it."""
    settings = load(conn)
    password = secrets.get(PASSWORD_NAME) if settings is not None else None
    if settings is None or not password:
        raise NotSetUp("mail is not set up")
    refused = send(settings, password, subject, body, smtp=smtp)
    try:
        with db.transaction(conn):
            store.set_setting(conn, REFUSED, refused_words(refused) if refused else None)
            store.set_setting(conn, REFUSED_AT, to_text(datetime.now(UTC)) if refused else None)
    except Exception as error:  # the mail has gone: failing now would send it again
        _log.error(
            "could not record which addresses the mail server refused (%s)", type(error).__name__
        )
    return refused


def send_now(
    conn: sqlite3.Connection,
    subject: str,
    body: str,
    *,
    smtp: Callable[..., Any] | None = None,
) -> None:
    """Send with the saved settings and the stored password. An address the server refused while
    taking another does not make the send fail: it is kept as a standing problem."""
    _send_saved(conn, subject, body, smtp)


def send_test(conn: sqlite3.Connection) -> tuple[bool, str]:
    """Send the test email with the saved settings and the stored password, as `mail test` does:
    whether every address took it, and the sentence to say. A reason is the safe sentence of a
    SendFailed, a NotSetUp or a `secrets.Unavailable`; any other error is named by its class
    alone."""
    try:
        settings = load(conn)
        refused = _send_saved(conn, TEST_SUBJECT, TEST_BODY, None)
    except Exception as error:
        safe = (SendFailed, NotSetUp, secrets.Unavailable)
        return False, f"Not sent: {error if isinstance(error, safe) else type(error).__name__}."
    recipients = [
        address for address in (settings.to if settings else ()) if address not in refused
    ]
    if refused:
        return (
            False,
            f"Sent to {', '.join(recipients)}. The mail server refused {refused_words(refused)}.",
        )
    return True, f"Sent a test email to {', '.join(recipients)}."
