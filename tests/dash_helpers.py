"""Helpers for the dashboard's tests: a test app, a client that sends the token, a free port."""

import socket
from pathlib import Path
from typing import Any

from flask import Flask
from flask.testing import FlaskClient
from werkzeug.test import TestResponse

from cats_eye.clock import Clock, FakeClock
from cats_eye.dashboard.app import TOKEN_HEADER, create_app
from tests.builders import LA, local

PORT = 2287
TOKEN = "test-token"
ORIGIN = f"http://127.0.0.1:{PORT}"


def app_for(home: Path, clk: Clock | None = None) -> Flask:
    """The dashboard's app on PORT with TOKEN: the clock at 9:30 on the builders' Tuesday unless
    given, the zone LA, boot "test"."""
    return create_app(home, clk or FakeClock(local(9, 30)), LA, port=PORT, token=TOKEN, boot="test")


class _LocalClient(FlaskClient):
    """A test client whose requests go to ORIGIN unless they name a base_url."""

    def open(
        self,
        *args: Any,
        buffered: bool = False,
        follow_redirects: bool = False,
        **kwargs: Any,
    ) -> TestResponse:
        kwargs.setdefault("base_url", ORIGIN)
        return super().open(*args, buffered=buffered, follow_redirects=follow_redirects, **kwargs)


def client_of(app: Flask) -> FlaskClient:
    app.test_client_class = _LocalClient
    return app.test_client()


def client_for(home: Path, clk: Clock | None = None) -> FlaskClient:
    return client_of(app_for(home, clk))


def post(client: FlaskClient, path: str, body: object) -> TestResponse:
    """POST the body as JSON with the token and our own Origin, as the page does."""
    return client.post(path, json=body, headers={TOKEN_HEADER: TOKEN, "Origin": ORIGIN})


def free_port() -> int:
    """A port on 127.0.0.1 that nothing listens on at this moment."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]
