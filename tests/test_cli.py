import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from cats_eye import cli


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
    project = tomllib.loads(Path("pyproject.toml").read_text())["project"]
    assert "scripts" not in project and "gui-scripts" not in project
