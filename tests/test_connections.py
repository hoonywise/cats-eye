import json
import sqlite3
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from cats_eye import connections, db, proc, sql_launch, store
from cats_eye.clock import utc
from cats_eye.connections import Act, Connection, Refused, change, describe, preview
from cats_eye.model import Check, Job, SqlExport, State
from cats_eye.stored_secrets import Secret
from tests.builders import job

NOW = utc(2026, 12, 16, 16)
FULL = str(Path(tempfile.gettempdir()) / "orders.db")
FULL_FOLDER = str(Path(tempfile.gettempdir()))
WAREHOUSE = Connection(
    "warehouse", "oracle", user="report_user", password="warehouse-password", tns="WH"
)


@pytest.fixture
def conn(home: Path) -> sqlite3.Connection:
    connection = db.connect(home)
    store.put_stored_secret(connection, Secret("warehouse-password", False, FULL, "PW"))
    return connection


def _save_jobs(conn: sqlite3.Connection, *jobs: Job) -> None:
    empty = State({}, (), (), NOW, NOW)
    with db.transaction(conn):
        store.save_state(conn, empty, State({j.key: j for j in jobs}, (), (), NOW, NOW), NOW)


def _specs(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    return [tuple(row) for row in conn.execute("SELECT name, spec FROM connections ORDER BY name")]


def test_a_connection_is_added_with_only_a_secrets_name(conn):
    assert change(conn, Act("add", WAREHOUSE)) == ["warehouse is added."]
    assert store.connections(conn)["warehouse"] == WAREHOUSE
    ((name, spec),) = _specs(conn)
    assert name == "warehouse"
    assert json.loads(spec) == {
        "kind": "oracle",
        "user": "report_user",
        "password": "warehouse-password",
        "tns": "WH",
    }


def test_preview_says_what_would_happen_and_writes_nothing(conn):
    assert preview(conn, Act("add", WAREHOUSE)) == [
        "warehouse will be added: Oracle, TNS name WH, as report_user."
    ]
    assert _specs(conn) == []


def test_change_replaces_the_whole_definition_and_remove_deletes_it(conn):
    change(conn, Act("add", WAREHOUSE))
    new = Connection("warehouse", "sqlite", database=FULL)
    assert preview(conn, Act("change", new)) == [f"warehouse will become: SQLite, {FULL}."]
    assert change(conn, Act("change", new)) == ["warehouse is changed."]
    assert store.connections(conn) == {"warehouse": new}
    assert preview(conn, Act("remove", Connection("warehouse", "x"))) == [
        "warehouse will be removed."
    ]
    assert change(conn, Act("remove", Connection("warehouse", "x"))) == ["warehouse is removed."]
    assert store.connections(conn) == {}


def _exists(conn: sqlite3.Connection) -> None:
    store.put_connection(conn, Connection("warehouse", "sqlite", database=FULL))


def _used_by_one(conn: sqlite3.Connection) -> None:
    _exists(conn)
    sql = SqlExport("warehouse", "SELECT 1", FULL_FOLDER, "a.csv")
    _save_jobs(conn, job("orders-export", name="Orders export", command="", folder="", sql=sql))


def _used_by_two(conn: sqlite3.Connection) -> None:
    _exists(conn)
    check = Check("", connection="warehouse", query="SELECT 1")
    _save_jobs(
        conn,
        job("a-refresh", name="Report refresh", waits_for=check),
        job("b-export", name="Orders export", waits_for=check),
    )


def _nothing(conn: sqlite3.Connection) -> None:
    pass


def _c(kind: str, **fields) -> Connection:
    return Connection("warehouse", kind, **fields)


def _refusal(setup, act: Act, reason: str, id: str):
    return pytest.param(setup, act, reason, id=id)


_BY_SERVER = {"server": "db.example.com", "database": "WH"}
_REFUSALS = [
    _refusal(
        _nothing,
        Act("add", Connection("Warehouse", "sqlite", database=FULL)),
        "a database connection's name uses lowercase letters, digits and single hyphens, "
        "like warehouse",
        "bad name",
    ),
    _refusal(
        _nothing,
        Act("add", _c("db2")),
        "the kind must be one of oracle, postgresql, mysql, sqlite, other",
        "unknown kind",
    ),
    _refusal(
        _nothing,
        Act("add", _c("postgresql", url="sqlite://", **_BY_SERVER)),
        "url is not used by a PostgreSQL connection",
        "url on postgresql",
    ),
    _refusal(
        _nothing,
        Act("add", _c("oracle", tns="WH", url="sqlite://")),
        "url is not used by an Oracle connection",
        "url on oracle",
    ),
    _refusal(
        _nothing,
        Act("add", _c("mysql", tns="WH", **_BY_SERVER)),
        "tns is not used by a MySQL connection",
        "tns on mysql",
    ),
    _refusal(
        _nothing,
        Act("add", _c("sqlite", database=FULL, tns_folder=FULL_FOLDER)),
        "tns folder is not used by a SQLite connection",
        "tns folder on sqlite",
    ),
    _refusal(
        _nothing,
        Act("add", _c("other", url="sqlite://", server="x")),
        "server is not used by an Other connection",
        "server on other",
    ),
    _refusal(
        _nothing,
        Act("add", _c("other", url="sqlite://", port=1)),
        "port is not used by an Other connection",
        "port on other",
    ),
    _refusal(
        _nothing,
        Act("add", _c("other", url="sqlite://", database="x")),
        "database is not used by an Other connection",
        "database on other",
    ),
    _refusal(
        _nothing,
        Act("add", _c("sqlite", database=FULL, user="u")),
        "user is not used by a SQLite connection",
        "user on sqlite",
    ),
    _refusal(
        _nothing,
        Act("add", _c("other", url="sqlite://", user="u")),
        "user is not used by an Other connection",
        "user on other",
    ),
    _refusal(
        _nothing,
        Act("add", _c("sqlite", database=FULL, password="warehouse-password")),
        "password is not used by a SQLite connection",
        "password on sqlite",
    ),
    _refusal(
        _nothing,
        Act("add", _c("oracle", tns="WH", **_BY_SERVER)),
        "an Oracle connection needs a TNS name, or a server and a service name, not both",
        "oracle both",
    ),
    _refusal(
        _nothing,
        Act("add", _c("oracle", user="u")),
        "an Oracle connection needs a TNS name, or a server and a service name, not both",
        "oracle neither",
    ),
    _refusal(
        _nothing,
        Act("add", _c("oracle", server="db.example.com")),
        "an Oracle connection by server needs a service name",
        "oracle no service",
    ),
    _refusal(
        _nothing,
        Act("add", _c("oracle", server="db.example.com", database="WH", tns_folder=FULL_FOLDER)),
        "a TNS folder goes with a TNS name",
        "folder without tns",
    ),
    _refusal(
        _nothing,
        Act("add", _c("oracle", tns="WH", tns_folder="relative/folder")),
        "the TNS folder must be given as a full path",
        "folder not full",
    ),
    _refusal(
        _nothing,
        Act("add", _c("postgresql", thick=True, **_BY_SERVER)),
        "thick mode is not used by a PostgreSQL connection",
        "thick on postgresql",
    ),
    _refusal(
        _nothing,
        Act("add", _c("sqlite", database=FULL, client_folder=FULL_FOLDER)),
        "client folder is not used by a SQLite connection",
        "client folder on sqlite",
    ),
    _refusal(
        _nothing,
        Act("add", _c("oracle", tns="WH", client_folder=FULL_FOLDER)),
        "a client folder goes with thick mode",
        "client folder without thick",
    ),
    _refusal(
        _nothing,
        Act("add", _c("oracle", tns="WH", thick=True, client_folder="instantclient")),
        "the client folder must be given as a full path",
        "client folder not full",
    ),
    _refusal(
        _nothing,
        Act("add", _c("postgresql", server="db.example.com")),
        "a PostgreSQL connection needs a server and a database",
        "postgresql no database",
    ),
    _refusal(
        _nothing,
        Act("add", _c("mysql", database="sales")),
        "a MySQL connection needs a server and a database",
        "mysql no server",
    ),
    _refusal(
        _nothing,
        Act("add", _c("sqlite", database="orders.db")),
        "a SQLite connection needs the full path of its file",
        "sqlite relative",
    ),
    _refusal(
        _nothing,
        Act("add", _c("sqlite")),
        "a SQLite connection needs the full path of its file",
        "sqlite none",
    ),
    _refusal(
        _nothing,
        Act("add", _c("other")),
        "an Other connection needs a SQLAlchemy URL",
        "other no url",
    ),
    _refusal(
        _nothing,
        Act("add", _c("other", url="not a url")),
        "the URL cannot be read as a SQLAlchemy URL",
        "other bad url",
    ),
    _refusal(
        _nothing,
        Act("add", _c("other", url="postgresql://report_user@db.example.com:5432x/sales")),
        "the URL cannot be read as a SQLAlchemy URL",
        "other url with a port that is not a number",
    ),
    _refusal(
        _nothing,
        Act("add", _c("oracle", tns="WH", port=1522)),
        "a TNS name goes without a server, port or service name",
        "oracle tns with a port",
    ),
    _refusal(
        _nothing,
        Act("add", _c("oracle", tns="WH", database="WHSVC")),
        "a TNS name goes without a server, port or service name",
        "oracle tns with a service name",
    ),
    _refusal(
        _nothing,
        Act("add", _c("other", url="postgresql://report_user:hunter2@db.example.com/sales")),
        "keep the password as a stored secret, not in the URL",
        "other url with password",
    ),
    *(
        _refusal(
            _nothing,
            Act("add", _c("other", url=url)),
            "keep the password as a stored secret, not in the URL",
            f"other url with {what}",
        )
        for what, url in (
            ("password=", "postgresql+psycopg://report_user@db.example.com/sales?password=x"),
            ("Password=", "postgresql+psycopg://report_user@db.example.com/sales?Password=x"),
            ("pwd=", "mssql+pyodbc://report_user@WH?driver=ODBC+Driver+18&pwd=x"),
            ("PWD=", "mssql+pyodbc://report_user@WH?PWD=x"),
            (
                "PWD= in odbc_connect",
                "mssql+pyodbc:///?odbc_connect="
                "DRIVER%3D%7BODBC+Driver+18%7D%3BSERVER%3Ddb.example.com%3BUID%3Dreport_user"
                "%3BPWD%3Dx",
            ),
            (
                "pwd = in odbc_connect",
                "mssql+pyodbc:///?odbc_connect=UID%3Dreport_user%3B+pwd+%3D+x",
            ),
            ("sslpassword=", "postgresql+psycopg://report_user@db.example.com/sales?sslpassword=x"),
            ("wallet_password=", "oracle+oracledb://report_user@WH/?wallet_password=x"),
            ("access_token=", "postgresql+psycopg://report_user@db.example.com/s?access_token=x"),
            ("passwd=", "mysql+pymysql://report_user@db.example.com/sales?passwd=x"),
            ("client_secret=", "mssql+pyodbc://report_user@WH?client_secret=x"),
            (
                "a token in odbc_connect",
                "mssql+pyodbc:///?odbc_connect=UID%3Dreport_user%3BAccessToken%3Dx",
            ),
        )
    ),
    _refusal(
        _nothing,
        Act("add", _c("postgresql", port=0, **_BY_SERVER)),
        "the port must be a whole number from 1 to 65535",
        "port 0",
    ),
    _refusal(
        _nothing,
        Act("add", _c("postgresql", port=65536, **_BY_SERVER)),
        "the port must be a whole number from 1 to 65535",
        "port 65536",
    ),
    _refusal(
        _nothing,
        Act("add", _c("oracle", tns="WH", password="Not A Name")),
        "the password must name a stored secret, like warehouse-password",
        "bad password name",
    ),
    _refusal(
        _nothing,
        Act("add", _c("oracle", tns="WH", password="other-password")),
        'there is no stored secret "other-password" here',
        "password secret missing",
    ),
    _refusal(
        _exists,
        Act("add", Connection("warehouse", "sqlite", database=FULL)),
        'there is already a database connection "warehouse"',
        "add existing",
    ),
    _refusal(
        _nothing,
        Act("change", Connection("warehouse", "sqlite", database=FULL)),
        'there is no database connection "warehouse"',
        "change missing",
    ),
    _refusal(
        _nothing,
        Act("remove", Connection("warehouse", "sqlite")),
        'there is no database connection "warehouse"',
        "remove missing",
    ),
    _refusal(
        _used_by_one,
        Act("remove", Connection("warehouse", "sqlite")),
        '"warehouse" is used by Orders export; change that job first',
        "used by one job",
    ),
    _refusal(
        _used_by_two,
        Act("remove", Connection("warehouse", "sqlite")),
        '"warehouse" is used by Orders export, Report refresh; change those jobs first',
        "used by two jobs",
    ),
]


@pytest.mark.parametrize(("setup", "act", "reason"), _REFUSALS)
def test_each_refusal_is_said_and_changes_nothing(
    conn: sqlite3.Connection, setup: Callable[[sqlite3.Connection], None], act: Act, reason: str
):
    setup(conn)
    before = _specs(conn)
    with pytest.raises(Refused) as caught:
        preview(conn, act)
    assert str(caught.value) == reason
    with pytest.raises(Refused) as caught:
        change(conn, act)
    assert str(caught.value) == reason
    assert _specs(conn) == before


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+psycopg://report_user@db.example.com/sales?sslmode=require",
        "postgresql+psycopg://report_user@db.example.com/sales?sslmode=verify-full&sslrootcert=x",
        "mssql+pyodbc:///?odbc_connect=DRIVER%3D%7BODBC+Driver+18%7D%3BTrusted_Connection%3Dyes",
        "mssql+pyodbc://report_user@WH?driver=ODBC+Driver+18&Authentication=ActiveDirectoryPassword",
        "sqlite:////data/orders.db",
    ],
)
def test_an_other_url_without_a_password_is_kept(conn, url: str):
    assert change(conn, Act("add", _c("other", url=url))) == ["warehouse is added."]


def test_an_other_connection_takes_a_password_secret_and_test_hands_it_over(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Its user is in the URL and its password a stored secret (spec 5.1): Test gives the SQL
    program the secret's value in its environment."""
    env_file = tmp_path / "reports" / ".env"
    env_file.parent.mkdir()
    env_file.write_text("WH_PASSWORD=pw-123\n")
    conn = db.connect(home)
    try:
        store.put_stored_secret(
            conn, Secret("warehouse-password", False, str(env_file), "WH_PASSWORD")
        )
        url = "mssql+pymssql://report_user@db.example.com/sales"
        other = Connection("warehouse", "other", password="warehouse-password", url=url)
        assert change(conn, Act("add", other)) == ["warehouse is added."]
        assert store.connections(conn)["warehouse"] == other
    finally:
        conn.close()
    given: list[Mapping[str, str]] = []

    def start(cls: type, command: object, **kwargs: Any) -> None:
        given.append(kwargs["env"])
        raise proc.CannotStart("not started in this test")

    monkeypatch.setattr(proc.Child, "start", classmethod(start))
    assert sql_launch.test(home, "warehouse") == (
        False,
        "the SQL program could not be started: not started in this test",
    )
    (env,) = given
    assert env[connections.password_env("warehouse")] == "pw-123"


def test_typed_text_is_cleaned(conn):
    change(conn, Act("add", Connection("a", "oracle", tns="  WH \n", user="  ")))
    assert store.connections(conn)["a"] == Connection("a", "oracle", tns="WH")
    change(conn, Act("add", Connection("b", "sqlite", database=f'"{FULL}"')))
    assert store.connections(conn)["b"].database == FULL
    change(conn, Act("add", Connection("c", "oracle", tns="WH", tns_folder=f' "{FULL_FOLDER}" ')))
    assert store.connections(conn)["c"].tns_folder == FULL_FOLDER


@pytest.mark.parametrize(
    ("c", "words"),
    [
        (Connection("w", "oracle", tns="WH"), "Oracle, TNS name WH"),
        (
            Connection("w", "oracle", tns="WH", tns_folder="/net/admin"),
            "Oracle, TNS name WH in /net/admin",
        ),
        (
            Connection("w", "oracle", server="db.example.com", database="WH"),
            "Oracle, db.example.com:1521/WH",
        ),
        (
            Connection("w", "postgresql", server="db.example.com", database="sales", port=5433),
            "PostgreSQL, db.example.com:5433/sales",
        ),
        (
            Connection("w", "postgresql", server="db.example.com", database="sales"),
            "PostgreSQL, db.example.com:5432/sales",
        ),
        (
            Connection("w", "mysql", server="db.example.com", database="sales", user="report_user"),
            "MySQL, db.example.com:3306/sales, as report_user",
        ),
        (Connection("w", "sqlite", database="/data/orders.db"), "SQLite, /data/orders.db"),
        (Connection("w", "other", url="sqlite:////data/o.db"), "Other, sqlite:////data/o.db"),
        (
            Connection("w", "oracle", tns="WH", user="report_user"),
            "Oracle, TNS name WH, as report_user",
        ),
    ],
)
def test_describe_says_kind_where_and_who(c: Connection, words: str):
    assert describe(c) == words


def test_password_env_names_the_connection():
    assert connections.password_env("sales-db") == "CATS_EYE_DB_PASSWORD_SALES_DB"


def test_used_by_names_the_jobs_and_how(conn):
    _exists(conn)
    sql = SqlExport("warehouse", "SELECT 1", FULL_FOLDER, "a.csv")
    check = Check("", connection="warehouse", query="SELECT 1")
    _save_jobs(
        conn,
        job("report-refresh", name="Report refresh", waits_for=check),
        job("orders-export", name="Orders export", command="", folder="", sql=sql),
        job("other", name="Other", waits_for=Check("", connection="elsewhere", query="SELECT 1")),
    )
    assert connections.used_by(conn, "warehouse") == [
        ("Orders export", "export"),
        ("Report refresh", "check"),
    ]


def test_a_thick_connection_is_kept_and_described(conn):
    thick = Connection(
        "warehouse", "oracle", user="report_user", tns="WH", thick=True, client_folder=FULL_FOLDER
    )
    assert change(conn, Act("add", thick)) == ["warehouse is added."]
    ((_name, spec),) = _specs(conn)
    assert json.loads(spec) == {
        "kind": "oracle",
        "user": "report_user",
        "tns": "WH",
        "thick": True,
        "client_folder": FULL_FOLDER,
    }
    assert describe(thick) == (
        f"Oracle, TNS name WH, thick mode (client {FULL_FOLDER}), as report_user"
    )
    assert describe(replace(thick, client_folder=None)) == (
        "Oracle, TNS name WH, thick mode, as report_user"
    )


def test_a_quoted_client_folder_loses_its_quotes(conn):
    change(
        conn,
        Act(
            "add", Connection("c", "oracle", tns="WH", thick=True, client_folder=f'"{FULL_FOLDER}"')
        ),
    )
    assert store.connections(conn)["c"].client_folder == FULL_FOLDER


def test_change_without_thick_makes_the_connection_thin_again(conn):
    thick = Connection(
        "warehouse", "oracle", user="report_user", tns="WH", thick=True, client_folder=FULL_FOLDER
    )
    change(conn, Act("add", thick))
    thin = Connection("warehouse", "oracle", user="report_user", tns="WH")
    change(conn, Act("change", thin))
    ((_name, spec),) = _specs(conn)
    assert json.loads(spec) == {"kind": "oracle", "user": "report_user", "tns": "WH"}


def test_a_connection_kept_before_thick_mode_reads_back_thin():
    c = connections.from_spec("warehouse", {"kind": "oracle", "tns": "WH"})
    assert c.thick is None and c.client_folder is None
