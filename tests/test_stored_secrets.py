import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import keyring
import pytest

from cats_eye import db, secret_files, secrets, store, stored_secrets
from cats_eye.clock import utc
from cats_eye.connections import Connection
from cats_eye.model import Job, State
from cats_eye.secret_files import FileProblem
from cats_eye.stored_secrets import (
    FILE,
    KEPT,
    NONE,
    UNKNOWN,
    Act,
    Given,
    Refused,
    Secret,
    change,
    environment,
    give,
    item,
    look_up,
    look_up_while,
    output_lines,
    preview,
)
from tests.builders import job
from tests.conftest import FakeKeyring, RaisingKeyring
from tests.helpers import wait_until

ITEM = ("cats-eye", "secret:report-token")
NOW = utc(2026, 12, 13, 16)
ENV_FILE = r"C:\work\reports\.env"  # only ever handed to a stub reader


def conn_for(home: Path) -> sqlite3.Connection:
    return db.connect(home)


def _env_file(tmp_path: Path) -> Path:
    """Where a made-up project keeps its token. It need not be there: a file is read only when a
    job starts."""
    return tmp_path / "reports" / ".env"


def _save_jobs(conn: sqlite3.Connection, *jobs: Job) -> None:
    empty = State({}, (), (), NOW, NOW)
    with db.transaction(conn):
        store.save_state(conn, empty, State({j.key: j for j in jobs}, (), (), NOW, NOW), NOW)


def _reason(caught: pytest.ExceptionInfo[Refused]) -> str:
    return str(caught.value)


def test_a_secret_is_added_with_a_kept_copy_that_is_only_in_the_store(
    home: Path, fake_keyring: FakeKeyring
):
    conn = conn_for(home)
    assert change(conn, Act("set", "report-token", value="tok-123")) == ["report-token is added."]
    assert store.stored_secrets(conn)["report-token"] == Secret("report-token", True)
    assert item("report-token") == "secret:report-token"
    assert fake_keyring.stored[ITEM] == "tok-123"
    files = list(home.glob("cats-eye.db*"))
    assert files
    for path in files:
        assert b"tok-123" not in path.read_bytes(), path.name


def test_a_secret_read_from_a_file_keeps_only_the_path_and_key(
    home: Path, fake_keyring: FakeKeyring, tmp_path: Path
):
    path = _env_file(tmp_path)
    conn = conn_for(home)
    done = change(conn, Act("set", "report-token", file=str(path), key="TOKEN"))
    assert done == ["report-token is added."]
    assert store.stored_secrets(conn) == {
        "report-token": Secret("report-token", False, str(path), "TOKEN")
    }
    assert fake_keyring.stored == {}


def test_preview_says_what_would_happen_and_writes_nothing(
    home: Path, fake_keyring: FakeKeyring, tmp_path: Path
):
    path = _env_file(tmp_path)
    conn = conn_for(home)
    act = Act("set", "report-token", value="tok-123", file=str(path), key="TOKEN")
    assert preview(conn, act) == [
        f"report-token will be added, with a kept copy, read from {path} → TOKEN "
        "when that is missing."
    ]
    assert store.stored_secrets(conn) == {}
    assert fake_keyring.stored == {}


def test_the_secrets_are_given_in_name_order(home: Path, fake_keyring: FakeKeyring):
    conn = conn_for(home)
    change(conn, Act("set", "report-token", value="tok-123"))
    change(conn, Act("set", "other-token", value="tok-456"))
    assert list(store.stored_secrets(conn)) == ["other-token", "report-token"]


# ---------------------------------------------------------------- what each act says

Setup = Callable[[sqlite3.Connection, str], None]


def _nothing(conn: sqlite3.Connection, file: str) -> None:
    pass


def _kept(conn: sqlite3.Connection, file: str) -> None:
    change(conn, Act("set", "report-token", value="tok-123"))


def _filed(conn: sqlite3.Connection, file: str) -> None:
    change(conn, Act("set", "report-token", file=file, key="TOKEN"))


def _both(conn: sqlite3.Connection, file: str) -> None:
    change(conn, Act("set", "report-token", value="tok-123", file=file, key="TOKEN"))


_SAYS: list[tuple[str, Setup, Act, list[str], list[str]]] = [
    (
        "new, value only",
        _nothing,
        Act("set", "report-token", value="tok-123"),
        ["report-token will be added, with a kept copy."],
        ["report-token is added."],
    ),
    (
        "new, file only",
        _nothing,
        Act("set", "report-token", file="{file}", key="TOKEN"),
        ["report-token will be added, read from {file} → TOKEN."],
        ["report-token is added."],
    ),
    (
        "new, both",
        _nothing,
        Act("set", "report-token", value="tok-123", file="{file}", key="TOKEN"),
        [
            "report-token will be added, with a kept copy, read from {file} → TOKEN "
            "when that is missing."
        ],
        ["report-token is added."],
    ),
    (
        "a value for one with a copy",
        _kept,
        Act("set", "report-token", value="tok-456"),
        ["The kept copy of report-token will be replaced."],
        ["The kept copy of report-token is saved."],
    ),
    (
        "a value for one with none",
        _filed,
        Act("set", "report-token", value="tok-456"),
        ["The kept copy of report-token will be kept."],
        ["The kept copy of report-token is saved."],
    ),
    (
        "a file for one with a copy",
        _kept,
        Act("set", "report-token", file="{file}", key="TOKEN"),
        ["report-token will be read from {file} → TOKEN when it has no kept copy."],
        ["The file of report-token is saved."],
    ),
    (
        "a file for one with none",
        _filed,
        Act("set", "report-token", file="{file}", key="OTHER"),
        ["report-token will be read from {file} → OTHER."],
        ["The file of report-token is saved."],
    ),
    (
        "both for one with none",
        _filed,
        Act("set", "report-token", value="tok-456", file="{file}", key="OTHER"),
        [
            "The kept copy of report-token will be kept.",
            "report-token will be read from {file} → OTHER when it has no kept copy.",
        ],
        ["The kept copy of report-token is saved.", "The file of report-token is saved."],
    ),
    (
        "forget",
        _both,
        Act("forget", "report-token"),
        ["The kept copy of report-token will be forgotten."],
        ["The kept copy of report-token is forgotten."],
    ),
    (
        "unfile",
        _both,
        Act("unfile", "report-token"),
        ["report-token will no longer be read from a file."],
        ["The file of report-token is removed."],
    ),
    (
        "remove, with a copy",
        _kept,
        Act("remove", "report-token"),
        ["report-token will be removed, with its kept copy."],
        ["report-token is removed."],
    ),
    (
        "remove, with none",
        _filed,
        Act("remove", "report-token"),
        ["report-token will be removed."],
        ["report-token is removed."],
    ),
]


def _filled(act: Act, file: str) -> Act:
    if act.file is None:
        return act
    return Act(act.kind, act.name, act.value, act.file.format(file=file), act.key)


@pytest.mark.parametrize(
    ("setup", "act", "will", "done"),
    [case[1:] for case in _SAYS],
    ids=[case[0] for case in _SAYS],
)
def test_each_act_says_what_it_will_do_and_then_what_it_did(
    home: Path,
    fake_keyring: FakeKeyring,
    tmp_path: Path,
    setup: Setup,
    act: Act,
    will: list[str],
    done: list[str],
):
    file = str(_env_file(tmp_path))
    conn = conn_for(home)
    setup(conn, file)
    act = _filled(act, file)
    assert preview(conn, act) == [line.format(file=file) for line in will]
    assert change(conn, act) == [line.format(file=file) for line in done]


# ---------------------------------------------------------------- refusals

_BAD_NAME = (
    "a stored secret's name uses lowercase letters, digits and single hyphens, like report-token"
)
_NOTHING_LEFT = "it would have nothing left to give; remove it instead"


def _used_by_one(conn: sqlite3.Connection, file: str) -> None:
    _both(conn, file)
    named = {"REPORT_TOKEN": "report-token"}
    _save_jobs(conn, job("report-refresh", name="Report refresh", secrets=named))


def _used_by_two(conn: sqlite3.Connection, file: str) -> None:
    _both(conn, file)
    named = {"REPORT_TOKEN": "report-token"}
    _save_jobs(
        conn,
        job("a-refresh", name="Report refresh", secrets=named),
        job("b-export", name="Report export", secrets={"TOKEN": "report-token", **named}),
    )


_REFUSALS = [
    pytest.param(_nothing, Act("set", "Report_Token", value="tok-123"), _BAD_NAME, id="capitals"),
    pytest.param(_nothing, Act("set", "report--token", value="x"), _BAD_NAME, id="double hyphen"),
    pytest.param(_nothing, Act("set", "-report", value="x"), _BAD_NAME, id="leading hyphen"),
    pytest.param(_nothing, Act("set", "", value="x"), _BAD_NAME, id="empty name"),
    pytest.param(_kept, Act("forget", "report token"), _BAD_NAME, id="a space in a forget"),
    pytest.param(
        _nothing,
        Act("set", "report-token"),
        "give a value to keep, or a file and the key to read in it",
        id="no source",
    ),
    pytest.param(
        _nothing, Act("set", "report-token", value="   "), "no value was given", id="empty value"
    ),
    # Credential Manager keeps 2,560 bytes of UTF-16: two bytes a letter, four for one beyond
    # U+FFFF.
    pytest.param(
        _nothing,
        Act("set", "report-token", value="x" * 1281),
        "the value is longer than the password store can keep (2,560 bytes)",
        id="too long",
    ),
    pytest.param(
        _nothing,
        Act("set", "report-token", value="\U0001d431" * 641),
        "the value is longer than the password store can keep (2,560 bytes)",
        id="too long in UTF-16 bytes, not letters",
    ),
    pytest.param(
        _nothing,
        Act("set", "report-token", file="{file}"),
        "a file needs the key to read in it",
        id="a file without a key",
    ),
    pytest.param(
        _nothing,
        Act("set", "report-token", file="{file}", key="  "),
        "a file needs the key to read in it",
        id="a file with an empty key",
    ),
    pytest.param(
        _nothing,
        Act("set", "report-token", value="tok-123", key="TOKEN"),
        "a key needs the file to read it in",
        id="a key without a file",
    ),
    pytest.param(
        _nothing,
        Act("set", "report-token", file="reports/.env", key="TOKEN"),
        "the file must be given as a full path",
        id="a relative path",
    ),
    pytest.param(
        _nothing,
        Act("set", "report-token", file="\\reports\\.env", key="TOKEN"),
        "the file must be given as a full path",
        id="no drive",
    ),
    pytest.param(
        _nothing,
        Act("set", "report-token", file="", key="TOKEN"),
        "the file must be given as a full path",
        id="an empty path",
    ),
    pytest.param(
        _nothing,
        Act("forget", "report-token"),
        'there is no stored secret "report-token"',
        id="forget, none",
    ),
    pytest.param(
        _nothing,
        Act("unfile", "report-token"),
        'there is no stored secret "report-token"',
        id="unfile, none",
    ),
    pytest.param(
        _kept,
        Act("remove", "other-token"),
        'there is no stored secret "other-token"',
        id="remove, none",
    ),
    pytest.param(_kept, Act("forget", "report-token"), _NOTHING_LEFT, id="forget the only source"),
    pytest.param(_filed, Act("unfile", "report-token"), _NOTHING_LEFT, id="unfile the only source"),
    pytest.param(
        _used_by_one,
        Act("remove", "report-token"),
        '"report-token" is used by Report refresh; change that job first',
        id="used by one job",
    ),
    pytest.param(
        _used_by_two,
        Act("remove", "report-token"),
        '"report-token" is used by Report export, Report refresh; change those jobs first',
        id="used by two jobs",
    ),
]


@pytest.mark.parametrize(("setup", "act", "reason"), _REFUSALS)
def test_each_refusal_is_said_and_changes_nothing(
    home: Path,
    fake_keyring: FakeKeyring,
    tmp_path: Path,
    setup: Setup,
    act: Act,
    reason: str,
):
    file = str(_env_file(tmp_path))
    conn = conn_for(home)
    setup(conn, file)
    act = _filled(act, file)
    before = store.stored_secrets(conn), dict(fake_keyring.stored)
    with pytest.raises(Refused) as caught:
        preview(conn, act)
    assert _reason(caught) == reason
    with pytest.raises(Refused) as caught:
        change(conn, act)
    assert _reason(caught) == reason
    assert (store.stored_secrets(conn), fake_keyring.stored) == before


@pytest.mark.parametrize("value", ["x" * 1280, "é" * 1280, "\U0001d431" * 640])
def test_a_value_of_the_most_bytes_is_kept(home: Path, fake_keyring: FakeKeyring, value: str):
    conn = conn_for(home)
    change(conn, Act("set", "report-token", value=value))
    assert fake_keyring.stored[ITEM] == value


def test_an_act_of_no_known_kind_is_a_mistake(home: Path, fake_keyring: FakeKeyring):
    with pytest.raises(ValueError):
        change(conn_for(home), Act("rename", "report-token"))


# ---------------------------------------------------------------- what was typed


def test_a_pasted_value_loses_the_space_around_it(home: Path, fake_keyring: FakeKeyring):
    conn = conn_for(home)
    change(conn, Act("set", "report-token", value="  tok-123\r\n"))
    assert fake_keyring.stored[ITEM] == "tok-123"
    with pytest.raises(Refused) as caught:
        change(conn, Act("set", "other-token", value=" \n "))
    assert _reason(caught) == "no value was given"
    assert list(store.stored_secrets(conn)) == ["report-token"]


def test_a_pasted_value_loses_a_no_break_space_around_it(home: Path, fake_keyring: FakeKeyring):
    """A web page often puts a no-break space (U+00A0) beside what is copied from it."""
    conn = conn_for(home)
    change(conn, Act("set", "report-token", value=" tok-123 "))
    assert fake_keyring.stored[ITEM] == "tok-123"
    with pytest.raises(Refused) as caught:
        change(conn, Act("set", "other-token", value="  "))
    assert _reason(caught) == "no value was given"
    conn.close()


def test_a_quoted_path_loses_its_quotes(home: Path, fake_keyring: FakeKeyring, tmp_path: Path):
    path = _env_file(tmp_path)
    conn = conn_for(home)
    change(conn, Act("set", "report-token", file=f' "{path}"\n', key=" TOKEN "))
    assert store.stored_secrets(conn)["report-token"] == Secret(
        "report-token", False, str(path), "TOKEN"
    )


# ---------------------------------------------------------------- forgetting and removing


def test_forget_and_unfile_keep_at_least_one_source(
    home: Path, fake_keyring: FakeKeyring, tmp_path: Path
):
    path = _env_file(tmp_path)
    conn = conn_for(home)
    change(conn, Act("set", "report-token", value="tok-123", file=str(path), key="TOKEN"))
    assert change(conn, Act("forget", "report-token")) == [
        "The kept copy of report-token is forgotten."
    ]
    assert store.stored_secrets(conn)["report-token"] == Secret(
        "report-token", False, str(path), "TOKEN"
    )
    assert fake_keyring.stored == {}
    with pytest.raises(Refused) as caught:
        change(conn, Act("unfile", "report-token"))
    assert _reason(caught) == _NOTHING_LEFT


def test_unfile_keeps_the_copy(home: Path, fake_keyring: FakeKeyring, tmp_path: Path):
    conn = conn_for(home)
    _both(conn, str(_env_file(tmp_path)))
    change(conn, Act("unfile", "report-token"))
    assert store.stored_secrets(conn)["report-token"] == Secret("report-token", True)
    assert fake_keyring.stored == {ITEM: "tok-123"}


def test_remove_forgets_the_kept_copy(home: Path, fake_keyring: FakeKeyring, tmp_path: Path):
    conn = conn_for(home)
    _both(conn, str(_env_file(tmp_path)))
    assert change(conn, Act("remove", "report-token")) == ["report-token is removed."]
    assert store.stored_secrets(conn) == {}
    assert fake_keyring.stored == {}
    _kept(conn, "")
    del fake_keyring.stored[ITEM]  # the store lost it
    assert change(conn, Act("remove", "report-token")) == ["report-token is removed."]
    assert store.stored_secrets(conn) == {}


# ---------------------------------------------------------------- a password store that fails


def test_a_store_that_fails_is_said_by_its_kind(home: Path, raising_keyring: RaisingKeyring):
    conn = conn_for(home)
    with pytest.raises(Refused) as caught:
        change(conn, Act("set", "report-token", value="tok-123"))
    assert _reason(caught) == "the value was not kept: the password store failed: Exception"
    assert RaisingKeyring.SAID not in _reason(caught)
    assert store.stored_secrets(conn) == {}


@pytest.mark.parametrize("kind", ["forget", "remove"])
def test_a_store_that_fails_to_forget_changes_nothing(
    home: Path, fake_keyring: FakeKeyring, tmp_path: Path, kind: str
):
    conn = conn_for(home)
    _both(conn, str(_env_file(tmp_path)))
    before = store.stored_secrets(conn)
    keyring.set_keyring(RaisingKeyring())  # the fixture puts the fake one back afterwards
    with pytest.raises(Refused) as caught:
        change(conn, Act(kind, "report-token"))
    assert _reason(caught) == (
        "the kept copy was not forgotten: the password store failed: Exception"
    )
    assert RaisingKeyring.SAID not in _reason(caught)
    assert store.stored_secrets(conn) == before


def test_removing_a_secret_with_no_copy_does_not_need_the_store(
    home: Path, raising_keyring: RaisingKeyring, tmp_path: Path
):
    conn = conn_for(home)
    _filed(conn, str(_env_file(tmp_path)))
    assert change(conn, Act("remove", "report-token")) == ["report-token is removed."]
    assert store.stored_secrets(conn) == {}


# ---------------------------------------------------------------- a password store that waits

_STORE_ACTS = [
    pytest.param(_nothing, Act("set", "report-token", value="tok-123"), id="add with a copy"),
    pytest.param(_kept, Act("set", "report-token", value="tok-456"), id="replace the copy"),
    pytest.param(_both, Act("forget", "report-token"), id="forget"),
    pytest.param(_kept, Act("remove", "report-token"), id="remove with a copy"),
]


@pytest.mark.parametrize(("setup", "act"), _STORE_ACTS)
def test_the_password_store_is_used_with_no_transaction_open(
    home: Path,
    fake_keyring: FakeKeyring,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    setup: Setup,
    act: Act,
):
    """A password store can wait on the person, as a Keychain dialog does: meanwhile the
    scheduler and the runners must still be able to write."""
    conn = conn_for(home)
    setup(conn, str(_env_file(tmp_path)))
    other = conn_for(home)
    other.execute("PRAGMA busy_timeout = 0")
    seen: list[tuple[bool, bool]] = []  # (a transaction open on conn, another may write)

    def look() -> None:
        try:
            other.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            free = False
        else:
            other.execute("ROLLBACK")
            free = True
        seen.append((conn.in_transaction, free))

    real_set, real_delete = fake_keyring.set_password, fake_keyring.delete_password

    def set_password(service: str, username: str, password: str) -> None:
        look()
        real_set(service, username, password)

    def delete_password(service: str, username: str) -> None:
        look()
        real_delete(service, username)

    monkeypatch.setattr(fake_keyring, "set_password", set_password)
    monkeypatch.setattr(fake_keyring, "delete_password", delete_password)
    change(conn, act)
    assert seen == [(False, True)]
    other.close()


@pytest.mark.parametrize(
    ("setup", "left"),
    [
        pytest.param(_nothing, {}, id="a new secret"),
        pytest.param(_filed, {}, id="one read from a file only"),
        pytest.param(_kept, {ITEM: "tok-456"}, id="one whose kept copy it replaced"),
    ],
)
def test_a_value_whose_row_cannot_be_written_is_forgotten_again_where_no_copy_was_kept(
    home: Path,
    fake_keyring: FakeKeyring,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    setup: Setup,
    left: dict[tuple[str, str], str],
):
    """The value is put before the row is written. When the row then cannot be written, a copy
    the row does not say is kept is forgotten again; one it does say is kept is left, as the row
    still needs one."""
    conn = conn_for(home)
    setup(conn, str(_env_file(tmp_path)))
    before = store.stored_secrets(conn)

    def busy(*args: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(store, "put_stored_secret", busy)
    with pytest.raises(sqlite3.OperationalError):
        change(conn, Act("set", "report-token", value="tok-456"))
    assert fake_keyring.stored == left
    assert store.stored_secrets(conn) == before


def test_a_change_made_while_the_store_was_used_is_seen_before_the_row_is_written(
    home: Path, fake_keyring: FakeKeyring, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The secret was removed elsewhere while its kept copy was being forgotten: the act is
    planned again before its row is written, and that plan's refusal is said."""
    conn = conn_for(home)
    _both(conn, str(_env_file(tmp_path)))
    other = conn_for(home)
    other.execute("PRAGMA busy_timeout = 0")
    real_delete = fake_keyring.delete_password

    def delete_password(service: str, username: str) -> None:
        real_delete(service, username)
        store.delete_stored_secret(other, "report-token")

    monkeypatch.setattr(fake_keyring, "delete_password", delete_password)
    with pytest.raises(Refused) as caught:
        change(conn, Act("forget", "report-token"))
    assert _reason(caught) == 'there is no stored secret "report-token"'
    assert (store.stored_secrets(conn), fake_keyring.stored) == ({}, {})
    other.close()


# ---------------------------------------------------------------- giving the values at start

WANTED = {"REPORT_TOKEN": "report-token"}
NO_COPY = 'the stored secret "report-token" has no kept copy here'


def _kept_copy(name: str) -> str | None:
    return "tok-123" if name == item("report-token") else None


def _no_copy(name: str) -> str | None:
    return None


def _from_file(path: str, key: str) -> str:
    assert (path, key) == (ENV_FILE, "TOKEN")
    return "from-file"


def _no_key(path: str, key: str) -> str:
    raise FileProblem(f"has no key {key}")


def _never(*args: object) -> str:
    raise AssertionError("this source must not be read")


def test_the_kept_copy_comes_first():
    defined = {"report-token": Secret("report-token", True, ENV_FILE, "TOKEN")}
    values, given = give(WANTED, defined, read_kept=_kept_copy, read_file=_never)
    assert values == {"REPORT_TOKEN": "tok-123"}
    assert given == [
        Given(
            "REPORT_TOKEN",
            "report-token",
            KEPT,
            None,
            'cats-eye: REPORT_TOKEN is the kept copy of the stored secret "report-token".',
        )
    ]


def test_the_file_is_read_when_the_kept_copy_is_missing():
    defined = {"report-token": Secret("report-token", True, ENV_FILE, "TOKEN")}
    values, (one,) = give(WANTED, defined, read_kept=_no_copy, read_file=_from_file)
    assert values == {"REPORT_TOKEN": "from-file"}
    assert (one.source, one.reason) == (FILE, NO_COPY)
    assert one.line == (
        r"cats-eye: REPORT_TOKEN comes from the file C:\work\reports\.env, because the stored "
        'secret "report-token" has no kept copy here.'
    )


def test_a_file_only_secret_says_it_comes_from_its_file():
    defined = {"report-token": Secret("report-token", False, ENV_FILE, "TOKEN")}
    values, (one,) = give(WANTED, defined, read_kept=_never, read_file=_from_file)
    assert values == {"REPORT_TOKEN": "from-file"}
    assert (one.source, one.reason) == (FILE, None)
    assert one.line == r"cats-eye: REPORT_TOKEN comes from the file C:\work\reports\.env."


def test_nothing_gives_a_value():
    defined = {"report-token": Secret("report-token", True, ENV_FILE, "TOKEN")}
    values, (one,) = give(WANTED, defined, read_kept=_no_copy, read_file=_no_key)
    reason = f"{NO_COPY} and the file {ENV_FILE} has no key TOKEN"
    assert values == {}
    assert (one.source, one.reason) == (NONE, reason)
    assert one.line == (
        'cats-eye: REPORT_TOKEN was not given: the stored secret "report-token" has no kept copy '
        r"here and the file C:\work\reports\.env has no key TOKEN."
    )


def test_an_unknown_secret_is_not_given():
    values, (one,) = give(WANTED, {}, read_kept=_never, read_file=_never)
    assert values == {}
    assert one == Given(
        "REPORT_TOKEN",
        "report-token",
        UNKNOWN,
        'there is no stored secret "report-token" here',
        'cats-eye: REPORT_TOKEN was not given: there is no stored secret "report-token" here.',
    )


def test_give_never_raises_and_never_repeats_an_errors_text():
    def leaky_store(name: str) -> str | None:
        raise RuntimeError("tok-123 leaked")

    def leaky_file(path: str, key: str) -> str:
        raise ValueError("tok-123 in the file")

    wanted = {"REPORT_TOKEN": "report-token", "OTHER": "other-token", "THIRD": "third-token"}
    defined = {
        "report-token": Secret("report-token", True),
        "other-token": Secret("other-token", False, ENV_FILE, "TOKEN"),
        "third-token": Secret("third-token", True),
    }
    values, given = give(wanted, defined, read_kept=leaky_store, read_file=leaky_file)
    assert values == {}
    assert [one.env_name for one in given] == list(wanted)  # in the job's order
    assert [(one.source, one.reason) for one in given[:2]] == [
        (NONE, "the password store failed: RuntimeError"),
        (NONE, f"the file {ENV_FILE} cannot be read: ValueError"),
    ]
    assert all("tok-123" not in one.line for one in given)

    def unavailable(name: str) -> str | None:
        raise secrets.Unavailable("the password store failed: Exception")

    _, (one,) = give(WANTED, defined, read_kept=unavailable, read_file=_never)
    assert one.reason == "the password store failed: Exception"


def test_each_start_replaces_the_record_of_the_names_it_gave(home: Path):
    """A job's command and its query check are given different names (its own secrets, and its
    connection's password): each start replaces the record of the names it gave, and leaves the
    others as the last start that gave them left them."""
    conn = conn_for(home)
    defined = {"report-token": Secret("report-token", False, ENV_FILE, "TOKEN")}

    def given(wanted: dict[str, str]) -> list[Given]:
        return give(wanted, defined, read_kept=_never, read_file=_from_file)[1]

    store.record_secret_uses(conn, "other", given({"C": "c-token"}), NOW, None)
    store.record_secret_uses(
        conn, "report", given({"A": "a-token", "REPORT_TOKEN": "a-token"}), NOW, 1
    )
    later = utc(2026, 12, 13, 17)
    store.record_secret_uses(
        conn, "report", given({"REPORT_TOKEN": "report-token", "B": "b-token"}), later, 2
    )
    uses = store.secret_uses(conn)
    assert [(u.env_name, u.secret, u.source, u.reason, u.at, u.run_id) for u in uses["report"]] == [
        ("A", "a-token", UNKNOWN, 'there is no stored secret "a-token" here', NOW, 1),
        ("REPORT_TOKEN", "report-token", FILE, None, later, 2),
        ("B", "b-token", UNKNOWN, 'there is no stored secret "b-token" here', later, 2),
    ]
    assert [(u.env_name, u.run_id) for u in uses["other"]] == [("C", None)]
    store.record_secret_uses(conn, "report", [], later, 3)
    assert store.secret_uses(conn) == uses


def test_a_start_forgets_the_names_its_job_no_longer_wants(home: Path):
    """Given the names the job now wants, a start also drops the record of any other: taken off
    the job and put back later, a name brings back no notice of an old start."""
    conn = conn_for(home)
    defined = {"report-token": Secret("report-token", False, ENV_FILE, "TOKEN")}

    def given(wanted: dict[str, str]) -> list[Given]:
        return give(wanted, defined, read_kept=_never, read_file=_from_file)[1]

    both = {"REPORT_TOKEN": "report-token", "API_KEY": "api-key"}
    store.record_secret_uses(conn, "report", given(both), NOW, 1)
    store.record_secret_uses(conn, "other", given({"API_KEY": "api-key"}), NOW, 2)
    later = utc(2026, 12, 14, 8)
    wanted = {"REPORT_TOKEN": "report-token", "CATS_EYE_DB_PASSWORD_WAREHOUSE": "x"}
    store.record_secret_uses(
        conn, "report", given({"REPORT_TOKEN": "report-token"}), later, 3, wanted=wanted
    )
    uses = store.secret_uses(conn)
    assert [(u.env_name, u.run_id) for u in uses["report"]] == [("REPORT_TOKEN", 3)]
    assert [(u.env_name, u.run_id) for u in uses["other"]] == [("API_KEY", 2)]


def test_a_label_names_an_entry_in_its_line_and_the_record_keeps_its_name():
    """A connection's password is said by its connection's name (spec 5.3), not by the name of
    the environment value it is handed over in."""
    defined = {"warehouse-password": Secret("warehouse-password", False, ENV_FILE, "TOKEN")}
    label = 'the password of the database connection "warehouse"'
    env_name = "CATS_EYE_DB_PASSWORD_WAREHOUSE"
    _, (found,) = give(
        {env_name: "warehouse-password"},
        defined,
        read_kept=_never,
        read_file=_from_file,
        labels={env_name: label},
    )
    assert (found.env_name, found.line) == (
        env_name,
        f"cats-eye: {label} comes from the file {ENV_FILE}.",
    )
    _, (missing,) = give({env_name: "nowhere"}, defined, labels={env_name: label})
    assert (missing.env_name, missing.line) == (
        env_name,
        f'cats-eye: {label} was not given: there is no stored secret "nowhere" here.',
    )


def test_a_value_is_never_in_a_repr(home: Path, fake_keyring: FakeKeyring):
    act = Act("set", "report-token", value="tok-123")
    assert "tok-123" not in repr(act)
    conn = conn_for(home)
    plan = stored_secrets._plan(conn, act)  # pyright: ignore[reportPrivateUsage]
    conn.close()
    assert plan.value == "tok-123" and "tok-123" not in repr(plan)


def test_a_name_not_given_is_taken_out_of_the_environment():
    base = {"PATH": "/bin", "REPORT_TOKEN": "other-tool", "Other": "x"}
    assert environment(base, {"REGION": "west"}, ["REPORT_TOKEN"], any_case=False) == {
        "PATH": "/bin",
        "Other": "x",
        "REGION": "west",
    }
    # On Windows a name is the same in any case.
    assert environment(base, {}, ["report_token", "OTHER"], any_case=True) == {"PATH": "/bin"}
    assert environment(base, {}, ["report_token"], any_case=False) == base


def test_on_windows_a_given_name_replaces_the_inherited_one_in_any_case():
    """Windows passes both spellings to the child, and which one it reads is up to the child."""
    base = {"PATH": "/bin", "REPORT_TOKEN": "other-tool"}
    assert environment(base, {"report_token": "tok-123"}, [], any_case=True) == {
        "PATH": "/bin",
        "report_token": "tok-123",
    }
    assert environment(base, {}, ["report_token"], any_case=True) == {"PATH": "/bin"}
    # Elsewhere the two spellings are two names.
    assert environment(base, {"report_token": "tok-123"}, [], any_case=False) == {
        **base,
        "report_token": "tok-123",
    }


def test_a_name_given_is_never_taken_out_by_its_twin_in_another_case():
    """On Windows, of two entries whose names differ only in case, one was not given: the value
    given for the other still reaches the job."""
    base = {"PATH": "/bin", "TOKEN": "other-tool"}
    expected = {"PATH": "/bin", "TOKEN": "tok-b"}
    assert environment(base, {"TOKEN": "tok-b"}, ["Token"], any_case=True) == expected
    assert environment(base, {"TOKEN": "tok-b"}, ["TOKEN"], any_case=False) == expected


# ---------------------------------------------------------------- looking them up as a job starts

TWO = {"REPORT_TOKEN": "report-token", "OTHER": "other-token"}


def _two_filed(home: Path, tmp_path: Path) -> Path:
    """report-token and other-token, each read from its own key of one .env file; the file."""
    env_file = tmp_path / "reports" / ".env"
    env_file.parent.mkdir()
    env_file.write_text("REPORT_TOKEN=from-file\nOTHER_TOKEN=other-from-file\n")
    conn = conn_for(home)
    try:
        store.put_stored_secret(conn, Secret("report-token", False, str(env_file), "REPORT_TOKEN"))
        store.put_stored_secret(conn, Secret("other-token", False, str(env_file), "OTHER_TOKEN"))
    finally:
        conn.close()
    return env_file


def test_a_lookup_gives_the_values_the_lines_and_the_names_to_take_out(home: Path, tmp_path):
    env_file = _two_filed(home, tmp_path)
    found = look_up(home, {**TWO, "THIRD": "third-token"}, within_s=10)
    assert found.values == {"REPORT_TOKEN": "from-file", "OTHER": "other-from-file"}
    assert [(one.env_name, one.source) for one in found.given] == [
        ("REPORT_TOKEN", FILE),
        ("OTHER", FILE),
        ("THIRD", UNKNOWN),
    ]
    assert found.given[0].line == f"cats-eye: REPORT_TOKEN comes from the file {env_file}."
    assert found.drop == ("THIRD",) and found.trouble is None
    assert "from-file" not in repr(found)


def test_a_lookup_that_takes_too_long_gives_what_it_found_and_says_why_not_the_rest(
    home: Path, tmp_path, monkeypatch
):
    """The scheduler waits only so long for a check's values (a file on a share that does not
    answer): an entry still being looked up then is not given, and the lookup ends on its own."""
    _two_filed(home, tmp_path)
    real = secret_files.read
    release = threading.Event()

    def stuck_on_other(path: str, key: str) -> str:
        if key == "OTHER_TOKEN":
            release.wait(10)
        return real(path, key)

    monkeypatch.setattr(secret_files, "read", stuck_on_other)
    try:
        began = time.monotonic()
        found = look_up(home, TWO, within_s=0.3)
        took = time.monotonic() - began
    finally:
        release.set()
    late = "looking it up took longer than 0.3 seconds"
    assert took < 5
    assert found.values == {"REPORT_TOKEN": "from-file"}
    assert [(one.env_name, one.source, one.reason) for one in found.given] == [
        ("REPORT_TOKEN", FILE, None),
        ("OTHER", NONE, late),
    ]
    assert found.given[1].line == f"cats-eye: OTHER was not given: {late}."
    assert found.drop == ("OTHER",)
    assert found.trouble == "looking them up took longer than 0.3 seconds"


def test_stored_secrets_that_cannot_be_read_are_each_not_given_for_that_reason(
    home: Path, monkeypatch
):
    """Not "there is no stored secret here", which would be false: the reason names the read
    that failed, by its kind."""

    def broken(conn: sqlite3.Connection) -> dict[str, Secret]:
        raise sqlite3.OperationalError("disk I/O error at tok-123")

    monkeypatch.setattr(store, "stored_secrets", broken)
    found = look_up(home, TWO, within_s=10)
    reason = "the stored secrets could not be read here: OperationalError"
    assert found.values == {} and found.drop == ("REPORT_TOKEN", "OTHER")
    assert [(one.source, one.reason, one.line) for one in found.given] == [
        (NONE, reason, f"cats-eye: REPORT_TOKEN was not given: {reason}."),
        (NONE, reason, f"cats-eye: OTHER was not given: {reason}."),
    ]
    assert found.trouble == "the stored secrets could not be read (OperationalError)"


def test_a_lookup_while_asks_to_go_on_first_and_at_each_step(home: Path, tmp_path, monkeypatch):
    """The runner keeps its heartbeat going and looks for a stop request while it waits."""
    _two_filed(home, tmp_path)
    real = secret_files.read
    asked: list[bool] = []

    def slow(path: str, key: str) -> str:
        wait_until(lambda: len(asked) >= 3, seconds=10)
        return real(path, key)

    def go_on() -> bool:
        asked.append(True)
        return True

    monkeypatch.setattr(secret_files, "read", slow)
    found = look_up_while(home, TWO, go_on, every_s=0.02)
    assert found is not None
    assert found.values == {"REPORT_TOKEN": "from-file", "OTHER": "other-from-file"}
    assert len(asked) >= 3


def test_a_lookup_while_gives_none_as_soon_as_it_is_not_to_go_on(home: Path, tmp_path, monkeypatch):
    _two_filed(home, tmp_path)
    real = secret_files.read
    release = threading.Event()

    def stuck(path: str, key: str) -> str:
        release.wait(10)
        return real(path, key)

    monkeypatch.setattr(secret_files, "read", stuck)
    answers = iter([True, True, False])
    try:
        assert look_up_while(home, TWO, lambda: next(answers), every_s=0.02) is None
    finally:
        release.set()


def test_a_lookup_while_not_to_go_on_from_the_first_reads_nothing(home: Path, monkeypatch):
    read = threading.Event()

    def counted(conn: sqlite3.Connection) -> dict[str, Secret]:
        read.set()
        return {}

    monkeypatch.setattr(store, "stored_secrets", counted)
    assert look_up_while(home, TWO, lambda: False, every_s=0.02) is None
    assert not read.wait(0.3)


def test_the_lines_are_written_whatever_they_hold():
    """A line that cannot be UTF-8 (a lone surrogate) is written escaped: writing it never fails,
    so neither the job nor its check is held back by it."""
    given = [Given("A", "a-token", NONE, "x", "cats-eye: A was not given: \udc80.")]
    assert output_lines(given) == b"cats-eye: A was not given: \\udc80.\n"
    assert output_lines([]) == b""


@pytest.mark.parametrize("module", ["stored_secrets", "jobsfile", "store", "runner", "scheduler"])
def test_each_module_imports_first_in_a_fresh_process(module: str):
    # In-process imports hide a cycle: the first module imported decides whether it bites.
    done = subprocess.run(
        [sys.executable, "-I", "-c", f"import cats_eye.{module}"],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr


# ---------------------------------------------------------------- the two states, read apart


def test_the_kept_state_is_none_when_no_copy_is_kept(fake_keyring: FakeKeyring):
    assert stored_secrets.kept_state(Secret("report-token", False, ENV_FILE, "TOKEN")) is None


def test_the_kept_state_says_stored_or_missing(fake_keyring: FakeKeyring):
    secret = Secret("report-token", True)
    assert stored_secrets.kept_state(secret) == "missing"
    fake_keyring.stored[ITEM] = "tok-123"
    assert stored_secrets.kept_state(secret) == "stored"


def test_the_kept_state_of_a_store_that_fails_is_its_safe_text(failing_keyring):
    assert stored_secrets.kept_state(Secret("report-token", True)) == (
        "cannot be read (the password store failed: KeyringError)"
    )


def test_the_file_state_is_none_without_a_file(fake_keyring: FakeKeyring):
    assert stored_secrets.file_state(Secret("report-token", True)) is None


def test_the_file_state_says_found_or_the_problem(tmp_path: Path):
    path = _env_file(tmp_path)
    secret = Secret("report-token", False, str(path), "TOKEN")
    assert str(stored_secrets.file_state(secret)).startswith("the file ")  # not there yet
    assert stored_secrets.file_state(secret) != "found"
    path.parent.mkdir()
    path.write_text("TOKEN=tok-123\n", encoding="utf-8")
    assert stored_secrets.file_state(secret) == "found"
    other = Secret("report-token", False, str(path), "OTHER")
    assert stored_secrets.file_state(other) == "the file has no key OTHER"


def test_the_file_state_of_an_unexpected_error_is_its_kind_only(monkeypatch: pytest.MonkeyPatch):
    def broken(path: str, key: str) -> str:
        raise RecursionError("tok-123 is deep")

    monkeypatch.setattr(secret_files, "read", broken)
    state = stored_secrets.file_state(Secret("report-token", False, ENV_FILE, "TOKEN"))
    assert state == "the file cannot be read: RecursionError"


def test_a_secret_a_connection_names_cannot_be_removed(home: Path):
    conn = conn_for(home)
    store.put_stored_secret(conn, Secret("report-token", False, ENV_FILE, "TOKEN"))
    store.put_connection(conn, Connection("warehouse", "oracle", password="report-token", tns="WH"))
    with pytest.raises(Refused) as caught:
        change(conn, Act("remove", "report-token"))
    assert _reason(caught) == (
        '"report-token" is the password of warehouse; change that connection first'
    )
    store.put_connection(conn, Connection("analytics", "oracle", password="report-token", tns="AN"))
    with pytest.raises(Refused) as caught:
        change(conn, Act("remove", "report-token"))
    assert _reason(caught) == (
        '"report-token" is the password of analytics, warehouse; change those connections first'
    )
    assert "report-token" in store.stored_secrets(conn)
