import io
import os
import sqlite3
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
import sqlalchemy
from sqlalchemy import exc

from cats_eye import clock, db, sql, store
from cats_eye.clock import to_text
from cats_eye.connections import Connection, password_env
from cats_eye.model import Check, Run, RunState, SqlExport, State
from tests.builders import LA, job
from tests.cli_helpers import KEYRING_OFF
from tests.helpers import load

DUE = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _in_los_angeles(monkeypatch: pytest.MonkeyPatch) -> None:
    """The file is named by the run's day in the local zone: pinned, so DUE is 2026-12-16 on any
    machine (in Auckland it would be the 17th)."""
    monkeypatch.setattr(clock, "local_zone", lambda: LA)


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
    folder: Path | None = None,
) -> tuple[Path, int]:
    """A data folder with the connection `warehouse` (SQLite, on the orders database unless one is
    given), a job running the query as an export or as a check, and a run of it due at 2026-12-16
    12:00 UTC. The home and the run's id."""
    home = tmp_path / "home"
    folder = folder or tmp_path / "out"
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


def _statements_sent(monkeypatch) -> list[str]:
    """The text of each statement the driver is given, from here on."""
    from sqlalchemy.dialects.sqlite.pysqlite import SQLiteDialect_pysqlite as Dialect

    sent: list[str] = []
    original = Dialect.do_execute_no_params

    def spy(self, cursor, statement, context=None):
        sent.append(statement)
        return original(self, cursor, statement, context)

    monkeypatch.setattr(Dialect, "do_execute_no_params", spy)
    return sent


def test_a_trailing_semicolon_and_blank_lines_are_dropped(tmp_path, monkeypatch):
    """SQLite would take the `;`, Oracle's driver refuses it: what the driver is given is looked
    at, not whether SQLite ran it."""
    sent = _statements_sent(monkeypatch)
    home, run_id = set_up(tmp_path, "\n  select region from orders;  \n\n")
    code, out = do(sql.export, home, run_id)
    assert code == 0, out
    assert sent == ["select region from orders"]
    home, run_id = set_up(tmp_path / "c", "select done from load_log ;\n", export=False)
    assert do(sql.check, home, run_id)[0] == 0
    assert sent[1:] == ["select done from load_log"]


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


def test_an_export_whose_job_was_removed_while_it_ran_still_writes(tmp_path):
    """The rules keep a removed job's running run going (a reload while its password was looked
    up): the program reads the job as the runner does, a removed one too."""
    home, run_id = set_up(tmp_path, "select region from orders order by region")
    conn = db.connect(home)
    try:
        with db.transaction(conn):
            conn.execute("UPDATE jobs SET removed_at = ? WHERE key = 'orders'", (to_text(DUE),))
        assert "orders" not in store.jobs(conn)
    finally:
        conn.close()
    code, out = do(sql.export, home, run_id)
    assert code == 0, out
    assert (tmp_path / "out" / "orders_2026-12-16.csv").exists()


def test_a_check_whose_job_was_removed_is_still_asked(tmp_path):
    home, run_id = set_up(tmp_path, "select done from load_log", export=False)
    conn = db.connect(home)
    try:
        with db.transaction(conn):
            conn.execute("UPDATE jobs SET removed_at = ? WHERE key = 'orders'", (to_text(DUE),))
    finally:
        conn.close()
    assert do(sql.check, home, run_id) == (0, 'cats-eye: asked "warehouse": yes.\n')


def _rollback_fails(monkeypatch) -> None:
    """Every rollback fails, as on a connection dropped just after the last fetch."""

    def broken(self):
        raise exc.OperationalError("ROLLBACK", None, Exception("the server went away"))

    monkeypatch.setattr(sqlalchemy.Connection, "rollback", broken)


def test_a_rollback_that_fails_once_the_work_is_done_leaves_its_result(tmp_path, monkeypatch):
    """cats-eye never commits, and the connection is closed anyway: a finished export stands."""
    _rollback_fails(monkeypatch)
    home, run_id = set_up(tmp_path, "select region from orders order by region")
    code, out = do(sql.export, home, run_id)
    assert code == 0, out
    assert "cats-eye: wrote 2 rows and 1 column to " in out
    assert "went away" not in out
    assert (tmp_path / "out" / "orders_2026-12-16.csv").exists()
    home, run_id = set_up(tmp_path / "c", "select done from load_log", export=False)
    assert do(sql.check, home, run_id) == (0, 'cats-eye: asked "warehouse": yes.\n')


def test_a_rollback_that_fails_after_failed_work_leaves_the_works_reason(tmp_path, monkeypatch):
    _rollback_fails(monkeypatch)
    home, run_id = set_up(tmp_path, "select * from nowhere", export=False)
    assert do(sql.check, home, run_id) == (
        1,
        'cats-eye: asked "warehouse": not yet: the database said: no such table: nowhere.\n',
    )


def test_a_check_whose_statement_gives_no_rows_says_it_needs_a_query(tmp_path):
    home, run_id = set_up(tmp_path, "create temp table t (x)", export=False)
    assert do(sql.check, home, run_id) == (
        1,
        'cats-eye: asked "warehouse": not yet: the statement gives no rows; '
        "a check needs a query.\n",
    )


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


def saved_after_its_turn(home: Path, run_id: int, query: str) -> None:
    """Keep the job of the run as it is, as the scheduler keeps it at the run's turn; then save
    the job with another query."""
    conn = db.connect(home)
    try:
        at_turn = store.get_job(conn, "orders")
        assert at_turn is not None and at_turn.sql is not None
        changed = replace(at_turn, sql=replace(at_turn.sql, query=query))
        now = datetime.now(UTC)
        with db.transaction(conn):
            store.keep_job_at_turn(conn, run_id, at_turn)
            store.save_state(
                conn,
                State({"orders": at_turn}, (), (), now, now),
                State({"orders": changed}, (), (), now, now),
                now,
            )
    finally:
        conn.close()


def test_an_export_runs_the_query_of_the_job_its_run_took_its_turn_with(tmp_path):
    home, run_id = set_up(tmp_path, "select region from orders order by region")
    saved_after_its_turn(home, run_id, "select amount from orders")
    code, out = do(sql.export, home, run_id)
    assert code == 0, out
    written = (tmp_path / "out" / "orders_2026-12-16.csv").read_bytes()
    assert written.decode("utf-8-sig").splitlines() == ["region", "north", "south"]


def test_an_export_whose_kept_job_cannot_be_read_is_said_as_no_export(tmp_path):
    home, run_id = set_up(tmp_path, "select region from orders")
    saved_after_its_turn(home, run_id, "select amount from orders")
    conn = db.connect(home)
    try:
        with db.transaction(conn):
            conn.execute("UPDATE runs SET job_at_turn = '[]' WHERE id = ?", (run_id,))
    finally:
        conn.close()
    assert do(sql.export, home, run_id) == (1, f"cats-eye: run {run_id} is not a SQL export.\n")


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


class _Lob:
    """A large value as a driver gives it: its text comes from `read()`."""

    def __init__(self, text: str | None) -> None:
        self._text = text

    def read(self) -> str | None:
        return self._text


def test_clean_query():
    assert sql.clean_query(" select 1 ; ") == "select 1"


@pytest.mark.parametrize(
    ("value", "word"),
    [
        (False, "is false"),
        (True, None),
        (None, "is NULL"),
        (0, "is zero"),
        (0.0, "is zero"),
        (Decimal("0"), "is zero"),
        (Decimal("0.00"), "is zero"),
        (Decimal("0.5"), None),
        ("", "is empty"),
        ("  ", "is empty"),
        (b"  ", "is empty"),
        (b"x", None),
        (_Lob(""), "is empty"),
        (_Lob(None), "is NULL"),
        (_Lob("done"), None),
        ("x", None),
        (datetime(2026, 12, 16), None),
    ],
)
def test_passes_only_a_real_value(value, word):
    assert sql.passes(value) == word


def test_a_query_is_sent_without_parameters(tmp_path, monkeypatch):
    """Sent as written, with no parameters, and asking for the column names as the driver gives
    them (`driver_column_names`), for an export and a check alike."""
    from sqlalchemy.dialects.sqlite.pysqlite import SQLiteDialect_pysqlite as Dialect

    calls = []
    original = Dialect.do_execute_no_params

    def spy(self, cursor, statement, context=None):
        assert context is not None
        calls.append((statement, context.execution_options.get("driver_column_names")))
        return original(self, cursor, statement, context)

    monkeypatch.setattr(Dialect, "do_execute_no_params", spy)
    home, run_id = set_up(tmp_path, "select region from orders where region like 'n%'")
    assert do(sql.export, home, run_id)[0] == 0
    home, run_id = set_up(tmp_path / "c", "select 'a' like 'a%'", export=False)
    assert do(sql.check, home, run_id)[0] == 0
    assert [named for _, named in calls] == [True, True]


def test_the_header_holds_the_column_names_as_the_database_gives_them(tmp_path, monkeypatch):
    """Oracle's dialect turns a name in capitals into lower case (`requires_name_normalize`):
    SQLite is made to do the same here, and the header still says REGION."""
    from sqlalchemy.dialects.sqlite.pysqlite import SQLiteDialect_pysqlite as Dialect

    monkeypatch.setattr(Dialect, "requires_name_normalize", True)
    query = 'select region as REGION, amount as "Mixed", 1 as lower_one from orders'
    home, run_id = set_up(tmp_path, query)
    code, out = do(sql.export, home, run_id)
    assert code == 0, out
    text = (tmp_path / "out" / "orders_2026-12-16.csv").read_text("utf-8-sig")
    assert text.splitlines()[0] == "REGION,Mixed,lower_one"


def _refused_with(monkeypatch, error: Exception) -> None:
    """Every engine made from here on fails with `error`, as a driver does when it connects."""

    def refuse(c, password):
        raise error

    monkeypatch.setattr(sql, "engine_for", refuse)


SAID_ON_TWO_LINES = (
    "DPY-6005: cannot connect to database.\nHelp: https://docs.example.com/dpy-6005."
)


def test_a_reason_of_two_lines_is_said_on_one_with_one_full_stop(tmp_path, monkeypatch):
    """python-oracledb puts the cause, and Oracle a help link, on a line of their own: each line
    the program writes is still one line, and a reason that ends in a full stop gets no second."""
    _refused_with(monkeypatch, exc.OperationalError(None, None, Exception(SAID_ON_TWO_LINES)))
    one_line = (
        "the database said: DPY-6005: cannot connect to database. "
        "Help: https://docs.example.com/dpy-6005."
    )
    home, run_id = set_up(tmp_path, "select 1", export=False)
    assert do(sql.check, home, run_id) == (
        1,
        f'cats-eye: asked "warehouse": not yet: {one_line}\n',
    )
    assert do(sql.test, home, "warehouse") == (1, f"cats-eye: {one_line}\n")
    _refused_with(monkeypatch, RuntimeError("first line\n\n  second line.\n"))
    assert do(sql.test, home, "warehouse") == (
        1,
        "cats-eye: it failed: RuntimeError: first line second line.\n",
    )


def test_a_missing_module_cats_eye_does_not_name_gets_no_install_line(tmp_path, monkeypatch):
    """An Other URL's driver: its module's name need not be its package's (MySQLdb comes from
    mysqlclient), so no pip line is made up."""
    _refused_with(monkeypatch, ModuleNotFoundError("No module named 'MySQLdb'", name="MySQLdb"))
    home, _ = set_up(tmp_path, "select 1")
    assert do(sql.test, home, "warehouse") == (
        1,
        "cats-eye: the Python module MySQLdb is not installed in cats-eye's Python; "
        "install the driver package that provides it.\n",
    )


def test_a_missing_part_of_a_named_driver_gets_the_drivers_install_line(tmp_path, monkeypatch):
    _refused_with(
        monkeypatch, ModuleNotFoundError("No module named 'psycopg.pq'", name="psycopg.pq")
    )
    home, _ = set_up(tmp_path, "select 1")
    assert do(sql.test, home, "warehouse") == (
        1,
        "cats-eye: the driver psycopg is not installed in cats-eye's Python; "
        f'install it with: "{sys.executable}" -m pip install psycopg.\n',
    )


def test_a_missing_driver_with_no_name_is_said_once(tmp_path, monkeypatch):
    _refused_with(monkeypatch, ModuleNotFoundError("No module named the driver"))
    home, _ = set_up(tmp_path, "select 1")
    assert do(sql.test, home, "warehouse") == (
        1,
        "cats-eye: the driver is not installed in cats-eye's Python.\n",
    )


def test_a_missing_folder_fails_before_connecting(tmp_path, monkeypatch):
    """Said at once, by its name: the driver, which is not installed here, is never reached."""
    monkeypatch.setitem(sys.modules, "oracledb", None)
    c = Connection("warehouse", "oracle", user="report_user", tns="WH")
    home, run_id = set_up(tmp_path, "select 1 from dual", connection=c)
    folder = tmp_path / "out"
    folder.rmdir()
    assert do(sql.export, home, run_id) == (
        1,
        f"cats-eye: the folder does not exist: {folder}.\n",
    )


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs folder permissions that bind"
)
def test_a_folder_inside_one_that_cannot_be_entered_is_said_as_missing(tmp_path):
    """A folder that cannot be looked at is said by its name, as a missing one is, never as a
    traceback: Path.is_dir raises PermissionError there, where os.path.isdir answers False."""
    locked = tmp_path / "locked"
    inner = locked / "out"
    home, run_id = set_up(tmp_path, "select region from orders", folder=inner)
    locked.chmod(0)
    try:
        answer = do(sql.export, home, run_id)
    finally:
        locked.chmod(0o700)
    assert answer == (1, f"cats-eye: the folder does not exist: {inner}.\n")


PASSWORD = "pw-123"


def _url(c: Connection, password: str | None = PASSWORD):
    url, args = sql.url_for(c, password)
    assert PASSWORD not in str(url) and PASSWORD not in repr(url)
    shown = (url.drivername, url.username, url.password, url.host, url.port, url.database)
    return shown, dict(url.query), args


def test_the_url_of_an_oracle_connection_by_tns_name():
    by_tns = Connection("warehouse", "oracle", user="report_user", tns="WH")
    assert _url(by_tns) == (
        ("oracle+oracledb", "report_user", PASSWORD, "WH", None, None),
        {},
        {},
    )
    in_folder = replace(by_tns, tns_folder="/srv/tns")
    assert _url(in_folder, None) == (
        ("oracle+oracledb", "report_user", None, "WH", None, None),
        {},
        {"config_dir": "/srv/tns"},
    )


def test_the_url_of_an_oracle_connection_by_server():
    by_server = Connection(
        "warehouse", "oracle", user="report_user", server="db.example.com", database="WH"
    )
    assert _url(by_server) == (
        ("oracle+oracledb", "report_user", PASSWORD, "db.example.com", 1521, None),
        {"service_name": "WH"},
        {},
    )
    assert _url(replace(by_server, port=1522))[0][4] == 1522


@pytest.mark.parametrize(
    ("kind", "driver", "port"),
    [("postgresql", "postgresql+psycopg", 5432), ("mysql", "mysql+pymysql", 3306)],
)
def test_the_url_of_a_server_connection(kind, driver, port):
    c = Connection("warehouse", kind, user="report_user", server="db.example.com", database="sales")
    assert _url(c) == ((driver, "report_user", PASSWORD, "db.example.com", port, "sales"), {}, {})
    assert _url(replace(c, port=6000))[0][4] == 6000


def test_the_url_of_an_other_connection_takes_its_password():
    c = Connection("warehouse", "other", url="mssql+pymssql://report_user@db.example.com/sales")
    assert _url(c) == (
        ("mssql+pymssql", "report_user", PASSWORD, "db.example.com", None, "sales"),
        {},
        {},
    )
    assert _url(c, None)[0][2] is None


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


def test_thick_mode_is_none_for_a_thin_connection():
    assert sql.thick_mode_for(Connection("warehouse", "oracle", tns="WH")) is None
    assert (
        sql.thick_mode_for(Connection("warehouse", "postgresql", server="s", database="d")) is None
    )


def test_thick_mode_takes_the_client_folder():
    c = Connection("warehouse", "oracle", tns="WH", thick=True)
    assert sql.thick_mode_for(replace(c, client_folder="C:\\Oracle\\instantclient")) == {
        "lib_dir": "C:\\Oracle\\instantclient"
    }
    assert sql.thick_mode_for(c) == {}


def test_thick_mode_takes_the_tns_folder_not_the_connect_arguments():
    thin = Connection("warehouse", "oracle", user="report_user", tns="WH", tns_folder="/srv/tns")
    thick = replace(thin, thick=True)
    assert sql.thick_mode_for(thick) == {"config_dir": "/srv/tns"}
    assert _url(thick)[2] == {}
    assert _url(thin)[2] == {"config_dir": "/srv/tns"}


class _DriverError(Exception):
    """Stands in for an error of python-oracledb, whose classes live in oracledb.exceptions."""

    __module__ = "oracledb.exceptions"


def _client_will_not_load(monkeypatch) -> None:
    real = sqlalchemy.create_engine

    def create_engine(*args, **kwargs):
        if "thick_mode" in kwargs:
            raise _DriverError(
                "DPI-1047: Cannot locate a 64-bit Oracle Client library: "
                '"The specified module could not be found".\n'
                "See https://example.invalid/help"
            )
        return real(*args, **kwargs)

    monkeypatch.setattr(sql.sqlalchemy, "create_engine", create_engine)


def test_a_client_that_cannot_be_loaded_is_said_in_one_line(tmp_path, monkeypatch):
    _client_will_not_load(monkeypatch)
    folder = str(tmp_path / "instantclient")
    said = (
        "DPI-1047: Cannot locate a 64-bit Oracle Client library: "
        '"The specified module could not be found". See https://example.invalid/help.'
    )
    c = Connection(
        "warehouse", "oracle", user="report_user", tns="WH", thick=True, client_folder=folder
    )
    home, _run = set_up(tmp_path, "select 1 from dual", connection=c)
    assert do(sql.test, home, "warehouse") == (
        1,
        f"cats-eye: the Oracle Client could not be loaded (from {folder}): {said}\n",
    )
    monkeypatch.setattr(sql.os, "name", "nt")
    search = "PATH"
    home2, _run = set_up(
        tmp_path / "two", "select 1 from dual", connection=replace(c, client_folder=None)
    )
    assert do(sql.test, home2, "warehouse") == (
        1,
        f"cats-eye: the Oracle Client could not be loaded (from {search}): {said}\n",
    )


def test_a_missing_driver_on_a_thick_connection_is_still_said_as_a_missing_driver(
    tmp_path, monkeypatch
):
    monkeypatch.setitem(sys.modules, "oracledb", None)
    c = Connection("warehouse", "oracle", user="report_user", tns="WH", thick=True)
    home, _run = set_up(tmp_path, "select 1 from dual", connection=c)
    assert do(sql.test, home, "warehouse") == (
        1,
        "cats-eye: the driver oracledb is not installed in cats-eye's Python; "
        f'install it with: "{sys.executable}" -m pip install oracledb.\n',
    )


def test_a_broken_driver_import_on_a_thick_connection_is_not_a_client_failure(
    tmp_path, monkeypatch
):
    def create_engine(*args, **kwargs):
        raise ImportError("DLL load failed while importing base_impl")

    monkeypatch.setattr(sql.sqlalchemy, "create_engine", create_engine)
    c = Connection("warehouse", "oracle", user="report_user", tns="WH", thick=True)
    home, _run = set_up(tmp_path, "select 1 from dual", connection=c)
    code, out = do(sql.test, home, "warehouse")
    assert code == 1
    assert out.startswith("cats-eye: ")
    assert not out.startswith("cats-eye: the Oracle Client could not be loaded")
    assert "DLL load failed while importing base_impl" in out


def test_engine_for_hands_the_thick_mode_to_sqlalchemy(monkeypatch):
    seen: list[dict] = []

    def create_engine(*args, **kwargs):
        seen.append(kwargs)
        return object()

    monkeypatch.setattr(sql.sqlalchemy, "create_engine", create_engine)
    full = Connection(
        "warehouse",
        "oracle",
        tns="WH",
        thick=True,
        client_folder="C:\\Oracle\\instantclient",
        tns_folder="/srv/tns",
    )
    sql.engine_for(full, None)
    sql.engine_for(replace(full, client_folder=None, tns_folder=None), None)
    assert seen[0]["thick_mode"] == {
        "lib_dir": "C:\\Oracle\\instantclient",
        "config_dir": "/srv/tns",
    }
    assert seen[0]["connect_args"] == {}
    assert seen[1]["thick_mode"] is True
    assert seen[1]["connect_args"] == {}


def test_without_a_client_folder_the_line_says_where_the_system_looks(tmp_path, monkeypatch):
    _client_will_not_load(monkeypatch)
    c = Connection("warehouse", "oracle", tns="WH", thick=True)
    home, _run = set_up(tmp_path, "select 1 from dual", connection=c)
    monkeypatch.setattr(sql.os, "name", "posix")
    _code, out = do(sql.test, home, "warehouse")
    assert "(from the system's library search path)" in out
    monkeypatch.setattr(sql.os, "name", "nt")
    _code, out = do(sql.test, home, "warehouse")
    assert "(from PATH)" in out


def test_an_error_that_is_not_the_drivers_is_not_a_client_failure(tmp_path, monkeypatch):
    def create_engine(*args, **kwargs):
        raise ValueError("bad thing")

    monkeypatch.setattr(sql.sqlalchemy, "create_engine", create_engine)
    c = Connection("warehouse", "oracle", tns="WH", thick=True)
    home, _run = set_up(tmp_path, "select 1 from dual", connection=c)
    assert do(sql.test, home, "warehouse") == (1, "cats-eye: it failed: ValueError: bad thing.\n")


def test_an_export_names_the_connection_before_a_client_fails_to_load(tmp_path, monkeypatch):
    _client_will_not_load(monkeypatch)
    c = Connection("warehouse", "oracle", user="report_user", tns="WH", thick=True)
    home, run_id = set_up(tmp_path, "select 1 from dual", connection=c)
    code, out = do(sql.export, home, run_id)
    lines = out.splitlines()
    assert code == 1
    assert lines[0] == (
        'cats-eye: connecting to "warehouse" (Oracle, TNS name WH, thick mode, as report_user).'
    )
    assert lines[1].startswith("cats-eye: the Oracle Client could not be loaded (from ")
    assert len(lines) == 2
