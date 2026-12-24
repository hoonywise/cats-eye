"""The `tray` commands and `restart tray`, on every platform: the Windows part is replaced by a
fake."""

import argparse
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Sequence
from contextlib import closing
from datetime import tzinfo
from pathlib import Path, PurePath, PureWindowsPath

import pytest

from cats_eye import cli, db, doctor, paths, proc, tray, tray_win
from cats_eye.clock import Clock, SystemClock
from tests.builders import LA
from tests.cli_helpers import run_cli

PYTHON = Path("/py/python.exe")
PYTHONW = Path("/py/pythonw.exe")
THROUGH_PYTHON = (
    "pythonw.exe is missing or not signed, so the tray starts through python.exe: a window shows "
    "for a moment at sign-in.\n"
)
DID_NOT_CLOSE = "It may have been started as an administrator: right-click it and close it there.\n"


class Windows:
    """Stands in for Windows: the value in the `Run` key, the data folder's icon in this session
    and the signature of `pythonw.exe`. It is its own `tray.RunKey`."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.value: str | None = None
        self.policy: bool | None = False
        self.off = False  # the start is switched off in Windows' Startup apps
        self.registry_fails: OSError | None = None
        self.icon = False  # one is showing
        self.icon_shows = True  # one that is started shows
        self.icon_closes = True  # one that is asked to close does
        self.closed_by_hand = False  # the icon goes just before it is asked to close
        self.start_fails: Exception | None = None
        self.status: str | None = "Valid"
        self.checked: list[PurePath] = []  # the files whose signature was asked for
        self.started: list[list[str]] = []
        self.done: list[str] = []  # what changed, in order
        monkeypatch.setattr(tray, "PLATFORM", "win32")
        monkeypatch.setattr(tray, "windows_parts", self._parts)
        monkeypatch.setattr(sys, "executable", str(PYTHON))
        monkeypatch.setattr(cli, "TRAY_START_WAIT_S", 0.2)

    def _parts(self, home: Path) -> tray.WindowsParts:
        return tray.WindowsParts(
            key=self,
            showing=lambda: self.icon,
            close=self._close,
            start=self._start,
            signed=self._signed,
        )

    def get(self) -> str | None:
        self._registry()
        return self.value

    def set(self, value: str) -> None:
        self._registry()
        self.value = value
        self.done.append("saved")

    def delete(self) -> bool:
        self._registry()
        there, self.value = self.value is not None, None
        if there:
            self.done.append("removed")
        return there

    def policy_off(self) -> bool | None:
        return self.policy

    def switched_off(self) -> bool:
        return self.off

    def _registry(self) -> None:
        if self.registry_fails is not None:
            raise self.registry_fails

    def _close(self) -> bool:
        if self.closed_by_hand:
            self.icon = False
        if not self.icon or not self.icon_closes:
            return False
        self.icon = False
        self.done.append("closed")
        return True

    def _start(self, args: Sequence[str]) -> None:
        if self.start_fails is not None:
            raise self.start_fails
        self.started.append(list(args))
        self.done.append("started")
        self.icon = self.icon_shows

    def _signed(self, file: PurePath) -> str | None:
        self.checked.append(file)
        return self.status


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> Windows:
    return Windows(monkeypatch)


def shows_it(python: Path, home: Path) -> list[str]:
    return [str(python), "-m", "cats_eye", "--home", str(home), "tray"]


def did_not_start(home: Path, why: str = "") -> str:
    logs = paths.logs_dir(home)
    return f"The tray icon did not start{why}. See {logs / 'tray.out'} and {logs / 'tray.log'}.\n"


# ---------------------------------------------------------------- tray


@pytest.mark.parametrize(
    "words", [("tray",), ("tray", "on"), ("tray", "off"), ("restart", "tray")], ids=" ".join
)
def test_tray_says_it_is_windows_only_elsewhere(
    words: tuple[str, ...], home: Path, windows: Windows, monkeypatch: pytest.MonkeyPatch
):
    windows.icon = True
    monkeypatch.setattr(tray, "PLATFORM", "darwin")
    assert run_cli(home, *words) == (1, "The tray icon is Windows only.\n")
    assert windows.done == []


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


def test_tray_takes_on_or_off_only(home: Path, capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit) as stop:
        run_cli(home, "tray", "maybe")
    assert stop.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


# ---------------------------------------------------------------- tray on


def saved_words(value: str, replaced: str = "") -> str:
    folder = doctor.home_argument(value)  # given with --home, as `run_cli` does
    return (
        "Saved, for the tray icon to start at each sign-in, as the value cats-eye in\n"
        r"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Run:"
        f"\n  {value}\n{replaced}"
        f'To undo this, run: python -m cats_eye --home "{folder}" tray off\n'
    )


def test_tray_on_writes_the_windowless_python_and_starts_the_icon(home: Path, windows: Windows):
    code, out = run_cli(home, "tray", "on")
    value = tray.run_value(PYTHONW, home)
    assert (code, out) == (0, saved_words(value) + "The tray icon is showing.\n")
    assert windows.value == value
    assert windows.started == [shows_it(PYTHONW, home)]
    assert windows.done == ["saved", "started"]
    assert windows.checked == [PYTHONW]


@pytest.mark.parametrize("status", ["NotSigned", None])
@pytest.mark.parametrize("executable", [PYTHON, PYTHONW])
def test_tray_on_uses_python_when_pythonw_is_missing_or_not_signed(
    status: str | None,
    executable: Path,
    home: Path,
    windows: Windows,
    monkeypatch: pytest.MonkeyPatch,
):
    """Also when `tray on` itself runs under `pythonw.exe`: then it is the one beside it."""
    monkeypatch.setattr(sys, "executable", str(executable))
    windows.status = status
    code, out = run_cli(home, "tray", "on")
    value = tray.run_value(PYTHON, home)
    assert (code, out) == (0, saved_words(value) + THROUGH_PYTHON + "The tray icon is showing.\n")
    assert windows.value == value
    assert windows.started == [shows_it(PYTHON, home)]
    assert windows.checked == [PYTHONW]


def test_tray_on_does_not_start_a_second_icon(home: Path, windows: Windows):
    windows.icon = True
    code, out = run_cli(home, "tray", "on")
    value = tray.run_value(PYTHONW, home)
    assert (code, out) == (0, saved_words(value) + "The tray icon is already showing.\n")
    assert windows.value == value
    assert windows.started == []


def test_tray_on_says_when_a_policy_keeps_programs_from_starting_at_sign_in(
    home: Path, windows: Windows
):
    windows.policy = True
    code, out = run_cli(home, "tray", "on")
    assert (code, out) == (
        0,
        saved_words(tray.run_value(PYTHONW, home))
        + "A policy keeps programs from starting at sign-in on this PC, so start the icon after "
        "each sign-in with: python -m cats_eye tray\n"
        "The tray icon is showing.\n",
    )
    assert windows.done == ["saved", "started"]
    windows.policy = None  # it could not be read: nothing is said of what is not known
    assert "A policy keeps" not in run_cli(home, "tray", "on")[1]


SWITCHED_OFF = (
    "It is switched off in Windows' Startup apps, so it will not start at sign-in until you "
    "switch it on in Settings > Apps > Startup.\n"
)


@pytest.mark.parametrize("icon", [False, True])
def test_tray_on_says_when_the_start_is_switched_off_in_windows(
    icon: bool, home: Path, windows: Windows
):
    windows.off = True
    windows.icon = icon
    code, out = run_cli(home, "tray", "on")
    shown = "The tray icon is already showing.\n" if icon else "The tray icon is showing.\n"
    assert (code, out) == (0, saved_words(tray.run_value(PYTHONW, home)) + shown + SWITCHED_OFF)
    assert windows.done == (["saved"] if icon else ["saved", "started"])


def test_tray_on_does_not_send_to_startup_apps_when_a_policy_is_what_stops_the_start(
    home: Path, windows: Windows
):
    windows.off = windows.policy = True
    code, out = run_cli(home, "tray", "on")
    assert code == 0 and "A policy keeps" in out
    assert SWITCHED_OFF not in out


@pytest.mark.parametrize("length", [260, 261])
def test_tray_on_saves_no_value_that_windows_would_not_run(
    length: int, home: Path, windows: Windows, monkeypatch: pytest.MonkeyPatch
):
    def python(folder: str) -> Path:
        return Path(f"/{folder}/pythonw.exe")

    shortest = len(tray.run_value(python("p"), home))
    executable = python("p" * (1 + length - shortest))
    monkeypatch.setattr(sys, "executable", str(executable))
    windows.value = "as it was"
    code, out = run_cli(home, "tray", "on")
    if length == 260:
        assert code == 0
        assert windows.value == tray.run_value(executable, home) and len(windows.value) == 260
        return
    assert (code, out) == (
        1,
        "Not done: the command to start the icon at sign-in is 261 characters long, and Windows "
        "runs none longer than 260. Use a data folder or a Python with a shorter path, or start "
        "the icon after each sign-in with: python -m cats_eye tray\n",
    )
    assert windows.value == "as it was"
    assert windows.done == []


@pytest.mark.parametrize("home_given", [True, False])
def test_what_tray_on_says_undoes_it_does(
    home_given: bool, home: Path, windows: Windows, capsys: pytest.CaptureFixture[str]
):
    """Typed as it is told, also when the data folder was given with --home: a `tray off` for
    another folder would leave the value."""
    if home_given:
        home = home.parent / "given home"  # not the one CATS_EYE_HOME names
    assert cli.main([*(["--home", str(home)] if home_given else []), "tray", "on"]) == 0
    assert windows.value == tray.run_value(PYTHONW, home)
    (undo,) = [line for line in capsys.readouterr().out.splitlines() if "To undo" in line]
    words = doctor.split_windows_command_line(undo.partition("run: ")[2])
    assert words[:3] == ["python", "-m", "cats_eye"]
    assert cli.main(words[3:]) == 0
    assert (windows.value, windows.icon) == (None, False)


def test_tray_on_says_when_it_replaces_the_value_of_another_data_folder(
    home: Path, windows: Windows
):
    other = home.parent / "other home"
    windows.value = tray.run_value(PYTHONW, other)
    code, out = run_cli(home, "tray", "on")
    value = tray.run_value(PYTHONW, home)
    replaced = f"It replaces the one for the data folder {other}.\n"
    assert (code, out) == (0, saved_words(value, replaced) + "The tray icon is showing.\n")
    assert windows.value == value


@pytest.mark.parametrize(
    "value", ["another python", "another spelling", "no data folder", "a broken data folder"]
)
def test_tray_on_says_nothing_of_a_value_that_is_not_another_data_folder_s(
    value: str, home: Path, windows: Windows
):
    windows.value = values_of_no_other_folder(home)[value]
    code, out = run_cli(home, "tray", "on")
    assert code == 0 and out.startswith(saved_words(tray.run_value(PYTHONW, home)))


def values_of_no_other_folder(home: Path) -> dict[str, str]:
    return {
        "another python": tray.run_value(Path("/other/python.exe"), home),
        "another spelling": tray.run_value(PYTHON, home / "logs" / "..").upper(),
        "no data folder": "/other/python.exe -m cats_eye tray",
        "a broken data folder": '/other/python.exe -m cats_eye --home "D:\\" tray',
    }


def test_tray_on_starts_nothing_when_the_value_cannot_be_saved(home: Path, windows: Windows):
    windows.registry_fails = PermissionError(13, "Access is denied")
    assert run_cli(home, "tray", "on") == (
        1,
        "Not done: the sign-in value could not be saved: Access is denied.\n",
    )
    assert windows.done == []


def test_tray_on_says_when_the_icon_did_not_start(home: Path, windows: Windows):
    windows.icon_shows = False
    code, out = run_cli(home, "tray", "on")
    assert (code, out) == (1, saved_words(tray.run_value(PYTHONW, home)) + did_not_start(home))
    assert windows.done == ["saved", "started"]


@pytest.mark.parametrize(
    ("error", "why"),
    [
        (FileNotFoundError(2, "The file is not there"), "The file is not there"),
        (OSError(), "OSError"),
        (proc.CannotStart("a made-up reason"), "a made-up reason"),
    ],
)
def test_tray_on_says_why_the_icon_could_not_be_started(
    error: Exception, why: str, home: Path, windows: Windows
):
    windows.start_fails = error
    code, out = run_cli(home, "tray", "on")
    assert code == 1
    assert out == saved_words(tray.run_value(PYTHONW, home)) + did_not_start(home, f": {why}")


def test_tray_on_waits_for_an_icon_that_takes_a_moment(
    home: Path, windows: Windows, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(cli, "TRAY_START_WAIT_S", 30.0)
    looks = iter([False, False, False, True])  # before the start, then while it starts
    real = tray.windows_parts

    def parts(home: Path) -> tray.WindowsParts:
        made = real(home)
        return tray.WindowsParts(made.key, lambda: next(looks), made.close, made.start, made.signed)

    monkeypatch.setattr(tray, "windows_parts", parts)
    code, out = run_cli(home, "tray", "on")
    assert code == 0 and out.endswith("The tray icon is showing.\n")
    assert next(looks, None) is None


# ---------------------------------------------------------------- tray off

REMOVED = "The sign-in value is removed: the tray icon no longer starts at sign-in.\n"
NONE_SET = "The tray icon was not set to start at sign-in.\n"


def test_tray_off_removes_the_value_and_closes_the_icon(home: Path, windows: Windows):
    windows.value = "a value"
    windows.icon = True
    assert run_cli(home, "tray", "off") == (0, REMOVED + "The tray icon is closed.\n")
    assert windows.done == ["removed", "closed"]


@pytest.mark.parametrize("value", ["a value", None])
@pytest.mark.parametrize("icon", [True, False])
def test_tray_off_says_what_there_was_to_do(
    value: str | None, icon: bool, home: Path, windows: Windows
):
    windows.value = value
    windows.icon = icon
    code, out = run_cli(home, "tray", "off")
    assert code == 0
    assert out == (REMOVED if value else NONE_SET) + (
        "The tray icon is closed.\n" if icon else "No tray icon was showing in this session.\n"
    )


@pytest.mark.parametrize("icon", [True, False])
def test_tray_off_leaves_the_value_of_another_data_folder(icon: bool, home: Path, windows: Windows):
    """It starts that folder's icon. The icon of this one is closed all the same."""
    other = home.parent / "other home"
    windows.value = value = tray.run_value(PYTHONW, other)
    windows.icon = icon
    assert run_cli(home, "tray", "off") == (
        0,
        f"The sign-in value starts the icon of another data folder ({other}), so it was left. "
        f'To remove it, run: python -m cats_eye --home "{other}" tray off\n'
        + ("The tray icon is closed.\n" if icon else "No tray icon was showing in this session.\n"),
    )
    assert windows.value == value


def test_the_command_for_the_other_data_folder_can_be_pasted_for_a_whole_drive(
    home: Path, windows: Windows
):
    windows.value = tray.run_value(PYTHONW, PureWindowsPath("D:/"))
    out = run_cli(home, "tray", "off")[1]
    command = out.splitlines()[0].partition("run: ")[2]
    assert doctor.split_windows_command_line(command)[3:] == ["--home", "D:\\", "tray", "off"]


@pytest.mark.parametrize(
    "value", ["another python", "another spelling", "no data folder", "a broken data folder"]
)
def test_tray_off_removes_a_value_that_is_not_another_data_folder_s(
    value: str, home: Path, windows: Windows
):
    windows.value = values_of_no_other_folder(home)[value]
    assert run_cli(home, "tray", "off")[1].startswith(REMOVED)
    assert windows.value is None


def test_tray_off_says_when_the_icon_did_not_close(home: Path, windows: Windows):
    windows.value = "a value"
    windows.icon = True
    windows.icon_closes = False
    assert run_cli(home, "tray", "off") == (
        1,
        REMOVED + "The tray icon did not close. " + DID_NOT_CLOSE,
    )
    assert windows.value is None


def test_tray_off_closes_the_icon_when_the_value_cannot_be_removed(home: Path, windows: Windows):
    windows.registry_fails = PermissionError(13, "Access is denied")
    windows.icon = True
    assert run_cli(home, "tray", "off") == (
        1,
        "The sign-in value could not be removed: Access is denied.\nThe tray icon is closed.\n",
    )


def test_an_icon_closed_by_hand_in_that_moment_counts_as_closed(home: Path, windows: Windows):
    windows.closed_by_hand = True
    windows.icon = True
    assert run_cli(home, "restart", "tray") == (0, RESTARTED)
    assert windows.done == ["started"]
    assert run_cli(home, "tray", "off") == (0, NONE_SET + "The tray icon is closed.\n")


# ---------------------------------------------------------------- restart tray, restart all

RESTARTED = "The tray icon was closed and started again.\n"


@pytest.fixture
def pythons(tmp_path: Path, windows: Windows, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder with a python.exe, which this cats-eye runs under, and a pythonw.exe."""
    folder = tmp_path / "Python"
    folder.mkdir()
    for name in ("python.exe", "pythonw.exe"):
        (folder / name).touch()
    monkeypatch.setattr(sys, "executable", str(folder / "python.exe"))
    return folder


@pytest.mark.parametrize(
    ("value", "status", "started"),
    [
        # one that `tray on` would write here, in either form: the Python it names
        (lambda py, home: tray.run_value(py / "python.exe", home), "Valid", "python.exe"),
        (lambda py, home: tray.run_value(py / "pythonw.exe", home), "NotSigned", "pythonw.exe"),
        (
            lambda py, home: tray.run_value(py / "pythonw.exe", home).upper(),
            "NotSigned",
            "pythonw.exe",
        ),
        # else the Python that `tray on` would choose
        (lambda py, home: None, "Valid", "pythonw.exe"),
        (lambda py, home: None, "NotSigned", "python.exe"),
        (
            lambda py, home: tray.run_value(py / "other" / "pythonw.exe", home),
            "NotSigned",
            "python.exe",
        ),
        (
            lambda py, home: tray.run_value(py / "python.exe", home / "other"),
            "Valid",
            "pythonw.exe",
        ),
    ],
    ids=["python", "pythonw", "case", "none", "none, not signed", "other python", "other folder"],
)
@pytest.mark.parametrize("force", [(), ("--force",)], ids=["", "force"])  # it means nothing here
def test_restart_tray_closes_and_starts_the_icon_again(
    force: tuple[str, ...],
    value: Callable[[Path, Path], str | None],
    status: str,
    started: str,
    home: Path,
    windows: Windows,
    pythons: Path,
):
    windows.icon = True
    windows.value = value(pythons, home)
    windows.status = status
    assert run_cli(home, "restart", "tray", *force) == (0, RESTARTED)
    assert windows.done == ["closed", "started"]
    assert windows.started == [shows_it(pythons / started, home)]
    assert windows.value == value(pythons, home)


def test_restart_tray_does_not_start_a_python_that_is_gone(
    home: Path, windows: Windows, pythons: Path
):
    """The value names a `pythonw.exe` that a new Python did not bring: the icon that is showing
    would close, and none start."""
    windows.icon = True
    windows.value = tray.run_value(pythons / "pythonw.exe", home)
    windows.status = None  # as for a file that is not there
    (pythons / "pythonw.exe").unlink()
    assert run_cli(home, "restart", "tray") == (0, RESTARTED)
    assert windows.started == [shows_it(pythons / "python.exe", home)]


def test_restart_tray_with_no_icon_is_refused(home: Path, windows: Windows):
    windows.value = tray.run_value(PYTHONW, home)
    assert run_cli(home, "restart", "tray") == (
        1,
        "Not done: no tray icon is showing in this session. Start it with: "
        "python -m cats_eye tray\n",
    )
    assert windows.done == []


def test_restart_tray_starts_none_when_the_icon_did_not_close(home: Path, windows: Windows):
    windows.icon = True
    windows.icon_closes = False
    assert run_cli(home, "restart", "tray") == (
        1,
        "Not done: the tray icon did not close, so none was started. " + DID_NOT_CLOSE,
    )
    assert windows.done == []


def test_restart_tray_says_when_the_icon_did_not_start(home: Path, windows: Windows):
    windows.icon = True
    windows.icon_shows = False
    assert run_cli(home, "restart", "tray") == (1, did_not_start(home))
    assert windows.done == ["closed", "started"]


def test_restart_tray_works_when_the_value_cannot_be_read(home: Path, windows: Windows):
    windows.icon = True
    windows.registry_fails = PermissionError(13, "Access is denied")
    assert run_cli(home, "restart", "tray") == (0, RESTARTED)
    assert windows.started == [shows_it(PYTHONW, home)]


def other_parts(monkeypatch: pytest.MonkeyPatch, scheduler: int, dashboard: int) -> None:
    """`restart`'s other two parts, each giving this code and saying so."""

    def part(name: str, code: int) -> Callable[[argparse.Namespace], int]:
        def restart(args: argparse.Namespace) -> int:
            print(f"{name}: {code}")
            return code

        return restart

    monkeypatch.setattr(cli, "_restart_scheduler", part("scheduler", scheduler))
    monkeypatch.setattr(cli, "_restart_dashboard", part("dashboard", dashboard))


def test_restart_all_restarts_a_showing_icon_and_says_nothing_of_a_missing_one(
    home: Path, windows: Windows, monkeypatch: pytest.MonkeyPatch
):
    other_parts(monkeypatch, 0, 0)
    both = "scheduler: 0\ndashboard: 0\n"
    assert run_cli(home, "restart", "all") == (0, both)
    assert windows.done == []
    windows.icon = True
    assert run_cli(home, "restart", "all") == (0, both + RESTARTED)
    assert windows.done == ["closed", "started"]
    windows.icon_closes = False
    code, out = run_cli(home, "restart", "all")
    assert code == 1 and out.startswith(both + "Not done: the tray icon did not close")


@pytest.mark.parametrize(("scheduler", "dashboard"), [(4, 1), (1, 4)])
def test_restart_all_restarts_the_icon_when_the_other_parts_were_refused(
    scheduler: int, dashboard: int, home: Path, windows: Windows, monkeypatch: pytest.MonkeyPatch
):
    other_parts(monkeypatch, scheduler, dashboard)
    windows.icon = True
    code, out = run_cli(home, "restart", "all")
    assert code == 4 and out.endswith(RESTARTED)


def test_restart_all_restarts_the_icon_when_the_database_cannot_be_opened(
    home: Path, windows: Windows, capsys: pytest.CaptureFixture[str]
):
    """Another part's error comes out as it does with no icon showing."""
    db.connect(home).close()
    with closing(sqlite3.connect(paths.db_file(home))) as conn:
        conn.execute(f"PRAGMA user_version = {db.SCHEMA_VERSION + 1}")
    with pytest.raises(db.NewerDatabase):
        cli.main(["--home", str(home), "restart", "all"])
    assert (windows.done, capsys.readouterr().out) == ([], "")
    windows.icon = True
    with pytest.raises(db.NewerDatabase):
        cli.main(["--home", str(home), "restart", "all"])
    assert (windows.done, capsys.readouterr().out) == (["closed", "started"], RESTARTED)


def test_restart_all_stopped_with_ctrl_c_leaves_the_icon_alone(
    home: Path, windows: Windows, monkeypatch: pytest.MonkeyPatch
):
    def interrupted(args: argparse.Namespace) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_restart_scheduler", interrupted)
    windows.icon = True
    with pytest.raises(KeyboardInterrupt):
        run_cli(home, "restart", "all")
    assert windows.done == []


def test_restart_all_says_nothing_of_the_tray_elsewhere(
    home: Path, windows: Windows, monkeypatch: pytest.MonkeyPatch
):
    def never(home: Path) -> tray.WindowsParts:
        raise AssertionError("the Windows part was asked for")

    other_parts(monkeypatch, 0, 0)
    monkeypatch.setattr(tray, "windows_parts", never)
    monkeypatch.setattr(tray, "PLATFORM", "darwin")
    assert run_cli(home, "restart", "all") == (0, "scheduler: 0\ndashboard: 0\n")


def test_restart_of_the_other_parts_leaves_the_icon_alone(
    home: Path, windows: Windows, monkeypatch: pytest.MonkeyPatch
):
    other_parts(monkeypatch, 0, 0)
    windows.icon = True
    for words in ((), ("scheduler",), ("dashboard",)):
        assert run_cli(home, "restart", *words)[0] == 0
    assert windows.done == []


def test_the_commands_help_names_the_tray(home: Path, capsys: pytest.CaptureFixture[str]):
    for words, expected in (
        (("--help",), "restart the tray icon"),
        (("tray", "--help"), "{on,off}"),
        (("restart", "--help"), "{scheduler,dashboard,tray,all}"),
    ):
        with pytest.raises(SystemExit) as stop:
            cli.main(words)
        assert stop.value.code == 0
        assert expected in " ".join(capsys.readouterr().out.split())


def test_the_command_line_does_not_load_the_windows_part():
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, cats_eye.cli; sys.exit(int('cats_eye.tray_win' in sys.modules))",
        ]
    )
    assert done.returncode == 0
