"""How the runner and the scheduler start the SQL program for an export or a query check: its
arguments, and the stored secret its connection's password comes from. It does not import
SQLAlchemy: only the program itself does at module level (and `connections`, inside the function
that checks an Other URL)."""

import os
import sys
import time
from collections.abc import Mapping
from pathlib import Path

from cats_eye import db, paths, proc, store, stored_secrets
from cats_eye.connections import Connection, password_env
from cats_eye.stored_secrets import NONE, UNKNOWN, Found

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
    started with the password from its stored secret, and its last line is the sentence. A
    password's stored secret that gives no value is said instead, and nothing is started: a
    sign-in refused for want of it would hide why. Whether it connected, and the sentence."""
    conn = db.connect(home)
    try:
        c = store.connections(conn).get(name)
    finally:
        conn.close()
    found = stored_secrets.look_up(home, wanted(c), within_s=10)
    for given in found.given:
        if given.source in (NONE, UNKNOWN):
            return False, f"the stored secret {given.secret} gave no value: {given.reason}"
    add, drop = environment(name, {}, found)
    logs = paths.logs_dir(home)
    logs.mkdir(parents=True, exist_ok=True)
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
        limit = time.monotonic() + within_s
        while (code := child.poll()) is None:
            if time.monotonic() >= limit:
                child.kill_tree()
                return False, f"it did not answer within {within_s:g} seconds"
            time.sleep(0.05)
        text = output.read_text(encoding="utf-8", errors="replace")
    finally:
        try:
            output.unlink(missing_ok=True)
        except OSError:  # Windows can hold it for a moment after the program ends
            pass
    lines = [line for line in text.splitlines() if line.strip()]
    sentence = lines[-1] if lines else "the SQL program said nothing"
    sentence = sentence.removeprefix("cats-eye: ").removesuffix(".")
    return code == 0, sentence
