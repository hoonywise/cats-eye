import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import IO, Any

import pytest

from cats_eye import proc
from cats_eye.clock import FakeClock, utc
from tests.helpers import SCRIPTS, is_alive, script, wait_until

PY = f'"{sys.executable}"'


def try_lock_in_another_process(path: Path) -> str:
    """What a fresh process gets when it asks for the lock at path: "acquired" or "refused"."""
    done = subprocess.run(
        [sys.executable, str(SCRIPTS / "try_lock.py"), str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def lock_soon(path: Path) -> proc.Lock:
    """The lock at path, waited for: Windows frees the lock of a process that has ended "when
    resources allow", not at once. Fails the test if it is still held after 10 seconds."""
    got: list[proc.Lock] = []

    def taken() -> bool:
        lock = proc.Lock.acquire(path)
        if lock is not None:
            got.append(lock)
        return lock is not None

    wait_until(taken)
    return got[0]


def end_if_alive(pid: int) -> None:
    """End the process pid if it is still running: what a failed test left behind."""
    if is_alive(pid):
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass  # it ended meanwhile


def test_output_goes_to_the_file(tmp_path: Path):
    out = tmp_path / "out.log"
    child = proc.Child.start(
        f"{PY} -c \"print('hello')\"", cwd=str(tmp_path), env=os.environ, output=out
    )
    wait_until(lambda: child.poll() is not None)
    assert child.poll() == 0 and b"hello" in out.read_bytes()


def test_a_program_given_as_a_list_starts_without_a_shell(tmp_path: Path):
    out = tmp_path / "out.log"
    child = proc.Child.start(
        [sys.executable, "-c", "import sys; print(sys.argv[1:])", "a b", "&x"],
        cwd=str(tmp_path),
        env=os.environ,
        output=out,
    )
    wait_until(lambda: child.poll() is not None)
    assert child.poll() == 0
    assert out.read_text().strip() == "['a b', '&x']"


def test_kill_tree_ends_the_grandchild_too(tmp_path: Path):
    pidfile = tmp_path / "grandchild.pid"
    child = proc.Child.start(
        f'{PY} "{SCRIPTS / "grandchild.py"}" "{pidfile}"',
        cwd=str(tmp_path),
        env=os.environ,
        output=tmp_path / "out.log",
    )
    wait_until(pidfile.exists)
    child.kill_tree()
    child.kill_tree()
    assert child.poll() is not None
    wait_until(lambda: not is_alive(int(pidfile.read_text())), seconds=5)


def test_a_missing_folder_is_a_plain_reason(tmp_path: Path):
    with pytest.raises(proc.CannotStart, match="the folder does not exist"):
        proc.Child.start(
            "anything", cwd=str(tmp_path / "nowhere"), env=os.environ, output=tmp_path / "o.log"
        )


def test_a_file_where_the_folder_should_be_is_a_plain_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    not_a_folder = tmp_path / "notes.txt"
    not_a_folder.write_text("not a folder")
    opened: list[IO[bytes]] = []

    def open_and_remember(*args: Any, **kwargs: Any) -> IO[bytes]:
        file = open(*args, **kwargs)
        opened.append(file)
        return file

    monkeypatch.setattr(proc, "open", open_and_remember, raising=False)
    with pytest.raises(proc.CannotStart, match="the folder cannot be used") as caught:
        proc.Child.start(
            "anything", cwd=str(not_a_folder), env=os.environ, output=tmp_path / "o.log"
        )
    assert str(not_a_folder) in str(caught.value)
    assert isinstance(caught.value.__cause__, OSError)
    assert opened and all(file.closed for file in opened)  # the output file is not left open


def test_an_output_file_that_cannot_be_opened_is_a_plain_reason(tmp_path: Path):
    output = tmp_path / "missing" / "o.log"
    with pytest.raises(proc.CannotStart, match="it could not be started") as caught:
        proc.Child.start("anything", cwd=str(tmp_path), env=os.environ, output=output)
    assert str(output) in str(caught.value)
    assert isinstance(caught.value.__cause__, OSError)


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs folder permissions that bind"
)
def test_a_folder_inside_one_that_cannot_be_entered_is_a_plain_reason(tmp_path: Path):
    locked = tmp_path / "locked"
    inner = locked / "inner"
    inner.mkdir(parents=True)
    locked.chmod(0)
    try:
        with pytest.raises(proc.CannotStart, match="the folder cannot be used") as caught:
            proc.Child.start("anything", cwd=str(inner), env=os.environ, output=tmp_path / "o.log")
    finally:
        locked.chmod(0o700)
    assert str(inner) in str(caught.value)
    assert isinstance(caught.value.__cause__, PermissionError)


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs folder permissions that bind"
)
def test_a_folder_that_cannot_be_entered_is_told_apart_without_path_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # From Python 3.14, Path.exists answers False inside a folder it cannot enter, as here.
    locked = tmp_path / "locked"
    inner = locked / "inner"
    inner.mkdir(parents=True)
    monkeypatch.setattr(Path, "exists", lambda self, *args, **kwargs: False)
    locked.chmod(0)
    try:
        with pytest.raises(proc.CannotStart, match="the folder cannot be used") as caught:
            proc.Child.start("anything", cwd=str(inner), env=os.environ, output=tmp_path / "o.log")
    finally:
        locked.chmod(0o700)
    assert isinstance(caught.value.__cause__, PermissionError)


def test_a_folder_inside_a_file_does_not_exist(tmp_path: Path):
    (tmp_path / "notes.txt").write_text("not a folder")
    with pytest.raises(proc.CannotStart, match="the folder does not exist"):
        proc.Child.start(
            "anything",
            cwd=str(tmp_path / "notes.txt" / "inner"),
            env=os.environ,
            output=tmp_path / "o.log",
        )


def test_an_environment_name_with_an_equals_sign_is_a_plain_reason(tmp_path: Path):
    env = {**os.environ, "REGION=WEST": "1"}
    with pytest.raises(proc.CannotStart, match="it could not be started: ") as caught:
        proc.Child.start("anything", cwd=str(tmp_path), env=env, output=tmp_path / "o.log")
    assert isinstance(caught.value.__cause__, ValueError)


def test_a_detached_process_outlives_the_one_that_started_it(tmp_path: Path):
    marker = tmp_path / "done"
    # a parent process calls spawn_detached([python, write_later.py, marker, "2"], log) and exits
    parent = subprocess.run(
        [sys.executable, str(SCRIPTS / "spawn_and_exit.py"), str(marker), str(tmp_path / "log")]
    )
    assert parent.returncode == 0 and not marker.exists()
    wait_until(marker.exists, seconds=10)


def test_the_lock_admits_one_process(tmp_path: Path):
    held = proc.Lock.acquire(tmp_path / "lock")
    assert held is not None
    assert try_lock_in_another_process(tmp_path / "lock") == "refused"
    held.release()
    assert try_lock_in_another_process(tmp_path / "lock") == "acquired"


def test_the_lock_ends_with_its_process(tmp_path: Path):
    holder = subprocess.Popen(
        [sys.executable, str(SCRIPTS / "hold_lock.py"), str(tmp_path / "lock")]
    )
    wait_until(lambda: try_lock_in_another_process(tmp_path / "lock") == "refused")
    holder.kill()
    holder.wait()
    lock_soon(tmp_path / "lock").release()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_when_windows_refuses_to_let_the_child_leave_it_still_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    assert sys.platform == "win32"  # tells type checkers the Windows-only names below exist
    real = subprocess.Popen

    def refuse_breakaway(*a, **kw):
        if kw.get("creationflags", 0) & subprocess.CREATE_BREAKAWAY_FROM_JOB:
            raise PermissionError(13, "Access is denied")
        return real(*a, **kw)

    monkeypatch.setattr(subprocess, "Popen", refuse_breakaway)
    got = proc.spawn_detached([sys.executable, "-c", "pass"], tmp_path / "log")
    assert got.pid > 0 and got.left_parent_group is False


@pytest.mark.skipif(sys.platform != "win32", reason="job objects exist on Windows only")
def test_on_windows_a_started_command_is_in_a_job_object_of_its_own(tmp_path: Path):
    assert sys.platform == "win32"  # tells type checkers the Windows-only names below exist
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.IsProcessInJob.argtypes = (
        wintypes.HANDLE,
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.BOOL),
    )
    kernel32.IsProcessInJob.restype = wintypes.BOOL
    child = proc.Child.start(
        script("sleep_then_exit.py", 60, 0),
        cwd=str(tmp_path),
        env=os.environ,
        output=tmp_path / "out.log",
    )
    try:
        # Without a job object kill_tree falls back to taskkill, and the tree tests pass anyway.
        assert child._job is not None
        inside = wintypes.BOOL()
        handle = int(child._popen._handle)  # pyright: ignore[reportAttributeAccessIssue]
        assert kernel32.IsProcessInJob(handle, child._job, ctypes.byref(inside))
        assert inside.value
    finally:
        child.kill_tree()


@pytest.mark.skipif(sys.platform != "win32", reason="job objects exist on Windows only")
def test_on_windows_the_job_object_alone_ends_the_whole_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    assert sys.platform == "win32"  # tells type checkers the Windows-only names below exist
    fell_back: list[int] = []
    monkeypatch.setattr(proc, "_taskkill_tree", fell_back.append)  # the fall-back does nothing
    pidfile = tmp_path / "grandchild.pid"
    child = proc.Child.start(
        f'{PY} "{SCRIPTS / "grandchild.py"}" "{pidfile}"',
        cwd=str(tmp_path),
        env=os.environ,
        output=tmp_path / "out.log",
    )
    try:
        assert child._job is not None
        wait_until(pidfile.exists)
        grandchild = int(pidfile.read_text())
        child.kill_tree()
        assert fell_back == [] and child.poll() is not None
        wait_until(lambda: not is_alive(grandchild), seconds=5)
    finally:
        monkeypatch.undo()  # the fall-back is back, so a failure above leaves nothing running
        child.kill_tree()


@pytest.mark.skipif(sys.platform != "win32", reason="job objects exist on Windows only")
def test_a_command_ends_when_its_runner_dies(tmp_path: Path):
    pidfile = tmp_path / "program.pid"
    command = script("write_pid_then_sleep.py", pidfile, 3600)
    with subprocess.Popen(
        [sys.executable, str(SCRIPTS / "start_and_wait.py"), command, str(tmp_path / "out.log")],
        stdout=subprocess.PIPE,
        text=True,
    ) as runner:
        assert runner.stdout is not None
        # Everything is inside the try: a failure anywhere must end the runner, or leaving the
        # block waits for it, and it sleeps an hour.
        program: int | None = None
        try:
            holder = int(runner.stdout.readline())  # printed once the command is started
            wait_until(pidfile.exists)
            program = started = int(pidfile.read_text())
            os.kill(holder, signal.SIGTERM)  # on Windows it is ended at once, as Task Manager does
            wait_until(lambda: not is_alive(started), seconds=5)
        finally:
            runner.kill()
            if program is None and pidfile.exists():  # written whole (write_pid_then_sleep.py)
                program = int(pidfile.read_text())
            if program is not None:
                end_if_alive(program)


@pytest.mark.skipif(sys.platform != "win32", reason="job objects exist on Windows only")
def test_a_program_a_batch_file_starts_at_once_is_inside_the_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    assert sys.platform == "win32"  # tells type checkers the Windows-only names below exist
    assign = proc._kernel32.AssignProcessToJobObject

    def assign_late(job: int, process: int) -> int:
        time.sleep(0.2)  # a busy PC can take this long between the start and the job
        return assign(job, process)

    monkeypatch.setattr(proc._kernel32, "AssignProcessToJobObject", assign_late)

    def stop_one(n: int) -> None:
        pidfile = tmp_path / f"program-{n}.pid"
        batch = tmp_path / f"job-{n}.bat"
        batch.write_text(f"{script('write_pid_then_sleep.py', pidfile, 60)}\r\n")
        child = proc.Child.start(
            f'"{batch}"', cwd=str(tmp_path), env=os.environ, output=tmp_path / "out.log"
        )
        program = None
        try:
            wait_until(pidfile.exists)
            program = running = int(pidfile.read_text())
            child.kill_tree()  # as Stop and the time limit do
            try:  # the job is empty at once; tasklist can list the program a moment longer
                wait_until(lambda: not is_alive(running), seconds=5)
            except AssertionError:
                raise AssertionError(
                    f"try {n}: the batch file's program is still running"
                ) from None
        finally:
            child.kill_tree()
            if program is not None:
                end_if_alive(program)

    for n in range(20):
        stop_one(n)


@pytest.mark.skipif(sys.platform != "win32", reason="job objects exist on Windows only")
def test_on_windows_what_a_command_left_running_ends_once_its_child_is_let_go(tmp_path: Path):
    pidfile = tmp_path / "left.pid"
    leave = (
        "import subprocess, sys; subprocess.Popen("
        f"[sys.executable, {str(SCRIPTS / 'write_pid_then_sleep.py')!r}, {str(pidfile)!r}, '60'])"
    )
    held = [
        proc.Child.start(
            [sys.executable, "-c", leave],
            cwd=str(tmp_path),
            env=os.environ,
            output=tmp_path / "o.log",
        )
    ]
    left: int | None = None
    try:  # everything is inside: a failure anywhere must not leave the program running
        wait_until(pidfile.exists)
        left = program = int(pidfile.read_text())
        wait_until(lambda: held[0].poll() == 0)
        assert is_alive(program)  # the command ended by itself and left this program running
        held.clear()  # let go, as a runner does when it ends
        wait_until(lambda: not is_alive(program), seconds=5)
    finally:
        held.clear()
        if left is None and pidfile.exists():  # written whole (write_pid_then_sleep.py)
            left = int(pidfile.read_text())
        if left is not None:
            end_if_alive(left)


@pytest.mark.skipif(sys.platform != "win32", reason="job objects exist on Windows only")
def test_on_windows_no_other_process_is_handed_the_job(tmp_path: Path):
    """A process handed the job would keep it open, and the command running, after its own
    holder had ended."""
    assert sys.platform == "win32"  # tells type checkers the Windows-only names below exist
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetHandleInformation.argtypes = (wintypes.HANDLE, wintypes.LPDWORD)
    kernel32.GetHandleInformation.restype = wintypes.BOOL
    handle_flag_inherit = 0x1
    child = proc.Child.start(
        script("sleep_then_exit.py", 60, 0),
        cwd=str(tmp_path),
        env=os.environ,
        output=tmp_path / "out.log",
    )
    try:
        assert child._job is not None
        flags = wintypes.DWORD()
        assert kernel32.GetHandleInformation(child._job, ctypes.byref(flags))
        assert not flags.value & handle_flag_inherit
    finally:
        child.kill_tree()


@pytest.mark.skipif(sys.platform != "win32", reason="job objects exist on Windows only")
@pytest.mark.parametrize("refused", ["CreateJobObjectW", "AssignProcessToJobObject"])
def test_on_windows_a_command_windows_will_not_put_in_a_job_still_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refused: str
):
    assert sys.platform == "win32"  # tells type checkers the Windows-only names below exist
    monkeypatch.setattr(proc._kernel32, refused, lambda *args: 0)
    out = tmp_path / "out.log"
    child = proc.Child.start(
        [sys.executable, "-c", "print('ran')"], cwd=str(tmp_path), env=os.environ, output=out
    )
    assert child._job is None  # kill_tree falls back to taskkill
    wait_until(lambda: child.poll() is not None)
    assert child.poll() == 0 and b"ran" in out.read_bytes()


@pytest.mark.skipif(sys.platform != "win32", reason="job objects exist on Windows only")
@pytest.mark.parametrize(
    ("refused", "failed"), [("Thread32First", 0), ("ResumeThread", 0xFFFFFFFF)]
)
def test_on_windows_a_command_that_cannot_be_let_run_is_ended_with_a_plain_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refused: str, failed: int
):
    assert sys.platform == "win32"  # tells type checkers the Windows-only names below exist
    import ctypes

    access_denied = 5

    def refuse(*args: object) -> int:
        ctypes.set_last_error(access_denied)
        return failed

    if refused == "Thread32First":
        why = "its first thread was not found"
    else:
        why = ctypes.FormatError(access_denied).rstrip(".")  # "Access is denied", in any language
    real_popen = subprocess.Popen
    started: list[subprocess.Popen[Any]] = []

    def popen_and_remember(*args: Any, **kwargs: Any) -> subprocess.Popen[Any]:
        started.append(real_popen(*args, **kwargs))
        return started[-1]

    monkeypatch.setattr(proc._kernel32, refused, refuse)
    monkeypatch.setattr(subprocess, "Popen", popen_and_remember)
    with pytest.raises(proc.CannotStart) as caught:
        proc.Child.start(
            script("sleep_then_exit.py", 60, 0),
            cwd=str(tmp_path),
            env=os.environ,
            output=tmp_path / "out.log",
        )
    assert str(caught.value) == (
        f"it could not be started: it was created, but Windows would not let it run ({why})"
    )
    assert len(started) == 1 and started[0].poll() is not None  # not left waiting


class _FakeThreadWalk:
    """The thread snapshot as Windows might give it for a command started suspended: a thread
    that is not suspended (one security software put into the new process, say) listed first,
    under the command's process id, before the real ones. Opening it gives a pretend handle,
    which resuming leaves as it was (0: it was not suspended) and closing lets go of."""

    THREAD = 0xFFFFFFF0
    HANDLE = 0x7FFF0001
    NAMES = ("Thread32First", "Thread32Next", "OpenThread", "ResumeThread", "CloseHandle")

    def __init__(self, monkeypatch: pytest.MonkeyPatch, started: list[subprocess.Popen[Any]]):
        self.started = started
        self.pretended = False
        self.real: dict[str, Any] = {}
        assert sys.platform == "win32"  # tells type checkers the Windows-only names below exist
        for name in self.NAMES:
            self.real[name] = getattr(proc._kernel32, name)
            monkeypatch.setattr(proc._kernel32, name, getattr(self, name))

    def Thread32First(self, snapshot: int, entry: Any) -> int:
        self.pretended = True
        entry._obj.th32OwnerProcessID = self.started[-1].pid
        entry._obj.th32ThreadID = self.THREAD
        return 1

    def Thread32Next(self, snapshot: int, entry: Any) -> int:
        if self.pretended:  # the real walk starts after the pretend thread
            self.pretended = False
            return self.real["Thread32First"](snapshot, entry)
        return self.real["Thread32Next"](snapshot, entry)

    def OpenThread(self, access: int, inherit: bool, thread: int) -> int:
        if thread == self.THREAD:
            return self.HANDLE
        return self.real["OpenThread"](access, inherit, thread)

    def ResumeThread(self, thread: int) -> int:
        return 0 if thread == self.HANDLE else self.real["ResumeThread"](thread)

    def CloseHandle(self, handle: int) -> int:
        return 1 if handle == self.HANDLE else self.real["CloseHandle"](handle)


def _remembering_popen(
    monkeypatch: pytest.MonkeyPatch,
) -> list[subprocess.Popen[Any]]:
    """Each Popen started from now on, in order."""
    real_popen = subprocess.Popen
    started: list[subprocess.Popen[Any]] = []

    def popen_and_remember(*args: Any, **kwargs: Any) -> subprocess.Popen[Any]:
        started.append(real_popen(*args, **kwargs))
        return started[-1]

    monkeypatch.setattr(subprocess, "Popen", popen_and_remember)
    return started


@pytest.mark.skipif(sys.platform != "win32", reason="job objects exist on Windows only")
def test_on_windows_a_command_runs_when_another_thread_is_listed_before_its_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    started = _remembering_popen(monkeypatch)
    _FakeThreadWalk(monkeypatch, started)
    out = tmp_path / "out.log"
    child = proc.Child.start(
        [sys.executable, "-c", "print('ran')"], cwd=str(tmp_path), env=os.environ, output=out
    )
    try:
        wait_until(lambda: child.poll() is not None)  # never, were it left suspended
        assert child.poll() == 0 and b"ran" in out.read_bytes()
    finally:
        child.kill_tree()


@pytest.mark.skipif(sys.platform != "win32", reason="job objects exist on Windows only")
def test_on_windows_a_command_none_of_whose_threads_was_suspended_is_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    assert sys.platform == "win32"  # tells type checkers the Windows-only names below exist
    started = _remembering_popen(monkeypatch)
    monkeypatch.setattr(proc._kernel32, "ResumeThread", lambda thread: 0)  # none was suspended
    with pytest.raises(proc.CannotStart) as caught:
        proc.Child.start(
            script("sleep_then_exit.py", 60, 0),
            cwd=str(tmp_path),
            env=os.environ,
            output=tmp_path / "out.log",
        )
    assert str(caught.value) == (
        "it could not be started: it was created, but Windows would not let it run "
        "(none of its threads was waiting to run)"
    )
    assert len(started) == 1 and started[0].poll() is not None  # not left waiting


def test_poll_gives_the_exit_code(tmp_path: Path):
    child = proc.Child.start(
        script("exit_with.py", 3), cwd=str(tmp_path), env=os.environ, output=tmp_path / "out.log"
    )
    wait_until(lambda: child.poll() is not None)
    assert child.poll() == 3


def test_a_child_given_a_clock_notes_when_it_ended(tmp_path: Path):
    """By that clock, as it ends: the moment stays the same however late it is asked for."""
    clk = FakeClock(utc(2026, 12, 9, 8))
    child = proc.Child.start(
        script("exit_with.py", 3),
        cwd=str(tmp_path),
        env=os.environ,
        output=tmp_path / "out.log",
        clock=clk.now,
    )
    wait_until(lambda: child.ended() is not None)
    clk.advance(minutes=5)
    assert child.ended() == (3, utc(2026, 12, 9, 8))


def test_a_child_is_not_ended_while_it_is_going(tmp_path: Path):
    pidfile = tmp_path / "check.pid"
    child = proc.Child.start(
        script("write_pid_then_sleep.py", pidfile, 3600),
        cwd=str(tmp_path),
        env=os.environ,
        output=tmp_path / "out.log",
        clock=FakeClock(utc(2026, 12, 9, 8)).now,
    )
    try:
        wait_until(pidfile.exists)
        assert child.ended() is None
    finally:
        child.kill_tree()
    wait_until(lambda: child.ended() is not None)


def test_the_command_runs_in_its_folder_with_its_environment(tmp_path: Path):
    out = tmp_path / "out.log"
    out.write_bytes(b"earlier\n")
    command = (
        f"{PY} -c \"import os; open('here.txt', 'w').write(os.environ['CATS_EYE_TEST_REGION']);"
        " print('later')\""
    )
    env = {**os.environ, "CATS_EYE_TEST_REGION": "west"}
    child = proc.Child.start(command, cwd=str(tmp_path), env=env, output=out)
    wait_until(lambda: child.poll() is not None)
    assert child.poll() == 0
    assert (tmp_path / "here.txt").read_text() == "west"
    assert out.read_bytes().replace(b"\r\n", b"\n") == b"earlier\nlater\n"


def test_kill_tree_after_the_command_ended_keeps_its_exit_code(tmp_path: Path):
    out = tmp_path / "out.log"
    command = f"{PY} -c \"print('bye'); raise SystemExit(3)\""
    child = proc.Child.start(command, cwd=str(tmp_path), env=os.environ, output=out)
    wait_until(lambda: b"bye" in out.read_bytes())
    time.sleep(1)  # it has ended, but nobody has collected its exit code yet
    child.kill_tree()
    assert child.poll() == 3


def test_a_detached_process_writes_to_the_end_of_its_log(tmp_path: Path):
    log = tmp_path / "log"
    log.write_bytes(b"earlier\n")
    got = proc.spawn_detached([sys.executable, "-c", "print('later')"], log)
    assert got.pid > 0
    assert got.left_parent_group or sys.platform == "win32"  # Windows may refuse; see above
    wait_until(lambda: b"later" in log.read_bytes())
    assert log.read_bytes().replace(b"\r\n", b"\n") == b"earlier\nlater\n"


def test_the_lock_is_not_handed_down_to_processes_its_holder_starts(tmp_path: Path):
    lock = tmp_path / "lock"
    with subprocess.Popen(
        [sys.executable, str(SCRIPTS / "hold_lock.py"), str(lock), "start-a-child"],
        stdout=subprocess.PIPE,
        text=True,
    ) as holder:
        assert holder.stdout is not None
        started = int(holder.stdout.readline())  # printed once it holds the lock
        holder.kill()
        holder.wait()
    try:
        held = lock_soon(lock)  # never, if the child had been handed the lock
        assert is_alive(started)
        held.release()
    finally:
        os.kill(started, signal.SIGTERM)
    wait_until(lambda: not is_alive(started))
