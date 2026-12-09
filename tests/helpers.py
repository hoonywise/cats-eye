"""Helpers for the tests that start real processes."""

import os
import ssl
import subprocess
import sys
import time
from collections.abc import Callable
from email.message import EmailMessage
from pathlib import Path

SCRIPTS = Path(__file__).parent / "scripts"


def script(name: str, *args: object) -> str:
    """A command line running tests/scripts/<name> with the test's own Python, every part quoted."""
    parts = (sys.executable, SCRIPTS / name, *args)
    return " ".join(f'"{part}"' for part in parts)


def wait_until(condition: Callable[[], object], *, seconds: float = 10) -> None:
    """Return once condition() is true; fail the test if it is still false after `seconds`."""
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError(f"still not true after {seconds} seconds")
        time.sleep(0.05)


def is_alive(pid: int) -> bool:
    if sys.platform == "win32":
        listed = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            check=True,
        )
        return f'"{pid}"' in listed.stdout
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # it exists, but belongs to someone else
    return True


class FakeSMTP:
    """A stand-in for `smtplib.SMTP`. `factory` is called like the real class; it never opens a
    connection. `calls` lists what was done, `sent` is the message, `login_error` makes the
    sign-in fail."""

    def __init__(self, login_error: Exception | None = None) -> None:
        self.calls: list[str] = []
        self.address: tuple[str, int] | None = None
        self.timeout: float | None = None
        self.sent: EmailMessage | None = None
        self.login_error = login_error
        self.starttls_error: Exception | None = None
        self.send_error: Exception | None = None
        self.context: ssl.SSLContext | None = None

    def factory(self, server: str, port: int, timeout: float | None = None) -> "FakeSMTP":
        self.address = (server, port)
        self.timeout = timeout
        return self

    def starttls(self, *, context: object = None) -> None:
        self.calls.append("starttls")
        self.context = context  # type: ignore[assignment]
        if self.starttls_error is not None:
            raise self.starttls_error

    def login(self, user: str, password: str) -> None:
        self.calls.append(f"login {user}")
        if self.login_error is not None:
            raise self.login_error

    def send_message(self, message: EmailMessage) -> None:
        self.calls.append("send_message")
        if self.send_error is not None:
            raise self.send_error
        self.sent = message

    def quit(self) -> None:
        self.calls.append("quit")
