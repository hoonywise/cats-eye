# cats-eye Stage 1 (the engine) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A job scheduler with no dashboard yet: jobs are loaded from one text file, started by their rules, controlled and inspected from the command line, kept alive by one Task Scheduler task, and they email when something goes wrong.

**Architecture:** One SQLite database in the user's data folder. Every schedule rule is a pure function in `rules.py` that turns a snapshot of the state plus a moment into a new snapshot plus a list of things to do. The scheduler loads the snapshot, calls the rules, saves what changed and then does those things; the forecast calls the same rules on a copy with a pretend clock. A runner process runs each try of a job, and a keeper started by Task Scheduler starts the scheduler.

**Tech Stack:** Python 3.12+, standard library only for the engine (`sqlite3`, `tomllib`, `argparse`, `subprocess`, `ctypes`, `smtplib`, `zoneinfo`), plus `keyring`, `tzlocal` and `tzdata`. pytest, ruff, pyright.

**Spec:** `docs/superpowers/specs/2026-12-08-cats-eye-design.md`. This plan builds section 12 "Stage 1" and relies on sections 6, 7, 8, 10, 11, 13, 14 and 15. Executors read both.

## Global Constraints

- Python 3.12 or newer.
- Runtime dependencies are `keyring`, `tzlocal` and `tzdata`, nothing else, and each must be pure Python. No Flask, Waitress or SQLAlchemy in this stage.
- No launcher scripts: `pyproject.toml` never gets `[project.scripts]` or `[project.gui-scripts]`. Every process starts as `sys.executable -m cats_eye ...`.
- Nothing from any organization in the repository. Job names, servers, tables, paths and addresses in code, tests and docs are made up. Use the spec's names: Warehouse build, Dashboard refresh, Weekly publish, Vendor download, Vendor load, shared thing `bi-token`.
- Every job time is the PC's local clock time. Moments are stored in UTC as text, `YYYY-MM-DDTHH:MM:SSZ`.
- Passwords live only in the operating system's password store, through `keyring`. Never in the database, a jobs file, a log or an email.
- An email contains the job name, what happened, when, and the exit code. Never job output or data.
- Data folder: `%LOCALAPPDATA%\cats-eye` on Windows, `~/Library/Application Support/cats-eye` on a Mac. `CATS_EYE_HOME` overrides it, and `--home` overrides both.
- Defaults from the spec: if missed 4 hours; late start 1 hour; a check is asked every 5 minutes for 45 minutes; no retries; no time limit; runs kept 90 days; run output kept 30 days; keep-alive every 5 minutes; keep-alive alert after 20 minutes of silence.
- The core runs on macOS and Windows and the tests pass on both. Windows-only code sits behind `sys.platform == "win32"`.
- Words shown to a person (command output, emails, reasons for a refusal) are plain sentences using the spec's names for states: waiting for a check, waiting its turn, running, trying again, succeeded, not yet, failed, timed out, stopped, skipped, missed, interrupted.
- Before every commit all four are green: `ruff check .`, `ruff format --check .`, `pyright`, `.venv/bin/python -m pytest -q`.

## Calls this plan makes where the spec is silent

Each is the builder's call, for the owner to confirm when reviewing the plan.

1. **A runner per try, not per run.** A retry gets a fresh runner, because the shared thing is released between tries and the scheduler must give out the turn again.
2. **The keeper may stay running.** Task Scheduler puts a task's processes in a group and can end the group when the task's own process exits, and Windows 10 and 11 may refuse to let a child leave that group. The keeper asks to leave; if Windows refuses, the keeper stays alive and checks every 60 seconds instead of exiting. The task is registered so that both ways work, with no second elevated step.
3. **A start dropped because the earlier run had not finished does not touch the jobs after it.** The earlier run still decides what they do.
4. **Run now does not wait for the job's check.** It still waits its turn for anything shared.
5. **Turning a job off skips its runs that are still waiting.** A run already running carries on; Stop is for that.
6. **"Until it succeeds, then switch itself off" switches off when the jobs after it are started**: after a scheduled success, or a Run now with the box ticked. A plain Run now leaves the watcher on.
7. **Checks.** The last ask is the one before the time is up (08:45 to 09:25 for the defaults, time up at 09:30). A check command that runs longer than 60 seconds is ended and counts as "not yet". A check runs in the job's folder.
8. **A repeat can also be limited to days of the week**, like a time can.
9. **Whoever holds the scheduler's lock carries out requests.** When the scheduler is not running, the command line carries out its own request (load jobs, on, off, skip, move, stop), so jobs can be loaded and the plan read before going live. Run now is refused then.
10. **After downtime, only a job's latest missed run reaches the jobs after it.** The older missed runs are only recorded.
11. **Run again if interrupted happens once per run.**
12. **The downtime email is sent** when cats-eye was down 5 minutes or more, or anything was missed or started late.
13. **The keep-alive is watched only once a keeper has checked in**, so running the scheduler by hand on a Mac never emails about it.
14. **In the forecast, a watcher ("until it succeeds") is assumed to answer "not yet"**, so the jobs after it show no time. Every other run is assumed to succeed after its usual length.
15. **On Windows the mail password is saved as "local machine"**, so it does not travel with a roaming profile.
16. **A job has a short key** (`warehouse-build`) for the jobs file and the command line, and a name ("Warehouse build") for people. Shared things must be declared under `[shared]`, so a typo cannot quietly switch off turn-taking.
17. **Ending a process tree on Windows uses a job object** (three documented Windows calls through `ctypes`), attached right after the command starts.
18. **A `restart` command** asks the scheduler to stop; the keep-alive starts it again. This is how a code update takes effect.

## File structure

```
pyproject.toml            the package, its three dependencies, tool settings
CLAUDE.md                 the rules of this repository for future sessions
.github/workflows/tests.yml   tests on macOS and Windows
src/cats_eye/
  __init__.py             __version__
  __main__.py             python -m cats_eye
  cli.py                  every command; no logic of its own
  paths.py                the data folder and what is in it
  clock.py                the clock tests control; text <-> moments; the local zone
  durations.py            "5m" <-> seconds
  db.py                   open the database, create and upgrade the tables
  proc.py                 start a detached process; start a command and end its whole tree; the lock
  logs.py                 a rotating log file per part
  secrets.py              the password store
  model.py                Job, start rules, Check, Run, Change, State, Request, effects
  jobsfile.py             the jobs file: read, check, write
  times.py                local clock time -> UTC, daylight saving, due times
  rules.py                every schedule rule, pure
  store.py                load and save the state; tries, requests, heartbeats, settings
  runner.py               one try of one run
  mail.py                 mail settings and sending
  alerts.py               what an alert says; send what is waiting
  scheduler.py            the loop: requests, rules, effects, checks, alerts
  forecast.py             usual length; the plan for the rest of the day
  today.py                the rows the `today` command prints
  keeper.py               the keep-alive pass
  setup_cmd.py            the Task Scheduler command `setup` prints
  doctor.py               checks for a locked-down PC
tests/
  builders.py             job(), at(), every(), after(), local(), World
  scripts/                tiny scripts the runner tests run
  test_*.py               one file per module
```

### How the rules are called

`rules.tick(state, now, tz)` runs these phases in order, each on the result of the one before, and repeats the whole list until a full pass changes nothing (more than 100 passes raises `RuntimeError`). Then it sets `scheduled_through` to `now`, never moving it back.

1. **Stops, and runs of removed jobs.** A run that is waiting (for a check, its turn or a retry) and has a stop request becomes stopped. A run whose job was removed never waits: trying again becomes failed and waiting becomes skipped, both with the reason `the job was removed`.
2. **Interrupted.** A running run with no runner heartbeat for 60 seconds, once the scheduler itself has been awake for 60 seconds.
3. **The jobs after it.** Each ended run not yet handled: spec 6.9, the failure alert, the watcher's switch-off.
4. **Due runs.** Times that came due since `scheduled_through`: moves, skips, one run at a time, catch-up.
5. **Checks.** Ask, or act when the time is up.
6. **Retries.** A retry whose wait is over waits its turn again.
7. **Turns.** Runs waiting their turn, in order of due time then job name, start if everything they share is free.
8. **Late starts.** One alert per run still not started when its late-start time passes.

The jobs after it (3) and due runs (4) changed places during Task 11's review, so that an ended run is handled, a watcher's switch-off included, before any new run of that tick is made. Tasks 9 to 11 below were written with the old numbers: there "phase 3" is due runs and "phase 4" is the jobs after it.

## Pull requests and owner checkpoints

Work happens on a branch per pull request. Each pull request leaves `main` working.

| Pull request | Tasks | Ends with |
|---|---|---|
| 1. Base and keep-alive | 1 to 6 | **Owner checkpoint 1**: the keep-alive on the target PC |
| 2. The rules | 7 to 11 | nothing to run yet; all tests are pure |
| 3. Running jobs | 12 to 17 | **Owner checkpoint 2**: made-up jobs run on the target PC |
| 4. Watching itself | 18 to 20 | **Acceptance**: the spec's "Done when" |

**Needed before pull request 1 can be opened:** the private GitHub repository under the owner's account, with `main` pushed and the "Protect main (minimal)" ruleset applied. The owner said this waits for their word. It is also how code reaches the target PC and how the Windows tests run.

## Review Focus

Inputs and conditions the spec implies but does not spell out, most likely first. Each has a test in the task that owns the code.

1. **A job's folder does not exist, or its command cannot start.** Expected: the run fails with a plain reason in its output, the normal failure alert is sent, and nothing hangs as "running". Tests in Tasks 3 and 13.
2. **A typo or a bad reference in the jobs file.** Expected: nothing is loaded, every problem is listed with its job, and no setting is silently ignored. Tests in Task 7.
3. **Mail is not set up, or the mail server cannot be reached, when an alert is due.** Expected: jobs keep running, the alert is kept and tried again, and `today` and `doctor` say an alert is waiting. Tests in Tasks 14 and 15.
4. **The PC sleeps and wakes, or its clock is corrected, while jobs run.** Expected: a running job is not called interrupted just because everything paused, and no job starts twice for the same time. Tests in Tasks 10 and 15.
5. **Jobs are reloaded, changed or removed while one of them is running.** Expected: the running job finishes and its result is recorded; waiting runs of a removed job are skipped with that reason. Tests in Tasks 11 and 15.

---

## Pull request 1: base and keep-alive

### Task 1: Project skeleton

**Files:**
- Create: `pyproject.toml`, `CLAUDE.md`, `.github/workflows/tests.yml`
- Create: `src/cats_eye/__init__.py`, `src/cats_eye/__main__.py`, `src/cats_eye/cli.py`
- Create: `tests/__init__.py`, `tests/conftest.py`, `tests/test_cli.py`
- Modify: `.gitignore`

**Interfaces:**
- Produces: `cli.main(argv: list[str] | None = None) -> int`. Every later command is a subparser added in `cli.py` with `set_defaults(func=...)`, where `func(args: argparse.Namespace) -> int`. The global option `--home PATH` comes before the command.
- Produces: the pytest fixture `home` (a `Path` in `tmp_path`, with `CATS_EYE_HOME` set to it).

- [ ] **Step 1: Create the environment**

```bash
python3.13 -m venv .venv
```

- [ ] **Step 2: Write `pyproject.toml`**

```toml
[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "cats-eye"
dynamic = ["version"]
description = "A small job scheduler for one PC, with a forecast of the day."
requires-python = ">=3.12"
dependencies = ["keyring>=25", "tzlocal>=5", "tzdata"]

[project.optional-dependencies]
dev = ["pytest>=8"]

[tool.hatch.version]
path = "src/cats_eye/__init__.py"

[tool.hatch.build.targets.wheel]
packages = ["src/cats_eye"]

[tool.pytest.ini_options]
testpaths = ["tests"]

[tool.ruff]
line-length = 100
target-version = "py312"
extend-exclude = ["docs"]

[tool.ruff.lint]
select = ["E", "F", "I", "UP", "B"]

[tool.pyright]
include = ["src", "tests"]
pythonVersion = "3.12"
venvPath = "."
venv = ".venv"
```

- [ ] **Step 3: Write the failing tests** in `tests/test_cli.py`

```python
def test_version(capsys):
    with pytest.raises(SystemExit) as stop:
        cli.main(["--version"])
    assert stop.value.code == 0
    assert capsys.readouterr().out.strip() == "cats-eye 0.1.0"

def test_runs_as_a_module():
    done = subprocess.run([sys.executable, "-m", "cats_eye", "--version"], capture_output=True, text=True)
    assert (done.returncode, done.stdout.strip()) == (0, "cats-eye 0.1.0")

def test_no_command_shows_help(capsys):
    assert cli.main([]) == 2
    assert "usage: python -m cats_eye" in capsys.readouterr().out

def test_declares_no_launcher_scripts():
    project = tomllib.loads(Path("pyproject.toml").read_text())["project"]
    assert "scripts" not in project and "gui-scripts" not in project
```

- [ ] **Step 4: Install and see them fail**

Run: `.venv/bin/python -m pip install -e ".[dev]" && .venv/bin/python -m pytest -q`
Expected: FAIL, `cli` has no `main`.

- [ ] **Step 5: Write the package**

`__init__.py` holds `__version__ = "0.1.0"`. `__main__.py` calls `sys.exit(cli.main())`. `cli.build_parser()` uses `prog="python -m cats_eye"`. `tests/conftest.py` holds the `home` fixture.

- [ ] **Step 6: Add to `.gitignore`**

```
.venv/
__pycache__/
*.egg-info/
.pytest_cache/
.ruff_cache/
dist/
```

- [ ] **Step 7: Write `CLAUDE.md`**

```markdown
# cats-eye

A small job scheduler for one PC. Design: `docs/superpowers/specs/2026-12-08-cats-eye-design.md`.

- This repository is public. Nothing from any organization goes in it: no real job names, servers, tables, paths or addresses. Examples are made up.
- Every process starts as `python -m cats_eye ...`. Never add `[project.scripts]`: the launcher programs pip creates are unsigned and blocked on the target PC.
- Runtime dependencies must be pure Python.
- Schedule rules live in `src/cats_eye/rules.py` as pure functions. The scheduler and the forecast both call them. Do not put a rule anywhere else.
- Before a commit: `ruff check .`, `ruff format --check .`, `pyright`, `.venv/bin/python -m pytest -q`.
- Tests must pass on macOS and Windows.
```

- [ ] **Step 8: Write `.github/workflows/tests.yml`**

On every push and pull request: a `tests` job on `macos-latest` and `windows-latest`, each with Python 3.12 and 3.13, running `python -m pip install -e ".[dev]"` then `python -m pytest -q`; and a `checks` job on `ubuntu-latest` running `ruff check .`, `ruff format --check .` and `pyright` (installed with pip in that job). Use the current major versions of `actions/checkout` and `actions/setup-python`.

- [ ] **Step 9: Run everything**

Run: `ruff check . && ruff format --check . && pyright && .venv/bin/python -m pytest -q`
Expected: all green, 4 tests pass.

- [ ] **Step 10: Commit**

```bash
git add pyproject.toml CLAUDE.md .github .gitignore src tests
git commit -m "feat: project skeleton, started as python -m cats_eye"
```

### Task 2: Data folder, clock, durations, database

**Files:**
- Create: `src/cats_eye/paths.py`, `clock.py`, `durations.py`, `db.py`
- Modify: `src/cats_eye/cli.py`
- Test: `tests/test_paths.py`, `test_clock.py`, `test_durations.py`, `test_db.py`

**Interfaces:**
- Produces, `cli`: `main` gains the keyword `clock: Clock | None = None`. Every command takes the time from it, and it is the system clock when not given.
- Produces, `paths`: `default_home(platform: str, env: Mapping[str, str], user_home: Path) -> Path`; `home(override: str | None = None) -> Path` (creates it); `db_file(home)`, `output_dir(home, run_id: int)`, `logs_dir(home)`, `lock_file(home)`, all `-> Path`.
- Produces, `clock`: `Clock` (a Protocol with `now() -> datetime`, timezone-aware UTC, no microseconds); `SystemClock`; `FakeClock(start)` with `.advance(seconds=0, minutes=0, hours=0)` and `.set(moment)`; `utc(y, mo, d, h=0, mi=0, s=0) -> datetime`; `to_text(moment) -> str`; `from_text(text) -> datetime`; `local_zone() -> ZoneInfo` (from `tzlocal.get_localzone()`); `show(moment, tz) -> str` like `Tue Dec 8, 10:02 AM`; `show_time(moment, tz) -> str` like `8:45 AM`.
- Produces, `durations`: `parse(text) -> int` seconds; `text(seconds) -> str` that `parse` reads back; `show(seconds) -> str` for people.
- Produces, `db`: `SCHEMA_VERSION = 1`; `connect(home: Path) -> sqlite3.Connection`; `transaction(conn)` context manager; `NewerDatabase(Exception)`.

- [ ] **Step 1: Write the failing tests**

```python
# test_paths.py
def test_default_home_on_windows():
    got = paths.default_home("win32", {"LOCALAPPDATA": r"C:\Users\pat\AppData\Local"}, Path("/x"))
    assert got == Path(r"C:\Users\pat\AppData\Local") / "cats-eye"

def test_default_home_on_a_mac():
    got = paths.default_home("darwin", {}, Path("/Users/pat"))
    assert got == Path("/Users/pat/Library/Application Support/cats-eye")

def test_default_home_elsewhere():
    assert paths.default_home("linux", {}, Path("/home/pat")) == Path("/home/pat/.local/share/cats-eye")

def test_environment_value_wins_and_option_wins_over_it(tmp_path, monkeypatch):
    monkeypatch.setenv("CATS_EYE_HOME", str(tmp_path / "env"))
    assert paths.home() == tmp_path / "env" and (tmp_path / "env").is_dir()
    assert paths.home(str(tmp_path / "option")) == tmp_path / "option"

# test_clock.py
def test_moments_are_stored_as_utc_text():
    assert clock.to_text(clock.utc(2026, 12, 8, 16, 45)) == "2026-12-08T16:45:00Z"
    assert clock.from_text("2026-12-08T16:45:00Z") == clock.utc(2026, 12, 8, 16, 45)

def test_a_moment_without_a_zone_is_refused():
    with pytest.raises(ValueError):
        clock.to_text(datetime(2026, 12, 8, 16, 45))

def test_shown_in_local_time_the_same_on_every_system():
    la = ZoneInfo("America/Los_Angeles")
    assert clock.show(clock.utc(2026, 12, 8, 18, 2), la) == "Tue Dec 8, 10:02 AM"
    assert clock.show_time(clock.utc(2026, 12, 8, 16, 45), la) == "8:45 AM"

# test_durations.py
@pytest.mark.parametrize("text, seconds", [("90s", 90), ("5m", 300), ("2h", 7200), ("1d", 86400)])
def test_parse(text, seconds):
    assert durations.parse(text) == seconds

@pytest.mark.parametrize("bad", ["5", "5 m", "-5m", "0m", "1h30m", "m", ""])
def test_parse_refuses(bad):
    with pytest.raises(ValueError):
        durations.parse(bad)

@pytest.mark.parametrize("seconds, text, shown", [
    (7200, "2h", "2h"), (5400, "90m", "1h 30m"), (90, "90s", "1m 30s"), (2520, "42m", "42m"), (45, "45s", "45s")])
def test_text_and_show(seconds, text, shown):
    assert durations.text(seconds) == text and durations.parse(text) == seconds
    assert durations.show(seconds) == shown

# test_db.py
def test_creates_the_tables_once(home):
    a = db.connect(home); b = db.connect(home)
    assert a.execute("PRAGMA user_version").fetchone()[0] == 1
    assert a.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert b.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    tables = {r[0] for r in a.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert tables >= {"jobs", "shared", "runs", "tries", "changes", "requests", "heartbeats", "alerts", "settings"}

def test_reading_is_not_blocked_by_a_writer(home):
    writer, reader = db.connect(home), db.connect(home)
    with db.transaction(writer):
        writer.execute("INSERT INTO settings VALUES ('a', '1')")
        assert reader.execute("SELECT count(*) FROM settings").fetchone()[0] == 0

def test_three_processes_share_the_file(home):
    # each of 3 child processes inserts 200 settings rows, one transaction per row
    ...
    assert db.connect(home).execute("SELECT count(*) FROM settings").fetchone()[0] == 600
    assert all(child.returncode == 0 for child in children)

def test_a_database_from_a_newer_cats_eye_is_refused(home):
    db.connect(home).execute("PRAGMA user_version = 99")
    with pytest.raises(db.NewerDatabase):
        db.connect(home)
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_paths.py tests/test_clock.py tests/test_durations.py tests/test_db.py -q`
Expected: FAIL, the modules do not exist.

- [ ] **Step 3: Write the four modules**

`db.connect` opens `paths.db_file(home)` with `timeout=30` and `isolation_level=None`, sets `journal_mode=WAL`, `synchronous=NORMAL`, `foreign_keys=ON` and `row_factory=sqlite3.Row`, and creates version 1 when `user_version` is 0. `db.transaction` is `BEGIN IMMEDIATE` then `COMMIT`, or `ROLLBACK` on an exception. Version 1 is exactly:

```sql
CREATE TABLE jobs (key TEXT PRIMARY KEY, name TEXT NOT NULL, enabled INTEGER NOT NULL,
  on_since TEXT NOT NULL, spec TEXT NOT NULL, removed_at TEXT);
CREATE TABLE shared (key TEXT PRIMARY KEY, name TEXT);
CREATE TABLE runs (
  id INTEGER PRIMARY KEY, job_key TEXT NOT NULL, origin TEXT NOT NULL, slot TEXT, due_at TEXT NOT NULL,
  state TEXT NOT NULL, reason TEXT, parent_run_id INTEGER,
  with_followers INTEGER NOT NULL DEFAULT 1, followers_done INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL, started_at TEXT, ended_at TEXT, tries_used INTEGER NOT NULL DEFAULT 0,
  check_next_at TEXT, check_deadline TEXT, retry_at TEXT,
  stop_requested INTEGER NOT NULL DEFAULT 0, late_alerted INTEGER NOT NULL DEFAULT 0,
  rerun_after_interrupt INTEGER NOT NULL DEFAULT 0, beat_at TEXT);
CREATE UNIQUE INDEX runs_slot ON runs(job_key, slot) WHERE slot IS NOT NULL;
CREATE INDEX runs_state ON runs(state);
CREATE INDEX runs_due ON runs(due_at);
CREATE TABLE tries (id INTEGER PRIMARY KEY,
  run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE, number INTEGER NOT NULL,
  started_at TEXT NOT NULL, ended_at TEXT, exit_code INTEGER, result TEXT, output TEXT NOT NULL,
  UNIQUE(run_id, number));
CREATE TABLE changes (id INTEGER PRIMARY KEY, job_key TEXT NOT NULL, kind TEXT NOT NULL,
  slot TEXT, new_due_at TEXT, expires_at TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0);
CREATE TABLE requests (id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, kind TEXT NOT NULL,
  job_key TEXT, args TEXT NOT NULL DEFAULT '{}', state TEXT NOT NULL DEFAULT 'new',
  reason TEXT, done_at TEXT);
CREATE TABLE heartbeats (part TEXT PRIMARY KEY, pid INTEGER NOT NULL,
  started_at TEXT NOT NULL, beat_at TEXT NOT NULL);
CREATE TABLE alerts (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, run_id INTEGER, job_key TEXT,
  created_at TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL, sent_at TEXT,
  attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT, next_try_at TEXT);
CREATE UNIQUE INDEX alerts_once ON alerts(kind, run_id) WHERE run_id IS NOT NULL;
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
```

`slot` is the time the job's rule gave, and stays the same when a run is moved for the day; `due_at` is when the run should really start. `spec` is the job as JSON, in the same shape as the jobs file. `durations.text` uses the largest unit that divides evenly. `clock.show` builds the day and hour by hand, because `%-d` is not available on Windows.

- [ ] **Step 4: Run the tests, then all four checks**

Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src tests
git commit -m "feat: data folder, clock, durations and the database"
```

### Task 3: Starting and ending processes, and the one-scheduler lock

**Files:**
- Create: `src/cats_eye/proc.py`
- Create: `tests/scripts/` (tiny scripts: exit with a code, sleep then exit, start a grandchild that writes its process id and sleeps, write a file after a delay)
- Test: `tests/test_proc.py`

**Interfaces:**
- Produces: `Spawned(pid: int, left_parent_group: bool)`; `spawn_detached(args: Sequence[str], log: Path) -> Spawned`.
- Produces: `Child.start(command: str, *, cwd: str, env: Mapping[str, str], output: Path) -> Child`; `child.pid`; `child.poll() -> int | None`; `child.kill_tree() -> None` (returns when nothing of the tree is left; safe to call twice).
- Produces: `CannotStart(Exception)`, whose text is a plain reason.
- Produces: `Lock.acquire(path: Path) -> Lock | None` (`None` when another process holds it); `lock.release()`. The lock ends when its process dies.

- [ ] **Step 1: Write the failing tests**

```python
PY = f'"{sys.executable}"'

def test_output_goes_to_the_file(tmp_path):
    out = tmp_path / "out.log"
    child = proc.Child.start(f"{PY} -c \"print('hello')\"", cwd=str(tmp_path), env=os.environ, output=out)
    wait_until(lambda: child.poll() is not None)
    assert child.poll() == 0 and b"hello" in out.read_bytes()

def test_kill_tree_ends_the_grandchild_too(tmp_path):
    pidfile = tmp_path / "grandchild.pid"
    child = proc.Child.start(f'{PY} "{SCRIPTS / "grandchild.py"}" "{pidfile}"', cwd=str(tmp_path),
                             env=os.environ, output=tmp_path / "out.log")
    wait_until(pidfile.exists)
    child.kill_tree(); child.kill_tree()
    assert child.poll() is not None
    wait_until(lambda: not is_alive(int(pidfile.read_text())), seconds=5)

def test_a_missing_folder_is_a_plain_reason(tmp_path):
    with pytest.raises(proc.CannotStart, match="the folder does not exist"):
        proc.Child.start("anything", cwd=str(tmp_path / "nowhere"), env=os.environ, output=tmp_path / "o.log")

def test_a_detached_process_outlives_the_one_that_started_it(tmp_path):
    marker = tmp_path / "done"
    # a parent process calls spawn_detached([python, write_later.py, marker, "2"], log) and exits at once
    parent = subprocess.run([sys.executable, str(SCRIPTS / "spawn_and_exit.py"), str(marker), str(tmp_path / "log")])
    assert parent.returncode == 0 and not marker.exists()
    wait_until(marker.exists, seconds=10)

def test_the_lock_admits_one_process(tmp_path):
    held = proc.Lock.acquire(tmp_path / "lock")
    assert held is not None
    assert try_lock_in_another_process(tmp_path / "lock") == "refused"
    held.release()
    assert try_lock_in_another_process(tmp_path / "lock") == "acquired"

def test_the_lock_ends_with_its_process(tmp_path):
    holder = subprocess.Popen([sys.executable, str(SCRIPTS / "hold_lock.py"), str(tmp_path / "lock")])
    wait_until(lambda: try_lock_in_another_process(tmp_path / "lock") == "refused")
    holder.kill(); holder.wait()
    assert proc.Lock.acquire(tmp_path / "lock") is not None

@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_when_windows_refuses_to_let_the_child_leave_it_still_starts(tmp_path, monkeypatch):
    real = subprocess.Popen
    def refuse_breakaway(*a, **kw):
        if kw.get("creationflags", 0) & subprocess.CREATE_BREAKAWAY_FROM_JOB:
            raise PermissionError(13, "Access is denied")
        return real(*a, **kw)
    monkeypatch.setattr(subprocess, "Popen", refuse_breakaway)
    got = proc.spawn_detached([sys.executable, "-c", "pass"], tmp_path / "log")
    assert got.pid > 0 and got.left_parent_group is False
```

`is_alive` in the tests uses `os.kill(pid, 0)` on a Mac and `tasklist /FI "PID eq N"` on Windows.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_proc.py -q`
Expected: FAIL, `proc` does not exist.

- [ ] **Step 3: Write `proc.py`**

- `spawn_detached`, Mac: `Popen(args, start_new_session=True, stdin=DEVNULL, stdout=<log, append>, stderr=STDOUT)`; `left_parent_group` is `True`.
- `spawn_detached`, Windows: `creationflags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB`. On `PermissionError`, start again without `CREATE_BREAKAWAY_FROM_JOB` and report `left_parent_group=False`. `CREATE_NO_WINDOW`, not `DETACHED_PROCESS`, so the commands a runner starts inherit a hidden console and no window flashes.
- `Child.start`: `Popen(command, shell=True, cwd=cwd, env=dict(env), stdin=DEVNULL, stdout=<output, append, binary>, stderr=STDOUT)`. A folder that does not exist raises `CannotStart("the folder does not exist: <cwd>")`. Mac: `start_new_session=True`. Windows: `creationflags=CREATE_NEW_PROCESS_GROUP`, then `kernel32.CreateJobObjectW(None, None)` and `kernel32.AssignProcessToJobObject(job, child handle)` straight after the process starts.
- `kill_tree`, Mac: `os.killpg(group, SIGTERM)`, wait up to 10 seconds for the group to be gone, then `SIGKILL`. Windows: `kernel32.TerminateJobObject(job, 1)`, then wait up to 10 seconds.
- `Lock`: open the file for append; Mac `fcntl.flock(fd, LOCK_EX | LOCK_NB)`, Windows `msvcrt.locking(fd, LK_NBLCK, 1)`.

- [ ] **Step 4: Run the tests, then all four checks**

Expected: all pass on the Mac; the Windows-only test is skipped.

- [ ] **Step 5: Commit**

```bash
git add src tests
git commit -m "feat: start detached processes, end a whole process tree, one-scheduler lock"
```

### Task 4: The scheduler's shell, heartbeats and the password store

**Files:**
- Create: `src/cats_eye/logs.py`, `secrets.py`, `store.py`, `scheduler.py`
- Modify: `src/cats_eye/cli.py` (the `scheduler` command)
- Test: `tests/test_secrets.py`, `test_store_basics.py`, `test_scheduler_shell.py`

**Interfaces:**
- Consumes: `db.connect`, `db.transaction`, `proc.Lock`, `Clock`, `paths`.
- Produces, `logs`: `setup(home: Path, part: str) -> logging.Logger`, writing `logs/<part>.log`, 1 MB, 5 files kept.
- Produces, `secrets`: `SERVICE = "cats-eye"`; `get(name: str) -> str | None`; `put(name: str, value: str) -> None`; `forget(name: str) -> None` (no error when absent); `backend() -> str`; `Unavailable(Exception)`.
- Produces, `store`: `Heartbeat(part, pid, started_at, beat_at)`; `beat(conn, part: str, pid: int, now) -> None`; `heartbeat(conn, part: str) -> Heartbeat | None`; `get_setting(conn, key: str, default: str | None = None) -> str | None`; `set_setting(conn, key: str, value: str | None) -> None` (`None` deletes).
- Produces, `scheduler`: `STALE_AFTER_S = 60`; `BEAT_EVERY_S = 5`; `Scheduler(home, clock, *, tz=None, spawn=proc.spawn_detached)` with the attributes `.home` and `.clock`, and `.tick() -> None` and `.close() -> None`; `run(home, clock, *, sleep=time.sleep, max_ticks: int | None = None) -> int`.

- [ ] **Step 1: Write the failing tests**

```python
# test_secrets.py, with an in-memory keyring.backend.KeyringBackend installed by keyring.set_keyring
def test_put_get_forget(fake_keyring):
    secrets.put("mail", "app-password")
    assert fake_keyring.stored == {("cats-eye", "mail"): "app-password"}
    assert secrets.get("mail") == "app-password"
    secrets.forget("mail"); secrets.forget("mail")
    assert secrets.get("mail") is None

def test_windows_password_stays_on_this_pc(fake_keyring_with_persist):
    secrets.put("mail", "x")
    assert fake_keyring_with_persist.persist == "local machine"

def test_a_broken_password_store_is_one_plain_error(failing_keyring):
    with pytest.raises(secrets.Unavailable):
        secrets.get("mail")

# test_store_basics.py
def test_heartbeat_keeps_its_start_while_the_process_is_the_same(home):
    conn = db.connect(home)
    store.beat(conn, "scheduler", 100, utc(2026, 12, 8, 16)); store.beat(conn, "scheduler", 100, utc(2026, 12, 8, 17))
    assert store.heartbeat(conn, "scheduler") == store.Heartbeat("scheduler", 100, utc(2026, 12, 8, 16), utc(2026, 12, 8, 17))
    store.beat(conn, "scheduler", 200, utc(2026, 12, 8, 18))
    assert store.heartbeat(conn, "scheduler").started_at == utc(2026, 12, 8, 18)

def test_settings(home):
    conn = db.connect(home)
    assert store.get_setting(conn, "a", "none") == "none"
    store.set_setting(conn, "a", "1"); assert store.get_setting(conn, "a") == "1"
    store.set_setting(conn, "a", None); assert store.get_setting(conn, "a") is None

# test_scheduler_shell.py
def test_it_beats_while_it_runs(home):
    clk = FakeClock(utc(2026, 12, 8, 16))
    assert scheduler.run(home, clk, sleep=lambda s: clk.advance(seconds=s), max_ticks=12) == 0
    beat = store.heartbeat(db.connect(home), "scheduler")
    assert beat.pid == os.getpid() and beat.beat_at >= utc(2026, 12, 8, 16, 0, 10)

def test_a_second_scheduler_exits(home, capsys):
    held = proc.Lock.acquire(paths.lock_file(home))
    assert scheduler.run(home, FakeClock(utc(2026, 12, 8, 16)), max_ticks=1) == 3
    assert "The scheduler is already running." in capsys.readouterr().out
    held.release()

def test_it_records_whether_it_can_read_the_password_store(home, fake_keyring):
    conn = db.connect(home)
    assert run_one_tick(home) and store.get_setting(conn, "selfcheck.password_store") == "no probe yet"
    secrets.put("probe", "token-1"); store.set_setting(conn, "probe.sha256", sha256("token-1"))
    assert run_one_tick(home) and store.get_setting(conn, "selfcheck.password_store") == "ok"
    secrets.put("probe", "something else")
    assert run_one_tick(home) and store.get_setting(conn, "selfcheck.password_store") == "cannot read the probe"
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_secrets.py tests/test_store_basics.py tests/test_scheduler_shell.py -q`
Expected: FAIL, the modules do not exist.

- [ ] **Step 3: Write the modules**

- `secrets`: on first use, `backend = keyring.get_keyring()`, and if it has a `persist` attribute set it to `"local machine"`. Any `keyring.errors.KeyringError` becomes `Unavailable`. The password never goes into a log line or an error text.
- `scheduler.run`: take `proc.Lock.acquire(paths.lock_file(home))`; if refused print `The scheduler is already running.` and return 3. Then loop: `tick()`, `sleep(1)`. `SIGINT` and `SIGTERM` end the loop after the current tick; return 0.
- `Scheduler.tick` for now: write the heartbeat when 5 seconds have passed since the last one; at the first tick and then hourly, run the self-check and store `selfcheck.at`, `selfcheck.password_store` and `selfcheck.time_zone` (the zone's key). The self-check reads `secrets.get("probe")` and compares its SHA-256 with the setting `probe.sha256`.
- The `scheduler` command calls `scheduler.run(paths.home(args.home), SystemClock())`.

- [ ] **Step 4: Run the tests, then all four checks**

- [ ] **Step 5: Commit**

```bash
git add src tests
git commit -m "feat: scheduler shell with heartbeat and lock, password store, self-check"
```

### Task 5: The keeper and `setup`

**Files:**
- Create: `src/cats_eye/keeper.py`, `setup_cmd.py`
- Modify: `src/cats_eye/cli.py` (`keeper`, `setup`)
- Test: `tests/test_keeper.py`, `test_setup_cmd.py`

**Interfaces:**
- Consumes: `store.beat`, `store.heartbeat`, `store.get_setting`, `store.set_setting`, `proc.spawn_detached`, `proc.Spawned`, `proc.Lock`, `scheduler.STALE_AFTER_S`.
- Produces: `keeper.run(home, clock, *, spawn=proc.spawn_detached, sleep=time.sleep, max_passes: int | None = None) -> int`; `keeper.START_WAIT_S = 30`; `keeper.STAY_EVERY_S = 60`.
- Produces: the settings `keeper.mode` (`"exits"` or `"stays"`) and `keeper.problem` (a plain sentence, absent when healthy).
- Produces: `setup_cmd.TASK_NAME = "cats-eye keep-alive"`; `setup_cmd.text(python: str, home: Path, account: str) -> str`.

- [ ] **Step 1: Write the failing tests**

```python
NOW = utc(2026, 12, 8, 16)

def started(home, clk, *, left=True, beats=True):
    """A stand-in for spawn_detached. It records its calls in .calls, returns Spawned(4242, left),
    and when beats is true writes a scheduler heartbeat at clk.now(), as a real scheduler would."""

def test_a_healthy_scheduler_is_left_alone(home):
    clk = FakeClock(NOW); conn = db.connect(home); store.beat(conn, "scheduler", 1, NOW)
    spawn = started(home, clk)
    assert keeper.run(home, clk, spawn=spawn) == 0
    assert spawn.calls == [] and store.heartbeat(conn, "keeper").beat_at == NOW

def test_a_missing_scheduler_is_started(home):
    clk = FakeClock(NOW); spawn = started(home, clk)
    assert keeper.run(home, clk, spawn=spawn, sleep=no_sleep) == 0
    assert spawn.calls == [([sys.executable, "-m", "cats_eye", "--home", str(home), "scheduler"],
                            paths.logs_dir(home) / "scheduler.out")]
    assert store.get_setting(db.connect(home), "keeper.mode") == "exits"

def test_a_stale_heartbeat_counts_as_missing(home):
    clk = FakeClock(NOW); store.beat(db.connect(home), "scheduler", 1, NOW - timedelta(seconds=60))
    spawn = started(home, clk); keeper.run(home, clk, spawn=spawn, sleep=no_sleep)
    assert len(spawn.calls) == 1

def test_it_stays_when_windows_would_not_let_the_scheduler_leave(home):
    clk = FakeClock(NOW); conn = db.connect(home); spawn = started(home, clk, left=False); sleeps = []
    def sleep(seconds):                       # time passes, and the scheduler it started keeps beating
        sleeps.append(seconds); clk.advance(seconds=seconds); store.beat(conn, "scheduler", 4242, clk.now())
    keeper.run(home, clk, spawn=spawn, sleep=sleep, max_passes=3)
    assert store.get_setting(conn, "keeper.mode") == "stays"
    assert sleeps == [60, 60] and len(spawn.calls) == 1

def test_a_scheduler_that_never_beats_is_a_problem_and_a_later_healthy_pass_clears_it(home):
    clk = FakeClock(NOW); conn = db.connect(home)
    keeper.run(home, clk, spawn=started(home, clk, beats=False), sleep=lambda s: clk.advance(seconds=s))
    assert store.get_setting(conn, "keeper.problem") == "the scheduler did not start"
    store.beat(conn, "scheduler", 1, clk.now()); keeper.run(home, clk, spawn=started(home, clk))
    assert store.get_setting(conn, "keeper.problem") is None

def test_a_scheduler_that_holds_the_lock_but_does_not_beat_is_not_started_twice(home):
    clk = FakeClock(NOW); held = proc.Lock.acquire(paths.lock_file(home)); spawn = started(home, clk)
    keeper.run(home, clk, spawn=spawn)
    assert spawn.calls == []
    assert store.get_setting(db.connect(home), "keeper.problem") == "the scheduler is running but not responding"
    held.release()

# test_setup_cmd.py
def test_the_command_names_everything_itself():
    text = setup_cmd.text(r"C:\cats\.venv\Scripts\python.exe", Path(r"C:\Users\pat\AppData\Local\cats-eye"), r"OFFICE\pat")
    assert "$env:" not in text and "~" not in text
    for piece in (r"-Execute 'C:\cats\.venv\Scripts\python.exe'",
                  r'''-Argument '-m cats_eye --home "C:\Users\pat\AppData\Local\cats-eye" keeper' ''',
                  r"-UserName 'OFFICE\pat'", "-TaskName 'cats-eye keep-alive'",
                  "-ExecutionTimeLimit ([TimeSpan]::Zero)", "-MultipleInstances IgnoreNew",
                  "$every.StartBoundary = (Get-Date '00:00').ToString('s')"):
        assert piece.strip() in text

def test_a_quote_in_a_path_is_doubled():
    assert r"'C:\o''brien\python.exe'" in setup_cmd.text(r"C:\o'brien\python.exe", Path(r"C:\data"), r"OFFICE\pat")
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_keeper.py tests/test_setup_cmd.py -q`
Expected: FAIL, the modules do not exist.

- [ ] **Step 3: Write `keeper.run`**

One pass:

1. Write the `keeper` heartbeat.
2. If the scheduler's heartbeat is younger than 60 seconds: clear `keeper.problem`; the pass is done.
3. Otherwise try the lock. If it is held, set `keeper.problem` to `the scheduler is running but not responding`; the pass is done. If it was free, release it.
4. Call `spawn([sys.executable, "-m", "cats_eye", "--home", str(home), "scheduler"], logs/scheduler.out)`.
5. Wait up to 30 seconds, in 1-second sleeps, for a heartbeat written at or after the spawn. If none comes, set `keeper.problem` to `the scheduler did not start`.

A heartbeat is fresh while it is less than 60 seconds old.

After a pass that spawned with `left_parent_group=False`, set `keeper.mode` to `stays` and repeat a pass every 60 seconds forever (`max_passes` ends it in tests). In every other case set `keeper.mode` to `exits` and return 0 after one pass.

- [ ] **Step 4: Write `setup_cmd.text`**, returning exactly this with the three values filled in and single quotes doubled:

```powershell
# cats-eye keep-alive. Paste into a PowerShell window opened with "Run as administrator".
$action = New-ScheduledTaskAction -Execute '<python>' -Argument '-m cats_eye --home "<home>" keeper' -WorkingDirectory '<home>'
$boot = New-ScheduledTaskTrigger -AtStartup
$every = New-ScheduledTaskTrigger -Once -At '00:00' -RepetitionInterval (New-TimeSpan -Minutes 5)
$every.StartBoundary = (Get-Date '00:00').ToString('s')
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$cred = Get-Credential -UserName '<account>' -Message 'Password of the account that runs the jobs'
Register-ScheduledTask -TaskName 'cats-eye keep-alive' -Action $action -Trigger $boot, $every -Settings $settings -User $cred.UserName -Password $cred.GetNetworkCredential().Password -RunLevel Limited -Force
(Get-ScheduledTask -TaskName 'cats-eye keep-alive').Triggers | ForEach-Object { $_.StartBoundary }
```

The `StartBoundary` line is what keeps the start time on the local clock: without it PowerShell stores the time in UTC and it drifts when the clocks change. The last line prints the stored times so the owner can see there is no `Z` and no offset.

The `setup` command prints this on Windows, with `sys.executable`, the data folder and `%USERDOMAIN%\%USERNAME%`. On any other system it prints `The keep-alive is set up on Windows only for now. Here, start the scheduler yourself: <python> -m cats_eye scheduler` and returns 0.

- [ ] **Step 5: Run the tests, then all four checks**

- [ ] **Step 6: Commit**

```bash
git add src tests
git commit -m "feat: keeper pass and the keep-alive setup command"
```

### Task 6: `doctor`, first checks

**Files:**
- Create: `src/cats_eye/doctor.py`
- Modify: `src/cats_eye/cli.py` (`doctor`)
- Test: `tests/test_doctor.py`

**Interfaces:**
- Consumes: `store.heartbeat`, `store.get_setting`, `store.set_setting`, `secrets`, `setup_cmd.TASK_NAME`, `clock.local_zone`, `scheduler.STALE_AFTER_S`.
- Produces: `Result(level: Literal["ok", "warn", "fail"], text: str)`; `doctor.checks(home, clock, *, tz: tzinfo | None = None) -> list[Result]` (the PC's own zone when not given); `doctor.check_task(xml: str | None, python: str, home: Path) -> list[Result]`. The command prints one line per result (`ok`, `WARN` or `FAIL`, then the text) and returns 1 when any result failed.

- [ ] **Step 1: Write the failing tests**

```python
GOOD = task_xml(start="2026-12-08T00:00:00", logon="Password", limit="PT0S", enabled="true",
                command=r"C:\cats\.venv\Scripts\python.exe",
                arguments=r'-m cats_eye --home "C:\data\cats-eye" keeper')
ARGS = (r"C:\cats\.venv\Scripts\python.exe", Path(r"C:\data\cats-eye"))

def levels(results): return [r.level for r in results]

def test_a_good_task_passes():
    assert set(levels(doctor.check_task(GOOD, *ARGS))) == {"ok"}

@pytest.mark.parametrize("change, level, words", [
    (dict(start="2026-12-08T08:00:00Z"), "fail", "pinned to UTC"),
    (dict(start="2026-12-08T00:00:00-08:00"), "fail", "pinned to UTC"),
    (dict(logon="InteractiveToken"), "fail", "only runs while someone is logged on"),
    (dict(limit="PT72H"), "fail", "would be stopped after"),
    (dict(enabled="false"), "fail", "is switched off"),
    (dict(command=r"C:\other\python.exe"), "warn", "starts a different Python"),
])
def test_what_is_wrong_with_the_task(change, level, words):
    results = doctor.check_task(task_xml(**change), *ARGS)
    assert any(r.level == level and words in r.text for r in results)

def test_no_task_at_all():
    (only,) = doctor.check_task(None, *ARGS)
    assert only.level == "fail" and "python -m cats_eye setup" in only.text

def test_the_first_run_on_a_fresh_folder(home, fake_keyring):
    results = doctor.checks(home, FakeClock(utc(2026, 12, 8, 16)))
    level = {r.text.split(":")[0]: r.level for r in results}
    assert [level[name] for name in ("Python", "Data folder", "Database", "Time zone")] == ["ok"] * 4
    assert level["Scheduler"] == "fail"                          # nothing has started it yet
    assert fake_keyring.stored[("cats-eye", "probe")]            # it left a probe for the scheduler to read

def test_it_reports_what_the_scheduler_recorded(home, fake_keyring):
    conn = db.connect(home)
    store.beat(conn, "scheduler", 7, utc(2026, 12, 8, 16)); store.set_setting(conn, "selfcheck.password_store", "ok")
    store.beat(conn, "keeper", 8, utc(2026, 12, 8, 15, 58)); store.set_setting(conn, "keeper.mode", "stays")
    text = "\n".join(r.text for r in doctor.checks(home, FakeClock(utc(2026, 12, 8, 16)), tz=ZoneInfo("America/Los_Angeles")))
    assert "Scheduler: running since Tue Dec 8, 8:00 AM" in text and "read by the scheduler: ok" in text
    assert "Keep-alive: checked in 2m ago, and it stays running" in text
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_doctor.py -q`
Expected: FAIL, `doctor` does not exist.

- [ ] **Step 3: Write the checks**, in this order

Each result's text starts with what was checked and a colon: `Python:`, `Data folder:`, `Database:`, `Time zone:`, `Scheduler:`, `Keep-alive:`, `Keep-alive task:`, `Password store:`. A scheduler that is not running is a failure.

1. Python is 3.12 or newer; show `sys.executable`.
2. Windows only: Python is signed. Run `powershell.exe -NoProfile -Command "(Get-AuthenticodeSignature -LiteralPath '<sys.executable>').Status"`; anything but `Valid` fails with "this Python is not signed, so the PC may block it; use the python.exe inside the virtual environment".
3. The data folder can be written. Warn when it is inside the folder named by the `OneDrive` environment value.
4. The database opens.
5. The time zone is known; show its name.
6. The scheduler: running since when, or not running.
7. The keeper: how long since it checked in, and whether it exits or stays running.
8. Windows only: the keep-alive task. Read it with `schtasks /Query /TN "cats-eye keep-alive" /XML`, decode the output with the console's code page, drop the `<?xml ...?>` line before parsing, and pass it to `check_task`. A non-zero exit means no task.
9. The password store: show the backend's name; store a fresh random probe (`secrets.put("probe", token)` and the setting `probe.sha256`); show the scheduler's last `selfcheck.password_store` as "read by the scheduler: ...".

- [ ] **Step 4: Run the tests, then all four checks**

- [ ] **Step 5: Commit**

```bash
git add src tests
git commit -m "feat: doctor checks for Python, the data folder, the keep-alive and the password store"
```

### Owner checkpoint 1: the keep-alive on the target PC

This confirms spec section 15, items 1, 3 and 4, and the keeper's two ways of working, before anything is built on them. The owner does it on the target PC after pull request 1 is merged.

1. Clone the repository, then `py -V:3.13 -m venv .venv` and `.venv\Scripts\python.exe -m pip install -e ".[dev]"`.
2. `.venv\Scripts\python.exe -m pytest -q`. Expected: all pass, including the Windows-only test.
3. `.venv\Scripts\python.exe -m cats_eye doctor`. Expected: Python is signed; the task does not exist yet.
4. `.venv\Scripts\python.exe -m cats_eye setup`, and paste what it prints into an elevated PowerShell window. Expected: two start times, the second with no `Z` and no offset.
5. Restart the PC. Wait 10 minutes without logging on, then log on and run `doctor`.

Expected after the restart: the scheduler has been running since a minute or two after the start; the keeper checked in within the last 5 minutes; `read by the scheduler: ok`; no failures. Note whether the keeper "exits" or "stays running". Either is fine.

**Stop and decide with the owner if** the scheduler is not running after the restart, or `read by the scheduler` is not `ok`. The second would mean the password store cannot be read with nobody logged on, which changes spec section 11.

---

## Pull request 2: the rules

### Task 7: The model and the jobs file

**Files:**
- Create: `src/cats_eye/model.py`, `jobsfile.py`
- Create: `tests/builders.py`
- Test: `tests/test_jobsfile.py`

**Interfaces:**
- Produces, `model` (all frozen dataclasses):

```python
class RunState(StrEnum):
    WAITING_CHECK = "waiting_check"; WAITING_TURN = "waiting_turn"; RUNNING = "running"; RETRYING = "retrying"
    SUCCEEDED = "succeeded"; NOT_YET = "not_yet"; FAILED = "failed"; TIMED_OUT = "timed_out"
    STOPPED = "stopped"; SKIPPED = "skipped"; MISSED = "missed"; INTERRUPTED = "interrupted"
ACTIVE = frozenset({RunState.WAITING_CHECK, RunState.WAITING_TURN, RunState.RUNNING, RunState.RETRYING})
WORDS: dict[RunState, str]          # "waiting for a check", "waiting its turn", "running", "trying again", ...
ALL_DAYS = frozenset(range(7))      # 0 is Monday
EVENTS = frozenset({"failed", "interrupted", "late", "check"})

At(times: tuple[time, ...], days: frozenset[int] = ALL_DAYS)
Every(minutes: int, start: time = time(0, 0), days: frozenset[int] = ALL_DAYS, until_success: bool = False)
After(job: str, either_way: bool = False)
Check(command: str, every_s: int = 300, up_to_s: int = 2700, then: str = "run")      # then: "run" | "skip"
Job(key: str, name: str, command: str, folder: str, on: bool = True, env: Mapping[str, str] = {},
    start: At | Every | After | None = None, shares: tuple[str, ...] = (), waits_for: Check | None = None,
    not_yet: frozenset[int] = frozenset(), tries: int = 0, retry_wait_s: int = 0,
    too_long_s: int | None = None, if_missed_s: int = 14400, late_start_s: int = 3600,
    if_interrupted: str = "leave", email: frozenset[str] = EVENTS, usual_length_s: int | None = None,
    on_since: datetime | None = None)                                                # if_interrupted: "leave" | "run_again"
Run(id: int, job_key: str, origin: str, due_at: datetime, state: RunState, created_at: datetime,
    slot: datetime | None = None, reason: str | None = None, parent_run_id: int | None = None,
    with_followers: bool = True, followers_done: bool = False, started_at: datetime | None = None,
    ended_at: datetime | None = None, tries_used: int = 0, check_next_at: datetime | None = None,
    check_deadline: datetime | None = None, retry_at: datetime | None = None, stop_requested: bool = False,
    late_alerted: bool = False, rerun_after_interrupt: bool = False, beat_at: datetime | None = None)
                                                                                     # origin: "schedule" | "after" | "manual"
Try(id: int, run_id: int, number: int, started_at: datetime, ended_at: datetime | None,
    exit_code: int | None, result: str | None, output: str)
Change(id: int, job_key: str, kind: str, slot: datetime | None, new_due_at: datetime | None,
       expires_at: datetime, used: bool = False)                                     # kind: "skip" | "move"
State(jobs: Mapping[str, Job], runs: tuple[Run, ...], changes: tuple[Change, ...],
      scheduled_through: datetime, awake_since: datetime)
Request(kind: str, job_key: str | None = None, args: Mapping[str, Any] = {})
StartTry(run_id: int); AskCheck(run_id: int); Alert(kind: str, run_id: int, job_key: str, not_run_after: int = 0)
Effect = StartTry | AskCheck | Alert
JobsFile(jobs: Mapping[str, Job], shared: Mapping[str, str | None])
```

- Produces, `jobsfile`: `parse(text: str) -> JobsFile`; `dump(file: JobsFile) -> str`; `from_dict(data: Mapping) -> JobsFile`; `to_dict(file: JobsFile) -> dict`; `job_to_dict(job) -> dict`; `job_from_dict(key, data) -> Job`; `Problems(Exception)` with `.problems: list[str]`.
- Produces, `tests/builders.py` (the `World` class is added in Task 9): `job(key, **settings) -> Job` (name defaults to the key with a capital, command `"true"`, folder `"."`); `at(*times: str, days: str = "") -> At`; `every(text: str, *, start: str = "00:00", until_success: bool = False) -> Every`; `after(key: str, either_way: bool = False) -> After`.

The jobs file. `dump` writes only settings that differ from their default, in this order, with `env`, `start`, `waits_for` and `if_fails` as inline tables:

| In the file | Meaning | Default |
|---|---|---|
| `[shared.<key>]`, optional `name` | a shared thing | |
| `[jobs.<key>]` | key: lowercase letters, digits and hyphens | |
| `name` | unique, ignoring case | required |
| `command`, `folder` | | required |
| `on` | | `true` |
| `env = { KEY = "value" }` | plain values added to the environment | none |
| `start = { at = ["05:30"], days = ["mon"] }` | 24-hour `HH:MM`; days `mon` to `sun` | every day |
| `start = { every = "6h", from = "00:00", days = [...], until_success = true }` | whole minutes, 1 minute to 24 hours | from midnight |
| `start = { after = "<key>", only_if = "succeeded" }` | or `only_if = "either_way"` | `succeeded` |
| no `start` | runs by hand only | |
| `shares = ["bi-token"]` | each must be declared under `[shared]` | none |
| `waits_for = { command = "...", every = "5m", up_to = "45m", then = "run" }` | `then` is `run` or `skip` | as shown |
| `not_yet = [75]` | exit codes 1 to 255 | none |
| `if_fails = { tries = 1, wait = "5m" }` | `wait` is required when `tries` is above 0 | no retries |
| `too_long`, `if_missed`, `late_start`, `usual_length` | durations | none, `4h`, `1h`, none |
| `if_interrupted` | `leave` or `run_again` | `leave` |
| `email = ["failed", "interrupted", "late", "check"]` | which events email | all four |

- [ ] **Step 1: Write the failing tests**

```python
EXAMPLE = '''...the jobs file from spec section 13, word for word...'''

def test_the_spec_example_parses():
    f = jobsfile.parse(EXAMPLE)
    assert list(f.jobs) == ["warehouse-build", "dashboard-refresh", "vendor-download", "vendor-load"]
    assert f.shared == {"bi-token": None}
    build, refresh, download, load = f.jobs.values()
    assert build.start == At((time(5, 30),), frozenset({0, 1, 2, 3, 4})) and build.too_long_s == 7200
    assert build.folder == r"C:\work\warehouse"
    assert refresh.waits_for == Check("python check_server_build.py", 300, 2700, "run")
    assert (refresh.shares, refresh.tries, refresh.retry_wait_s) == (("bi-token",), 1, 300)
    assert download.start == Every(360, time(0, 0), ALL_DAYS, True) and download.not_yet == frozenset({75})
    assert load.start == After("vendor-download", False)

@pytest.mark.parametrize("name, folder", [("Bob's \"big\" job", r"C:\it's here\x"), ("Señal diaria", "/srv/día")])
def test_what_is_written_reads_back_the_same(name, folder):
    f = jobsfile.parse(EXAMPLE)
    odd = replace(f.jobs["vendor-load"], name=name, folder=folder, env={"A": 'q"uote', "B": "back\\slash"})
    f = JobsFile({**f.jobs, "vendor-load": odd}, f.shared)
    assert jobsfile.parse(jobsfile.dump(f)) == f
    assert jobsfile.from_dict(json.loads(json.dumps(jobsfile.to_dict(f)))) == f

def test_defaults_are_not_written():
    assert "if_missed" not in jobsfile.dump(jobsfile.parse(EXAMPLE))

@pytest.mark.parametrize("change, problem", [
    (('shares = ["bi-token"]', 'shars = ["bi-token"]'), 'dashboard-refresh: "shars" is not a setting'),
    (('shares = ["bi-token"]', 'shares = ["bi-tokn"]'), 'dashboard-refresh: "bi-tokn" is not declared under [shared]'),
    (('after = "vendor-download"', 'after = "vendor-dwnload"'), 'vendor-load: it starts after "vendor-dwnload", which is not a job'),
    (('at = ["05:30"]', 'at = ["25:00"]'), 'warehouse-build: "25:00" is not a time; use HH:MM from 00:00 to 23:59'),
    (('"mon", "tue"', '"monday", "tue"'), 'warehouse-build: "monday" is not a day; use mon tue wed thu fri sat sun'),
    (('every = "6h"', 'every = "90s"'), "vendor-download: every must be whole minutes, from 1m to 24h"),
    (('at = ["08:45"]', 'at = ["08:45"], every = "1h"'), "dashboard-refresh: start needs exactly one of at, every, after"),
    (('at = ["08:45"]', 'at = ["08:45"], until_success = true'), "dashboard-refresh: until_success only works with every"),
    (("not_yet = [75]", "not_yet = [0]"), 'vendor-download: 0 cannot be a "not yet" code, because 0 means success'),
    (('tries = 1, wait = "5m"', "tries = 1"), "dashboard-refresh: if_fails needs wait when tries is above 0"),
    (('name = "Vendor load"', 'name = "vendor download"'), '"Vendor download" is the name of two jobs: vendor-download, vendor-load'),
    (('command = "python load_return_file.py"\n', ""), "vendor-load: command is missing"),
])
def test_a_mistake_is_named(change, problem):
    with pytest.raises(jobsfile.Problems) as found:
        jobsfile.parse(EXAMPLE.replace(*change))
    assert problem in found.value.problems

def test_every_problem_is_reported_at_once():
    bad = EXAMPLE.replace('shares = ["bi-token"]', 'shars = ["x"]').replace("not_yet = [75]", "not_yet = [0]")
    with pytest.raises(jobsfile.Problems) as found:
        jobsfile.parse(bad)
    assert len(found.value.problems) == 2

def test_a_chain_may_not_loop():
    looped = EXAMPLE.replace('start = { every = "6h", until_success = true }', 'start = { after = "vendor-load" }')
    with pytest.raises(jobsfile.Problems) as found:
        jobsfile.parse(looped)
    assert "the chain vendor-download, vendor-load loops back on itself" in found.value.problems

def test_text_that_is_not_toml_says_where():
    with pytest.raises(jobsfile.Problems) as found:
        jobsfile.parse("[jobs.a\nname = 1")
    assert found.value.problems[0].startswith("line 1")
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_jobsfile.py -q`
Expected: FAIL, the modules do not exist.

- [ ] **Step 3: Write `model.py` and `jobsfile.py`**

`parse` is `tomllib.loads` then `from_dict`. `from_dict` collects every problem before raising. `dump` writes TOML by hand, since the shape is fixed: a string is written as a literal `'...'` when it has no single quote and no control character, otherwise as a basic string with `\\`, `\"` and control characters escaped. `job_to_dict` leaves `on_since` out.

- [ ] **Step 4: Run the tests, then all four checks**

- [ ] **Step 5: Commit**

```bash
git add src tests
git commit -m "feat: the model and the jobs file, with every mistake named"
```

### Task 8: Local times and daylight saving

**Files:**
- Create: `src/cats_eye/times.py`
- Modify: `tests/builders.py`
- Test: `tests/test_times.py`

**Interfaces:**
- Consumes: `Job`, `At`, `Every`.
- Produces: `local_to_utc(day: date, t: time, tz: tzinfo) -> datetime`; `slots(job: Job, after: datetime, until: datetime, tz: tzinfo) -> list[datetime]` (the job's rule times in `(after, until]`, in UTC, sorted, no repeats; empty for a job with no time rule); `next_slot(job: Job, after: datetime, tz: tzinfo, days_ahead: int = 8) -> datetime | None`; `local_day(moment: datetime, tz: tzinfo) -> date`; `day_bounds(day: date, tz: tzinfo) -> tuple[datetime, datetime]`.
- Produces, `tests/builders.py`: `LA = ZoneInfo("America/Los_Angeles")`; `TUE = date(2026, 12, 8)`; `WED = date(2026, 12, 9)`; `local(h, m=0, s=0, *, day=TUE, tz=LA) -> datetime` (that local clock time, as UTC).

- [ ] **Step 1: Write the failing tests**

```python
LA, SYDNEY = ZoneInfo("America/Los_Angeles"), ZoneInfo("Australia/Sydney")

@pytest.mark.parametrize("tz, day, t, expected", [
    (LA, date(2026, 12, 8), time(8, 45), "2026-12-08T16:45:00Z"),      # winter
    (LA, date(2027, 7, 1), time(8, 45), "2027-07-01T15:45:00Z"),       # summer: still 8:45 on the wall
    (LA, date(2027, 3, 14), time(1, 59), "2027-03-14T09:59:00Z"),      # the minute before clocks go forward
    (LA, date(2027, 3, 14), time(2, 30), "2027-03-14T10:00:00Z"),      # does not exist: the next minute that does, 3:00
    (LA, date(2027, 11, 7), time(1, 30), "2027-11-07T08:30:00Z"),      # happens twice: the first time
    (SYDNEY, date(2027, 10, 3), time(2, 30), "2027-10-02T16:00:00Z"),  # southern: does not exist
    (SYDNEY, date(2027, 4, 4), time(2, 30), "2027-04-03T15:30:00Z"),   # southern: happens twice, the first time
])
def test_local_clock_time(tz, day, t, expected):
    assert clock.to_text(times.local_to_utc(day, t, tz)) == expected

def test_a_time_on_its_days_only():
    weekdays = job("build", start=at("05:30", days="mon tue wed thu fri"))
    week = times.slots(weekdays, local(0, day=date(2026, 12, 7)), local(0, day=date(2026, 12, 14)), LA)
    assert [times.local_day(s, LA).isoformat() for s in week] == [f"2026-12-{d:02}" for d in (7, 8, 9, 10, 11)]

def test_every_6_hours_means_midnight_6_noon_and_6():
    look = job("look", start=every("6h"))
    assert times.slots(look, local(0) - timedelta(seconds=1), local(23, 59), LA) == [local(0), local(6), local(12), local(18)]

def test_a_repeat_starts_again_each_day_from_its_time():
    look = job("look", start=every("5h", start="07:00"))
    assert times.slots(look, local(0), local(23, 59, day=WED), LA) == [
        local(7), local(12), local(17), local(22), local(7, day=WED), local(12, day=WED), local(17, day=WED), local(22, day=WED)]

def test_the_window_excludes_its_start_and_includes_its_end():
    build = job("build", start=at("08:45"))
    assert times.slots(build, local(8, 45), local(9), LA) == []
    assert times.slots(build, local(8, 44), local(8, 45), LA) == [local(8, 45)]

def test_a_repeat_runs_once_through_the_missing_hour():
    look = job("look", start=every("30m"))
    got = times.slots(look, clock.utc(2027, 3, 14, 9, 30), clock.utc(2027, 3, 14, 10, 30), LA)
    assert got == [clock.utc(2027, 3, 14, 10, 0), clock.utc(2027, 3, 14, 10, 30)]

def test_a_repeat_runs_once_through_the_repeated_hour():
    look = job("look", start=every("30m"))
    got = times.slots(look, clock.utc(2027, 11, 7, 8, 0), clock.utc(2027, 11, 7, 10, 0), LA)
    assert got == [clock.utc(2027, 11, 7, 8, 30), clock.utc(2027, 11, 7, 10, 0)]

def test_next_slot():
    build = job("build", start=at("08:45", days="mon"))
    assert times.next_slot(build, local(9), LA) == local(8, 45, day=date(2026, 12, 14))
    assert times.next_slot(job("load", start=after("build")), local(9), LA) is None
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_times.py -q`
Expected: FAIL, `times` does not exist.

- [ ] **Step 3: Write `times.py`**

`local_to_utc`: attach the zone to the plain local time with `fold=0` (the first of two) and convert to UTC and back. If the result is a different wall time, the time does not exist: add one minute and try again. `slots` works a local day at a time, turns each of the rule's wall times into UTC with `local_to_utc`, and drops repeats. A repeat's times are `start`, `start + minutes`, and so on while still inside that local day.

- [ ] **Step 4: Run the tests, then all four checks**

- [ ] **Step 5: Commit**

```bash
git add src tests
git commit -m "feat: local clock times, both daylight-saving changes, due times"
```

### Task 9: Rules: due runs, one-day changes and catch-up

**Files:**
- Create: `src/cats_eye/rules.py`
- Modify: `tests/builders.py` (the `World`)
- Test: `tests/test_rules_due.py`

**Interfaces:**
- Consumes: `model`, `times.slots`, `times.next_slot`, `times.local_day`, `times.day_bounds`, `times.local_to_utc`.
- Produces: `rules.tick(state: State, now: datetime, tz: tzinfo) -> tuple[State, list[Effect]]`; `rules.next_time(state: State, now: datetime, tz: tzinfo) -> datetime | None` (the earliest later moment at which `tick` could do something by itself); `rules.request(state: State, req: Request, now: datetime, tz: tzinfo, *, live: bool) -> tuple[State, str | None]` (the second value is the reason for a refusal); `rules.finish_try(run: Run, job: Job, now: datetime, *, exit_code: int | None, timed_out: bool = False, stopped: bool = False) -> Run`; `rules.check_result(state: State, run_id: int, passed: bool, now: datetime) -> State`. This task writes phases 3 and 7 (turns, with nothing shared yet), `next_time` for rule times and moves, the requests `skip` and `move`, and `finish_try` for exit code 0.
- Produces, `tests/builders.py`, `World(*jobs, start: datetime, tz=LA)`: a test driver on the pure functions, playing the runners and the checks.
  - `.to(when)`: tick at each `rules.next_time` up to `when`, then at `when`.
  - `.down_until(when)`: one tick at `when` with nothing in between, and `awake_since = when`.
  - `.finish(job_key, exit_code=0, *, timed_out=False, stopped=False)`: end the job's running try now with `rules.finish_try`, then tick.
  - `.check(job_key, passed)`: `rules.check_result`, then tick.
  - `.request(kind, job_key=None, **args) -> str | None`: `rules.request` with `live=True`, then tick.
  - `.load(*jobs) -> str | None`: the `load_jobs` request.
  - `.runner_dies(job_key)`: stop the heartbeat of that job's run until it starts another try. Otherwise the World sets `beat_at = now` on every running run before each tick.
  - `.run(job_key) -> Run` (the latest), `.runs(job_key) -> list[Run]` (by due time), `.states() -> dict[str, str]`, `.effects: list[Effect]`, `.state`, `.now`.
  - At the start, `scheduled_through` and `awake_since` are `start`, and a job with no `on_since` gets one a day before `start`.
  - It remembers jobs that were removed, so their running tries can still be ended.
  - New runs get ids -1, -2, and so on, counting down.

- [ ] **Step 1: Write the failing tests**

```python
def test_it_starts_at_its_time():
    w = World(job("build", start=at("08:45")), start=local(8))
    w.to(local(8, 44)); assert w.runs("build") == []
    w.to(local(8, 45)); r = w.run("build")
    assert (r.state, r.origin, r.due_at, r.slot, r.tries_used) == ("running", "schedule", local(8, 45), local(8, 45), 1)
    assert w.effects == [StartTry(r.id)]

def test_not_on_other_days():                               # 2026-12-08 is a Tuesday
    w = World(job("build", start=at("08:45", days="mon")), start=local(0))
    w.to(local(23, 59)); assert w.runs("build") == []

def test_a_job_never_overlaps_its_own_earlier_run():
    w = World(job("look", start=every("1h")), job("load", start=after("look")), start=local(8, 59))
    w.to(local(10))                                         # the 9:00 run is still running at 10:00
    first, second = w.runs("look")
    assert (first.state, second.state, second.reason) == ("running", "skipped", "its earlier run had not finished")
    assert w.runs("load") == [] and not any(isinstance(e, Alert) for e in w.effects)

def test_times_from_before_it_was_turned_on_do_not_count():
    w = World(replace(job("build", start=at("08:45")), on_since=local(9)), start=local(8))
    w.to(local(23, 59)); assert w.runs("build") == []
    w.to(local(8, 45, day=WED)); assert w.run("build").state == "running"

def test_a_job_that_is_off_does_not_start():
    w = World(job("build", start=at("08:45"), on=False), start=local(8))
    w.to(local(23, 59)); assert w.runs("build") == []

def test_skip_the_next_run():
    w = World(job("build", start=at("08:45")), start=local(8))
    assert w.request("skip", "build") is None
    w.to(local(8, 45)); r = w.run("build")
    assert (r.state, r.reason) == ("skipped", "skipped by the owner")
    w.to(local(8, 45, day=WED)); assert w.run("build").state == "running"

def test_move_todays_run_only():
    w = World(job("build", start=at("08:45")), start=local(8))
    assert w.request("move", "build", to="10:30") is None
    w.to(local(10, 29)); assert w.runs("build") == []
    w.to(local(10, 30)); r = w.run("build")
    assert (r.slot, r.due_at, r.state) == (local(8, 45), local(10, 30), "running")
    w.finish("build"); w.to(local(8, 45, day=WED))
    assert w.run("build").due_at == local(8, 45, day=WED)

@pytest.mark.parametrize("key, when, to, reason", [
    ("build", local(8), "07:00", "that time has already passed"),
    ("build", local(9), "10:30", "it has no run left today"),
    ("load", local(8), "10:30", "it starts after another job, so it has no time of its own"),
    ("hand", local(8), "10:30", "it only runs by hand"),
])
def test_a_move_that_cannot_be_done(key, when, to, reason):
    w = World(job("build", start=at("08:45")), job("load", start=after("build")), job("hand"), start=when)
    assert w.request("move", key, to=to) == reason

def test_after_downtime_only_the_latest_run_starts():
    w = World(job("look", start=every("1h")), start=local(5, 30))
    w.down_until(local(9, 10))
    assert [(r.due_at, r.state) for r in w.runs("look")] == [
        (local(6), "missed"), (local(7), "missed"), (local(8), "missed"), (local(9), "running")]
    assert w.runs("look")[0].reason == "cats-eye was not running"

@pytest.mark.parametrize("back_at, state", [((9, 30), "running"), ((9, 31), "missed")])
def test_catch_up_within_4_hours(back_at, state):
    w = World(job("build", start=at("05:30")), start=local(5))
    w.down_until(local(*back_at)); assert w.run("build").state == state

def test_a_moved_run_is_not_started_twice():
    w = World(job("build", start=at("08:45")), start=local(8))
    w.request("move", "build", to="08:15"); w.to(local(8, 15)); w.finish("build"); w.to(local(9))
    assert len(w.runs("build")) == 1
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_rules_due.py -q`
Expected: FAIL, `rules` does not exist.

- [ ] **Step 3: Write phase 3, due runs**

For each job that is on and starts at a time or on a repeat, take `times.slots(job, scheduled_through, now, tz)` and keep those later than `job.on_since` that no run already has as its `slot`. Then:

- A slot with an unused `move` change is left out here. The change makes a run when `now >= new_due_at`, with that `slot` and `due_at = new_due_at`, and is marked used.
- A slot with an unused `skip` change makes a run that is skipped, reason `skipped by the owner`, and the change is marked used.
- Of what is left for a job in one pass, every run but the latest is missed, reason `cats-eye was not running`, with `followers_done=True`. The latest is missed, same reason, when `now - due_at > if_missed_s`; its `followers_done` stays `False`.
- Otherwise, if the job has a run in `ACTIVE`, the new run is skipped, reason `its earlier run had not finished`, with `followers_done=True`.
- Otherwise the new run waits for its check when the job has one (`check_next_at = now`, `check_deadline = now + up_to_s`), and waits its turn when it has none.
- A run that ends as it is made gets `ended_at = now`.
- Changes whose `expires_at` has passed are dropped.

Phase 7 for now starts every run waiting its turn: state running, `started_at` if not set, `tries_used + 1`, `beat_at = now`, and a `StartTry`.

- [ ] **Step 4: Write the `skip` and `move` requests**

- `skip`: for a time or a repeat, the change's `slot` is `times.next_slot(job, now, tz)` and it expires one day after that. For a job that starts after another, `slot` is `None` and it expires at the end of the local day. A job with no start rule is refused: `it only runs by hand`.
- `move`: args `to` (`HH:MM`, today) and optionally `from`. The slot is the job's next rule time today, or the one matching `from`. Refusals are the four in the test. It expires at the end of the local day and replaces an earlier move of the same slot.

- [ ] **Step 5: Run the tests, then all four checks**

- [ ] **Step 6: Commit**

```bash
git add src tests
git commit -m "feat: rules for due runs, skip, move and catch-up"
```

### Task 10: Rules: checks, turns, retries, late starts, stops and interrupted runs

**Files:**
- Modify: `src/cats_eye/rules.py`
- Test: `tests/test_rules_waiting.py`

**Interfaces:**
- Consumes: Task 9's `rules` and `World`.
- Produces: phases 1, 2, 5, 6, 7 (complete) and 8; `finish_try` and `check_result` complete; the `stop` request; `next_time` covering check times, retry times, late-start times and heartbeats.

- [ ] **Step 1: Write the failing tests**

```python
READY = Check("ready")                                   # every 5 minutes, for 45 minutes, then run anyway

def test_a_check_is_asked_every_5_minutes_for_45():
    w = World(job("refresh", start=at("08:45"), waits_for=READY), start=local(8))
    w.to(local(9, 29))                                   # nobody answers yes
    assert sum(isinstance(e, AskCheck) for e in w.effects) == 9      # 8:45, 8:50 ... 9:25
    assert w.run("refresh").state == "waiting_check"
    w.to(local(9, 30)); assert w.run("refresh").state == "running"

def test_when_the_time_is_up_it_can_skip_and_tell():
    w = World(job("refresh", start=at("08:45"), waits_for=Check("ready", then="skip")), start=local(8))
    w.to(local(9, 30)); r = w.run("refresh")
    assert (r.state, r.reason) == ("skipped", "its check did not pass in time")
    assert Alert("check", r.id, "refresh") in w.effects

def test_a_job_waiting_on_a_check_does_not_hold_what_it_shares():
    w = World(job("a", start=at("08:45"), shares=("token",), waits_for=READY),
              job("b", start=at("08:50"), shares=("token",)), start=local(8))
    w.to(local(8, 50)); assert w.states() == {"a": "waiting_check", "b": "running"}
    w.check("a", True); assert w.states()["a"] == "waiting_turn"

def test_turns_go_by_due_time_then_by_name():
    w = World(job("a", start=at("08:00"), shares=("token",)), job("c", start=at("08:05"), shares=("token",)),
              job("b", start=at("08:05"), shares=("token",)), start=local(7))
    w.to(local(8, 5)); assert w.states() == {"a": "running", "b": "waiting_turn", "c": "waiting_turn"}
    w.finish("a"); assert w.states() == {"a": "succeeded", "b": "running", "c": "waiting_turn"}

def test_a_later_job_cannot_jump_ahead_for_one_of_two_things():
    w = World(job("holder", start=at("08:00"), shares=("y",)), job("first", start=at("08:01"), shares=("x", "y")),
              job("later", start=at("08:02"), shares=("x",)), start=local(7))
    w.to(local(8, 2)); assert w.states() == {"holder": "running", "first": "waiting_turn", "later": "waiting_turn"}

def test_a_retry_lets_go_of_what_it_shares_while_it_waits():
    w = World(job("a", start=at("08:45"), shares=("token",), tries=1, retry_wait_s=300),
              job("b", start=at("08:46"), shares=("token",)), start=local(8))
    w.to(local(8, 46)); w.finish("a", exit_code=1)
    assert w.states() == {"a": "retrying", "b": "running"} and w.run("a").retry_at == local(8, 51)
    w.finish("b"); w.to(local(8, 51))
    assert (w.run("a").state, w.run("a").tries_used) == ("running", 2)
    w.finish("a", exit_code=1)
    assert w.run("a").state == "failed" and Alert("failed", w.run("a").id, "a") in w.effects

@pytest.mark.parametrize("ending, state", [
    (dict(exit_code=0), "succeeded"),
    (dict(exit_code=75), "not_yet"),                     # 75 is this job's "not yet" code
    (dict(exit_code=1), "retrying"),                     # one try left
    (dict(exit_code=None), "retrying"),                  # it could not start at all
    (dict(exit_code=1, timed_out=True), "timed_out"),    # never retried
    (dict(exit_code=1, stopped=True), "stopped"),        # never retried
])
def test_how_a_try_ends(ending, state):
    j = job("a", not_yet=frozenset({75}), tries=1, retry_wait_s=300)
    running = Run(1, "a", "schedule", local(8), RunState.RUNNING, local(8), started_at=local(8), tries_used=1)
    done = rules.finish_try(running, j, local(9), **ending)
    assert done.state == state and (done.ended_at is None) == (state == "retrying")

def test_a_late_start_is_told_once_and_the_job_keeps_waiting():     # 1 hour by default
    w = World(job("a", start=at("08:00"), shares=("token",)), job("b", start=at("08:05"), shares=("token",)), start=local(7))
    w.to(local(9, 4)); assert not any(isinstance(e, Alert) for e in w.effects)
    w.to(local(11))
    assert [e for e in w.effects if isinstance(e, Alert)] == [Alert("late", w.run("b").id, "b")]
    assert w.run("b").state == "waiting_turn"

def test_an_event_the_job_does_not_email_about():
    w = World(job("a", start=at("08:45"), email=frozenset({"late"})), start=local(8))
    w.to(local(8, 45)); w.finish("a", exit_code=1)
    assert not any(isinstance(e, Alert) for e in w.effects)

def test_stop_a_run_that_is_still_waiting():
    w = World(job("a", start=at("08:00"), shares=("token",)), job("b", start=at("08:05"), shares=("token",)), start=local(7))
    w.to(local(8, 5)); assert w.request("stop", "b") is None
    assert w.run("b").state == "stopped"
    assert w.request("stop", "b") == "it is not running or waiting"

def test_a_vanished_runner_means_interrupted():
    w = World(job("a", start=at("08:45")), start=local(8))
    w.to(local(8, 45)); w.runner_dies("a")
    w.to(local(8, 45, 59)); assert w.run("a").state == "running"
    w.to(local(8, 46)); r = w.run("a")
    assert r.state == "interrupted" and Alert("interrupted", r.id, "a") in w.effects

def test_run_again_if_interrupted_happens_once():
    w = World(job("a", start=at("08:45"), if_interrupted="run_again"), start=local(8))
    w.to(local(8, 45)); w.runner_dies("a"); w.to(local(8, 46))
    assert (w.run("a").state, w.run("a").tries_used) == ("running", 2)
    w.runner_dies("a"); w.to(local(8, 47)); assert w.run("a").state == "interrupted"

def test_nothing_is_judged_in_the_first_minute_after_waking():      # the PC slept for two hours
    w = World(job("a", start=at("08:45")), start=local(8))
    w.to(local(8, 45)); w.runner_dies("a"); w.down_until(local(10, 45))
    assert w.run("a").state == "running"
    w.to(local(10, 46)); assert w.run("a").state == "interrupted"
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_rules_waiting.py -q`
Expected: FAIL.

- [ ] **Step 3: Write the phases**

- **Phase 1.** As in "How the rules are called".
- **Phase 2.** A running run is interrupted when `now - beat_at >= 60` seconds and `now - awake_since >= 60` seconds. If its job says `run_again` and `rerun_after_interrupt` is `False`, it waits its turn again with `rerun_after_interrupt=True`; otherwise it becomes interrupted with `ended_at = now`. Either way an `Alert("interrupted", ...)`.
- **Phase 5.** For a run waiting for its check: at `check_deadline` or later, `then="run"` makes it wait its turn and `then="skip"` makes it skipped, reason `its check did not pass in time`, with an `Alert("check", ...)`. Otherwise at `check_next_at` or later: an `AskCheck`, and `check_next_at = now + every_s`.
- **Phase 6.** A retrying run at `retry_at` or later waits its turn.
- **Phase 7.** Go through the runs waiting their turn in order of `(due_at, job name)`. `in_use` starts as everything shared by jobs with a running run; `claimed` starts empty. A run starts when nothing it shares is in `in_use` or `claimed`, and then its things join `in_use`. A run that cannot start adds its things to `claimed`.
- **Phase 8.** A run not yet started (waiting for its check or its turn, `started_at` empty) with `now - due_at >= late_start_s` and `late_alerted` false: an `Alert("late", ...)` and `late_alerted = True`.
- **`finish_try`.** Stopped wins, then timed out, then exit code 0 (succeeded), then a "not yet" code. Anything else is retrying with `retry_at = now + retry_wait_s` while `tries_used <= tries`, and failed after that. Every ending but retrying sets `ended_at = now`.
- **`check_result`.** Passed: the run waits its turn. Not passed: no change.
- **`stop`.** Sets `stop_requested` on the job's run in `ACTIVE`. Refused with `it is not running or waiting` when there is none.
- An `Alert` is produced only when its kind is in the job's `email`.

- [ ] **Step 4: Run the tests, then all four checks**

- [ ] **Step 5: Commit**

```bash
git add src tests
git commit -m "feat: rules for checks, turns, retries, late starts, stops and interrupted runs"
```

### Task 11: Rules: the jobs after it, Run now, on and off, loading jobs

**Files:**
- Modify: `src/cats_eye/rules.py`
- Test: `tests/test_rules_after.py`

**Interfaces:**
- Consumes: Tasks 9 and 10; `jobsfile.from_dict`.
- Produces: phase 4; `rules.not_run_after(jobs: Mapping[str, Job], job_key: str, ended_as: RunState) -> int` (how many jobs down the chain will be skipped); the requests `run_now` (arg `with_followers: bool`), `on`, `off`, `load_jobs` (arg `file`, the jobs file as a dict) and `shutdown` (accepted with no change; the scheduler acts on it in Task 18).

- [ ] **Step 1: Write the failing tests**

```python
def end_as(w, key, how): ...      # drive that job's run to the given ending (see below)
def outcome(w, key, first): ...   # "starts" | "skipped" | "waits"

@pytest.mark.parametrize("ends_as, only_if_it_succeeded, either_way", [
    ("succeeded", "starts", "starts"),
    ("failed", "skipped", "starts"),
    ("timed_out", "skipped", "starts"),
    ("skipped", "skipped", "starts"),
    ("missed", "skipped", "starts"),
    ("stopped", "skipped", "skipped"),
    ("interrupted", "skipped", "skipped"),
    ("not_yet", "waits", "waits"),
])
def test_what_the_jobs_after_it_do(ends_as, only_if_it_succeeded, either_way):      # spec 6.9
    w = World(job("first", start=at("08:00"), not_yet=frozenset({75})), job("strict", start=after("first")),
              job("easy", start=after("first", either_way=True)), start=local(7))
    end_as(w, "first", ends_as)
    assert outcome(w, "strict", "first") == only_if_it_succeeded
    assert outcome(w, "easy", "first") == either_way

def test_a_following_job_is_due_when_the_earlier_run_ended():
    w = World(job("first", start=at("08:00")), job("next", start=after("first")), start=local(7))
    w.to(local(8, 42)); w.finish("first")
    assert (w.run("next").origin, w.run("next").due_at, w.run("next").parent_run_id) == ("after", local(8, 42), w.run("first").id)

def test_a_skip_travels_down_the_chain_and_the_alert_counts_it():
    w = World(job("a", start=at("08:00")), job("b", start=after("a")), job("c", start=after("b")),
              job("d", start=after("b", either_way=True)), start=local(7))
    w.to(local(8)); w.finish("a", exit_code=1)
    assert (w.run("b").state, w.run("b").reason) == ("skipped", "A failed")
    assert (w.run("c").state, w.run("c").reason) == ("skipped", "B was skipped")
    assert w.run("d").state == "running"
    assert Alert("failed", w.run("a").id, "a", not_run_after=2) in w.effects

def test_run_now_leaves_the_jobs_after_it_alone_unless_asked():
    w = World(job("a", start=at("08:00")), job("b", start=after("a")), start=local(9))
    assert w.request("run_now", "a", with_followers=False) is None
    assert (w.run("a").origin, w.run("a").state) == ("manual", "running")
    w.finish("a", exit_code=1); assert w.runs("b") == []          # not started, and not skipped either
    assert w.request("run_now", "a", with_followers=True) is None
    w.finish("a"); assert w.run("b").state == "running"

def test_run_now_is_refused_while_the_job_is_running_or_when_nothing_is_live():
    w = World(job("a", start=at("08:00")), start=local(8))
    w.to(local(8)); assert w.request("run_now", "a", with_followers=False) == "it is already running or waiting"
    _, reason = rules.request(w.state, Request("run_now", "a", {"with_followers": False}), w.now, LA, live=False)
    assert reason == "the scheduler is not running"

def test_run_now_works_on_a_job_that_is_off_and_does_not_wait_for_its_check():
    w = World(job("a", start=at("08:00"), on=False, waits_for=Check("ready")), start=local(9))
    w.request("run_now", "a", with_followers=False); assert w.run("a").state == "running"

def test_a_watcher_switches_itself_off_when_it_succeeds():        # spec 6.5
    w = World(job("download", start=every("6h", until_success=True), not_yet=frozenset({75})),
              job("load", start=after("download")), start=local(5))
    w.to(local(6)); w.finish("download", exit_code=75)
    assert w.run("download").state == "not_yet" and w.runs("load") == []
    assert not any(isinstance(e, Alert) for e in w.effects)
    w.to(local(12)); w.finish("download")
    assert w.run("load").state == "running" and w.state.jobs["download"].on is False
    w.finish("load"); w.to(local(18)); assert len(w.runs("download")) == 2

def test_a_plain_run_now_leaves_the_watcher_on():
    w = World(job("download", start=every("6h", until_success=True)), job("load", start=after("download")), start=local(5))
    w.request("run_now", "download", with_followers=False); w.finish("download")
    assert w.state.jobs["download"].on is True and w.runs("load") == []

def test_a_following_job_that_is_off_or_still_busy():
    w = World(job("a", start=every("1h")), job("off", start=after("a"), on=False), job("slow", start=after("a")), start=local(7, 59))
    w.to(local(8)); w.finish("a"); w.to(local(9)); w.finish("a")          # "slow" is still running from 8:00
    assert w.runs("off") == []
    assert [(r.state, r.reason) for r in w.runs("slow")] == [("running", None), ("skipped", "its earlier run had not finished")]

def test_skip_the_next_run_of_a_job_that_starts_after_another():
    w = World(job("a", start=at("08:00")), job("b", start=after("a")), job("c", start=after("b", either_way=True)), start=local(7))
    assert w.request("skip", "b") is None
    w.to(local(8)); w.finish("a")
    assert (w.run("b").state, w.run("b").reason) == ("skipped", "skipped by the owner") and w.run("c").state == "running"

def test_turned_back_on_it_waits_for_its_next_time():
    w = World(job("build", start=at("08:45"), on=False), start=local(8))
    w.to(local(9)); assert w.request("on", "build") is None
    w.to(local(23, 59)); assert w.runs("build") == []
    w.to(local(8, 45, day=WED)); assert w.run("build").state == "running"

def test_a_run_now_that_fails_still_emails():
    w = World(job("a"), start=local(9))
    w.request("run_now", "a", with_followers=False); w.finish("a", exit_code=1)
    assert Alert("failed", w.run("a").id, "a") in w.effects

def test_turning_a_job_off_skips_its_waiting_run_but_not_its_running_one():
    w = World(job("a", start=at("08:00"), shares=("t",)), job("b", start=at("08:00"), shares=("t",)), start=local(7))
    w.to(local(8)); w.request("off", "b"); w.request("off", "a")
    assert (w.run("b").state, w.run("b").reason) == ("skipped", "the job was turned off")
    assert w.run("a").state == "running"

def test_after_downtime_only_the_latest_missed_run_reaches_the_jobs_after_it():
    w = World(job("look", start=every("1h"), if_missed_s=60), job("next", start=after("look", either_way=True)), start=local(5, 30))
    w.down_until(local(9, 10))                                            # 6, 7, 8 and 9 o'clock were all missed
    assert [r.state for r in w.runs("look")] == ["missed"] * 4 and len(w.runs("next")) == 1

def test_reloading_jobs_while_one_runs_keeps_its_result():               # Review Focus 5
    w = World(job("a", start=at("08:00")), job("b", start=at("08:00"), shares=("t",)),
              job("c", start=at("08:00"), shares=("t",)), start=local(7))
    w.to(local(8))                                                       # a and b run, c waits its turn
    assert w.load(job("b", start=at("09:00"), shares=("t",))) is None    # a and c are removed, b has a new time
    assert (w.run("c").state, w.run("c").reason) == ("skipped", "the job was removed")
    w.finish("a"); w.finish("b")
    assert w.run("a").state == "succeeded" and w.run("b").state == "succeeded"
    w.to(local(9)); assert len(w.runs("b")) == 2                         # the new time counts from the reload

def test_a_reload_with_a_mistake_changes_nothing():
    w = World(job("a", start=at("08:00")), start=local(7))
    reason = w.load(job("b", start=after("nobody")))
    assert "which is not a job" in reason and list(w.state.jobs) == ["a"]
```

`end_as`: succeeded is `finish()`; failed is `finish(exit_code=1)`; timed out is `finish(timed_out=True)`; stopped is `finish(stopped=True)`; not yet is `finish(exit_code=75)`; skipped is a `skip` request before 08:00; missed is `down_until(local(12, 1))`; interrupted is `runner_dies` then one minute.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_rules_after.py -q`
Expected: FAIL.

- [ ] **Step 3: Write phase 4**

For each ended run with `followers_done` false, set it true, and:

- If it ended failed or timed out, produce `Alert("failed", run, job, not_run_after=...)`. The count is `rules.not_run_after(...)`, or 0 when `with_followers` is false.
- If `with_followers` is false, or the run ended as "not yet", do nothing more.
- If it succeeded and its job is a repeat with `until_success`, turn the job off.
- For each job that is on and starts after this run's job, follow spec 6.9. "Starts" makes a run with origin `after`, `due_at` the ended run's `ended_at`, `parent_run_id` set, waiting for its check or its turn. Before that, in this order: an unused `skip` change with no slot makes it skipped by the owner instead; a run in `ACTIVE` makes it skipped, `its earlier run had not finished`, `followers_done=True`; `now - due_at > if_missed_s` makes it missed. "Skipped" makes a skipped run whose reason is the earlier job's name and what happened: `A failed`, `A timed out`, `A was skipped`, `A was missed`, `A was stopped`, `A was interrupted`.

- [ ] **Step 4: Write the requests**

- `run_now`: refused with `the scheduler is not running` when `live` is false, and with `it is already running or waiting` when the job has a run in `ACTIVE`. Otherwise a run with origin `manual`, `due_at = now`, waiting its turn, with `with_followers` from the args.
- `on`: the job is on and `on_since = now`. `off`: the job is off, and its runs waiting for a check, a turn or a retry become skipped, reason `the job was turned off`.
- `load_jobs`: `jobsfile.from_dict(args["file"])`. Problems refuse the request, joined with `; `. Otherwise the jobs are replaced. A job that is new, or whose start rule changed, gets `on_since = now`; every other job keeps its own. Waiting runs of a removed job become skipped, reason `the job was removed`. Running runs are left alone.
- A request about a job that does not exist is refused: `there is no job called "<key>"`.

- [ ] **Step 5: Run the tests, then all four checks**

- [ ] **Step 6: Commit**

```bash
git add src tests
git commit -m "feat: rules for the jobs after a run, run now, on, off and loading jobs"
```

---

## Pull request 3: running jobs

### Task 12: Saving and loading the state

**Files:**
- Modify: `src/cats_eye/store.py`
- Test: `tests/test_store_state.py`

**Interfaces:**
- Consumes: `model`, `jobsfile.job_to_dict`, `jobsfile.job_from_dict`, `clock.to_text`, `clock.from_text`.
- Produces:
  - `load_state(conn, awake_since: datetime) -> State`. Its runs are those in `ACTIVE`, those with `followers_done` false, and those whose `slot` is later than `scheduled_through`. On an empty database `scheduled_through` is `awake_since`.
  - `save_state(conn, before: State, after: State, now: datetime) -> dict[int, int]`. Writes only what differs, and returns the real id for each negative one.
  - `get_run(conn, run_id) -> Run | None`; `save_run(conn, run: Run, *, only_if_running: bool = False) -> bool`; `beat_run(conn, run_id, now) -> None`; `stop_requested(conn, run_id) -> bool`.
  - `get_job(conn, key) -> Job | None` (a removed job too); `jobs(conn) -> dict[str, Job]` (not the removed ones; in order of name); `shared(conn) -> dict[str, str | None]`; `replace_shared(conn, shared) -> None`.
  - `add_try(conn, run_id, number, started_at, output: str) -> int`; `end_try(conn, try_id, ended_at, exit_code: int | None, result: str) -> None`; `tries(conn, run_id) -> list[Try]`.
  - `add_request(conn, req: Request, now) -> int`; `pending_requests(conn) -> list[tuple[int, Request]]`; `finish_request(conn, request_id, refusal: str | None, now) -> None`; `request_result(conn, request_id) -> tuple[str, str | None]` (state `new`, `done`, `refused` or `cancelled`, and the reason); `cancel_request(conn, request_id) -> bool` (only while new).
  - `runs_between(conn, start, end) -> list[Run]` (by `due_at`); `recent_runs(conn, job_key, limit: int) -> list[Run]` (newest first); `success_lengths(conn, job_key, limit: int = 10) -> list[int]` (seconds of the newest successful tries, newest first).

- [ ] **Step 1: Write the failing tests**

```python
NOW = local(9)
EMPTY = State({}, (), (), NOW, NOW)

def a_state():
    build = replace(job("build", start=at("08:45"), shares=("t",)), on_since=local(7))
    first = Run(-1, "build", "schedule", local(8, 45), RunState.SUCCEEDED, local(8, 45), slot=local(8, 45), ended_at=local(8, 50))
    follower = Run(-2, "load", "after", local(8, 50), RunState.WAITING_TURN, local(8, 50), parent_run_id=-1)
    move = Change(-1, "build", "move", local(8, 45, day=WED), local(10, 30, day=WED), local(23, 59, day=WED))
    return State({"build": build, "load": replace(job("load", start=after("build")), on_since=local(7))},
                 (first, follower), (move,), NOW, NOW)

def test_what_is_saved_loads_back_with_real_ids(home):
    conn = db.connect(home); state = a_state()
    with db.transaction(conn):
        ids = store.save_state(conn, EMPTY, state, NOW)
    loaded = store.load_state(conn, NOW)
    assert ids[-1] > 0 and ids[-2] > 0
    assert loaded.jobs == state.jobs and loaded.scheduled_through == NOW
    assert {r.id: r.parent_run_id for r in loaded.runs}[ids[-2]] == ids[-1]
    assert without_ids(loaded) == without_ids(state)

def test_nothing_is_written_when_nothing_changed(home):
    conn = db.connect(home)
    with db.transaction(conn):
        store.save_state(conn, EMPTY, a_state(), NOW)
    same = store.load_state(conn, NOW); before = conn.total_changes
    with db.transaction(conn):
        store.save_state(conn, same, same, NOW)
    assert conn.total_changes == before

def test_one_run_per_job_and_rule_time(home):
    conn = db.connect(home); state = a_state()
    twin = replace(state.runs[0], id=-3)
    with pytest.raises(sqlite3.IntegrityError), db.transaction(conn):
        store.save_state(conn, EMPTY, replace(state, runs=(*state.runs, twin)), NOW)

def test_a_removed_job_keeps_its_row_for_its_history(home):
    conn = db.connect(home); state = a_state()
    with db.transaction(conn):
        store.save_state(conn, EMPTY, state, NOW)
        loaded = store.load_state(conn, NOW)
        store.save_state(conn, loaded, replace(loaded, jobs={"build": loaded.jobs["build"]}), NOW)
    assert list(store.jobs(conn)) == ["build"] and store.get_job(conn, "load").name == "Load"

def test_only_live_runs_are_loaded(home): ...
    # saved: one succeeded run already handled, one succeeded run not yet handled, one waiting,
    # one moved run whose slot is later than scheduled_through; loaded: the last three

def test_a_runner_cannot_overwrite_a_run_that_is_no_longer_running(home): ...
    # save_run(conn, ended, only_if_running=True) is False and writes nothing once the run is interrupted

def test_a_request_from_start_to_finish(home):
    conn = db.connect(home)
    rid = store.add_request(conn, Request("run_now", "build", {"with_followers": True}), NOW)
    assert store.pending_requests(conn) == [(rid, Request("run_now", "build", {"with_followers": True}))]
    assert store.request_result(conn, rid) == ("new", None)
    store.finish_request(conn, rid, "it is already running or waiting", NOW)
    assert store.request_result(conn, rid) == ("refused", "it is already running or waiting")
    assert store.pending_requests(conn) == [] and store.cancel_request(conn, rid) is False

def test_usual_lengths_come_from_successful_tries(home): ...
    # tries of 60s, 120s (failed) and 180s (newest) give success_lengths == [180, 60]
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_store_state.py -q`
Expected: FAIL.

- [ ] **Step 3: Write the functions**

`save_state`: a job that differs from `before` is written (key, name, on, `on_since`, the job as JSON, `removed_at` cleared); a job only in `before` gets `removed_at = now`. A run or change with a negative id is inserted and its real id returned; parent ids that point at a negative id are rewritten. A run or change that differs is updated; a change only in `before` is deleted. `scheduled_through` is the setting `scheduled_through`. The caller holds the transaction.

- [ ] **Step 4: Run the tests, then all four checks**

- [ ] **Step 5: Commit**

```bash
git add src tests
git commit -m "feat: save and load the state, tries and requests"
```

### Task 13: The runner

**Files:**
- Create: `src/cats_eye/runner.py`
- Modify: `src/cats_eye/cli.py` (`run <run-id>`)
- Test: `tests/test_runner.py`

**Interfaces:**
- Consumes: `store.get_run`, `get_job`, `add_try`, `end_try`, `save_run`, `beat_run`, `stop_requested`; `rules.finish_try`; `proc.Child`, `proc.CannotStart`; `paths.output_dir`.
- Produces: `runner.run(home: Path, run_id: int, clock: Clock, *, poll_every: float = 1.0, beat_every: float = 5.0, sleep=time.sleep) -> int` (0 when the result was recorded). One try's output is `output/<run id>/try-<number>.log` under the data folder.

- [ ] **Step 1: Write the failing tests**

Each test saves a job and a running run (`tries_used=1`, `beat_at` now) with `store.save_state`, calls `runner.run(home, run_id, SystemClock(), poll_every=0.05)`, and reads the run back. The commands are the tiny scripts from Task 3, started with the test's own Python.

```python
def test_exit_code_0_succeeds(home):
    run = ran(home, job("a", command=script("exit_with.py", 0)))
    (one,) = store.tries(db.connect(home), run.id)
    assert run.state == "succeeded" and run.ended_at is not None
    assert (one.number, one.exit_code, one.result, one.output) == (1, 0, "succeeded", f"output/{run.id}/try-1.log")

def test_another_code_fails(home):
    assert ran(home, job("a", command=script("exit_with.py", 3))).state == "failed"

def test_a_not_yet_code(home):
    assert ran(home, job("a", command=script("exit_with.py", 75), not_yet=frozenset({75}))).state == "not_yet"

def test_a_failure_with_a_try_left_waits_to_try_again(home):
    run = ran(home, job("a", command=script("exit_with.py", 1), tries=1, retry_wait_s=300))
    assert run.state == "retrying" and run.retry_at is not None and run.ended_at is None

def test_output_and_errors_are_kept_as_they_came(home):
    run = ran(home, job("a", command=script("noisy.py")))       # prints "out", then "err" to stderr, then bytes ff fe
    data = (home / "output" / str(run.id) / "try-1.log").read_bytes()
    assert b"out" in data and b"err" in data and b"\xff\xfe" in data

def test_plain_values_are_added_to_the_environment(home):
    run = ran(home, job("a", command=script("print_env.py", "REGION"), env={"REGION": "west"}))
    assert b"west" in (home / "output" / str(run.id) / "try-1.log").read_bytes()

def test_too_long_stops_the_whole_tree(home, tmp_path):
    pidfile = tmp_path / "grandchild.pid"
    run = ran(home, job("a", command=script("grandchild.py", pidfile), too_long_s=1))
    assert run.state == "timed_out"
    wait_until(lambda: not is_alive(int(pidfile.read_text())), seconds=5)

def test_a_stop_request_stops_it(home):
    run = ran(home, job("a", command=script("sleep_then_exit.py", 60, 0)), stop_after=0.3)
    assert run.state == "stopped"

def test_a_missing_folder_fails_with_a_plain_reason(home):      # Review Focus 1
    run = ran(home, job("a", command="anything", folder=str(home / "nowhere")))
    (one,) = store.tries(db.connect(home), run.id)
    assert run.state == "failed" and one.exit_code is None
    assert b"the folder does not exist" in (home / "output" / str(run.id) / "try-1.log").read_bytes()

def test_a_command_that_does_not_exist_fails_and_says_so(home):  # Review Focus 1
    run = ran(home, job("a", command="no-such-program-here"))
    assert run.state == "failed" and (home / "output" / str(run.id) / "try-1.log").stat().st_size > 0

def test_it_keeps_checking_in_while_the_job_runs(home):
    run = ran(home, job("a", command=script("sleep_then_exit.py", 1, 0)), beat_every=0.1)
    assert run.beat_at > run.started_at

def test_a_run_already_called_interrupted_keeps_that_but_the_try_is_recorded(home): ...
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_runner.py -q`
Expected: FAIL, `runner` does not exist.

- [ ] **Step 3: Write `runner.run`**

1. Read the run and its job. Add the try: its number is `run.tries_used`.
2. `Child.start(job.command, cwd=job.folder, env={**os.environ, **job.env}, output=...)`. On `CannotStart`, write its reason into the output file and finish with `exit_code=None`.
3. Every `poll_every` seconds: if the command has ended, finish with its exit code. If `store.stop_requested`, `kill_tree()` and finish with `stopped=True`. If `too_long_s` has passed since the try started, `kill_tree()` and finish with `timed_out=True`. Every `beat_every` seconds, `store.beat_run`.
4. Finish: in one transaction, `store.end_try(...)` with the result's name, and `store.save_run(rules.finish_try(...), only_if_running=True)`.

The `run` command calls `runner.run(paths.home(args.home), args.run_id, SystemClock())`.

- [ ] **Step 4: Run the tests, then all four checks**

- [ ] **Step 5: Commit**

```bash
git add src tests
git commit -m "feat: the runner, one try of one run"
```

### Task 14: Mail and alerts

**Files:**
- Create: `src/cats_eye/mail.py`, `alerts.py`
- Modify: `src/cats_eye/cli.py` (`mail set`, `mail show`, `mail test`)
- Test: `tests/test_mail.py`, `test_alerts.py`

**Interfaces:**
- Consumes: `secrets`, `store.get_setting`, `store.set_setting`, `clock.show`, `model.WORDS`.
- Produces, `mail`: `Settings(server: str, port: int, user: str, sender: str, to: tuple[str, ...])`; `load(conn) -> Settings | None`; `save(conn, settings) -> None`; `send(settings, password: str, subject: str, body: str, *, smtp=smtplib.SMTP) -> None`; `NotSetUp(Exception)`; `send_now(conn, subject, body, *, smtp=smtplib.SMTP) -> None` (loads the settings and the password; raises `NotSetUp` with a plain reason when either is missing).
- Produces, `alerts`: `RETRY_S = 300`; `compose(kind: str, job: Job, run: Run, tries: Sequence[Try], tz: tzinfo, *, not_run_after: int = 0) -> tuple[str, str]`; `record(conn, kind, run_id: int | None, job_key: str | None, subject, body, now) -> bool` (false when that event was already recorded for that run); `send_pending(conn, now, *, send=mail.send_now) -> int`; `waiting(conn) -> tuple[int, str | None]` (how many are unsent, and the last error).
- Produces, commands: `mail set --server S --port N --user U --from ADDRESS --to A[,B]` (asks for the password without showing it; `--password-stdin` reads it from standard input); `mail show` (never the password, only whether one is stored); `mail test`.

- [ ] **Step 1: Write the failing tests**

```python
GMAIL = mail.Settings("smtp.gmail.com", 587, "reports@example.com", "reports@example.com", ("pat@example.com",))

def test_it_signs_in_only_after_the_connection_is_protected():
    server = FakeSMTP()
    mail.send(GMAIL, "app-password", "subject", "body", smtp=server.factory)
    assert server.address == ("smtp.gmail.com", 587)
    assert server.calls[:3] == ["starttls", "login reports@example.com", "send_message"]
    assert (server.sent["From"], server.sent["To"], server.sent["Subject"]) == ("reports@example.com", "pat@example.com", "subject")

def test_the_password_is_never_in_the_database(home, fake_keyring, monkeypatch):
    conn = db.connect(home); monkeypatch.setattr("sys.stdin", io.StringIO("app-password\n"))
    cli.main(["--home", str(home), "mail", "set", "--server", "smtp.gmail.com", "--port", "587", "--user", "reports@example.com",
              "--from", "reports@example.com", "--to", "pat@example.com", "--password-stdin"])
    assert mail.load(conn) == GMAIL and secrets.get("mail") == "app-password"
    assert "app-password" not in "\n".join(conn.iterdump())

def test_mail_show_never_prints_the_password(home, fake_keyring, capsys): ...
    # after the set above: the output has smtp.gmail.com and "password: stored", and not "app-password"

FAILED = Run(7, "refresh", "schedule", local(8, 45), RunState.FAILED, local(8, 45), ended_at=local(10, 2), tries_used=2)

def test_what_a_failure_email_says():
    refresh = job("refresh", name="Dashboard refresh")
    tries = [Try(1, 7, 1, local(8, 45), local(9), 3, "failed", "x"), Try(2, 7, 2, local(9, 5), local(10, 2), 3, "failed", "y")]
    subject, body = alerts.compose("failed", refresh, FAILED, tries, LA, not_run_after=2)
    assert subject == "cats-eye: Dashboard refresh failed"
    assert body == ("Dashboard refresh failed.\n"
                    "When: Tue Dec 8, 10:02 AM\n"
                    "Exit code: 3\n"
                    "Tries: 2\n"
                    "2 jobs after it did not run.\n")

@pytest.mark.parametrize("kind, state, subject, first_line", [
    ("failed", RunState.TIMED_OUT, "cats-eye: Dashboard refresh timed out", "Dashboard refresh ran longer than its limit and was stopped."),
    ("interrupted", RunState.INTERRUPTED, "cats-eye: Dashboard refresh was interrupted", "Dashboard refresh was interrupted. Its result is unknown, and it was not run again."),
    ("interrupted", RunState.WAITING_TURN, "cats-eye: Dashboard refresh was interrupted", "Dashboard refresh was interrupted. It is being run again."),
    ("late", RunState.WAITING_TURN, "cats-eye: Dashboard refresh has not started", "Dashboard refresh was due at 8:45 AM and is still waiting its turn."),
    ("check", RunState.SKIPPED, "cats-eye: Dashboard refresh was skipped", "Dashboard refresh was skipped because its check did not pass in time."),
])
def test_what_the_other_emails_say(kind, state, subject, first_line):
    got_subject, body = alerts.compose(kind, job("refresh", name="Dashboard refresh"), replace(FAILED, state=state), [], LA)
    assert got_subject == subject and body.splitlines()[0] == first_line

def test_one_email_per_event_for_one_run(home):
    conn = db.connect(home)
    assert alerts.record(conn, "failed", 7, "refresh", "s", "b", local(10, 2)) is True
    assert alerts.record(conn, "failed", 7, "refresh", "s", "b", local(10, 3)) is False
    assert alerts.waiting(conn) == (1, None)

def test_a_send_that_fails_is_tried_again_later(home):                  # Review Focus 3
    conn = db.connect(home); alerts.record(conn, "failed", 7, "refresh", "s", "b", local(10, 2))
    def broken(conn, subject, body): raise OSError("no route to the mail server")
    assert alerts.send_pending(conn, local(10, 2), send=broken) == 0
    assert alerts.waiting(conn) == (1, "no route to the mail server")
    sent = []
    assert alerts.send_pending(conn, local(10, 6), send=lambda c, s, b: sent.append(s)) == 0     # too soon: 5 minutes
    assert alerts.send_pending(conn, local(10, 7), send=lambda c, s, b: sent.append(s)) == 1
    assert sent == ["s"] and alerts.waiting(conn) == (0, None)

def test_with_no_mail_settings_the_alert_is_kept(home, fake_keyring):  # Review Focus 3
    conn = db.connect(home); alerts.record(conn, "failed", 7, "refresh", "s", "b", local(10, 2))
    assert alerts.send_pending(conn, local(10, 2)) == 0
    assert alerts.waiting(conn) == (1, "mail is not set up")
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_mail.py tests/test_alerts.py -q`
Expected: FAIL, the modules do not exist.

- [ ] **Step 3: Write the modules**

- `mail.send`: `smtp(server, port, timeout=30)`, `starttls(context=ssl.create_default_context())`, `login(user, password)`, `send_message` of a plain-text UTF-8 `EmailMessage`, `quit`.
- Mail settings are the settings `mail.server`, `mail.port`, `mail.user`, `mail.sender` and `mail.to` (comma-separated). The password is `secrets.put("mail", ...)`.
- `alerts.compose` builds the lines shown in the tests. `Exit code` is the last try's, and the line is left out when there is none. `Tries` is left out when there was one. The "jobs after it" line is left out at 0 and says `1 job after it did not run.` at 1. It reads nothing but its arguments.
- `alerts.send_pending` sends each unsent alert whose `next_try_at` is empty or has passed. Any exception sets `attempts + 1`, `last_error` to its text and `next_try_at = now + 300` seconds, and never leaves the function. `mail.NotSetUp` is recorded the same way.

- [ ] **Step 4: Run the tests, then all four checks**

- [ ] **Step 5: Commit**

```bash
git add src tests
git commit -m "feat: mail settings, alert wording, one alert per event, retry later"
```

### Task 15: The scheduler's real tick

**Files:**
- Modify: `src/cats_eye/scheduler.py`
- Test: `tests/test_scheduler.py`

**Interfaces:**
- Consumes: `store` (Task 12), `rules`, `alerts`, `proc.Child`, `proc.spawn_detached`, `runner` (through the `run` command).
- Produces: `scheduler.CHECK_LIMIT_S = 60`; `scheduler.handle_requests(conn, now, tz, *, live: bool) -> int` (how many it handled); `Scheduler.tick()` doing everything below.

- [ ] **Step 1: Write the failing tests**

These use a real database. Two kinds, never mixed in one test:

- **Real runners.** The scheduler has the system clock and the PC's own zone, and starts real runner processes on the tiny scripts. `at_now()` is `at(<this minute, local>)`. `ticking(s, until, seconds=20)` calls `s.tick()` with short real sleeps until the condition holds.
- **A pretend clock.** The scheduler has a `FakeClock`, the zone `LA` and `fake_spawn`, which starts nothing and returns `Spawned(1, True)`. `pass_time(s, clk, seconds)` advances the clock 5 seconds at a time and ticks after each step, the way a live scheduler ticks all along.

`scheduler_with(home, *jobs, clock=None, spawn=None)` saves the jobs as if they were loaded an hour ago, sets `scheduled_through` to one minute ago, and returns a `Scheduler`. So a job due this minute starts at the first tick.

```python
def test_a_chain_runs_from_start_to_finish(home):
    s = scheduler_with(home, job("a", command=script("exit_with.py", 0), start=at_now()),
                             job("b", command=script("exit_with.py", 0), start=after("a")))
    ticking(s, lambda: state_of(home, "b") == "succeeded")
    a, b = latest(home, "a"), latest(home, "b")
    assert a.state == "succeeded" and b.due_at == a.ended_at and b.parent_run_id == a.id
    assert (home / "output" / str(b.id) / "try-1.log").exists()

def test_jobs_that_share_something_never_overlap(home, tmp_path):
    log = tmp_path / "times"
    s = scheduler_with(home, *(job(k, command=script("mark_start_and_end.py", log, k, 1), start=at_now(), shares=("t",)) for k in "ab"))
    ticking(s, lambda: state_of(home, "a") == state_of(home, "b") == "succeeded")
    assert log.read_text().split() == ["a-start", "a-end", "b-start", "b-end"]

def test_a_check_that_passes_lets_the_job_start(home, tmp_path):
    flag = tmp_path / "ready"
    s = scheduler_with(home, job("a", command=script("exit_with.py", 0), start=at_now(),
                                 waits_for=Check(script("exit_0_if_exists.py", flag), every_s=1)))
    ticking(s, lambda: state_of(home, "a") == "waiting_check", seconds=5)
    flag.touch(); ticking(s, lambda: state_of(home, "a") == "succeeded")

def test_a_check_that_hangs_counts_as_not_yet(home): ...
    # a check command that sleeps for an hour; with CHECK_LIMIT_S patched to 1, the job is still waiting for its
    # check after 3 seconds, the check's process is gone, and the tick never blocked for more than a second

def test_a_runner_that_cannot_be_started_fails_the_run(home):
    def broken(args, log): raise OSError("cannot start")
    s = scheduler_with(home, job("a", command="x", start=at_now()), spawn=broken)
    s.tick(); run = latest(home, "a")
    assert (run.state, run.reason) == ("failed", "its runner could not be started: cannot start")

def test_a_vanished_runner_is_called_interrupted(home):
    clk = FakeClock(local(8)); s = scheduler_with(home, job("a", command="x", start=at("08:00")), clock=clk, spawn=fake_spawn)
    s.tick(); pass_time(s, clk, 55); assert state_of(home, "a") == "running"
    pass_time(s, clk, 5)                                                 # 60 seconds with no runner checking in
    assert state_of(home, "a") == "interrupted" and alert_kinds(home) == ["interrupted"]

def test_waking_from_sleep_does_not_interrupt_a_running_job(home):       # Review Focus 4
    clk = FakeClock(local(8)); s = scheduler_with(home, job("a", command="x", start=at("08:00")), clock=clk, spawn=fake_spawn)
    s.tick(); clk.advance(hours=3); s.tick()                             # everything slept: no tick for 3 hours
    pass_time(s, clk, 55); assert state_of(home, "a") == "running"       # the first minute after waking judges nothing
    store.beat_run(db.connect(home), latest(home, "a").id, clk.now())    # the runner woke up too
    pass_time(s, clk, 30); assert state_of(home, "a") == "running"

def test_a_clock_set_back_does_not_start_a_job_twice(home):              # Review Focus 4
    clk = FakeClock(local(8, 45)); s = scheduler_with(home, job("a", command="x", start=at("08:45")), clock=clk, spawn=fake_spawn)
    s.tick(); clk.set(local(8, 40)); s.tick(); clk.set(local(8, 45)); s.tick(); clk.advance(seconds=1); s.tick()
    assert len(store.recent_runs(db.connect(home), "a", 10)) == 1

def test_requests_are_carried_out_and_answered(home):
    s = scheduler_with(home, job("a", command=script("sleep_then_exit.py", 5, 0)), spawn=fake_spawn); conn = db.connect(home)
    first = store.add_request(conn, Request("run_now", "a", {"with_followers": False}), s.clock.now())
    second = store.add_request(conn, Request("run_now", "a", {"with_followers": False}), s.clock.now())
    s.tick()
    assert store.request_result(conn, first) == ("done", None)
    assert store.request_result(conn, second) == ("refused", "it is already running or waiting")

def test_loading_jobs_replaces_the_shared_things_too(home): ...
    # a load_jobs request with [shared.bi-token] name = "BI token": store.shared(conn) == {"bi-token": "BI token"}

def test_a_removed_job_that_is_running_still_gets_its_result(home):      # Review Focus 5
    s = scheduler_with(home, job("a", command=script("sleep_then_exit.py", 1, 0), start=at_now()))
    ticking(s, lambda: state_of(home, "a") == "running")
    store.add_request(db.connect(home), Request("load_jobs", None, {"file": {"jobs": {}}}), s.clock.now())
    ticking(s, lambda: state_of(home, "a") == "succeeded")

def test_an_alert_is_recorded_once_and_a_mail_error_does_not_stop_the_tick(home, fake_keyring):   # Review Focus 3
    s = scheduler_with(home, job("a", name="Dashboard refresh", command=script("exit_with.py", 3), start=at_now()),
                             job("b", command=script("exit_with.py", 0), start=at_now()))
    ticking(s, lambda: state_of(home, "a") == "failed" and state_of(home, "b") == "succeeded")
    s.tick(); s.tick()
    assert alert_subjects(home) == ["cats-eye: Dashboard refresh failed"]
    assert alerts.waiting(db.connect(home)) == (1, "mail is not set up")

def test_a_killed_scheduler_loses_nothing(home):                         # spec 14, "Restarts"
    load(home, job("a", command=script("sleep_then_exit.py", 3, 0), start=at_now()), job("b", command=script("exit_with.py", 0), start=after("a")))
    first = subprocess.Popen([sys.executable, "-m", "cats_eye", "--home", str(home), "scheduler"])
    wait_until(lambda: state_of(home, "a") == "running"); first.kill(); first.wait()
    wait_until(lambda: state_of(home, "a") == "succeeded", seconds=10)       # the runner finished by itself
    second = subprocess.Popen([sys.executable, "-m", "cats_eye", "--home", str(home), "scheduler"])
    wait_until(lambda: state_of(home, "b") == "succeeded", seconds=20); second.terminate(); second.wait()

def test_two_schedulers_at_once(home):
    first = subprocess.Popen([sys.executable, "-m", "cats_eye", "--home", str(home), "scheduler"])
    wait_until(lambda: store.heartbeat(db.connect(home), "scheduler") is not None)
    second = subprocess.run([sys.executable, "-m", "cats_eye", "--home", str(home), "scheduler"], capture_output=True, text=True)
    first.terminate(); first.wait()
    assert second.returncode == 3 and "already running" in second.stdout
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_scheduler.py -q`
Expected: FAIL.

- [ ] **Step 3: Write the tick**

In this order. Steps 1 and 2 are each one `db.transaction`.

0. If this is the first tick, or the clock is more than 10 seconds away from the last tick in either direction, `awake_since = now`.
1. `handle_requests(conn, now, tz, live=True)`: for each pending request, `rules.request` on the loaded state; save the state when accepted; for an accepted `load_jobs` also `store.replace_shared`; `store.finish_request`.
2. `before = store.load_state(conn, awake_since)`; `after, effects = rules.tick(before, now, tz)`; `ids = store.save_state(conn, before, after, now)`. Rewrite negative run ids in the effects with `ids`.
3. After the commit, the effects:
   - `StartTry`: `spawn([sys.executable, "-m", "cats_eye", "--home", str(home), "run", str(run_id)], logs/runner.out)`. An exception marks the run failed, reason `its runner could not be started: <text>`, with a failure alert.
   - `AskCheck`: unless that run's last check is still going, `proc.Child.start(check.command, cwd=job.folder, env={**os.environ, **job.env}, output=output/<run id>/check.log)` and remember it.
   - `Alert`: `alerts.compose` then `alerts.record`.
4. The checks in progress: one that ended with code 0 is `rules.check_result(..., passed=True)`, saved. One that ended with another code is forgotten. One older than `CHECK_LIMIT_S` gets `kill_tree()` and is forgotten.
5. `alerts.send_pending(conn, now)`.
6. The heartbeat and the hourly self-check from Task 4.

An exception in any step is logged with its traceback and the loop goes on to the next tick.

- [ ] **Step 4: Run the tests, then all four checks**

- [ ] **Step 5: Commit**

```bash
git add src tests
git commit -m "feat: the scheduler runs jobs: requests, rules, runners, checks, alerts"
```

### Task 16: The forecast

**Files:**
- Create: `src/cats_eye/forecast.py`
- Test: `tests/test_forecast.py`

**Interfaces:**
- Consumes: `rules.tick`, `rules.next_time`, `rules.finish_try`, `rules.check_result`, `model`.
- Produces: `usual_length(lengths: Sequence[int], estimate_s: int | None) -> int | None`; `PlanItem(job_key: str, state: str, start: datetime | None, end: datetime | None, note: str)`, where `state` is a `RunState` value or `"planned"`; `plan(state: State, now: datetime, until: datetime, tz: tzinfo, usual: Mapping[str, int | None]) -> list[PlanItem]`, ordered by start, with the items that have no start last, by job name.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("lengths, estimate, usual", [
    ([100, 300, 200], None, 200),                    # the middle value
    ([100, 200, 300, 400], None, 250),
    ([60] * 10 + [9000], None, 60),                  # only the newest 10 count; the list is newest first
    ([], 2400, 2400),                                # the owner's estimate until there is history
    ([120], 2400, 120),
    ([], None, None),
])
def test_usual_length(lengths, estimate, usual):
    assert forecast.usual_length(lengths, estimate) == usual

MIN = 60
JOBS = (job("build", start=at("05:30")), job("refresh", start=at("08:45"), shares=("bi-token",)),
        job("publish", start=at("09:00"), shares=("bi-token",)),
        job("download", start=every("6h", until_success=True), not_yet=frozenset({75})),
        job("load", start=after("download")), job("report", start=after("publish")))
USUAL = {"build": 42 * MIN, "refresh": 77 * MIN, "publish": 2 * MIN, "download": 1 * MIN, "load": 5 * MIN, "report": None}

def morning():                                       # 9:30: build is done, refresh is running, publish waits its turn
    w = World(*JOBS, start=local(5))
    w.to(local(6, 1)); w.finish("download", exit_code=75)      # looked at 6:00 for a minute: not yet
    w.to(local(6, 12)); w.finish("build")                      # 5:30 to 6:12
    w.to(local(9, 30))
    return w

def test_the_plan_for_the_rest_of_the_day():
    w = morning()
    plan = {(i.job_key, i.start): i for i in forecast.plan(w.state, local(9, 30), local(23, 59), LA, USUAL)}
    refresh, publish = plan["refresh", local(8, 45)], plan["publish", local(10, 2)]
    assert (refresh.state, refresh.end, refresh.note) == ("running", local(10, 2), "")
    assert (publish.state, publish.end, publish.note) == ("planned", local(10, 4), "waits its turn")
    assert [(i.state, i.end) for k, i in plan.items() if k[0] == "download"] == [("planned", local(12, 1)), ("planned", local(18, 1))]
    assert plan["load", None].note == "after Download"                 # a watcher is assumed to say "not yet"
    assert (plan["report", local(10, 4)].end, plan["report", local(10, 4)].note) == (None, "no estimate yet")

def test_running_longer_than_usual():
    w = morning()
    (refresh,) = [i for i in forecast.plan(w.state, local(10, 30), local(23, 59), LA, USUAL) if i.job_key == "refresh"]
    assert (refresh.end, refresh.note) == (local(10, 31), "running longer than usual")

def test_a_job_with_no_estimate_hides_the_times_of_what_waits_on_it():
    w = World(job("a", start=at("08:00"), shares=("t",)), job("b", start=at("08:05"), shares=("t",)), job("c", start=after("a")), start=local(7))
    plan = {i.job_key: i for i in forecast.plan(w.state, local(7), local(23, 59), LA, {"a": None, "b": 60, "c": 60})}
    assert (plan["a"].start, plan["a"].end, plan["a"].note) == (local(8), None, "no estimate yet")
    assert (plan["b"].start, plan["b"].note) == (None, "waits its turn") and (plan["c"].start, plan["c"].note) == (None, "after A")

def test_a_job_waiting_on_a_check_is_planned_at_its_due_time():
    w = World(job("a", start=at("08:45"), waits_for=Check("ready")), start=local(7))
    (item,) = forecast.plan(w.state, local(7), local(23, 59), LA, {"a": 600})
    assert (item.start, item.end, item.state) == (local(8, 45), local(8, 55), "planned")

def test_the_plan_does_not_change_the_state_it_is_given():
    w = morning(); before = w.state
    forecast.plan(w.state, local(9, 30), local(23, 59), LA, USUAL)
    assert w.state == before

def test_the_day_goes_the_way_the_plan_said():       # the anti-goal: a plan the scheduler would not follow
    usual = {**USUAL, "report": 3 * MIN}
    w = World(*JOBS, start=local(5))
    planned = [(i.job_key, i.start, i.end) for i in forecast.plan(w.state, local(5), local(23, 59), LA, usual) if i.start]
    happened = live_the_day(w, usual, until=local(23, 59))     # end each run after exactly its usual length; watchers say "not yet"
    assert planned == happened
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_forecast.py -q`
Expected: FAIL, `forecast` does not exist.

- [ ] **Step 3: Write `forecast.plan`**

It plays the rules forward on its own copy. Start at `now` and repeat until past `until`:

1. `state, effects = rules.tick(state, t, tz)`, after setting `beat_at = t` on every running run, so nothing looks interrupted.
2. For each `AskCheck`: `rules.check_result(..., passed=True)`, and tick again.
3. The next moment is the earliest of `rules.next_time(state, t, tz)` and the expected end of each running run: its try's start plus the job's usual length. A run past that ends at `now + 60` seconds, with the note `running longer than usual`. A run with no usual length has no expected end.
4. At a run's expected end, `rules.finish_try` with exit code 0. For a repeat with `until_success` that has "not yet" codes, use its lowest "not yet" code instead.

The items: one for each run that existed or was made, except runs that ended before `now`. An item's start is when the run started, in fact or in the plan, and is empty when it never starts in the plan. A run not started when the plan was made is `planned`. Notes: `waits its turn` when it started later than it was due because of something shared; `no estimate yet`; `running longer than usual`. A job that never got a run because what it waits on has no time gets one item with no start, with `waits its turn` or `after <earlier job's name>`.

- [ ] **Step 4: Run the tests, then all four checks**

- [ ] **Step 5: Commit**

```bash
git add src tests
git commit -m "feat: usual length and the plan for the rest of the day, from the same rules"
```

### Task 17: The command line

**Files:**
- Create: `src/cats_eye/today.py`
- Modify: `src/cats_eye/cli.py`
- Test: `tests/test_today.py`, `tests/test_cli_jobs.py`

**Interfaces:**
- Consumes: `jobsfile`, `store`, `forecast`, `scheduler.handle_requests`, `proc.Lock`, `alerts.waiting`, `durations.show`, `clock.show_time`.
- Produces: `today.Row(time: str, job: str, what: str)`; `today.rows(conn, now, tz) -> list[Row]`; `today.header(conn, now, tz) -> list[str]`.
- Produces, commands:

| Command | What it prints when it worked |
|---|---|
| `jobs load FILE` | `4 jobs loaded.` Before that, one line for each job whose folder does not exist: `Warning: the folder of Warehouse build does not exist: <folder>` |
| `jobs save FILE` | `4 jobs saved to FILE.` |
| `jobs list` | one line per job: name, key, on or off, how it starts in words, usual length, its last result and when |
| `today` | the header lines, then the rows |
| `runs [JOB] [--days N]` | one line per run, newest first: state, due, start, length, output file. 5 days by default |
| `run-now JOB [--and-after]` | `Dashboard refresh is starting.` |
| `stop JOB` | `Dashboard refresh is being stopped.` |
| `skip JOB` | `The next run of Dashboard refresh will be skipped.` |
| `move JOB --to HH:MM [--from HH:MM]` | `Today's run of Dashboard refresh moves to 10:30 AM.` |
| `on JOB`, `off JOB` | `Dashboard refresh is on.`, `Dashboard refresh is off.` After `off`, one more line for each job that is on and starts after it: `Warning: Vendor load starts after it and will not start by itself until it is on again.` |

A refusal prints `Not done: <reason>.` and the command returns 1. A jobs file with problems prints each one and returns 2, and nothing is loaded.

- [ ] **Step 1: Write the failing tests**

```python
def run_cli(home, *args, clk=None, stdin=None): ...     # cli.main(["--home", str(home), *args], clock=clk); returns (code, output)

def test_load_then_save_gives_the_same_jobs(home, tmp_path):
    source = tmp_path / "jobs.toml"; source.write_text(EXAMPLE_WITH_REAL_FOLDERS)
    assert run_cli(home, "jobs", "load", str(source)) == (0, "4 jobs loaded.\n")
    code, _ = run_cli(home, "jobs", "save", str(tmp_path / "out.toml"))
    assert code == 0 and jobsfile.parse((tmp_path / "out.toml").read_text()) == jobsfile.parse(source.read_text())

def test_a_file_with_mistakes_loads_nothing(home, tmp_path):                # Review Focus 2
    bad = tmp_path / "jobs.toml"; bad.write_text(EXAMPLE_WITH_REAL_FOLDERS.replace("shares", "shars"))
    code, out = run_cli(home, "jobs", "load", str(bad))
    assert code == 2 and 'dashboard-refresh: "shars" is not a setting' in out
    assert store.jobs(db.connect(home)) == {}

def test_a_missing_folder_is_a_warning_when_loading(home, tmp_path):
    code, out = run_cli(home, "jobs", "load", str(file_with_folder(tmp_path, "/nowhere/at/all")))
    assert code == 0 and "Warning: the folder of Warehouse build does not exist: /nowhere/at/all" in out

def test_with_no_scheduler_running_changes_still_take_effect(home, tmp_path):
    loaded(home, tmp_path)
    assert run_cli(home, "off", "dashboard-refresh") == (0, "Dashboard refresh is off.\n")
    assert store.jobs(db.connect(home))["dashboard-refresh"].on is False
    assert run_cli(home, "run-now", "dashboard-refresh") == (1, "Not done: the scheduler is not running.\n")

def test_with_a_scheduler_running_it_waits_for_the_answer(home, tmp_path):
    loaded(home, tmp_path)
    with a_scheduler(home):                             # a real scheduler in a child process
        code, out = run_cli(home, "run-now", "vendor-load")
    assert (code, out) == (0, "Vendor load is starting.\n")

def test_an_unknown_job(home, tmp_path):
    loaded(home, tmp_path)
    assert run_cli(home, "skip", "nobody") == (1, 'Not done: there is no job called "nobody".\n')

def test_skip_and_move_say_what_will_happen(home, tmp_path):
    loaded(home, tmp_path); clk = FakeClock(local(8))
    assert run_cli(home, "skip", "warehouse-build", clk=clk)[1] == "The next run of Warehouse build will be skipped.\n"
    assert run_cli(home, "move", "dashboard-refresh", "--to", "10:30", clk=clk)[1] == "Today's run of Dashboard refresh moves to 10:30 AM.\n"

def test_turning_off_a_job_that_others_follow_warns(home, tmp_path):
    loaded(home, tmp_path)
    assert run_cli(home, "off", "vendor-download")[1] == (
        "Vendor download is off.\n"
        "Warning: Vendor load starts after it and will not start by itself until it is on again.\n")

def test_jobs_list_shows_every_job_even_one_that_is_off(home, tmp_path):
    loaded(home, tmp_path); run_cli(home, "off", "vendor-load")
    out = run_cli(home, "jobs", "list")[1].splitlines()
    assert len(out) == 4                                # in order of name
    assert out[2] == "Vendor load (vendor-load)   off   after Vendor download   no estimate yet   never ran"
    assert out[3] == "Warehouse build (warehouse-build)   on   at 5:30 AM on mon tue wed thu fri   no estimate yet   never ran"

def test_todays_rows(home):                             # the morning from the forecast tests, saved to the database
    conn = morning_in_the_database(home)
    assert today.rows(conn, local(9, 30), LA) == [
        today.Row("5:30 AM to 6:12 AM", "Build", "succeeded (42m)"),
        today.Row("6:00 AM to 6:01 AM", "Download", "not yet (1m)"),
        today.Row("8:45 AM", "Refresh", "running, ends about 10:02 AM"),
        today.Row("10:02 AM", "Publish", "planned, waits its turn, ends about 10:04 AM"),
        today.Row("10:04 AM", "Report", "planned, no estimate yet"),
        today.Row("12:00 PM", "Download", "planned, ends about 12:01 PM"),
        today.Row("6:00 PM", "Download", "planned, ends about 6:01 PM"),
        today.Row("", "Load", "after Download"),
    ]

def test_the_header_says_what_needs_attention(home):
    conn = morning_in_the_database(home)
    alerts.record(conn, "failed", 1, "refresh", "s", "b", local(9)); alerts.send_pending(conn, local(9))
    lines = today.header(conn, local(9, 30), LA)
    assert lines[0] == "Tuesday, December 8. 1 running, 1 waiting."
    assert "The scheduler is not running." in lines
    assert "1 alert has not been sent: mail is not set up." in lines

def test_runs_lists_the_history(home, capsys): ...
    # "succeeded   due 5:30 AM   started 5:30 AM   42m   output/3/try-1.log" for the build
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_today.py tests/test_cli_jobs.py -q`
Expected: FAIL.

- [ ] **Step 3: Write the commands**

Every command that changes something goes one way:

1. `store.add_request`.
2. Try `proc.Lock.acquire(paths.lock_file(home))`. If it is free, no scheduler is running: call `scheduler.handle_requests(conn, now, tz, live=False)` and release the lock.
3. If it is held, wait up to 10 seconds for `store.request_result` to leave `new`, looking 5 times a second. If it is still new: for `run-now`, `store.cancel_request` and print `Not done: the scheduler did not answer.`; for the others, print `Saved. The scheduler has not picked it up yet.`

`jobs load` parses the file first, so mistakes are shown without touching the database, then sends `Request("load_jobs", None, {"file": jobsfile.to_dict(parsed)})`. `jobs save` writes `jobsfile.dump` of `store.jobs` and `store.shared`.

`jobs list` puts three spaces between its parts. How a job starts, in words: `at 5:30 AM on mon tue wed thu fri`; `at 8:45 AM` (every day); `every 6h from 12:00 AM, until it succeeds`; `after Vendor download`, with `, either way` when set; `by hand`. Then the usual length (`42m`, or `no estimate yet`), then the last run (`succeeded Tue Dec 8, 6:12 AM`, or `never ran`).

`today.rows`: today's ended runs from `store.runs_between(*times.day_bounds(...))`, then `forecast.plan` from now to the end of the local day, with `usual` from `store.success_lengths` and each job's estimate. In the test, `morning_in_the_database` saves the forecast tests' morning with those usual lengths as each job's estimate, and a try for each run that started.

What a row says:

| The run | `time` | `what` |
|---|---|---|
| ended, and it ran | `5:30 AM to 6:12 AM` | the state's words and its length: `succeeded (42m)` |
| ended without running | its due time | the state's words and the reason: `skipped: skipped by the owner` |
| running | its start | `running, ends about 10:02 AM`, `running longer than usual` or `running, no estimate yet` |
| waiting for a check | its due time | `waiting for a check` |
| planned | its planned start | `planned`, then the plan's note if any, then `ends about 10:04 AM` if known, joined with commas |
| no start in the plan | empty | the plan's note |

`today.header`: the date with how many runs are running and how many are waiting; then one line each, only when true: the scheduler is not running; the keep-alive has a problem; alerts have not been sent.

- [ ] **Step 4: Run the tests, then all four checks**

- [ ] **Step 5: Commit**

```bash
git add src tests
git commit -m "feat: the command line: load and save jobs, today, runs, and the controls"
```

### Owner checkpoint 2: made-up jobs on the target PC

After pull request 3 is merged. This confirms spec section 15, item 2, and that jobs really run from the keep-alive's session. Nothing here uses the owner's real jobs.

1. On the target PC: `git pull`, then `.venv\Scripts\python.exe -m pytest -q`. Expected: all pass, including the tests that end a process tree.
2. `python -m cats_eye mail set ...` with the owner's own mail account, then `python -m cats_eye mail test`. Expected: the test email arrives.
3. Write a jobs file in the data folder, not in the repository, with five made-up jobs whose commands are one-line Python scripts: a chain of two; a pair that share one thing and each take a minute; and one that always exits with code 3. Give them times a few minutes ahead. `jobs load` it.
4. `today` before the times: the plan shows the chain and the pair one after the other.
5. `restart`, then wait. Expected: the keep-alive starts the scheduler again within 5 minutes, and `today` says it is running.
6. After the times: the chain ran in order, the pair did not overlap, and one email arrived for the failing job, with no output in it.
7. Log off, wait for another set of times, log on. Expected: the jobs ran with nobody logged on.

---

## Pull request 4: watching itself

### Task 18: Downtime, the keep-alive watch, the keeper's own email, clean-up and `restart`

**Files:**
- Modify: `src/cats_eye/scheduler.py`, `keeper.py`, `alerts.py`, `store.py`, `cli.py` (`restart`)
- Test: `tests/test_watching.py`

**Interfaces:**
- Consumes: everything so far.
- Produces: `alerts.compose_downtime(down_from, back_at, missed: Sequence[tuple[Job, Run]], late: Sequence[tuple[Job, Run]], tz) -> tuple[str, str]`; `scheduler.KEEPALIVE_QUIET_S = 1200`; `store.clean_up(conn, home: Path, now) -> None`; the setting `keepalive.problem`; the `restart` command.

- [ ] **Step 1: Write the failing tests**

```python
def test_after_downtime_one_email_lists_what_was_missed_and_what_started_late(home):
    clk = FakeClock(local(5)); s = scheduler_with(home, job("build", name="Warehouse build", command="x", start=at("05:30"), if_missed_s=3600),
                                                  job("refresh", name="Dashboard refresh", command="x", start=at("08:45")), clock=clk, spawn=fake_spawn)
    s.tick(); s.close(); clk.set(local(9, 10))
    scheduler_again(home, clock=clk, spawn=fake_spawn).tick()
    (subject, body), = alert_texts(home, "was_down")
    assert subject == "cats-eye was not running for 4h 10m"
    assert body == ("cats-eye was not running from Tue Dec 8, 5:00 AM to Tue Dec 8, 9:10 AM.\n"
                    "Missed: Warehouse build (due 5:30 AM)\n"
                    "Started late: Dashboard refresh (due 8:45 AM)\n")

def test_a_short_restart_with_nothing_missed_sends_nothing(home):
    clk = FakeClock(local(5)); s = scheduler_with(home, job("a", command="x", start=at("08:45")), clock=clk, spawn=fake_spawn)
    s.tick(); s.close(); clk.advance(minutes=4, seconds=59); scheduler_again(home, clock=clk, spawn=fake_spawn).tick()
    assert alert_texts(home, "was_down") == []

def test_a_quiet_keep_alive_is_told_once_and_clears_when_it_returns(home):
    clk = FakeClock(local(8)); s = scheduler_with(home, clock=clk); conn = db.connect(home)
    store.beat(conn, "keeper", 9, local(8)); s.tick()
    clk.set(local(8, 19, 59)); s.tick(); assert alert_texts(home, "keepalive") == []
    clk.set(local(8, 20)); s.tick(); clk.set(local(9)); s.tick()
    assert [t[0] for t in alert_texts(home, "keepalive")] == ["cats-eye: the keep-alive has stopped checking in"]
    assert store.get_setting(conn, "keepalive.problem") is not None
    store.beat(conn, "keeper", 9, local(9, 1)); clk.set(local(9, 1)); s.tick()
    assert store.get_setting(conn, "keepalive.problem") is None

def test_no_keep_alive_was_ever_set_up_so_nothing_is_said(home):
    clk = FakeClock(local(8)); s = scheduler_with(home, clock=clk)
    s.tick(); clk.advance(hours=5); s.tick(); clk.advance(seconds=61); s.tick()
    assert alert_texts(home, "keepalive") == []

def test_the_keeper_emails_by_itself_once_when_it_cannot_start_the_scheduler(home, mail_set_up):
    clk = FakeClock(local(8)); sent = []
    for _ in range(2):
        keeper.run(home, clk, spawn=started(beats=False), sleep=lambda s: clk.advance(seconds=s), send=lambda c, s, b: sent.append(s))
    assert sent == ["cats-eye: the scheduler did not start"]

def test_old_runs_and_old_output_are_removed(home):
    conn = db.connect(home)
    old, recent_output, fresh = saved_run(home, ended=local(9) - timedelta(days=91)), saved_run(home, ended=local(9) - timedelta(days=31)), saved_run(home, ended=local(9) - timedelta(days=29))
    store.clean_up(conn, home, local(9))
    assert store.get_run(conn, old.id) is None and not (home / "output" / str(old.id)).exists()
    assert store.get_run(conn, recent_output.id) is not None and not (home / "output" / str(recent_output.id)).exists()
    assert (home / "output" / str(fresh.id) / "try-1.log").exists()

def test_clean_up_never_touches_a_run_that_has_not_ended(home): ...

def test_restart_stops_the_scheduler_and_says_what_happens_next(home):
    with a_scheduler(home) as running:
        code, out = run_cli(home, "restart")
        assert running.wait(timeout=10) == 0
    assert (code, out) == (0, "The scheduler is stopping. The keep-alive starts it again within 5 minutes.\n")
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_watching.py -q`
Expected: FAIL.

- [ ] **Step 3: Write them**

- **Downtime.** `Scheduler` reads its own last heartbeat before writing a new one. After its first tick it looks at the runs that tick made: missed ones, and ones made with `now - due_at >= 60` seconds. If there was an earlier heartbeat, and the gap is 300 seconds or more or either list has something in it, it records one alert of kind `was_down` with `compose_downtime`.
- **Keep-alive watch.** Each tick: if a `keeper` heartbeat exists and is 1200 seconds old or more, and `keepalive.problem` is not set, set it and record an alert of kind `keepalive`: subject `cats-eye: the keep-alive has stopped checking in`, body `The keep-alive last checked in at <time>. cats-eye will not come back after the next restart of this PC until it is fixed. Run: python -m cats_eye doctor`. A younger heartbeat clears the setting.
- **Keeper.** `keeper.run` gets `send=mail.send_now`. When it sets `keeper.problem` and the setting `keeper.alerted` is not set, it sends `cats-eye: <problem>` itself and sets `keeper.alerted`. A send that fails is logged and nothing more. A healthy pass clears both.
- **Clean-up.** Once per local day, at the first tick of the day: delete runs that ended more than 90 days ago (their tries go with them), the output folders of runs that ended more than 30 days ago, sent alerts older than 90 days, and finished requests older than 7 days.
- **`restart`.** Sends `Request("shutdown")`. `handle_requests` marks it done, and the scheduler's loop ends after that tick and returns 0. With no scheduler running it prints `The scheduler is not running.` and returns 1.

- [ ] **Step 4: Run the tests, then all four checks**

- [ ] **Step 5: Commit**

```bash
git add src tests
git commit -m "feat: downtime email, keep-alive watch, keeper's own alert, clean-up, restart"
```

### Task 19: `doctor`, complete

**Files:**
- Modify: `src/cats_eye/doctor.py`
- Test: `tests/test_doctor.py`

**Interfaces:**
- Consumes: `mail.load`, `secrets.get`, `store.jobs`, `alerts.waiting`, `store.get_setting`.
- Produces: `doctor.check_mail(settings: mail.Settings | None, password: str | None, *, smtp=smtplib.SMTP) -> list[Result]`; `doctor.check_jobs(jobs: Mapping[str, Job]) -> list[Result]`. `doctor.checks` now ends with mail, jobs, unsent alerts, and the problems recorded in `keeper.problem` and `keepalive.problem`.

- [ ] **Step 1: Write the failing tests**

```python
def test_mail_that_is_not_set_up_is_a_failure():
    (only,) = doctor.check_mail(None, None)
    assert only.level == "fail" and "python -m cats_eye mail set" in only.text

def test_mail_signs_in_without_sending_anything():
    server = FakeSMTP()
    (only,) = doctor.check_mail(GMAIL, "app-password", smtp=server.factory)
    assert only.level == "ok" and server.calls == ["starttls", "login reports@example.com", "quit"]

def test_mail_that_cannot_sign_in_says_why():
    (only,) = doctor.check_mail(GMAIL, "wrong", smtp=FakeSMTP(login_error="Username and Password not accepted").factory)
    assert only.level == "fail" and "Username and Password not accepted" in only.text and "wrong" not in only.text

def test_jobs_with_something_wrong(tmp_path):
    jobs = {"a": job("a", folder=str(tmp_path / "gone")), "b": job("b", folder=str(tmp_path), on=False),
            "c": job("c", folder=str(tmp_path), start=after("b"))}
    texts = [(r.level, r.text) for r in doctor.check_jobs(jobs)]
    assert ("fail", f"The folder of A does not exist: {tmp_path / 'gone'}") in texts
    assert ("warn", "C waits for a job that is off: B") in texts

def test_unsent_alerts_and_recorded_problems_are_reported(home, fake_keyring):
    conn = db.connect(home)
    alerts.record(conn, "failed", 1, "a", "s", "b", local(9)); alerts.send_pending(conn, local(9))
    store.set_setting(conn, "keeper.problem", "the scheduler did not start")
    text = "\n".join(f"{r.level} {r.text}" for r in doctor.checks(home, FakeClock(local(9, 1))))
    assert "warn 1 alert has not been sent: mail is not set up" in text
    assert "fail The keep-alive reported: the scheduler did not start" in text
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_doctor.py -q`
Expected: the new tests FAIL.

- [ ] **Step 3: Write the checks**

`check_mail` connects with a 15-second limit, calls `starttls` and `login`, then `quit`, and sends nothing. The password never appears in a result.

- [ ] **Step 4: Run the tests, then all four checks**

- [ ] **Step 5: Commit**

```bash
git add src tests
git commit -m "feat: doctor checks mail, jobs, unsent alerts and recorded problems"
```

### Task 20: Acceptance on the target PC

No code. This is the spec's "Done when" for stage 1, done by the owner after pull request 4 is merged. The owner's jobs file stays in the data folder on the target PC and never enters the repository.

- [ ] **Step 1: Update.** `git pull`, `.venv\Scripts\python.exe -m pytest -q`, `python -m cats_eye restart`, then `doctor` after 5 minutes. Expected: no failures.
- [ ] **Step 2: Load the real jobs**, including one chain and one pair that share something. Read `today` before going further: the plan must match what the owner expects.
- [ ] **Step 3: No other task.** In Task Scheduler, the jobs' own old tasks stay disabled. Only `cats-eye keep-alive` is enabled.
- [ ] **Step 4: A normal day.** The chain runs in order and the pair does not overlap. `runs` shows each result and length.
- [ ] **Step 5: A forced failure.** Make one job fail once (a command that exits with code 1). Expected: one email with the job name, the time and the exit code, and nothing else.
- [ ] **Step 6: A restart with nobody logged on.** Restart the PC before a job's time and do not log on. Expected: the job ran. If the restart was during a job: that run is interrupted, and an email said so.
- [ ] **Step 7: A day when the clocks change** cannot be waited for; the tests in Task 8 stand in for it. `doctor` shows the time zone the PC reports.
- [ ] **Step 8: Tell the owner what was confirmed from spec section 15**: items 1 to 4. Item 5 belongs to stage 2.

---

## What this plan leaves for later stages

- The dashboard and everything on it (stage 2), including earlier days as a view and the Dark Reader marker.
- SQL checks, SQL to CSV, saved connections, and secrets that jobs can refer to by name (stage 3).
- The README, the setup guide, the licence, the tray icon and publishing (stage 4).
- Keep-alive setup on macOS and Linux.
