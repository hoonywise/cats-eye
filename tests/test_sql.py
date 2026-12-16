import io
import os
import sqlite3
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from cats_eye import db, sql, store
from cats_eye.connections import Connection, password_env
from cats_eye.model import Check, Job, Run, RunState, SqlExport, State
from tests.builders import job
from tests.cli_helpers import KEYRING_OFF
from tests.helpers import load

DUE = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)


def orders_db(tmp_path: Path) -> Path:
    path = tmp_path / "orders.db"
    conn = sqlite3.connect(path)
    conn.execute("create table orders (region text, amount numeric)")
    conn.execute("insert into orders values ('north', 10), ('south', 20.5)")
    conn.execute("create table load_log (done integer)")
    conn.execute("insert into load_log values (1)")
    conn.commit()
    conn.close()
    return path


def set_up(
    tmp_path: Path,
    query: str,
    *,
    export: bool = True,
    connection: Connection | None = None,
) -> tuple[Path, int]:
    """A data folder with the connection `warehouse` (SQLite, on the orders database unless one is
    given), a job running the query as an export or as a check, and a run of it due at 2026-12-16
    12:00 UTC. The home and the run's id."""
    home = tmp_path / "home"
    folder = tmp_path / "out"
    folder.mkdir(parents=True, exist_ok=True)
    c = connection or Connection("warehouse", "sqlite", database=str(orders_db(tmp_path)))
    if export:
        a_job = job("orders", sql=SqlExport("warehouse", query, str(folder), "orders_{date}.csv"))
    else:
        a_job = job("orders", waits_for=Check("", connection="warehouse", query=query))
    load(home, a_job)
    conn = db.connect(home)
    try:
        store.put_connection(conn, c)
        now = datetime.now(UTC)
        empty = State({}, (), (), now, now)
        state = replace(
            empty,
            jobs={"orders": a_job},
            runs=(Run(-1, "orders", "manual", DUE, RunState.RUNNING, now, started_at=now),),
        )
        with db.transaction(conn):
            ids = store.save_state(conn, State({"orders": a_job}, (), (), now, now), state, now)
    finally:
        conn.close()
    return home, ids[-1]


def do(what, home: Path, target, environ=None) -> tuple[int, str]:
    out = io.StringIO()
    code = what(home, target, out, environ or {})
    return code, out.getvalue()


def test_an_export_writes_the_rows_and_says_how_many(tmp_path):
    home, run_id = set_up(tmp_path, "select region, amount from orders order by region")
    code, out = do(sql.export, home, run_id)
    assert code == 0, out
    written = (tmp_path / "out" / "orders_2026-12-16.csv").read_bytes()
    assert written.startswith(b"\xef\xbb\xbf")
    assert written.decode("utf-8-sig").splitlines() == ["region,amount", "north,10", "south,20.5"]
    assert 'cats-eye: connecting to "warehouse" (SQLite, ' in out
    assert "wrote 2 rows and 2 columns to" in out


def test_a_trailing_semicolon_and_blank_lines_are_dropped(tmp_path):
    home, run_id = set_up(tmp_path, "\n  select region from orders;  \n\n")
    code, out = do(sql.export, home, run_id)
    assert code == 0, out


def test_a_query_is_sent_as_written(tmp_path):
    home, run_id = set_up(tmp_path, "select '12:30' as t, 'a :b' as u, '50%' as p")
    code, out = do(sql.export, home, run_id)
    assert code == 0, out
    text = (tmp_path / "out" / "orders_2026-12-16.csv").read_text("utf-8-sig")
    assert "12:30,a :b,50%" in text


def test_a_statement_without_rows_fails(tmp_path):
    home, run_id = set_up(tmp_path, "create temp table t (x)")
    code, out = do(sql.export, home, run_id)
    assert code == 1
    assert "cats-eye: the statement gives no rows to save; a SQL export needs a query.\n" in out
    assert not list((tmp_path / "out").iterdir())


def test_the_database_is_only_read(tmp_path):
    home, run_id = set_up(tmp_path, "update orders set amount = 0")
    code, out = do(sql.export, home, run_id)
    assert code == 1
    assert "cats-eye: the database said: attempt to write a readonly database" in out
    conn = sqlite3.connect(tmp_path / "orders.db")
    assert conn.execute("select sum(amount) from orders").fetchone() == (30.5,)
    conn.close()


def test_a_missing_sqlite_file_is_not_made(tmp_path):
    missing = tmp_path / "nope.db"
    c = Connection("warehouse", "sqlite", database=str(missing))
    home, run_id = set_up(tmp_path, "select 1", connection=c)
    code, out = do(sql.export, home, run_id)
    assert code == 1, out
    assert not missing.exists()


def test_the_password_never_reaches_a_line(tmp_path):
    # SQLAlchemy refuses a password on a SQLite URL, so this is a SQLite connection whose
    # password is in the environment all the same: the lines are cleaned whatever the kind.
    c = Connection("warehouse", "sqlite", database=str(orders_db(tmp_path)))
    home, run_id = set_up(tmp_path, 'select * from "tok-123"', connection=c)
    code, out = do(sql.export, home, run_id, {password_env("warehouse"): "tok-123"})
    assert code == 1
    assert "no such table: ***" in out
    assert "tok-123" not in out


def test_a_missing_driver_is_said_with_the_install_line(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "oracledb", None)
    c = Connection("warehouse", "oracle", user="report_user", tns="WH")
    home, run_id = set_up(tmp_path, "select 1 from dual", connection=c)
    code, out = do(sql.export, home, run_id)
    assert code == 1
    assert (
        "cats-eye: the driver oracledb is not installed in cats-eye's Python; "
        f'install it with: "{sys.executable}" -m pip install oracledb.\n'
    ) in out


@pytest.mark.parametrize(
    ("query", "code", "end"),
    [
        ("select done from load_log", 0, "yes."),
        ("select 0", 1, "not yet, the first value is zero."),
        ("select 0.0", 1, "not yet, the first value is zero."),
        ("select null", 1, "not yet, the first value is NULL."),
        ("select '  '", 1, "not yet, the first value is empty."),
        ("select 1 where 0", 1, "not yet, no rows."),
        ("select 'x'", 0, "yes."),
    ],
)
def test_a_check_passes_only_on_a_real_value(tmp_path, query, code, end):
    home, run_id = set_up(tmp_path, query, export=False)
    got, out = do(sql.check, home, run_id)
    assert got == code
    assert out == f'cats-eye: asked "warehouse": {end}\n'


def test_a_check_never_says_its_value(tmp_path):
    home, run_id = set_up(tmp_path, "select 'value-42'", export=False)
    code, out = do(sql.check, home, run_id)
    assert code == 0
    assert out.endswith("yes.\n")
    assert "value-42" not in out


def test_a_failing_check_is_not_yet_with_the_reason(tmp_path):
    home, run_id = set_up(tmp_path, "select * from nowhere", export=False)
    code, out = do(sql.check, home, run_id)
    assert code == 1
    assert 'asked "warehouse": not yet: the database said: no such table: nowhere.' in out


def test_a_run_of_the_other_kind_is_said(tmp_path):
    home, run_id = set_up(tmp_path, "select 1", export=False)
    assert do(sql.export, home, run_id) == (1, f"cats-eye: run {run_id} is not a SQL export.\n")
    home, run_id = set_up(tmp_path / "again", "select 1")
    assert do(sql.check, home, run_id) == (1, f"cats-eye: run {run_id} has no query to ask.\n")


def test_test_connects_and_says_so(tmp_path):
    home, _ = set_up(tmp_path, "select 1")
    code, out = do(sql.test, home, "warehouse")
    assert code == 0
    assert out.startswith('cats-eye: connected to "warehouse" in ')
    assert out.endswith(" s.\n")


def test_a_check_of_an_unknown_connection_is_not_yet(tmp_path):
    home, run_id = set_up(tmp_path, "select 1", export=False)
    conn = db.connect(home)
    store.delete_connection(conn, "warehouse")
    conn.close()
    assert do(sql.check, home, run_id) == (
        1,
        'cats-eye: asked "warehouse": not yet: there is no database connection "warehouse" here.\n',
    )


def test_an_unknown_connection_is_said(tmp_path):
    home, _ = set_up(tmp_path, "select 1")
    code, out = do(sql.test, home, "nowhere")
    assert (code, out) == (1, 'cats-eye: there is no database connection "nowhere" here.\n')


def test_the_program_runs_from_the_command_line(tmp_path):
    home, run_id = set_up(tmp_path, "select 'x'", export=False)
    done = subprocess.run(
        [sys.executable, "-m", "cats_eye", "--home", str(home), "sql", "check", str(run_id)],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHON_KEYRING_BACKEND": KEYRING_OFF},
    )
    assert done.returncode == 0, done.stderr
    assert 'asked "warehouse": yes.' in done.stdout


def test_clean_query_and_passes():
    assert sql.clean_query(" select 1 ; ") == "select 1"
    assert sql.passes(False) == "is false"
    assert sql.passes(True) is None
    assert sql.passes(Job) is None


def test_a_query_is_sent_without_parameters(tmp_path, monkeypatch):
    from sqlalchemy.dialects.sqlite.pysqlite import SQLiteDialect_pysqlite as Dialect

    calls = []
    original = Dialect.do_execute_no_params

    def spy(self, cursor, statement, context=None):
        calls.append(statement)
        return original(self, cursor, statement, context)

    monkeypatch.setattr(Dialect, "do_execute_no_params", spy)
    home, run_id = set_up(tmp_path, "select region from orders where region like 'n%'")
    assert do(sql.export, home, run_id)[0] == 0
    home, run_id = set_up(tmp_path / "c", "select 'a' like 'a%'", export=False)
    assert do(sql.check, home, run_id)[0] == 0
    assert len(calls) == 2


def test_a_line_that_cannot_be_written_leaks_nothing(tmp_path, capsys):
    class Broken(io.StringIO):
        def write(self, text):
            raise UnicodeEncodeError("charmap", text, 0, 1, "cannot encode")

    home, run_id = set_up(tmp_path, 'select * from "tok-123"')
    code = sql.export(home, run_id, Broken(), {password_env("warehouse"): "tok-123"})
    assert code == 1
    seen = capsys.readouterr()
    assert "tok-123" not in seen.out + seen.err
    assert "Traceback" not in seen.err


def test_sqlalchemy_is_imported_only_by_the_sql_program():
    modules = "cli, scheduler, runner, doctor, connections, dashboard.app"
    imports = ", ".join(f"cats_eye.{m}" for m in modules.split(", "))
    done = subprocess.run(
        [sys.executable, "-c", f'import sys, {imports}; print("sqlalchemy" in sys.modules)'],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHON_KEYRING_BACKEND": KEYRING_OFF},
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "False"
