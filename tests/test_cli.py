import argparse
import subprocess
import sys
import tomllib
from contextlib import closing
from pathlib import Path

import pytest

from cats_eye import cli, clock, dashboard, db, store
from cats_eye.dashboard import process
from tests.cli_helpers import run_cli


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
