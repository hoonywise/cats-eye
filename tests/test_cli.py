import argparse
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from cats_eye import cli, clock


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
