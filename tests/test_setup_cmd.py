import re
import shlex
import sys
from pathlib import Path

import pytest

from cats_eye import cli, doctor, setup_cmd

PYTHON = r"C:\cats\.venv\Scripts\python.exe"
HOME = Path(r"C:\Users\pat\AppData\Local\cats-eye")


def test_the_command_names_everything_itself():
    text = setup_cmd.text(PYTHON, HOME, r"OFFICE\pat")
    assert "$env:" not in text and "~" not in text
    for piece in (
        r"-Execute 'C:\cats\.venv\Scripts\python.exe'",
        r"""-Argument '-m cats_eye --home "C:\Users\pat\AppData\Local\cats-eye" keeper' """,
        r"-UserName 'OFFICE\pat'",
        "-TaskName 'cats-eye keep-alive'",
        "-ExecutionTimeLimit ([TimeSpan]::Zero)",
        "-MultipleInstances IgnoreNew",
        "$every.StartBoundary = (Get-Date '00:00').ToString('s')",
    ):
        assert piece.strip() in text


def test_the_block_keeps_the_agreed_order():
    lines = setup_cmd.text(PYTHON, HOME, r"OFFICE\pat").splitlines()
    starts = [
        "# cats-eye keep-alive.",
        "$action = ",
        "$boot = ",
        "$every = ",
        "$every.StartBoundary",
        "$settings = ",
        "$cred = ",
        "Register-ScheduledTask ",
        "(Get-ScheduledTask -TaskName 'cats-eye keep-alive').Triggers",
    ]
    assert [line.startswith(start) for line, start in zip(lines, starts, strict=True)] == [
        True
    ] * len(starts)


def test_a_quote_in_a_path_is_doubled():
    text = setup_cmd.text(r"C:\o'brien\python.exe", Path(r"C:\data"), r"OFFICE\pat")
    assert r"'C:\o''brien\python.exe'" in text


def test_a_quote_in_the_home_and_the_account_is_doubled():
    text = setup_cmd.text(PYTHON, Path(r"C:\d'ata"), r"OFFICE\o'neil")
    assert r"""--home "C:\d''ata" keeper'""" in text and r"-WorkingDirectory 'C:\d''ata'" in text
    assert r"-UserName 'OFFICE\o''neil'" in text


def test_on_windows_the_account_comes_from_the_environment():
    code, out = setup_cmd.command(
        "win32", {"USERDOMAIN": "OFFICE", "USERNAME": "pat"}, PYTHON, HOME
    )
    assert code == 0 and out == setup_cmd.text(PYTHON, HOME, r"OFFICE\pat")


@pytest.mark.parametrize(
    ("env", "missing"),
    [({"USERNAME": "pat"}, "USERDOMAIN"), ({"USERDOMAIN": "OFFICE"}, "USERNAME")],
)
def test_on_windows_a_missing_account_value_is_said_plainly(env: dict[str, str], missing: str):
    code, out = setup_cmd.command("win32", env, PYTHON, HOME)
    assert code == 1 and missing in out and "\n" not in out.strip()


def test_elsewhere_it_says_to_start_the_scheduler_yourself():
    code, out = setup_cmd.command("darwin", {}, "/usr/bin/python3", HOME)
    assert code == 0
    assert out == (
        "The keep-alive is set up on Windows only for now. "
        "Here, start the scheduler yourself: /usr/bin/python3 -m cats_eye --home "
        f"{shlex.quote(str(HOME))} scheduler"
    )


def test_the_setup_command_prints_it(
    capsys: pytest.CaptureFixture[str], home: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("USERDOMAIN", "OFFICE")
    monkeypatch.setenv("USERNAME", "pat")
    assert cli.main(["setup"]) == 0
    out = capsys.readouterr().out
    if sys.platform == "win32":  # the registration block, for this Python and data folder
        assert out == setup_cmd.text(sys.executable, home, r"OFFICE\pat") + "\n"
    else:  # how to start the scheduler by hand
        expected = f"{shlex.quote(sys.executable)} -m cats_eye --home {shlex.quote(str(home))}"
        assert f"{expected} scheduler" in out


def test_a_relative_data_folder_is_given_to_the_task_as_a_full_path(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("USERDOMAIN", "OFFICE")
    monkeypatch.setenv("USERNAME", "pat")
    assert cli.main(["--home", "data", "setup"]) == 0
    full = str(Path.cwd() / "data")
    out = capsys.readouterr().out
    assert f"""--home "{full}" keeper'""" in out and f"-WorkingDirectory '{full}'" in out


def _argument(block: str) -> str:
    """The task's -Argument string as Windows receives it (PowerShell's doubled quotes undone)."""
    match = re.search(r"-Argument '((?:[^']|'')*)'", block)
    assert match
    return re.sub(r"(['‘’‚‛])\1", r"\1", match.group(1))


def test_a_drive_root_data_folder_keeps_its_closing_quote():
    argument = _argument(setup_cmd.text(PYTHON, Path("E:\\"), r"OFFICE\pat"))
    assert doctor.split_windows_command_line(argument) == [
        "-m",
        "cats_eye",
        "--home",
        "E:\\",
        "keeper",
    ]


@pytest.mark.parametrize("folder", ["E:\\", r"C:\My Jobs", r"C:\Users\Kim\Kim’s jobs"])
def test_doctor_reads_the_registered_task_as_using_the_data_folder(folder: str):
    argument = _argument(setup_cmd.text(PYTHON, Path(folder), r"OFFICE\pat"))
    xml = (
        '<Task xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">'
        f"<Actions><Exec><Command>{PYTHON}</Command><Arguments>{argument}</Arguments>"
        "</Exec></Actions></Task>"
    )
    results = doctor.check_task(xml, PYTHON, Path(folder))
    assert any("the task uses this data folder" in r.text for r in results)


@pytest.mark.parametrize("quote", ["’", "‘", "‚", "‛", "'"])
def test_a_curly_apostrophe_is_escaped_for_powershell(quote: str):
    folder = f"C:\\Users\\Kim\\Kim{quote}s jobs"
    text = setup_cmd.text(PYTHON, Path(folder), r"OFFICE\pat")
    doubled = folder.replace(quote, quote * 2)
    assert f"-WorkingDirectory '{doubled}'" in text
    assert f'--home "{doubled}" keeper\'' in text
    # every quote-like character inside a single-quoted string comes in pairs
    assert f"Kim{quote}s" not in text.replace(quote * 2, "")


def test_the_mac_hint_names_the_data_folder_and_quotes_paths():
    python = "/Users/kim/My Projects/.venv/bin/python"
    home = Path("/Users/kim/cats test")
    code, out = setup_cmd.command("darwin", {}, python, home)
    assert code == 0
    assert out.endswith(
        f"{shlex.quote(python)} -m cats_eye --home {shlex.quote(str(home))} scheduler"
    )
