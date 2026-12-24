"""Helpers for the tests of the command line and of `today`."""

import contextlib
import io
import os
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from cats_eye import cli, db, rules, store
from cats_eye.clock import Clock
from cats_eye.model import Run, RunState, State
from tests.builders import LA, World, local
from tests.helpers import wait_until
from tests.test_forecast import USUAL, morning
from tests.test_jobsfile import EXAMPLE

KEYRING_OFF = "keyring.backends.null.Keyring"


def file_with_folder(tmp_path: Path, folder: str, name: str = "jobs.toml") -> Path:
    """A jobs file whose jobs all say this folder, as given (it need not exist)."""
    text = EXAMPLE
    for old in ("C:\\work\\warehouse", "C:\\work\\dashboards", "C:\\work\\vendor"):
        text = text.replace(old, folder)
    path = tmp_path / name
    path.write_text(text)
    return path


def loaded(home: Path, tmp_path: Path, *, clk: Clock | None = None) -> Path:
    """Load the example jobs, with folders that exist, as `jobs load` does."""
    folder = tmp_path / "work"
    folder.mkdir(exist_ok=True)
    path = file_with_folder(tmp_path, str(folder))
    code, out = run_cli(home, "jobs", "load", str(path), clk=clk)
    assert (code, out) == (0, "4 jobs loaded.\n"), out
    return path


def run_cli(home: Path, *args: str, clk: Clock | None = None) -> tuple[int, str]:
    """`cats_eye --home HOME args` in this process, in the zone LA: the code and what it printed."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = cli.main(["--home", str(home), *args], clock=clk, tz=LA)
    return code, out.getvalue()


@contextlib.contextmanager
def a_scheduler(home: Path) -> Iterator[subprocess.Popen[bytes]]:
    """A real scheduler in a child process on this data folder. It is ended afterwards."""
    env = {**os.environ, "PYTHON_KEYRING_BACKEND": KEYRING_OFF, "CATS_EYE_HOME": str(home)}
    child = subprocess.Popen(
        [sys.executable, "-m", "cats_eye", "--home", str(home), "scheduler"],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:

        def beating() -> bool:
            conn = db.connect(home)
            try:
                return store.heartbeat(conn, "scheduler") is not None
            finally:
                conn.close()

        wait_until(beating, seconds=20)
        yield child
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


def saved(
    home: Path, world: World, estimates: dict[str, int | None] | None = None
) -> sqlite3.Connection:
    """The world's state saved to the database, each job's estimate as given, and a try for each
    run that started (it ended with its state's name, exit code 0). Returns an open connection."""
    given = estimates or {}
    jobs = {
        key: replace(j, usual_length_s=given.get(key, j.usual_length_s))
        for key, j in world.state.jobs.items()
    }
    after = replace(world.state, jobs=jobs)
    conn = db.connect(home)
    empty = State({}, (), (), local(0), local(0))
    with db.transaction(conn):
        ids = store.save_state(conn, empty, after, world.now)
    for run in after.runs:
        save_try(conn, run, ids.get(run.id, run.id))
    return conn


def removed(conn: sqlite3.Connection, key: str, now: datetime) -> None:
    """The job `key` is marked removed in the database, as `store.save_state` marks it, with no
    rule run: its row and its runs are kept and a running run goes on, but unlike a real removal
    (`rules._take_jobs`) a waiting run is not ended and its unused changes are not dropped."""
    before = store.load_state(conn, now)
    after = replace(before, jobs={k: j for k, j in before.jobs.items() if k != key})
    with db.transaction(conn):
        store.save_state(conn, before, after, now)


def save_try(conn: sqlite3.Connection, run: Run, run_id: int, number: int = 1) -> None:
    """A try for the run, if it started: ended when the run has ended."""
    if run.started_at is None:
        return
    try_id = store.add_try(
        conn, run_id, number, run.started_at, f"output/{run_id}/try-{number}.log"
    )
    if run.ended_at is not None:
        store.end_try(conn, try_id, run.ended_at, 0, run.state.value)


def morning_in_the_database(home: Path) -> sqlite3.Connection:
    """The forecast tests' morning (9:30) saved to the database, with each job's usual length as
    its estimate. Returns an open connection."""
    return saved(home, morning(), dict(USUAL))


def ended_elsewhere(home: Path, job_key: str, now: datetime, *, exit_code: int = 0) -> None:
    """The job's running try ends with `exit_code`, written through a connection of its own as its
    runner writes it: the try's end and the run's new state in one write. The database must exist
    already."""
    with contextlib.closing(db.connect(home)) as other, db.transaction(other):
        (run,) = [r for r in store.recent_runs(other, job_key, 10) if r.state is RunState.RUNNING]
        job = store.get_job(other, job_key)
        assert job is not None
        ended = rules.finish_try(run, job, now, exit_code=exit_code)
        store.end_try(other, store.tries(other, run.id)[-1].id, now, exit_code, ended.state.value)
        assert store.save_run(other, ended, only_if_try=run.tries_used)
