# cats-eye stage 3, stored secrets: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A job can be given named secrets as environment values when it starts. Each comes from cats-eye's kept copy in the password store, else from a file the owner points at, else not at all. A fallback is said in the run's output, on the home page, on the job's pane, on the settings page and in `doctor`.

**Architecture:** Definitions (name, keep a copy or not, file and key) live in a new database table. Values live only in the password store under `secret:<name>`. Two new modules hold the logic: `secret_files.py` reads a key from a `.toml`, `.json` or `NAME=value` file, and `stored_secrets.py` validates and applies changes and resolves a job's values at start. The runner and the scheduler's check call `stored_secrets.give`, write one line per secret into the output, and record where each value came from. `today.header` turns that record into notices. The command line, the dashboard routes and the settings page all change definitions through `stored_secrets.change`, never through the requests table.

**Tech Stack:** Python 3.12+ (`tomllib`, `json`, `getpass` from the standard library), keyring, SQLite, Flask on Waitress, plain ES modules, pytest, Playwright for Python.

**Spec:** `docs/superpowers/specs/2026-12-13-cats-eye-stage-3-stored-secrets-design.md` (amended 2026-12-13: an inherited value is removed when no source gives one; notices name when).

## Global Constraints

- The repository is public. Examples and tests use made-up names only (`report-token`, `REPORT_TOKEN`, `C:\work\reports\.env`, Report refresh).
- Everything starts as `python -m cats_eye`. Never add `[project.scripts]`. No new runtime dependency; `tomllib`, `json` and `getpass` are in the standard library.
- A value is never written to the database, a jobs file, the requests table, a log line, an email, an answer to the page or an error text. It lives in the password store, in the memory of the process that reads it, and in the environment of the job it starts. Failures are named by their kind only (`type(error).__name__`), never by an error's own text.
- Schedule rules stay in `rules.py`. Stored secrets are not schedule rules: their code goes in `stored_secrets.py` and `secret_files.py`.
- Tests never touch a real password store. In-process tests use the `fake_keyring`, `failing_keyring` or `raising_keyring` fixtures (`tests/conftest.py`). A test that starts real runner or scheduler processes either uses file-only secrets or sets `PYTHON_KEYRING_BACKEND=keyring.backends.null.Keyring` (`tests/cli_helpers.KEYRING_OFF`) in the environment.
- Tests pass on macOS and Windows.
- Before each commit: `ruff check .`, `ruff format --check .`, `pyright`, `.venv/bin/python -m pytest -q`.
- Commit messages end with:
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` and
  `Claude-Session: https://claude.ai/code/session_01FoyCrBVd9BsA8hDFC75A3b`
- Two pull requests (spec section 7): **A, the engine** (Tasks 1 to 6, branch `stage-3-engine`), then **B, the page** (Tasks 7 to 10, branch `stage-3-page`).

## Review Focus

1. A value pasted with a trailing line break or spaces, as copying from a web page gives. It is kept without them, and a value that is empty once they are gone is refused. (Task 2: `test_a_pasted_value_loses_the_space_around_it`)
2. A path pasted with quotes around it, as Windows "Copy as path" gives. One pair of surrounding double quotes is removed. (Task 2: `test_a_quoted_path_loses_its_quotes`; Task 7: `test_the_keys_route_takes_a_quoted_path`)
3. A `.env` saved on Windows: CRLF line ends, a byte-order mark, a value that holds `=`, an `export ` in front, quotes. (Task 1: `test_an_env_file_from_windows_is_read`)
4. The password store failing when a job starts. The file is used, and the output and the record name only the kind of error, never the store's text. (Task 4: `test_a_store_that_fails_at_start_falls_back_and_says_only_its_kind`)
5. The account already has a variable of the same name, such as another tool's token. When no source gives a value, the job does not inherit it. (Task 4: `test_an_inherited_value_of_the_same_name_is_not_passed_on`)

---

## Pull request A: the engine (branch `stage-3-engine`)

### Task 1: Reading a key from a file

**Files:**
- Create: `src/cats_eye/secret_files.py`
- Test: `tests/test_secret_files.py`

**Interfaces:**
- Produces: `class FileProblem(Exception)` with `.phrase`, one of `"is not there"`, `"cannot be read"`, `"is not valid TOML"`, `"is not valid JSON"`, `f"has no key {key}"`. `str(problem)` is `f"the file {phrase}"`, so later sentences can say `the file {path} {phrase}`.
- Produces: `keys(path: str) -> list[str]`, the keys whose values are non-empty text, in file order. Nested TOML or JSON tables give dotted paths (`service.token`). It raises `FileProblem`.
- Produces: `read(path: str, key: str) -> str`, the value. A missing or empty key raises `FileProblem(f"has no key {key}")`.
- The kind goes by the path's ending, in lower case: `.toml`, `.json`, anything else read as `NAME=value` lines (spec 5.2). The file is read as UTF-8, with a byte-order mark allowed (`encoding="utf-8-sig"`). `FileNotFoundError` gives "is not there", any other `OSError` or `UnicodeDecodeError` gives "cannot be read". The error's own text is never used.

- [ ] **Step 1: Write the failing tests** in `tests/test_secret_files.py`, each writing a file under `tmp_path`:
  - `test_a_toml_file_gives_its_text_values_as_dotted_keys`: the file holds `TOKEN = "abc"`, `[service]` with `token = "def"`, and `port = 5`. `keys` gives `["TOKEN", "service.token"]`, and `read(p, "service.token") == "def"`.
  - `test_a_json_file_is_read_the_same_way`: `{"a": "1", "b": {"c": "2"}, "n": 3}` gives `["a", "b.c"]`.
  - `test_an_env_file_from_windows_is_read`: the bytes `b'\xef\xbb\xbf# note\r\nexport A="x=y"\r\n\r\nB=\'q\'\r\nC=plain value\r\nEMPTY=\r\n'` give `keys == ["A", "B", "C"]`, `read(p, "A") == "x=y"`, `read(p, "B") == "q"` and `read(p, "C") == "plain value"`.
  - `test_each_problem_is_named_without_the_files_content`, parametrized on `.phrase`: a missing path gives "is not there"; `bad.toml` holding `a = ` gives "is not valid TOML"; `bad.json` holding `{` gives "is not valid JSON"; `read(p, "NOPE")` gives "has no key NOPE"; `read(p, "EMPTY")` gives "has no key EMPTY". `str(error)` is `"the file " + phrase`. For the invalid files, assert the file's text is not in `str(error)`.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_secret_files.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'cats_eye.secret_files'`.

- [ ] **Step 3: Implement `secret_files.py`** as in Interfaces. A `NAME=value` line drops one `export ` prefix, splits on the first `=`, strips spaces around the name and the value, and removes one pair of matching `"` or `'` around the value. Lines that are blank, start with `#`, or have no `=` are skipped.

- [ ] **Step 4: Run them and see them pass**

Run: `.venv/bin/python -m pytest tests/test_secret_files.py -q`
Expected: PASS.

- [ ] **Step 5: Gate and commit**

Run the four checks of Global Constraints. Expected: all clean.
```bash
git add src/cats_eye/secret_files.py tests/test_secret_files.py
git commit -m "feat: read a key from a TOML, JSON or NAME=value file, saying only what went wrong"
```

---

### Task 2: Stored secret definitions, and changing them

**Files:**
- Modify: `src/cats_eye/db.py` (schema step 4)
- Modify: `src/cats_eye/store.py`
- Create: `src/cats_eye/stored_secrets.py`
- Test: `tests/test_stored_secrets.py`, `tests/test_db.py` (version 3 becomes 4)

**Interfaces:**
- Produces, `db.py`: one more `_STEPS` entry, so `SCHEMA_VERSION == 4`:
  `CREATE TABLE stored_secrets (name TEXT PRIMARY KEY, keep INTEGER NOT NULL, file TEXT, file_key TEXT);`
  `CREATE TABLE secret_uses (job_key TEXT NOT NULL, env_name TEXT NOT NULL, secret TEXT NOT NULL, source TEXT NOT NULL, reason TEXT, at TEXT NOT NULL, run_id INTEGER, PRIMARY KEY (job_key, env_name));`
- Produces, `stored_secrets.py`:
  - `NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")`, used with `fullmatch`.
  - `MAX_BYTES = 2560`, the most a value may hold, counted as Windows Credential Manager stores it: UTF-16-LE bytes (`len(value.encode("utf-16-le", "surrogatepass"))`), so at most 1,280 ASCII characters. (Amended in Task 2's review: keyring writes the value to Credential Manager as UTF-16.)
  - `def item(name: str) -> str`, which gives `f"secret:{name}"`.
  - `@dataclass(frozen=True) class Secret: name: str; keep: bool; file: str | None = None; file_key: str | None = None`.
  - `@dataclass(frozen=True) class Act: kind: str; name: str; value: str | None = None; file: str | None = None; key: str | None = None`. Its `kind` is one of `"set"`, `"forget"`, `"unfile"`, `"remove"`.
  - `class Refused(Exception)`, whose text is the reason.
  - `def preview(conn: sqlite3.Connection, act: Act) -> list[str]` gives the lines of what the act would do, or raises `Refused`. It writes nothing.
  - `def change(conn: sqlite3.Connection, act: Act) -> list[str]` does it and gives the done lines, or raises `Refused` with nothing changed.
- Produces, `store.py`:
  - `stored_secrets(conn) -> dict[str, Secret]`, ordered by name.
  - `put_stored_secret(conn, secret: Secret) -> None`, an upsert.
  - `delete_stored_secret(conn, name: str) -> None`.
- The kinds of act:
  - **`set`** adds the secret when there is none of that name.
    - With `value`: it keeps a copy, putting the value under `item(name)` before the row is written.
    - With `file` and `key`: it sets the file.
    - It needs at least one of the two.
  - **`forget`** forgets the kept copy.
  - **`unfile`** removes the file.
  - **`remove`** removes the secret and forgets its kept copy. A copy that is not there is no error.
- Cleaning what was typed:
  - A value loses spaces, tabs and line breaks around it.
  - A path loses spaces around it, then one pair of surrounding `"`.
  - A key loses spaces around it.
- Refusals, exact words:

| When | The reason |
|---|---|
| the name does not fullmatch `NAME` | `a stored secret's name uses lowercase letters, digits and single hyphens, like report-token` |
| `set` with no value and no file | `give a value to keep, or a file and the key to read in it` |
| a value empty once cleaned | `no value was given` |
| a value over `MAX_BYTES` | `the value is longer than the password store can keep (2,560 bytes)` |
| a file without a key | `a file needs the key to read in it` |
| a key without a file | `a key needs the file to read it in` |
| a path that is not absolute (`os.path.isabs`, and on Windows a drive or UNC path) | `the file must be given as a full path` |
| `forget`, `unfile` or `remove` of a name that is not there | `there is no stored secret "{name}"` |
| `forget` with no file, or `unfile` with no kept copy | `it would have nothing left to give; remove it instead` |
| `remove` while jobs name it | `"{name}" is used by {names}; change that job first` (one job) or `change those jobs first` (several), names joined with ", " in name order, as `rules._set_shared` words it |
| the password store fails | `the value was not kept: {error}` or `the kept copy was not forgotten: {error}`, where `{error}` is the `secrets.Unavailable` text (already safe: `the password store failed: Exception`), as `mail.password_not_saved` words it |

- Preview lines and done lines, exact words (`{file} → {key}` uses the cleaned path and key):

| Act | Preview | Done |
|---|---|---|
| set, new, value only | `report-token will be added, with a kept copy.` | `report-token is added.` |
| set, new, file only | `report-token will be added, read from {file} → {key}.` | `report-token is added.` |
| set, new, both | `report-token will be added, with a kept copy, read from {file} → {key} when that is missing.` | `report-token is added.` |
| set, existing, value | `The kept copy of report-token will be replaced.` (or `will be kept.` when it had none) | `The kept copy of report-token is saved.` |
| set, existing, file | `report-token will be read from {file} → {key} when it has no kept copy.` (or `report-token will be read from {file} → {key}.` when it keeps no copy) | `The file of report-token is saved.` |
| forget | `The kept copy of report-token will be forgotten.` | `The kept copy of report-token is forgotten.` |
| unfile | `report-token will no longer be read from a file.` | `The file of report-token is removed.` |
| remove | `report-token will be removed, with its kept copy.` (or `report-token will be removed.` with none) | `report-token is removed.` |

A set with both a value and a file on an existing secret gives both lines in each column.

- [ ] **Step 1: Write the failing tests** in `tests/test_stored_secrets.py`, with `home` and `fake_keyring`. Add a small helper `conn_for(home)` that does `db.connect(home)`. Then:
  - `test_a_secret_is_added_with_a_kept_copy_that_is_only_in_the_store`: `change(conn, Act("set", "report-token", value="tok-123"))` gives `["report-token is added."]`. `store.stored_secrets(conn)["report-token"] == Secret("report-token", True)`. `fake_keyring.stored[("cats-eye", "secret:report-token")] == "tok-123"`. The bytes of every `home.glob("cats-eye.db*")` file do not contain `b"tok-123"`.
  - `test_a_secret_read_from_a_file_keeps_only_the_path_and_key`: give an absolute path from `tmp_path`. The row is `Secret("report-token", False, str(path), "TOKEN")` and nothing is in `fake_keyring.stored`.
  - `test_preview_says_what_would_happen_and_writes_nothing`: preview a set of a new name with both parts. It gives the exact line from the table, and `store.stored_secrets(conn) == {}` with `fake_keyring.stored == {}`.
  - `test_each_refusal_is_said_and_changes_nothing`, parametrized over the refusal table's rows (except the store failure). Each raises `Refused` with the exact reason and leaves the table and the store unchanged. The "used by" row saves a job with `secrets={"REPORT_TOKEN": "report-token"}` through `store.save_state` (the `Job.secrets` field arrives in Task 3, so mark this one case `xfail(strict=True)` until then, or put it in Task 3's tests).
  - `test_a_pasted_value_loses_the_space_around_it`: `value="  tok-123\r\n"` keeps `"tok-123"`, and `value=" \n "` is refused with `no value was given`.
  - `test_a_quoted_path_loses_its_quotes`: `file=f'"{path}"'` saves `str(path)`.
  - `test_forget_and_unfile_keep_at_least_one_source`: with both parts, forget works. The row then has `keep=False`, the store no longer holds it, and unfile is now refused.
  - `test_remove_forgets_the_kept_copy`: after remove, the row is gone and the store is empty. Removing a secret whose copy is already missing from the store also works.
  - `test_a_store_that_fails_is_said_by_its_kind`, with `raising_keyring`: the reason is `the value was not kept: the password store failed: Exception`, it holds no `RaisingKeyring.SAID` text, and no row is written.
  - In `tests/test_db.py`: move every hard-coded version 3 to 4. Rename `test_a_version_4_database_is_refused` to version 5. Add `test_a_version_3_database_gains_the_secrets_tables`, after the pattern of `test_a_version_2_database_gains_the_column`.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_stored_secrets.py tests/test_db.py -q`
Expected: FAIL. `stored_secrets` is not found, and the version is 3.

- [ ] **Step 3: Implement** the schema step, the three store functions and `stored_secrets.py` as in Interfaces.
  - `change` holds no transaction while it uses the password store, which can wait on the person (a Keychain dialog), so the scheduler and the runners can still write meanwhile. In order: it plans the act in one short read (`store.one_reading`); then it uses the store with no transaction open; then it writes the row in a short `db.transaction` that plans the act again from the row as it is by then, and raises that plan's refusal (the secret was changed meanwhile). "Used by" is read in each plan.
  - On a `set` with a value, `secrets.put` happens before the row is written, so a failing store leaves no row.
  - On `forget` and `remove` (of a secret that keeps a copy), `secrets.forget` happens before the row is written, so a failing store leaves the row as it was; a kept copy forgotten before a refused second plan stays forgotten.
  - When the second plan refuses or the row cannot be written, a value just put for a row that kept no copy is forgotten again, if the store lets it.

- [ ] **Step 4: Run them and see them pass**

Run: `.venv/bin/python -m pytest tests/test_stored_secrets.py tests/test_db.py -q`
Expected: PASS (the xfail case reports as xfail).

- [ ] **Step 5: Gate and commit**
```bash
git add src/cats_eye/db.py src/cats_eye/store.py src/cats_eye/stored_secrets.py tests/test_stored_secrets.py tests/test_db.py
git commit -m "feat: stored secret definitions, with values only in the password store"
```

---

### Task 3: A job's secrets in the model and the jobs file

**Files:**
- Modify: `src/cats_eye/model.py`, `src/cats_eye/jobsfile.py`, `src/cats_eye/cli.py` (`_jobs_load` warning)
- Test: `tests/test_jobsfile.py`, `tests/test_cli_jobs.py`, `tests/test_stored_secrets.py` (the used-by case)

**Interfaces:**
- Consumes: `stored_secrets.NAME`, `store.stored_secrets` (Task 2).
- Produces: `Job.secrets: Mapping[str, str] = field(default_factory=dict)`, declared right after `env`. It maps an environment name to a stored secret's name.
- Produces, in the jobs file: `secrets = { REPORT_TOKEN = "report-token" }`.
  - It is added to `_JOB_SETTINGS` after `"env"`, and to `_INLINE` after `"env"`.
  - `job_to_dict` writes it right after `env`, only when not empty.
  - It reaches `rules.entry_of`, the stored `spec`, and `jobs save` through `job_to_dict`, so nothing else changes for it.
- The reader's mistakes, exact words:
  - not a table: `secrets must be a table like { NAME = "report-token" }`
  - a bad name: `secrets name "{name}" cannot be empty or contain =`
  - not text, or not a stored secret's name: `secrets "{name}" must name a stored secret, like report-token`
  - a name also in `env`: `"{name}" is both in env and in secrets`
- Produces, `jobs load`: before the request, it prints `Warning: {job.name} refers to the stored secret "{secret}", which is not set up here.` for each job's secret not in `store.stored_secrets(conn)`, in job order and then the job's order. It is printed next to the folder warning, and the load goes on.

- [ ] **Step 1: Write the failing tests**
  - In `tests/test_jobsfile.py`:
    - `test_a_jobs_secrets_are_read_and_written_inline`: a job table with `env = { REGION = "west" }` and `secrets = { REPORT_TOKEN = "report-token" }` reads to `Job.secrets == {"REPORT_TOKEN": "report-token"}`. `dump` writes `secrets = { REPORT_TOKEN = "report-token" }` on the line after `env`.
    - Extend `test_a_mistake_is_named` with the four mistakes above.
  - In `tests/test_cli_jobs.py`, `test_loading_a_job_whose_secret_is_not_set_up_warns_and_loads`: a file whose job names `report-token` prints the warning line, then `1 job loaded.`, with exit code 0.
  - In `tests/test_stored_secrets.py`: make the used-by refusal case real, removing its `xfail`.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_jobsfile.py tests/test_cli_jobs.py tests/test_stored_secrets.py -q`
Expected: FAIL. `secrets` is not a known setting, and `Job` has no `secrets`.

- [ ] **Step 3: Implement** as in Interfaces. The `secrets` reader sits next to `_Reader.env`. The both-names check goes in the job reader once `env` and `secrets` are read.

- [ ] **Step 4: Run them and see them pass**

Run: `.venv/bin/python -m pytest tests/test_jobsfile.py tests/test_cli_jobs.py tests/test_stored_secrets.py tests/test_rules_jobs.py -q`
Expected: PASS.

- [ ] **Step 5: Gate and commit**
```bash
git add src/cats_eye/model.py src/cats_eye/jobsfile.py src/cats_eye/cli.py tests/test_jobsfile.py tests/test_cli_jobs.py tests/test_stored_secrets.py
git commit -m "feat: a job names the stored secrets it is given, in the jobs file"
```

---

### Task 4: Giving the values when a job or its check starts

**Files:**
- Modify: `src/cats_eye/stored_secrets.py`, `src/cats_eye/store.py`, `src/cats_eye/runner.py`, `src/cats_eye/scheduler.py`
- Test: `tests/test_stored_secrets.py`, `tests/test_runner.py`, `tests/test_scheduler.py`

**Interfaces:**
- Consumes: `secret_files.read`, `FileProblem` (Task 1); `Secret`, `item`, `store.stored_secrets` (Task 2); `Job.secrets` (Task 3).
- Produces, `stored_secrets.py`:
  - The source words: `KEPT = "kept"`, `FILE = "file"`, `NONE = "none"`, `UNKNOWN = "unknown"`.
  - `@dataclass(frozen=True) class Given: env_name: str; secret: str; source: str; reason: str | None; line: str`.
  - `def give(wanted: Mapping[str, str], defined: Mapping[str, Secret], *, read_kept: Callable[[str], str | None] = secrets.get, read_file: Callable[[str, str], str] = secret_files.read) -> tuple[dict[str, str], list[Given]]` gives the values to add and one `Given` per entry, in `wanted`'s order. It never raises:
    - `secrets.Unavailable`, `FileProblem` and any other `Exception` become a reason.
    - Another error from `read_kept` is worded `the password store failed: {type(error).__name__}`, as `secrets` words its own.
- The resolution order is spec 5.4: the kept copy if `keep`, else the file if set, else none. The reasons:
  - a kept copy that is missing: `the stored secret "{name}" has no kept copy here`
  - a store failure: the `secrets.Unavailable` text, such as `the password store failed: Exception`
  - a file that gives nothing: `the file {file} {phrase}`, such as `the file C:\work\reports\.env has no key TOKEN`
  - `Given.reason` is the kept copy's reason on a fallback, the reasons joined with " and " when none is given, `there is no stored secret "{name}" here` when unknown, else None.
- The output lines, exact words:
  - kept: `cats-eye: {ENV} is the kept copy of the stored secret "{name}".`
  - file, the usual source: `cats-eye: {ENV} comes from the file {file}.`
  - file after a missing or failed copy: `cats-eye: {ENV} comes from the file {file}, because {reason}.`
  - none: `cats-eye: {ENV} was not given: {reason}.`, for example `... was not given: the stored secret "report-token" has no kept copy here and the file C:\work\reports\.env has no key TOKEN.`
  - unknown: `cats-eye: {ENV} was not given: there is no stored secret "{name}" here.`
- Produces, `store.py`:
  - `record_secret_uses(conn, job_key: str, given: Sequence[Given], at: datetime, run_id: int | None) -> None` replaces every `secret_uses` row of the job with these, in one transaction.
  - `secret_uses(conn) -> dict[str, list[Use]]` gives them by job key.
  - `@dataclass(frozen=True) class Use: env_name: str; secret: str; source: str; reason: str | None; at: datetime; run_id: int | None` is declared in `store.py`.
- Runner (`runner._run`): after the try is recorded and before `_start`, only when `job.secrets` is not empty (a job with none does nothing more than before):
  1. look the values up with `stored_secrets.look_up_while(home, job.secrets, go_on, every_s=poll_every)`: on a thread of its own, it reads the definitions on a connection of that thread and runs `give`'s rules. `go_on` is called first and then at each step: it looks for a stop request and writes a heartbeat every `beat_every` seconds (the first at once). When it says not to go on, the try ends unstarted: stopped, or interrupted when the run has moved on. There is no limit.
  2. call `record_secret_uses(conn, job.key, found.given, started, run_id)`, guarded (a database error is logged);
  3. make the output folder and write `stored_secrets.output_lines(found.given)` into the try's output (`"ab"`);
  4. take the time limit's origin (`began`), then start with `env = {**job.env, **found.values}`.

  `_start` takes one more argument, `drop: Collection[str]` (`found.drop`), the names that were not given. They are removed from `{**os.environ, **env}` before the child starts (amended spec 5.4).
- Scheduler (`_ask_check`): the same for the check, with `stored_secrets.look_up(home, job.secrets, within_s=CHECK_LOOKUP_S)` (10 s): an entry not looked up by then is not given, with the reason `looking it up took longer than 10 seconds`, and the lookup ends on its own. The lines go into `check.log` before each ask starts, and the record is made with that run's id; a failure of either is logged and the check is asked. The check's `CHECK_LIMIT_S` counts from after the lookup.
- A read of the definitions that fails gives each entry `NONE` with the reason `the stored secrets could not be read here: {Kind}`.

- [ ] **Step 1: Write the failing tests**
  - In `tests/test_stored_secrets.py`, with `give` and stub readers:
    - `test_the_kept_copy_comes_first`
    - `test_the_file_is_read_when_the_kept_copy_is_missing`: source `FILE`, the reason `no kept copy here`, and the exact "because" line.
    - `test_a_file_only_secret_says_it_comes_from_its_file`: source `FILE`, reason None.
    - `test_nothing_gives_a_value`: source `NONE`, and the joined reasons in the exact line.
    - `test_an_unknown_secret_is_not_given`: source `UNKNOWN`.
    - `test_give_never_raises_and_never_repeats_an_errors_text`: `read_kept` raises `RuntimeError("tok-123 leaked")`. The reason is `the password store failed: RuntimeError`, and `"tok-123"` is in no line.
  - In `tests/test_runner.py`, with `fake_keyring`, `home` and `script("print_env.py", "REPORT_TOKEN")`:
    - `test_a_kept_secret_reaches_the_job_and_its_line_comes_first`: the output starts with the kept line, then `tok-123`. Afterwards `store.secret_uses(conn)["a"][0].source == "kept"`.
    - `test_a_store_that_fails_at_start_falls_back_and_says_only_its_kind`: with `raising_keyring` and a file holding `REPORT_TOKEN=from-file`, the output has the line ending `because the password store failed: Exception.` and `from-file`. Neither the output nor `runner_log(home)` holds `RaisingKeyring.SAID`.
    - `test_an_inherited_value_of_the_same_name_is_not_passed_on`: `monkeypatch.setenv("REPORT_TOKEN", "other-tool")`. With an unknown secret, the output has the not-given line and `(not set)`, and not `other-tool`.
    - `test_a_job_without_secrets_writes_no_secret_lines`: the output does not start with `cats-eye:`.
  - In `tests/test_scheduler.py`, `test_a_check_is_given_the_jobs_secrets_too`: use a file-only secret, so no store is touched, and a check `script("print_env.py", "REPORT_TOKEN")` that passes. The run's `check.log` holds the file line and the value.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_stored_secrets.py tests/test_runner.py tests/test_scheduler.py -q -k "secret or kept or inherited or store_that_fails"`
Expected: FAIL. `give` is not defined, and the job's output has no secret lines.

- [ ] **Step 3: Implement** as in Interfaces.

- [ ] **Step 4: Run them and see them pass**

Run: `.venv/bin/python -m pytest tests/test_stored_secrets.py tests/test_runner.py tests/test_scheduler.py -q`
Expected: PASS.

- [ ] **Step 5: Gate and commit**
```bash
git add src/cats_eye/stored_secrets.py src/cats_eye/store.py src/cats_eye/runner.py src/cats_eye/scheduler.py tests/test_stored_secrets.py tests/test_runner.py tests/test_scheduler.py
git commit -m "feat: a job and its check are given their stored secrets, and say where each came from"
```

---

### Task 5: Notices and doctor

**Files:**
- Modify: `src/cats_eye/today.py`, `src/cats_eye/doctor.py`
- Test: `tests/test_today.py`, `tests/test_doctor.py`, `tests/test_dashboard_day.py`

**Interfaces:**
- Consumes: `store.secret_uses`, `Use` (Task 4); `KEPT`, `FILE`, `NONE`, `UNKNOWN`, `give`, `store.stored_secrets` (Tasks 2 and 4). A use is not from its usual source when it came from the file with a reason (the kept copy gave nothing), or not at all; the record says so by itself, so no definition is read for it.
- Produces: `today.secret_notices(conn, tz) -> list[tuple[str, str]]`, giving `(job_key, sentence)` for each job in `store.jobs(conn)` whose uses include one not from its secret's usual source (spec 5.7). The order is by job name, then the job's `secrets` order. Sentences, exact words, with `{when}` = `clock.show(use.at, tz)`:
  - `{Job name} did not get the kept copy of {secret} when it last started ({when}); it used the file.`
  - `{Job name} was not given {ENV} when it last started ({when}): {reason}.`, where `reason` is the record's reason (for unknown: `there is no stored secret "{secret}" here`).
- `today.header` appends these sentences after the alert line. The home page and the `today` command show them through it, with no change in `day.py`. The eye does not read them (spec designer's call 11).
- Produces: `doctor` gains one line per stored secret that some job names, after the Mail line. Each line runs `give({"X": name}, defined)` and reads the result:
  - ok: `Stored secret {name}: the kept copy can be read` / `Stored secret {name}: its file gives the value`
  - warn: `Stored secret {name}: jobs get it from its file ({reason})` / `Stored secret {name}: nothing gives a value ({reason})`
  - warn, once per unknown name: `Stored secret {name}: {job names} refer to it, but it is not set up here`
  - With no job naming a secret, no line is added.

- [ ] **Step 1: Write the failing tests**
  - `tests/test_today.py`:
    - `test_a_secret_that_fell_back_is_a_notice`: record a FILE use for a kept secret at `local(8, 45)`. The header ends with the exact sentence, with `(Tue Dec 8, 8:45 AM)`.
    - `test_a_secret_from_its_usual_source_is_no_notice`
    - `test_the_notice_goes_at_the_next_start_from_the_usual_source`
  - `tests/test_doctor.py`:
    - `test_each_stored_secret_a_job_uses_has_a_line`: one ok, one fallback warn and one unknown warn, with exact texts.
    - `test_no_secret_line_when_no_job_names_one`
  - `tests/test_dashboard_day.py`, `test_the_secret_notice_is_on_the_home_page`: the day document's `notices` holds the sentence.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_today.py tests/test_doctor.py tests/test_dashboard_day.py -q -k secret`
Expected: FAIL, because `secret_notices` is not defined.

- [ ] **Step 3: Implement** as in Interfaces.

- [ ] **Step 4: Run them and see them pass**

Run: `.venv/bin/python -m pytest tests/test_today.py tests/test_doctor.py tests/test_dashboard_day.py -q`
Expected: PASS. `test_the_header_names_the_problems_the_parts_reported` and the other existing header tests are unchanged.

- [ ] **Step 5: Gate and commit**
```bash
git add src/cats_eye/today.py src/cats_eye/doctor.py tests/test_today.py tests/test_doctor.py tests/test_dashboard_day.py
git commit -m "feat: a secret that did not come from its usual source is a notice, and doctor checks each one"
```

---

### Task 6: The `secrets` commands

**Files:**
- Modify: `src/cats_eye/cli.py`
- Test: `tests/test_cli_secrets.py` (new)

**Interfaces:**
- Consumes: `stored_secrets.change`, `Act`, `Refused`, `give`; `store.stored_secrets`, `store.jobs` (earlier tasks).
- Produces: a `secrets` group of commands, after the pattern of `mail`/`jobs` (`add_subparsers(dest="secrets_command", required=True)`):
  - **`secrets list`** prints one block per secret:
    - `report-token`
    - `  kept copy: stored` (or `missing`, `cannot be read ({error})` with the `secrets.Unavailable` text, or `none`)
    - `  file: {file}, key {key} (found)` (or `({problem})`, the `FileProblem` text), only when there is a file. A comma, not an arrow: an arrow does not print in some Windows console code pages.
    - `  used by: Report refresh, Report export` (or `no job`)

    With no secrets it prints `There are no stored secrets.`
  - **`secrets keep NAME [--stdin]`** asks `Value: ` and then `Again: ` through `getpass.getpass`. A value `change` would refuse (empty, or too long) is refused after the first prompt, before `Again: `. If the two differ it prints `The two did not match, so nothing was changed.` and returns 1. `--stdin` reads one line from standard input instead, as UTF-8 whatever the console's code page (a byte-order mark allowed; bytes that are not UTF-8 are refused, `what was given on standard input is not UTF-8 text`), and asks once. It runs `Act("set", NAME, value=...)`. A database error from `change` prints `Not done: the database could not be written: {Kind}.`, followed for a kept value by ` The kept copy may already be saved; run 'secrets list' to see.` (for `forget` and `remove`: `... may already be forgotten; ...`), and returns 1.
  - **`secrets file NAME PATH KEY`** runs `Act("set", NAME, file=PATH, key=KEY)`. **`secrets file NAME --no-file`** runs `Act("unfile", NAME)`.
  - **`secrets forget NAME`** runs `Act("forget", NAME)`. **`secrets remove NAME`** runs `Act("remove", NAME)`.
- Done lines are printed with exit code 0. A `Refused` prints `Not done: {reason}.` to stderr and returns 1. A value is never printed.

- [ ] **Step 1: Write the failing tests** in `tests/test_cli_secrets.py`, with `run_cli`, `fake_keyring`, and `monkeypatch.setattr("getpass.getpass", ...)`:
  - `test_keep_asks_twice_and_keeps_the_value`: prints `report-token is added.`; the store holds it; the printed text has no value.
  - `test_keep_refuses_two_values_that_differ`
  - `test_keep_from_stdin`
  - `test_file_sets_and_no_file_removes`
  - `test_list_says_each_state_and_never_a_value`: one kept, one file (found), and one used by a job. The exact lines, and no value anywhere in the text.
  - `test_a_refusal_is_said_and_exits_1`: removing a used secret prints the used-by sentence.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_cli_secrets.py -q`
Expected: FAIL. argparse gives exit code 2 for `secrets`.

- [ ] **Step 3: Implement** as in Interfaces.

- [ ] **Step 4: Run them and see them pass**

Run: `.venv/bin/python -m pytest tests/test_cli_secrets.py tests/test_cli.py -q`
Expected: PASS.

- [ ] **Step 5: Gate and commit**
```bash
git add src/cats_eye/cli.py tests/test_cli_secrets.py
git commit -m "feat: secrets list, keep, file, forget and remove on the command line"
```

**End of pull request A:** whole-branch review, Windows run on hoonypc (both Pythons, null keyring in the environment), PR, `/code-review`, `/crosscheck:review`.

---

## Pull request B: the page (branch `stage-3-page`, from `main` after A is merged)

### Task 7: The settings routes for stored secrets

**Files:**
- Modify: `src/cats_eye/dashboard/app.py`
- Test: `tests/test_dashboard_settings.py`

**Interfaces:**
- Consumes: `stored_secrets.preview`, `change`, `Act`, `Refused`, `give`; `secret_files.keys`, `FileProblem`; `store.stored_secrets`, `store.jobs`.
- Produces: the settings document `GET /api/settings` gains `"secrets": [...]` after `"shared"`, one entry per secret:
  `{"name", "kept": "stored" | "missing" | "cannot be read ({error})" | None, "file": str | None, "key": str | None, "found": "found" | "{FileProblem text}" | None, "used_by": [job names]}`

  `kept` is None when the secret keeps no copy. `found` is None when there is no file. With nothing set up, the document is `{"mail": None, "shared": [], "secrets": [], "address": ...}`.
- Produces three routes, each under the existing `guard` (token and Origin) and logging nothing from the body:
  - **`POST /api/settings/secrets/preview`**, body `{"act", "name", "file"?, "key"?, "has_value"?}`, with no value. It answers `{"refusal": None, "lines": [...]}` or `{"refusal": reason, "lines": []}`. `has_value: true` previews the set as if a value were given: it builds `Act(..., value="x")` for the preview only.
  - **`POST /api/settings/secrets`**, body `{"act", "name", "value"?, "file"?, "key"?}`. It answers `{"outcome": "done", "lines": done}` or `{"outcome": "refused", "lines": [f"Not done: {reason}."]}`. The value goes from the body straight to `change`, never into the requests table. A body that is not an object, or has a field of the wrong type, gives `400 {"error": "That is not a stored secret change."}`.
  - **`POST /api/settings/secrets/keys`**, body `{"path"}`. It answers `{"keys": [...]}`, or `400 {"error": "The keys cannot be read: {reason}."}`. The path is cleaned as in Task 2: spaces, then one pair of quotes.

- [ ] **Step 1: Write the failing tests** in `tests/test_dashboard_settings.py`, with `client_for`, `post` and `fake_keyring`:
  - `test_nothing_set_up_yet`: update it for the new key.
  - `test_a_secret_kept_from_the_page_is_never_sent_back_or_logged`: a set with `value="tok-123"` is done. `GET /api/settings` shows `"kept": "stored"`. `"tok-123"` is not in that answer, `dashboard_log(home)`, the requests table or the database files.
  - `test_the_preview_never_needs_the_value`: `has_value: true` gives the "with a kept copy" line.
  - `test_a_refused_change_is_said`: removing a used secret answers the refused shape with the exact sentence.
  - `test_the_keys_route_lists_names_only`: a `.env` file gives `["A", "B"]`, and the answer holds no value.
  - `test_the_keys_route_takes_a_quoted_path`
  - `test_the_settings_routes_need_the_token`: add the three new paths to its list.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_dashboard_settings.py -q`
Expected: FAIL. The routes give 404, and the document has no `secrets`.

- [ ] **Step 3: Implement** as in Interfaces. The document's two states are read on their own, as `secrets list` reads them (`stored_secrets.kept_state` and `file_state`): one `give` stops at the first source that works, so it cannot say whether the file still gives the key while the kept copy does. (As built: they are read within `SECRET_STATES_WAIT_S`, 5 seconds, by `stored_secrets.States`, with at most one read of each in flight, so a file on a share that does not answer cannot hold the dashboard's threads; one not read in time is "did not answer within 5 seconds". A read is keyed by what it reads: a kept copy by its name, a file by the secret's name, path and key, so a changed file is read at once; a read whose thread cannot start is said by its kind and let go. The keys route cleans the path with `stored_secrets.clean_path`, refuses a path that is not full, reads the keys through the same `States` within the same time limit, and names any failure by its kind only; `secret_files` reads only a plain file of at most `MAX_FILE_BYTES` (1 MB); a preview body that holds `value` is refused.)

- [ ] **Step 4: Run them and see them pass**

Run: `.venv/bin/python -m pytest tests/test_dashboard_settings.py -q`
Expected: PASS.

- [ ] **Step 5: Gate and commit**
```bash
git add src/cats_eye/dashboard/app.py tests/test_dashboard_settings.py
git commit -m "feat: settings routes for stored secrets, with values sent one way only"
```

---

### Task 8: The Stored secrets section of the settings page

**Files:**
- Modify: `src/cats_eye/dashboard/templates/settings.html`, `src/cats_eye/dashboard/static/settings.js`, `src/cats_eye/dashboard/static/dialog.js`, `src/cats_eye/dashboard/static/cats-eye.css`
- Test: `tests/browser/test_edit.py`

**Interfaces:**
- Consumes: the Task 7 routes and document.
- Produces, `dialog.js`: `ask(title, body, { always, routes, previewBody })`.
  - `routes` defaults to `{ preview: "/api/preview", send: "/api/requests" }`.
  - `previewBody`, when given, is what the preview is sent instead of `body`.

  The settings page asks `ask(title, body, { routes: { preview: "/api/settings/secrets/preview", send: "/api/settings/secrets" }, previewBody })`, where `previewBody` is the body without `value`, plus `has_value: true` when a value was typed. Every existing caller is unchanged.
- Produces, `settings.html`: a section `<section class="ce-sec ce-set" id="secrets" aria-labelledby="secrets-title">` with `<h2 id="secrets-title">Stored secrets</h2>`, between `#shared` and `#theme`. It holds:
  - a hint: `A job is given a stored secret as a value when it starts: its kept copy first, else its file. A value is kept in this PC's password store and never shown again.`
  - `table#secrets-list` with `tbody`. Each row is `tr[data-name=<name>]` with the name, `.ce-kept` (`kept copy: {kept}`), `.ce-file` (`if that is missing, read: {file} → {key} ({found})`, or `read from: ...` when no copy is kept), `ul.ce-used-by` (`No job uses it.` when empty), and buttons:
    - `[data-act=keep]`, labelled `Keep a copy`, or `Replace copy` when one is kept
    - `[data-act=forget]`, `Forget copy`, only when kept
    - `[data-act=file]`, `Set file`, or `Change file` when set
    - `[data-act=unfile]`, `Remove file`, only when a file is set
    - `[data-act=remove]`, `Remove`
  - `p#secrets-none`, `There are no stored secrets.`
  - one editor, `form#secret-edit`, inside `fieldset#secret-parts` (disabled until the document is drawn):
    - `#se-name` (text; read-only when it was opened from a row)
    - `#se-value` (`type=password`, `autocomplete="new-password"`)
    - `#se-file` (text)
    - `button#se-read-keys`, `Read its keys`
    - `select#se-key`, filled from the keys route, with `#se-keys-error` for its 400 sentence
    - `button#se-save` (`Add` for a new secret, `Save` otherwise), `button#se-cancel`
- Produces, the flows in `settings.js`:
  - Add is the editor opened empty.
  - `keep` and `file` open it on that row's name, focusing `#se-value` or `#se-file`.
  - `forget`, `unfile` and `remove` go straight to `ask`.
  - Save sends `{act: "set", name, value?, file?, key?}`. (As built: an empty box is left out, never sent as "", and a value of only spaces counts as empty; a file and key the row already has are not sent again, so Replace copy only replaces the copy; editing the path lets go of the old file's keys, and putting it back as the row has it gives that key back; keys that come for a path since changed are let go, and Read its keys waits for its answer before it can be pressed again; Forget copy, Remove file and Remove close the editor if it is open on that secret; "Run the checks" also reads the secrets' states again, as spec 5.5 says, and a failure of that read is said where a failed reload is, not as the checks'.) A value is sent only on "Do it", and `#se-value` is emptied afterwards whatever the outcome.
  - After `done`, the document is read again and the list redrawn.

- [ ] **Step 1: Write the failing browser tests** in `tests/browser/test_edit.py`, on `settings_served`, which already installs `fake_keyring`:
  - `test_the_settings_page`: five sections, with titles `("Mail", "Shared things", "Stored secrets", "Theme", "Checks")`.
  - `test_a_secret_is_kept_from_the_settings_page_and_never_shown`: fill `#se-name` with `report-token` and `#se-value` with `tok-123`, then Add. `saved_from_the_dialog(page, "report-token will be added, with a kept copy.", "report-token is added.")`. The row's `.ce-kept` reads `kept copy: stored`. `#se-value` is empty. `page.content()` does not contain `tok-123`.
  - `test_a_secret_read_from_a_file_lists_the_files_keys`: a `.env` in `tmp_path` with `A=1` and `B=2`. Fill `#se-file`, then Read its keys. `#se-key` offers `A` and `B`. Pick `B`, Add, and the row's `.ce-file` reads `read from: {path} → B (found)`.
  - `test_removing_a_secret_a_job_uses_is_refused`: the job is stored with `secrets` through `stored(...)`. The dialog's `#ask-refusal` gives the used-by sentence, and nothing changes.
  - `test_forgetting_the_only_source_is_refused`

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/browser/test_edit.py -q -k "settings_page or secret"`
Expected: FAIL. There are 4 sections, and `#se-name` is not found.

- [ ] **Step 3: Implement** the template, `dialog.js` options, `settings.js` flows, and CSS, following the Shared things section's classes (`.ce-shared` and friends become `.ce-secrets` where they differ).

- [ ] **Step 4: Run them and see them pass**

Run: `.venv/bin/python -m pytest tests/browser -q`
Expected: PASS, every browser test.

- [ ] **Step 5: Gate and commit**
```bash
git add src/cats_eye/dashboard/templates/settings.html src/cats_eye/dashboard/static/settings.js src/cats_eye/dashboard/static/dialog.js src/cats_eye/dashboard/static/cats-eye.css tests/browser/test_edit.py
git commit -m "feat: the Stored secrets section of the settings page"
```

---

### Task 9: The job form's secrets box, and its refusal of an unknown secret

**Files:**
- Modify: `src/cats_eye/dashboard/templates/job_form.html`, `src/cats_eye/dashboard/static/form.js`, `src/cats_eye/dashboard/app.py`, `src/cats_eye/dashboard/forms.py`
- Test: `tests/test_dashboard_forms.py`, `tests/browser/test_edit.py`

**Interfaces:**
- Consumes: `Job.secrets` (Task 3); `store.stored_secrets` (Task 2).
- Produces: the form documents (`_entry_document`, `_new_entry_document`) gain `"secrets": [names]`, all stored secrets in name order.
- Produces: `forms.unknown_secrets(entry: Mapping[str, Any], defined: Collection[str]) -> list[str]`, one mistake per name not defined: `"{name}" is not set up here; add it on the settings page first` (as `jobs load` and `doctor` word it). The box's names and secret names are taken without the spaces around them and without one pair of double quotes around a secret name (`secretsOf`), so `REPORT_TOKEN = "report-token"` is read as the jobs file writes it. `/api/preview` and `/api/requests` run it on a `save_job` before the rules:
  - preview: `{"refusal": "; ".join(mistakes), "mistakes": mistakes, "lines": []}`
  - requests: `{"outcome": "refused", "lines": [f"Not done: {'; '.join(mistakes)}."]}`
- Produces, `job_form.html`: in `#runs`, after `#f-env`:
  - `<p><label for="f-secrets">It is given these stored secrets, one NAME=secret a line:</label></p>`
  - `<textarea class="ce-field ce-wide" id="f-secrets" rows="2" spellcheck="false"></textarea>`
  - `<small class="ce-hint" id="f-secrets-known"></small>`, which reads `Stored secrets here: a, b.`, or `There are no stored secrets yet. Add them on the settings page.`
- Produces, `form.js`: fill and send `secrets` as `env` is filled and sent:
  - `secretsFilled` mirrors `envFilled`.
  - `secretsOf(text)` mirrors `envOf`.
  - An unchanged box sends `doc.entry.secrets`.

- [ ] **Step 1: Write the failing tests**
  - `tests/test_dashboard_forms.py`:
    - `test_saving_a_job_with_an_unknown_secret_is_refused_by_name` (both routes, exact shapes)
    - `test_the_form_document_lists_the_stored_secrets`
  - `tests/browser/test_edit.py`:
    - `test_a_jobs_secrets_are_filled_and_saved_from_the_form`: with `report-token` defined, type `REPORT_TOKEN=report-token` and Save. The stored job's `secrets` matches. Reopen the form, and the box reads the same.
    - Extend `test_every_setting_comes_back_as_it_was` with `secrets`.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_dashboard_forms.py tests/browser/test_edit.py -q -k "secret or every_setting"`
Expected: FAIL. There is no `#f-secrets`, and the save is accepted.

- [ ] **Step 3: Implement** as in Interfaces.

- [ ] **Step 4: Run them and see them pass**

Run: `.venv/bin/python -m pytest tests/test_dashboard_forms.py tests/browser/test_edit.py -q`
Expected: PASS.

- [ ] **Step 5: Gate and commit**
```bash
git add src/cats_eye/dashboard/templates/job_form.html src/cats_eye/dashboard/static/form.js src/cats_eye/dashboard/app.py src/cats_eye/dashboard/forms.py tests/test_dashboard_forms.py tests/browser/test_edit.py
git commit -m "feat: the job form gives a job stored secrets, and refuses one that is not set up"
```

---

### Task 10: The pane's lines, and the notice seen on the page

**Files:**
- Modify: `src/cats_eye/dashboard/pane.py`, `src/cats_eye/dashboard/static/pane.js`, `src/cats_eye/dashboard/templates/home.html`
- Test: `tests/test_dashboard_pane.py`, `tests/browser/test_act.py`

**Interfaces:**
- Consumes: `today.secret_notices` (Task 5).
- Produces, the pane document:
  - The "Runs" rule line's `more` becomes `in {folder}`, followed when the job names secrets by `, with the stored secret report-token as REPORT_TOKEN` (several: `, with the stored secrets a as A and b as B`, joined as `pane._listed` joins).
  - A new key `"secrets": [sentences]`: this job's sentences from `today.secret_notices`.
- Produces, `home.html`: `<ul class="ce-pane-notes" id="pane-secrets" hidden></ul>` right after `#pane-error`.
- Produces, `pane.js`: `part("secrets", doc.secrets, drawSecrets)` fills it, hidden when empty. `sync()` and `drawMissing` hide it.

- [ ] **Step 1: Write the failing tests**
  - `tests/test_dashboard_pane.py`:
    - `test_the_runs_line_names_the_jobs_secrets`: exact `more`.
    - `test_a_jobs_fallback_sentence_is_on_its_pane`: record a FILE use for a kept secret, and `doc["secrets"] == [the exact sentence]`.
  - `tests/browser/test_act.py`, `test_a_secret_notice_is_on_the_home_page_and_the_pane`: on `served`, store a secret and its use for `download`. `#notices` contains the sentence. Opening Download's pane shows `#pane-secrets` with it.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_dashboard_pane.py tests/browser/test_act.py -q -k secret`
Expected: FAIL. The pane document has no `secrets`, and `more` is unchanged.

- [ ] **Step 3: Implement** as in Interfaces.

- [ ] **Step 4: Run them and see them pass**

Run: `.venv/bin/python -m pytest tests/test_dashboard_pane.py tests/browser -q`
Expected: PASS.

- [ ] **Step 5: Gate and commit**
```bash
git add src/cats_eye/dashboard/pane.py src/cats_eye/dashboard/static/pane.js src/cats_eye/dashboard/templates/home.html tests/test_dashboard_pane.py tests/browser/test_act.py
git commit -m "feat: a job's pane names its secrets and says when one fell back"
```

**End of pull request B:** whole-branch review, Windows run on hoonypc with the browser tests five times, PR, `/code-review`, `/crosscheck:review`. Then the owner's check on workpc (spec section 7), after the owner's own projects read the environment first.
