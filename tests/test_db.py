import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from cats_eye import db, paths, store


def test_creates_the_tables_once(home):
    a = db.connect(home)
    b = db.connect(home)
    assert a.execute("PRAGMA user_version").fetchone()[0] == 7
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
        "stored_secrets",
        "secret_uses",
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


def test_connect_to_read_reads_while_a_writer_is_open_and_cannot_write(home):
    with closing(db.connect(home)) as writer:
        writer.execute("INSERT INTO settings VALUES ('a', '1')")
        with db.transaction(writer):
            writer.execute("INSERT INTO settings VALUES ('b', '2')")
            with closing(db.connect_to_read(home)) as reader:
                assert reader.isolation_level is None
                rows = reader.execute("SELECT * FROM settings").fetchall()
                assert [(row["key"], row["value"]) for row in rows] == [("a", "1")]
                with pytest.raises(sqlite3.OperationalError, match="readonly"):
                    reader.execute("DELETE FROM settings")


def test_connect_to_read_takes_a_folder_whose_name_a_uri_would_change(tmp_path):
    folder = tmp_path / "cats eye #1 %20"
    with closing(db.connect(folder)) as writer:
        writer.execute("INSERT INTO settings VALUES ('a', '1')")
    with closing(db.connect_to_read(folder)) as reader:
        assert reader.execute("SELECT value FROM settings").fetchone()[0] == "1"


def test_connect_to_read_makes_no_database(home, tmp_path):
    for folder in (home, tmp_path / "absent"):
        with pytest.raises(db.NoDatabase, match="^there is no database in the data folder$"):
            db.connect_to_read(folder)
    assert list(home.iterdir()) == []
    assert not (tmp_path / "absent").exists()


@pytest.mark.parametrize(
    ("version", "error", "says"),
    [
        (db.SCHEMA_VERSION - 1, db.OlderDatabase, "from an older cats-eye; the scheduler"),
        (db.SCHEMA_VERSION + 1, db.NewerDatabase, "made by a newer cats-eye"),
    ],
)
def test_connect_to_read_refuses_another_version_and_keeps_it(home, version, error, says):
    with closing(db.connect(home)) as writer:
        writer.execute(f"PRAGMA user_version = {version}")
    with pytest.raises(error, match=says):
        db.connect_to_read(home)
    with closing(sqlite3.connect(paths.db_file(home))) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == version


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


# ---------------------------------------------------------------- schema versions

# The runs table exactly as part 1 shipped it in schema version 1: no `holds`.
_PART_1_RUNS = """
CREATE TABLE runs (
  id INTEGER PRIMARY KEY, job_key TEXT NOT NULL, origin TEXT NOT NULL, slot TEXT,
  due_at TEXT NOT NULL,
  state TEXT NOT NULL, reason TEXT, parent_run_id INTEGER,
  with_followers INTEGER NOT NULL DEFAULT 1, followers_done INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL, started_at TEXT, ended_at TEXT, tries_used INTEGER NOT NULL DEFAULT 0,
  check_next_at TEXT, check_deadline TEXT, retry_at TEXT,
  stop_requested INTEGER NOT NULL DEFAULT 0, late_alerted INTEGER NOT NULL DEFAULT 0,
  rerun_after_interrupt INTEGER NOT NULL DEFAULT 0, beat_at TEXT)
"""


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _part_1_database(home: Path) -> None:
    """A database as part 1 left it: version 1 (its runs table without `holds`), one run."""
    conn = sqlite3.connect(paths.db_file(home))
    conn.executescript(db._SCHEMA_V1)
    assert "holds" not in _columns(conn, "runs")
    conn.execute(
        "INSERT INTO runs (job_key, origin, due_at, state, created_at, tries_used)"
        " VALUES ('j', 'schedule', 't', 'succeeded', 't', 1)"
    )
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    conn.close()


def test_version_1_is_the_schema_part_1_shipped():
    """The first step makes the runs table exactly as part 1 made it; later columns come from
    later steps, so an upgraded database and a new one agree."""
    shipped, first_step = sqlite3.connect(":memory:"), sqlite3.connect(":memory:")
    shipped.execute(_PART_1_RUNS)
    first_step.executescript(db._SCHEMA_V1)
    assert _columns(first_step, "runs") == _columns(shipped, "runs")


def test_a_new_database_is_at_the_latest_version_with_every_column(home):
    conn = db.connect(home)
    assert db.SCHEMA_VERSION == 7
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 7
    assert _columns(conn, "runs")[-2:] == ["holds", "job_at_turn"]
    assert _columns(conn, "jobs")[-1] == "changed_on_page"
    assert _columns(conn, "stored_secrets") == ["name", "keep", "file", "file_key"]
    assert _columns(conn, "connections") == ["name", "spec"]


def test_a_version_1_database_is_brought_up_to_date_and_keeps_its_runs(home):
    _part_1_database(home)
    conn = db.connect(home)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 7
    rows = conn.execute(
        "SELECT job_key, state, tries_used, holds, job_at_turn FROM runs"
    ).fetchall()
    assert [tuple(row) for row in rows] == [("j", "succeeded", 1, "[]", None)]


def test_an_upgraded_database_matches_a_new_one(home, tmp_path):
    _part_1_database(home)
    upgraded = db.connect(home)
    new = db.connect(tmp_path / "new")
    tables = ("jobs", "shared", "runs", "tries", "changes", "requests", "heartbeats")
    for table in (*tables, "stored_secrets", "secret_uses", "connections"):
        assert _columns(upgraded, table) == _columns(new, table), table


def test_connecting_again_changes_nothing(home):
    _part_1_database(home)
    db.connect(home).close()
    conn = db.connect(home)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 7
    assert _columns(conn, "runs").count("holds") == 1
    assert _columns(conn, "runs").count("job_at_turn") == 1
    assert _columns(conn, "jobs").count("changed_on_page") == 1
    assert conn.execute("SELECT count(*) FROM runs").fetchone()[0] == 1


def test_a_step_that_fails_leaves_the_database_at_its_old_version(home, monkeypatch):
    _part_1_database(home)
    monkeypatch.setattr(db, "_STEPS", (*db._STEPS, "ALTER TABLE nowhere ADD COLUMN x TEXT"))
    monkeypatch.setattr(db, "SCHEMA_VERSION", 8)
    with pytest.raises(sqlite3.OperationalError):
        db.connect(home)
    conn = sqlite3.connect(paths.db_file(home))
    # The steps to 2 to 7 were taken and kept; the failed step to 8 left nothing behind.
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 7
    assert "holds" in _columns(conn, "runs")
    assert "job_at_turn" in _columns(conn, "runs")
    assert "changed_on_page" in _columns(conn, "jobs")
    assert _columns(conn, "stored_secrets")


def test_a_version_8_database_is_refused(home):
    db.connect(home).execute("PRAGMA user_version = 8")
    with pytest.raises(db.NewerDatabase, match="version 8"):
        db.connect(home)


def test_a_version_2_database_gains_the_column(home):
    """A database as the first stage left it: version 2, one job. Opening it adds the column,
    and the job is kept, last changed by a jobs file."""
    conn = sqlite3.connect(paths.db_file(home))
    conn.executescript(db._SCHEMA_V1)
    conn.executescript(db._STEPS[1])
    assert "changed_on_page" not in _columns(conn, "jobs")
    conn.execute(
        "INSERT INTO jobs (key, name, enabled, on_since, spec)"
        " VALUES ('build', 'Build', 1, 't', '{}')"
    )
    conn.execute("PRAGMA user_version = 2")
    conn.commit()
    conn.close()
    upgraded = db.connect(home)
    assert upgraded.execute("PRAGMA user_version").fetchone()[0] == 7
    rows = upgraded.execute("SELECT key, name, changed_on_page FROM jobs").fetchall()
    assert [tuple(row) for row in rows] == [("build", "Build", 0)]


def test_a_version_3_database_gains_the_secrets_tables(home):
    """A database as the second stage left it: version 3, one job. Opening it adds the two
    tables, empty, and the job is kept."""
    conn = sqlite3.connect(paths.db_file(home))
    for step in db._STEPS[:3]:
        conn.executescript(step)
    assert "stored_secrets" not in _tables(conn)
    conn.execute(
        "INSERT INTO jobs (key, name, enabled, on_since, spec, changed_on_page)"
        " VALUES ('build', 'Build', 1, 't', '{}', 1)"
    )
    conn.execute("PRAGMA user_version = 3")
    conn.commit()
    conn.close()
    upgraded = db.connect(home)
    assert upgraded.execute("PRAGMA user_version").fetchone()[0] == 7
    assert _columns(upgraded, "stored_secrets") == ["name", "keep", "file", "file_key"]
    assert _columns(upgraded, "secret_uses") == [
        "job_key",
        "env_name",
        "secret",
        "source",
        "reason",
        "at",
        "run_id",
    ]
    assert upgraded.execute("SELECT count(*) FROM stored_secrets").fetchone()[0] == 0
    rows = upgraded.execute("SELECT key, name, changed_on_page FROM jobs").fetchall()
    assert [tuple(row) for row in rows] == [("build", "Build", 1)]


def test_a_version_4_database_gains_the_connections_table(home):
    """A database as the third stage left it: version 4, one stored secret. Opening it adds the
    table, empty, and the secret is kept."""
    conn = sqlite3.connect(paths.db_file(home))
    for step in db._STEPS[:4]:
        conn.executescript(step)
    assert "connections" not in _tables(conn)
    conn.execute("INSERT INTO stored_secrets (name, keep) VALUES ('report-token', 1)")
    conn.execute("PRAGMA user_version = 4")
    conn.commit()
    conn.close()
    upgraded = db.connect(home)
    assert upgraded.execute("PRAGMA user_version").fetchone()[0] == 7
    assert _columns(upgraded, "connections") == ["name", "spec"]
    assert upgraded.execute("SELECT count(*) FROM connections").fetchone()[0] == 0
    rows = upgraded.execute("SELECT name, keep FROM stored_secrets").fetchall()
    assert [tuple(row) for row in rows] == [("report-token", 1)]


def test_a_version_5_database_gains_the_alert_error_time(home):
    """A database as the fourth stage left it: version 5, one alert that failed. Opening it adds
    the column, empty, and the alert is kept."""
    conn = sqlite3.connect(paths.db_file(home))
    for step in db._STEPS[:5]:
        conn.executescript(step)
    assert "error_at" not in _columns(conn, "alerts")
    conn.execute(
        "INSERT INTO alerts (kind, run_id, job_key, created_at, subject, body, last_error) "
        "VALUES ('failed', 1, 'j', 't', 's', 'b', 'could not connect')"
    )
    conn.execute("PRAGMA user_version = 5")
    conn.commit()
    conn.close()
    upgraded = db.connect(home)
    assert upgraded.execute("PRAGMA user_version").fetchone()[0] == 7
    row = upgraded.execute("SELECT last_error, error_at FROM alerts").fetchone()
    assert tuple(row) == ("could not connect", None)


def test_a_version_6_database_gains_the_job_at_turn_and_its_runs_read_the_job_as_before(home):
    """A database as cats-eye left it before the job was kept at a run's turn: version 6, a job
    and a run of it that is running. Opening it adds the column, empty, and the run is kept; with
    no job kept, the run's job is the job as it is now."""
    conn = sqlite3.connect(paths.db_file(home))
    for step in db._STEPS[:6]:
        conn.executescript(step)
    assert "job_at_turn" not in _columns(conn, "runs")
    spec = '{"name": "Nightly export", "command": "python export.py", "folder": "."}'
    conn.execute(
        "INSERT INTO jobs (key, name, enabled, on_since, spec)"
        " VALUES ('nightly-export', 'Nightly export', 1, '2026-12-08T16:00:00Z', ?)",
        (spec,),
    )
    conn.execute(
        "INSERT INTO runs (job_key, origin, due_at, state, created_at, tries_used, holds)"
        " VALUES ('nightly-export', 'manual', '2026-12-08T16:00:00Z', 'running',"
        " '2026-12-08T16:00:00Z', 1, '[\"warehouse\"]')"
    )
    conn.execute("PRAGMA user_version = 6")
    conn.commit()
    conn.close()
    upgraded = db.connect(home)
    assert upgraded.execute("PRAGMA user_version").fetchone()[0] == 7
    row = upgraded.execute("SELECT state, holds, job_at_turn FROM runs").fetchone()
    assert tuple(row) == ("running", '["warehouse"]', None)
    run = store.get_run(upgraded, 1)
    assert run is not None
    assert store.job_at_turn(upgraded, run) == store.get_job(upgraded, "nightly-export")
