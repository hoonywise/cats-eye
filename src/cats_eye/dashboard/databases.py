"""The dashboard's side of database connections: the settings document's list, and the body a
change or a test is asked in. The changes themselves are `cats_eye.connections`'."""

import sqlite3
from collections.abc import Iterable, Mapping
from typing import Any

from cats_eye import connections
from cats_eye.connections import Act, Connection
from cats_eye.model import Job

NOT_A_CONNECTION_CHANGE = "That is not a database connection change."
_TEXT_FIELDS = (
    "user",
    "password",
    "server",
    "database",
    "tns",
    "tns_folder",
    "url",
    "client_folder",
)
_BODY = frozenset({"act", "name", "kind", "port", "thick", *_TEXT_FIELDS})


class NotAChange(Exception):
    """The body is not a database connection change."""


def document(
    conn: sqlite3.Connection, defined: Mapping[str, Connection], jobs: Iterable[Job]
) -> list[dict[str, Any]]:
    """Each connection, in order, with its description, the stored secret's name (never a value),
    the jobs that use it and its fields as they are kept."""
    jobs = list(jobs)
    return [
        {
            "name": name,
            "kind": c.kind,
            "description": connections.describe(c),
            "password": c.password,
            "used_by": [f"{job} ({how})" for job, how in connections.used_by(conn, name, jobs)],
            "fields": connections.to_spec(c),
        }
        for name, c in defined.items()
    ]


def _port(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if not isinstance(value, str):
        raise NotAChange
    typed = value.strip()
    if not typed:
        return None
    if not (typed.isascii() and typed.isdigit()):
        raise connections.Refused(connections.BAD_PORT)
    try:
        return int(typed)
    except ValueError:  # an absurdly long run of digits is over Python's limit for int()
        raise connections.Refused(connections.BAD_PORT) from None


def read_act(body: object) -> Act:
    """The act the body asks for. `NotAChange` for a body of the wrong shape; `Refused` for a
    port typed as text that is not digits."""
    if not isinstance(body, dict) or not set(body) <= _BODY:
        raise NotAChange
    kind, name = body.get("act"), body.get("name")
    if kind not in ("add", "change", "remove") or not isinstance(name, str):
        raise NotAChange
    if kind == "remove":
        return Act("remove", Connection(name, connections.KINDS[0]))
    what = body.get("kind")
    thick = body.get("thick")
    if not isinstance(what, str) or not isinstance(thick, bool | None):
        raise NotAChange
    if any(not isinstance(body.get(field), str | None) for field in _TEXT_FIELDS):
        raise NotAChange
    port = _port(body.get("port"))
    given = {field: body.get(field) for field in _TEXT_FIELDS}
    return Act(kind, Connection(name, what, port=port, thick=thick or None, **given))


def tested_line(name: str, sentence: str) -> str:
    """The SQL program's sentence, said with the connection's name before it."""
    return f"{name}: {sentence[:1].upper()}{sentence[1:]}."
