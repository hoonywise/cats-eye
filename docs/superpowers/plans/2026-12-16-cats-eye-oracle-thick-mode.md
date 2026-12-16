# cats-eye: Oracle thick mode for a connection — implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An Oracle connection can use python-oracledb's thick mode (the Oracle Client libraries), with an optional client folder. Databases that require Oracle's native network encryption can then be reached.

**Architecture:**
- **The connection** gains two fields, `thick` and `client_folder`, checked by `connections._check` and shown by `describe`.
- **The SQL program** builds SQLAlchemy's `thick_mode` argument with a pure function, `sql.thick_mode_for`, and hands it to `create_engine`.
- **A client that cannot be loaded** fails inside `create_engine`. That failure becomes one plain reason.

**Tech Stack:** Python 3.12+, SQLAlchemy 2.1 (oracledb dialect `thick_mode`), pytest. No Oracle driver or client is needed by the tests.

**Spec:** `docs/superpowers/specs/2026-12-16-cats-eye-oracle-thick-mode-design.md` (it adds to `docs/superpowers/specs/2026-12-16-cats-eye-stage-4-sql-design.md`).

## Global Constraints

- **The repository is public.** Examples and tests use made-up names only: `warehouse`, `WH`, `report_user`, and the client folder `C:\Oracle\instantclient` (or a `tmp_path`).
- **Starting cats-eye:** everything starts as `python -m cats_eye`. Never add `[project.scripts]`.
- **Dependencies:** no new one. `oracledb` stays the user's own install. Only `cats_eye.sql` imports SQLAlchemy at module level.
- **The password** is never on a command line or in an error text. Every line the SQL program writes goes through `_Lines`, which masks it.
- **Thin connections** are made exactly as before.
- **Before the commit:** `ruff check .`, `ruff format --check .`, `pyright` (ruff and pyright are on PATH), `.venv/bin/python -m pytest -q`.
- **Commit messages end with:**
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`
  `Claude-Session: https://claude.ai/code/session_01FoyCrBZ2HsbPHivsSHYnG5`
- **Tests** pass on macOS and Windows.

## Review Focus

1. **A connection switched back to thin** with `connections change` and no `--thick` loses thick mode and its client folder, because `change` replaces the whole definition. (Task 1: `test_change_without_thick_makes_the_connection_thin_again`)
2. **A client folder pasted from Windows "Copy as path"**, with quotes around it, is kept without them. (Task 1: `test_a_quoted_client_folder_loses_its_quotes`)
3. **A thick connection with a TNS folder:** the folder goes to `thick_mode`'s `config_dir`, not into the connect arguments. (Task 1: `test_thick_mode_takes_the_tns_folder_not_the_connect_arguments`)
4. **`oracledb` missing on a thick connection:** the reason is still the missing-driver sentence with its install line, not "the Oracle Client could not be loaded". (Task 1: `test_a_missing_driver_on_a_thick_connection_is_still_said_as_a_missing_driver`)
5. **A connection stored before this change**, with no `thick` key, reads back thin. (Task 1: `test_a_connection_kept_before_thick_mode_reads_back_thin`)

---

### Task 1: Thick mode on an Oracle connection

**Files:**
- Modify: `src/cats_eye/connections.py`, `src/cats_eye/sql.py`, `src/cats_eye/cli.py`
- Test: `tests/test_connections.py`, `tests/test_sql.py`, `tests/test_cli_connections.py`

**Interfaces:**
- **`connections.Connection`** gains, after `url` and in this order, `thick: bool | None = None` and `client_folder: str | None = None`.
  - `thick` is `True` or `None`. `_clean` turns `False` into `None`, so `to_spec` keeps it only when it is on.
  - `client_folder` is cleaned like `tns_folder`: spaces stripped, then `clean_path`.
- **`connections._USES["oracle"]`** adds `"thick"` and `"client_folder"`, and `_CHECKED` adds both.
  - The "not used by" refusal names them `thick mode` and `client folder`. Every other field keeps its current wording: `field.replace('_', ' ')`.
  - So a PostgreSQL connection with `thick=True` gives `thick mode is not used by a PostgreSQL connection`.
- **New refusals** in `_check`'s Oracle branch, after the TNS-folder checks, with exact words:
  - `client_folder` without `thick`: `a client folder goes with thick mode`;
  - `client_folder` not `is_full`: `the client folder must be given as a full path`.
- **`connections.describe`:** a thick connection adds `, thick mode` after the where-part, or `, thick mode (client <client_folder>)` when there is a client folder, before `, as <user>`. Examples:
  - `Oracle, TNS name WH, thick mode (client C:\Oracle\instantclient), as report_user`;
  - `Oracle, db.example.com:1521/WH, thick mode, as report_user`.
- **`sql.thick_mode_for(c: Connection) -> dict[str, str] | None`:** `None` for a connection that is not a thick Oracle one. Otherwise a dict holding `"lib_dir": c.client_folder` and `"config_dir": c.tns_folder`, each only when set, so it can be `{}`.
- **`sql.url_for`:** for a thick connection, the connect arguments no longer carry `config_dir`, because it moves to `thick_mode`. Thin connections are unchanged.
- **`sql.engine_for`:**
  - For a thick connection it calls `sqlalchemy.create_engine(url, connect_args=args, poolclass=NullPool, thick_mode=<thick_mode_for(c)>)`. An empty dict is passed as `True`, because SQLAlchemy calls `init_oracle_client()` for a truthy value or a dict.
  - An `ImportError` (including `ModuleNotFoundError`) from that call is re-raised unchanged.
  - An exception raised by the driver itself (its class's `__module__` starts with `oracledb`) raises `ClientNotLoaded(f"the Oracle Client could not be loaded ({where}): {error}")`, where `where` is `from <client_folder>`, or with no client folder `from PATH` on Windows and `from the system's library search path` elsewhere. It is raised `from` the original error.
  - Any other exception is re-raised unchanged.
- **`sql.ClientNotLoaded(Exception)`:** `_why` returns its text as it is. `_Lines` already makes it one line and masks the password.
- **CLI:** `connections add` and `connections change` take `--thick` (`action="store_true"`; the parser passes `True`, or `None` when it is absent) and `--client-folder` (help: `the Oracle Client folder, for thick mode`). `_connection_from` passes both.

- [ ] **Step 1: Write the failing tests**
  - In `tests/test_connections.py`:
    - `test_a_thick_connection_is_kept_and_described`:
      - Adding `Connection("warehouse", "oracle", user="report_user", tns="WH", thick=True, client_folder=<full path>)` keeps the spec `{"kind": "oracle", "user": "report_user", "tns": "WH", "thick": True, "client_folder": <path>}`.
      - `describe` gives `Oracle, TNS name WH, thick mode (client <path>), as report_user`.
      - Without the client folder it gives `Oracle, TNS name WH, thick mode, as report_user`.
    - Extend `test_each_refusal_is_said_and_changes_nothing` with these rows:
      - PostgreSQL with `thick=True` → `thick mode is not used by a PostgreSQL connection`;
      - SQLite with a `client_folder` → `client folder is not used by a SQLite connection`;
      - Oracle with a `client_folder` and no `thick` → `a client folder goes with thick mode`;
      - Oracle with `thick=True` and `client_folder="instantclient"` → `the client folder must be given as a full path`.
    - `test_a_quoted_client_folder_loses_its_quotes`: `client_folder=f'"{path}"'` keeps `str(path)`.
    - `test_change_without_thick_makes_the_connection_thin_again`: add the thick connection, then `change` it with `Connection("warehouse", "oracle", user="report_user", tns="WH")`. The stored spec has no `thick` and no `client_folder`.
    - `test_a_connection_kept_before_thick_mode_reads_back_thin`: `from_spec("warehouse", {"kind": "oracle", "tns": "WH"})` gives `thick is None` and `client_folder is None`.
  - In `tests/test_sql.py`:
    - `test_thick_mode_is_none_for_a_thin_connection`: `sql.thick_mode_for` gives `None` for an Oracle TNS connection without `thick`, and for a PostgreSQL connection.
    - `test_thick_mode_takes_the_client_folder`: `thick=True`, `client_folder="C:\\Oracle\\instantclient"` gives `{"lib_dir": "C:\\Oracle\\instantclient"}`. With no client folder it gives `{}`.
    - `test_thick_mode_takes_the_tns_folder_not_the_connect_arguments`: with `thick=True` and `tns_folder=<path>`, `thick_mode_for` gives `{"config_dir": <path>}`, and `url_for` gives connect arguments `{}`. The same connection thin keeps `{"config_dir": <path>}` in the connect arguments, as before.
    - `test_a_client_that_cannot_be_loaded_is_said_in_one_line`:
      - Monkeypatch `sqlalchemy.create_engine` as `sql` uses it, so it raises `Exception("DPI-1047: Cannot locate a 64-bit Oracle Client library: \"The specified module could not be found\".\nSee https://example.invalid/help")` whenever `thick_mode` is passed.
      - `sql.test` on a thick connection with a client folder exits 1. Its line is `cats-eye: the Oracle Client could not be loaded (from <folder>): DPI-1047: Cannot locate a 64-bit Oracle Client library: "The specified module could not be found". See https://example.invalid/help.`
      - Without a client folder the line says `(from PATH)`.
      - Store the connection with `store.put_connection` in the file's usual set-up.
    - `test_a_missing_driver_on_a_thick_connection_is_still_said_as_a_missing_driver`: `monkeypatch.setitem(sys.modules, "oracledb", None)`. `sql.test` on a thick connection gives the existing missing-driver line for `oracledb`.
  - In `tests/test_cli_connections.py`: `test_add_a_thick_connection_on_the_command_line`.
    - `connections add warehouse --kind oracle --tns WH --user report_user --thick --client-folder <full path>` gives `warehouse is added.`
    - `connections list` shows `warehouse: Oracle, TNS name WH, thick mode (client <path>), as report_user`.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest -q tests/test_connections.py tests/test_sql.py tests/test_cli_connections.py`
Expected: FAIL. `Connection` takes no `thick`, and `sql` has no `thick_mode_for`.

- [ ] **Step 3: Implement** as in Interfaces.

- [ ] **Step 4: Run them and see them pass**, the same command. Expected: PASS.

- [ ] **Step 5: Gate and commit**

Run the four checks of Global Constraints. Expected: all clean.
```bash
git add src/cats_eye/connections.py src/cats_eye/sql.py src/cats_eye/cli.py tests/test_connections.py tests/test_sql.py tests/test_cli_connections.py
git commit -m "feat: an Oracle connection can use thick mode, with an optional client folder"
```

## After the task

1. Windows run on hoonypc (Python 3.13 and 3.12).
2. Open the pull request, then run `/crosscheck:review`.
3. On workpc, after the owner merges: update as one step (pull, the install line, `restart all`). Then `connections change` both existing connections to thick with `--client-folder C:\Oracle\instantclient`, and run `connections test` and `doctor`.
