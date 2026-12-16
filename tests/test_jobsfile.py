import json
from dataclasses import replace
from datetime import time

import pytest

from cats_eye import jobsfile, sql_files
from cats_eye.model import ALL_DAYS, After, At, Check, Every, JobsFile, SqlExport
from tests.builders import after, at, every, job

EXAMPLE = r"""[shared.bi-token]

[jobs.warehouse-build]
name = "Warehouse build"
command = "python build_warehouse.py"
folder = 'C:\work\warehouse'
start = { at = ["05:30"], days = ["mon", "tue", "wed", "thu", "fri"] }
too_long = "2h"

[jobs.dashboard-refresh]
name = "Dashboard refresh"
command = "python -m refresh"
folder = 'C:\work\dashboards'
start = { at = ["08:45"] }
shares = ["bi-token"]
waits_for = { command = "python check_server_build.py", every = "5m", up_to = "45m", then = "run" }
if_fails = { tries = 1, wait = "5m" }

[jobs.vendor-download]
name = "Vendor download"
command = "python download_return_file.py"
folder = 'C:\work\vendor'
start = { every = "6h", until_success = true }
not_yet = [75]

[jobs.vendor-load]
name = "Vendor load"
command = "python load_return_file.py"
folder = 'C:\work\vendor'
start = { after = "vendor-download", only_if = "succeeded" }
"""


def test_the_spec_example_parses():
    f = jobsfile.parse(EXAMPLE)
    assert list(f.jobs) == [
        "warehouse-build",
        "dashboard-refresh",
        "vendor-download",
        "vendor-load",
    ]
    assert f.shared == {"bi-token": None}
    build, refresh, download, load = f.jobs.values()
    assert (
        build.start == At((time(5, 30),), frozenset({0, 1, 2, 3, 4})) and build.too_long_s == 7200
    )
    assert build.folder == r"C:\work\warehouse"
    assert refresh.waits_for == Check("python check_server_build.py", 300, 2700, "run")
    assert (refresh.shares, refresh.tries, refresh.retry_wait_s) == (("bi-token",), 1, 300)
    assert download.start == Every(
        360, time(0, 0), ALL_DAYS, True
    ) and download.not_yet == frozenset({75})
    assert load.start == After("vendor-download", False)


@pytest.mark.parametrize(
    "name, folder",
    [('Bob\'s "big" job', r"C:\it's here\x"), ("Se\u00f1al diaria", "/srv/d\u00eda")],
)
def test_what_is_written_reads_back_the_same(name, folder):
    f = jobsfile.parse(EXAMPLE)
    odd = replace(
        f.jobs["vendor-load"], name=name, folder=folder, env={"A": 'q"uote', "B": "back\\slash"}
    )
    f = JobsFile({**f.jobs, "vendor-load": odd}, f.shared)
    assert jobsfile.parse(jobsfile.dump(f)) == f
    assert jobsfile.from_dict(json.loads(json.dumps(jobsfile.to_dict(f)))) == f


def test_defaults_are_not_written():
    assert "if_missed" not in jobsfile.dump(jobsfile.parse(EXAMPLE))


@pytest.mark.parametrize(
    "change, problem",
    [
        (
            ('shares = ["bi-token"]', 'shars = ["bi-token"]'),
            'dashboard-refresh: "shars" is not a setting',
        ),
        (
            ('shares = ["bi-token"]', 'shares = ["bi-tokn"]'),
            'dashboard-refresh: "bi-tokn" is not declared under [shared]',
        ),
        (
            ('after = "vendor-download"', 'after = "vendor-dwnload"'),
            'vendor-load: it starts after "vendor-dwnload", which is not a job',
        ),
        (
            ('at = ["05:30"]', 'at = ["25:00"]'),
            'warehouse-build: "25:00" is not a time; use HH:MM from 00:00 to 23:59',
        ),
        (
            ('"mon", "tue"', '"monday", "tue"'),
            'warehouse-build: "monday" is not a day; use mon tue wed thu fri sat sun',
        ),
        (
            ('every = "6h"', 'every = "90s"'),
            "vendor-download: every must be whole minutes, from 1m to 24h",
        ),
        (
            ('at = ["08:45"]', 'at = ["08:45"], every = "1h"'),
            "dashboard-refresh: start needs exactly one of at, every, after",
        ),
        (
            ('at = ["08:45"]', 'at = ["08:45"], until_success = true'),
            "dashboard-refresh: until_success only works with every",
        ),
        (
            ("not_yet = [75]", "not_yet = [0]"),
            'vendor-download: 0 cannot be a "not yet" code, because 0 means success',
        ),
        (
            ('tries = 1, wait = "5m"', "tries = 1"),
            "dashboard-refresh: if_fails needs wait when tries is above 0",
        ),
        (
            ('name = "Vendor load"', 'name = "vendor download"'),
            '"Vendor download" is the name of two jobs: vendor-download, vendor-load',
        ),
        (('command = "python load_return_file.py"\n', ""), "vendor-load: command is missing"),
        # unknown keys inside the inline tables, at the top level, and the engine's own state
        (
            ("tries = 1, wait", "tries = 1, retries = 2, wait"),
            'dashboard-refresh: "retries" is not a setting of if_fails',
        ),
        (
            ('then = "run"', 'then = "run", twice = true'),
            'dashboard-refresh: "twice" is not a setting of waits_for',
        ),
        (
            ('only_if = "succeeded"', 'only_if = "succeeded", when = "x"'),
            'vendor-load: "when" is not a setting of start',
        ),
        (
            ("[shared.bi-token]", "[shared.bi-token]\n[extras.x]"),
            '"extras" is not a section; use [shared] and [jobs]',
        ),
        (
            ('too_long = "2h"', 'on_since = "2026-12-08T00:00:00Z"'),
            'warehouse-build: "on_since" is not a setting',
        ),
        # the rules the table implies
        (
            ("tries = 1, wait", "tries = 11, wait"),
            "dashboard-refresh: tries must be a whole number from 0 to 10",
        ),
        (('then = "run"', 'then = "later"'), 'dashboard-refresh: then must be "run" or "skip"'),
        (
            ('too_long = "2h"', 'if_interrupted = "ignore"'),
            'warehouse-build: if_interrupted must be "leave" or "run_again"',
        ),
        (
            ('too_long = "2h"', 'email = ["failed", "oops"]'),
            'warehouse-build: "oops" is not an event to email about; '
            "use failed interrupted late check",
        ),
        (
            ("not_yet = [75]", "not_yet = [256]"),
            'vendor-download: 256 cannot be a "not yet" code; use 1 to 255',
        ),
        (
            ('after = "vendor-download"', 'after = "vendor-load"'),
            "vendor-load: it cannot start after itself",
        ),
        (('too_long = "2h"', 'too_long = "soon"'), None),
        (
            ('too_long = "2h"', 'secrets = "report-token"'),
            'warehouse-build: secrets must be a table like { NAME = "report-token" }',
        ),
        (
            ('too_long = "2h"', 'secrets = { "A=B" = "report-token" }'),
            'warehouse-build: secrets name "A=B" cannot be empty or contain =',
        ),
        (
            ('too_long = "2h"', "secrets = { REPORT_TOKEN = 5 }"),
            'warehouse-build: secrets "REPORT_TOKEN" must name a stored secret, like report-token',
        ),
        (
            ('too_long = "2h"', 'secrets = { REPORT_TOKEN = "Report Token" }'),
            'warehouse-build: secrets "REPORT_TOKEN" must name a stored secret, like report-token',
        ),
        (
            (
                'too_long = "2h"',
                'env = { REPORT_TOKEN = "x" }\nsecrets = { REPORT_TOKEN = "report-token" }',
            ),
            'warehouse-build: "REPORT_TOKEN" is both in env and in secrets',
        ),
    ],
)
def test_a_mistake_is_named(change, problem):
    with pytest.raises(jobsfile.Problems) as found:
        jobsfile.parse(EXAMPLE.replace(*change))
    if problem is None:
        assert any(
            p.startswith("warehouse-build: too_long") and "soon" in p for p in found.value.problems
        )
    else:
        assert problem in found.value.problems


def test_a_name_in_env_and_in_secrets_is_the_same_in_any_case_on_windows():
    env = {"REPORT_TOKEN": "x", "MODE": "full", "Region": "west"}
    secrets = {"report_token": "report-token", "REGION": "region-key", "OTHER": "other-key"}
    assert jobsfile.in_env_and_secrets(env, secrets, any_case=True) == ["REPORT_TOKEN", "Region"]
    assert jobsfile.in_env_and_secrets(env, secrets, any_case=False) == []
    assert jobsfile.in_env_and_secrets({"B": "1", "A": "2"}, {"A": "a", "B": "b"}) == ["A", "B"]


def test_names_of_one_table_that_differ_only_in_case_are_twins_on_windows():
    names = ["Token", "OTHER", "TOKEN", "token"]
    assert jobsfile.case_twins(names, any_case=True) == [("Token", "TOKEN"), ("Token", "token")]
    assert jobsfile.case_twins(names, any_case=False) == []


def test_a_job_whose_names_differ_only_in_case_is_refused_on_windows(monkeypatch):
    """Windows has one variable for both spellings, so a job could not be given both."""
    real = jobsfile.case_twins
    monkeypatch.setattr(jobsfile, "case_twins", lambda names: real(names, any_case=True))
    tables = (
        'env = { Region = "w", REGION = "e" }\nsecrets = { Token = "a-token", TOKEN = "b-token" }'
    )
    with pytest.raises(jobsfile.Problems) as found:
        jobsfile.parse(EXAMPLE.replace('too_long = "2h"', f'too_long = "2h"\n{tables}'))
    assert 'warehouse-build: "Region" and "REGION" differ only in case' in found.value.problems
    assert 'warehouse-build: "Token" and "TOKEN" differ only in case' in found.value.problems


def test_a_jobs_secrets_are_read_and_written_inline():
    text = EXAMPLE.replace(
        'too_long = "2h"',
        'too_long = "2h"\nenv = { REGION = "west" }\nsecrets = { REPORT_TOKEN = "report-token" }',
    )
    parsed = jobsfile.parse(text)
    assert parsed.jobs["warehouse-build"].secrets == {"REPORT_TOKEN": "report-token"}
    assert (
        "env = { REGION = 'west' }\nsecrets = { REPORT_TOKEN = 'report-token' }\n"
        in jobsfile.dump(parsed)
    )
    assert jobsfile.parse(jobsfile.dump(parsed)) == parsed


def test_every_problem_is_reported_at_once():
    bad = EXAMPLE.replace('shares = ["bi-token"]', 'shars = ["x"]').replace(
        "not_yet = [75]", "not_yet = [0]"
    )
    with pytest.raises(jobsfile.Problems) as found:
        jobsfile.parse(bad)
    assert len(found.value.problems) == 2


def test_a_chain_may_not_loop():
    looped = EXAMPLE.replace(
        'start = { every = "6h", until_success = true }', 'start = { after = "vendor-load" }'
    )
    with pytest.raises(jobsfile.Problems) as found:
        jobsfile.parse(looped)
    assert "the chain vendor-download, vendor-load loops back on itself" in found.value.problems


def test_text_that_is_not_toml_says_where():
    with pytest.raises(jobsfile.Problems) as found:
        jobsfile.parse("[jobs.a\nname = 1")
    assert found.value.problems[0].startswith("line 1")


def test_dump_writes_settings_in_a_fixed_order_and_skips_defaults():
    f = JobsFile(
        {
            "a": job(
                "a",
                env={"K": "v"},
                start=at("05:30", "06:00", days="fri mon"),
                shares=("t",),
                waits_for=Check("probe", 60, 600, "skip"),
                not_yet=frozenset({75, 3}),
                tries=2,
                retry_wait_s=90,
                too_long_s=7200,
                if_interrupted="run_again",
                email=frozenset({"failed"}),
                on=False,
            ),
            "b": job("b", start=every("90m", start="01:00", until_success=True)),
            "c": job("c", start=after("a", either_way=True)),
        },
        {"t": "The thing"},
    )
    assert jobsfile.dump(f) == (
        "[shared.t]\n"
        "name = 'The thing'\n"
        "\n"
        "[jobs.a]\n"
        "name = 'A'\n"
        "command = 'true'\n"
        "folder = '.'\n"
        "on = false\n"
        "env = { K = 'v' }\n"
        "start = { at = ['05:30', '06:00'], days = ['mon', 'fri'] }\n"
        "shares = ['t']\n"
        "waits_for = { command = 'probe', every = '1m', up_to = '10m', then = 'skip' }\n"
        "not_yet = [3, 75]\n"
        "if_fails = { tries = 2, wait = '90s' }\n"
        "too_long = '2h'\n"
        "if_interrupted = 'run_again'\n"
        "email = ['failed']\n"
        "\n"
        "[jobs.b]\n"
        "name = 'B'\n"
        "command = 'true'\n"
        "folder = '.'\n"
        "start = { every = '90m', from = '01:00', until_success = true }\n"
        "\n"
        "[jobs.c]\n"
        "name = 'C'\n"
        "command = 'true'\n"
        "folder = '.'\n"
        "start = { after = 'a', only_if = 'either_way' }\n"
    )
    assert jobsfile.parse(jobsfile.dump(f)) == f


def test_on_since_is_engine_state_and_never_written():
    from datetime import UTC, datetime

    j = job("a", on_since=datetime(2026, 12, 8, tzinfo=UTC))
    assert "on_since" not in jobsfile.job_to_dict(j)
    assert jobsfile.job_from_dict("a", jobsfile.job_to_dict(j)).on_since is None


def test_job_from_dict_names_the_job_in_its_problems():
    with pytest.raises(jobsfile.Problems) as found:
        jobsfile.job_from_dict("a", {"name": "A", "folder": ".", "cmd": "x"})
    assert found.value.problems == ['a: "cmd" is not a setting', "a: command is missing"]


def test_a_job_key_is_lowercase_letters_digits_and_hyphens():
    with pytest.raises(jobsfile.Problems) as found:
        jobsfile.parse("[jobs.Bad_Key]\nname = 'x'\ncommand = 'x'\nfolder = '.'\n")
    assert "Bad_Key: a job key uses lowercase letters, digits and hyphens" in found.value.problems


def test_the_builders():
    assert (
        job("download").name == "Download" and job("a").command == "true" and job("a").folder == "."
    )
    assert at("08:00", days="mon tue") == At((time(8, 0),), frozenset({0, 1}))
    assert at("08:00").days == ALL_DAYS
    assert every("6h", start="01:30", until_success=True) == Every(360, time(1, 30), ALL_DAYS, True)
    assert after("a", True) == After("a", True)


def test_control_characters_are_escaped_and_read_back():
    f = JobsFile({"a": job("a", name="two\nlines\x01\x7f\ttab")}, {})
    written = jobsfile.dump(f)
    (line,) = (line for line in written.splitlines() if line.startswith("name = "))
    assert line == r'name = "two\nlines\u0001\u007F\ttab"'  # one line, every control escaped
    assert jobsfile.parse(written) == f


def test_an_empty_after_is_named():
    bad = EXAMPLE.replace('after = "vendor-download"', 'after = ""')
    with pytest.raises(jobsfile.Problems) as found:
        jobsfile.parse(bad)
    assert found.value.problems == ["vendor-load: after must be the key of a job"]


@pytest.mark.parametrize(
    "change, problem",
    [
        (('name = "Warehouse build"', 'name = ""'), "warehouse-build: name cannot be empty"),
        (
            ('command = "python -m refresh"', 'command = ""'),
            "dashboard-refresh: command cannot be empty",
        ),
        (
            ("folder = 'C:\\work\\vendor'\nstart = { every", "folder = ''\nstart = { every"),
            "vendor-download: folder cannot be empty",
        ),
        (
            ('at = ["05:30"]', 'at = [""]'),
            'warehouse-build: "" is not a time; use HH:MM from 00:00 to 23:59',
        ),
        (('every = "6h"', 'every = ""'), None),
        (
            ('command = "python check_server_build.py"', 'command = ""'),
            "dashboard-refresh: waits_for needs a command or a query",
        ),
        (("[shared.bi-token]", "[shared.bi-token]\nname = ''"), "bi-token: name must be text"),
        (
            ('shares = ["bi-token"]', 'shares = [""]'),
            'dashboard-refresh: "" is not declared under [shared]',
        ),
    ],
)
def test_empty_values_are_named(change, problem):
    with pytest.raises(jobsfile.Problems) as found:
        jobsfile.parse(EXAMPLE.replace(*change))
    if problem is None:
        assert any(p.startswith("vendor-download: every") for p in found.value.problems)
    else:
        assert problem in found.value.problems


@pytest.mark.parametrize(
    "text, line", [("[jobs.a]\nname =", 2), ("[jobs.a]\nname = 'x'\nfolder = [", 3), ("x =", 1)]
)
def test_a_file_cut_off_mid_value_still_says_its_line(text, line):
    with pytest.raises(jobsfile.Problems) as found:
        jobsfile.parse(text)
    assert found.value.problems[0].startswith(f"line {line}: ")


QUERY = "select region, count(*) as orders\nfrom orders\ngroup by region\n"


def an_export_file(folder, extra: str = "", sql: str = "") -> str:
    return (
        "[jobs.orders-export]\n"
        "name = 'Orders export'\n"
        "start = { at = ['06:30'] }\n"
        f"{extra}"
        "\n"
        "[jobs.orders-export.sql]\n"
        "connection = 'warehouse'\n"
        f"query = '''\n{QUERY}'''\n"
        f"folder = '{folder}'\n"
        "file = 'orders_{date}.csv'\n"
        f"{sql}"
    )


def test_a_sql_export_is_read_and_written_as_a_table_of_its_own(tmp_path):
    text = an_export_file(tmp_path)
    (export,) = jobsfile.parse(text).jobs.values()
    assert export.sql == SqlExport("warehouse", QUERY, str(tmp_path), "orders_{date}.csv")
    assert export.command == "" and export.folder == ""
    assert jobsfile.dump(jobsfile.parse(text)) == text
    assert jobsfile.folder_of(export) == str(tmp_path)
    assert jobsfile.folder_of(job("a", folder="x")) == "x"


def test_a_query_check_is_read_and_written_inline():
    text = (
        "[jobs.a]\nname = 'A'\ncommand = 'true'\nfolder = '.'\n"
        "waits_for = { connection = 'warehouse', query = 'select count(*) from load_log', "
        "every = '5m', up_to = '2h', then = 'skip' }\n"
    )
    parsed = jobsfile.parse(text)
    assert parsed.jobs["a"].waits_for == Check(
        "", 300, 7200, "skip", "warehouse", "select count(*) from load_log"
    )
    assert jobsfile.dump(parsed) == text


@pytest.mark.parametrize(
    "query",
    [
        "select 'a' as x\nfrom t\n",
        "select x from t where y = 'x'",
        "select x\nfrom t where y = 'x'",
        "select '''a''' as x\nfrom t\n",
        "select '\\' as a,\t1\nfrom t\n",
        "select 1\r\nfrom t\r\n",
        "select 1\nwhere x = ''",
    ],
)
def test_a_query_survives_saving_and_loading(query, tmp_path):
    export = SqlExport("warehouse", query, str(tmp_path), "o.csv")
    file = JobsFile({"a": job("a", command="", folder="", sql=export)}, {})
    again = jobsfile.parse(jobsfile.dump(file))
    assert again == file
    check = JobsFile({"a": job("a", waits_for=Check("", 60, 600, "run", "warehouse", query))}, {})
    assert jobsfile.parse(jobsfile.dump(check)) == check


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (("", "command = 'x'\n"), "orders-export: a SQL export has no command"),
        (("", "folder = 'x'\n"), "orders-export: a SQL export has its folder under sql"),
        (
            ("", "secrets = { A = 'b' }\n"),
            "orders-export: a SQL export gets its password from its connection; "
            "secrets are for a command",
        ),
        (
            ("", "waits_for = { command = 'x' }\n"),
            "orders-export: a SQL export can wait only for a query",
        ),
    ],
)
def test_a_sql_export_with_a_command_setting_is_named(change, problem, tmp_path):
    with pytest.raises(jobsfile.Problems) as found:
        jobsfile.parse(an_export_file(tmp_path, extra=change[1]))
    assert problem in found.value.problems


def test_sql_that_is_not_a_table_is_named():
    with pytest.raises(jobsfile.Problems) as found:
        jobsfile.parse("[jobs.a]\nname = 'A'\nsql = 'select 1'\n")
    assert "a: sql must be a table like [jobs.a.sql]" in found.value.problems


NEEDS_CONNECTION = (
    "orders-export: sql needs a connection: the name of a database connection, like warehouse"
)


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (("connection = 'warehouse'\n", ""), NEEDS_CONNECTION),
        (("connection = 'warehouse'", "connection = 5"), NEEDS_CONNECTION),
        (("connection = 'warehouse'", "connection = 'Ware House'"), NEEDS_CONNECTION),
        (("query = '''\n" + QUERY + "'''\n", ""), "orders-export: sql needs a query"),
        (("query = '''\n" + QUERY + "'''", "query = '  '"), "orders-export: sql needs a query"),
        (("folder = 'FOLDER'\n", ""), "orders-export: sql needs a folder"),
        (
            ("folder = 'FOLDER'", "folder = 'exports'"),
            "orders-export: the folder of a SQL export must be a full path",
        ),
        (("file = 'orders_{date}.csv'\n", ""), "orders-export: sql needs a file name"),
        (
            ("file = 'orders_{date}.csv'", "file = 'orders_{when}.csv'"),
            "orders-export: " + str(sql_files.file_name_problem("orders_{when}.csv")),
        ),
    ],
)
def test_a_sql_table_mistake_is_named(change, problem, tmp_path):
    text = an_export_file(tmp_path).replace(str(tmp_path), "FOLDER").replace(*change)
    text = text.replace("FOLDER", str(tmp_path))
    with pytest.raises(jobsfile.Problems) as found:
        jobsfile.parse(text)
    assert problem in found.value.problems


@pytest.mark.parametrize(
    ("check", "problem"),
    [
        (
            "{ command = 'x', query = 'select 1', connection = 'w' }",
            "a: waits_for needs a command or a query, not both",
        ),
        ("{ every = '5m' }", "a: waits_for needs a command or a query"),
        ("{ command = '' }", "a: waits_for needs a command or a query"),
        *(
            (
                f"{{ command = {command}, query = 'select 1', connection = 'w' }}",
                "a: waits_for needs a command or a query, not both",
            )
            for command in ("5", "''", "['a']", "'  '")
        ),
        ("{ command = 5 }", "a: waits_for needs a command or a query"),
        ("{ command = '  ' }", "a: waits_for needs a command or a query"),
        ("{ connection = 'w' }", "a: waits_for has a connection but no query"),
        ("{ query = 'select 1' }", "a: a query in waits_for needs a connection, like warehouse"),
        (
            "{ query = 'select 1', connection = 'No Good' }",
            "a: a query in waits_for needs a connection, like warehouse",
        ),
    ],
)
def test_a_wait_mistake_is_named(check, problem):
    text = f"[jobs.a]\nname = 'A'\ncommand = 'true'\nfolder = '.'\nwaits_for = {check}\n"
    with pytest.raises(jobsfile.Problems) as found:
        jobsfile.parse(text)
    assert problem in found.value.problems


@pytest.mark.parametrize(("table", "value"), [("env", "'x'"), ("secrets", "'report-token'")])
@pytest.mark.parametrize("name", ["CATS_EYE_DB_PASSWORD_WAREHOUSE", "CATS_EYE_DB_PASSWORD_"])
def test_a_name_cats_eye_keeps_for_a_connections_password_is_refused(table, value, name):
    """A command's own value or secret of that name would be taken for a connection's password,
    and share its record."""
    text = (
        f"[jobs.a]\nname = 'A'\ncommand = 'true'\nfolder = '.'\n{table} = {{ {name} = {value} }}\n"
    )
    with pytest.raises(jobsfile.Problems) as found:
        jobsfile.parse(text)
    assert (
        f'a: {table} name "{name}": names starting with CATS_EYE_DB_PASSWORD_ are kept for cats-eye'
    ) in found.value.problems


def test_the_name_kept_for_cats_eye_is_any_case_where_names_are():
    assert jobsfile.kept_for_cats_eye("CATS_EYE_DB_PASSWORD_WH", any_case=False)
    assert jobsfile.kept_for_cats_eye("cats_eye_db_password_wh", any_case=True)
    assert not jobsfile.kept_for_cats_eye("cats_eye_db_password_wh", any_case=False)
    assert not jobsfile.kept_for_cats_eye("CATS_EYE_DB_PASSWORDS", any_case=True)
    assert not jobsfile.kept_for_cats_eye("MY_CATS_EYE_DB_PASSWORD_WH", any_case=True)
