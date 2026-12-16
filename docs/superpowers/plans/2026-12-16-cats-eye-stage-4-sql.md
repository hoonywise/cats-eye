# cats-eye stage 4, SQL: implementation plan (pull request A, the engine)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:**
- A job can be a SQL export, which saves a pasted query's rows as a CSV file with the run's date in its name.
- A job can wait for a query.
- Connections are set up and tested on the command line, and `doctor` reports each one.

The page (pull request B) gets its own plan once A is merged.

**Architecture:**
- **Connection definitions** live in a new table, as JSON. A connection's password is the name of a stored secret, never a value. They are in `connections.py`.
- **The SQL program** (`sql.py`, started as `python -m cats_eye --home <home> sql export|check|test ...`) is the only code that imports SQLAlchemy. It reads its run and connection from the database, and its password from its environment.
- **The runner and the scheduler** start it through `proc.Child`, as they start a command: from a list of arguments, with no shell. Before that, they look up the connection's password the stage 3 way.
- **`sql_files.py`** holds the file name rules, the CSV value rules and the partial-then-replace write. It is pure Python, with no database.

**Tech Stack:** Python 3.12+, SQLAlchemy 2.1+ (Core only), SQLite through the standard library for every test, keyring, pytest.

**Spec:** `docs/superpowers/specs/2026-12-16-cats-eye-stage-4-sql-design.md`

## Global Constraints

- **The repository is public.** Examples and tests use made-up names only:
  - connections and secrets: `warehouse`, `warehouse-password`, `report_user`, `WH`, `db.example.com`;
  - jobs and files: `Orders export`, `orders_{date}.csv`, `C:\exports`, `load_log`.
- **Starting cats-eye:** everything starts as `python -m cats_eye`. Never add `[project.scripts]`.
- **Dependencies:**
  - `sqlalchemy>=2.1` is the only new runtime dependency.
  - Only `cats_eye.sql` imports it at module level. `connections.problems` may import it inside the function, for an Other URL.
  - A database driver is never a dependency or an extra.
- **The password** reaches the SQL program only in its environment, as `CATS_EYE_DB_PASSWORD_<NAME>` (`connections.password_env`). It is never:
  - on a command line;
  - in the database, a jobs file, a log line or an email;
  - in an answer to the page or an error text.

  Every line the SQL program writes has the password's text replaced with `***`.
- **Rows** go only into the export file. Never into run output, `check.log`, a log line or an email. A check's line names the kind of answer, never the value.
- **cats-eye never commits.** Every connection is rolled back and closed.
- **Where the code goes:** schedule rules stay in `rules.py`. The SQL code is not a rule. It goes in `connections.py`, `sql_files.py`, `sql.py` and `sql_launch.py`.
- **Tests:**
  - They use SQLite only, so they run on macOS and Windows with no server.
  - They never touch a real password store. Use the `fake_keyring` fixture, file-only stored secrets, or `tests/cli_helpers.KEYRING_OFF` in a child's environment.
  - They pass on macOS and Windows.
- **Before each commit:** `ruff check .`, `ruff format --check .`, `pyright`, `.venv/bin/python -m pytest -q`.
- **Commit messages end with:**
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` and
  `Claude-Session: https://claude.ai/code/session_01FoyCrB1K4E521w7ea8ywDp`
- **Branch:** `stage-4-sql`, which already holds the design commit. Pull request A is Tasks 1 to 6.
- **Installing A on workpc:** A is not installed on workpc on its own until the owner decides. Its page cannot yet save a SQL job; a SQL job saved from the form is refused, not changed.

## Review Focus

1. **A query pasted from a SQL editor** with a trailing `;` and blank lines around it. It runs. (Task 4: `test_a_trailing_semicolon_and_blank_lines_are_dropped`)
2. **A query whose text holds `:name`, `%` or a time like `'12:30'`.** It reaches the driver exactly as written, with no parameter binding. (Task 4: `test_a_query_is_sent_as_written`)
3. **The CSV is open in Excel when the next run replaces it.** The run fails with the sentence and the earlier file is untouched. (Task 1: `test_a_file_held_open_is_said_and_kept`, plus a Windows-only real-handle case)
4. **A database error that quotes the password's text**, such as a table named like it. The line says `***`. (Task 4: `test_the_password_never_reaches_a_line`)
5. **A mistyped SQLite path.** It fails, and no empty database file is made. (Task 4: `test_a_missing_sqlite_file_is_not_made`)

---

### Task 1: The export file: its name, its values, and writing it

**Files:**
- Create: `src/cats_eye/sql_files.py`
- Test: `tests/test_sql_files.py`

**Interfaces:**
- Produces: `PARTIAL = ".cats-eye-partial"` and `partial_path(path: Path) -> Path`, which gives `path.with_name(path.name + PARTIAL)`.
- Produces: `file_name_problem(pattern: str) -> str | None`. It gives None when the pattern is fine, else the first sentence that applies:

| When | Sentence |
|---|---|
| blank | `the file name cannot be empty` |
| a `{` or `}` that is not part of `{date}` or `{date:FORMAT}` | `the file name may hold only {date} or {date:FORMAT}` |
| a `%` code not in `aAbBdHIjmMpSUWyYGVuw%` | `the date code %{c} is not one cats-eye knows; use codes such as %Y, %m and %d` |
| rendered for 2026-12-16 07:05:09, it holds one of `\ / : * ? " < > \|` or a character below 32 | `the file name cannot hold \ / : * ? " < > \| or a control character` |
| rendered, it ends in a space or a dot | `the file name cannot end with a space or a dot` |

- Produces: `file_name(pattern: str, due: datetime) -> str`. `due` is the run's due moment in local time (aware). `{date}` becomes `due.strftime("%Y-%m-%d")`, and `{date:F}` becomes `due.strftime(F)`.
- Produces: `csv_text(value: object) -> str`, following the spec 5.5 value table.
  - A value with a `read()` method (a LOB) is read, then formatted again.
  - `bool` is tested before `int`.
  - A `Decimal` uses `format(value, "f")`, and a `float` uses `repr`.
  - A date-time uses `value.isoformat(sep=" ")`, with `timespec="seconds"` when its microsecond is 0.
  - `bytes`, `bytearray` and `memoryview` become `.hex()`. Anything else becomes `str(value)`.
- Produces: `class WriteFailed(Exception)`, whose text is the reason.
- Produces: `write(path: Path, columns: Sequence[str], batches: Iterable[Sequence[Sequence[object]]]) -> int`. It returns the number of rows written.
  - It opens `partial_path(path)` with `encoding="utf-8-sig", newline=""` and uses `csv.writer` (the excel dialect).
  - It writes the header and then each batch, then calls `os.replace(partial, path)`.
  - Failures:
    - A missing folder raises `WriteFailed(f"the folder does not exist: {path.parent}")` before anything is made.
    - `PermissionError` from the replace raises `WriteFailed(f"{path} is open in another program, so it was not replaced")`.
    - Any other `OSError` raises `WriteFailed(f"{path} could not be written ({type(error).__name__})")`.
    - Any failure, including an exception raised by `batches`, removes the partial file (ignoring an `OSError`) and re-raises.

- [ ] **Step 1: Write the failing tests**
  - `test_the_name_holds_the_runs_day`:
    - `file_name("orders_{date}.csv", due)` is `"orders_2026-12-16.csv"`, for `due` = 2026-12-16 23:30 in `America/Los_Angeles`.
    - `file_name("orders_{date:%Y%m%d_%H%M}.csv", due)` is `"orders_20261216_2330.csv"`.
  - `test_a_bad_name_is_refused_in_words`, parametrized with one pattern for each row of the table: `""`, `"orders_{day}.csv"`, `"orders_{date.csv"`, `"orders_{date:%Q}.csv"`, `"a/b.csv"`, `"orders_{date:%H:%M}.csv"` and `"orders."`. Each gives the row's exact sentence. A good pattern gives None.
  - `test_values_are_written_plainly`, parametrized over these pairs:

| Value | Text |
|---|---|
| `None` | `""` |
| `True` | `"true"` |
| `7` | `"7"` |
| `Decimal("1E+3")` | `"1000"` |
| `Decimal("0.10")` | `"0.10"` |
| `0.1` | `"0.1"` |
| `date(2026, 12, 16)` | `"2026-12-16"` |
| `datetime(2026, 12, 16, 7)` | `"2026-12-16 07:00:00"` |
| the same plus 250000 microseconds | `"2026-12-16 07:00:00.250000"` |
| the same at UTC-8 | `"2026-12-16 07:00:00-08:00"` |
| `b"\x01\xff"` | `"01ff"` |
| an object whose `read()` gives `"long text"` | `"long text"` |

  - `test_the_file_has_a_bom_crlf_a_header_and_quotes_only_where_needed`:
    - Call `write(p, ["id", "note"], [[(1, "plain"), (2, 'say "hi", then\nleave')]])`. It returns 2.
    - The file's bytes are `b'\xef\xbb\xbfid,note\r\n1,plain\r\n2,"say ""hi"", then\nleave"\r\n'`.
  - `test_no_rows_gives_only_the_header`: it returns 0, and the bytes are `b"\xef\xbb\xbfid,note\r\n"`.
  - `test_a_failure_midway_keeps_the_earlier_file_and_leaves_no_partial`:
    - `p` holds `b"old"`, and the batches are a generator that yields one batch and then raises `RuntimeError`.
    - `RuntimeError` propagates, `p` still holds `b"old"`, and `partial_path(p)` does not exist.
  - `test_a_missing_folder_is_said`: it raises `WriteFailed` with the sentence, and nothing is created.
  - `test_a_file_held_open_is_said_and_kept`: `os.replace` is monkeypatched to raise `PermissionError`.
    - It raises `WriteFailed`, whose text is `f"{p} is open in another program, so it was not replaced"`.
    - `p` is unchanged, and the partial file is gone.

    Add a second case, `skipif(sys.platform != "win32")`, which holds `p` open with `open(p, "rb")` instead of monkeypatching.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_sql_files.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'cats_eye.sql_files'`.

- [ ] **Step 3: Implement `sql_files.py`** as in Interfaces. Read the pattern with one regex, `\{date(?::([^{}]*))?\}`. Any `{` or `}` left over after removing its matches is the second refusal.

- [ ] **Step 4: Run them and see them pass**

Run: `.venv/bin/python -m pytest tests/test_sql_files.py -q`
Expected: PASS (the Windows-only case is skipped on macOS).

- [ ] **Step 5: Gate and commit**
```bash
git add src/cats_eye/sql_files.py tests/test_sql_files.py
git commit -m "feat: an export file's name, values and partial-then-replace write"
```

---

### Task 2: A SQL export and a query check, in the model and the jobs file

**Files:**
- Modify: `src/cats_eye/model.py`, `src/cats_eye/jobsfile.py`, `src/cats_eye/paths.py`, `src/cats_eye/stored_secrets.py` (`is_full` moves), `src/cats_eye/cli.py` (`_jobs_load` folder warning), `src/cats_eye/doctor.py` (`check_jobs`)
- Test: `tests/test_jobsfile.py`, `tests/test_cli_jobs.py`, `tests/test_doctor.py`

**Interfaces:**
- Consumes: `sql_files.file_name_problem` (Task 1).
- Produces, in `model.py`:
  - `@dataclass(frozen=True) class SqlExport: connection: str; query: str; folder: str; file: str`.
  - `Check` gains `connection: str | None = None` and `query: str | None = None` after `then`. A query check has `command == ""` and both set.
  - `Job` gains `sql: SqlExport | None = None` right after `secrets`. A SQL export has `command == ""` and `folder == ""`.
- Produces: `paths.is_full(path: str) -> bool`, moved unchanged from `stored_secrets.is_full`. `stored_secrets` imports it from there, because `jobsfile` cannot import `stored_secrets` (`store` imports `jobsfile`).
- Produces: `jobsfile.folder_of(job: Job) -> str`, which is `job.sql.folder` for an export and `job.folder` otherwise. `_jobs_load`'s folder warning and `doctor.check_jobs` use it, with their words unchanged.
- **The jobs file:**
  - `"sql"` goes into `_JOB_SETTINGS` after `"folder"`, and `_SQL_SETTINGS = ("connection", "query", "folder", "file")`.
  - `_CHECK_SETTINGS = ("command", "connection", "query", "every", "up_to", "then")`.
  - `job_to_dict` for an export writes `{"name": ..., "sql": {connection, query, folder, file}}`, then the usual settings, with no `command` and no `folder`.
  - A query check writes `{"connection", "query", "every", "up_to", "then"}`.
  - `dump` writes `sql` as a table of its own, `[jobs.<key>.sql]`, after the job's other lines.
  - In any value, text holding a line feed is written as a multi-line literal string: `'''`, a line feed, the text, then `'''`. That holds when the text has no `'''` and no control character other than tab and line feed. Otherwise it is written as `_string` writes it now.
- The reader's mistakes, exact words (each prefixed with the key, as now):

| When | Words |
|---|---|
| `sql` with `command` | `a SQL export has no command` |
| `sql` with `folder` | `a SQL export has its folder under sql` |
| `sql` with `secrets` | `a SQL export gets its password from its connection; secrets are for a command` |
| `sql` with a `waits_for` that has a `command` | `a SQL export can wait only for a query` |
| `sql` not a table | `sql must be a table like [jobs.<key>.sql]` (the real key) |
| `connection` (in `sql` or `waits_for`) missing, not text, or not a name matching `model.SECRET_NAME` | `sql needs a connection: the name of a database connection, like warehouse` (in `waits_for`: `a query in waits_for needs a connection, like warehouse`) |
| `query` missing or blank | `sql needs a query` |
| `folder` missing | `sql needs a folder` |
| `folder` not `paths.is_full` | `the folder of a SQL export must be a full path` |
| `file` missing | `sql needs a file name` |
| `file` refused | the `file_name_problem` sentence |
| `waits_for` with both `command` and `query` | `waits_for needs a command or a query, not both` |
| `waits_for` with neither | `waits_for needs a command or a query` (this replaces `waits_for needs a command`) |
| `waits_for` with a `connection` and no `query` | `waits_for has a connection but no query` |

- [ ] **Step 1: Write the failing tests**
  - In `tests/test_jobsfile.py`:
    - `test_a_sql_export_is_read_and_written_as_a_table_of_its_own`: a job with `name`, `start` and the `[jobs.orders-export.sql]` table of spec 5.7.
      - It reads to `Job.sql == SqlExport("warehouse", "select region, count(*) as orders\nfrom orders\ngroup by region\n", folder, "orders_{date}.csv")`, with `Job.command == ""` and `Job.folder == ""`. Use a `tmp_path` folder so `is_full` holds on both systems.
      - `dump` gives exactly `[jobs.orders-export]\nname = 'Orders export'\nstart = { at = ['06:30'] }\n\n[jobs.orders-export.sql]\nconnection = 'warehouse'\nquery = '''\nselect region...\n'''\nfolder = '<folder>'\nfile = 'orders_{date}.csv'\n`. Settle the blank line between the tables once in Step 3, then fix it here.
    - `test_a_query_check_is_read_and_written_inline`: `waits_for = { connection = "warehouse", query = "select count(*) from load_log", every = "5m", up_to = "2h", then = "skip" }` round-trips through `parse` and `dump`.
    - `test_a_query_survives_saving_and_loading`, parametrized over these queries:
      - `"select 'a' as x\nfrom t\n"`;
      - one that ends in `= 'x'` with no line feed;
      - one holding `'''`;
      - one holding a backslash and a tab;
      - one with `\r\n` line ends.

      Each gives `parse(dump(file)) == file`.
    - Extend `test_a_mistake_is_named` with every row of the table.
  - In `tests/test_cli_jobs.py`: `test_loading_a_sql_export_whose_folder_is_missing_warns_and_loads` prints `Warning: the folder of Orders export does not exist: <folder>` and then `1 job loaded.`.
  - In `tests/test_doctor.py`: `test_check_jobs_looks_at_a_sql_exports_folder` gives the existing fail line with the export's folder, and no line for its empty `folder`.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_jobsfile.py tests/test_cli_jobs.py tests/test_doctor.py -q`
Expected: FAIL. `"sql" is not a setting`, and `SqlExport` cannot be imported.

- [ ] **Step 3: Implement** as in Interfaces.
  - The required-text reads of `command` and `folder` happen only when `sql` is absent.
  - The `sql` checks happen once the whole job is read, next to the env-and-secrets check.
  - `rules.entry_of`, the stored `spec` and `jobs save` go through `job_to_dict` and `job_from_dict`, so nothing else changes for them.

- [ ] **Step 4: Run them and see them pass**

Run: `.venv/bin/python -m pytest tests/test_jobsfile.py tests/test_cli_jobs.py tests/test_doctor.py tests/test_rules_jobs.py tests/test_stored_secrets.py -q`
Expected: PASS.

- [ ] **Step 5: Gate and commit**
```bash
git add src/cats_eye/model.py src/cats_eye/jobsfile.py src/cats_eye/paths.py src/cats_eye/stored_secrets.py src/cats_eye/cli.py src/cats_eye/doctor.py tests/test_jobsfile.py tests/test_cli_jobs.py tests/test_doctor.py
git commit -m "feat: a job can be a SQL export or wait for a query, in the jobs file"
```

---

### Task 3: Database connections, and changing them

**Files:**
- Modify: `pyproject.toml` (`"sqlalchemy>=2.1"` in `dependencies`), `CLAUDE.md`, `src/cats_eye/db.py` (schema step 5), `src/cats_eye/store.py`, `src/cats_eye/stored_secrets.py` (`_refuse_if_used`), `src/cats_eye/cli.py` (`_jobs_load` warning)
- Create: `src/cats_eye/connections.py`
- Test: `tests/test_connections.py`, `tests/test_db.py`, `tests/test_stored_secrets.py`, `tests/test_cli_jobs.py`

**Interfaces:**
- Consumes: `Job.sql`, `Check.connection` (Task 2); `paths.is_full`; `stored_secrets.clean_path`; `store.stored_secrets`.
- Produces, `CLAUDE.md`: after the pure-Python line, add `- A database driver (such as oracledb) is the user's own install into cats-eye's environment, never a dependency or an extra. SQLAlchemy is a dependency and pure Python; only cats_eye.sql imports it.`
- Produces, `db.py`: one more `_STEPS` entry, so `SCHEMA_VERSION == 5`: `CREATE TABLE connections (name TEXT PRIMARY KEY, spec TEXT NOT NULL);`. It carries a comment saying the spec is the definition as JSON, and a password is never in it, only a stored secret's name.
- Produces, `connections.py` (no module-level SQLAlchemy import):
  - `KINDS = ("oracle", "postgresql", "mysql", "sqlite", "other")`.
  - `KIND_WORDS = {"oracle": "Oracle", "postgresql": "PostgreSQL", "mysql": "MySQL", "sqlite": "SQLite", "other": "Other"}`.
  - `DRIVERS = {"oracle": "oracledb", "postgresql": "psycopg", "mysql": "pymysql"}`.
  - `PORTS = {"oracle": 1521, "postgresql": 5432, "mysql": 3306}`.
  - `@dataclass(frozen=True) class Connection: name: str; kind: str; user: str | None = None; password: str | None = None; server: str | None = None; port: int | None = None; database: str | None = None; tns: str | None = None; tns_folder: str | None = None; url: str | None = None`.
    - `password` is a stored secret's name.
    - `database` is Oracle's service name, PostgreSQL's and MySQL's database, or SQLite's file path.
  - `to_spec(c: Connection) -> dict[str, Any]`, which leaves out `name` and the None fields. `from_spec(name: str, spec: Mapping[str, Any]) -> Connection`.
  - `@dataclass(frozen=True) class Act: kind: str; connection: Connection`. `kind` is `"add"`, `"change"` (which replaces the whole definition) or `"remove"` (which uses only the name).
  - `class Refused(Exception)`.
  - `preview(conn: sqlite3.Connection, act: Act) -> list[str]` and `change(conn: sqlite3.Connection, act: Act) -> list[str]`, as `stored_secrets` has. `change` plans and writes in one `db.transaction`.
  - `describe(c: Connection) -> str`:
    - Oracle by TNS name: `Oracle, TNS name WH`, plus ` in <folder>` when there is a TNS folder.
    - By server: `Oracle, db.example.com:1521/WH`, with the default port shown when it is None. PostgreSQL and MySQL take the same form.
    - SQLite: `SQLite, <path>`. Other: `Other, <url>`.
    - Then `, as <user>` when there is a user.
  - `password_env(name: str) -> str`, which gives `"CATS_EYE_DB_PASSWORD_" + name.upper().replace("-", "_")`.
  - `used_by(conn: sqlite3.Connection, name: str) -> list[tuple[str, str]]`: `(job name, "export" | "check")`, sorted by job name, export before check.
- Produces, `store.py`:
  - `connections(conn) -> dict[str, Connection]`, ordered by name;
  - `put_connection(conn, c: Connection) -> None`, an upsert;
  - `delete_connection(conn, name: str) -> None`.
- **Cleaning what was typed:**
  - Every text field loses the spaces around it. An empty field becomes None.
  - `database` (for SQLite) and `tns_folder` then go through `stored_secrets.clean_path`.
- **Refusals,** the first that applies, exact words:

| When | Reason |
|---|---|
| a bad name | `a database connection's name uses lowercase letters, digits and single hyphens, like warehouse` |
| an unknown kind | `the kind must be one of oracle, postgresql, mysql, sqlite, other` |
| a field the kind does not use (`url` except for Other; `tns` and `tns_folder` except for Oracle; `server`, `port` and `database` for Other; `user` for SQLite and Other; `password` for SQLite) | `{field} is not used by a {KindWord} connection` (field names as in `Connection`, `_` written as a space) |
| Oracle with both or neither of `tns` and `server` | `an Oracle connection needs a TNS name, or a server and a service name, not both` |
| Oracle by server, without `database` | `an Oracle connection by server needs a service name` |
| `tns_folder` without `tns` | `a TNS folder goes with a TNS name` |
| `tns_folder` not full | `the TNS folder must be given as a full path` |
| PostgreSQL or MySQL without a server or database | `a {KindWord} connection needs a server and a database` |
| SQLite without a full path | `a SQLite connection needs the full path of its file` |
| Other without `url` | `an Other connection needs a SQLAlchemy URL` |
| `sqlalchemy.engine.make_url` refuses it | `the URL cannot be read as a SQLAlchemy URL` |
| the URL holds a password | `keep the password as a stored secret, not in the URL` |
| a port outside 1 to 65535 | `the port must be a whole number from 1 to 65535` |
| `password` not matching `model.SECRET_NAME` | `the password must name a stored secret, like warehouse-password` |
| `password` names a secret that is not set up | `there is no stored secret "{name}" here` |
| `add` of a name that exists | `there is already a database connection "{name}"` |
| `change` or `remove` of a name that does not | `there is no database connection "{name}"` |
| `remove` while jobs use it | `"{name}" is used by {names}; change that job first` (or `change those jobs first`), job names joined with ", " in name order |

- Preview and done lines:

| Act | Preview | Done |
|---|---|---|
| add | `warehouse will be added: {describe}.` | `warehouse is added.` |
| change | `warehouse will become: {describe}.` | `warehouse is changed.` |
| remove | `warehouse will be removed.` | `warehouse is removed.` |

- Produces, `stored_secrets._refuse_if_used`:
  - After the job check, it refuses while connections name the secret: `"{name}" is the password of {names}; change that connection first` (or `change those connections first`), connection names joined with ", ".
  - `stored_secrets` reads them with `store.connections`.
- Produces, `jobs load`: for each export's connection and each check's connection that `store.connections` lacks, it prints `Warning: {job.name} uses the database connection "{name}", which is not set up here.`. Each line comes once, in job order with the export first, next to the secrets warning.

- [ ] **Step 1: Install SQLAlchemy and write the failing tests**
  - Run `.venv/bin/python -m pip install -e ".[dev]"` once `pyproject.toml` names it. Expected: `sqlalchemy` 2.1 or newer installed.
  - In `tests/test_connections.py` (fixture `home`; set up stored secrets with `store.put_stored_secret(conn, Secret("warehouse-password", False, file, "PW"))` so no password store is touched):
    - `test_a_connection_is_added_with_only_a_secrets_name`:
      - Adding `Connection("warehouse", "oracle", user="report_user", password="warehouse-password", tns="WH")` gives `["warehouse is added."]`.
      - `store.connections(conn)["warehouse"]` equals it.
      - The table's `spec` is `{"kind": "oracle", "user": "report_user", "password": "warehouse-password", "tns": "WH"}`.
    - `test_preview_says_what_would_happen_and_writes_nothing`: the preview of that add gives `["warehouse will be added: Oracle, TNS name WH, as report_user."]`, and the table stays empty.
    - `test_each_refusal_is_said_and_changes_nothing`: parametrized over every row of the refusal table. Each raises `Refused` with the exact words, and leaves the table as it was.
    - `test_typed_text_is_cleaned`:
      - `tns="  WH \n"` is kept as `"WH"`.
      - A SQLite path given as `'"<full path>"'` is kept without its quotes.
      - `user="  "` is kept as None.
    - `test_describe_says_kind_where_and_who`: parametrized, one exact string for each form in Interfaces.
    - `test_password_env_names_the_connection`: `password_env("sales-db") == "CATS_EYE_DB_PASSWORD_SALES_DB"`.
    - `test_used_by_names_the_jobs_and_how`: one job exports through `warehouse` and another waits for a query on it. `used_by` gives `[("Orders export", "export"), ("Report refresh", "check")]`.
  - In `tests/test_stored_secrets.py`: `test_a_secret_a_connection_names_cannot_be_removed`, with the exact words.
  - In `tests/test_db.py`:
    - Move every hard-coded version 4 to 5.
    - Rename the newer-database refusal test to version 6.
    - Add `test_a_version_4_database_gains_the_connections_table`, after the pattern of the version 3 test.
  - In `tests/test_cli_jobs.py`: `test_loading_a_job_whose_connection_is_not_set_up_warns_and_loads`.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_connections.py tests/test_db.py tests/test_stored_secrets.py tests/test_cli_jobs.py -q`
Expected: FAIL. `connections` is not found, and the version is 4.

- [ ] **Step 3: Implement** as in Interfaces.

- [ ] **Step 4: Run them and see them pass**, the same command. Expected: PASS.

- [ ] **Step 5: Gate and commit**
```bash
git add pyproject.toml CLAUDE.md src/cats_eye/db.py src/cats_eye/store.py src/cats_eye/connections.py src/cats_eye/stored_secrets.py src/cats_eye/cli.py tests/test_connections.py tests/test_db.py tests/test_stored_secrets.py tests/test_cli_jobs.py
git commit -m "feat: database connections, whose password is a stored secret's name"
```

---

### Task 4: The SQL program

**Files:**
- Create: `src/cats_eye/sql.py`
- Modify: `src/cats_eye/cli.py` (a `sql` command whose function imports `cats_eye.sql` inside it)
- Test: `tests/test_sql.py`

**Interfaces:**
- Consumes: `connections.Connection`, `describe`, `password_env`, `DRIVERS`, `PORTS`, `store.connections` (Task 3); `Job.sql`, `Check.query` (Task 2); `sql_files.write`, `file_name`, `WriteFailed` (Task 1); `clock.local_zone`.
- Produces, `sql.py` (the only module that imports SQLAlchemy at module level):
  - `BATCH = 1000`.
  - `clean_query(text: str) -> str`: strip the text, remove one trailing `;`, and strip it again.
  - `passes(value: object) -> str | None`: None when the value passes. Otherwise the reason word:
    - `"is NULL"` for None;
    - `"is empty"` for text that is blank once stripped;
    - `"is false"` for False;
    - `"is zero"` for a number equal to 0.

    A value with `read()` is read first.
  - `engine_for(c: Connection, password: str | None) -> sqlalchemy.Engine`, made with `poolclass=NullPool`:
    - **Oracle by TNS name:** `URL.create("oracle+oracledb", username=c.user, password=password, host=c.tns)`, with `connect_args={"config_dir": c.tns_folder}` when there is a TNS folder.
    - **Oracle by server:** `URL.create("oracle+oracledb", ..., host=c.server, port=c.port or 1521, query={"service_name": c.database})`.
    - **PostgreSQL and MySQL:** `postgresql+psycopg` and `mysql+pymysql`, with `database=c.database`.
    - **SQLite:** `create_engine("sqlite://", creator=...)`, where the creator returns `sqlite3.connect(Path(c.database).as_uri() + "?mode=ro", uri=True)`.
    - **Other:** `make_url(c.url)`, with `.set(password=password)` when there is a password.
  - `export(home: Path, run_id: int, out: TextIO, environ: Mapping[str, str]) -> int`, `check(home: Path, run_id: int, out: TextIO, environ: Mapping[str, str]) -> int` and `test(home: Path, name: str, out: TextIO, environ: Mapping[str, str]) -> int`. Each gives 0 (done, yes or connected) or 1.
  - `main(home: Path, what: str, target: str) -> int`. The `sql` command calls it with `sys.stdout` and `os.environ`.
- **Running:**
  - `with engine.connect() as connection:`, then `connection.execution_options(stream_results=True).exec_driver_sql(clean_query(query))`.
  - An export writes through `sql_files.write(path, list(result.keys()), iter(lambda: result.fetchmany(BATCH), []))`. A check uses `result.first()`.
  - `connection.rollback()` always runs, then `engine.dispose()`.
  - The export's path is `Path(job.sql.folder) / sql_files.file_name(job.sql.file, run.due_at.astimezone(clock.local_zone()))`.
- **Lines,** written to `out`, each with the password's text replaced by `***`:
  - export: `cats-eye: connecting to "warehouse" (Oracle, TNS name WH, as report_user).` then `cats-eye: wrote 2 rows and 6 columns to <path> in 0.4 s.` The seconds use `.1f`, and the count reads `1 row` or `N rows`, with thousands separators.
  - export of a statement that gives no rows: `cats-eye: the statement gives no rows to save; a SQL export needs a query.`
  - check: `cats-eye: asked "warehouse": yes.`, or `cats-eye: asked "warehouse": not yet, no rows.`, or `cats-eye: asked "warehouse": not yet, the first value {passes-word}.`, or `cats-eye: asked "warehouse": not yet: {reason}.`
  - test: `cats-eye: connected to "warehouse" as report_user in 0.3 s.` (without ` as …` when there is no user), or `cats-eye: {reason}.`
  - `{reason}`, by what failed:

| What failed | Reason |
|---|---|
| no such connection | `there is no database connection "{name}" here` |
| the driver's module is missing (`ModuleNotFoundError` from `create_engine` or `connect`) | `the driver {module} is not installed in cats-eye's Python; install it with: "{sys.executable}" -m pip install {module}` |
| `sqlalchemy.exc.NoSuchModuleError` | `SQLAlchemy does not know the kind of database in the URL ({drivername})` |
| `sqlalchemy.exc.DBAPIError` | `the database said: {error.orig}` |
| `sql_files.WriteFailed` | its text |
| anything else | `it failed: {type(error).__name__}: {error}` |

  - A run that is not an export, or a run whose job does not wait for a query, gives `cats-eye: run {id} is not a SQL export.` or `cats-eye: run {id} has no query to ask.` and exit code 1.

- [ ] **Step 1: Write the failing tests** in `tests/test_sql.py`.
  - **Helpers:**
    - `orders_db(tmp_path) -> Path`: a SQLite file with `orders(region TEXT, amount NUMERIC)` holding two rows, and `load_log(done INTEGER)` holding one row with `done = 1`.
    - A helper that stores a `sqlite` connection named `warehouse`, loads a job and makes a run due at 2026-12-16 12:00 UTC. Make the run as `tests/test_runner.py` and `tests/cli_helpers.py` do. The date is then `2026-12-16` in any zone from UTC-11 to UTC+11.
  - **Tests:**
    - `test_an_export_writes_the_rows_and_says_how_many`: exit 0. The file `orders_2026-12-16.csv` has the BOM, the header `region,amount` and the two rows. `out` holds the connecting line and `wrote 2 rows and 2 columns to`.
    - `test_a_trailing_semicolon_and_blank_lines_are_dropped`: the query `"\n  select region from orders;  \n\n"` gives exit 0.
    - `test_a_query_is_sent_as_written`: `select '12:30' as t, 'a :b' as u, '50%' as p` writes `12:30,a :b,50%`.
    - `test_a_statement_without_rows_fails`: `create temp table t (x)` gives exit 1, the no-rows line, and no file.
    - `test_the_database_is_only_read`:
      - `update orders set amount = 0` gives exit 1, with a line starting `cats-eye: the database said: attempt to write a readonly database`.
      - The orders are unchanged.
    - `test_a_missing_sqlite_file_is_not_made`: a connection to `tmp_path / "nope.db"` gives exit 1, and `nope.db` does not exist.
    - `test_the_password_never_reaches_a_line`:
      - Set up an Other connection whose `url` is `sqlite:///<orders_db>` and whose password secret is set. The `environ` gives `password_env("warehouse")` as `tok-123`.
      - The query is `select * from "tok-123"`.
      - Exit 1. `out` holds `no such table: ***` and not `tok-123`.
    - `test_a_missing_driver_is_said_with_the_install_line`:
      - `monkeypatch.setitem(sys.modules, "oracledb", None)`, with an Oracle TNS connection.
      - The line is `cats-eye: the driver oracledb is not installed in cats-eye's Python; install it with: "{sys.executable}" -m pip install oracledb.`
    - `test_a_check_passes_only_on_a_real_value`, parametrized as (query, code, line end):
      - `select done from load_log` → 0, `yes.`
      - `select 0` → 1, `not yet, the first value is zero.`
      - `select 0.0` → 1, the same.
      - `select null` → 1, `not yet, the first value is NULL.`
      - `select '  '` → 1, `not yet, the first value is empty.`
      - `select 1 where 0` → 1, `not yet, no rows.`
      - `select 'x'` → 0, `yes.`
    - `test_a_check_never_says_its_value`: `select 'value-42'` gives `yes.`, and `value-42` is not in `out`.
    - `test_a_failing_check_is_not_yet_with_the_reason`: `select * from nowhere` gives 1 and `not yet: the database said: no such table: nowhere.`
    - `test_test_connects_and_says_so`: exit 0, with the connected line.
    - `test_an_unknown_connection_is_said`.
    - `test_the_program_runs_from_the_command_line`: `subprocess.run([sys.executable, "-m", "cats_eye", "--home", str(home), "sql", "check", str(run_id)])`. It gives 0, with the `yes.` line on stdout.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_sql.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'cats_eye.sql'`.

- [ ] **Step 3: Implement** `sql.py` and the `sql` command as in Interfaces.
  - Add the command's parser to `cli.py` as `sql` with the choices `export`, `check` and `test` and one `target`. Its help says it is used by cats-eye itself.
  - The password is `environ.get(password_env(c.name)) or None`.

- [ ] **Step 4: Run them and see them pass**, the same command. Expected: PASS.

- [ ] **Step 5: Gate and commit**
```bash
git add src/cats_eye/sql.py src/cats_eye/cli.py tests/test_sql.py
git commit -m "feat: the SQL program: an export, a check's ask, a connection test"
```

---

### Task 5: Starting it from the runner and the scheduler

**Files:**
- Create: `src/cats_eye/sql_launch.py`
- Modify: `src/cats_eye/proc.py`, `src/cats_eye/runner.py`, `src/cats_eye/scheduler.py`
- Test: `tests/test_proc.py`, `tests/test_runner.py`, `tests/test_scheduler.py`, `tests/test_sql.py` (the import guard)

**Interfaces:**
- Consumes: `connections.Connection`, `password_env`, `store.connections` (Task 3); `sql_files.partial_path`, `file_name` (Task 1); the `sql` command (Task 4).
- Produces, `proc.Child.start(command: str | Sequence[str], *, cwd, env, output)`. A sequence starts the program with no shell: `_start_in_group` passes `shell=isinstance(command, str)` on both systems. The job object and the process group work as now.
- Produces, `sql_launch.py`:
  - `args(home: Path, *what: str) -> list[str]` gives `[sys.executable, "-m", "cats_eye", "--home", str(home), "sql", *what]`.
  - `wanted(c: Connection | None) -> dict[str, str]` gives `{password_env(c.name): c.password}` when `c` and `c.password`, else `{}`.
- **The runner,** for a job with `sql`:
  - The stored-secret lookup (`look_up_while`), its record and its lines run as they do now, but on `sql_launch.wanted(store.connections(conn).get(job.sql.connection))` instead of `job.secrets`.
  - Then `_start(sql_launch.args(home, "export", str(run_id)), str(home), {**job.env, **found.values}, found.drop, output)`. `_start` takes `str | Sequence[str]`.
  - When the try ends stopped or timed out, it removes `partial_path` of that run's file, ignoring `OSError`.
- **The scheduler's `_ask_check`,** for a check with `query`:
  - The lookup (`look_up`, at most `CHECK_LOOKUP_S`) and `_say_check_secrets` run on `sql_launch.wanted(...)` of the check's connection, not `job.secrets`.
  - Then `proc.Child.start(sql_launch.args(self.home, "check", str(run_id)), cwd=str(self.home), env=..., output=output)`.
  - `_settle_check` and `CHECK_LIMIT_S` are unchanged.

- [ ] **Step 1: Write the failing tests**
  - In `tests/test_proc.py`: `test_a_program_given_as_a_list_starts_without_a_shell`. Start `Child.start([sys.executable, "-c", "import sys; print(sys.argv[1:])", "a b", "&x"], ...)`. The output is `['a b', '&x']`.
  - In `tests/test_runner.py`, using the file's own `ran`, `output_of` and `uses_of`, a SQLite `warehouse`, and an export job built with `job(...)` and `sql=SqlExport(...)`:
    - `test_a_sql_export_runs_as_a_try_and_writes_its_file`: the state is `succeeded`, the file exists, and the output holds the `wrote 2 rows` line.
    - `test_an_exports_password_comes_from_its_connections_secret`:
      - An Other connection to the SQLite file, whose password secret is file-only.
      - The first output line is `cats-eye: CATS_EYE_DB_PASSWORD_WAREHOUSE comes from the file <file>.`
      - `uses_of(home)[0].env_name == "CATS_EYE_DB_PASSWORD_WAREHOUSE"`.
    - `test_a_timed_out_export_leaves_the_earlier_file_and_no_partial`:
      - The file already holds `b"old"`. The query's rows come slowly: a recursive CTE where each row counts to 20,000 in a scalar subquery. `too_long_s=2`.
      - The state is `timed_out`, the file still holds `b"old"`, and the partial file does not exist.
  - In `tests/test_scheduler.py`, with `scheduler_with`, `ticking` and `check_log` as the secret tests use them:
    - `test_a_query_check_lets_its_job_start_when_it_says_yes`: `load_log.done = 1`. The job reaches `succeeded`, and `check.log` holds `cats-eye: asked "warehouse": yes.`
    - `test_a_query_check_that_says_no_keeps_its_job_waiting`: `done = 0`. After `check.log` holds `not yet, the first value is zero.`, the state is `waiting_check`.
  - In `tests/test_sql.py`: `test_sqlalchemy_is_imported_only_by_the_sql_program`. A child runs `import sys, cats_eye.cli, cats_eye.scheduler, cats_eye.runner, cats_eye.doctor, cats_eye.connections, cats_eye.dashboard.app; print("sqlalchemy" in sys.modules)` and prints `False`.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_proc.py tests/test_runner.py tests/test_scheduler.py tests/test_sql.py -q`
Expected: FAIL. A list is passed to the shell, and an export job runs its empty command.

- [ ] **Step 3: Implement** as in Interfaces.

- [ ] **Step 4: Run them and see them pass**, the same command. Expected: PASS on macOS. The owner runs the full suite on hoonypc before the pull request, as for stages 1 to 3.

- [ ] **Step 5: Gate and commit**
```bash
git add src/cats_eye/sql_launch.py src/cats_eye/proc.py src/cats_eye/runner.py src/cats_eye/scheduler.py tests/test_proc.py tests/test_runner.py tests/test_scheduler.py tests/test_sql.py
git commit -m "feat: the runner and the scheduler start the SQL program for an export and a query check"
```

---

### Task 6: The `connections` commands, and doctor

**Files:**
- Modify: `src/cats_eye/sql_launch.py`, `src/cats_eye/cli.py`, `src/cats_eye/doctor.py`
- Test: `tests/test_cli_connections.py`, `tests/test_doctor.py`

**Interfaces:**
- Consumes: everything above.
- Produces, `sql_launch.test(home: Path, name: str, *, within_s: float = 30.0) -> tuple[bool, str]`:
  1. It looks up the connection's password with `stored_secrets.look_up(home, wanted(...), within_s=10)`.
  2. It starts `args(home, "test", name)` with `cwd=str(home)` and output to a file in `paths.logs_dir(home)`, which it removes afterwards.
  3. It waits up to `within_s`, ending the program's tree at the limit with `(False, f"it did not answer within {within_s:g} seconds")`.
  4. Otherwise it gives `(code == 0, sentence)`. The sentence is the program's last line, without `cats-eye: ` and the final `.`.
- **The commands:**
  - `connections add <name>` and `connections change <name>` take `--kind` (required, from `KINDS`), `--tns`, `--tns-folder`, `--server`, `--port` (int), `--database`, `--url`, `--user` and `--password-secret`. `change` replaces the whole definition.
  - Both, and `connections remove <name>`, print the done lines. A refusal is `Not done: {reason}.` on stderr with exit 1, and a database error is handled as `_secrets_do` handles it.
  - `connections list` prints `There are no database connections.`, or for each connection:
    ```
    warehouse: Oracle, TNS name WH, as report_user
      password: the stored secret warehouse-password      (or: none)
      used by: Orders export (export), Report refresh (check)      (or: no job)
    ```
  - `connections test <name>` prints the sentence, with exit 0 or 1.
- **`doctor`** adds `_connections(home, conn)`, labelled `Database connections`, after the stored secrets:
  - One line for each connection: `_ok(f"Database connection {name}: {sentence}")` when the test succeeds, `_warn(...)` otherwise.
  - Then, for each name used by a job but not set up: `_warn(f"Database connection {name}: {jobs} {uses} it, but it is not set up here")`, where `uses` is `uses` for one job and `use` for several.
  - No line when there are no connections and none are used.

- [ ] **Step 1: Write the failing tests**
  - In `tests/test_cli_connections.py`, through `cli_helpers.run_cli`:
    - `test_add_list_and_remove_a_connection`: with exact outputs, including `used by: no job`.
    - `test_a_refused_add_says_why`: `--kind oracle` with neither `--tns` nor `--server` prints `Not done: an Oracle connection needs a TNS name, or a server and a service name, not both.` with exit 1.
    - `test_test_says_connected_to_a_sqlite_file`: exit 0, with a line starting `connected to "warehouse"`.
    - `test_test_says_a_missing_file`: exit 1.
  - In `tests/test_doctor.py`:
    - `test_doctor_reports_each_connection`: a good and a bad SQLite connection give one ok line and one warn line.
    - `test_doctor_warns_of_a_connection_a_job_uses_but_is_not_set_up`.
    - `test_doctor_says_nothing_of_connections_when_there_are_none`.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_cli_connections.py tests/test_doctor.py -q`
Expected: FAIL. `connections` is not a command.

- [ ] **Step 3: Implement** as in Interfaces.

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: PASS.

- [ ] **Step 5: Gate and commit**
```bash
git add src/cats_eye/sql_launch.py src/cats_eye/cli.py src/cats_eye/doctor.py tests/test_cli_connections.py tests/test_doctor.py
git commit -m "feat: connections on the command line, tested; doctor reports each one"
```

---

## After pull request A

1. Open the pull request. The owner runs the full suite on hoonypc (Windows), because GitHub Actions is off on purpose. Then `/crosscheck:review <PR#>` runs once, as CLAUDE.md says.
2. Plan pull request B, the page: the Database connections section with Test (spec 5.8), the form's choices (5.9) and the pane's lines.
3. Optionally, the owner tries A on workpc through the command line before B: `python -m pip install oracledb`, `connections add`, `connections test`. That settles spec section 7, items 1 to 3, early.
