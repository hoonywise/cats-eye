from pathlib import Path

import pytest

from cats_eye import db, store, stored_secrets
from tests.cli_helpers import run_cli


def _sqlite(home: Path, tmp_path: Path, name: str = "warehouse", file: str = "wh.db") -> Path:
    path = tmp_path / file
    code, _ = run_cli(home, "connections", "add", name, "--kind", "sqlite", "--database", str(path))
    assert code == 0
    return path


def test_add_list_and_remove_a_connection(home: Path):
    conn = db.connect(home)
    store.put_stored_secret(conn, stored_secrets.Secret("warehouse-password", True))
    conn.close()
    assert run_cli(home, "connections", "list") == (0, "There are no database connections.\n")
    code, out = run_cli(
        home,
        *("connections", "add", "warehouse", "--kind", "oracle", "--tns", "WH"),
        *("--user", "report_user", "--password-secret", "warehouse-password"),
    )
    assert code == 0 and out.strip()
    assert run_cli(home, "connections", "list") == (
        0,
        "warehouse: Oracle, TNS name WH, as report_user\n"
        "  password: the stored secret warehouse-password\n"
        "  used by: no job\n",
    )
    code, out = run_cli(home, "connections", "remove", "warehouse")
    assert code == 0 and out.strip()
    assert run_cli(home, "connections", "list") == (0, "There are no database connections.\n")


def test_a_refused_add_says_why(home: Path, capsys: pytest.CaptureFixture[str]):
    code, out = run_cli(home, "connections", "add", "warehouse", "--kind", "oracle")
    assert (code, out) == (1, "")
    assert capsys.readouterr().err == (
        "Not done: an Oracle connection needs a TNS name, or a server and a service name,"
        " not both.\n"
    )
    conn = db.connect(home)
    try:
        assert conn.execute("SELECT count(*) FROM connections").fetchone()[0] == 0
    finally:
        conn.close()


def test_test_says_connected_to_a_sqlite_file(home: Path, tmp_path: Path):
    import sqlite3

    path = tmp_path / "wh.db"
    sqlite3.connect(path).close()
    _sqlite(home, tmp_path)
    code, out = run_cli(home, "connections", "test", "warehouse")
    assert code == 0
    assert out.startswith('connected to "warehouse"')


def test_test_says_a_missing_file(home: Path, tmp_path: Path):
    """The SQLite file is opened read-only, so a missing one is not made: SQLite's own words say
    it, not a time-out or a program that could not start."""
    path = _sqlite(home, tmp_path)
    code, out = run_cli(home, "connections", "test", "warehouse")
    assert (code, out) == (1, "the database said: unable to open database file\n")
    assert not path.exists()


def test_change_says_it_is_changed(home: Path, tmp_path: Path):
    _sqlite(home, tmp_path)
    moved = tmp_path / "moved.db"
    assert run_cli(
        home, "connections", "change", "warehouse", "--kind", "sqlite", "--database", str(moved)
    ) == (0, "warehouse is changed.\n")
    code, out = run_cli(home, "connections", "list")
    assert code == 0 and out.startswith(f"warehouse: SQLite, {moved}\n")


def file_only_password(home: Path, tmp_path: Path) -> Path:
    """The stored secret warehouse-password, read only from a file that is not there, so no
    password store is touched; the file."""
    missing = tmp_path / "reports" / ".env"
    conn = db.connect(home)
    try:
        secret = stored_secrets.Secret("warehouse-password", False, str(missing), "WH_PASSWORD")
        store.put_stored_secret(conn, secret)
    finally:
        conn.close()
    return missing


def test_test_says_the_password_secret_gave_no_value(home: Path, tmp_path: Path):
    """Said before the SQL program is started: a sign-in that fails for want of a password
    would hide why."""
    missing = file_only_password(home, tmp_path)
    code, _ = run_cli(
        home,
        *("connections", "add", "warehouse", "--kind", "oracle", "--tns", "WH"),
        *("--user", "report_user", "--password-secret", "warehouse-password"),
    )
    assert code == 0
    assert run_cli(home, "connections", "test", "warehouse") == (
        1,
        f"the stored secret warehouse-password gave no value: the file {missing} is not there\n",
    )


def test_add_a_thick_connection_on_the_command_line(home: Path, tmp_path: Path):
    folder = str(tmp_path)
    code, out = run_cli(
        home,
        *("connections", "add", "warehouse", "--kind", "oracle", "--tns", "WH"),
        *("--user", "report_user", "--thick", "--client-folder", folder),
    )
    assert (code, out) == (0, "warehouse is added.\n")
    assert run_cli(home, "connections", "list") == (
        0,
        f"warehouse: Oracle, TNS name WH, thick mode (client {folder}), as report_user\n"
        "  password: none\n"
        "  used by: no job\n",
    )
