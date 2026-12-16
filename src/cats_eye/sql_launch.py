"""How the runner and the scheduler start the SQL program for an export or a query check: its
arguments, and the stored secret its connection's password comes from. It does not import
SQLAlchemy: only the program itself does."""

import sys
from pathlib import Path

from cats_eye.connections import Connection, password_env


def args(home: Path, *what: str) -> list[str]:
    """The SQL program's command line, as a list: it starts with no shell."""
    return [sys.executable, "-m", "cats_eye", "--home", str(home), "sql", *what]


def wanted(c: Connection | None) -> dict[str, str]:
    """The stored secret to look up for the connection, as a job's `secrets` are: environment
    name → secret name. Empty for no connection or one with no password."""
    if c is None or not c.password:
        return {}
    return {password_env(c.name): c.password}
