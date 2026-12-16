"""How the runner and the scheduler start the SQL program for an export or a query check: its
arguments, and the stored secret its connection's password comes from. It does not import
SQLAlchemy: only the program itself does."""

import sys
from collections.abc import Mapping
from pathlib import Path

from cats_eye.connections import Connection, password_env
from cats_eye.stored_secrets import Found


def args(home: Path, *what: str) -> list[str]:
    """The SQL program's command line, as a list: it starts with no shell."""
    return [sys.executable, "-m", "cats_eye", "--home", str(home), "sql", *what]


def wanted(c: Connection | None) -> dict[str, str]:
    """The stored secret to look up for the connection, as a job's `secrets` are: environment
    name → secret name. Empty for no connection or one with no password."""
    if c is None or not c.password:
        return {}
    return {password_env(c.name): c.password}


def environment(
    name: str, env: Mapping[str, str], found: Found
) -> tuple[dict[str, str], tuple[str, ...]]:
    """What the SQL program for the connection `name` is given: the values to add (the job's own,
    then its password from its stored secret) and the names to take out of the environment it
    inherits. Its password's name comes only from that secret (stage 3 spec 5.4): not from the
    job's values, nor from the account, even when the connection names no password or is not
    there. Any case of that name, as Windows does not tell them apart."""
    key = password_env(name)
    add = {k: v for k, v in env.items() if k.upper() != key}
    add.update(found.values)
    drop = found.drop if key in found.values else (*found.drop, key)
    return add, drop
