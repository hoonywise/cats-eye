"""The tray icon's decisions: what it shows, its console and how it starts at sign-in."""

import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from cats_eye import dashboard, db, doctor, paths, proc, scheduler, store, tray, tray_win
from cats_eye.dashboard import day
from tests.builders import LA, World, at, job, local
from tests.cli_helpers import saved
from tests.helpers import wait_until

NOW = local(9, 30)


def with_settings(
    home: Path, *, saved_port: int | None = None, serving: int | None = None, beat_at=None
) -> None:
    """A database holding the port settings given and, with `beat_at`, the dashboard's
    heartbeat."""
    with closing(db.connect(home)) as conn:
        if saved_port is not None:
            store.set_setting(conn, dashboard.PORT_SETTING, str(saved_port))
        if serving is not None:
            store.set_setting(conn, dashboard.SERVING_PORT, str(serving))
        if beat_at is not None:
            store.beat(conn, "dashboard", 1, beat_at, started_at=beat_at)


def set_version(home: Path, version: int) -> None:
    with closing(sqlite3.connect(paths.db_file(home))) as conn:
        conn.execute(f"PRAGMA user_version = {version}")


def units(text: str) -> int:
    """The length Windows counts: UTF-16 units."""
    return len(text.encode("utf-16-le")) // 2


def test_the_tip_is_the_eye_words_then_the_summary():
    said = tray.tip(
        "running or waiting", "1 running, all done by about 10:04", dashboard_running=True
    )
    assert said == "cats-eye: running or waiting. 1 running, all done by about 10:04"


@pytest.mark.parametrize(
    ("works", "end"),
    [
        (True, "The dashboard is not running; the keep-alive starts it within 5 minutes."),
        (False, "The dashboard is not running."),
    ],
)
def test_the_tip_says_when_the_dashboard_is_not_running(works, end):
    said = tray.tip(
        "nothing needs attention", "nothing running", dashboard_running=False, keepalive_works=works
    )
    assert said == f"cats-eye: nothing needs attention. nothing running. {end}"
    assert units(said) <= tray.TIP_LIMIT
    cut = tray.tip("needs attention", "x" * 200, dashboard_running=False, keepalive_works=works)
    assert len(cut) == 127
    assert cut.endswith(f"x… {end}")


def test_a_long_tip_is_cut_to_127_characters():
    up = tray.tip("needs attention", "x" * 200, dashboard_running=True)
    assert len(up) == 127
    assert up.startswith("cats-eye: needs attention. x")
    assert up.endswith("x…")


@pytest.mark.parametrize(("running", "works"), [(True, False), (False, False), (False, True)])
@pytest.mark.parametrize("shift", ["", "a"])
def test_an_emoji_counts_as_two_and_is_never_cut_through(running, works, shift):
    said = tray.tip(
        "needs attention",
        shift + "\U0001f408" * 200,
        dashboard_running=running,
        keepalive_works=works,
    )
    said.encode("utf-16-le")  # half of a pair would not encode
    assert tray.TIP_LIMIT - 1 <= units(said) <= tray.TIP_LIMIT
    assert "\U0001f408…" in said


def test_a_tip_that_just_fits_is_not_cut():
    summary = "x" * (127 - len("cats-eye: good. "))
    said = tray.tip("good", summary, dashboard_running=True)
    assert said == f"cats-eye: good. {summary}"


@pytest.mark.parametrize(("running", "works"), [(True, False), (False, False), (False, True)])
def test_the_tip_is_never_too_long_whatever_it_is_given(running, works):
    said = tray.tip("w" * 300, "s" * 300, dashboard_running=running, keepalive_works=works)
    assert units(said) <= tray.TIP_LIMIT


def test_the_tip_stays_on_one_line():
    said = tray.tip("needs\nattention", "next:\r\nBuild\tat 9:00", dashboard_running=True)
    assert said == "cats-eye: needs attention. next: Build at 9:00"


def test_read_opens_the_port_the_dashboard_opened(home):
    with_settings(home, saved_port=2287, serving=2290, beat_at=NOW)
    shown = tray.read(home, NOW, LA)
    assert shown.address == "http://127.0.0.1:2290"
    assert "The dashboard" not in shown.tip


def test_read_takes_the_saved_port_when_the_dashboard_is_down(home):
    with_settings(home, saved_port=2291, serving=2290, beat_at=local(8))  # it died
    shown = tray.read(home, NOW, LA)
    assert shown.address == "http://127.0.0.1:2291"
    assert shown.tip.endswith(" The dashboard is not running.")


@pytest.mark.parametrize(
    ("beat_at", "problem", "works"),
    [
        (local(9, 27), None, True),
        (None, None, False),  # there is no keep-alive on this PC
        (local(9, 20), None, False),  # it has missed two passes
        (local(9, 27), "the keep-alive has stopped checking in", False),
    ],
)
def test_read_says_the_keep_alive_starts_the_dashboard_only_when_it_works(
    home, beat_at, problem, works
):
    """By the same rule as `restart`, which is refused when nothing would start it again."""
    with closing(db.connect(home)) as conn:
        if beat_at is not None:
            store.beat(conn, "keeper", 1, beat_at, started_at=beat_at)
        store.set_setting(conn, scheduler.KEEPALIVE_PROBLEM, problem)
    promise = "The dashboard is not running; the keep-alive starts it within 5 minutes."
    end = promise if works else "The dashboard is not running."
    assert tray.read(home, NOW, LA).tip.endswith(f" {end}")


def test_read_falls_back_to_the_saved_port(home):
    with_settings(home, saved_port=2291, beat_at=NOW)
    assert tray.read(home, NOW, LA).address == "http://127.0.0.1:2291"
    with closing(db.connect(home)) as conn:
        store.set_setting(conn, dashboard.PORT_SETTING, None)
    assert tray.read(home, NOW, LA).address == "http://127.0.0.1:2287"


def test_read_says_the_header_look_and_words(home):
    w = World(job("refresh", start=at("08:45")), start=local(8))
    w.to(local(9))
    w.finish("refresh", exit_code=3)  # no tries left: failed
    with closing(saved(home, w)) as conn:
        store.beat(conn, "scheduler", 1, local(9, 29, 30), started_at=local(9, 29, 30))
        header = day.glance(conn, NOW, LA)
    shown = tray.read(home, NOW, LA)
    assert shown.look == "bad"
    assert shown.tip.startswith("cats-eye: needs attention. ")
    assert shown.tip == tray.tip(header.words, header.summary, dashboard_running=False)


def test_read_is_grey_with_the_reason_when_the_database_cannot_open(home):
    with_settings(home, saved_port=2291)
    set_version(home, db.SCHEMA_VERSION + 1)
    shown = tray.read(home, NOW, LA)
    assert shown.look == "none"
    assert shown.tip.startswith(
        "cats-eye: cannot read its data: this database was made by a newer cats-eye"
    )
    assert shown.address == "http://127.0.0.1:2287"
    assert units(shown.tip) <= tray.TIP_LIMIT
    set_version(home, db.SCHEMA_VERSION)
    back = tray.read(home, NOW, LA)
    assert back.look in {"good", "busy", "bad"}
    assert back.address == "http://127.0.0.1:2291"


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (sqlite3.OperationalError("database is\nlocked"), "database is locked"),
        (PermissionError(13, "Permission denied"), "[Errno 13] Permission denied"),
        (RuntimeError("password=hunter2"), "RuntimeError"),
        (OSError(), "OSError"),
    ],
)
def test_the_grey_reason_is_one_line_and_holds_no_other_errors_text(
    home, monkeypatch, error, reason
):
    def fail(folder):
        raise error

    monkeypatch.setattr(db, "connect_to_read", fail)
    shown = tray.read(home, NOW, LA)
    assert shown == tray.Shown(
        "none", f"cats-eye: cannot read its data: {reason}", "http://127.0.0.1:2287"
    )


def test_a_long_grey_line_is_cut_too(home, monkeypatch):
    def fail(folder):
        raise OSError("\U0001f408" * 200)

    monkeypatch.setattr(db, "connect_to_read", fail)
    said = tray.read(home, NOW, LA).tip
    assert tray.TIP_LIMIT - 1 <= units(said) <= tray.TIP_LIMIT
    assert said.endswith("\U0001f408…")


def test_read_is_grey_when_closing_the_database_fails(home, monkeypatch):
    db.connect(home).close()
    real = db.connect_to_read
    opened = []

    class FailsToClose:
        def __init__(self, conn):
            self.conn = conn

        def __getattr__(self, name):
            return getattr(self.conn, name)

        def close(self):
            self.conn.close()
            raise sqlite3.OperationalError("disk I/O error")

    def connect(folder):
        opened.append(FailsToClose(real(folder)))
        return opened[-1]

    monkeypatch.setattr(db, "connect_to_read", connect)
    shown = tray.read(home, NOW, LA)
    assert len(opened) == 1
    assert shown.tip == "cats-eye: cannot read its data: disk I/O error"


def test_read_takes_everything_at_one_moment(home, monkeypatch):
    with_settings(home, saved_port=2291, beat_at=NOW)
    real = day.glance

    def port_changes_after_the_glance(conn, now, tz):
        seen = real(conn, now, tz)
        with closing(db.connect(home)) as other:
            store.set_setting(other, dashboard.PORT_SETTING, "2299")
        return seen

    monkeypatch.setattr(day, "glance", port_changes_after_the_glance)
    assert tray.read(home, NOW, LA).address == "http://127.0.0.1:2291"


def test_read_writes_nothing(home, tmp_path):
    shown = tray.read(home, NOW, LA)
    assert shown.look == "none"
    assert shown.tip.startswith("cats-eye: cannot read its data: there is no database")
    assert list(home.iterdir()) == []

    absent = tmp_path / "absent"
    assert tray.read(absent, NOW, LA).look == "none"
    assert not absent.exists()

    db.connect(home).close()
    set_version(home, db.SCHEMA_VERSION - 1)
    shown = tray.read(home, NOW, LA)
    assert shown.look == "none"
    assert shown.tip.startswith("cats-eye: cannot read its data: the database is from an older")
    with closing(sqlite3.connect(paths.db_file(home))) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION - 1


def test_a_slow_read_waits_longer():
    assert tray.wait_after(0.01) == 5.0
    assert tray.wait_after(7.0) == 70.0


def test_a_read_that_the_pc_slept_through_does_not_hold_up_the_next_one():
    """The hours asleep count as reading time."""
    assert tray.wait_after(8 * 3600) == tray.READ_AT_MOST_S == 120.0


@pytest.mark.parametrize(
    ("attached", "in_venv", "own"),
    [
        ([10], False, True),  # alone
        ([10], True, True),
        ([10, 9], True, True),  # with its virtual environment's launcher
        ([10, 9], False, False),  # outside one, the parent is a shell
        ([10, 9, 8], True, False),  # a launcher and a shell
        ([], True, False),
        ([], False, False),
    ],
)
def test_a_console_shared_with_a_terminal_is_not_its_own(attached, in_venv, own):
    assert tray.console_is_its_own(attached, 10, 9, in_venv=in_venv) is own


def test_the_command_that_shows_the_icon_of_a_data_folder():
    python = PureWindowsPath(r"C:\Program Files\Py\python.exe")
    assert tray.command(python, PureWindowsPath("D:/")) == [
        r"C:\Program Files\Py\python.exe",
        "-m",
        "cats_eye",
        "--home",
        "D:\\",
        "tray",
    ]


def test_the_run_value_quotes_a_folder_with_spaces_and_a_drive_root():
    python = PureWindowsPath(r"C:\Program Files\Py\pythonw.exe")
    assert tray.run_value(python, PureWindowsPath(r"D:\cats eye")) == (
        r'"C:\Program Files\Py\pythonw.exe" -m cats_eye --home "D:\cats eye" tray'
    )
    assert tray.run_value(python, PureWindowsPath("D:/")).endswith("--home D:\\ tray")


def test_a_run_value_s_length_is_as_windows_counts_it():
    assert tray.RUN_LIMIT == 260
    assert tray.run_length("x" * 260) == 260
    assert tray.run_length("x" * 258 + "\U0001f408") == 260  # an emoji is two


@pytest.mark.parametrize("executable", ["python.exe", "pythonw.exe", "PythonW.exe"])
@pytest.mark.parametrize("status", ["Valid", "NotSigned", "HashMismatch", None])
def test_the_icon_s_python_is_the_windowless_one_only_when_that_is_signed(executable, status):
    asked = []

    def signed(file):
        asked.append(file)
        return status

    folder = PureWindowsPath(r"C:\Py")
    chosen = tray.python_to_use(folder / executable, signed)
    assert asked == [folder / "pythonw.exe"]
    assert chosen == folder / ("pythonw.exe" if status == "Valid" else "python.exe")


def test_a_run_value_names_a_python_only_when_it_is_one_for_here():
    here, home = PureWindowsPath(r"C:\Py\python.exe"), PureWindowsPath(r"D:\cats eye")
    windowless = PureWindowsPath(r"C:\Py\pythonw.exe")
    for executable in (here, windowless):  # whichever of the two asks
        for python in (here, windowless):
            value = tray.run_value(python, home)
            assert tray.python_named(value, executable, home) == python
            assert tray.python_named(value.upper(), executable, home) == python
    other = PureWindowsPath(r"C:\Other\python.exe")
    assert tray.python_named(tray.run_value(other, home), here, home) is None
    assert tray.python_named(tray.run_value(here, PureWindowsPath("D:/")), here, home) is None
    assert tray.python_named(tray.run_value(here, home) + " on", here, home) is None
    assert tray.python_named(None, here, home) is None


def test_a_started_icon_s_output_goes_to_its_file(home):
    tray.start([sys.executable, "-c", "print('made up')"], home)
    out = paths.logs_dir(home) / "tray.out"
    wait_until(lambda: out.read_text().strip() == "made up")
    assert not (paths.logs_dir(home) / "tray.log").exists()


def test_what_is_started_is_started_in_the_data_folder(home):
    # Else it would hold the folder it was started from for as long as it runs: in a virtual
    # environment on Windows its launcher does, whatever the icon does itself.
    tray.start([sys.executable, "-c", "import os; print(os.getcwd())"], home)
    out = paths.logs_dir(home) / "tray.out"
    wait_until(lambda: out.read_text().endswith("\n"))
    assert Path(out.read_text().strip()).samefile(home)


def test_an_icon_that_could_not_leave_the_group_is_logged(home, monkeypatch):
    started = []

    def spawn(args, log, *, cwd):
        started.append((args, log, cwd))
        return proc.Spawned(4242, left_parent_group=False)

    monkeypatch.setattr(proc, "spawn_detached", spawn)
    tray.start(["made", "up"], home)
    assert started == [(["made", "up"], paths.logs_dir(home) / "tray.out", home)]
    log = (paths.logs_dir(home) / "tray.log").read_text(encoding="utf-8")
    assert "WARNING the icon started (process 4242) could not leave the group" in log


def test_the_windows_parts_are_those_of_the_data_folder(home, monkeypatch):
    key = object()
    asked = []
    monkeypatch.setattr(tray_win, "WindowsRunKey", lambda: key, raising=False)
    for name in ("showing", "close"):
        monkeypatch.setattr(
            tray_win,
            name,
            lambda folder, name=name: not asked.append((name, folder)),
            raising=False,
        )
    monkeypatch.setattr(tray, "start", lambda args, folder: asked.append((args, folder)))
    monkeypatch.setattr(doctor, "default_run", lambda args: (0, b"NotSigned\r\n"))
    parts = tray.windows_parts(home)
    assert parts.key is key
    assert asked == []
    assert parts.showing() and parts.close()
    parts.start(["made", "up"])
    assert asked == [("showing", home), ("close", home), (["made", "up"], home)]
    assert parts.signed(PureWindowsPath(r"C:\Py\pythonw.exe")) == "NotSigned"


def test_the_windowless_python_is_beside_the_one_given():
    assert tray.windowless_python(PureWindowsPath(r"C:\Py\python.exe")) == PureWindowsPath(
        r"C:\Py\pythonw.exe"
    )


def test_the_lock_and_title_follow_the_data_folder_whatever_its_case():
    one, same = PureWindowsPath(r"D:\Cats Eye"), PureWindowsPath(r"d:\cats eye")
    other = PureWindowsPath(r"D:\other")
    assert tray.lock_name(one) == tray.lock_name(same)
    assert tray.lock_name(one) != tray.lock_name(other)
    assert tray.lock_name(one).startswith("Local\\cats-eye-tray-")
    assert len(tray.lock_name(one).removeprefix("Local\\cats-eye-tray-")) == 16
    assert tray.window_title(one) == tray.window_title(same)
    assert tray.window_title(one) != tray.window_title(other)
    assert tray.lock_name(PurePosixPath("/srv/Cats")) == tray.lock_name(PurePosixPath("/srv/cats"))


@pytest.mark.parametrize("name", [tray.lock_name, tray.window_title])
def test_two_spellings_of_a_data_folder_have_one_lock_and_title(name):
    plain = PureWindowsPath(r"C:\Data\cats-eye")
    for spelling in (r"C:\Data\work\..\cats-eye", "c:/data/cats-eye/", r"C:\Data\\cats-eye"):
        assert name(PureWindowsPath(spelling)) == name(plain)
    assert name(PureWindowsPath(r"C:\Data\work\cats-eye")) != name(plain)


def test_the_tray_imports_no_flask_and_no_windows_part():
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, cats_eye.tray; "
            "sys.exit(int(bool({'flask', 'waitress', 'cats_eye.dashboard.app', 'cats_eye.cli', "
            "'cats_eye.doctor', 'cats_eye.tray_win'} & set(sys.modules))))",
        ]
    )
    assert done.returncode == 0
