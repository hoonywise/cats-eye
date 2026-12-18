import argparse
import subprocess
import sys
import threading
import tomllib
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from cats_eye import cli, clock, dashboard, db, store, today
from cats_eye.dashboard import process
from cats_eye.model import RunState
from tests.builders import local
from tests.cli_helpers import ended_elsewhere, morning_in_the_database, run_cli


def test_version(capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit) as stop:
        cli.main(["--version"])
    assert stop.value.code == 0
    assert capsys.readouterr().out.strip() == "cats-eye 0.1.0"


def test_runs_as_a_module():
    done = subprocess.run(
        [sys.executable, "-m", "cats_eye", "--version"], capture_output=True, text=True
    )
    assert (done.returncode, done.stdout.strip()) == (0, "cats-eye 0.1.0")


def test_no_command_shows_help(capsys: pytest.CaptureFixture[str]):
    assert cli.main([]) == 2
    assert "usage: python -m cats_eye" in capsys.readouterr().out


def test_declares_no_launcher_scripts():
    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    project = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]
    assert "scripts" not in project and "gui-scripts" not in project


def test_main_hands_commands_the_clock_it_is_given(monkeypatch: pytest.MonkeyPatch):
    fake = clock.FakeClock(clock.utc(2026, 12, 8, 9))
    seen: list[clock.Clock] = []

    def build() -> argparse.ArgumentParser:
        parser = argparse.ArgumentParser()
        sub = parser.add_subparsers(dest="command")
        sub.add_parser("probe").set_defaults(func=lambda args: seen.append(args.clock) or 0)
        return parser

    monkeypatch.setattr(cli, "build_parser", build)
    assert cli.main(["probe"], clock=fake) == 0
    assert cli.main(["probe"]) == 0
    assert seen[0] is fake and isinstance(seen[1], clock.SystemClock)


def test_nothing_but_the_dashboard_imports_flask():
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, cats_eye.cli, cats_eye.scheduler, cats_eye.keeper, cats_eye.runner, "
            "cats_eye.doctor; "
            "sys.exit(int('flask' in sys.modules or 'waitress' in sys.modules))",
        ]
    )
    assert done.returncode == 0


def test_port_prints_and_saves_the_address(home: Path, capsys: pytest.CaptureFixture[str]):
    assert run_cli(home, "port") == (0, "The dashboard is at http://127.0.0.1:2287\n")
    assert run_cli(home, "port", "8080") == (
        0,
        "The dashboard will be at http://127.0.0.1:8080 once it restarts. "
        "Run: python -m cats_eye restart dashboard\n",
    )
    with closing(db.connect(home)) as conn:
        assert store.get_setting(conn, dashboard.PORT_SETTING) == "8080"
    assert run_cli(home, "port") == (0, "The dashboard is at http://127.0.0.1:8080\n")
    for refused in ("0", "70000"):
        with pytest.raises(SystemExit) as stop:
            run_cli(home, "port", refused)
        assert stop.value.code == 2
        assert "a port is a number from 1 to 65535" in capsys.readouterr().err


def test_port_names_the_port_the_running_dashboard_is_on(home: Path):
    nine = local(9)
    with closing(db.connect(home)) as conn:  # a dashboard on 2287, and `port 8080` since
        store.set_setting(conn, dashboard.PORT_SETTING, "8080")
        store.set_setting(conn, dashboard.SERVING_PORT, "2287")
        store.beat(conn, "dashboard", 4343, nine, started_at=nine)
    assert run_cli(home, "port", clk=clock.FakeClock(nine)) == (
        0,
        "The dashboard is at http://127.0.0.1:2287. It will be at http://127.0.0.1:8080 once it "
        "restarts. Run: python -m cats_eye restart dashboard\n",
    )
    with closing(db.connect(home)) as conn:  # the port it serves on is the one saved
        store.set_setting(conn, dashboard.PORT_SETTING, "2287")
    assert run_cli(home, "port", clk=clock.FakeClock(nine)) == (
        0,
        "The dashboard is at http://127.0.0.1:2287\n",
    )
    with closing(db.connect(home)) as conn:
        store.set_setting(conn, dashboard.PORT_SETTING, "8080")
    later = clock.FakeClock(nine + timedelta(minutes=2))  # its heartbeat is stale: the saved port
    assert run_cli(home, "port", clk=later) == (0, "The dashboard is at http://127.0.0.1:8080\n")


def test_today_is_one_reading_of_the_database(home: Path, monkeypatch: pytest.MonkeyPatch):
    conn = morning_in_the_database(home)  # Refresh is running at 9:30
    (refresh,) = store.recent_runs(conn, "refresh", 1)
    conn.close()
    real = today.shown

    def refresh_ends_first(*args: Any, **kwargs: Any) -> today.Shown:
        # Its runner ends Refresh after the header's counts were read and before the rows are.
        ended_elsewhere(home, "refresh", local(9, 30))
        return real(*args, **kwargs)

    monkeypatch.setattr(today, "shown", refresh_ends_first)
    code, out = run_cli(home, "today", clk=clock.FakeClock(local(9, 30)))
    lines = out.splitlines()
    assert code == 0
    with closing(db.connect(home)) as conn:
        ended = store.get_run(conn, refresh.id)
    assert ended is not None and ended.state is RunState.SUCCEEDED  # it did end meanwhile
    # The header and the rows are the moment the reading began: both say Refresh is running.
    assert lines[0] == "Tuesday, December 8. 1 running, 1 waiting."
    assert [line.split("Refresh")[1].strip() for line in lines if "Refresh" in line] == [
        "running, ends about 10:02 AM"
    ]


def test_the_dashboard_command_runs_it_and_its_port_is_for_that_run_only(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    seen: list[tuple[Path, object, int | None]] = []

    def run(h: Path, c: object, *, port: int | None = None) -> int:
        seen.append((h, c, port))
        return 0

    monkeypatch.setattr(process, "run", run)
    clk = clock.FakeClock(clock.utc(2026, 12, 8, 16))
    assert cli.main(["dashboard"], clock=clk) == 0
    assert cli.main(["dashboard", "--port", "8080"], clock=clk) == 0
    assert seen == [(home, clk, None), (home, clk, 8080)]
    with closing(db.connect(home)) as conn:
        assert store.get_setting(conn, dashboard.PORT_SETTING) is None


# ---------------------------------------------------------------- restart [scheduler|dashboard|all]

NINE = local(9)
DASHBOARD_PID = 4343
DASHBOARD_STOPPING = "The dashboard is stopping. The keep-alive starts it again within 5 minutes.\n"
DASHBOARD_REFUSED = (
    "Not done: the keep-alive is not checking in, so nothing would start the dashboard again. "
    "Run: python -m cats_eye doctor\n"
)


def beat(
    home: Path, part: str, when: datetime, pid: int = 1, started: datetime | None = None
) -> None:
    with closing(db.connect(home)) as conn:
        store.beat(conn, part, pid, when, started_at=started or when)


def end_asked(home: Path) -> str | None:
    with closing(db.connect(home)) as conn:
        return store.get_setting(conn, dashboard.END_ASKED)


def dashboard_beat(home: Path) -> store.Heartbeat | None:
    with closing(db.connect(home)) as conn:
        return store.heartbeat(conn, "dashboard")


@contextmanager
def a_dashboard_that_ends_when_asked(home: Path) -> Iterator[list[str]]:
    """A running dashboard, stood in for by a thread: it started at 8:30 and beat at 9:00 as
    process DASHBOARD_PID. As soon as END_ASKED is set it does what a dashboard asked to end
    does: it removes its heartbeat and END_ASKED. Yields the END_ASKED values it saw."""
    beat(home, "dashboard", NINE, DASHBOARD_PID, started=local(8, 30))
    seen: list[str] = []
    finished = threading.Event()

    def ending() -> None:
        with closing(db.connect(home)) as conn:
            while not finished.wait(0.02):
                asked = store.get_setting(conn, dashboard.END_ASKED)
                if asked is not None:
                    seen.append(asked)
                    with db.transaction(conn):
                        store.clear_heartbeat(conn, "dashboard")
                        store.set_setting(conn, dashboard.END_ASKED, None)
                    return

    thread = threading.Thread(target=ending)
    thread.start()
    try:
        yield seen
    finally:
        finished.set()
        thread.join()


def restart(home: Path, *args: str) -> tuple[int, str]:
    return run_cli(home, "restart", *args, clk=clock.FakeClock(NINE))


def test_restart_dashboard_asks_it_to_end_and_sees_it_stop(home: Path):
    beat(home, "keeper", NINE)
    with a_dashboard_that_ends_when_asked(home) as seen:
        assert restart(home, "dashboard") == (0, DASHBOARD_STOPPING)
    assert seen == [f"{DASHBOARD_PID}:{clock.to_text(local(8, 30))}"]
    assert dashboard_beat(home) is None


def test_restart_dashboard_force_stops_it_with_no_keep_alive(home: Path):
    with a_dashboard_that_ends_when_asked(home) as seen:
        assert restart(home, "dashboard", "--force") == (
            0,
            "The dashboard is stopping. Nothing will start it again until you start it or fix "
            "the keep-alive.\n",
        )
    assert seen == [f"{DASHBOARD_PID}:{clock.to_text(local(8, 30))}"]


def test_restart_dashboard_sees_it_stop_when_another_starts_at_once(home: Path):
    beat(home, "keeper", NINE)
    beat(home, "dashboard", NINE, DASHBOARD_PID)
    finished = threading.Event()

    def replaced() -> None:  # it ends, and the keep-alive starts another before the command looks
        with closing(db.connect(home)) as conn:
            while not finished.wait(0.02):
                if store.get_setting(conn, dashboard.END_ASKED) is not None:
                    with db.transaction(conn):
                        store.clear_heartbeat(conn, "dashboard")
                        store.set_setting(conn, dashboard.END_ASKED, None)
                        store.beat(conn, "dashboard", 5555, NINE, started_at=NINE)
                    return

    thread = threading.Thread(target=replaced)
    thread.start()
    try:
        assert restart(home, "dashboard") == (0, DASHBOARD_STOPPING)
    finally:
        finished.set()
        thread.join()


def test_restart_dashboard_says_when_it_did_not_stop(home: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(cli, "DASHBOARD_STOP_WAIT_S", 0.3)
    beat(home, "keeper", NINE)
    beat(home, "dashboard", NINE, DASHBOARD_PID)  # nothing removes it
    assert restart(home, "dashboard") == (
        1,
        f"Not done: the dashboard (process {DASHBOARD_PID}) did not stop. End that process, or "
        "restart the PC; the keep-alive then starts the current version.\n",
    )
    assert end_asked(home) is None


def test_restart_dashboard_force_says_when_it_did_not_stop(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(cli, "DASHBOARD_STOP_WAIT_S", 0.3)
    beat(home, "dashboard", NINE, DASHBOARD_PID)  # no keep-alive, and nothing removes it
    assert restart(home, "dashboard", "--force") == (
        1,
        f"Not done: the dashboard (process {DASHBOARD_PID}) did not stop. End that process, or "
        "restart the PC; nothing will start the dashboard again until you start it or fix the "
        "keep-alive.\n",
    )
    assert end_asked(home) is None


@pytest.mark.parametrize("last_beat", [None, NINE - timedelta(seconds=60)], ids=["none", "stale"])
def test_restart_dashboard_with_none_running(home: Path, last_beat: datetime | None):
    beat(home, "keeper", NINE)
    if last_beat is not None:
        beat(home, "dashboard", last_beat, DASHBOARD_PID)
    assert restart(home, "dashboard") == (1, "The dashboard is not running.\n")
    assert end_asked(home) is None


def test_restart_dashboard_is_refused_without_a_keep_alive(home: Path):
    beat(home, "keeper", NINE - timedelta(minutes=10))  # two passes missed
    beat(home, "dashboard", NINE, DASHBOARD_PID)
    assert restart(home, "dashboard") == (1, DASHBOARD_REFUSED)
    assert end_asked(home) is None
    beat_after = dashboard_beat(home)
    assert beat_after is not None and beat_after.pid == DASHBOARD_PID


def test_restart_all_does_both(home: Path):
    # No scheduler is running, so that part is not done; the dashboard's part is still done.
    beat(home, "keeper", NINE)
    with a_dashboard_that_ends_when_asked(home) as seen:
        assert restart(home, "all") == (
            1,
            "The scheduler is not running.\n" + DASHBOARD_STOPPING,
        )
    assert len(seen) == 1


def test_restart_all_returns_the_larger_code(home: Path, monkeypatch: pytest.MonkeyPatch):
    done: list[str] = []

    def part(name: str, code: int) -> Callable[[argparse.Namespace], int]:
        def restart_part(args: argparse.Namespace) -> int:
            done.append(name)
            return code

        return restart_part

    for scheduler_code, dashboard_code in ((0, 0), (1, 0), (0, 1)):
        done.clear()
        monkeypatch.setattr(cli, "_restart_scheduler", part("scheduler", scheduler_code))
        monkeypatch.setattr(cli, "_restart_dashboard", part("dashboard", dashboard_code))
        assert restart(home, "all")[0] == max(scheduler_code, dashboard_code)
        assert done == ["scheduler", "dashboard"]


def test_restart_all_is_refused_for_both_without_a_keep_alive(home: Path):
    beat(home, "dashboard", NINE, DASHBOARD_PID)
    assert restart(home, "all") == (
        1,
        "Not done: the keep-alive is not checking in, so nothing would start the scheduler "
        "again. Run: python -m cats_eye doctor\n" + DASHBOARD_REFUSED,
    )
    assert end_asked(home) is None


@pytest.mark.parametrize("words", [(), ("scheduler",)], ids=["alone", "scheduler"])
def test_restart_alone_still_means_the_scheduler(home: Path, words: tuple[str, ...]):
    beat(home, "keeper", NINE)
    beat(home, "dashboard", NINE, DASHBOARD_PID)
    assert restart(home, *words) == (1, "The scheduler is not running.\n")
    assert end_asked(home) is None  # the dashboard was not asked to end
    with closing(db.connect(home)) as conn:
        kinds = [row["kind"] for row in conn.execute("SELECT kind FROM requests")]
    assert kinds == ["shutdown"]


def test_restart_names_only_what_it_can_restart(home: Path, capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit) as stop:
        restart(home, "runner")
    assert stop.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


def test_a_keepalive_beat_dated_ahead_counts_as_silent(home: Path):
    """The PC clock was 3 hours fast when the keep-alive last checked in, then set right: the
    beat is dated ahead of now, so it says nothing about the keep-alive working now."""
    beat(home, "keeper", NINE + timedelta(hours=3))
    beat(home, "dashboard", NINE, DASHBOARD_PID)
    assert restart(home, "dashboard") == (1, DASHBOARD_REFUSED)
    assert end_asked(home) is None


@pytest.mark.parametrize(
    ("minutes", "allowed", "level"), [(5, True, "ok"), (12, False, "warn"), (25, False, "fail")]
)
def test_restart_and_doctor_agree_on_a_quiet_keep_alive(
    home: Path,
    fake_keyring,  # type: ignore[no-untyped-def]
    minutes: int,
    allowed: bool,
    level: str,
):
    from cats_eye import doctor

    beat(home, "keeper", NINE - timedelta(minutes=minutes))
    with a_dashboard_that_ends_when_asked(home):  # when allowed, it ends at once
        said = restart(home, "dashboard")
    assert said == ((0, DASHBOARD_STOPPING) if allowed else (1, DASHBOARD_REFUSED))
    results = doctor.checks(home, clock.FakeClock(NINE))
    (keeper,) = [r for r in results if r.text.startswith("Keep-alive:")]
    assert keeper.level == level
    if level == "warn":
        assert "restart will be refused" in keeper.text
