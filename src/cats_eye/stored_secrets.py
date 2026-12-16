"""Stored secrets: what each one is, and changing them.

A stored secret has a name and one or both of two sources: a kept copy of its value, in the
password store under `item(name)`, and a file with the key to read in it. The database holds only
the name, whether a copy is kept, and the file's path and key. A value is never written there,
nor into a refusal: a password store that fails is named by its kind only, in the words of
`secrets.Unavailable`.

The command line and the page change them only through `change`, and say first what it will do
with `preview`. When a job starts, `look_up_while` finds the values it is given, and `look_up`
when its check starts: both on a thread of their own, through `give`'s rules. The settings page
reads each secret's states through `States`, within a time limit."""

import contextlib
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Collection, Hashable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, cast

from cats_eye import db, secret_files, secrets, store
from cats_eye.model import SECRET_NAME, Job
from cats_eye.paths import is_full

if TYPE_CHECKING:  # connections imports this module
    from cats_eye.connections import Connection

NAME = SECRET_NAME  # used with fullmatch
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
_NO_FILE = "a key needs the file to read it in"
NOT_FULL = "the file must be given as a full path"
_NOTHING_LEFT = "it would have nothing left to give; remove it instead"


def item(name: str) -> str:
    """The name of a secret's kept copy in the password store."""
    return f"secret:{name}"


def check_name(name: str) -> None:
    """`Refused` when `name` cannot be a stored secret's name."""
    if not NAME.fullmatch(name):
        raise Refused(_BAD_NAME)


def check_value(typed: str) -> None:
    """`Refused`, as `change` would refuse it, when the value as typed cannot be kept: so it is
    said before the value is asked for a second time."""
    _value(typed)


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
    value: str | None = field(default=None, repr=False)
    file: str | None = None
    key: str | None = None


class Refused(Exception):
    """The act was not done. The text is the reason."""


@dataclass(frozen=True)
class _Plan:
    """What an act will do: the row afterwards (None: deleted), the value to keep, whether to
    forget the kept copy, the lines that say it before and after, and whether the row kept no
    copy before, so a value put for it is the only copy there is."""

    after: Secret | None
    value: str | None = field(repr=False)
    forget: bool
    will: tuple[str, ...]
    done: tuple[str, ...]
    first_copy: bool = False


def preview(conn: sqlite3.Connection, act: Act) -> list[str]:
    """The lines saying what the act would do, or `Refused`. It writes nothing."""
    with store.one_reading(conn):
        return list(_plan(conn, act).will)


def change(conn: sqlite3.Connection, act: Act) -> list[str]:
    """Do the act and give the lines saying what was done, or raise `Refused`.

    The password store is used with no transaction open: it can wait on the person, as a
    Keychain dialog does, and meanwhile the scheduler and the runners must still be able to
    write. So the act is planned, the store is used, and then the row is written in a short
    transaction that plans the act again from the row as it is by then. A value is put before
    the row is written, so a store that fails leaves no row; a kept copy is forgotten before the
    row is written, so a store that fails leaves the row as it was. A refusal of the first plan
    changes nothing.

    When the second plan refuses (the secret was changed meanwhile), that refusal is raised. When
    it refuses or the row cannot be written, a value just put for a row that kept no copy is
    forgotten again, if the store lets it; a kept copy already forgotten stays forgotten."""
    with store.one_reading(conn):
        plan = _plan(conn, act)
    if plan.value is not None:
        try:
            secrets.put(item(act.name), plan.value)
        except secrets.Unavailable as error:
            raise Refused(f"the value was not kept: {error}") from None
    if plan.forget:
        try:
            secrets.forget(item(act.name))
        except secrets.Unavailable as error:
            raise Refused(f"the kept copy was not forgotten: {error}") from None
    try:
        with db.transaction(conn):
            again = _plan(conn, act)
            if again.after is None:
                store.delete_stored_secret(conn, act.name)
            else:
                store.put_stored_secret(conn, again.after)
    except (Refused, sqlite3.Error):
        if plan.value is not None and plan.first_copy:
            # A copy no row says is kept is never read, so one left behind does no harm.
            with contextlib.suppress(secrets.Unavailable):
                secrets.forget(item(act.name))
        raise
    return list(again.done)


def _plan(conn: sqlite3.Connection, act: Act) -> _Plan:
    if act.kind not in _KINDS:
        raise ValueError(f"no such act on a stored secret: {act.kind!r}")
    name = act.name
    check_name(name)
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
    path = None if act.file is None else clean_path(act.file)
    key = None if act.key is None else act.key.strip() or None
    if path is not None and key is None:
        raise Refused(_NO_KEY)
    if path is None and key is not None:
        raise Refused(_NO_FILE)
    if path is not None and not is_full(path):
        raise Refused(NOT_FULL)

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
        return _Plan(after, value, False, (will,), (f"{name} is added.",), first_copy=True)

    wills: list[str] = []
    dones: list[str] = []
    if value is not None:
        wills.append(f"The kept copy of {name} will be {'replaced' if before.keep else 'kept'}.")
        dones.append(f"The kept copy of {name} is saved.")
    if path is not None:
        when = " when it has no kept copy" if after.keep else ""
        wills.append(f"{name} will be read from {source}{when}.")
        dones.append(f"The file of {name} is saved.")
    return _Plan(after, value, False, tuple(wills), tuple(dones), first_copy=not before.keep)


def users(name: str, jobs: Iterable[Job], defined: Iterable["Connection"]) -> list[str]:
    """Who uses the stored secret, as a list says it: the jobs that name it, in their order, then
    each database connection whose password it is, as `the database connection warehouse`."""
    named = [job.name for job in jobs if name in job.secrets.values()]
    return named + [f"the database connection {c.name}" for c in defined if c.password == name]


def _refuse_if_used(conn: sqlite3.Connection, name: str) -> None:
    """Refused while a job or a database connection names the secret: those named, in order of
    name, the jobs first."""
    users = [job.name for job in store.jobs(conn).values() if name in job.secrets.values()]
    if len(users) == 1:
        raise Refused(f'"{name}" is used by {users[0]}; change that job first')
    if users:
        raise Refused(f'"{name}" is used by {", ".join(users)}; change those jobs first')
    named = [c.name for c in store.connections(conn).values() if c.password == name]
    if len(named) == 1:
        raise Refused(f'"{name}" is the password of {named[0]}; change that connection first')
    if named:
        raise Refused(
            f'"{name}" is the password of {", ".join(named)}; change those connections first'
        )


def _value(typed: str) -> str:
    """The value without the spaces, tabs and line breaks around it, as pasting from a web page
    leaves them, no-break spaces among them: a value never starts or ends with one."""
    value = typed.strip()
    if not value:
        raise Refused(_NO_VALUE)
    if len(value.encode("utf-16-le", "surrogatepass")) > MAX_BYTES:
        raise Refused(_TOO_LONG)
    return value


def clean_path(typed: str) -> str:
    """The path without the spaces around it, then without one pair of surrounding double quotes,
    as Windows' "Copy as path" gives it."""
    path = typed.strip()
    if len(path) >= 2 and path[0] == path[-1] == '"':
        path = path[1:-1]
    return path


def kept_state(secret: Secret) -> str | None:
    """The state of a secret's kept copy in words, read from the password store: None when it
    keeps no copy, else "stored", "missing" or "cannot be read (<the store's safe text>)"."""
    if not secret.keep:
        return None
    try:
        value = secrets.get(item(secret.name))
    except secrets.Unavailable as error:
        return f"cannot be read ({error})"
    return "stored" if value else "missing"


def file_state(secret: Secret) -> str | None:
    """The state of a secret's file in words, read now and on its own: None when it has no file,
    else "found", the problem's words, or the kind of error only."""
    if secret.file is None or secret.file_key is None:
        return None
    try:
        secret_files.read(secret.file, secret.file_key)
    except secret_files.FileProblem as problem:
        return str(problem)
    except Exception as error:
        return f"the file cannot be read: {type(error).__name__}"
    return "found"


# ---------------------------------------------------------------- the states the page shows


class States:
    """The states of the stored secrets' kept copies and files as the settings page shows them
    (`kept_state`, `file_state`), and the keys of a file it names (`secret_files.keys`), each read
    on a thread of its own, so that the page is answered within its time limit: a file on a share
    that does not answer, or a password store waiting on a dialog, can hold a read for a long time,
    and the dashboard has only a few threads to answer with.

    At most one read of the same thing is under way at a time: of a secret's kept copy, of a
    secret's file with its key, of the keys of one file. A page asked again meanwhile waits for
    that read, or says it did not answer, so asking again and again never starts more. A secret
    pointed at another file is another read: the read of the old one is left to end on its own.
    The threads only read; nothing waits for them at shutdown. The command line uses `kept_state`,
    `file_state` and `secret_files.keys` directly: it may wait."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._reading: dict[Hashable, _Read[object]] = {}  # by what each reads

    def of(
        self, defined: Mapping[str, Secret], *, within_s: float
    ) -> dict[str, tuple[str | None, str | None]]:
        """Each secret's kept state and file state, by name, read within `within_s` seconds in
        all. A state not read by then is said not to have answered."""
        deadline = time.monotonic() + within_s
        reads = {name: (self._kept(secret), self._file(secret)) for name, secret in defined.items()}
        late = _seconds(within_s)
        return {
            name: (
                _state_by(kept, deadline, f"did not answer within {late}", _kept_failed),
                _state_by(found, deadline, f"the file did not answer within {late}", _file_failed),
            )
            for name, (kept, found) in reads.items()
        }

    def keys(self, path: str, *, within_s: float) -> list[str]:
        """The keys in the file at `path`, as `secret_files.keys` gives them, read within
        `within_s` seconds. `secret_files.FileProblem` when the file cannot give them, as when it
        did not answer by then; any other error as the read raised it."""
        read = self._start((KEYS, path), lambda: secret_files.keys(path))
        if not read.done.wait(within_s):
            raise secret_files.FileProblem(f"did not answer within {_seconds(within_s)}")
        return cast(list[str], read.result())

    def _kept(self, secret: Secret) -> "_Read[object] | None":
        if not secret.keep:
            return None
        return self._start((KEPT, secret.name), lambda: kept_state(secret))

    def _file(self, secret: Secret) -> "_Read[object] | None":
        if secret.file is None or secret.file_key is None:
            return None
        return self._start(
            (FILE, secret.name, secret.file, secret.file_key), lambda: file_state(secret)
        )

    def _start(self, what: Hashable, work: Callable[[], object]) -> "_Read[object]":
        """The read of `what` under way, or a new one doing `work`. A read whose thread cannot
        start (a PC out of threads) ends at once with that error, and is let go: the next ask
        tries again."""
        with self._lock:
            under_way = self._reading.get(what)
            if under_way is not None:
                return under_way
            read = _Read(what, work)
            self._reading[what] = read
        try:
            threading.Thread(
                target=read.run, args=(self._ended,), name="secret-state", daemon=True
            ).start()
        except Exception as error:
            read.failed(error, self._ended)
        return read

    def _ended(self, read: "_Read[object]") -> None:
        with self._lock:
            if self._reading.get(read.what) is read:
                del self._reading[read.what]


class _Read[T]:
    """One read of `what`, doing `work`. `done` is set once `result` gives what it gave."""

    def __init__(self, what: Hashable, work: Callable[[], T]) -> None:
        self.what = what
        self._work = work
        self._value: T | None = None
        self._error: Exception | None = None
        self.done = threading.Event()

    def run(self, ended: Callable[["_Read[T]"], None]) -> None:
        try:
            self._value = self._work()
        except Exception as error:
            self._error = error
        finally:
            self.done.set()
            ended(self)

    def failed(self, error: Exception, ended: Callable[["_Read[T]"], None]) -> None:
        """The read could not be started: it ends with `error`."""
        self._error = error
        self.done.set()
        ended(self)

    def result(self) -> T:
        """What the work gave, or the error it raised, raised again. Only once `done` is set."""
        if self._error is not None:
            raise self._error
        return cast(T, self._value)


KEYS = "keys"  # what `States` reads: the keys of a file


def _seconds(within_s: float) -> str:
    return f"{within_s:g} second{'' if within_s == 1 else 's'}"


def _kept_failed(kind: str) -> str:
    return f"cannot be read ({kind})"


def _file_failed(kind: str) -> str:
    return f"the file cannot be read: {kind}"


def _state_by(
    read: _Read[object] | None, deadline: float, late: str, failed: Callable[[str], str]
) -> str | None:
    """The state `read` gives by `deadline` (a `time.monotonic` moment), else `late`; None when
    there is no read. A read that raised gives `failed` of the error's kind: neither reader
    raises, nor should a thread fail to start, but should one, only its kind is said."""
    if read is None:
        return None
    if not read.done.wait(max(0.0, deadline - time.monotonic())):
        return late
    try:
        return cast(str | None, read.result())
    except Exception as error:
        return failed(type(error).__name__)


# ---------------------------------------------------------------- giving the values at start

# Where a value came from, as recorded for each start (spec 5.4).
KEPT = "kept"
FILE = "file"
NONE = "none"
UNKNOWN = "unknown"


@dataclass(frozen=True)
class Given:
    """What became of one entry of a job's secrets as it started: names, the source word, the
    reason a source gave nothing, and the line said in the output. Never the value."""

    env_name: str
    secret: str
    source: str
    reason: str | None
    line: str


def give(
    wanted: Mapping[str, str],
    defined: Mapping[str, Secret],
    *,
    read_kept: Callable[[str], str | None] = secrets.get,
    read_file: Callable[[str, str], str] = secret_files.read,
    labels: Mapping[str, str] | None = None,
) -> tuple[dict[str, str], list[Given]]:
    """The values to add to the environment, by environment name, and one `Given` per entry of
    `wanted` (environment name → secret name), in its order. Each comes from the kept copy if the
    secret keeps one, else from its file if it has one, else not at all. It never raises: a
    source that fails is a reason, named by the kind of error only. A line names an entry by its
    label in `labels` (environment name → words), if it has one, else by its environment name."""
    values: dict[str, str] = {}
    given: list[Given] = []
    for value, one in _each(wanted, defined, read_kept, read_file, labels or {}):
        if value is not None:
            values[one.env_name] = value
        given.append(one)
    return values, given


def _each(
    wanted: Mapping[str, str],
    defined: Mapping[str, Secret],
    read_kept: Callable[[str], str | None],
    read_file: Callable[[str, str], str],
    labels: Mapping[str, str],
) -> Iterator[tuple[str | None, Given]]:
    """`give`'s value (None: not given) and `Given` for each entry, one at a time, in order."""
    for env_name, name in wanted.items():
        label = labels.get(env_name, env_name)
        yield _give_one(env_name, name, defined.get(name), read_kept, read_file, label)


def _not_given(env_name: str, name: str, source: str, reason: str, label: str) -> Given:
    return Given(env_name, name, source, reason, f"cats-eye: {label} was not given: {reason}.")


def _give_one(
    env_name: str,
    name: str,
    secret: Secret | None,
    read_kept: Callable[[str], str | None],
    read_file: Callable[[str, str], str],
    label: str,
) -> tuple[str | None, Given]:
    said = f"cats-eye: {label}"
    if secret is None:
        why = f'there is no stored secret "{name}" here'
        return None, _not_given(env_name, name, UNKNOWN, why, label)
    reasons: list[str] = []
    if secret.keep:
        try:
            value = read_kept(item(name))
        except secrets.Unavailable as error:
            reasons.append(str(error))  # its text is built to be safe
        except Exception as error:
            reasons.append(f"the password store failed: {type(error).__name__}")
        else:
            if value:
                line = f'{said} is the kept copy of the stored secret "{name}".'
                return value, Given(env_name, name, KEPT, None, line)
            reasons.append(f'the stored secret "{name}" has no kept copy here')
    if secret.file is not None and secret.file_key is not None:
        try:
            value = read_file(secret.file, secret.file_key)
        except secret_files.FileProblem as problem:
            reasons.append(f"the file {secret.file} {problem.phrase}")
        except Exception as error:
            reasons.append(f"the file {secret.file} cannot be read: {type(error).__name__}")
        else:
            if reasons:  # the kept copy was missing, or the store failed
                line = f"{said} comes from the file {secret.file}, because {reasons[0]}."
                return value, Given(env_name, name, FILE, reasons[0], line)
            line = f"{said} comes from the file {secret.file}."
            return value, Given(env_name, name, FILE, None, line)
    if not reasons:  # neither source: `change` never leaves a secret so
        reasons.append(f'the stored secret "{name}" has no kept copy here')
    return None, _not_given(env_name, name, NONE, " and ".join(reasons), label)


# ---------------------------------------------------------------- looking them up at start


@dataclass(frozen=True)
class Found:
    """What a job's secrets gave as it or its check started: the values to add, by environment
    name; one `Given` per entry, in the job's order; the names not given, to take out of the
    environment it inherits; and, for the log, why some were not looked up (by kind only)."""

    values: Mapping[str, str] = field(repr=False)
    given: tuple[Given, ...]
    drop: tuple[str, ...]
    trouble: str | None = None


NOTHING = Found({}, (), ())  # a job that names no stored secret: nothing is looked up


def look_up(
    home: Path,
    wanted: Mapping[str, str],
    *,
    within_s: float,
    labels: Mapping[str, str] | None = None,
) -> Found:
    """The values of `wanted` (environment name → secret name), as the scheduler starts a check,
    waiting at most `within_s` seconds, so that its tick is never held up for long. An entry not
    looked up by then is not given, saying so; the lookup is left to end on its own. A line names
    an entry by its label in `labels`, if it has one (`give`)."""
    lookup = _Lookup(home, wanted, labels or {})
    if lookup.done.wait(within_s):
        return lookup.found(None)
    return lookup.found(f"{within_s:g} seconds")


def look_up_while(
    home: Path,
    wanted: Mapping[str, str],
    go_on: Callable[[], bool],
    *,
    every_s: float,
    labels: Mapping[str, str] | None = None,
) -> Found | None:
    """The values of `wanted`, as a runner starts a try, for as long as they take. `go_on` is
    called first and then every `every_s` seconds while they are looked up; it keeps the run's
    heartbeat and looks for a stop request. None, at once, when it says not to go on: the try is
    not to start. A line names an entry by its label in `labels`, if it has one (`give`)."""
    if not go_on():
        return None
    lookup = _Lookup(home, wanted, labels or {})
    while not lookup.done.wait(every_s):
        if not go_on():
            return None
    return lookup.found(None)


def output_lines(given: Sequence[Given]) -> bytes:
    """The lines said before a command's own output, as UTF-8. Anything that cannot be written in
    it is escaped, so writing them never fails for their text."""
    return "".join(f"{one.line}\n" for one in given).encode(errors="backslashreplace")


class _Lookup:
    """The values of a job's secrets, looked up on a thread of their own, so the one waiting
    keeps its heartbeat or stops waiting: a file on a share that does not answer, or a password
    store waiting on a dialog, can hold a read for a long time. The thread only reads."""

    def __init__(self, home: Path, wanted: Mapping[str, str], labels: Mapping[str, str]) -> None:
        self._wanted = dict(wanted)
        self._labels = dict(labels)
        self._got: list[tuple[str | None, Given]] = []  # in the order of `wanted`
        self._trouble: str | None = None
        self._lock = threading.Lock()
        self.done = threading.Event()
        threading.Thread(target=self._work, args=(home,), name="secrets", daemon=True).start()

    def _work(self, home: Path) -> None:
        try:
            try:
                defined = _defined(home)
            except Exception as error:
                kind = type(error).__name__
                reason = f"the stored secrets could not be read here: {kind}"
                with self._lock:
                    self._trouble = f"the stored secrets could not be read ({kind})"
                    for env_name, name in self._wanted.items():
                        one = _not_given(env_name, name, NONE, reason, self._label(env_name))
                        self._got.append((None, one))
                return
            # The readers as they are now, not as `give` bound them: a test can stand in for one.
            for pair in _each(self._wanted, defined, secrets.get, secret_files.read, self._labels):
                with self._lock:
                    self._got.append(pair)
        finally:
            self.done.set()

    def found(self, waited: str | None) -> Found:
        """What was found so far. Each entry not looked up yet is not given: it took longer than
        `waited`, or (only should the thread have failed) it could not be looked up."""
        with self._lock:
            got, trouble = list(self._got), self._trouble
        values = {one.env_name: value for value, one in got if value is not None}
        given = [one for _, one in got]
        rest = [(env_name, name) for env_name, name in self._wanted.items()][len(given) :]
        if rest:
            why = "it could not be looked up"
            if waited is not None:
                why = f"looking it up took longer than {waited}"
                trouble = f"looking them up took longer than {waited}"
            given += [
                _not_given(env_name, name, NONE, why, self._label(env_name))
                for env_name, name in rest
            ]
        drop = tuple(env_name for env_name in self._wanted if env_name not in values)
        return Found(values, tuple(given), drop, trouble)

    def _label(self, env_name: str) -> str:
        return self._labels.get(env_name, env_name)


def _defined(home: Path) -> dict[str, Secret]:
    """The stored secrets, read on a connection of this thread's own."""
    conn = db.connect(home)
    try:
        return store.stored_secrets(conn)
    finally:
        conn.close()


def environment(
    base: Mapping[str, str],
    add: Mapping[str, str],
    drop: Collection[str],
    *,
    any_case: bool = os.name == "nt",
) -> dict[str, str]:
    """`base` with `add` over it and the names in `drop` taken out of `base`: a name a job lists
    under its secrets comes only from cats-eye, never from the account's own environment (spec
    5.4). A name in `add` is always given. With `any_case`, as on Windows, a name is the same
    whatever its case: a name in `base` that `add` or `drop` names in another case is taken out,
    so the child is never given both, and a name in `drop` never takes out one in `add`."""
    if any_case:
        covered = {name.upper() for name in [*add, *drop]}
        kept = {key: value for key, value in base.items() if key.upper() not in covered}
    else:
        kept = {key: value for key, value in base.items() if key not in drop}
    return {**kept, **add}
