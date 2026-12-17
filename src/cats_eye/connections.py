"""Database connections: what each one is, and changing them.

A connection has a name and a definition: the kind of database, where it is and who connects. The
database holds the definition as JSON. Its password is the name of a stored secret, never a value:
the value reaches the SQL program only in its environment, as `password_env(name)`.

The command line changes them only through `change`, and says first what it will do with
`preview`. This module does not import SQLAlchemy at module level: only `cats_eye.sql` does, and
`_check_url` for an Other URL."""

import re
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, fields, replace
from typing import Any

from cats_eye import db, store
from cats_eye.model import PASSWORD_ENV_PREFIX, SECRET_NAME, Job
from cats_eye.paths import is_full
from cats_eye.stored_secrets import clean_path

KINDS = ("oracle", "postgresql", "mysql", "sqlite", "other")
KIND_WORDS = {
    "oracle": "Oracle",
    "postgresql": "PostgreSQL",
    "mysql": "MySQL",
    "sqlite": "SQLite",
    "other": "Other",
}
DRIVERS = {"oracle": "oracledb", "postgresql": "psycopg", "mysql": "pymysql"}
PORTS = {"oracle": 1521, "postgresql": 5432, "mysql": 3306}

_ACTS = ("add", "change", "remove")
_NAME = SECRET_NAME  # a connection's name is spelled like a stored secret's
BAD_PORT = "the port must be a whole number from 1 to 65535"
_BAD_NAME = (
    "a database connection's name uses lowercase letters, digits and single hyphens, like warehouse"
)
# The fields each kind uses, besides its name and kind; in the order a refusal looks at them.
_USES: dict[str, tuple[str, ...]] = {
    "oracle": (
        "user",
        "password",
        "server",
        "port",
        "database",
        "tns",
        "tns_folder",
        "thick",
        "client_folder",
    ),
    "postgresql": ("user", "password", "server", "port", "database"),
    "mysql": ("user", "password", "server", "port", "database"),
    "sqlite": ("database",),
    "other": ("url", "password"),  # its user is in the URL
}
_CHECKED = (
    "url",
    "tns",
    "tns_folder",
    "thick",
    "client_folder",
    "server",
    "port",
    "database",
    "user",
    "password",
)
# How a refusal names a field that is not spelled as its attribute.
_FIELD_WORDS = {"thick": "thick mode"}
# A secret in an Other URL's query: a key of its own, or a key inside an ODBC connection string,
# whose name holds one of these words (any case), such as sslpassword or access_token.
_SECRET_WORDS = ("password", "passwd", "pwd", "secret", "token")
_ODBC_KEY = re.compile(r"(?:^|;)\s*([^=;]*?)\s*=")
_NO_PASSWORD_IN_URL = "keep the password as a stored secret, not in the URL"


@dataclass(frozen=True)
class Connection:
    """A database connection. `password` is a stored secret's name. `database` is Oracle's
    service name, PostgreSQL's and MySQL's database, or SQLite's file path."""

    name: str
    kind: str
    user: str | None = None
    password: str | None = None
    server: str | None = None
    port: int | None = None
    database: str | None = None
    tns: str | None = None
    tns_folder: str | None = None
    url: str | None = None
    thick: bool | None = None  # True: python-oracledb's thick mode (the Oracle Client libraries)
    client_folder: str | None = None  # the Oracle Client's folder, for thick mode


@dataclass(frozen=True)
class Act:
    """A change to a connection. `kind` is "add", "change" (which replaces the whole definition)
    or "remove" (which uses only the name). The connection is as it was typed: it is cleaned
    before use."""

    kind: str
    connection: Connection


class Refused(Exception):
    """The act was not done. The text is the reason."""


def to_spec(c: Connection) -> dict[str, Any]:
    """The definition as it is kept: every field but the name that is not None."""
    return {
        f.name: getattr(c, f.name)
        for f in fields(c)
        if f.name != "name" and getattr(c, f.name) is not None
    }


def from_spec(name: str, spec: Mapping[str, Any]) -> Connection:
    known = {f.name for f in fields(Connection)} - {"name"}
    return Connection(name, **{key: value for key, value in spec.items() if key in known})


def a_kind(kind: str) -> str:
    """The kind's word after "a" or "an", as it is said: "an Oracle", "a SQLite"."""
    words = KIND_WORDS[kind]
    return f"an {words}" if kind in ("oracle", "other") else f"a {words}"


def describe(c: Connection) -> str:
    """Where it is and who connects, in a line: `Oracle, db.example.com:1521/WH, as report_user`."""
    words = KIND_WORDS[c.kind]
    if c.kind == "sqlite":
        where = f"{words}, {c.database}"
    elif c.kind == "other":
        where = f"{words}, {c.url}"
    elif c.tns is not None:
        where = f"{words}, TNS name {c.tns}"
        if c.tns_folder is not None:
            where += f" in {c.tns_folder}"
    else:
        where = f"{words}, {c.server}:{c.port or PORTS[c.kind]}/{c.database}"
    if c.thick:
        where += ", thick mode"
        if c.client_folder is not None:
            where += f" (client {c.client_folder})"
    return where if c.user is None else f"{where}, as {c.user}"


def password_env(name: str) -> str:
    """The environment name the SQL program reads the connection's password in."""
    return PASSWORD_ENV_PREFIX + name.upper().replace("-", "_")


def password_label(name: str) -> str:
    """How a line names the connection's password (spec 5.3): by the connection, never by
    `password_env`, a name the user has never seen."""
    return f'the password of the database connection "{name}"'


def used_by(
    conn: sqlite3.Connection, name: str, jobs: Iterable[Job] | None = None
) -> list[tuple[str, str]]:
    """The jobs that use the connection, as `(job name, "export" | "check")`: in order of name,
    a job's export before its check. `jobs` are the jobs as `store.jobs` gives them, when they
    have been read already."""
    if jobs is None:
        jobs = store.jobs(conn).values()
    return [(job.name, how) for job in jobs for used, how in job.connection_uses() if used == name]


def preview(conn: sqlite3.Connection, act: Act) -> list[str]:
    """The lines saying what the act would do, or `Refused`. It writes nothing."""
    with store.one_reading(conn):
        return [_plan(conn, act)[1]]


def change(conn: sqlite3.Connection, act: Act) -> list[str]:
    """Do the act and give the lines saying what was done, or raise `Refused`. It is planned and
    written in one transaction, so a refusal changes nothing."""
    with db.transaction(conn):
        after, _will, done = _plan(conn, act)
        if after is None:
            store.delete_connection(conn, act.connection.name)
        else:
            store.put_connection(conn, after)
    return [done]


def _plan(conn: sqlite3.Connection, act: Act) -> tuple[Connection | None, str, str]:
    """The connection as it will be kept (None: removed), and the lines before and after."""
    if act.kind not in _ACTS:
        raise ValueError(f"no such act on a database connection: {act.kind!r}")
    name = act.connection.name
    if not _NAME.fullmatch(name):
        raise Refused(_BAD_NAME)
    exists = name in store.connections(conn)
    if act.kind == "remove":
        if not exists:
            raise Refused(f'there is no database connection "{name}"')
        users = list(dict.fromkeys(job for job, _how in used_by(conn, name)))
        if len(users) == 1:
            raise Refused(f'"{name}" is used by {users[0]}; change that job first')
        if users:
            raise Refused(f'"{name}" is used by {", ".join(users)}; change those jobs first')
        return None, f"{name} will be removed.", f"{name} is removed."
    cleaned = _clean(act.connection)
    _check(conn, cleaned)
    if act.kind == "add":
        if exists:
            raise Refused(f'there is already a database connection "{name}"')
        return cleaned, f"{name} will be added: {describe(cleaned)}.", f"{name} is added."
    if not exists:
        raise Refused(f'there is no database connection "{name}"')
    return cleaned, f"{name} will become: {describe(cleaned)}.", f"{name} is changed."


def _text(typed: str | None) -> str | None:
    return None if typed is None else typed.strip() or None


def _clean(c: Connection) -> Connection:
    """Every text field without the spaces around it (an empty one is None); a path without the
    quotes around it as well."""
    c = replace(
        c,
        kind=c.kind.strip(),
        user=_text(c.user),
        password=_text(c.password),
        server=_text(c.server),
        database=_text(c.database),
        tns=_text(c.tns),
        tns_folder=_text(c.tns_folder),
        url=_text(c.url),
        thick=True if c.thick else None,
        client_folder=_text(c.client_folder),
    )
    if c.kind == "sqlite" and c.database is not None:
        c = replace(c, database=_text(clean_path(c.database)))
    if c.tns_folder is not None:
        c = replace(c, tns_folder=_text(clean_path(c.tns_folder)))
    if c.client_folder is not None:
        c = replace(c, client_folder=_text(clean_path(c.client_folder)))
    return c


def _check(conn: sqlite3.Connection, c: Connection) -> None:
    """Raise `Refused` with the first reason the definition cannot be kept."""
    if c.kind not in KINDS:
        raise Refused(f"the kind must be one of {', '.join(KINDS)}")
    for field in _CHECKED:
        if getattr(c, field) is not None and field not in _USES[c.kind]:
            words = _FIELD_WORDS.get(field, field.replace("_", " "))
            raise Refused(f"{words} is not used by {a_kind(c.kind)} connection")
    if c.kind == "oracle":
        if (c.tns is None) == (c.server is None):
            raise Refused(
                "an Oracle connection needs a TNS name, or a server and a service name, not both"
            )
        if c.tns is None and c.database is None:
            raise Refused("an Oracle connection by server needs a service name")
        if c.tns is not None and (c.port is not None or c.database is not None):
            raise Refused("a TNS name goes without a server, port or service name")
        if c.tns_folder is not None:
            if c.tns is None:
                raise Refused("a TNS folder goes with a TNS name")
            if not is_full(c.tns_folder):
                raise Refused("the TNS folder must be given as a full path")
        if c.client_folder is not None:
            if not c.thick:
                raise Refused("a client folder goes with thick mode")
            if not is_full(c.client_folder):
                raise Refused("the client folder must be given as a full path")
    elif c.kind in ("postgresql", "mysql"):
        if c.server is None or c.database is None:
            raise Refused(f"{a_kind(c.kind)} connection needs a server and a database")
    elif c.kind == "sqlite":
        if c.database is None or not is_full(c.database):
            raise Refused("a SQLite connection needs the full path of its file")
    else:
        if c.url is None:
            raise Refused("an Other connection needs a SQLAlchemy URL")
        _check_url(c.url)
    if c.port is not None and not 1 <= c.port <= 65535:
        raise Refused(BAD_PORT)
    if c.password is not None:
        if not _NAME.fullmatch(c.password):
            raise Refused("the password must name a stored secret, like warehouse-password")
        if c.password not in store.stored_secrets(conn):
            raise Refused(f'there is no stored secret "{c.password}" here')


def _check_url(url: str) -> None:
    """Refused when the URL cannot be read, or holds a secret: a password after the user, or a
    key of its query, or of the ODBC connection string in its `odbc_connect`, whose name holds
    password, passwd, pwd, secret or token (any case)."""
    from sqlalchemy.engine import make_url

    try:
        parsed = make_url(url)
    except Exception:  # ArgumentError, and ValueError for a port that is not a number
        raise Refused("the URL cannot be read as a SQLAlchemy URL") from None
    if parsed.password is not None:
        raise Refused(_NO_PASSWORD_IN_URL)
    for key, given in parsed.query.items():
        values = (given,) if isinstance(given, str) else given
        if _names_a_secret(key):
            raise Refused(_NO_PASSWORD_IN_URL)
        if key.lower() == "odbc_connect" and any(
            _names_a_secret(inner) for value in values for inner in _ODBC_KEY.findall(value)
        ):
            raise Refused(_NO_PASSWORD_IN_URL)


def _names_a_secret(key: str) -> bool:
    return any(word in key.lower() for word in _SECRET_WORDS)
