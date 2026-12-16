import sqlite3
from pathlib import Path

import pytest

from cats_eye import db, sql_launch, store, stored_secrets
from cats_eye.connections import Connection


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
    """Windows can hold the program's output file for a moment after it ends: the test's answer
    is given all the same, and the file is left."""
    path = tmp_path / "wh.db"
    sqlite3.connect(path).close()
    conn = db.connect(home)
    try:
        store.put_connection(conn, Connection("warehouse", "sqlite", database=str(path)))
    finally:
        conn.close()
    unlink = Path.unlink

    def held(self: Path, missing_ok: bool = False) -> None:
        if self.name.startswith("connection-test-"):
            raise PermissionError(13, "The process cannot access the file", str(self))
        unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", held)
    ok, sentence = sql_launch.test(home, "warehouse")
    assert ok, sentence
    assert sentence.startswith('connected to "warehouse" in ')
