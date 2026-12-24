import re
import smtplib
import subprocess
import sys
from datetime import timedelta
from pathlib import Path, PureWindowsPath
from zoneinfo import ZoneInfo

import keyring
import pytest

from cats_eye import (
    alerts,
    cli,
    dashboard,
    db,
    doctor,
    keeper,
    mail,
    scheduler,
    secrets,
    store,
    stored_secrets,
    tray,
)
from cats_eye.clock import FakeClock, to_text, utc
from cats_eye.model import Check, SqlExport
from tests.builders import World, after, job, local
from tests.cli_helpers import saved
from tests.conftest import FakeKeyring, RaisingKeyring
from tests.helpers import FakeRunKey, FakeSMTP
from tests.test_mail import GMAIL

NOW = utc(2026, 12, 8, 16)
WINDOWS_RUN_KEY = doctor.windows_run_key  # the real one, which a fixture replaces in every test


def task_xml(
    *,
    start: str = "2026-12-08T00:00:00",
    logon: str = "Password",
    limit: str = "PT0S",
    enabled: str = "true",
    command: str = r"C:\cats\.venv\Scripts\python.exe",
    arguments: str = r'-m cats_eye --home "C:\data\cats-eye" keeper',
) -> str:
    return f"""<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers>
    <BootTrigger><Enabled>true</Enabled></BootTrigger>
    <TimeTrigger>
      <Repetition><Interval>PT5M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
      <StartBoundary>{start}</StartBoundary><Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Principals><Principal id="Author"><UserId>S-1-5-21-1-2-3-1001</UserId>
    <LogonType>{logon}</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <Enabled>{enabled}</Enabled><ExecutionTimeLimit>{limit}</ExecutionTimeLimit></Settings>
  <Actions Context="Author"><Exec><Command>{command}</Command>
    <Arguments>{arguments}</Arguments></Exec></Actions>
</Task>"""


GOOD = task_xml()
ARGS = (r"C:\cats\.venv\Scripts\python.exe", Path(r"C:\data\cats-eye"))


def levels(results: list[doctor.Result]) -> list[str]:
    return [r.level for r in results]


def test_a_good_task_passes() -> None:
    assert set(levels(doctor.check_task(GOOD, *ARGS))) == {"ok"}


@pytest.mark.parametrize(
    "change, level, words",
    [
        (dict(start="2026-12-08T08:00:00Z"), "fail", "pinned to UTC"),
        (dict(start="2026-12-08T00:00:00-08:00"), "fail", "pinned to UTC"),
        (dict(start="2026-12-08T00:00:00+11:00"), "fail", "pinned to UTC"),
        (dict(logon="InteractiveToken"), "fail", "only runs while someone is logged on"),
        (dict(limit="PT72H"), "fail", "would be stopped after 72h"),
        (dict(enabled="false"), "fail", "is switched off"),
        (dict(command=r"C:\other\python.exe"), "warn", "starts a different Python"),
        (dict(arguments="-m cats_eye keeper"), "warn", "do not name the data folder"),
    ],
)
def test_what_is_wrong_with_the_task(change: dict[str, str], level: str, words: str) -> None:
    results = doctor.check_task(task_xml(**change), *ARGS)
    assert any(r.level == level and words in r.text for r in results)


def test_a_task_for_a_folder_that_starts_with_this_one_is_not_this_folder() -> None:
    xml = task_xml(arguments=r'-m cats_eye --home "C:\cats-eye-test" keeper')
    results = doctor.check_task(xml, r"C:\cats\.venv\Scripts\python.exe", Path(r"C:\cats-eye"))
    assert any(r.level == "warn" and "C:\\cats-eye" in r.text for r in results)


@pytest.mark.parametrize(
    "arguments",
    [
        r'-m cats_eye --home "C:\My Data\cats-eye" keeper',
        r"-m cats_eye --home C:\My-Data\cats-eye keeper",
        r'-m cats_eye --home "c:/my-data/CATS-EYE\\" keeper',
        r'-m cats_eye --home="C:\My-Data\cats-eye" keeper',
    ],
)
def test_the_task_folder_is_read_the_way_windows_splits_a_command_line(arguments: str) -> None:
    home = Path(r"C:\My Data\cats-eye" if "My Data" in arguments else r"C:\My-Data\cats-eye")
    results = doctor.check_task(task_xml(arguments=arguments), ARGS[0], home)
    assert set(levels(results)) == {"ok"}


def test_a_drive_root_correctly_quoted_is_matched() -> None:
    results = doctor.check_task(task_xml(arguments=r'--home "E:\\" keeper'), ARGS[0], Path("E:\\"))
    assert set(levels(results)) == {"ok"}


def test_a_drive_root_in_the_old_quoting_cannot_be_read() -> None:
    results = doctor.check_task(task_xml(arguments=r'--home "E:\" keeper'), ARGS[0], Path("E:\\"))
    assert any(r.level == "warn" and "cannot be read" in r.text for r in results)


@pytest.mark.parametrize(
    "line, expected",
    [
        (r'a "b c" d', ["a", "b c", "d"]),
        (r'"C:\x y\\" z', ["C:\\x y\\", "z"]),
        (r'"C:\x y\" z', ['C:\\x y" z']),
        (r"C:\x\y  z", [r"C:\x\y", "z"]),
        (r'a""b', ["ab"]),
    ],
)
def test_the_splitter_follows_the_windows_rules(line: str, expected: list[str]) -> None:
    assert doctor.split_windows_command_line(line) == expected


def test_the_command_is_compared_without_regard_to_letter_case() -> None:
    results = doctor.check_task(task_xml(command=r"c:\CATS\.venv\scripts\PYTHON.exe"), *ARGS)
    assert set(levels(results)) == {"ok"}


def test_a_task_that_cannot_be_read_is_a_failure() -> None:
    (only,) = doctor.check_task("not xml at all", *ARGS)
    assert only.level == "fail"


def test_no_task_at_all() -> None:
    (only,) = doctor.check_task(None, *ARGS)
    assert only.level == "fail" and "python -m cats_eye setup" in only.text


def test_the_first_run_on_a_fresh_folder(home: Path, fake_keyring) -> None:  # type: ignore[no-untyped-def]
    results = doctor.checks(home, FakeClock(utc(2026, 12, 8, 16)))
    level = {r.text.split(":")[0]: r.level for r in results}
    assert [level[name] for name in ("Python", "Data folder", "Database", "Time zone")] == [
        "ok"
    ] * 4
    assert level["Scheduler"] == "fail"  # nothing has started it yet
    assert fake_keyring.stored[("cats-eye", "probe")]  # it left a probe for the scheduler to read


def saw_probe(conn, state: str, at) -> None:  # type: ignore[no-untyped-def]
    """What the scheduler records after reading the probe that is saved now."""
    store.set_setting(conn, "selfcheck.password_store", state)
    store.set_setting(
        conn, "selfcheck.password_store_probe", store.get_setting(conn, "probe.sha256")
    )
    store.set_setting(conn, "selfcheck.password_store_at", to_text(at))


def test_it_reports_what_the_scheduler_recorded(home: Path, fake_keyring) -> None:  # type: ignore[no-untyped-def]
    doctor.checks(home, FakeClock(NOW))  # leaves a probe
    conn = db.connect(home)
    store.beat(conn, "scheduler", 7, utc(2026, 12, 8, 16), started_at=utc(2026, 12, 8, 16))
    saw_probe(conn, "ok", utc(2026, 12, 8, 15, 20))
    store.beat(conn, "keeper", 8, utc(2026, 12, 8, 15, 58), started_at=utc(2026, 12, 8, 15, 58))
    store.set_setting(conn, "keeper.mode", "stays")
    results = doctor.checks(
        home, FakeClock(utc(2026, 12, 8, 16)), tz=ZoneInfo("America/Los_Angeles")
    )
    text = "\n".join(r.text for r in results)
    assert "Scheduler: running since Tue Dec 8, 8:00 AM" in text
    assert "read by the scheduler: ok, checked 40m ago" in text
    assert "Keep-alive: checked in 2m ago, and it stays running" in text


def test_a_scheduler_not_seen_for_a_while_is_not_running(home: Path, fake_keyring) -> None:  # type: ignore[no-untyped-def]
    conn = db.connect(home)
    store.beat(conn, "scheduler", 7, utc(2026, 12, 8, 15, 50), started_at=utc(2026, 12, 8, 15, 50))
    results = doctor.checks(home, FakeClock(NOW), tz=ZoneInfo("America/Los_Angeles"))
    (scheduler,) = [r for r in results if r.text.startswith("Scheduler:")]
    assert scheduler.level == "fail"
    assert "not running" in scheduler.text and "7:50 AM" in scheduler.text


def scheduler_line(home: Path) -> doctor.Result:
    results = doctor.checks(home, FakeClock(NOW), tz=ZoneInfo("America/Los_Angeles"))
    (line,) = [r for r in results if r.text.startswith("Scheduler:")]
    return line


def test_a_data_folder_where_no_scheduler_ever_ran(home: Path, fake_keyring: FakeKeyring) -> None:
    assert scheduler_line(home) == doctor.Result(
        "fail", "Scheduler: not running, and it has never run"
    )


def test_a_scheduler_stopped_on_purpose_says_when(home: Path, fake_keyring: FakeKeyring) -> None:
    conn = db.connect(home)  # what a scheduler leaves when it stops for `restart`: no heartbeat
    store.set_setting(conn, scheduler.STOPPED_AT, "2026-12-08T15:58:00Z")
    conn.close()
    assert scheduler_line(home) == doctor.Result(
        "fail", "Scheduler: not running; it was stopped on purpose at Tue Dec 8, 7:58 AM"
    )


def dashboard_line(home: Path) -> doctor.Result:
    results = doctor.checks(home, FakeClock(NOW), tz=ZoneInfo("America/Los_Angeles"))
    (line,) = [r for r in results if r.text.startswith("Dashboard:")]
    return line


def test_the_dashboard_check(home: Path, fake_keyring: FakeKeyring) -> None:
    assert dashboard_line(home) == doctor.Result(
        "fail", "Dashboard: not running, and it has never run"
    )
    conn = db.connect(home)
    # What an orderly end leaves (asked, a signal, its server stopping): no heartbeat, and when.
    store.set_setting(conn, dashboard.ENDED_AT, "2026-12-08T15:25:00Z")
    assert dashboard_line(home) == doctor.Result(
        "fail", "Dashboard: not running; it ended at Tue Dec 8, 7:25 AM"
    )
    store.set_setting(conn, dashboard.ENDED_AT, None)  # as a start that opens the port does
    store.set_setting(conn, dashboard.PORT_SETTING, "8080")
    store.beat(
        conn, "dashboard", 9, utc(2026, 12, 8, 15, 30), started_at=utc(2026, 12, 8, 15, 30)
    )  # it started at 7:30 AM
    store.beat(
        conn, "dashboard", 9, utc(2026, 12, 8, 15, 59, 58), started_at=utc(2026, 12, 8, 15, 30)
    )
    assert dashboard_line(home) == doctor.Result(
        "ok", "Dashboard: running since Tue Dec 8, 7:30 AM, at http://127.0.0.1:8080"
    )
    store.beat(
        conn, "dashboard", 9, utc(2026, 12, 8, 15, 50), started_at=utc(2026, 12, 8, 15, 30)
    )  # then it died
    conn.close()
    assert dashboard_line(home) == doctor.Result(
        "fail", "Dashboard: not running; it was last seen Tue Dec 8, 7:50 AM"
    )


def test_the_dashboard_check_names_the_port_it_serves_on(
    home: Path, fake_keyring: FakeKeyring
) -> None:
    conn = db.connect(home)  # `port 8080` was run, and the dashboard has not restarted since
    store.set_setting(conn, dashboard.PORT_SETTING, "8080")
    store.set_setting(conn, dashboard.SERVING_PORT, "2287")
    store.beat(
        conn, "dashboard", 9, utc(2026, 12, 8, 15, 59, 58), started_at=utc(2026, 12, 8, 15, 59, 58)
    )
    conn.close()
    assert dashboard_line(home) == doctor.Result(
        "ok", "Dashboard: running since Tue Dec 8, 7:59 AM, at http://127.0.0.1:2287"
    )


def test_the_dashboard_is_checked_right_after_the_scheduler(
    home: Path, fake_keyring: FakeKeyring
) -> None:
    labels = [r.text.split(":")[0] for r in doctor.checks(home, FakeClock(NOW))]
    assert labels[labels.index("Scheduler") + 1] == "Dashboard"


def test_recorded_problems_include_the_dashboard(home: Path, fake_keyring: FakeKeyring) -> None:
    conn = db.connect(home)
    store.set_setting(conn, dashboard.PROBLEM, "port 2287 could not be opened (OSError)")
    store.set_setting(conn, keeper.DASHBOARD_PROBLEM, keeper.DASHBOARD_DID_NOT_START)
    conn.close()
    texts = [(r.level, r.text) for r in doctor.checks(home, FakeClock(NOW))]
    assert ("fail", "The dashboard reported: port 2287 could not be opened (OSError)") in texts
    assert ("fail", "The keep-alive reported: the dashboard did not start") in texts


def test_a_heartbeat_an_hour_ahead_is_not_a_running_scheduler(home: Path, fake_keyring) -> None:  # type: ignore[no-untyped-def]
    conn = db.connect(home)  # it beat while the clock ran an hour fast; the clock was set right
    store.beat(conn, "scheduler", 7, utc(2026, 12, 8, 17), started_at=utc(2026, 12, 8, 17))
    results = doctor.checks(home, FakeClock(NOW), tz=ZoneInfo("America/Los_Angeles"))
    (scheduler,) = [r for r in results if r.text.startswith("Scheduler:")]
    assert scheduler.level == "fail" and "not running" in scheduler.text


def test_a_heartbeat_a_few_seconds_ahead_is_a_running_scheduler(home: Path, fake_keyring) -> None:  # type: ignore[no-untyped-def]
    conn = db.connect(home)
    store.beat(
        conn, "scheduler", 7, utc(2026, 12, 8, 16, 0, 5), started_at=utc(2026, 12, 8, 16, 0, 5)
    )
    results = doctor.checks(home, FakeClock(NOW), tz=ZoneInfo("America/Los_Angeles"))
    (scheduler,) = [r for r in results if r.text.startswith("Scheduler:")]
    assert scheduler.level == "ok" and "running since" in scheduler.text


def test_a_keeper_silent_for_20_minutes_fails(home: Path, fake_keyring) -> None:  # type: ignore[no-untyped-def]
    conn = db.connect(home)
    store.beat(conn, "keeper", 8, utc(2026, 12, 8, 15, 40), started_at=utc(2026, 12, 8, 15, 40))
    store.set_setting(conn, "keeper.mode", "exits")
    results = doctor.checks(home, FakeClock(NOW))
    (keeper,) = [r for r in results if r.text.startswith("Keep-alive:")]
    assert keeper.level == "fail"
    assert "checked in 20m ago, and it exits after each check" in keeper.text


def test_a_keeper_beat_dated_ahead_fails_and_says_so(home: Path, fake_keyring) -> None:  # type: ignore[no-untyped-def]
    conn = db.connect(home)
    store.beat(
        conn, "keeper", 8, utc(2026, 12, 8, 19, 0), started_at=utc(2026, 12, 8, 19, 0)
    )  # 3 hours ahead of NOW
    results = doctor.checks(home, FakeClock(NOW))
    (keeper,) = [r for r in results if r.text.startswith("Keep-alive:")]
    assert keeper.level == "fail"
    assert "in the future" in keeper.text


def test_a_keeper_that_never_checked_in(home: Path, fake_keyring) -> None:  # type: ignore[no-untyped-def]
    def keeper_level(platform: str) -> str:
        results = doctor.checks(home, FakeClock(NOW), platform=platform, run=_windows_run())
        (keeper,) = [r for r in results if r.text.startswith("Keep-alive:")]
        assert "never checked in" in keeper.text
        return keeper.level

    assert keeper_level("darwin") == "warn"
    assert keeper_level("win32") == "fail"


def test_a_problem_the_keeper_found_is_shown(home: Path, fake_keyring) -> None:  # type: ignore[no-untyped-def]
    conn = db.connect(home)
    store.beat(conn, "keeper", 8, utc(2026, 12, 8, 15, 59), started_at=utc(2026, 12, 8, 15, 59))
    store.set_setting(conn, "keeper.problem", "the scheduler did not start")
    results = doctor.checks(home, FakeClock(NOW))
    assert any(r.level == "fail" and "the scheduler did not start" in r.text for r in results)


def test_a_password_store_that_cannot_be_used_is_a_plain_failure(
    home: Path, failing_keyring
) -> None:  # type: ignore[no-untyped-def]
    results = doctor.checks(home, FakeClock(NOW))
    (store_result,) = [r for r in results if r.text.startswith("Password store:")]
    assert store_result.level == "fail"
    assert "Traceback" not in store_result.text and "KeyringError" in store_result.text


def test_a_scheduler_that_could_not_read_the_password_store_is_not_reported_as_ok(
    home: Path, raising_keyring: RaisingKeyring
) -> None:
    usable = FakeKeyring()
    keyring.set_keyring(usable)
    doctor.checks(home, FakeClock(NOW))  # leaves a probe, while the store can be used
    keyring.set_keyring(raising_keyring)
    conn = db.connect(home)
    store.set_setting(conn, "selfcheck.password_store", "ok")  # from an earlier start by hand
    conn.close()
    sched = scheduler.Scheduler(home, FakeClock(NOW), tz=ZoneInfo("America/Los_Angeles"))
    sched.tick()  # under Task Scheduler, where the store refuses it
    sched.close()
    keyring.set_keyring(usable)  # the owner runs doctor, where it can be read
    results = doctor.checks(home, FakeClock(NOW))
    (store_result,) = [r for r in results if r.text.startswith("Password store:")]
    assert store_result.level == "fail"
    assert store_result.text.endswith("read by the scheduler: unavailable, checked 0s ago")


def test_the_password_store_names_its_backend_and_waits_for_the_scheduler(  # type: ignore[no-untyped-def]
    home: Path, fake_keyring
) -> None:
    results = doctor.checks(home, FakeClock(NOW))
    (store_result,) = [r for r in results if r.text.startswith("Password store:")]
    assert "FakeKeyring" in store_result.text
    assert "read by the scheduler: not checked yet" in store_result.text
    assert store_result.level == "warn"
    assert secrets.get("probe") is not None


def test_a_data_folder_inside_onedrive_is_a_warning(
    home: Path,
    fake_keyring,
    tmp_path: Path,  # type: ignore[no-untyped-def]
) -> None:
    results = doctor.checks(home, FakeClock(NOW), env={"OneDrive": str(tmp_path)})
    (folder,) = [r for r in results if r.text.startswith("Data folder:") and r.level == "warn"]
    assert "OneDrive" in folder.text


def test_a_data_folder_that_cannot_be_written_fails_without_stopping_the_rest(  # type: ignore[no-untyped-def]
    tmp_path: Path, fake_keyring
) -> None:
    missing = tmp_path / "gone"
    results = doctor.checks(missing, FakeClock(NOW))
    level = {r.text.split(":")[0]: r.level for r in results}
    assert level["Data folder"] == "fail" and level["Python"] == "ok"


# The two Windows-only checks, with a stand-in for the programs they run.


def _windows_run(  # type: ignore[no-untyped-def]
    signature: str = "Valid",
    task: str | None = GOOD,
    *,
    code: int = 0,
    error: Exception | None = None,
):
    """`code` is what Windows PowerShell ends with; `error` is raised in place of starting it."""
    calls: list[list[str]] = []

    def run(args):  # type: ignore[no-untyped-def]
        calls.append(list(args))
        if Path(args[0]).name == "powershell.exe":
            if error is not None:
                raise error
            return code, signature.encode()
        if task is None:
            return 1, b"ERROR: The system cannot find the file specified."
        return 0, ('<?xml version="1.0" encoding="UTF-16"?>\r\n' + task).encode()

    run.calls = calls  # type: ignore[attr-defined]
    return run


def test_on_other_systems_the_signature_is_skipped_and_the_task_is_a_warning(  # type: ignore[no-untyped-def]
    home: Path, fake_keyring
) -> None:
    run = _windows_run()
    results = doctor.checks(home, FakeClock(NOW), platform="darwin", run=run)
    assert run.calls == []  # type: ignore[attr-defined]
    assert not any(r.text.startswith("Python signature") for r in results)
    assert [r for r in results if r.text.startswith("Keep-alive task")] == [
        doctor.Result("warn", "Keep-alive task: the keep-alive is set up on Windows only for now")
    ]


def test_a_signed_python_and_a_good_task_on_windows(  # type: ignore[no-untyped-def]
    home: Path, fake_keyring, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SystemRoot", r"D:\Win")
    run = _windows_run()
    results = doctor.checks(home, FakeClock(NOW), platform="win32", run=run)
    assert any(r.level == "ok" and r.text.startswith("Python signature") for r in results)
    task_levels = [r.level for r in results if r.text.startswith("Keep-alive task")]
    assert task_levels and "fail" not in task_levels
    # By full path: by a bare name Windows would look in the current folder first.
    system32 = Path(r"D:\Win", "System32")
    powershell = str(system32 / "WindowsPowerShell" / "v1.0" / "powershell.exe")
    assert run.calls[0][0] == powershell and sys.executable in run.calls[0][-1]  # type: ignore[attr-defined]
    assert run.calls[1] == [  # type: ignore[attr-defined]
        str(system32 / "schtasks.exe"),
        "/Query",
        "/TN",
        "cats-eye keep-alive",
        "/XML",
    ]


def test_an_unsigned_python_fails(home: Path, fake_keyring) -> None:  # type: ignore[no-untyped-def]
    run = _windows_run(signature="NotSigned")
    results = doctor.checks(home, FakeClock(NOW), platform="win32", run=run)
    (sig,) = [r for r in results if r.text.startswith("Python signature")]
    assert sig.level == "fail" and "use the python.exe inside the virtual environment" in sig.text


def test_a_signature_check_that_gave_no_answer_is_not_called_unsigned(  # type: ignore[no-untyped-def]
    home: Path, fake_keyring
) -> None:
    # Windows PowerShell could not load the command: an error and no status.
    run = _windows_run(signature="", code=1)
    results = doctor.checks(home, FakeClock(NOW), platform="win32", run=run)
    (sig,) = [r for r in results if r.text.startswith("Python signature")]
    assert sig.level == "warn" and "could not be checked" in sig.text
    assert "not signed" not in sig.text and "exit code 1" in sig.text


def test_a_status_that_was_printed_counts_even_when_powershell_ends_with_an_error(  # type: ignore[no-untyped-def]
    home: Path, fake_keyring
) -> None:
    run = _windows_run(signature="NotSigned\r\n", code=1)
    results = doctor.checks(home, FakeClock(NOW), platform="win32", run=run)
    (sig,) = [r for r in results if r.text.startswith("Python signature")]
    assert sig.level == "fail" and "not signed (status: NotSigned)" in sig.text


@pytest.mark.parametrize(
    "error",
    [OSError("this program is blocked"), subprocess.TimeoutExpired("powershell.exe", 30)],
    ids=["blocked", "too slow"],
)
def test_a_powershell_that_did_not_run_is_not_called_an_unsigned_python(  # type: ignore[no-untyped-def]
    home: Path, fake_keyring, error: Exception
) -> None:
    run = _windows_run(error=error)
    results = doctor.checks(home, FakeClock(NOW), platform="win32", run=run)
    (sig,) = [r for r in results if r.text.startswith("Python signature")]
    assert sig.level == "warn" and "could not be checked" in sig.text
    assert type(error).__name__ in sig.text and "not signed" not in sig.text


@pytest.mark.parametrize(
    ("printed", "code", "status"),
    [
        ("Valid\r\n", 0, "Valid"),
        ("NotSigned\r\n", 0, "NotSigned"),
        ("NotSigned\r\n", 1, "NotSigned"),
        ("", 1, None),  # such as for a file that is not there
        ("Valid\r\n", 1, None),
    ],
)
def test_the_signature_status_of_a_file_is_the_word_windows_gives(
    printed: str, code: int, status: str | None
) -> None:
    run = _windows_run(signature=printed, code=code)
    file = PureWindowsPath(r"C:\the owner's\pythonw.exe")
    assert doctor.signature_status(run, file) == status
    ((*_, command),) = run.calls  # type: ignore[attr-defined]
    assert r"-LiteralPath 'C:\the owner''s\pythonw.exe'" in command


@pytest.mark.parametrize("quote", ["\u2018", "\u2019", "\u201a", "\u201b"])
def test_a_curly_quote_in_a_path_is_doubled_for_powershell(quote: str) -> None:
    # Windows PowerShell takes each of these as a single quote too, so one alone ends the text.
    run = _windows_run()
    doctor.signature_status(run, PureWindowsPath(rf"C:\O{quote}Brien\pythonw.exe"))
    ((*_, command),) = run.calls  # type: ignore[attr-defined]
    assert rf"-LiteralPath 'C:\O{quote}{quote}Brien\pythonw.exe'" in command


@pytest.mark.parametrize(
    "error", [OSError("this program is blocked"), subprocess.TimeoutExpired("powershell.exe", 30)]
)
def test_there_is_no_signature_status_when_powershell_did_not_run(error: Exception) -> None:
    run = _windows_run(error=error)
    assert doctor.signature_status(run, PureWindowsPath(r"C:\Py\pythonw.exe")) is None


def test_a_program_is_started_without_the_module_folders_of_powershell_7(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Started from PowerShell 7, this holds PowerShell 7's module folders, and Windows PowerShell
    # cannot load its own commands from them.
    monkeypatch.setenv("PSModulePath", r"C:\Program Files\PowerShell\7\Modules")
    monkeypatch.setenv("CATS_EYE_KEPT", "yes")
    show = (
        "import os; "
        "print(os.environ.get('CATS_EYE_KEPT'), "
        "[name for name in os.environ if name.upper() == 'PSMODULEPATH'])"
    )
    code, out = doctor.default_run([sys.executable, "-c", show])
    assert code == 0 and out.strip() == b"yes []"


def test_a_missing_task_on_windows_fails(home: Path, fake_keyring) -> None:  # type: ignore[no-untyped-def]
    run = _windows_run(task=None)
    results = doctor.checks(home, FakeClock(NOW), platform="win32", run=run)
    (task,) = [r for r in results if r.text.startswith("Keep-alive task")]
    assert task.level == "fail" and "no task named" in task.text


def test_a_program_that_cannot_run_becomes_a_failed_check(home: Path, fake_keyring) -> None:  # type: ignore[no-untyped-def]
    def broken(args):  # type: ignore[no-untyped-def]
        raise OSError("no such program")

    results = doctor.checks(home, FakeClock(NOW), platform="win32", run=broken)
    failed = {r.text.split(":")[0] for r in results if r.level == "fail"}
    # The task could not be looked at, so it fails. The signature is only unknown: a warning.
    assert "Keep-alive task" in failed and "Python signature" not in failed


# The tray icon's two lines.

NO_WINDOW_FOR_IT = "; tray on will use python.exe, whose window shows for a moment at sign-in"


@pytest.fixture
def pythons(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder with a python.exe, which this cats-eye runs under, and a pythonw.exe."""
    folder = tmp_path / "Python"
    folder.mkdir()
    for name in ("python.exe", "pythonw.exe"):
        (folder / name).touch()
    monkeypatch.setattr(sys, "executable", str(folder / "python.exe"))
    return folder


def tray_lines(home: Path, key: FakeRunKey | None = None, run=None) -> dict[str, doctor.Result]:  # type: ignore[no-untyped-def]
    results = doctor.checks(
        home,
        FakeClock(NOW),
        platform="win32",
        run=run or _windows_run(),
        run_key=key or FakeRunKey(),
    )
    return {r.text.split(":")[0]: r for r in results if r.text.startswith("Tray ")}


@pytest.mark.parametrize("running", ["python.exe", "pythonw.exe"])
def test_the_tray_python_line_is_ok_when_pythonw_is_signed(  # type: ignore[no-untyped-def]
    running: str, home: Path, fake_keyring, pythons: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "executable", str(pythons / running))
    run = _windows_run()
    line = tray_lines(home, run=run)["Tray Python"]
    assert line == doctor.Result("ok", "Tray Python: pythonw.exe is signed")
    assert str(pythons / "pythonw.exe") in run.calls[-1][-1]  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("signature", "code", "said"),
    [
        ("NotSigned", 0, "pythonw.exe is not signed (status: NotSigned)"),
        (
            "",
            1,
            "pythonw.exe could not be checked (Windows PowerShell gave no answer, exit code 1)",
        ),
    ],
)
def test_the_tray_python_line_warns_when_pythonw_is_not_signed_or_not_checked(  # type: ignore[no-untyped-def]
    signature: str, code: int, said: str, home: Path, fake_keyring, pythons: Path
) -> None:
    run = _windows_run(signature=signature, code=code)
    line = tray_lines(home, run=run)["Tray Python"]
    assert line == doctor.Result("warn", f"Tray Python: {said}{NO_WINDOW_FOR_IT}")


def test_the_tray_python_line_warns_when_pythonw_is_missing(  # type: ignore[no-untyped-def]
    home: Path, fake_keyring, pythons: Path
) -> None:
    (pythons / "pythonw.exe").unlink()
    run = _windows_run()
    line = tray_lines(home, run=run)["Tray Python"]
    assert line == doctor.Result(
        "warn", f"Tray Python: there is no pythonw.exe beside this Python{NO_WINDOW_FOR_IT}"
    )
    assert not any("pythonw.exe" in call[-1] for call in run.calls)  # type: ignore[attr-defined]


@pytest.mark.parametrize("running", ["python.exe", "pythonw.exe"])
@pytest.mark.parametrize("named", ["python.exe", "pythonw.exe"])
def test_the_sign_in_line_says_the_icon_starts_at_sign_in(  # type: ignore[no-untyped-def]
    running: str,
    named: str,
    home: Path,
    fake_keyring,
    pythons: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "executable", str(pythons / running))
    value = tray.run_value(pythons / named, home).upper()  # Windows' paths have no case
    line = tray_lines(home, FakeRunKey(value))["Tray at sign-in"]
    assert line == doctor.Result("ok", "Tray at sign-in: the icon starts at each sign-in")


def test_the_sign_in_line_says_when_the_icon_is_not_set_to_start(  # type: ignore[no-untyped-def]
    home: Path, fake_keyring, pythons: Path
) -> None:
    assert tray_lines(home)["Tray at sign-in"] == doctor.Result(
        "ok",
        "Tray at sign-in: off (optional; turn it on with: python -m cats_eye tray on)",
    )


@pytest.mark.parametrize("what", ["python", "data folder"])
def test_the_sign_in_line_warns_when_it_starts_another_python_or_data_folder(  # type: ignore[no-untyped-def]
    what: str, home: Path, fake_keyring, pythons: Path
) -> None:
    python = pythons / "pythonw.exe" if what == "data folder" else pythons / "other" / "python.exe"
    value = tray.run_value(python, home / "other" if what == "data folder" else home)
    assert tray_lines(home, FakeRunKey(value))["Tray at sign-in"] == doctor.Result(
        "warn",
        f"Tray at sign-in: it starts another Python or data folder ({value}); "
        "point it here with: python -m cats_eye tray on",
    )


@pytest.mark.parametrize("value", [None, "another program"])
def test_the_sign_in_line_warns_when_a_policy_turns_sign_in_programs_off(  # type: ignore[no-untyped-def]
    value: str | None, home: Path, fake_keyring, pythons: Path
) -> None:
    line = tray_lines(home, FakeRunKey(value, policy=True))["Tray at sign-in"]
    assert line == doctor.Result(
        "warn",
        "Tray at sign-in: a policy stops programs from starting at sign-in; "
        "start the icon with: python -m cats_eye tray",
    )


def test_the_sign_in_line_warns_when_the_start_is_switched_off_in_windows(  # type: ignore[no-untyped-def]
    home: Path, fake_keyring, pythons: Path
) -> None:
    value = tray.run_value(pythons / "pythonw.exe", home)
    assert tray_lines(home, FakeRunKey(value, off=True))["Tray at sign-in"] == doctor.Result(
        "warn",
        "Tray at sign-in: it is switched off in Windows' Startup apps; "
        "switch it on in Settings > Apps > Startup",
    )


@pytest.mark.parametrize(
    ("value", "policy", "said"),
    [
        (None, False, "off (optional"),
        ("another program", False, "it starts another Python or data folder"),
        (None, True, "a policy stops programs"),
    ],
)
def test_a_start_switched_off_in_windows_is_said_of_this_icon_s_value_only(  # type: ignore[no-untyped-def]
    value: str | None, policy: bool, said: str, home: Path, fake_keyring, pythons: Path
) -> None:
    line = tray_lines(home, FakeRunKey(value, policy=policy, off=True))["Tray at sign-in"]
    assert line.text.startswith(f"Tray at sign-in: {said}")


def test_a_policy_that_could_not_be_read_says_nothing(  # type: ignore[no-untyped-def]
    home: Path, fake_keyring, pythons: Path
) -> None:
    line = tray_lines(home, FakeRunKey(policy=None))["Tray at sign-in"]
    assert line.level == "ok" and "off (optional" in line.text


def test_a_registry_that_cannot_be_read_is_only_a_warning(  # type: ignore[no-untyped-def]
    home: Path, fake_keyring, pythons: Path
) -> None:
    key = FakeRunKey(error=PermissionError("made up"))
    lines = tray_lines(home, key)
    assert lines["Tray at sign-in"] == doctor.Result(
        "warn", "Tray at sign-in: this check could not run (PermissionError)"
    )
    assert lines["Tray Python"].level == "ok"


def test_a_tray_python_that_cannot_be_looked_for_is_only_a_warning(  # type: ignore[no-untyped-def]
    home: Path, fake_keyring, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(executable: object) -> Path:
        raise PermissionError("made up")

    monkeypatch.setattr(tray, "windowless_python", broken)
    assert tray_lines(home)["Tray Python"] == doctor.Result(
        "warn", "Tray Python: this check could not run (PermissionError)"
    )


def test_the_tray_lines_follow_the_keep_alive_task(  # type: ignore[no-untyped-def]
    home: Path, fake_keyring
) -> None:
    results = doctor.checks(
        home, FakeClock(NOW), platform="win32", run=_windows_run(), run_key=FakeRunKey()
    )
    labels = [r.text.split(":")[0] for r in results]
    last = len(labels) - 1 - labels[::-1].index("Keep-alive task")
    assert labels[last + 1 : last + 3] == ["Tray Python", "Tray at sign-in"]


def test_no_tray_lines_off_windows(home: Path, fake_keyring) -> None:  # type: ignore[no-untyped-def]
    key = FakeRunKey(error=AssertionError("the Run key was read"))
    results = doctor.checks(home, FakeClock(NOW), platform="darwin", run_key=key)
    assert not any(r.text.startswith("Tray ") for r in results)


def test_with_no_key_given_the_one_of_this_pc_is_read(  # type: ignore[no-untyped-def]
    home: Path, fake_keyring, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(doctor, "windows_run_key", lambda: FakeRunKey(policy=True))
    results = doctor.checks(home, FakeClock(NOW), platform="win32", run=_windows_run())
    assert any("a policy stops programs" in r.text for r in results)


def test_with_no_registry_there_is_no_sign_in_line(  # type: ignore[no-untyped-def]
    home: Path, fake_keyring, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(doctor, "windows_run_key", lambda: None)
    results = doctor.checks(home, FakeClock(NOW), platform="win32", run=_windows_run())
    labels = [r.text.split(":")[0] for r in results]
    assert "Tray Python" in labels and "Tray at sign-in" not in labels


def test_the_key_of_this_pc_is_the_registry_s_on_windows_only() -> None:
    key = WINDOWS_RUN_KEY()  # reads nothing until asked
    if sys.platform == "win32":
        from cats_eye import tray_win

        assert isinstance(key, tray_win.WindowsRunKey)
    else:
        assert key is None


# The command.


def test_the_command_prints_a_line_per_result_and_fails_on_a_failure(  # type: ignore[no-untyped-def]
    home: Path, fake_keyring, capsys: pytest.CaptureFixture[str]
) -> None:
    code = cli.main(["doctor"], clock=FakeClock(NOW))
    out = capsys.readouterr().out.splitlines()
    assert code == 1  # no scheduler has run
    assert any(line.startswith("ok    Python:") for line in out)
    assert any(line.startswith("FAIL  Scheduler:") for line in out)
    assert any(line.startswith("WARN  ") for line in out)


def test_a_data_folder_that_cannot_be_made_is_one_failed_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "notes.txt").write_text("a file, not a folder")
    folder = tmp_path / "notes.txt" / "cats-eye"
    code = cli.main(["--home", str(folder), "doctor"], clock=FakeClock(NOW))
    captured = capsys.readouterr()
    assert code == 1 and captured.err == ""
    # The error's class differs by system (NotADirectoryError on a Mac); never its text.
    assert re.fullmatch(
        rf"FAIL  Data folder: {re.escape(str(folder))} cannot be made \(\w+Error\); "
        r"choose another folder with --home\n",
        captured.out,
    )


def test_the_command_returns_0_when_nothing_failed(  # type: ignore[no-untyped-def]
    home: Path, fake_keyring, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        doctor,
        "checks",
        lambda *a, **k: [doctor.Result("ok", "A: fine"), doctor.Result("warn", "B: hm")],
    )
    assert cli.main(["doctor"], clock=FakeClock(NOW)) == 0
    assert capsys.readouterr().out.splitlines() == ["ok    A: fine", "WARN  B: hm"]


def test_an_unreadable_time_zone_is_a_failure_and_the_rest_still_runs(  # type: ignore[no-untyped-def]
    home: Path, fake_keyring, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> ZoneInfo:
        raise LookupError("no such zone")

    monkeypatch.setattr(doctor, "local_zone", broken)
    conn = db.connect(home)
    store.beat(conn, "scheduler", 7, utc(2026, 12, 8, 16), started_at=utc(2026, 12, 8, 16))
    results = doctor.checks(home, FakeClock(NOW))
    level = {r.text.split(":")[0]: r.level for r in results}
    assert level["Time zone"] == "fail" and level["Scheduler"] == "ok"
    (zone,) = [r for r in results if r.text.startswith("Time zone")]
    assert "could not be read" in zone.text and "cannot be trusted" in zone.text
    assert any("running since Tue Dec 8, 4:00 PM" in r.text for r in results)


def test_a_quote_in_the_python_path_is_doubled_for_powershell(  # type: ignore[no-untyped-def]
    home: Path, fake_keyring, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "executable", r"C:\Users\o'brien\.venv\Scripts\python.exe")
    run = _windows_run()
    doctor.checks(home, FakeClock(NOW), platform="win32", run=run)
    assert run.calls[0][-1] == (  # type: ignore[attr-defined]
        r"(Get-AuthenticodeSignature -LiteralPath "
        r"'C:\Users\o''brien\.venv\Scripts\python.exe').Status"
    )


def test_mail_that_is_not_set_up_is_a_failure() -> None:
    (only,) = doctor.check_mail(None, None)
    assert only.level == "fail" and "python -m cats_eye mail set" in only.text


def test_settings_without_a_stored_password_point_at_mail_set() -> None:
    (only,) = doctor.check_mail(GMAIL, None)
    assert only.level == "fail" and "python -m cats_eye mail set" in only.text


def test_mail_signs_in_without_sending_anything() -> None:
    server = FakeSMTP()
    (only,) = doctor.check_mail(GMAIL, "app-password", smtp=server.factory)
    assert only.level == "ok"
    assert server.calls == ["starttls", "login reports@example.com", "quit"]
    assert server.timeout == 15 and server.sent is None
    assert "app-password" not in only.text


def test_mail_that_cannot_sign_in_says_why() -> None:
    refusal = smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted")
    (only,) = doctor.check_mail(GMAIL, "wrong", smtp=FakeSMTP(login_error=refusal).factory)
    assert only.level == "fail"
    assert "the mail server refused the sign-in (code 535)" in only.text
    assert "Username and Password not accepted" not in only.text and "wrong" not in only.text


def test_jobs_with_something_wrong(tmp_path: Path) -> None:
    jobs = {
        "a": job("a", folder=str(tmp_path / "gone")),
        "b": job("b", folder=str(tmp_path), on=False),
        "c": job("c", folder=str(tmp_path), start=after("b")),
    }
    texts = [(r.level, r.text) for r in doctor.check_jobs(jobs)]
    assert ("fail", f"The folder of A does not exist: {tmp_path / 'gone'}") in texts
    assert ("warn", "C waits for a job that is off: B") in texts


def test_check_jobs_looks_at_a_sql_exports_folder(tmp_path: Path) -> None:
    export = SqlExport("warehouse", "select 1", str(tmp_path / "gone"), "o_{date}.csv")
    jobs = {"a": job("a", command="", folder="", sql=export)}
    results = doctor.check_jobs(jobs)
    assert [(r.level, r.text) for r in results] == [
        ("fail", f"The folder of A does not exist: {tmp_path / 'gone'}")
    ]


def test_jobs_with_nothing_wrong_say_how_many_are_loaded(tmp_path: Path) -> None:
    jobs = {"a": job("a", folder=str(tmp_path)), "b": job("b", folder=str(tmp_path))}
    assert doctor.check_jobs(jobs) == [doctor.Result("ok", "Jobs: 2 jobs are loaded")]


def test_no_jobs_loaded_points_at_jobs_load() -> None:
    (only,) = doctor.check_jobs({})
    assert only.level == "warn" and "python -m cats_eye jobs load" in only.text


def test_unsent_alerts_and_recorded_problems_are_reported(home: Path, fake_keyring) -> None:  # type: ignore[no-untyped-def]
    conn = db.connect(home)
    alerts.record(conn, "failed", 1, "a", "s", "b", local(9))
    alerts.send_pending(conn, local(9))
    store.set_setting(conn, "keeper.problem", "the scheduler did not start")
    store.set_setting(conn, "scheduler.problem", "it could not decide")
    store.set_setting(conn, "keepalive.problem", "the keep-alive has stopped checking in")
    server = FakeSMTP()
    text = "\n".join(
        f"{r.level} {r.text}"
        for r in doctor.checks(home, FakeClock(local(9, 1)), smtp=server.factory)
    )
    assert "warn 1 alert has not been sent: mail is not set up" in text
    assert "fail The keep-alive reported: the scheduler did not start" in text
    assert "fail The scheduler reported: it could not decide" in text
    assert "fail The scheduler reported: the keep-alive has stopped checking in" in text
    assert text.count("the scheduler did not start") == 1
    assert server.calls == []  # mail is not set up, so nothing connected


def test_checks_sign_in_to_mail_through_the_given_server(home: Path, fake_keyring) -> None:  # type: ignore[no-untyped-def]
    conn = db.connect(home)
    mail.save(conn, GMAIL)
    secrets.put(mail.PASSWORD_NAME, "app-password")
    server = FakeSMTP()
    results = doctor.checks(home, FakeClock(NOW), smtp=server.factory)
    assert server.calls == ["starttls", "login reports@example.com", "quit"]
    assert any(r.level == "ok" and r.text.startswith("Mail:") for r in results)


def test_settings_saved_but_no_password_is_a_failure(home: Path, fake_keyring) -> None:  # type: ignore[no-untyped-def]
    mail.save(db.connect(home), GMAIL)
    server = FakeSMTP()
    results = doctor.checks(home, FakeClock(NOW), smtp=server.factory)
    (only,) = [r for r in results if r.text.startswith("Mail:")]
    assert only.level == "fail" and "mail set" in only.text and server.calls == []


def test_an_unreadable_password_store_is_said_in_plain_words_for_mail(
    home: Path, failing_keyring
) -> None:  # type: ignore[no-untyped-def]
    mail.save(db.connect(home), GMAIL)
    results = doctor.checks(home, FakeClock(NOW), smtp=FakeSMTP().factory)
    (only,) = [r for r in results if r.text.startswith("Mail:")]
    assert only.level == "fail" and "password store cannot be read" in only.text


def secret_lines(home: Path) -> list[doctor.Result]:
    results = doctor.checks(home, FakeClock(NOW), tz=ZoneInfo("America/Los_Angeles"))
    return [r for r in results if r.text.startswith("Stored secret ")]


def test_each_stored_secret_a_job_uses_has_a_line(
    home: Path, fake_keyring: FakeKeyring, tmp_path: Path
) -> None:
    env = tmp_path / ".env"
    env.write_text("REPORT_TOKEN=abc-not-shown\n")
    named = {"A": "kept-one", "B": "fell-back", "C": "empty", "D": "ghost", "E": "from-file"}
    w = World(
        job("report", name="Report refresh", secrets=named),
        job("load", name="Load data", secrets={"D": "ghost"}),
        start=local(7),
    )
    conn = saved(home, w)
    for secret in (
        stored_secrets.Secret("kept-one", True),
        stored_secrets.Secret("fell-back", True, str(env), "REPORT_TOKEN"),
        stored_secrets.Secret("empty", True),
        stored_secrets.Secret("from-file", False, str(env), "REPORT_TOKEN"),
    ):
        store.put_stored_secret(conn, secret)
    fake_keyring.stored[("cats-eye", "secret:kept-one")] = "kept-not-shown"
    lines = secret_lines(home)
    no_copy = 'the stored secret "{}" has no kept copy here'
    assert lines == [
        doctor.Result(
            "warn", f"Stored secret empty: nothing gives a value ({no_copy.format('empty')})"
        ),
        doctor.Result(
            "warn",
            f"Stored secret fell-back: jobs get it from its file ({no_copy.format('fell-back')})",
        ),
        doctor.Result("ok", "Stored secret from-file: its file gives the value"),
        doctor.Result(
            "warn",
            "Stored secret ghost: Load data, Report refresh refer to it, but it is not set up here",
        ),
        doctor.Result("ok", "Stored secret kept-one: the kept copy can be read"),
    ]
    assert not any("not-shown" in r.text for r in lines)


def test_a_secret_one_job_names_that_is_not_set_up_reads_right(
    home: Path, fake_keyring: FakeKeyring
) -> None:
    w = World(job("report", name="Report refresh", secrets={"D": "ghost"}), start=local(7))
    saved(home, w).close()
    assert secret_lines(home) == [
        doctor.Result(
            "warn", "Stored secret ghost: Report refresh refers to it, but it is not set up here"
        )
    ]


def test_no_secret_line_when_no_job_names_one(home: Path, fake_keyring: FakeKeyring) -> None:
    assert secret_lines(home) == []


def test_each_stored_secret_a_connection_names_has_a_line(
    home: Path, fake_keyring: FakeKeyring, tmp_path: Path
) -> None:
    from cats_eye.connections import Connection

    env = tmp_path / ".env"
    env.write_text("WH_PASSWORD=pw-not-shown\n")
    conn = saved(home, World(job("a"), start=local(7)))
    store.put_stored_secret(
        conn, stored_secrets.Secret("warehouse-password", False, str(env), "WH_PASSWORD")
    )
    for name, secret in (("warehouse", "warehouse-password"), ("reporting", "ghost")):
        c = Connection(name, "sqlite", password=secret, database=str(tmp_path / f"{name}.db"))
        store.put_connection(conn, c)  # stored as is: ghost is not set up here
    conn.close()
    lines = secret_lines(home)
    assert lines == [
        doctor.Result(
            "warn",
            "Stored secret ghost: the database connection reporting refers to it, but it is not "
            "set up here",
        ),
        doctor.Result("ok", "Stored secret warehouse-password: its file gives the value"),
    ]
    assert not any("not-shown" in r.text for r in lines)


def connection_lines(home: Path) -> list[doctor.Result]:
    results = doctor.checks(home, FakeClock(NOW), tz=ZoneInfo("America/Los_Angeles"))
    return [r for r in results if r.text.startswith("Database connection ")]


def _put_connections(home: Path, w: World, *names: str, tmp_path: Path) -> None:
    import sqlite3

    from cats_eye.connections import Connection

    conn = saved(home, w)
    for name in names:
        file = tmp_path / f"{name}.db"
        if name == "warehouse":
            sqlite3.connect(file).close()
        store.put_connection(conn, Connection(name, "sqlite", database=str(file)))
    conn.close()


def test_doctor_reports_each_connection(
    home: Path, tmp_path: Path, fake_keyring: FakeKeyring
) -> None:
    _put_connections(home, World(job("a"), start=local(7)), "gone", "warehouse", tmp_path=tmp_path)
    lines = connection_lines(home)
    assert [(r.level, r.text.split(":")[0]) for r in lines] == [
        ("warn", "Database connection gone"),
        ("ok", "Database connection warehouse"),
    ]
    assert lines[1].text.startswith('Database connection warehouse: connected to "warehouse"')


def test_doctor_warns_of_a_connection_a_job_uses_but_is_not_set_up(
    home: Path, tmp_path: Path, fake_keyring: FakeKeyring
) -> None:
    export = SqlExport("warehouse", "select 1", str(tmp_path), "o_{date}.csv")
    w = World(
        job("a", name="Orders export", command="", folder="", sql=export),
        job("b", name="Load data", waits_for=Check("", connection="warehouse", query="select 1")),
        job("c", name="Report refresh", waits_for=Check("", connection="other-db", query="x")),
        start=local(7),
    )
    saved(home, w).close()
    assert connection_lines(home) == [
        doctor.Result(
            "warn",
            "Database connection other-db: Report refresh uses it, but it is not set up here",
        ),
        doctor.Result(
            "warn",
            "Database connection warehouse: Load data, Orders export use it,"
            " but it is not set up here",
        ),
    ]


def test_doctor_says_nothing_of_connections_when_there_are_none(
    home: Path, fake_keyring: FakeKeyring
) -> None:
    saved(home, World(job("a"), start=local(7))).close()
    assert connection_lines(home) == []


def test_doctor_warns_of_a_connection_whose_password_secret_gives_no_value(
    home: Path, tmp_path: Path, fake_keyring: FakeKeyring
) -> None:
    from cats_eye.connections import Connection
    from cats_eye.stored_secrets import Secret

    missing = tmp_path / "reports" / ".env"
    conn = saved(home, World(job("a"), start=local(7)))
    store.put_stored_secret(conn, Secret("warehouse-password", False, str(missing), "WH_PASSWORD"))
    c = Connection(
        "warehouse", "oracle", user="report_user", password="warehouse-password", tns="WH"
    )
    store.put_connection(conn, c)
    conn.close()
    assert connection_lines(home) == [
        doctor.Result(
            "warn",
            "Database connection warehouse: the stored secret warehouse-password gave no value: "
            f"the file {missing} is not there",
        )
    ]


def test_doctor_does_not_pass_off_an_old_probe_result_as_new(home: Path, fake_keyring) -> None:  # type: ignore[no-untyped-def]
    doctor.checks(home, FakeClock(NOW))
    conn = db.connect(home)
    saw_probe(conn, "ok", NOW - timedelta(hours=1))  # an hour ago, for the probe of that time
    conn.close()
    fake_keyring.stored.pop(("cats-eye", "probe"))  # the store lost it, so doctor writes a new one
    (line,) = [
        r for r in doctor.checks(home, FakeClock(NOW)) if r.text.startswith("Password store:")
    ]
    assert line.level == "warn"
    assert "not yet for the probe left now" in line.text
    assert "ok, was 1h ago" in line.text
    assert "read by the scheduler: ok" not in line.text


def test_a_probe_that_is_still_in_place_keeps_the_scheduler_answer_with_its_age(
    home: Path, fake_keyring
) -> None:  # type: ignore[no-untyped-def]
    doctor.checks(home, FakeClock(NOW))
    probe = fake_keyring.stored[("cats-eye", "probe")]
    conn = db.connect(home)
    saw_probe(conn, "ok", NOW - timedelta(minutes=25))
    conn.close()
    (line,) = [
        r for r in doctor.checks(home, FakeClock(NOW)) if r.text.startswith("Password store:")
    ]
    assert fake_keyring.stored[("cats-eye", "probe")] == probe  # not replaced
    assert line.level == "ok" and line.text.endswith("read by the scheduler: ok, checked 25m ago")


def test_a_new_probe_that_reads_back_as_something_else_fails(
    home: Path, fake_keyring: FakeKeyring, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_get = fake_keyring.get_password

    def changed(service: str, username: str) -> str | None:
        value = real_get(service, username)
        return None if value is None else value + "-changed"

    monkeypatch.setattr(fake_keyring, "get_password", changed)
    (line,) = [
        r for r in doctor.checks(home, FakeClock(NOW)) if r.text.startswith("Password store:")
    ]
    assert line.level == "fail"
    assert line.text.endswith("FakeKeyring did not give back what was stored")


def test_a_probe_and_its_hash_are_written_together(
    home: Path, fake_keyring: FakeKeyring, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scheduler's check that falls after the new probe is in the password store but before
    its hash is saved must not record "cannot read the probe"."""
    doctor.checks(home, FakeClock(NOW))  # an earlier probe, with its hash
    conn = db.connect(home)
    store.set_setting(conn, "probe.sha256", "1" * 64)  # forces doctor to write a new probe
    conn.close()
    recorded: list[str | None] = []
    real_set = fake_keyring.set_password

    def set_password(service: str, username: str, password: str) -> None:
        real_set(service, username, password)  # the new value is in, its hash is not yet
        sched = scheduler.Scheduler(home, FakeClock(NOW), tz=ZoneInfo("America/Los_Angeles"))
        sched.tick()  # its first tick runs the self-check
        sched.close()
        other = db.connect(home)
        recorded.append(store.get_setting(other, "selfcheck.password_store"))
        other.close()

    monkeypatch.setattr(fake_keyring, "set_password", set_password)
    doctor.checks(home, FakeClock(NOW))
    assert recorded == [None]  # undecided: nothing recorded, so no false "cannot read the probe"
    later = db.connect(home)
    sched = scheduler.Scheduler(home, FakeClock(NOW + timedelta(hours=1)), tz=ZoneInfo("UTC"))
    sched.tick()
    sched.close()
    assert store.get_setting(later, "selfcheck.password_store") == "ok"


def test_a_probe_mark_dated_ahead_does_not_hold_the_scheduler_back(
    home: Path, fake_keyring: FakeKeyring
) -> None:
    """A mark left by a doctor that died, dated ahead once the clock was set back, is as stale
    as one left 5 minutes ago: the scheduler still answers for the password store."""
    doctor.checks(home, FakeClock(NOW))  # a probe, with its hash
    conn = db.connect(home)
    store.set_setting(conn, scheduler.PROBE_REPLACING, to_text(NOW + timedelta(hours=2)))
    sched = scheduler.Scheduler(home, FakeClock(NOW), tz=ZoneInfo("UTC"))
    sched.tick()  # its first tick runs the self-check
    sched.close()
    assert store.get_setting(conn, "selfcheck.password_store") == "ok"
    conn.close()
