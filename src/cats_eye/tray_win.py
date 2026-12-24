"""The Windows tray icon: the window that shows what `tray.read` says, its lock, and its value in
the registry's `Run` key. Off Windows this module is empty, so only code that runs on Windows
imports it."""

import logging
import os
import sys
import threading
import time
import webbrowser
from datetime import tzinfo
from pathlib import Path
from typing import Any, Self

from cats_eye import logs, proc, tray, tray_art
from cats_eye.clock import Clock

if sys.platform == "win32":
    import ctypes
    import winreg
    from ctypes import wintypes

    WINDOW_CLASS = "cats-eye-tray"
    CLOSE_WAIT_S = 5.0  # how long `close` waits for the icon to end
    ADD_EVERY_S = 5.0  # how often an icon the taskbar has not taken is tried again

    _ALREADY = "The tray icon is already showing in this session."
    # Set in the environment of the icon that `_start_again` starts.
    _STARTED_AGAIN = "CATS_EYE_TRAY_STARTED_AGAIN"

    _LRESULT = wintypes.LPARAM  # as wide as a pointer, which ctypes has no name for
    _UINT_PTR = wintypes.WPARAM
    _WindowProcedure = ctypes.WINFUNCTYPE(
        _LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    )
    _ConsoleHandler = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)

    class _WindowClass(ctypes.Structure):
        """WNDCLASSEXW."""

        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", _WindowProcedure),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HICON),
        ]

    class _NotifyIconData(ctypes.Structure):
        """NOTIFYICONDATAW."""

        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("hWnd", wintypes.HWND),
            ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("hIcon", wintypes.HICON),
            ("szTip", wintypes.WCHAR * 128),
            ("dwState", wintypes.DWORD),
            ("dwStateMask", wintypes.DWORD),
            ("szInfo", wintypes.WCHAR * 256),
            ("uVersion", wintypes.UINT),
            ("szInfoTitle", wintypes.WCHAR * 64),
            ("dwInfoFlags", wintypes.DWORD),
            ("guidItem", ctypes.c_byte * 16),
            ("hBalloonIcon", wintypes.HICON),
        ]

    class _IconInfo(ctypes.Structure):
        """ICONINFO."""

        _fields_ = [
            ("fIcon", wintypes.BOOL),
            ("xHotspot", wintypes.DWORD),
            ("yHotspot", wintypes.DWORD),
            ("hbmMask", wintypes.HBITMAP),
            ("hbmColor", wintypes.HBITMAP),
        ]

    class _BitmapHeader(ctypes.Structure):
        """BITMAPINFOHEADER."""

        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    _kernel32.CreateMutexW.restype = wintypes.HANDLE
    _kernel32.OpenMutexW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    _kernel32.OpenMutexW.restype = wintypes.HANDLE
    _kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    _kernel32.WaitForSingleObject.restype = wintypes.DWORD
    _kernel32.ReleaseMutex.argtypes = (wintypes.HANDLE,)
    _kernel32.ReleaseMutex.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
    _kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    _kernel32.GetConsoleProcessList.argtypes = (wintypes.LPDWORD, wintypes.DWORD)
    _kernel32.GetConsoleProcessList.restype = wintypes.DWORD
    _kernel32.GetConsoleWindow.argtypes = ()
    _kernel32.GetConsoleWindow.restype = wintypes.HWND
    _kernel32.SetConsoleCtrlHandler.argtypes = (_ConsoleHandler, wintypes.BOOL)
    _kernel32.SetConsoleCtrlHandler.restype = wintypes.BOOL

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _user32.SetThreadDpiAwarenessContext.argtypes = (wintypes.HANDLE,)
    _user32.SetThreadDpiAwarenessContext.restype = wintypes.HANDLE
    _user32.GetDpiForWindow.argtypes = (wintypes.HWND,)
    _user32.GetDpiForWindow.restype = wintypes.UINT
    _user32.GetSystemMetricsForDpi.argtypes = (ctypes.c_int, wintypes.UINT)
    _user32.GetSystemMetricsForDpi.restype = ctypes.c_int
    _user32.RegisterClassExW.argtypes = (ctypes.POINTER(_WindowClass),)
    _user32.RegisterClassExW.restype = wintypes.ATOM
    _user32.UnregisterClassW.argtypes = (wintypes.LPCWSTR, wintypes.HINSTANCE)
    _user32.UnregisterClassW.restype = wintypes.BOOL
    _user32.CreateWindowExW.argtypes = (
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    )
    _user32.CreateWindowExW.restype = wintypes.HWND
    _user32.DestroyWindow.argtypes = (wintypes.HWND,)
    _user32.DestroyWindow.restype = wintypes.BOOL
    _user32.DefWindowProcW.argtypes = (
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    )
    _user32.DefWindowProcW.restype = _LRESULT
    _user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
    _user32.FindWindowW.restype = wintypes.HWND
    _user32.GetMessageW.argtypes = (
        wintypes.LPMSG,
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
    )
    _user32.GetMessageW.restype = ctypes.c_int  # -1 is an error
    _user32.DispatchMessageW.argtypes = (wintypes.LPMSG,)
    _user32.DispatchMessageW.restype = _LRESULT
    _user32.PostMessageW.argtypes = (
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    )
    _user32.PostMessageW.restype = wintypes.BOOL
    _user32.PostQuitMessage.argtypes = (ctypes.c_int,)
    _user32.PostQuitMessage.restype = None
    _user32.RegisterWindowMessageW.argtypes = (wintypes.LPCWSTR,)
    _user32.RegisterWindowMessageW.restype = wintypes.UINT
    _user32.SetTimer.argtypes = (wintypes.HWND, _UINT_PTR, wintypes.UINT, wintypes.LPVOID)
    _user32.SetTimer.restype = _UINT_PTR
    _user32.KillTimer.argtypes = (wintypes.HWND, _UINT_PTR)
    _user32.KillTimer.restype = wintypes.BOOL
    _user32.CreateIconIndirect.argtypes = (ctypes.POINTER(_IconInfo),)
    _user32.CreateIconIndirect.restype = wintypes.HICON
    _user32.DestroyIcon.argtypes = (wintypes.HICON,)
    _user32.DestroyIcon.restype = wintypes.BOOL
    _user32.CreatePopupMenu.argtypes = ()
    _user32.CreatePopupMenu.restype = wintypes.HMENU
    _user32.AppendMenuW.argtypes = (wintypes.HMENU, wintypes.UINT, _UINT_PTR, wintypes.LPCWSTR)
    _user32.AppendMenuW.restype = wintypes.BOOL
    _user32.SetMenuDefaultItem.argtypes = (wintypes.HMENU, wintypes.UINT, wintypes.UINT)
    _user32.SetMenuDefaultItem.restype = wintypes.BOOL
    _user32.TrackPopupMenu.argtypes = (
        wintypes.HMENU,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.LPRECT,
    )
    _user32.TrackPopupMenu.restype = wintypes.BOOL
    _user32.DestroyMenu.argtypes = (wintypes.HMENU,)
    _user32.DestroyMenu.restype = wintypes.BOOL
    _user32.GetCursorPos.argtypes = (wintypes.LPPOINT,)
    _user32.GetCursorPos.restype = wintypes.BOOL
    _user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
    _user32.SetForegroundWindow.restype = wintypes.BOOL

    _gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    _gdi32.CreateDIBSection.argtypes = (
        wintypes.HDC,
        ctypes.POINTER(_BitmapHeader),
        wintypes.UINT,
        ctypes.POINTER(wintypes.LPVOID),
        wintypes.HANDLE,
        wintypes.DWORD,
    )
    _gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    _gdi32.CreateBitmap.argtypes = (
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
        wintypes.UINT,
        wintypes.LPVOID,
    )
    _gdi32.CreateBitmap.restype = wintypes.HBITMAP
    _gdi32.DeleteObject.argtypes = (wintypes.HGDIOBJ,)
    _gdi32.DeleteObject.restype = wintypes.BOOL

    _shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    _shell32.Shell_NotifyIconW.argtypes = (wintypes.DWORD, ctypes.POINTER(_NotifyIconData))
    _shell32.Shell_NotifyIconW.restype = wintypes.BOOL

    _ERROR_ACCESS_DENIED = 5
    _ERROR_ALREADY_EXISTS = 183
    _SYNCHRONIZE = 0x100000
    _WAIT_OBJECT_0 = 0
    _WAIT_ABANDONED = 0x80
    _CTRL_C_EVENT = 0
    _CTRL_BREAK_EVENT = 1
    _CTRL_CLOSE_EVENT = 2
    _PER_MONITOR_AWARE_V2 = wintypes.HANDLE(-4)
    _SM_CXSMICON = 49
    _USUAL_DPI = 96  # a screen that is not scaled

    _WM_NULL = 0x0000
    _WM_DESTROY = 0x0002
    _WM_CLOSE = 0x0010
    _WM_DISPLAYCHANGE = 0x007E
    _WM_TIMER = 0x0113
    _WM_LBUTTONDBLCLK = 0x0203
    _WM_RBUTTONUP = 0x0205
    _WM_DPICHANGED = 0x02E0
    _HAVE_READ = 0x8001  # WM_APP + 1: the reading thread has a new reading
    _ICON = 0x8002  # WM_APP + 2: the mouse did something on the icon

    _NIM_ADD = 0
    _NIM_MODIFY = 1
    _NIM_DELETE = 2
    _NIF_MESSAGE = 0x1
    _NIF_ICON = 0x2
    _NIF_TIP = 0x4
    _ICON_ID = 1
    _ADD_AGAIN = 1  # the timer's number

    _MF_STRING = 0x0
    _TPM_RIGHTBUTTON = 0x2
    _TPM_NONOTIFY = 0x80
    _TPM_RETURNCMD = 0x100
    _OPEN = 1  # the menu's items; 0 is what Windows gives when none was chosen
    _CLOSE = 2

    def show(home: Path, clock: Clock, tz: tzinfo, *, windowless: bool) -> int:
        """Show the icon of this data folder until it is closed: always 0. When one is showing in
        this session already it says so and ends. `windowless` is True under `pythonw.exe`, which
        has no console. Under `python.exe` with a console window of its own, as at sign-in, the
        icon is started again without one and this ends at once, so that the window closes."""
        started_again = os.environ.pop(_STARTED_AGAIN, None) is not None
        if not windowless and not started_again and _has_own_window():
            # before the lock is taken, which the one started needs
            if showing(home):
                print(_ALREADY)
                return 0
            if _start_again(home):
                return 0
        lock = _Lock.take(home)
        if lock is None:
            print(_ALREADY)
            return 0
        try:
            log = logs.setup(home, "tray")
            try:
                _leave_folder(home, log)
                log.info("started (process %d)", os.getpid())
                _Icon(home, clock, tz, log).run()
                log.info("closed")
            except Exception:
                log.exception("ended by an error")
                raise
        finally:
            lock.release()  # the last thing done: `close` takes it for the icon's end
        return 0

    def _leave_folder(home: Path, log: logging.Logger) -> None:
        """Make the data folder this process's current one. The icon runs for days, and Windows
        lets no one rename or delete a process's current folder, such as the one it was started
        from. When it cannot, the icon shows all the same."""
        try:
            os.chdir(home)
        except OSError as error:
            log.warning("the icon stays in the folder it was started from: %s", error)

    def showing(home: Path) -> bool:
        """Whether an icon of this data folder runs in this session, whether or not the taskbar
        has taken it yet: its lock exists."""
        found = _kernel32.OpenMutexW(_SYNCHRONIZE, False, tray.lock_name(home))
        if found:
            _kernel32.CloseHandle(found)
            return True
        # one started as an administrator has its lock, and does not let this process open it
        return ctypes.get_last_error() == _ERROR_ACCESS_DENIED

    def close(home: Path) -> bool:
        """Ask the icon to close and wait until its lock is free. False when none is showing, or
        when it still is after CLOSE_WAIT_S. An icon that has just started has its lock before it
        has its window, so the window is looked for until it is there."""
        if not showing(home):
            return False
        until = time.monotonic() + CLOSE_WAIT_S
        asked = False
        while showing(home):
            if time.monotonic() > until:
                return False
            if not asked:
                window = _user32.FindWindowW(WINDOW_CLASS, tray.window_title(home))
                asked = bool(window and _user32.PostMessageW(window, _WM_CLOSE, 0, 0))
            time.sleep(0.05)
        return True

    def taskbar_present() -> bool:
        """Whether this session has a taskbar. One reached over SSH has none."""
        return bool(_taskbar())

    def _taskbar() -> int | None:
        return _user32.FindWindowW("Shell_TrayWnd", None)

    class _Lock:
        """The lock that keeps one icon for a data folder in a session: a named mutex, which
        Windows frees too when the process ends. Only its thread can release it."""

        def __init__(self, handle: int) -> None:
            self._handle = handle

        @classmethod
        def take(cls, home: Path) -> Self | None:
            """The lock, or None when another icon has it."""
            ctypes.set_last_error(0)
            handle = _kernel32.CreateMutexW(None, True, tray.lock_name(home))
            error = ctypes.get_last_error()
            if not handle:
                if error == _ERROR_ACCESS_DENIED:  # held by one started as an administrator
                    return None
                raise ctypes.WinError(error)
            if error == _ERROR_ALREADY_EXISTS:
                # It can exist with no icon: `showing` opens it for a moment. So try to own it.
                got = _kernel32.WaitForSingleObject(handle, 0)
                if got not in (_WAIT_OBJECT_0, _WAIT_ABANDONED):
                    _kernel32.CloseHandle(handle)
                    return None
            return cls(handle)

        def release(self) -> None:
            _kernel32.ReleaseMutex(self._handle)
            _kernel32.CloseHandle(self._handle)

    def _has_own_window() -> bool:
        """Whether this process was given a console window that nothing else uses. A terminal the
        icon was started from is not its own."""
        if not _kernel32.GetConsoleWindow():
            return False
        room = (wintypes.DWORD * 8)()
        # The count of processes attached; when they do not all fit, none is written.
        count = _kernel32.GetConsoleProcessList(room, len(room))
        attached = room[: min(count, len(room))]
        in_venv = sys.prefix != sys.base_prefix
        return tray.console_is_its_own(attached, os.getpid(), os.getppid(), in_venv=in_venv)

    def _start_again(home: Path) -> bool:
        """Start this icon again as a process with no window; False, logged, when that failed.
        Hiding the window would not do: Windows Terminal only minimizes it.

        The one started never starts another. Its console has no window, and the mark in its
        environment tells it even if some Windows should say otherwise."""
        os.environ[_STARTED_AGAIN] = "1"
        try:
            tray.start(tray.command(Path(sys.executable), home), home)
        except (proc.CannotStart, OSError):
            log = logs.setup(home, "tray")
            log.exception("could not start again without a window, so the icon shows from here")
            return False
        finally:
            del os.environ[_STARTED_AGAIN]
        return True

    def _make_icon(look: str, size: int) -> int:
        """A Windows icon of a look, to be ended with DestroyIcon."""
        header = _BitmapHeader(
            biSize=ctypes.sizeof(_BitmapHeader),
            biWidth=size,
            biHeight=-size,  # below zero: the top row comes first
            biPlanes=1,
            biBitCount=32,
        )
        bits = wintypes.LPVOID()
        colour = _gdi32.CreateDIBSection(None, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
        # Every icon needs a mask, one bit a pixel in rows of whole words. This one hides nothing:
        # with an alpha in the colours, Windows goes by that.
        mask = _gdi32.CreateBitmap(size, size, 1, 1, bytes((size + 15) // 16 * 2 * size))
        try:
            if not colour or not mask:
                raise OSError("Windows made no bitmap for the icon")
            ctypes.memmove(bits, tray_art.pixels(look, size), size * size * 4)
            info = _IconInfo(fIcon=True, hbmMask=mask, hbmColor=colour)
            icon = _user32.CreateIconIndirect(ctypes.byref(info))  # it copies both bitmaps
            if not icon:
                raise ctypes.WinError(ctypes.get_last_error())
            return icon
        finally:
            for made in (colour, mask):
                if made:
                    _gdi32.DeleteObject(made)

    class _Icon:
        """The icon, and the hidden window through which Windows tells it things. The window is a
        top-level one, since a message-only window is not told that Explorer started again.

        Only the thread that calls `run` touches the window and the icon. Another thread reads
        cats-eye's data, which can take seconds, and posts a message when it has a reading."""

        def __init__(self, home: Path, clock: Clock, tz: tzinfo, log: logging.Logger) -> None:
            self._home = home
            self._clock = clock
            self._tz = tz
            self._log = log
            self._window: int | None = None
            self._shown: tray.Shown | None = None  # the latest reading; set by the reading thread
            self._reason: str | None = None  # why the data could not be read, as last logged
            self._icons: dict[tuple[str, int], int] = {}  # made so far, by look and size
            self._taken: bool | None = None  # whether the taskbar has the icon, as last logged
            # the look, size and hover line the taskbar has; None when it may not have them
            self._held: tuple[str, int, str] | None = None
            self._menu_open = False
            self._ending = threading.Event()  # the reading thread stops
            self._gone = threading.Event()  # the icon and its window are no more
            self._taskbar_made = _user32.RegisterWindowMessageW("TaskbarCreated")
            # Windows calls these two for as long as it knows them, and ctypes does not keep them
            # alive for it, so they live as long as this object.
            self._procedure = _WindowProcedure(self._on_message)
            self._console_handler = _ConsoleHandler(self._on_console)

        def run(self) -> None:
            """Show the icon until it is asked to close. A read that is going on then is left to
            end with the process."""
            # The icon and its menu are drawn for the screen's scaling, not stretched by Windows.
            # This is said for the thread, since a process can say it only once, and `python.exe`
            # has: an older kind, with which the menu does not follow a change of scaling.
            _user32.SetThreadDpiAwarenessContext(_PER_MONITOR_AWARE_V2)
            program = _kernel32.GetModuleHandleW(None)
            kind = _WindowClass(
                cbSize=ctypes.sizeof(_WindowClass),
                lpfnWndProc=self._procedure,
                hInstance=program,
                lpszClassName=WINDOW_CLASS,
            )
            if not _user32.RegisterClassExW(ctypes.byref(kind)):
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                title = tray.window_title(self._home)
                self._window = _user32.CreateWindowExW(
                    0, WINDOW_CLASS, title, 0, 0, 0, 0, 0, None, None, program, None
                )
                if not self._window:
                    raise ctypes.WinError(ctypes.get_last_error())
                _kernel32.SetConsoleCtrlHandler(self._console_handler, True)
                threading.Thread(target=self._read_on, daemon=True).start()
                self._answer_messages()
            finally:
                self._ending.set()
                if self._window:
                    _user32.DestroyWindow(self._window)  # gone already, unless an error ended it
                _user32.UnregisterClassW(WINDOW_CLASS, program)
                self._free_icons()
                self._gone.set()  # before the next line, which can wait for `_on_console`
                _kernel32.SetConsoleCtrlHandler(self._console_handler, False)

        def _answer_messages(self) -> None:
            """Hand each message to `_on_message` until the window is gone."""
            message = wintypes.MSG()
            while got := _user32.GetMessageW(ctypes.byref(message), None, 0, 0):
                if got == -1:
                    raise ctypes.WinError(ctypes.get_last_error())
                _user32.DispatchMessageW(ctypes.byref(message))

        def _read_on(self) -> None:
            """Read cats-eye's data again and again, on a thread of its own, until the icon
            closes."""
            while True:
                began = time.monotonic()
                self._shown = tray.read(self._home, self._clock.now(), self._tz)
                took_s = time.monotonic() - began
                if self._ending.is_set():
                    return
                _user32.PostMessageW(self._window, _HAVE_READ, 0, 0)
                if self._ending.wait(tray.wait_after(took_s)):
                    return

        def _on_console(self, event: int) -> bool:
            """Close the icon on Ctrl+C or Ctrl+Break in its terminal, or when that is closed.
            Windows calls this on a thread of its own, at once. A handler of Python's `signal`
            would wait for the next message, since Python runs those on the main thread only,
            which is inside GetMessageW."""
            if event not in (_CTRL_C_EVENT, _CTRL_BREAK_EVENT, _CTRL_CLOSE_EVENT):
                return False
            _user32.PostMessageW(self._window, _WM_CLOSE, 0, 0)
            if event == _CTRL_CLOSE_EVENT:
                # The process is ended once this returns. An icon still there would stay in the
                # taskbar until the mouse passes over it.
                self._gone.wait(CLOSE_WAIT_S)
            return True

        def _on_message(self, window: int, message: int, wparam: int, lparam: int) -> int:
            """The window procedure. An error in it would be lost inside Windows, so it is logged
            here, and the icon goes on."""
            try:
                if self._answer(window, message, lparam):
                    return 0
            except Exception:
                self._log.exception("a message to the icon's window failed (%#06x)", message)
            return _user32.DefWindowProcW(window, message, wparam, lparam)

        def _answer(self, window: int, message: int, lparam: int) -> bool:
            """Do what a message asks; False for one that is left to Windows."""
            if message == _HAVE_READ:
                self._log_reason()
                self._put(window)
            elif message in (_WM_TIMER, _WM_DISPLAYCHANGE, _WM_DPICHANGED, self._taskbar_made):
                self._put(window)
            elif message == _ICON:
                if lparam == _WM_LBUTTONDBLCLK:
                    self._open_dashboard()
                elif lparam == _WM_RBUTTONUP:
                    self._show_menu(window)
            elif message == _WM_CLOSE:
                _user32.DestroyWindow(window)  # which closes an open menu too
            elif message == _WM_DESTROY:
                _user32.PostQuitMessage(0)
                self._tell_taskbar(_NIM_DELETE, self._data(window))
            else:
                return False
            return True

        def _put(self, window: int) -> None:
            """Make the taskbar show the latest reading. When it does not have the icon, since it
            was not ready or Explorer has started again, the icon is added; when it does not take
            it, that is tried again every ADD_EVERY_S.

            A picture and a hover line that it has are not sent again, since that can make a hover
            line on the screen blink. What is sent then changes nothing, and fails when the icon
            is gone."""
            shown = self._shown
            if shown is None:
                return  # none yet, rather than a grey one: that says the data cannot be read
            size = self._size(window)
            data = self._data(window)
            data.uCallbackMessage = _ICON
            data.hIcon = self._icon(shown.look, size)
            data.szTip = shown.tip
            everything = _NIF_MESSAGE | _NIF_ICON | _NIF_TIP
            wanted = (shown.look, size, shown.tip)
            # Changing it is tried even when the last try to add it failed: a taskbar that was
            # slow to answer can have added it all the same, and would refuse a second one.
            data.uFlags = _NIF_MESSAGE if wanted == self._held else everything
            taken = self._tell_taskbar(_NIM_MODIFY, data)
            if not taken:
                data.uFlags = everything
                taken = self._tell_taskbar(_NIM_ADD, data)
            self._held = wanted if taken else None
            if taken:
                _user32.KillTimer(window, _ADD_AGAIN)
            else:
                _user32.SetTimer(window, _ADD_AGAIN, round(ADD_EVERY_S * 1000), None)
            if taken != self._taken:
                self._log.info(
                    "the taskbar %s",
                    "has the icon" if taken else "has not taken the icon; it is tried again",
                )
            self._taken = taken
            self._free_icons(but=size)  # the taskbar keeps a copy of its own

        def _data(self, window: int) -> Any:
            """What names the icon to the taskbar."""
            return _NotifyIconData(cbSize=ctypes.sizeof(_NotifyIconData), hWnd=window, uID=_ICON_ID)

        def _tell_taskbar(self, action: int, data: Any) -> bool:
            return bool(_shell32.Shell_NotifyIconW(action, ctypes.byref(data)))

        def _size(self, window: int) -> int:
            """The small icon's size on the taskbar's screen, by that screen's scaling."""
            dpi = (
                _user32.GetDpiForWindow(_taskbar()) or _user32.GetDpiForWindow(window) or _USUAL_DPI
            )
            return _user32.GetSystemMetricsForDpi(_SM_CXSMICON, dpi)

        def _icon(self, look: str, size: int) -> int:
            if (look, size) not in self._icons:
                self._icons[look, size] = _make_icon(look, size)
            return self._icons[look, size]

        def _free_icons(self, *, but: int | None = None) -> None:
            """End the icons made, all but those of size `but`."""
            for look, size in list(self._icons):
                if size != but:
                    _user32.DestroyIcon(self._icons.pop((look, size)))

        def _log_reason(self) -> None:
            """Log why cats-eye's data cannot be read when that is new, and that it can again."""
            shown = self._shown
            reason = shown.tip if shown is not None and shown.look == "none" else None
            if reason is not None and reason != self._reason:
                self._log.warning(reason)
            elif reason is None and self._reason is not None:
                self._log.info("the icon reads its data again")
            self._reason = reason

        def _open_dashboard(self) -> None:
            shown = self._shown
            if shown is not None and not webbrowser.open(shown.address):
                self._log.warning("no browser opened %s", shown.address)

        def _show_menu(self, window: int) -> None:
            """Show the menu at the mouse and do what is chosen. Messages are answered while it is
            open, so the icon still follows the reads."""
            if self._menu_open:
                return
            self._menu_open = True
            menu = _user32.CreatePopupMenu()
            try:
                _user32.AppendMenuW(menu, _MF_STRING, _OPEN, "Open dashboard")
                _user32.AppendMenuW(menu, _MF_STRING, _CLOSE, "Close the tray icon")
                _user32.SetMenuDefaultItem(menu, _OPEN, False)
                mouse = wintypes.POINT()
                _user32.GetCursorPos(ctypes.byref(mouse))
                # Windows closes the menu on a click elsewhere only when its window is in front,
                # and needs a message after it for the next menu to open properly.
                _user32.SetForegroundWindow(window)
                flags = _TPM_RETURNCMD | _TPM_NONOTIFY | _TPM_RIGHTBUTTON
                chosen = _user32.TrackPopupMenu(menu, flags, mouse.x, mouse.y, 0, window, None)
                _user32.PostMessageW(window, _WM_NULL, 0, 0)
            finally:
                _user32.DestroyMenu(menu)
                self._menu_open = False
            if chosen == _OPEN:
                self._open_dashboard()
            elif chosen == _CLOSE:
                _user32.DestroyWindow(window)

    class WindowsRunKey:
        """The icon's value in the registry's `Run` key of this account (see `tray.RunKey`)."""

        _RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
        _POLICY = r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"
        _APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"

        def __init__(self, name: str = "cats-eye") -> None:
            self._name = name

        def get(self) -> str | None:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self._RUN) as key:
                    return str(winreg.QueryValueEx(key, self._name)[0])
            except FileNotFoundError:
                return None

        def set(self, value: str) -> None:
            root = winreg.HKEY_CURRENT_USER
            with winreg.CreateKeyEx(root, self._RUN, access=winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, self._name, 0, winreg.REG_SZ, value)

        def delete(self) -> bool:
            root = winreg.HKEY_CURRENT_USER
            try:
                with winreg.OpenKey(root, self._RUN, access=winreg.KEY_SET_VALUE) as key:
                    winreg.DeleteValue(key, self._name)
            except FileNotFoundError:
                return False
            return True

        def policy_off(self) -> bool | None:
            """Whether the policy "Do not process the run list" is on, for this account or for the
            PC; None when neither could be read."""
            answers = [
                self._policy_of(root)
                for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE)
            ]
            if True in answers:
                return True
            return None if answers == [None, None] else False

        def switched_off(self) -> bool:
            """Whether Windows keeps the value from starting since it was switched off in Startup
            apps. Windows says so in a value of the same name, which it does not document: its
            first byte was seen to be 2 for a start that is on, and 3 or 1 for one that is off.
            So an odd one is off, and anything else is on. It is only read, never changed."""
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self._APPROVED) as key:
                    said, kind = winreg.QueryValueEx(key, self._name)
            except OSError:
                return False
            return kind == winreg.REG_BINARY and bool(said) and said[0] % 2 == 1

        def _policy_of(self, root: int) -> bool | None:
            try:
                with winreg.OpenKey(root, self._POLICY) as key:
                    return winreg.QueryValueEx(key, "DisableCurrentUserRun")[0] == 1
            except FileNotFoundError:
                return False  # it is not set
            except OSError:
                return None
