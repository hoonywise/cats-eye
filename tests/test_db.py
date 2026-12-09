import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from cats_eye import db


def test_creates_the_tables_once(home):
    a = db.connect(home)
    b = db.connect(home)
    assert a.execute("PRAGMA user_version").fetchone()[0] == 1
    assert a.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert b.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    tables = {r[0] for r in a.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert tables >= {
        "jobs",
        "shared",
        "runs",
        "tries",
        "changes",
        "requests",
        "heartbeats",
        "alerts",
        "settings",
    }


def test_reading_is_not_blocked_by_a_writer(home):
    writer, reader = db.connect(home), db.connect(home)
    with db.transaction(writer):
        writer.execute("INSERT INTO settings VALUES ('a', '1')")
        assert reader.execute("SELECT count(*) FROM settings").fetchone()[0] == 0
    assert reader.execute("SELECT count(*) FROM settings").fetchone()[0] == 1


def test_a_failed_transaction_is_rolled_back(home):
    conn = db.connect(home)
    with pytest.raises(RuntimeError), db.transaction(conn):
        conn.execute("INSERT INTO settings VALUES ('a', '1')")
        raise RuntimeError("boom")
    assert conn.execute("SELECT count(*) FROM settings").fetchone()[0] == 0
    assert not conn.in_transaction


def test_the_bodys_error_is_not_hidden_when_the_transaction_has_already_ended(home):
    conn = db.connect(home)
    with pytest.raises(RuntimeError, match="boom"), db.transaction(conn):
        conn.execute("ROLLBACK")
        raise RuntimeError("boom")
    assert not conn.in_transaction


def test_a_run_slot_is_unique_per_job_but_free_without_a_slot(home):
    conn = db.connect(home)
    insert = (
        "INSERT INTO runs (job_key, origin, slot, due_at, state, created_at)"
        " VALUES ('j', 'schedule', ?, 't', 'waiting', 't')"
    )
    conn.execute(insert, ("s1",))
    conn.execute(insert, (None,))
    conn.execute(insert, (None,))
    with pytest.raises(db.sqlite3.IntegrityError):
        conn.execute(insert, ("s1",))


def test_a_run_holds_nothing_unless_it_says_so(home):
    conn = db.connect(home)
    conn.execute(
        "INSERT INTO runs (job_key, origin, due_at, state, created_at)"
        " VALUES ('j', 'schedule', 't', 'running', 't')"
    )
    assert conn.execute("SELECT holds FROM runs").fetchone()[0] == "[]"


def test_three_processes_share_the_file(home):
    db.connect(home)
    children = [
        subprocess.Popen(
            [
                sys.executable,
                str(Path(__file__).parent / "scripts" / "write_settings.py"),
                str(home),
                f"child{i}",
            ],
            stderr=subprocess.PIPE,
            text=True,
        )
        for i in range(3)
    ]
    errors = [child.communicate(timeout=120)[1] for child in children]
    assert db.connect(home).execute("SELECT count(*) FROM settings").fetchone()[0] == 600
    assert all(child.returncode == 0 for child in children), errors


def test_a_database_from_a_newer_cats_eye_is_refused(home):
    db.connect(home).execute("PRAGMA user_version = 99")
    with pytest.raises(db.NewerDatabase):
        db.connect(home)


def test_blocks_inside_a_transaction_commit_together(home):
    writer, reader = db.connect(home), db.connect(home)
    with db.transaction(writer):
        with db.transaction(writer):
            writer.execute("INSERT INTO settings VALUES ('a', '1')")
        assert writer.in_transaction  # the inner block did not commit
        with db.transaction(writer):
            writer.execute("INSERT INTO settings VALUES ('b', '2')")
        assert reader.execute("SELECT count(*) FROM settings").fetchone()[0] == 0
    assert reader.execute("SELECT count(*) FROM settings").fetchone()[0] == 2
    assert not writer.in_transaction


def test_an_error_after_an_inner_block_rolls_back_both(home):
    conn = db.connect(home)
    with pytest.raises(RuntimeError, match="boom"), db.transaction(conn):
        with db.transaction(conn):
            conn.execute("INSERT INTO settings VALUES ('a', '1')")
        with db.transaction(conn):
            conn.execute("INSERT INTO settings VALUES ('b', '2')")
            raise RuntimeError("boom")
    assert conn.execute("SELECT count(*) FROM settings").fetchone()[0] == 0
    assert not conn.in_transaction


def test_a_failed_commit_leaves_the_connection_usable(home):
    conn, other = db.connect(home), db.connect(home)
    with pytest.raises(sqlite3.IntegrityError), db.transaction(conn):
        conn.execute("PRAGMA defer_foreign_keys = ON")  # the broken link is found at COMMIT
        conn.execute(
            "INSERT INTO tries (run_id, number, started_at, output) VALUES (99, 1, 'x', 'y')"
        )
    assert not conn.in_transaction
    with db.transaction(conn):
        conn.execute("INSERT INTO settings VALUES ('a', '1')")
    assert other.execute("SELECT count(*) FROM settings").fetchone()[0] == 1
