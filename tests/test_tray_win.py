"""The tray icon on Windows: its registry value, its lock, its window and its picture.

A window and a lock need no taskbar, so most of this runs in any session. A test that needs the
real taskbar skips where there is none, such as over SSH; the others that watch what the taskbar
is told put a `Taskbar` in its place."""

import ctypes
import logging
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, suppress
from ctypes import wintypes
from pathlib import Path
from typing import Any

import pytest

from cats_eye import db, doctor, logs, paths, proc, tray, tray_art, tray_win
from cats_eye.clock import SystemClock
from tests.builders import LA
from tests.cli_helpers import run_cli
from tests.helpers import wait_until

if sys.platform != "win32":
    pytest.skip("the tray icon is Windows only", allow_module_level=True)
assert sys.platform == "win32"  # tells type checkers the Windows-only names below exist

ALREADY = "The tray icon is already showing in this session."
GOOD = tray.Shown("good", "cats-eye: nothing needs attention. all done", "http://127.0.0.1:2290")
BUSY = tray.Shown("busy", "cats-eye: running or waiting. 1 running", "http://127.0.0.1:2290")


# ---------------------------------------------------------------- helpers


@pytest.fixture(autouse=True)
def the_current_folder_is_put_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """An icon changes the current folder of its process, which for one in a thread is this one."""
    monkeypatch.chdir(Path.cwd())


def start(home: Path) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-m", "cats_eye", "--home", str(home), "tray"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


@contextmanager
def an_icon(home: Path) -> Iterator[subprocess.Popen[str]]:
    """A real icon in a process of its own, once it holds its lock. Whatever the test does, it is
    closed at the end, and killed if it does not close."""
    started = start(home)
    try:
        wait_until(lambda: tray_win.showing(home) or started.poll() is not None)
        assert started.poll() is None, printed(started)
        yield started
    finally:
        end(home, started)


def end(home: Path, started: subprocess.Popen[str]) -> None:
    if started.poll() is None:
        tray_win.close(home)
        try:
            started.wait(timeout=5)
        except subprocess.TimeoutExpired:
            started.kill()  # a virtual environment's launcher takes the real Python with it
            started.wait(timeout=5)
    if started.stdout is not None:
        started.stdout.close()


def exit_code(started: subprocess.Popen[str]) -> int:
    return started.wait(timeout=10)


def printed(started: subprocess.Popen[str]) -> str:
    """All that an icon which has ended printed. The test fails when something it left behind still
    holds its output open."""
    return started.communicate(timeout=10)[0]


def first_line(started: subprocess.Popen[str], seconds: float = 10) -> str:
    """The first line a process prints. The test fails when none comes within `seconds`."""
    assert started.stdout is not None
    lines: list[str] = []
    read = started.stdout.readline
    reader = threading.Thread(target=lambda: lines.append(read()), daemon=True)
    reader.start()
    reader.join(seconds)
    assert lines, f"it printed nothing in {seconds} seconds"
    return lines[0]


def test_a_process_that_prints_nothing_does_not_hold_up_the_tests(home: Path):
    silent = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"], stdout=subprocess.PIPE, text=True
    )
    began = time.monotonic()
    try:
        with pytest.raises(AssertionError, match="printed nothing"):
            first_line(silent, seconds=0.5)
    finally:
        silent.kill()  # before `end`, which would first give it time to close by itself
        end(home, silent)
    assert time.monotonic() - began < 10


def window_of(home: Path) -> int:
    """The icon's hidden window, once it is there."""
    found: list[int] = []

    def look() -> bool:
        window = tray_win._user32.FindWindowW("cats-eye-tray", tray.window_title(home))
        found[:] = [window] if window else []
        return bool(found)

    wait_until(look)
    return found[0]


def post(home: Path, message: int, wparam: int = 0, lparam: int = 0) -> None:
    assert tray_win._user32.PostMessageW(window_of(home), message, wparam, lparam)


UP, DOWN, ENTER, ESCAPE = 0x26, 0x28, 0x0D, 0x1B


def press(home: Path, *keys: int) -> None:
    for key in keys:
        post(home, 0x0100, key)  # WM_KEYDOWN


def seen_menus(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The handle of each menu the icon opens from now on."""
    menus: list[int] = []
    real = tray_win._user32.TrackPopupMenu

    def track(menu: int, *args: Any) -> int:
        menus.append(menu)
        return real(menu, *args)

    monkeypatch.setattr(tray_win._user32, "TrackPopupMenu", track)
    return menus


def log_of(home: Path) -> str:
    file = paths.logs_dir(home) / "tray.log"
    return file.read_text(encoding="utf-8") if file.exists() else ""


def with_database(home: Path) -> None:
    db.connect(home).close()


class Taskbar:
    """Stands in for the taskbar: it holds one icon, as (hover line, size), takes only what the
    flags name, and refuses what the real one refuses. `up` False is a session whose Explorer is
    not running; `late` True, one so busy that it adds an icon and Windows says it did not."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.up = True
        self.late = False
        self.icon: tuple[str, int] | None = None
        self.handle = 0  # the picture it was last given
        self.told: list[int] = []
        self.flags: list[int] = []  # what each of them named as given
        monkeypatch.setattr(tray_win._shell32, "Shell_NotifyIconW", self._notify)

    def _notify(self, action: int, given: Any) -> int:
        self.told.append(action)
        data = given._obj  # what `ctypes.byref` was given
        self.flags.append(data.uFlags)
        there = self.icon is not None
        if not self.up or there != (action != tray_win._NIM_ADD):
            return 0
        if action == tray_win._NIM_DELETE:
            self.icon = None
            return 1
        tip, size = self.icon or ("", 0)
        if data.uFlags & tray_win._NIF_TIP:
            tip = data.szTip
        if data.uFlags & tray_win._NIF_ICON:
            self.handle = data.hIcon
            size = picture(data.hIcon)[0]
        self.icon = (tip, size)
        return 0 if self.late and action == tray_win._NIM_ADD else 1


class Reads:
    """Stands in for `tray.read`: it gives `now`, and is asked again every few milliseconds."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, now: tray.Shown) -> None:
        self.now = now
        self.count = 0
        self.go_on = threading.Event()  # cleared, a read does not come back
        self.go_on.set()
        monkeypatch.setattr(tray, "read", self._read)
        monkeypatch.setattr(tray, "wait_after", lambda took_s: 0.02)

    def _read(self, *args: object) -> tray.Shown:
        self.go_on.wait(30)
        self.count += 1
        return self.now

    def wait_for_more(self) -> None:
        """Return once two more reads have been handed on."""
        until = self.count + 3
        wait_until(lambda: self.count >= until)


@contextmanager
def an_icon_here(home: Path, *, windowless: bool = True) -> Iterator[None]:
    """The icon in a thread of this process, so that a test can put its own parts in."""
    codes: list[int] = []

    def run() -> None:
        codes.append(tray_win.show(home, SystemClock(), LA, windowless=windowless))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        wait_until(lambda: tray_win.showing(home))
        yield
    finally:
        tray_win.close(home)
        thread.join(10)
    assert codes == [0]


# ---------------------------------------------------------------- the picture

GDI32 = ctypes.WinDLL("gdi32")
USER32 = ctypes.WinDLL("user32")
USER32.GetIconInfo.argtypes = (wintypes.HICON, wintypes.LPVOID)
USER32.GetDC.argtypes = (wintypes.HWND,)
USER32.GetDC.restype = wintypes.HDC
USER32.ReleaseDC.argtypes = (wintypes.HWND, wintypes.HDC)
USER32.GetGuiResources.argtypes = (wintypes.HANDLE, wintypes.DWORD)
USER32.GetGuiResources.restype = wintypes.DWORD
USER32.GetMenuDefaultItem.argtypes = (wintypes.HMENU, wintypes.UINT, wintypes.UINT)
USER32.GetMenuStringW.argtypes = (
    wintypes.HMENU,
    wintypes.UINT,
    wintypes.LPWSTR,
    ctypes.c_int,
    wintypes.UINT,
)
USER32.GetMenuItemCount.argtypes = (wintypes.HMENU,)
GDI32.GetObjectW.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID)
GDI32.DeleteObject.argtypes = (wintypes.HANDLE,)
GDI32.GetDIBits.argtypes = (
    wintypes.HDC,
    wintypes.HBITMAP,
    wintypes.UINT,
    wintypes.UINT,
    wintypes.LPVOID,
    wintypes.LPVOID,
    wintypes.UINT,
)


class Bitmap(ctypes.Structure):
    """BITMAP."""

    _fields_ = [
        ("bmType", wintypes.LONG),
        ("bmWidth", wintypes.LONG),
        ("bmHeight", wintypes.LONG),
        ("bmWidthBytes", wintypes.LONG),
        ("bmPlanes", wintypes.WORD),
        ("bmBitsPixel", wintypes.WORD),
        ("bmBits", wintypes.LPVOID),
    ]


def picture(icon: int) -> tuple[int, bytes]:
    """The size of an icon and its pixels as Windows holds them, top row first."""
    info = tray_win._IconInfo()
    assert USER32.GetIconInfo(icon, ctypes.byref(info)), "not an icon"
    try:
        shape = Bitmap()
        assert GDI32.GetObjectW(info.hbmColor, ctypes.sizeof(shape), ctypes.byref(shape))
        assert shape.bmWidth == shape.bmHeight
        size = shape.bmWidth
        header = tray_win._BitmapHeader(
            biSize=ctypes.sizeof(tray_win._BitmapHeader),
            biWidth=size,
            biHeight=-size,
            biPlanes=1,
            biBitCount=32,
        )
        held = ctypes.create_string_buffer(size * size * 4)
        screen = USER32.GetDC(None)
        try:
            rows = GDI32.GetDIBits(screen, info.hbmColor, 0, size, held, ctypes.byref(header), 0)
        finally:
            USER32.ReleaseDC(None, screen)
        assert rows == size
        return size, held.raw
    finally:
        GDI32.DeleteObject(info.hbmColor)
        GDI32.DeleteObject(info.hbmMask)


def is_icon(handle: int) -> bool:
    info = tray_win._IconInfo()
    if not USER32.GetIconInfo(handle, ctypes.byref(info)):
        return False
    GDI32.DeleteObject(info.hbmColor)
    GDI32.DeleteObject(info.hbmMask)
    return True


def held_by_this_process() -> tuple[int, int]:
    """How many GDI objects (bitmaps) and USER objects (icons, menus, windows) are open."""
    this = wintypes.HANDLE(-1)
    return USER32.GetGuiResources(this, 0), USER32.GetGuiResources(this, 1)


@pytest.mark.parametrize("size", [16, 20, 24, 32])
@pytest.mark.parametrize("look", ["good", "busy", "bad", "none"])
def test_windows_holds_the_pixels_that_were_drawn(look: str, size: int):
    icon = tray_win._make_icon(look, size)
    try:
        assert picture(icon) == (size, tray_art.pixels(look, size))
    finally:
        tray_win._user32.DestroyIcon(icon)


def test_the_top_row_of_the_pixels_is_on_top(monkeypatch: pytest.MonkeyPatch):
    drawn = bytes(range(256)) * 4  # not the same upside down, as the eye is
    monkeypatch.setattr(tray_art, "pixels", lambda look, size: drawn)
    icon = tray_win._make_icon("good", 16)
    try:
        assert picture(icon) == (16, drawn)
    finally:
        tray_win._user32.DestroyIcon(icon)


# ---------------------------------------------------------------- the registry


def test_the_run_key_sets_reads_and_deletes_its_value():
    key = tray_win.WindowsRunKey(f"cats-eye-test-{uuid.uuid4()}")
    try:
        assert key.get() is None
        assert key.delete() is False
        key.set(r'"C:\Program Files\Py\pythonw.exe" -m cats_eye --home D:\ tray')
        assert key.get() == r'"C:\Program Files\Py\pythonw.exe" -m cats_eye --home D:\ tray'
        assert key.delete() is True
        assert key.get() is None
    finally:
        key.delete()


def test_policy_off_answers_without_error():
    assert tray_win.WindowsRunKey().policy_off() in (True, False, None)


@pytest.mark.parametrize(
    ("user", "machine", "off"),
    [
        (1, FileNotFoundError(), True),
        (FileNotFoundError(), 1, True),
        (PermissionError(), 1, True),
        (0, FileNotFoundError(), False),
        (FileNotFoundError(), PermissionError(), False),
        (PermissionError(), PermissionError(), None),
    ],
)
def test_a_policy_in_either_place_turns_it_off(
    user: int | OSError, machine: int | OSError, off: bool | None, monkeypatch: pytest.MonkeyPatch
):
    import winreg

    asked: list[tuple[str, str]] = []

    def open_key(root: int, path: str) -> Any:
        said = user if root == winreg.HKEY_CURRENT_USER else machine
        return closing(FakeKey(path, said))

    def value(key: Any, name: str) -> tuple[int, int]:
        asked.append((key.path, name))
        if isinstance(key.said, OSError):
            raise key.said
        return key.said, winreg.REG_DWORD

    monkeypatch.setattr(winreg, "OpenKey", open_key)
    monkeypatch.setattr(winreg, "QueryValueEx", value)
    assert tray_win.WindowsRunKey().policy_off() is off
    assert set(asked) == {
        (
            r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer",
            "DisableCurrentUserRun",
        )
    }


APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"


def test_a_start_switched_off_in_windows_startup_apps_is_seen():
    """Windows' own values are 12 bytes: 02 first for a start that is on, 03 or 01 for one that is
    switched off, then the moment it was."""
    import winreg

    name = f"cats-eye-test-{uuid.uuid4()}"
    key = tray_win.WindowsRunKey(name)
    assert key.switched_off() is False  # no value: it was never touched there
    try:
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER, APPROVED, access=winreg.KEY_SET_VALUE
        ) as approved:
            for kind, data, off in (
                (winreg.REG_BINARY, bytes([3, *range(11)]), True),
                (winreg.REG_BINARY, bytes([2, *range(11)]), False),
                (winreg.REG_BINARY, bytes([1, *range(11)]), True),
                (winreg.REG_BINARY, b"", False),
                (winreg.REG_DWORD, 3, False),
                (winreg.REG_SZ, "3", False),
            ):
                winreg.SetValueEx(approved, name, 0, kind, data)
                assert key.switched_off() is off, (kind, data)
    finally:
        with (
            suppress(FileNotFoundError),
            winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, APPROVED, access=winreg.KEY_SET_VALUE
            ) as approved,
        ):
            winreg.DeleteValue(approved, name)


def test_a_startup_apps_value_that_cannot_be_read_counts_as_on(monkeypatch: pytest.MonkeyPatch):
    import winreg

    def refused(root: int, path: str) -> Any:
        raise PermissionError("made up")

    monkeypatch.setattr(winreg, "OpenKey", refused)
    assert tray_win.WindowsRunKey().switched_off() is False


class FakeKey:
    def __init__(self, path: str, said: int | OSError) -> None:
        self.path, self.said = path, said

    def close(self) -> None: ...


# ---------------------------------------------------------------- one icon, its lock and its end


def test_an_icon_shows_and_closes(home: Path):
    with_database(home)
    assert tray_win.showing(home) is False
    with an_icon(home) as started:
        assert tray_win.close(home) is True  # at once: its window may not be there yet
        assert exit_code(started) == 0
        assert tray_win.showing(home) is False
        assert printed(started) == ""


@pytest.fixture
def started_from(tmp_path: Path) -> Path:
    folder = tmp_path / "started from"
    folder.mkdir()
    return folder


def test_an_icon_lets_go_of_the_folder_it_was_started_from(
    home: Path, started_from: Path, monkeypatch: pytest.MonkeyPatch
):
    taskbar = Taskbar(monkeypatch)
    Reads(monkeypatch, GOOD)
    monkeypatch.chdir(started_from)
    with an_icon_here(home):
        wait_until(lambda: taskbar.icon)
        assert Path.cwd().samefile(home)
        started_from.rmdir()  # Windows refuses while a process has it as its current folder


def test_an_icon_shows_even_when_it_cannot_leave_its_folder(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    taskbar = Taskbar(monkeypatch)
    Reads(monkeypatch, GOOD)

    def refused(folder: object) -> None:
        raise PermissionError("made-up refusal")

    with monkeypatch.context() as broken:
        broken.setattr(os, "chdir", refused)
        with an_icon_here(home):
            wait_until(lambda: taskbar.icon)
    said = log_of(home)
    assert "WARNING the icon stays in the folder it was started from" in said
    assert "made-up refusal" in said


@pytest.mark.parametrize("given_a_console", [False, True], ids=["by tray on", "started again"])
def test_a_folder_an_icon_was_started_from_can_be_removed_while_it_shows(
    given_a_console: bool, home: Path, started_from: Path, monkeypatch: pytest.MonkeyPatch
):
    """Real processes: as `tray on` starts it from a terminal in that folder, and as an icon
    given a console of its own starts itself again."""
    with_database(home)
    monkeypatch.chdir(started_from)
    try:
        if given_a_console:
            first = subprocess.Popen(
                [sys.executable, "-m", "cats_eye", "--home", str(home), "tray"],
                creationflags=subprocess.CREATE_NEW_CONSOLE,
            )
            assert first.wait(timeout=10) == 0
        else:
            tray.start(tray.command(Path(sys.executable), home), home)
        monkeypatch.chdir(home.parent)
        window_of(home)
        started_from.rmdir()
        assert tray_win.showing(home)
        assert tray_win.close(home) is True
        wait_until(lambda: not processes_of(home))
    finally:
        tray_win.close(home)
        end_what_is_left(home)


def test_closing_with_no_icon_says_so(home: Path):
    began = time.monotonic()
    assert tray_win.close(home) is False
    assert time.monotonic() - began < 1


def test_an_icon_that_has_only_its_lock_yet_can_be_closed(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    Taskbar(monkeypatch)
    Reads(monkeypatch, GOOD)
    set_up = logs.setup

    def slowly(home: Path, part: str) -> logging.Logger:
        time.sleep(0.5)  # it has its lock here, and no window
        return set_up(home, part)

    monkeypatch.setattr(logs, "setup", slowly)
    with an_icon_here(home):
        assert not tray_win._user32.FindWindowW("cats-eye-tray", tray.window_title(home))
        assert tray_win.close(home) is True


def test_an_icon_that_does_not_close_in_time_is_said_to_show_still(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(tray_win, "CLOSE_WAIT_S", 0.2)
    held = tray_win._kernel32.CreateMutexW(None, True, tray.lock_name(home))
    try:
        assert tray_win.close(home) is False
        assert tray_win.showing(home)
    finally:
        tray_win._kernel32.ReleaseMutex(held)
        tray_win._kernel32.CloseHandle(held)


def test_a_second_icon_says_one_is_showing(home: Path):
    with_database(home)
    with an_icon(home) as first:
        second = start(home)
        try:
            assert exit_code(second) == 0
            assert printed(second).strip() == ALREADY
        finally:
            if second.poll() is None:
                second.kill()
            assert second.stdout is not None
            second.stdout.close()
        assert first.poll() is None
        assert tray_win.showing(home)


def test_two_data_folders_have_an_icon_each(home: Path, tmp_path: Path):
    other = tmp_path / "other"
    other.mkdir()
    with an_icon(home), an_icon(other) as second:
        assert tray_win.close(home) is True
        assert tray_win.showing(other)
        assert second.poll() is None


def test_a_closed_icon_can_be_started_again_at_once(home: Path):
    with_database(home)
    with an_icon(home) as first:
        assert tray_win.close(home) is True
        with an_icon(home) as again:
            window_of(home)
            assert exit_code(first) == 0
            assert again.poll() is None
            assert tray_win.showing(home)


def test_a_look_at_the_lock_does_not_keep_a_new_icon_from_starting(home: Path):
    """Whoever asks whether an icon is showing holds the lock open for a moment, without having
    it: an icon that starts just then still gets it."""
    looking = tray_win._kernel32.CreateMutexW(None, False, tray.lock_name(home))
    with an_icon(home) as started:
        try:
            window_of(home)
            assert started.poll() is None
        finally:
            tray_win._kernel32.CloseHandle(looking)


class SecurityAttributes(ctypes.Structure):
    """SECURITY_ATTRIBUTES."""

    _fields_ = [
        ("nLength", wintypes.DWORD),
        ("lpSecurityDescriptor", wintypes.LPVOID),
        ("bInheritHandle", wintypes.BOOL),
    ]


def test_an_icon_started_as_an_administrator_counts_as_showing(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    """Its lock is one this process may not open; here, a lock that nobody may."""
    monkeypatch.setattr(tray_win, "CLOSE_WAIT_S", 0.2)
    described = wintypes.LPVOID()
    describe = ctypes.WinDLL("advapi32").ConvertStringSecurityDescriptorToSecurityDescriptorW
    describe.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPVOID, wintypes.LPVOID)
    assert describe("D:(D;;GA;;;WD)", 1, ctypes.byref(described), None)  # everything, to everyone
    attributes = SecurityAttributes(ctypes.sizeof(SecurityAttributes), described, False)
    lock = tray_win._kernel32.CreateMutexW(ctypes.byref(attributes), True, tray.lock_name(home))
    assert lock
    try:
        assert tray_win.showing(home)
        assert tray_win.show(home, SystemClock(), LA, windowless=True) == 0
        assert capsys.readouterr().out.strip() == ALREADY
        assert tray_win.close(home) is False
    finally:
        tray_win._kernel32.ReleaseMutex(lock)
        tray_win._kernel32.CloseHandle(lock)
        free = ctypes.WinDLL("kernel32").LocalFree
        free.argtypes = (wintypes.LPVOID,)
        free(described)


def test_an_icon_ended_by_an_error_logs_it_and_lets_another_start(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    taskbar = Taskbar(monkeypatch)
    Reads(monkeypatch, GOOD)
    raised: list[OSError] = []

    def run() -> None:
        try:
            tray_win.show(home, SystemClock(), LA, windowless=True)
        except OSError as error:
            raised.append(error)

    with monkeypatch.context() as broken:
        broken.setattr(tray_win._user32, "GetMessageW", lambda *args: -1)  # an error, it says
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(5)
        assert not thread.is_alive()
    assert len(raised) == 1
    assert "ERROR ended by an error\nTraceback" in log_of(home)
    assert tray_win.showing(home) is False
    with an_icon_here(home):
        wait_until(lambda: taskbar.icon)


CTRL_C = """
import ctypes, signal, subprocess, sys, time
from pathlib import Path
from cats_eye import tray, tray_win

home = Path(sys.argv[1])
# This console is its own, and what is typed there reaches it and the icon alike.
ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)  # Ctrl+C may be off where it began
signal.signal(signal.SIGINT, lambda *args: None)
started = subprocess.Popen([sys.executable, "-m", "cats_eye", "--home", str(home), "tray"])
try:
    until = time.monotonic() + 10  # before this script's own time limit, so its `finally` runs
    while not tray_win._user32.FindWindowW("cats-eye-tray", tray.window_title(home)):
        if time.monotonic() > until:
            raise TimeoutError("the icon's window did not come")
        time.sleep(0.05)
    time.sleep(1)  # past the first read, so the window only waits
    began = time.monotonic()
    ctypes.windll.kernel32.GenerateConsoleCtrlEvent(signal.CTRL_C_EVENT, 0)
    code = started.wait(timeout=10)
    print("ended with", code, "soon" if time.monotonic() - began < 2 else "late")
finally:
    if started.poll() is None:
        started.kill()
"""


def test_ctrl_c_closes_the_icon(home: Path):
    """Ctrl+C typed in the terminal the icon was started from, between two reads."""
    with_database(home)
    done = subprocess.run(
        [sys.executable, "-c", CTRL_C, str(home)],
        capture_output=True,
        text=True,
        timeout=30,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    assert (done.stdout, done.stderr) == ("ended with 0 soon\n", "")
    assert "closed" in log_of(home)


@pytest.mark.parametrize("event", [0, 1, 2])
def test_the_terminal_s_ctrl_c_ctrl_break_and_closing_all_close_the_icon(
    event: int, home: Path, monkeypatch: pytest.MonkeyPatch
):
    taskbar = Taskbar(monkeypatch)
    Reads(monkeypatch, GOOD)
    handlers: list[Callable[[int], int]] = []

    def keep(handler: Any, add: bool) -> int:
        if add:
            handlers.append(handler)
        return 1

    monkeypatch.setattr(tray_win._kernel32, "SetConsoleCtrlHandler", keep)
    with an_icon_here(home):
        wait_until(lambda: taskbar.icon)
        assert handlers[0](event)
        if event == 2:  # Windows ends the process once this returns: the icon is gone by then
            assert taskbar.icon is None
        wait_until(lambda: not tray_win.showing(home))
        assert not handlers[0](5)  # signing out is left to Windows


def test_closing_does_not_wait_for_a_locked_database(home: Path):
    with closing(db.connect(home)) as conn:
        conn.execute("PRAGMA locking_mode = EXCLUSIVE")
        conn.execute("BEGIN EXCLUSIVE")
        with an_icon(home) as started:
            window_of(home)
            time.sleep(1)  # into its first read, which waits up to 30 s for the lock
            began = time.monotonic()
            assert tray_win.close(home) is True
            assert exit_code(started) == 0
            assert time.monotonic() - began < 3
            assert printed(started) == ""
        conn.execute("ROLLBACK")


SLOW_READ = """
import sys
from pathlib import Path
from cats_eye import tray, tray_win
from cats_eye.clock import SystemClock, local_zone

def read(*args):
    print("reading", flush=True)
    while True:
        sum(range(1000))

tray.read = read
sys.exit(tray_win.show(Path(sys.argv[1]), SystemClock(), local_zone(), windowless=True))
"""


def test_closing_does_not_wait_for_a_slow_read(home: Path):
    started = subprocess.Popen(
        [sys.executable, "-c", SLOW_READ, str(home)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        assert first_line(started) == "reading\n"
        began = time.monotonic()
        assert tray_win.close(home) is True
        assert exit_code(started) == 0
        assert time.monotonic() - began < 3
        assert printed(started) == ""
    finally:
        end(home, started)


# ---------------------------------------------------------------- what the taskbar is told


class IconIdentifier(ctypes.Structure):
    """NOTIFYICONIDENTIFIER, naming an icon by its window and number."""

    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("guidItem", ctypes.c_byte * 16),
    ]


def rect_of(home: Path) -> wintypes.RECT | None:
    """Where the real taskbar has the icon, or None when it has none."""
    ask = ctypes.WinDLL("shell32").Shell_NotifyIconGetRect
    ask.argtypes = (ctypes.POINTER(IconIdentifier), wintypes.LPRECT)
    ask.restype = ctypes.c_long  # an HRESULT: below zero is a failure
    named = IconIdentifier(
        cbSize=ctypes.sizeof(IconIdentifier), hWnd=window_of(home), uID=tray_win._ICON_ID
    )
    where = wintypes.RECT()
    return where if ask(ctypes.byref(named), ctypes.byref(where)) >= 0 else None


@pytest.mark.skipif(not tray_win.taskbar_present(), reason="this session has no taskbar")
def test_the_taskbar_holds_the_icon(home: Path):
    with_database(home)
    with an_icon(home):
        wait_until(lambda: rect_of(home))
        where = rect_of(home)
        assert where is not None
        assert where.right > where.left and where.bottom > where.top


@pytest.mark.skipif(not tray_win.taskbar_present(), reason="this session has no taskbar")
def test_the_real_taskbar_tells_that_it_lost_the_icon(home: Path, monkeypatch: pytest.MonkeyPatch):
    """It refuses a change of an icon it does not have even when that names nothing new, so the
    icon is added again."""
    real = tray_win._shell32.Shell_NotifyIconW
    added: list[int] = []

    def notify(action: int, given: Any) -> int:
        taken = real(action, given)
        if action == tray_win._NIM_ADD and taken:
            added.append(given._obj.uFlags)
        return taken

    monkeypatch.setattr(tray_win._shell32, "Shell_NotifyIconW", notify)
    reads = Reads(monkeypatch, GOOD)
    with an_icon_here(home):
        wait_until(lambda: rect_of(home))
        reads.wait_for_more()
        assert len(added) == 1  # nothing new, and no second one
        gone = tray_win._NotifyIconData(
            cbSize=ctypes.sizeof(tray_win._NotifyIconData),
            hWnd=window_of(home),
            uID=tray_win._ICON_ID,
        )
        assert real(tray_win._NIM_DELETE, ctypes.byref(gone))
        wait_until(lambda: len(added) == 2)
        wait_until(lambda: rect_of(home))


def test_windows_does_not_stretch_what_the_icon_draws(home: Path):
    of_window = USER32.GetWindowDpiAwarenessContext
    of_window.argtypes, of_window.restype = (wintypes.HWND,), wintypes.HANDLE
    same = USER32.AreDpiAwarenessContextsEqual
    same.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    with an_icon(home):
        assert same(of_window(window_of(home)), wintypes.HANDLE(-4))  # PER_MONITOR_AWARE_V2


def test_the_window_is_one_that_windows_tells_things(home: Path):
    """A window under the desktop, not a message-only one, which is not told of a new taskbar."""
    USER32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
    USER32.GetAncestor.restype = wintypes.HWND
    USER32.GetDesktopWindow.restype = wintypes.HWND
    with an_icon(home):
        window = window_of(home)
        assert USER32.GetAncestor(window, 1) == USER32.GetDesktopWindow()  # GA_PARENT
        assert not USER32.IsWindowVisible(wintypes.HWND(window))


def test_the_icon_comes_with_the_first_reading(home: Path, monkeypatch: pytest.MonkeyPatch):
    taskbar = Taskbar(monkeypatch)
    reads = Reads(monkeypatch, GOOD)
    reads.go_on.clear()
    with an_icon_here(home):
        post(home, tray_win._user32.RegisterWindowMessageW("TaskbarCreated"))
        time.sleep(0.2)
        assert taskbar.told == []  # none, rather than a grey one
        reads.go_on.set()
        wait_until(lambda: taskbar.icon)
        assert taskbar.icon == (GOOD.tip, tray_win._user32.GetSystemMetricsForDpi(49, dpi()))
        reads.now = BUSY
        wait_until(lambda: taskbar.icon and taskbar.icon[0] == BUSY.tip)
        size, pixels = picture(taskbar.handle)
        assert pixels == tray_art.pixels("busy", size)
    assert taskbar.icon is None  # taken away when it closed


def dpi() -> int:
    user32 = tray_win._user32
    return user32.GetDpiForWindow(user32.FindWindowW("Shell_TrayWnd", None)) or 96


def test_an_icon_is_tried_again_until_the_taskbar_takes_it(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(tray_win, "ADD_EVERY_S", 0.05)
    taskbar = Taskbar(monkeypatch)
    taskbar.up = False
    reads = Reads(monkeypatch, GOOD)
    monkeypatch.setattr(tray, "wait_after", lambda took_s: 60)  # one read only
    with an_icon_here(home):
        wait_until(lambda: taskbar.told.count(tray_win._NIM_ADD) >= 3)
        assert taskbar.icon is None
        taskbar.up = True
        wait_until(lambda: taskbar.icon)
        time.sleep(0.2)
        told = len(taskbar.told)
        time.sleep(0.2)
        assert len(taskbar.told) == told  # and then it rests
    assert reads.count == 1
    # said once, not at each try
    assert log_of(home).count("the taskbar has not taken the icon") == 1


def test_an_icon_added_by_a_taskbar_that_answered_too_late_is_kept(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(tray_win, "ADD_EVERY_S", 0.05)
    taskbar = Taskbar(monkeypatch)
    taskbar.late = True
    Reads(monkeypatch, GOOD)
    monkeypatch.setattr(tray, "wait_after", lambda took_s: 60)
    with an_icon_here(home):
        wait_until(lambda: "the taskbar has the icon" in log_of(home))
        assert taskbar.told.count(tray_win._NIM_ADD) == 1


def test_an_icon_that_explorer_lost_is_put_back(home: Path, monkeypatch: pytest.MonkeyPatch):
    taskbar = Taskbar(monkeypatch)
    reads = Reads(monkeypatch, GOOD)
    monkeypatch.setattr(tray, "wait_after", lambda took_s: 60)
    with an_icon_here(home):
        wait_until(lambda: taskbar.icon)
        taskbar.icon = None  # Explorer ended and started again; it then tells every window
        post(home, tray_win._user32.RegisterWindowMessageW("TaskbarCreated"))
        wait_until(lambda: taskbar.icon)
    assert reads.count == 1


def test_an_icon_that_cannot_be_changed_is_added_again(home: Path, monkeypatch: pytest.MonkeyPatch):
    taskbar = Taskbar(monkeypatch)
    Reads(monkeypatch, GOOD)
    with an_icon_here(home):
        wait_until(lambda: taskbar.icon)
        there = taskbar.icon
        taskbar.icon = None  # gone, and nobody said so
        wait_until(lambda: taskbar.icon)
        assert taskbar.icon == there  # with its picture and its hover line


def test_a_reading_with_nothing_new_sends_no_picture_and_no_hover_line(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    """Sent again, they can make a hover line that is on the screen blink."""
    taskbar = Taskbar(monkeypatch)
    reads = Reads(monkeypatch, GOOD)
    everything = tray_win._NIF_MESSAGE | tray_win._NIF_ICON | tray_win._NIF_TIP
    with an_icon_here(home):
        # At first two that name everything: a change, refused, and then the add. After that one
        # for another look, and one for another hover line.
        for look, tip, whole in (("good", GOOD.tip, 2), ("bad", GOOD.tip, 3), ("bad", "new", 4)):
            reads.now = tray.Shown(look, tip, GOOD.address)
            wait_until(lambda whole=whole: taskbar.flags.count(everything) == whole)
            before = len(taskbar.flags)
            reads.wait_for_more()
            assert set(taskbar.flags[before:]) == {tray_win._NIF_MESSAGE}
            size, pixels = picture(taskbar.handle)
            assert pixels == tray_art.pixels(look, size)
            assert taskbar.icon == (tip, size)


def test_a_change_the_taskbar_did_not_take_is_sent_again(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(tray_win, "ADD_EVERY_S", 0.05)
    taskbar = Taskbar(monkeypatch)
    reads = Reads(monkeypatch, GOOD)
    with an_icon_here(home):
        wait_until(lambda: taskbar.icon)
        taskbar.up = False  # it has the icon still, and answers nothing
        reads.now = BUSY
        wait_until(lambda: "the taskbar has not taken the icon" in log_of(home))
        taskbar.up = True
        wait_until(lambda: taskbar.icon and taskbar.icon[0] == BUSY.tip)


def test_the_icon_is_drawn_again_when_the_screen_s_scaling_changes(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    size = [16]
    monkeypatch.setattr(
        tray_win._user32, "GetSystemMetricsForDpi", lambda metric, dpi: size[0], raising=False
    )
    taskbar = Taskbar(monkeypatch)
    Reads(monkeypatch, GOOD)
    monkeypatch.setattr(tray, "wait_after", lambda took_s: 60)
    with an_icon_here(home):
        wait_until(lambda: taskbar.icon == (GOOD.tip, 16))
        small = taskbar.handle
        assert is_icon(small)
        size[0] = 24
        post(home, 0x007E)  # WM_DISPLAYCHANGE
        wait_until(lambda: taskbar.icon == (GOOD.tip, 24))
        wait_until(lambda: not is_icon(small))
        large = taskbar.handle
    assert not is_icon(large)


def test_nothing_made_for_an_icon_is_left_when_it_closes(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    taskbar = Taskbar(monkeypatch)
    reads = Reads(monkeypatch, GOOD)
    menus = seen_menus(monkeypatch)

    def once() -> None:
        with an_icon_here(home):
            for shown in (GOOD, BUSY):
                reads.now = shown
                wait_until(lambda shown=shown: taskbar.icon and taskbar.icon[0] == shown.tip)
            post(home, tray_win._ICON, 1, 0x0205)  # WM_RBUTTONUP
            wait_until(lambda: menus)
            time.sleep(0.1)
            press(home, ESCAPE)
        assert taskbar.icon is None
        menus.clear()

    once()  # what Windows keeps for the process from the first window on
    before = held_by_this_process()
    for _ in range(3):
        once()
    assert held_by_this_process() == before


# ---------------------------------------------------------------- what a click does


def test_a_double_click_opens_the_dashboard(home: Path, monkeypatch: pytest.MonkeyPatch):
    opened: list[str] = []
    monkeypatch.setattr(tray_win.webbrowser, "open", lambda url: opened.append(url) or True)
    taskbar = Taskbar(monkeypatch)
    Reads(monkeypatch, GOOD)
    with an_icon_here(home):
        wait_until(lambda: taskbar.icon)
        post(home, tray_win._ICON, 1, 0x0200)  # the mouse passes over it
        post(home, tray_win._ICON, 1, 0x0203)  # WM_LBUTTONDBLCLK
        wait_until(lambda: opened)
    assert opened == [GOOD.address]


def test_an_error_while_answering_is_logged_and_the_icon_stays(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    opened: list[str] = []

    def broken(url: str) -> bool:
        opened.append(url)
        if len(opened) == 1:
            raise RuntimeError("made-up trouble")
        return True

    monkeypatch.setattr(tray_win.webbrowser, "open", broken)
    taskbar = Taskbar(monkeypatch)
    Reads(monkeypatch, GOOD)
    with an_icon_here(home):
        wait_until(lambda: taskbar.icon)
        post(home, tray_win._ICON, 1, 0x0203)
        wait_until(lambda: "made-up trouble" in log_of(home))
        post(home, tray_win._ICON, 1, 0x0203)
        wait_until(lambda: len(opened) == 2)
        assert tray_win.showing(home)


@contextmanager
def an_open_menu(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Taskbar, list[int], list[str]]]:
    """The icon with its menu open: the taskbar, the menu's handle and the addresses opened."""
    opened: list[str] = []
    monkeypatch.setattr(tray_win.webbrowser, "open", lambda url: opened.append(url) or True)
    menus = seen_menus(monkeypatch)
    taskbar = Taskbar(monkeypatch)
    Reads(monkeypatch, GOOD)
    with an_icon_here(home):
        wait_until(lambda: taskbar.icon)
        post(home, tray_win._ICON, 1, 0x0205)  # WM_RBUTTONUP
        wait_until(lambda: menus)
        time.sleep(0.2)  # for the menu to take the keys that follow
        yield taskbar, menus, opened


def test_the_menu_opens_the_dashboard_by_default_and_closes_the_icon(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    with an_open_menu(home, monkeypatch) as (_, menus, opened):
        words = ctypes.create_unicode_buffer(100)
        said: list[str] = []
        for place in range(USER32.GetMenuItemCount(menus[0])):
            USER32.GetMenuStringW(menus[0], place, words, 100, 0x400)  # MF_BYPOSITION
            said.append(words.value)
        assert said == ["Open dashboard", "Close the tray icon"]
        assert USER32.GetMenuDefaultItem(menus[0], True, 0) == 0  # the first item
        press(home, DOWN, ENTER)
        wait_until(lambda: opened == [GOOD.address])
        assert tray_win.showing(home)
        post(home, tray_win._ICON, 1, 0x0205)
        wait_until(lambda: len(menus) == 2)
        time.sleep(0.2)
        press(home, ESCAPE)  # nothing chosen
        time.sleep(0.2)
        assert tray_win.showing(home)
        post(home, tray_win._ICON, 1, 0x0205)
        wait_until(lambda: len(menus) == 3)
        time.sleep(0.2)
        press(home, UP, ENTER)
        wait_until(lambda: not tray_win.showing(home))
    assert opened == [GOOD.address]


def test_the_icon_can_be_closed_while_its_menu_is_open(home: Path, monkeypatch: pytest.MonkeyPatch):
    with an_open_menu(home, monkeypatch) as (taskbar, _, opened):
        reads_before = len(taskbar.told)
        wait_until(lambda: len(taskbar.told) > reads_before)  # and it still follows the reads
        assert tray_win.close(home) is True
        assert taskbar.icon is None
    assert opened == []


def test_a_second_right_click_leaves_the_open_menu_there(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    with an_open_menu(home, monkeypatch) as (_, menus, opened):
        post(home, tray_win._ICON, 1, 0x0205)
        time.sleep(0.2)
        assert len(menus) == 1
        press(home, DOWN, ENTER)
        wait_until(lambda: opened == [GOOD.address])
    assert len(menus) == 1


def test_a_new_taskbar_is_given_the_icon_while_the_menu_is_open(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    with an_open_menu(home, monkeypatch) as (taskbar, _, opened):
        monkeypatch.setattr(tray, "wait_after", lambda took_s: 60)  # no read puts it back
        time.sleep(0.2)
        taskbar.icon = None
        time.sleep(0.2)
        assert taskbar.icon is None
        post(home, tray_win._user32.RegisterWindowMessageW("TaskbarCreated"))
        wait_until(lambda: taskbar.icon)
        press(home, DOWN, ENTER)  # and the menu still answers
        wait_until(lambda: opened == [GOOD.address])


# ---------------------------------------------------------------- the log


def test_the_icon_stays_up_when_the_database_cannot_open(home: Path):
    with closing(db.connect(home)) as conn:
        conn.execute(f"PRAGMA user_version = {db.SCHEMA_VERSION + 1}")
    with an_icon(home) as started:
        reason = "cannot read its data: this database was made by a newer cats-eye"
        wait_until(lambda: reason in log_of(home))
        assert started.poll() is None
        assert tray_win.showing(home)


def test_a_grey_look_s_reason_is_logged_when_it_changes(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    def grey(reason: str) -> tray.Shown:
        return tray.Shown("none", f"cats-eye: cannot read its data: {reason}", GOOD.address)

    Taskbar(monkeypatch)
    reads = Reads(monkeypatch, grey("reason one"))
    with an_icon_here(home):
        for shown in (grey("reason one"), grey("reason two"), GOOD, grey("reason two")):
            reads.now = shown
            reads.wait_for_more()
    said = re.findall(r"reason one|reason two|reads its data again", log_of(home))
    assert said == ["reason one", "reason two", "reads its data again", "reason two"]


# ---------------------------------------------------------------- a console of its own


def show_that_returns(home: Path) -> None:
    """`show` under `python.exe`, in a case where it shows no icon here and returns at once."""
    codes: list[int] = []

    def run() -> None:
        codes.append(tray_win.show(home, SystemClock(), LA, windowless=False))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(5)
    if thread.is_alive():
        tray_win.close(home)
        raise AssertionError("it shows an icon here")
    assert codes == [0]


class Console:
    """Stands in for the console of this process and for `proc.spawn_detached`. `others` are the
    processes attached to the console besides this one."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.others: list[int] = []
        self.window: int | None = 77
        self.fails: Exception | None = None
        self.left_group = True
        self.started: list[tuple[list[str], Path, str | None]] = []
        self.folders: list[Path | None] = []
        monkeypatch.setattr(tray_win._kernel32, "GetConsoleProcessList", self._attached)
        monkeypatch.setattr(tray_win._kernel32, "GetConsoleWindow", lambda: self.window)
        monkeypatch.setattr(proc, "spawn_detached", self._spawn)

    def _attached(self, room: Any, length: int) -> int:
        pids = [os.getpid(), *self.others]
        if len(pids) <= length:  # Windows writes none when they do not all fit
            room[: len(pids)] = pids
        return len(pids)

    def _spawn(self, args: list[str], log: Path, *, cwd: Path | None) -> proc.Spawned:
        self.folders.append(cwd)
        self.started.append((args, log, os.environ.get(tray_win._STARTED_AGAIN)))
        if self.fails is not None:
            raise self.fails
        return proc.Spawned(4242, left_parent_group=self.left_group)


def test_an_icon_with_a_console_of_its_own_starts_again_without_one(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    console = Console(monkeypatch)
    show_that_returns(home)
    command = [sys.executable, "-m", "cats_eye", "--home", str(home), "tray"]
    assert console.started == [(command, paths.logs_dir(home) / "tray.out", "1")]
    assert paths.logs_dir(home).is_dir()  # `spawn_detached` opens the file there
    assert console.folders == [home]
    assert log_of(home) == ""
    assert tray_win._STARTED_AGAIN not in os.environ
    assert tray_win.showing(home) is False


def test_an_icon_started_again_that_could_not_leave_the_group_is_logged(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    console = Console(monkeypatch)
    console.left_group = False
    show_that_returns(home)
    assert len(console.started) == 1
    assert "WARNING the icon started (process 4242) could not leave the group" in log_of(home)


def test_an_icon_with_a_console_of_its_own_says_when_one_is_showing(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    console = Console(monkeypatch)
    lock = tray_win._kernel32.CreateMutexW(None, True, tray.lock_name(home))
    try:
        show_that_returns(home)
    finally:
        tray_win._kernel32.ReleaseMutex(lock)
        tray_win._kernel32.CloseHandle(lock)
    assert capsys.readouterr().out.strip() == ALREADY
    assert console.started == []


@pytest.mark.parametrize("why", ["a terminal", "many processes", "no window", "the mark"])
def test_an_icon_that_stays_where_it_was_started(
    why: str, home: Path, monkeypatch: pytest.MonkeyPatch
):
    console = Console(monkeypatch)
    if why == "a terminal":
        console.others = [4242]
    elif why == "many processes":
        console.others = list(range(1000, 1020))
    elif why == "no window":
        console.window = None
    else:  # it was started again itself: never a third, whatever Windows says of its console
        monkeypatch.setenv(tray_win._STARTED_AGAIN, "1")
    taskbar = Taskbar(monkeypatch)
    Reads(monkeypatch, GOOD)
    with an_icon_here(home, windowless=False):
        wait_until(lambda: taskbar.icon)
        assert tray_win._STARTED_AGAIN not in os.environ  # nor in what it opens
    assert console.started == []


@pytest.mark.parametrize("error", [PermissionError("made up"), proc.CannotStart("made up")])
def test_an_icon_that_cannot_start_again_shows_where_it_is(
    error: Exception, home: Path, monkeypatch: pytest.MonkeyPatch
):
    console = Console(monkeypatch)
    console.fails = error
    taskbar = Taskbar(monkeypatch)
    Reads(monkeypatch, GOOD)
    with an_icon_here(home, windowless=False):
        wait_until(lambda: taskbar.icon)
        assert tray_win._STARTED_AGAIN not in os.environ
    assert len(console.started) == 1
    assert "could not start again without a window" in log_of(home)


PROCESSES = (
    "Get-CimInstance Win32_Process |"
    " Where-Object { $_.CommandLine -and $_.CommandLine.Contains($env:ICON_HOME) } |"
    " ForEach-Object { '{0} {1}' -f $_.ProcessId, $_.ParentProcessId }"
)


def processes_of(home: Path) -> dict[int, int]:
    """The processes whose command line names this data folder, each with its parent's id."""
    env = {**os.environ, "ICON_HOME": str(home)}
    # Set by a PowerShell 7 this was started from, it keeps Windows' own from its modules.
    env.pop("PSMODULEPATH", None)
    said = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", PROCESSES],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
        env=env,
    )
    assert said.stderr == ""
    pairs = [line.split() for line in said.stdout.splitlines()]
    return {int(pid): int(parent) for pid, parent in pairs}


def end_what_is_left(home: Path) -> None:
    """End every process of this data folder's icons. When they cannot be listed that is printed,
    not raised, so that a failure before this is the one told, and the process of the icon's
    window is ended: while the window is there, its process id is the icon's and no other's."""
    try:
        left = list(processes_of(home))
    except (AssertionError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"the icon's processes could not be listed: {error!r}")
        owner = wintypes.DWORD()
        window = tray_win._user32.FindWindowW("cats-eye-tray", tray.window_title(home))
        USER32.GetWindowThreadProcessId(wintypes.HWND(window), ctypes.byref(owner))
        left = [owner.value] if owner.value else []
    for pid in left:
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, check=False)


def test_an_icon_is_ended_even_when_its_processes_cannot_be_listed(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    def fails(home: Path) -> dict[int, int]:
        raise subprocess.TimeoutExpired("powershell.exe", 30)

    monkeypatch.setattr(sys.modules[__name__], "processes_of", fails)
    with an_icon(home) as started:
        window_of(home)
        end_what_is_left(home)
        exit_code(started)
        assert tray_win.showing(home) is False


def terminal_windows() -> set[int]:
    """Every console or terminal window to be seen in this session, a minimized one too."""
    found: set[int] = set()
    name = ctypes.create_unicode_buffer(100)

    def look(window: int, _: int) -> bool:
        USER32.GetClassNameW(wintypes.HWND(window), name, 100)
        kinds = ("ConsoleWindowClass", "PseudoConsoleWindow", "CASCADIA_HOSTING_WINDOW_CLASS")
        if name.value in kinds and USER32.IsWindowVisible(wintypes.HWND(window)):
            found.add(window)
        return True

    each = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(look)
    USER32.EnumWindows(each, 0)
    return found


CONSOLE_OF = """
import ctypes, sys
kernel32 = ctypes.WinDLL("kernel32")
kernel32.GetConsoleWindow.restype = ctypes.c_void_p
kernel32.FreeConsole()
print(kernel32.AttachConsole(int(sys.argv[1])), kernel32.GetConsoleWindow())
"""


def test_no_window_stays_for_an_icon_that_was_given_a_console(home: Path):
    """As `python.exe` in the `Run` key starts it at sign-in."""
    with_database(home)
    before = terminal_windows()
    first = subprocess.Popen(
        [sys.executable, "-m", "cats_eye", "--home", str(home), "tray"],
        creationflags=subprocess.CREATE_NEW_CONSOLE,
    )
    try:
        assert first.wait(timeout=10) == 0
        wait_until(lambda: "started (process" in log_of(home))
        window_of(home)
        assert tray_win.showing(home)
        wait_until(lambda: not terminal_windows() - before)
        there = processes_of(home)
        # one icon: the Python that wrote the log and, in a virtual environment, its launcher
        started = [int(pid) for pid in re.findall(r"started \(process (\d+)\)", log_of(home))]
        assert len(started) == 1
        assert set(there) <= {started[0], there[started[0]]}
        asked = subprocess.run(
            [sys.executable, "-c", CONSOLE_OF, str(started[0])],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        assert (asked.stdout, asked.stderr) == ("1 None\n", "")  # a console, and no window
        assert processes_of(home) == there  # and none has started another since
        assert not terminal_windows() - before
        assert tray_win.close(home) is True
        wait_until(lambda: not processes_of(home))
        assert (paths.logs_dir(home) / "tray.out").read_text() == ""
    finally:
        tray_win.close(home)
        if first.poll() is None:
            first.kill()
        end_what_is_left(home)


# ---------------------------------------------------------------- the commands, with nothing faked


@pytest.mark.parametrize("status", ["as it is", "NotSigned"])
def test_the_commands_turn_the_icon_on_restart_it_and_turn_it_off(
    status: str, home: Path, monkeypatch: pytest.MonkeyPatch
):
    """Real processes, and the real registry under a name of this test's own. Through `python.exe`
    when `pythonw.exe` is not signed."""
    if status != "as it is":
        monkeypatch.setattr(doctor, "signature_status", lambda run, file: status)
    key = tray_win.WindowsRunKey(f"cats-eye-test-{uuid.uuid4()}")
    monkeypatch.setattr(tray_win, "WindowsRunKey", lambda: key)
    with_database(home)
    here = Path(sys.executable)
    try:
        code, said = run_cli(home, "tray", "on")
        assert code == 0, said
        value = key.get()
        assert value is not None and value in said
        named = tray.python_named(value, here, home)
        assert named is not None
        assert status == "as it is" or named.name == "python.exe"
        assert tray_win.showing(home)
        window = window_of(home)
        code, said = run_cli(home, "tray", "on")
        assert (code, said.splitlines()[-1]) == (0, "The tray icon is already showing.")
        code, said = run_cli(home, "restart", "tray")
        assert (code, said) == (0, "The tray icon was closed and started again.\n")
        assert window_of(home) != window
        code, said = run_cli(home, "tray", "off")
        assert code == 0, said
        assert key.get() is None
        assert tray_win.showing(home) is False
        wait_until(lambda: not processes_of(home))
        assert log_of(home).count("started (process") == 2
        assert log_of(home).count("closed") == 2
        assert (paths.logs_dir(home) / "tray.out").read_text() == ""
    finally:
        key.delete()
        tray_win.close(home)
        end_what_is_left(home)
