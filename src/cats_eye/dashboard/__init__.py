"""The dashboard's names: its settings, its port and its address.

The rest of cats-eye imports this, so it imports nothing from Flask or Waitress: every part but
the dashboard must work without them (`process.run` imports them)."""

import sqlite3

from cats_eye import store

HOST = "127.0.0.1"
DEFAULT_PORT = 2287
PORT_SETTING = "dashboard.port"
# why the dashboard could not start, or why its server stopped; unset after a good start
PROBLEM = "dashboard.problem"
# "<pid>:<started_at as clock.to_text>": that dashboard should end
END_ASKED = "dashboard.end_asked"
# when a dashboard last ended in an orderly way (as clock.to_text); unset after a good start
ENDED_AT = "dashboard.ended_at"
BEAT_EVERY_S = 5


def port_of(conn: sqlite3.Connection) -> int:
    """The saved port, else DEFAULT_PORT (also when what is saved is not a port)."""
    saved = store.get_setting(conn, PORT_SETTING)
    try:
        number = int(saved) if saved is not None else DEFAULT_PORT
    except ValueError:
        return DEFAULT_PORT
    return number if 1 <= number <= 65535 else DEFAULT_PORT


def address(port: int) -> str:
    return f"http://{HOST}:{port}"
