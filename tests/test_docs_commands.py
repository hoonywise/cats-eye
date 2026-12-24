"""The README and the setup guide show commands for people to paste. Each one must be a command that
cats-eye takes, and none may start one of the small launcher programs that pip makes, such as
`pip.exe`: locked-down PCs block them.

Only code blocks are read: a sentence may say "cats-eye is ..."."""

import re
import shlex
from pathlib import Path

import pytest

from cats_eye import cli

DOCUMENTS = ("README.md", "docs/setup.md")

_ROOT = Path(__file__).resolve().parent.parent

# `python -m cats_eye <the rest>`, with the folder the Python is in before it or not: as
# `.\.venv\Scripts\python`, `./.venv/bin/python`, `python.exe` or the windowless `pythonw`.
_COMMAND = re.compile(r"(?:\S*[\\/])?pythonw?(?:\.exe)?\s+-m\s+cats_eye(?:\s+(?P<rest>.*))?")

# A code line that is meant to start cats-eye, in whatever form, also by the package's name.
_OURS = re.compile(r"cats_eye|-m\s+cats-eye")

# A launcher as a program that a line starts, with the folder it is in before it or not: first in
# the line, or after a `;`, `|`, `&&` or PowerShell's `&`. Only a path in quotes can hold a space.
_LAUNCHER_NAME = r"(?:cats-eye|pip[\d.]*)(?:\.exe)?"
_LAUNCHER = re.compile(
    r"(?:^|[;&|])\s*(?:"
    rf"(?P<quote>[\"'])(?:(?:(?!(?P=quote)).)*[\\/])?{_LAUNCHER_NAME}(?P=quote)"
    rf"|(?:[^\s\"']*[\\/])?{_LAUNCHER_NAME}(?:\s|$)"
    r")",
    re.IGNORECASE,
)

# An argument with the same quote at both ends.
_QUOTED = re.compile(r"^([\"'])(.*)\1$")


def _code_lines(document: str) -> list[tuple[str, str]]:
    """Each line in the document's code blocks, after where it is, such as `README.md line 41`."""
    lines: list[tuple[str, str]] = []
    inside = False
    text = (_ROOT / document).read_text(encoding="utf-8")
    for number, line in enumerate(text.split("\n"), start=1):
        line = line.strip()
        assert not line.startswith("~~~"), (
            f"{document} line {number}: this test reads only ``` blocks"
        )
        if line.startswith("```"):
            inside = not inside
        elif inside:
            lines.append((f"{document} line {number}", line))
    assert not inside, f"{document}: its last code block has no end"
    return lines


def _arguments(text: str) -> list[str]:
    """The arguments of a command, as PowerShell gives them to the program: without the quotes
    around one. A backslash is only a letter there, as in `"C:\\work\\local.db"`."""
    return [_QUOTED.sub(r"\2", argument) for argument in shlex.split(text, posix=False)]


@pytest.mark.parametrize("document", DOCUMENTS)
def test_every_documented_command_parses(document: str, capsys: pytest.CaptureFixture[str]):
    commands = [(where, line) for where, line in _code_lines(document) if _OURS.search(line)]
    assert commands, f"{document} shows no cats-eye command that this test can find"
    wrong: list[str] = []
    for where, line in commands:
        command = _COMMAND.fullmatch(line)
        if command is None:
            wrong.append(f"{where}: {line}\n  it is not in the form python -m cats_eye ...")
            continue
        try:
            cli.build_parser().parse_args(_arguments(command["rest"] or ""))
        except SystemExit as stop:
            if stop.code != 0:  # `--version` and `--help` end with 0
                said = capsys.readouterr().err.strip().splitlines()[-1]
                wrong.append(f"{where}: {line}\n  {said}")
    assert not wrong, "commands that cats-eye does not take:\n" + "\n".join(wrong)


@pytest.mark.parametrize("document", DOCUMENTS)
def test_the_documents_never_name_a_launcher(document: str):
    lines = _code_lines(document)
    assert lines, f"{document} has no code block that this test can find"
    wrong = [f"{where}: {line}" for where, line in lines if _LAUNCHER.search(line)]
    assert not wrong, "start these with python -m instead:\n" + "\n".join(wrong)


@pytest.mark.parametrize(
    ("line", "is_one"),
    [
        ("cats-eye doctor", True),
        ("pip install cats-eye", True),
        ("pip.exe install cats-eye", True),
        (r".\.venv\Scripts\pip install cats-eye", True),
        (r"Scripts\cats-eye.exe", True),
        ("./.venv/bin/pip3.13 install cats-eye", True),
        ("cd x; pip install cats-eye", True),
        ("cd x && pip install cats-eye", True),
        ("echo y | pip uninstall cats-eye", True),
        (r"& .\.venv\Scripts\pip.exe install cats-eye", True),
        (r'& ".\.venv\Scripts\pip.exe" install cats-eye', True),
        (r'& "C:\Program Files\Python313\Scripts\pip.exe" install x', True),
        (r"cd x; & 'C:\Program Files\Python313\Scripts\pip' install x", True),
        (r'& "C:\Program Files\Python313\python.exe" -m pip install x', False),
        (r'& "C:\pip tools\python.exe" -m pip install x', False),
        (r".\.venv\Scripts\python -m pip install cats-eye", False),
        (r".\.venv\Scripts\python -m cats_eye doctor", False),
        ('Stop-ScheduledTask -TaskName "cats-eye keep-alive"', False),
    ],
)
def test_a_launcher_is_told_from_python(line: str, is_one: bool):
    assert bool(_LAUNCHER.search(line)) is is_one


@pytest.mark.parametrize(
    ("line", "is_one"),
    [
        (r".\.venv\Scripts\python -m cats_eye doctor", True),
        ("py -m cats_eye doctor", True),
        ("python -m cats-eye doctor", True),  # the package's name, which Python cannot start
        (r".\.venv\Scripts\python -m pip install -U cats-eye", False),
        ('Stop-ScheduledTask -TaskName "cats-eye keep-alive"', False),
    ],
)
def test_a_line_meant_to_start_cats_eye_is_seen(line: str, is_one: bool):
    assert bool(_OURS.search(line)) is is_one


@pytest.mark.parametrize(
    ("text", "arguments"),
    [
        ('tray "on"', ["tray", "on"]),
        ("tray 'on'", ["tray", "on"]),
        (r'--home "D:\cats-eye data" doctor', ["--home", r"D:\cats-eye data", "doctor"]),
        ("""run-now "it's" """, ["run-now", "it's"]),
    ],
)
def test_the_quotes_around_an_argument_are_not_part_of_it(text: str, arguments: list[str]):
    assert _arguments(text) == arguments
