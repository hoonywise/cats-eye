"""The SQL program: `python -m cats_eye --home HOME sql export|check|test TARGET`.

The runner starts `export` for a run, the scheduler starts `check` for a run waiting for a query,
and `connections test` and `doctor` start `test` for a connection (`sql_launch.test`). It is the
only module that imports SQLAlchemy at module level. It reads its run and connection from the
database and the password from its environment, as `password_env(name)`.

Every line it writes has the password's text replaced with `***`. Rows go only into the export
file: a check says the kind of answer, never the value. Nothing is committed: every connection is
rolled back and closed."""

import contextlib
import os
import sqlite3
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TextIO

import sqlalchemy
from sqlalchemy import exc
from sqlalchemy.engine import URL, make_url
from sqlalchemy.pool import NullPool

from cats_eye import clock, db, sql_files, store
from cats_eye.connections import DRIVERS, PORTS, Connection, describe, password_env
from cats_eye.model import Job, Run

BATCH = 1000


def clean_query(text: str) -> str:
    """The text as the driver gets it: stripped, without one trailing `;`."""
    text = text.strip()
    if text.endswith(";"):
        text = text[:-1]
    return text.strip()


def passes(value: object) -> str | None:
    """None when the value is a real one; otherwise the reason word."""
    read = getattr(value, "read", None)
    if callable(read):
        value = read()
    if value is None:
        return "is NULL"
    if isinstance(value, str | bytes) and not value.strip():
        return "is empty"
    if value is False:
        return "is false"
    if isinstance(value, int | float) and not isinstance(value, bool) and value == 0:
        return "is zero"
    if not isinstance(value, bool | int | float | str | bytes) and _is_zero(value):
        return "is zero"
    return None


def _is_zero(value: object) -> bool:
    try:
        return bool(value == 0)  # a Decimal
    except Exception:
        return False


def url_for(c: Connection, password: str | None) -> tuple[URL, dict[str, str]]:
    """The SQLAlchemy URL for the connection, and the arguments its driver is given when it
    connects. Neither imports a driver. A URL masks its password when it is shown (`str`,
    `repr`). SQLite's URL names no file: `engine_for` opens it read-only itself."""
    if c.kind == "sqlite":
        return make_url("sqlite://"), {}
    if c.kind == "other":
        url = make_url(c.url or "")
        return (url.set(password=password) if password else url), {}
    if c.kind == "oracle":
        if c.tns is not None:
            url = URL.create("oracle+oracledb", username=c.user, password=password, host=c.tns)
            # A thick connection's TNS folder goes to `thick_mode`, not to the connect arguments.
            return url, ({"config_dir": c.tns_folder} if c.tns_folder and not c.thick else {})
        url = URL.create(
            "oracle+oracledb",
            username=c.user,
            password=password,
            host=c.server,
            port=c.port or PORTS["oracle"],
            query={"service_name": c.database or ""},
        )
        return url, {}
    driver = {"postgresql": "postgresql+psycopg", "mysql": "mysql+pymysql"}[c.kind]
    url = URL.create(
        driver,
        username=c.user,
        password=password,
        host=c.server,
        port=c.port or PORTS[c.kind],
        database=c.database,
    )
    return url, {}


def thick_mode_for(c: Connection) -> dict[str, str] | None:
    """SQLAlchemy's `thick_mode` for the connection: None unless it is a thick Oracle one, else
    the Oracle Client's folder (`lib_dir`) and the TNS folder (`config_dir`), each when set."""
    if c.kind != "oracle" or not c.thick:
        return None
    mode: dict[str, str] = {}
    if c.client_folder:
        mode["lib_dir"] = c.client_folder
    if c.tns_folder:
        mode["config_dir"] = c.tns_folder
    return mode


class ClientNotLoaded(Exception):
    """The Oracle Client could not be loaded for a thick connection. The text is the reason."""


def engine_for(c: Connection, password: str | None) -> sqlalchemy.Engine:
    """The engine for the connection. It makes no connection until it is used, and keeps none. For
    a thick connection it loads the Oracle Client, and raises `ClientNotLoaded` if that fails."""
    url, args = url_for(c, password)
    if c.kind == "sqlite":
        database = c.database or ""

        def creator() -> sqlite3.Connection:
            return sqlite3.connect(Path(database).as_uri() + "?mode=ro", uri=True)

        return sqlalchemy.create_engine(url, creator=creator, poolclass=NullPool)
    thick = thick_mode_for(c)
    if thick is None:
        return sqlalchemy.create_engine(url, connect_args=args, poolclass=NullPool)
    try:
        # An empty dict is passed as True: SQLAlchemy initialises the client for either.
        return sqlalchemy.create_engine(
            url, connect_args=args, poolclass=NullPool, thick_mode=thick or True
        )
    except ImportError:
        raise  # no oracledb, or a broken install of it: said as the driver's failure
    except Exception as error:
        if not type(error).__module__.startswith("oracledb"):
            raise  # not the driver's own: said as what it is
        if c.client_folder:
            where = f"from {c.client_folder}"
        else:  # Windows looks in PATH; the others in the system's library search path
            where = "from PATH" if os.name == "nt" else "from the system's library search path"
        raise ClientNotLoaded(
            f"the Oracle Client could not be loaded ({where}): {error}"
        ) from error


def one_line(text: str) -> str:
    """The text's lines joined into one, each without the spaces around it; blank ones left out.
    A driver can put a cause or a help link on a line of its own."""
    return " ".join(part.strip() for part in text.splitlines() if part.strip())


class _Lines:
    """Writes lines to `out`, with the password's text replaced by `***`, each one line: a
    message of several lines is joined into one, so every line starts with `cats-eye:`."""

    def __init__(self, out: TextIO, password: str | None) -> None:
        self._out = out
        self._password = password

    def __call__(self, text: str) -> None:
        if self._password:
            text = text.replace(self._password, "***")  # first: a password could hold a line break
        text = one_line(text)
        try:
            self._out.write(f"cats-eye: {text}\n")
            self._out.flush()
        except (OSError, ValueError):  # includes UnicodeEncodeError: a line lost is not a traceback
            pass


def _reason(error: Exception) -> str:
    """Why it failed, without a full stop at its end: the line it goes in adds one. It may hold
    line breaks, from the database's message: the line joins them (`_Lines`)."""
    return _why(error).rstrip().removesuffix(".")


def _why(error: Exception) -> str:
    if isinstance(error, ClientNotLoaded):
        return str(error)
    if isinstance(error, ModuleNotFoundError):
        if error.name is None:
            return "the driver is not installed in cats-eye's Python"
        package = error.name.split(".")[0]
        if package not in DRIVERS.values():  # its module's name need not be its package's
            return (
                f"the Python module {error.name} is not installed in cats-eye's Python; "
                "install the driver package that provides it"
            )
        return (
            f"the driver {package} is not installed in cats-eye's Python; "
            f'install it with: "{sys.executable}" -m pip install {package}'
        )
    if isinstance(error, exc.NoSuchModuleError):
        drivername = str(error).rsplit(":", 1)[-1].strip()
        return f"SQLAlchemy does not know the kind of database in the URL ({drivername})"
    if isinstance(error, exc.DBAPIError):
        return f"the database said: {error.orig}"
    if isinstance(error, sql_files.WriteFailed):
        return str(error)
    return f"it failed: {type(error).__name__}: {error}"


def _count(n: int, noun: str) -> str:
    return f"{n:,} {noun}" if n == 1 else f"{n:,} {noun}s"


def _connection_of(home: Path, name: str) -> Connection | None:
    conn = db.connect(home)
    try:
        return store.connections(conn).get(name)
    finally:
        conn.close()


def _run_and_job(home: Path, run_id: int) -> tuple[Run, Job] | None:
    """The run and its job, a removed one too, as the runner reads it (`store.job_at_turn`): an
    export runs the job as it was when its run took its turn, and the rules keep a removed job's
    running run going. A run waiting for its check has not taken a turn, so it gets its job as it
    is now. None when there is no such run or job, or the job it kept cannot be read."""
    conn = db.connect(home)
    try:
        run = store.get_run(conn, run_id)
        job = None if run is None else store.job_at_turn(conn, run)
    except store.JobAtTurnUnreadable:
        return None
    finally:
        conn.close()
    return None if run is None or job is None else (run, job)


def _ask[T](
    c: Connection,
    out: TextIO,
    environ: Mapping[str, str],
    work: Callable[[_Lines, sqlalchemy.Connection], T],
    *,
    announce: bool = False,
    failed: Callable[[_Lines, str], None] | None = None,
) -> T | None:
    """Connect, call `work(line, connection)`, and always roll back and close. None when it
    failed: the reason has then been said. A rollback that fails is let go: nothing was
    committed, and the connection is closed anyway, so the work's own result, or its own
    failure, stands."""
    password = environ.get(password_env(c.name)) or None
    line = _Lines(out, password)
    engine = None
    try:
        if announce:
            line(f'connecting to "{c.name}" ({describe(c)}).')
        engine = engine_for(c, password)
        with engine.connect() as connection:
            try:
                return work(line, connection)
            finally:
                with contextlib.suppress(Exception):
                    connection.rollback()
    except Exception as error:
        reason = _reason(error)
        if failed is None:
            line(f"{reason}.")
        else:
            failed(line, reason)
        return None
    finally:
        if engine is not None:
            engine.dispose()


def export(home: Path, run_id: int, out: TextIO, environ: Mapping[str, str]) -> int:
    found = _run_and_job(home, run_id)
    if found is None or found[1].sql is None:
        _Lines(out, None)(f"run {run_id} is not a SQL export.")
        return 1
    run, job = found
    spec = job.sql
    assert spec is not None
    c = _connection_of(home, spec.connection)
    if c is None:
        _Lines(out, None)(f'there is no database connection "{spec.connection}" here.')
        return 1
    folder = Path(spec.folder)
    # Said before connecting, as the write would say it. os.path.isdir, not Path.is_dir: that
    # raises PermissionError inside a folder that cannot be entered, rather than answering False.
    if not os.path.isdir(folder):
        _Lines(out, environ.get(password_env(c.name)) or None)(
            f"the folder does not exist: {folder}."
        )
        return 1
    path = folder / sql_files.file_name(spec.file, run.due_at.astimezone(clock.local_zone()))
    started = time.monotonic()

    def work(line: _Lines, connection: sqlalchemy.Connection) -> bool:
        # The column names as the driver gives them: Oracle's dialect would turn REGION into region.
        result = connection.execution_options(
            stream_results=True, no_parameters=True, driver_column_names=True
        ).exec_driver_sql(clean_query(spec.query))
        if not result.returns_rows:
            line("the statement gives no rows to save; a SQL export needs a query.")
            return False
        columns = list(result.keys())
        rows = sql_files.write(path, columns, iter(lambda: result.fetchmany(BATCH), []))
        seconds = time.monotonic() - started
        line(
            f"wrote {_count(rows, 'row')} and {_count(len(columns), 'column')} "
            f"to {path} in {seconds:.1f} s."
        )
        return True

    return 0 if _ask(c, out, environ, work, announce=True) else 1


def check(home: Path, run_id: int, out: TextIO, environ: Mapping[str, str]) -> int:
    found = _run_and_job(home, run_id)
    if found is None or found[1].waits_for is None or found[1].waits_for.query is None:
        _Lines(out, None)(f"run {run_id} has no query to ask.")
        return 1
    waits = found[1].waits_for
    name = waits.connection or ""
    c = _connection_of(home, name)
    if c is None:
        _Lines(out, None)(
            f'asked "{name}": not yet: there is no database connection "{name}" here.'
        )
        return 1
    query = waits.query or ""

    def work(line: _Lines, connection: sqlalchemy.Connection) -> bool:
        result = connection.execution_options(
            stream_results=True, no_parameters=True, driver_column_names=True
        ).exec_driver_sql(clean_query(query))
        if not result.returns_rows:
            line(f'asked "{name}": not yet: the statement gives no rows; a check needs a query.')
            return False
        row = result.first()
        if row is None:
            line(f'asked "{name}": not yet, no rows.')
            return False
        word = passes(row[0])
        if word is not None:
            line(f'asked "{name}": not yet, the first value {word}.')
            return False
        line(f'asked "{name}": yes.')
        return True

    def failed(line: _Lines, reason: str) -> None:
        line(f'asked "{name}": not yet: {reason}.')

    return 0 if _ask(c, out, environ, work, failed=failed) else 1


def test(home: Path, name: str, out: TextIO, environ: Mapping[str, str]) -> int:
    c = _connection_of(home, name)
    if c is None:
        _Lines(out, None)(f'there is no database connection "{name}" here.')
        return 1
    started = time.monotonic()

    def work(line: _Lines, connection: sqlalchemy.Connection) -> bool:
        seconds = time.monotonic() - started
        who = "" if c.user is None else f" as {c.user}"
        line(f'connected to "{name}"{who} in {seconds:.1f} s.')
        return True

    return 0 if _ask(c, out, environ, work) else 1


def main(home: Path, what: str, target: str) -> int:
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:
        reconfigure(encoding="utf-8", errors="replace")
    if what == "test":
        return test(home, target, sys.stdout, os.environ)
    try:
        run_id = int(target)
    except ValueError:
        _Lines(sys.stdout, None)(f'"{target}" is not a run number.')
        return 1
    do = export if what == "export" else check
    return do(home, run_id, sys.stdout, os.environ)
