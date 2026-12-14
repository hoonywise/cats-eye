"""Stored secrets: what each one is, and changing them.

A stored secret has a name and one or both of two sources: a kept copy of its value, in the
password store under `item(name)`, and a file with the key to read in it. The database holds only
the name, whether a copy is kept, and the file's path and key. A value is never written there,
nor into a refusal: a password store that fails is named by its kind only, in the words of
`secrets.Unavailable`.

The command line and the page change them only through `change`, and say first what it will do
with `preview`."""

import os
import re
import sqlite3
from dataclasses import dataclass, replace

from cats_eye import db, secrets, store

NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")  # used with fullmatch
# The most a value may hold, in bytes as Windows Credential Manager keeps it: UTF-16, two bytes a
# letter (four beyond U+FFFF), so 1,280 plain letters.
MAX_BYTES = 2560

_KINDS = ("set", "forget", "unfile", "remove")
_BAD_NAME = (
    "a stored secret's name uses lowercase letters, digits and single hyphens, like report-token"
)
_NO_SOURCE = "give a value to keep, or a file and the key to read in it"
_NO_VALUE = "no value was given"
_TOO_LONG = f"the value is longer than the password store can keep ({MAX_BYTES:,} bytes)"
_NO_KEY = "a file needs the key to read in it"
_NOT_FULL = "the file must be given as a full path"
_NOTHING_LEFT = "it would have nothing left to give; remove it instead"


def item(name: str) -> str:
    """The name of a secret's kept copy in the password store."""
    return f"secret:{name}"


@dataclass(frozen=True)
class Secret:
    """A stored secret: whether it keeps a copy, and the file and the key to read in it."""

    name: str
    keep: bool
    file: str | None = None
    file_key: str | None = None


@dataclass(frozen=True)
class Act:
    """A change to a stored secret. `kind` is "set", "forget", "unfile" or "remove". Only "set"
    uses `value`, `file` and `key`, each as it was typed: it is cleaned before use."""

    kind: str
    name: str
    value: str | None = None
    file: str | None = None
    key: str | None = None


class Refused(Exception):
    """The act was not done. The text is the reason."""


@dataclass(frozen=True)
class _Plan:
    """What an act will do: the row afterwards (None: deleted), the value to keep, whether to
    forget the kept copy, and the lines that say it before and after."""

    after: Secret | None
    value: str | None
    forget: bool
    will: tuple[str, ...]
    done: tuple[str, ...]


def preview(conn: sqlite3.Connection, act: Act) -> list[str]:
    """The lines saying what the act would do, or `Refused`. It writes nothing."""
    with store.one_reading(conn):
        return list(_plan(conn, act).will)


def change(conn: sqlite3.Connection, act: Act) -> list[str]:
    """Do the act and give the lines saying what was done, or raise `Refused` with nothing changed.

    It is one transaction. A value is put in the password store before the row is written, so a
    store that fails leaves no row. A kept copy is forgotten after the row is written, so a store
    that fails takes the row back."""
    with db.transaction(conn):
        plan = _plan(conn, act)
        if plan.value is not None:
            try:
                secrets.put(item(act.name), plan.value)
            except secrets.Unavailable as error:
                raise Refused(f"the value was not kept: {error}") from None
        if plan.after is None:
            store.delete_stored_secret(conn, act.name)
        else:
            store.put_stored_secret(conn, plan.after)
        if plan.forget:
            try:
                secrets.forget(item(act.name))
            except secrets.Unavailable as error:
                raise Refused(f"the kept copy was not forgotten: {error}") from None
    return list(plan.done)


def _plan(conn: sqlite3.Connection, act: Act) -> _Plan:
    if act.kind not in _KINDS:
        raise ValueError(f"no such act on a stored secret: {act.kind!r}")
    name = act.name
    if not NAME.fullmatch(name):
        raise Refused(_BAD_NAME)
    before = store.stored_secrets(conn).get(name)
    if act.kind == "set":
        return _set(act, before)
    if before is None:
        raise Refused(f'there is no stored secret "{name}"')
    if act.kind == "forget":
        if before.file is None:
            raise Refused(_NOTHING_LEFT)
        return _Plan(
            replace(before, keep=False),
            None,
            True,
            (f"The kept copy of {name} will be forgotten.",),
            (f"The kept copy of {name} is forgotten.",),
        )
    if act.kind == "unfile":
        if not before.keep:
            raise Refused(_NOTHING_LEFT)
        return _Plan(
            replace(before, file=None, file_key=None),
            None,
            False,
            (f"{name} will no longer be read from a file.",),
            (f"The file of {name} is removed.",),
        )
    _refuse_if_used(conn, name)
    copy = ", with its kept copy" if before.keep else ""
    will, done = f"{name} will be removed{copy}.", f"{name} is removed."
    # A secret that keeps no copy never touches the store, so a store that fails cannot stop it.
    return _Plan(None, None, before.keep, (will,), (done,))


def _set(act: Act, before: Secret | None) -> _Plan:
    """Keep a copy, set the file, or both; a secret of a new name is added."""
    name = act.name
    if act.value is None and act.file is None:
        raise Refused(_NO_SOURCE)
    value = None if act.value is None else _value(act.value)
    path = None if act.file is None else _path(act.file)
    key = None if act.key is None else act.key.strip() or None
    if (path is None) != (key is None):
        raise Refused(_NO_KEY)
    if path is not None and not _full(path):
        raise Refused(_NOT_FULL)

    after = before or Secret(name, False)
    if value is not None:
        after = replace(after, keep=True)
    if path is not None:
        after = replace(after, file=path, file_key=key)
    source = f"{path} → {key}"

    if before is None:
        if path is None:
            will = f"{name} will be added, with a kept copy."
        elif value is None:
            will = f"{name} will be added, read from {source}."
        else:
            will = (
                f"{name} will be added, with a kept copy, read from {source} when that is missing."
            )
        return _Plan(after, value, False, (will,), (f"{name} is added.",))

    wills: list[str] = []
    dones: list[str] = []
    if value is not None:
        wills.append(f"The kept copy of {name} will be {'replaced' if before.keep else 'kept'}.")
        dones.append(f"The kept copy of {name} is saved.")
    if path is not None:
        when = " when it has no kept copy" if after.keep else ""
        wills.append(f"{name} will be read from {source}{when}.")
        dones.append(f"The file of {name} is saved.")
    return _Plan(after, value, False, tuple(wills), tuple(dones))


def _refuse_if_used(conn: sqlite3.Connection, name: str) -> None:
    """Refused while a job names the secret: the jobs named, in order of name."""
    users = [
        job.name
        for job in store.jobs(conn).values()
        # A job names stored secrets once the jobs file reads them; until then none does.
        if name in getattr(job, "secrets", {}).values()
    ]
    if len(users) == 1:
        raise Refused(f'"{name}" is used by {users[0]}; change that job first')
    if users:
        raise Refused(f'"{name}" is used by {", ".join(users)}; change those jobs first')


def _value(typed: str) -> str:
    """The value without the spaces, tabs and line breaks around it, as pasting from a web page
    leaves them."""
    value = typed.strip(" \t\r\n")
    if not value:
        raise Refused(_NO_VALUE)
    if len(value.encode("utf-16-le", "surrogatepass")) > MAX_BYTES:
        raise Refused(_TOO_LONG)
    return value


def _path(typed: str) -> str:
    """The path without the spaces around it, then without one pair of surrounding double quotes,
    as Windows' "Copy as path" gives it."""
    path = typed.strip()
    if len(path) >= 2 and path[0] == path[-1] == '"':
        path = path[1:-1]
    return path


def _full(path: str) -> bool:
    """A full path. On Windows it starts with a drive or a share: `\\reports\\.env` alone would
    be read on whatever drive is current."""
    return os.path.isabs(path) and (os.name != "nt" or bool(os.path.splitdrive(path)[0]))
