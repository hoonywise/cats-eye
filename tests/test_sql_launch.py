import sqlite3
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from cats_eye import db, proc, sql_files, sql_launch, store, stored_secrets
from cats_eye.connections import Connection


def _warehouse(home: Path, tmp_path: Path) -> None:
    """The SQLite connection `warehouse`, on a database file that is there."""
    path = tmp_path / "wh.db"
    sqlite3.connect(path).close()
    conn = db.connect(home)
    try:
        store.put_connection(conn, Connection("warehouse", "sqlite", database=str(path)))
    finally:
        conn.close()


def _program_is(monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    """The SQL program is this Python code instead, from here on."""
    monkeypatch.setattr(sql_launch, "args", lambda home, *what: [sys.executable, "-c", code])


def _test_files(home: Path) -> list[Path]:
    return sorted((home / "logs").glob("connection-test-*"))


def test_the_sql_program_is_not_given_the_jobs_tns_admin():
    """A connection's TNS folder is its own, else cats-eye's own TNS_ADMIN, so Test and doctor
    find a TNS name as the jobs do: a job's plain values never set it, in any case of the name."""
    env = {
        "TNS_ADMIN": r"C:\jobs\tns",
        "tns_admin": r"C:\jobs\tns",
        "REGION": "west",
        "CATS_EYE_DB_PASSWORD_WAREHOUSE": "from-job",
    }
    add, drop = sql_launch.environment("warehouse", env, stored_secrets.NOTHING)
    assert add == {"REGION": "west"}
    assert drop == ("CATS_EYE_DB_PASSWORD_WAREHOUSE",)  # the TNS_ADMIN it inherits is kept


def test_an_output_file_still_held_is_left_and_the_answer_given(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Windows can hold the program's output file after it ends: once it has been waited for,
    the test's answer is given all the same, and the file is left."""
    _warehouse(home, tmp_path)
    unlink = Path.unlink

    def held(self: Path, missing_ok: bool = False) -> None:
        if self.name.startswith("connection-test-"):
            raise PermissionError(13, "The process cannot access the file", str(self))
        unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", held)
    monkeypatch.setattr(sql_files, "LET_GO_S", 0.2)
    ok, sentence = sql_launch.test(home, "warehouse")
    assert ok, sentence
    assert sentence.startswith('connected to "warehouse" in ')
    assert len(_test_files(home)) == 1


def test_an_output_file_held_for_a_moment_is_still_removed(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Else each Test and doctor run held so would leave one more file in the logs folder."""
    _warehouse(home, tmp_path)
    unlink = Path.unlink
    refusals = [PermissionError(13, "held"), PermissionError(13, "held")]

    def held(self: Path, missing_ok: bool = False) -> None:
        if self.name.startswith("connection-test-") and refusals:
            raise refusals.pop()
        unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", held)
    ok, sentence = sql_launch.test(home, "warehouse")
    assert ok, sentence
    assert _test_files(home) == [] and not refusals


def test_an_interrupted_wait_ends_the_sql_program(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Ctrl+C in `connections test`, or any error while it waits: the program, which holds a
    database session and the password in its environment, is ended."""
    _warehouse(home, tmp_path)
    _program_is(monkeypatch, "import time; time.sleep(60)")
    children: list[proc.Child] = []
    real = proc.Child.start

    def start(cls: type, command: object, **kwargs: object) -> proc.Child:
        child = real(command, **kwargs)  # type: ignore[arg-type]
        children.append(child)
        return child

    def interrupted(seconds: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(proc.Child, "start", classmethod(start))
    clock = SimpleNamespace(
        monotonic=time.monotonic, monotonic_ns=time.monotonic_ns, sleep=interrupted
    )
    monkeypatch.setattr(sql_launch, "time", clock)
    try:
        with pytest.raises(KeyboardInterrupt):
            sql_launch.test(home, "warehouse")
        (child,) = children
        assert child.poll() is not None
    finally:
        for one in children:
            one.kill_tree()


def test_the_connections_that_cannot_be_read_are_said(home: Path, monkeypatch: pytest.MonkeyPatch):
    def busy(conn: sqlite3.Connection) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(store, "connections", busy)
    assert sql_launch.test(home, "warehouse") == (
        False,
        "the database connections could not be read (OperationalError)",
    )


def test_a_logs_folder_that_cannot_be_made_is_said(home: Path, tmp_path: Path):
    _warehouse(home, tmp_path)
    (home / "logs").write_text("in the way")
    assert sql_launch.test(home, "warehouse") == (
        False,
        f"the logs folder could not be made: {home / 'logs'} (FileExistsError)",
    )


def test_an_answer_that_cannot_be_read_is_said(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _warehouse(home, tmp_path)
    read_text = Path.read_text

    def refused(self: Path, *args: object, **kwargs: object) -> str:
        if self.name.startswith("connection-test-"):
            raise PermissionError(13, "denied")
        return read_text(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "read_text", refused)
    assert sql_launch.test(home, "warehouse") == (
        False,
        "the SQL program's answer could not be read (PermissionError)",
    )
    assert _test_files(home) == []


def test_the_sentence_is_the_programs_last_line_of_its_own(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A driver's warning, or a traceback at the interpreter's shutdown, after the program's
    sentence does not take its place."""
    _warehouse(home, tmp_path)
    _program_is(
        monkeypatch,
        "import sys; print('cats-eye: connecting.'); "
        "print('cats-eye: connected to \"warehouse\" in 0.1 s.', flush=True); "
        "print('Exception ignored in: <function Connection.__del__>', file=sys.stderr)",
    )
    assert sql_launch.test(home, "warehouse") == (True, 'connected to "warehouse" in 0.1 s')


def test_a_program_that_gave_no_sentence_says_so_not_its_other_lines(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Only the program's own lines are cleaned of the password: no other line is shown."""
    _warehouse(home, tmp_path)
    _program_is(
        monkeypatch, "import sys; print('RuntimeError: tok-123', file=sys.stderr); sys.exit(1)"
    )
    assert sql_launch.test(home, "warehouse") == (
        False,
        "the SQL program gave no answer (it ended with code 1)",
    )
