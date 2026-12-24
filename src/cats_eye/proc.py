"""Start a detached process; start a command and end its whole tree; the one-scheduler lock."""

import os
import signal
import subprocess
import sys
import threading
import time
import weakref
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from io import BufferedWriter
from pathlib import Path
from typing import Self

KILL_WAIT_S = 10.0


class CannotStart(Exception):
    """A command could not be started. The text is a plain reason."""


@dataclass(frozen=True)
class Spawned:
    """A process started by spawn_detached. left_parent_group is False when Windows refused to let
    it leave the job the starting process is in, so whatever ends that job can end it too."""

    pid: int
    left_parent_group: bool


def _wait_for(condition: Callable[[], bool], seconds: float) -> bool:
    """True as soon as condition() is; False if it is still false after `seconds`."""
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.05)
    return True


if sys.platform == "win32":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _kernel32.TerminateJobObject.restype = wintypes.BOOL
    _kernel32.QueryInformationJobObject.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.LPDWORD,
    )
    _kernel32.QueryInformationJobObject.restype = wintypes.BOOL
    _kernel32.SetInformationJobObject.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    )
    _kernel32.SetInformationJobObject.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    _kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _kernel32.Thread32First.argtypes = (wintypes.HANDLE, wintypes.LPVOID)
    _kernel32.Thread32First.restype = wintypes.BOOL
    _kernel32.Thread32Next.argtypes = (wintypes.HANDLE, wintypes.LPVOID)
    _kernel32.Thread32Next.restype = wintypes.BOOL
    _kernel32.OpenThread.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _kernel32.OpenThread.restype = wintypes.HANDLE
    _kernel32.ResumeThread.argtypes = (wintypes.HANDLE,)
    _kernel32.ResumeThread.restype = wintypes.DWORD

    _JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION = 1
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    _CREATE_SUSPENDED = 0x4
    _TH32CS_SNAPTHREAD = 0x4
    _THREAD_SUSPEND_RESUME = 0x2
    _INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
    _RESUME_FAILED = 0xFFFFFFFF

    class _JobAccounting(ctypes.Structure):
        """JOBOBJECT_BASIC_ACCOUNTING_INFORMATION."""

        _fields_ = [
            ("TotalUserTime", wintypes.LARGE_INTEGER),
            ("TotalKernelTime", wintypes.LARGE_INTEGER),
            ("ThisPeriodTotalUserTime", wintypes.LARGE_INTEGER),
            ("ThisPeriodTotalKernelTime", wintypes.LARGE_INTEGER),
            ("TotalPageFaultCount", wintypes.DWORD),
            ("TotalProcesses", wintypes.DWORD),
            ("ActiveProcesses", wintypes.DWORD),
            ("TotalTerminatedProcesses", wintypes.DWORD),
        ]

    class _BasicLimits(ctypes.Structure):
        """JOBOBJECT_BASIC_LIMIT_INFORMATION."""

        _fields_ = [
            ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
            ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _IoCounters(ctypes.Structure):
        """IO_COUNTERS."""

        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class _JobLimits(ctypes.Structure):
        """JOBOBJECT_EXTENDED_LIMIT_INFORMATION."""

        _fields_ = [
            ("BasicLimitInformation", _BasicLimits),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class _ThreadEntry(ctypes.Structure):
        """THREADENTRY32."""

        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ThreadID", wintypes.DWORD),
            ("th32OwnerProcessID", wintypes.DWORD),
            ("tpBasePri", wintypes.LONG),
            ("tpDeltaPri", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
        ]

    def _start_detached(args: Sequence[str], out: BufferedWriter, cwd: Path | None) -> Spawned:
        # CREATE_NO_WINDOW, not DETACHED_PROCESS: the commands a runner starts inherit a hidden
        # console, so no window flashes.
        flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            started = subprocess.Popen(
                args,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB,
            )
        except PermissionError:
            # This process is in a job that does not allow breakaway, so the new one stays in it.
            started = subprocess.Popen(
                args,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                creationflags=flags,
            )
            return Spawned(started.pid, left_parent_group=False)
        return Spawned(started.pid, left_parent_group=True)

    def _start_in_group(
        command: str | Sequence[str], cwd: str, env: dict[str, str], out: BufferedWriter
    ) -> tuple[subprocess.Popen[bytes], int | None]:
        """Start the command in a job object of its own; everything it starts joins that job. It
        is started suspended and runs only once it is in the job, so nothing it starts is left
        outside. The job's handle closes when the Popen is let go, or when this process ends,
        and that ends whatever is still in the job. The job is None when Windows refused one;
        the command runs all the same and kill_tree falls back to taskkill. A text runs through
        the shell; a list of arguments starts its program with none. If it cannot be let run, it
        is ended and CannotStart is raised."""
        popen = subprocess.Popen(
            command,
            shell=isinstance(command, str),
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | _CREATE_SUSPENDED,
        )
        job = None
        try:
            job = _job_holding(int(popen._handle))  # pyright: ignore[reportAttributeAccessIssue]
            why = _resume(popen.pid)
            if why is not None:
                raise CannotStart(
                    "it could not be started: it was created, but Windows would not let it run"
                    f" ({why})"
                )
        except BaseException:  # never left waiting to run
            popen.kill()
            popen.wait()
            if job is not None:
                _kernel32.CloseHandle(job)
            raise
        if job is not None:
            weakref.finalize(popen, _kernel32.CloseHandle, job)
        return popen, job

    def _job_holding(process: int) -> int | None:
        """A new job object with the process in it, which ends all in it when its last handle
        closes; None when Windows refused one. Its handle is not inheritable, so no process
        started later holds it open."""
        job = _kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        limits = _JobLimits()
        limits.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        # Refused, the job still ends the tree on kill_tree, but not when its handle closes.
        _kernel32.SetInformationJobObject(
            job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits), ctypes.sizeof(limits)
        )
        if not _kernel32.AssignProcessToJobObject(job, process):
            _kernel32.CloseHandle(job)
            return None
        return job

    def _resume(pid: int) -> str | None:
        """Let the suspended process pid run; None once it does, else why not. Popen closes its
        handle to the process's first thread, so every thread the process has is resumed: the
        first one, which was suspended, then runs. Resuming a thread that was not suspended (one
        security software put into the new process, say) changes nothing. When none was
        suspended, the first thread was not found waiting, and the process is not let run."""
        snapshot = _kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPTHREAD, 0)
        if snapshot == _INVALID_HANDLE_VALUE:
            return _windows_says(ctypes.get_last_error())
        threads: list[int] = []
        try:
            entry = _ThreadEntry(dwSize=ctypes.sizeof(_ThreadEntry))
            found = _kernel32.Thread32First(snapshot, ctypes.byref(entry))
            while found:
                if entry.th32OwnerProcessID == pid:
                    threads.append(entry.th32ThreadID)
                found = _kernel32.Thread32Next(snapshot, ctypes.byref(entry))
        finally:
            _kernel32.CloseHandle(snapshot)
        if not threads:
            return "its first thread was not found"
        resumed = False
        refused: str | None = None
        for thread_id in threads:
            before = _resume_thread(thread_id)
            if isinstance(before, str):
                refused = refused or before
            elif before >= 1:
                resumed = True
        if resumed:
            return None
        return refused or "none of its threads was waiting to run"

    def _resume_thread(thread_id: int) -> int | str:
        """Let the thread run: how many times it was suspended before (0: it was not), else why
        not."""
        thread = _kernel32.OpenThread(_THREAD_SUSPEND_RESUME, False, thread_id)
        if not thread:
            return _windows_says(ctypes.get_last_error())
        try:
            before = _kernel32.ResumeThread(thread)
            if before == _RESUME_FAILED:
                return _windows_says(ctypes.get_last_error())
            return before
        finally:
            _kernel32.CloseHandle(thread)

    def _windows_says(error: int) -> str:
        """Windows' own words for the error, such as "Access is denied"."""
        return ctypes.FormatError(error).rstrip(".")

    def _job_is_empty(job: int) -> bool:
        info = _JobAccounting()
        asked = _kernel32.QueryInformationJobObject(
            job,
            _JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
            None,
        )
        if not asked:
            return True  # cannot tell; the command itself having ended has to do
        return info.ActiveProcesses == 0

    def _taskkill_tree(pid: int) -> None:
        taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
        try:
            subprocess.run(
                [str(taskkill), "/PID", str(pid), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
                timeout=KILL_WAIT_S,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass  # missing, blocked or stuck: the wait that follows tells whether the command ended

    def _end_tree(popen: subprocess.Popen[bytes], job: int | None) -> bool:
        if job is not None and _kernel32.TerminateJobObject(job, 1):
            return _wait_for(lambda: popen.poll() is not None and _job_is_empty(job), KILL_WAIT_S)
        if popen.poll() is None:  # while popen holds its handle, its process id is not reused
            _taskkill_tree(popen.pid)
        return _wait_for(lambda: popen.poll() is not None, KILL_WAIT_S)

    def _lock(file: BufferedWriter) -> bool:
        file.seek(0)
        try:
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True

    def _unlock(file: BufferedWriter) -> None:
        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _start_detached(args: Sequence[str], out: BufferedWriter, cwd: Path | None) -> Spawned:
        started = subprocess.Popen(
            args,
            start_new_session=True,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
        )
        return Spawned(started.pid, left_parent_group=True)

    def _start_in_group(
        command: str | Sequence[str], cwd: str, env: dict[str, str], out: BufferedWriter
    ) -> tuple[subprocess.Popen[bytes], int | None]:
        """Start the command as the leader of a new process group (its id is the command's
        process id); everything it starts joins that group. A text runs through the shell; a
        list of arguments starts its program with none."""
        popen = subprocess.Popen(
            command,
            shell=isinstance(command, str),
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        return popen, None

    def _signal_group(group: int, signum: int) -> bool:
        """Send signum to the group. False when nothing of it is running any more."""
        try:
            os.killpg(group, signum)
        except ProcessLookupError:
            return False
        except PermissionError:
            return False  # macOS answers EPERM when all that is left is exiting or a zombie
        return True

    def _group_gone(popen: subprocess.Popen[bytes]) -> bool:
        # The command itself must be collected: until then its zombie keeps the group alive on
        # Linux, and on macOS the group can look empty while the command is still exiting.
        return popen.poll() is not None and not _signal_group(popen.pid, 0)

    def _end_tree(popen: subprocess.Popen[bytes], job: int | None) -> bool:
        group = popen.pid
        _signal_group(group, signal.SIGTERM)
        if _wait_for(lambda: _group_gone(popen), KILL_WAIT_S):
            return True
        _signal_group(group, signal.SIGKILL)
        return _wait_for(lambda: _group_gone(popen), KILL_WAIT_S)

    def _lock(file: BufferedWriter) -> bool:
        try:
            fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True

    def _unlock(file: BufferedWriter) -> None:
        fcntl.flock(file.fileno(), fcntl.LOCK_UN)


def spawn_detached(args: Sequence[str], log: Path, *, cwd: Path | None = None) -> Spawned:
    """Start args as a process that outlives this one, its output added to the end of log, in
    the folder cwd, else in this process's current folder."""
    with open(log, "ab") as out:
        return _start_detached(args, out, cwd)


class Child:
    """A command started through the shell, or a program started from a list of arguments, kept
    together with everything it starts: a process group on a Mac, a job object on Windows. On
    Windows whatever is left of it is ended once the Child is let go or this process ends, so
    keep it while the command should run."""

    def __init__(self, popen: subprocess.Popen[bytes], job: int | None) -> None:
        self._popen = popen
        self._job = job
        self._tree_gone = False
        self._end: tuple[int, datetime] | None = None  # set once by the thread `_note_end`

    @classmethod
    def start(
        cls,
        command: str | Sequence[str],
        *,
        cwd: str,
        env: Mapping[str, str],
        output: Path,
        clock: Callable[[], datetime] | None = None,
    ) -> Self:
        """Start command in the folder cwd, its output and errors added to the end of output: a
        text through the shell, a list of arguments with no shell. Any failure to start raises
        CannotStart. Given a clock, a thread waits for it to end and notes when (`ended`)."""
        try:
            # os.stat, not Path.exists: from Python 3.14 that answers False, rather than raising
            # PermissionError, inside a folder we cannot enter. That error goes to the handler.
            try:
                os.stat(cwd)
            except (FileNotFoundError, NotADirectoryError, ValueError):
                raise CannotStart(f"the folder does not exist: {cwd}") from None
            with open(output, "ab") as out:
                popen, job = _start_in_group(command, cwd, dict(env), out)
        except OSError as err:
            why = err.strerror or str(err)
            # A Mac names the folder in the error; Windows does not, so look at the folder again
            # (os.path.isdir answers False rather than raising when the folder cannot be reached).
            if err.filename == cwd or not os.path.isdir(cwd):
                raise CannotStart(f"the folder cannot be used: {cwd} ({why})") from err
            if err.filename:
                why = f"{why}: {err.filename}"
            raise CannotStart(f"it could not be started: {why}") from err
        except ValueError as err:  # a NUL in the command or a path, "=" in an environment name
            raise CannotStart(f"it could not be started: {err}") from err
        child = cls(popen, job)
        if clock is not None:
            threading.Thread(target=child._note_end, args=(clock,), daemon=True).start()
        return child

    @property
    def pid(self) -> int:
        return self._popen.pid

    def poll(self) -> int | None:
        """The exit code once the command has ended, else None."""
        return self._popen.poll()

    def ended(self) -> tuple[int, datetime] | None:
        """The exit code and the moment the command ended, by the clock it was started with; None
        while it is going, or when it was started without a clock."""
        return self._end

    def _note_end(self, clock: Callable[[], datetime]) -> None:
        code = self._popen.wait()
        self._end = (code, clock())  # one assignment: the code is never seen without its moment

    def kill_tree(self) -> None:
        """End the command and everything it started, and return once nothing of it is left.
        After that, calling it again does nothing. If the tree outlasts every wait (10 seconds
        each), it returns anyway and a later call tries again."""
        if not self._tree_gone:
            self._tree_gone = _end_tree(self._popen, self._job)


class Lock:
    """An exclusive lock on a file, held until release() or until this process ends."""

    def __init__(self, file: BufferedWriter) -> None:
        self._file = file  # the lock lives as long as this file stays open

    @classmethod
    def acquire(cls, path: Path) -> Self | None:
        """The lock, or None when another process holds it."""
        file = open(path, "ab")
        if not _lock(file):
            file.close()
            return None
        return cls(file)

    @classmethod
    def acquire_within(
        cls, path: Path, seconds: float, every: float, sleep: Callable[[float], None]
    ) -> Self | None:
        """The lock, tried again every `every` seconds for up to `seconds` while another process
        holds it; None when it still does. A command holds the scheduler's lock for a moment
        while it carries out a request with no scheduler running."""
        lock = cls.acquire(path)
        for _ in range(round(seconds / every)):
            if lock is not None:
                break
            sleep(every)
            lock = cls.acquire(path)
        return lock

    def release(self) -> None:
        if self._file.closed:
            return
        _unlock(self._file)
        self._file.close()
