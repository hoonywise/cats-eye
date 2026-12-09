import sys
from pathlib import Path

import pytest

from cats_eye import cli, setup_cmd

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
        "Here, start the scheduler yourself: /usr/bin/python3 -m cats_eye scheduler"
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
        assert f"{sys.executable} -m cats_eye scheduler" in out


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
