from pathlib import Path

import pytest

from cats_eye import secret_files
from cats_eye.secret_files import FileProblem


def test_a_toml_file_gives_its_text_values_as_dotted_keys(tmp_path: Path):
    p = tmp_path / "secrets.toml"
    p.write_text('TOKEN = "abc"\n[service]\ntoken = "def"\nport = 5\n', encoding="utf-8")
    assert secret_files.keys(str(p)) == ["TOKEN", "service.token"]
    assert secret_files.read(str(p), "service.token") == "def"


def test_a_json_file_is_read_the_same_way(tmp_path: Path):
    p = tmp_path / "secrets.json"
    p.write_text('{"a": "1", "b": {"c": "2"}, "n": 3}', encoding="utf-8")
    assert secret_files.keys(str(p)) == ["a", "b.c"]
    assert secret_files.read(str(p), "b.c") == "2"


def test_an_env_file_from_windows_is_read(tmp_path: Path):
    p = tmp_path / ".env"
    p.write_bytes(
        b"\xef\xbb\xbf# note\r\nexport A=\"x=y\"\r\n\r\nB='q'\r\nC=plain value\r\nEMPTY=\r\n"
    )
    assert secret_files.keys(str(p)) == ["A", "B", "C"]
    assert secret_files.read(str(p), "A") == "x=y"
    assert secret_files.read(str(p), "B") == "q"
    assert secret_files.read(str(p), "C") == "plain value"


@pytest.mark.parametrize(
    ("line", "key", "value"),
    [
        ("A=abc # renew in March", "A", "abc"),
        ('B="def" # note', "B", "def"),
        ("B='d # e' # note", "B", "d # e"),
        ("export\tC=x", "C", "x"),
        ("D=abc#def", "D", "abc#def"),
    ],
    ids=["comment", "double-quoted", "single-quoted", "export-tab", "hash-in-value"],
)
def test_an_env_line_is_read_as_common_env_readers_read_it(
    tmp_path: Path, line: str, key: str, value: str
):
    """A comment after the value is not part of it; `export` may be followed by any space."""
    p = tmp_path / ".env"
    p.write_text(line + "\n", encoding="utf-8")
    assert secret_files.keys(str(p)) == [key]
    assert secret_files.read(str(p), key) == value


def _missing(tmp_path: Path) -> tuple[str, str, str]:
    return str(tmp_path / "nothing.env"), "TOKEN", "is not there"


def _bad_toml(tmp_path: Path) -> tuple[str, str, str]:
    p = tmp_path / "bad.toml"
    p.write_text("a = ", encoding="utf-8")
    return str(p), "a", "is not valid TOML"


def _bad_json(tmp_path: Path) -> tuple[str, str, str]:
    p = tmp_path / "bad.json"
    p.write_text("{", encoding="utf-8")
    return str(p), "a", "is not valid JSON"


def _no_key(tmp_path: Path) -> tuple[str, str, str]:
    p = tmp_path / ".env"
    p.write_text("A=1\nEMPTY=\n", encoding="utf-8")
    return str(p), "NOPE", "has no key NOPE"


def _empty_key(tmp_path: Path) -> tuple[str, str, str]:
    p = tmp_path / ".env"
    p.write_text("A=1\nEMPTY=\n", encoding="utf-8")
    return str(p), "EMPTY", "has no key EMPTY"


def _not_text(tmp_path: Path) -> tuple[str, str, str]:
    p = tmp_path / ".env"
    p.write_bytes(b"A=\xff\xfe\n")
    return str(p), "A", "cannot be read"


def _a_folder(tmp_path: Path) -> tuple[str, str, str]:
    return str(tmp_path), "A", "cannot be read"


@pytest.mark.parametrize(
    "case",
    [_missing, _bad_toml, _bad_json, _no_key, _empty_key, _not_text, _a_folder],
)
def test_each_problem_is_named_without_the_files_content(tmp_path: Path, case):
    path, key, phrase = case(tmp_path)
    with pytest.raises(FileProblem) as caught:
        secret_files.read(path, key)
    assert caught.value.phrase == phrase
    assert str(caught.value) == "the file " + phrase
    if case in (_bad_toml, _bad_json):
        assert Path(path).read_text(encoding="utf-8") not in str(caught.value)


def test_keys_raises_the_same_problems(tmp_path: Path):
    with pytest.raises(FileProblem) as caught:
        secret_files.keys(str(tmp_path / "nothing.json"))
    assert caught.value.phrase == "is not there"
