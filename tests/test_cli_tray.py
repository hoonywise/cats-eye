"""The `tray` command, on every platform: the Windows part is replaced by a fake."""

import sys
from datetime import tzinfo
from pathlib import Path

import pytest

from cats_eye import tray, tray_win
from cats_eye.clock import Clock, SystemClock
from tests.builders import LA
from tests.cli_helpers import run_cli


def test_tray_says_it_is_windows_only_elsewhere(home: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(tray, "PLATFORM", "darwin")
    assert run_cli(home, "tray") == (1, "The tray icon is Windows only.\n")


@pytest.mark.parametrize(
    ("python", "windowless"), [("python.exe", False), ("pythonw.exe", True), ("PythonW.exe", True)]
)
def test_tray_shows_the_icon_of_the_data_folder(
    python: str, windowless: bool, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    asked: list[tuple[Path, Clock, tzinfo, bool]] = []

    def show(home: Path, clock: Clock, tz: tzinfo, *, windowless: bool) -> int:
        asked.append((home, clock, tz, windowless))
        return 0

    clock = SystemClock()
    monkeypatch.setattr(tray, "PLATFORM", "win32")
    monkeypatch.setattr(tray_win, "show", show, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / python))
    assert run_cli(home, "tray", clk=clock) == (0, "")
    assert asked == [(home, clock, LA, windowless)]
