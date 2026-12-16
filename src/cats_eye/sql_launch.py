"""How the runner and the scheduler start the SQL program for an export or a query check: its
arguments, and the stored secret its connection's password comes from. It does not import
SQLAlchemy: only the program itself does at module level (and `connections`, inside the function
that checks an Other URL)."""

import logging
import os
import sqlite3
import sys
import time
from collections.abc import Iterable, Mapping
from pathlib import Path

from cats_eye import db, paths, proc, sql_files, store, stored_secrets
from cats_eye.connections import Connection, password_env, password_label
from cats_eye.model import Job
from cats_eye.stored_secrets import NONE, UNKNOWN, Found

_OWN = "cats-eye: "  # how each line the SQL program writes starts

# Never taken from a job's plain values: a connection's TNS folder is its own, else cats-eye's own
# TNS_ADMIN, so Test and doctor find a TNS name as the jobs do (designer's call 18).
TNS_ADMIN = "TNS_ADMIN"


def args(home: Path, *what: str) -> list[str]:
    """The SQL program's command line, as a list: it starts with no shell."""
    return [sys.executable, "-m", "cats_eye", "--home", str(home), "sql", *what]


def wanted(c: Connection | None) -> dict[str, str]:
    """The stored secret to look up for the connection, as a job's `secrets` are: environment
    name → secret name. Empty for no connection or one with no password."""
    if c is None or not c.password:
        return {}
    return {password_env(c.name): c.password}


def wanted_names(job: Job, defined: Mapping[str, Connection]) -> list[str]:
    """The environment names a job's starts look up in stored secrets, in order: its own
    secrets, then the password of its export's connection, then that of its query check's
    (`wanted`). A connection that is not set up here, or names no password, looks up none."""
    names = list(job.secrets)
    for name in job.connection_names():
        names.extend(wanted(defined.get(name)))
    return list(dict.fromkeys(names))


def labels(defined: Iterable[Connection]) -> dict[str, str]:
    """How a line names each connection's password: environment name → words
    (`connections.password_label`)."""
    return {password_env(c.name): password_label(c.name) for c in defined}


def connections_for(
    conn: sqlite3.Connection, job: Job, log: logging.Logger, who: str
) -> dict[str, Connection]:
    """The database connections the job uses that are set up here, by name: read only when it
    uses one. None when they cannot be read: the SQL program then says so itself. A failure is
    logged by its kind, after `who` (such as "run 7 try 1")."""
    names = job.connection_names()
    if not names:
        return {}
    try:
        defined = store.connections(conn)
    except Exception as error:
        log.warning(
            "%s: the database connections could not be read (%s)", who, type(error).__name__
        )
        return {}
    return {name: defined[name] for name in names if name in defined}


def environment(
    name: str, env: Mapping[str, str], found: Found
) -> tuple[dict[str, str], tuple[str, ...]]:
    """What the SQL program for the connection `name` is given: the values to add (the job's own,
    then its password from its stored secret) and the names to take out of the environment it
    inherits. Its password's name comes only from that secret (stage 3 spec 5.4): not from the
    job's values, nor from the account, even when the connection names no password or is not
    there. Nor is TNS_ADMIN taken from the job's values: the one it inherits, cats-eye's own,
    is kept. Any case of either name, as Windows does not tell them apart."""
    key = password_env(name)
    add = {k: v for k, v in env.items() if k.upper() not in (key, TNS_ADMIN)}
    add.update(found.values)
    drop = found.drop if key in found.values else (*found.drop, key)
    return add, drop


def test(home: Path, name: str, *, within_s: float = 30.0) -> tuple[bool, str]:
    """Test the connection `name` as an export or a check would reach it: the SQL program is
    started with the password from its stored secret, and its last line of its own (one that
    starts with `cats-eye: `) is the sentence. A password's stored secret that gives no value is
    said instead, and nothing is started: a sign-in refused for want of it would hide why. So is
    what could not be read or made here, by its kind. Whether it connected, and the sentence. The
    program never outlives the wait, even one cut short."""
    try:
        conn = db.connect(home)
        try:
            c = store.connections(conn).get(name)
        finally:
            conn.close()
    except (OSError, sqlite3.Error) as error:
        return False, f"the database connections could not be read ({type(error).__name__})"
    found = stored_secrets.look_up(home, wanted(c), within_s=10)
    for given in found.given:
        if given.source in (NONE, UNKNOWN):
            return False, f"the stored secret {given.secret} gave no value: {given.reason}"
    add, drop = environment(name, {}, found)
    logs = paths.logs_dir(home)
    try:
        logs.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        return False, f"the logs folder could not be made: {logs} ({type(error).__name__})"
    output = logs / f"connection-test-{os.getpid()}-{time.monotonic_ns()}.txt"
    try:
        try:
            child = proc.Child.start(
                args(home, "test", name),
                cwd=str(home),
                env=stored_secrets.environment(os.environ, add, drop),
                output=output,
            )
        except proc.CannotStart as error:
            return False, f"the SQL program could not be started: {error}"
        try:
            limit = time.monotonic() + within_s
            while (code := child.poll()) is None:
                if time.monotonic() >= limit:
                    return False, f"it did not answer within {within_s:g} seconds"
                time.sleep(0.05)
        finally:
            if child.poll() is None:  # timed out, or the wait was cut short
                child.kill_tree()
        try:
            text = output.read_text(encoding="utf-8", errors="replace")
        except OSError as error:
            return False, f"the SQL program's answer could not be read ({type(error).__name__})"
    finally:
        try:
            sql_files.remove(output)
        except OSError:  # still held once waited for: left in the logs folder
            pass
    return code == 0, _sentence(text, code)


def _sentence(text: str, code: int) -> str:
    """The program's last line of its own, without its `cats-eye: ` and its full stop. Only those
    lines have the password's text taken out, so no other line is ever shown."""
    own = [line for line in text.splitlines() if line.startswith(_OWN)]
    if not own:
        return f"the SQL program gave no answer (it ended with code {code})"
    return own[-1].removeprefix(_OWN).strip().removesuffix(".")
