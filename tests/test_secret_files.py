import codecs
import os
import threading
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


def test_an_empty_value_with_a_comment_counts_as_missing(tmp_path: Path):
    """After "=" and a space, a "#" begins a comment: the value is empty, not the comment."""
    p = tmp_path / ".env"
    p.write_text("TOKEN= # set me\nOTHER=\t# later\nKEPT=x\n", encoding="utf-8")
    assert secret_files.keys(str(p)) == ["KEPT"]
    with pytest.raises(FileProblem) as caught:
        secret_files.read(str(p), "TOKEN")
    assert caught.value.phrase == "has no key TOKEN"


@pytest.mark.parametrize(
    "mark",
    ["\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"],
    ids=["vt", "ff", "fs", "gs", "rs", "nel", "line-sep", "paragraph-sep"],
)
def test_a_value_ends_only_at_a_line_end(tmp_path: Path, mark: str):
    """Characters Python also counts as line breaks are part of the value."""
    p = tmp_path / ".env"
    p.write_text(f"API_TOKEN=abc{mark}def\nNEXT=n\n", encoding="utf-8")
    assert secret_files.keys(str(p)) == ["API_TOKEN", "NEXT"]
    assert secret_files.read(str(p), "API_TOKEN") == f"abc{mark}def"


@pytest.mark.parametrize(
    ("bom", "encoding"),
    [(codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be")],
    ids=["little-endian", "big-endian"],
)
def test_a_utf16_file_from_windows_is_read(tmp_path: Path, bom: bytes, encoding: str):
    """Windows PowerShell 5.1's ">" and Notepad's "Unicode" save UTF-16, with a byte-order mark."""
    p = tmp_path / ".env"
    p.write_bytes(bom + "TOKEN=p\u00e4ss\r\nOTHER=x\r\n".encode(encoding))
    assert secret_files.keys(str(p)) == ["TOKEN", "OTHER"]
    assert secret_files.read(str(p), "TOKEN") == "p\u00e4ss"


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


def _bad_utf16(tmp_path: Path) -> tuple[str, str, str]:
    p = tmp_path / ".env"
    p.write_bytes(codecs.BOM_UTF16_LE + b"A\x00=\x001")  # cut off in the middle of a letter
    return str(p), "A", "cannot be read"


def _a_folder(tmp_path: Path) -> tuple[str, str, str]:
    return str(tmp_path), "A", "is not a plain file"


def _too_large(tmp_path: Path) -> tuple[str, str, str]:
    p = tmp_path / ".env"
    p.write_bytes(b"A=1\n" + b"#" * secret_files.MAX_FILE_BYTES)
    return str(p), "A", "is too large to read (over 1 MB)"


@pytest.mark.parametrize(
    "case",
    [
        _missing,
        _bad_toml,
        _bad_json,
        _no_key,
        _empty_key,
        _not_text,
        _bad_utf16,
        _a_folder,
        _too_large,
    ],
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


def test_a_file_of_the_largest_size_is_read(tmp_path: Path):
    p = tmp_path / ".env"
    head = b"A=1\n"
    p.write_bytes(head + b"#" * (secret_files.MAX_FILE_BYTES - len(head)))
    assert secret_files.keys(str(p)) == ["A"]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes here")
def test_a_named_pipe_is_refused_without_waiting_for_a_writer(tmp_path: Path):
    """Opening a pipe to read waits until something writes to it, which may be never."""
    pipe = tmp_path / ".env"
    os.mkfifo(pipe)  # pyright: ignore[reportAttributeAccessIssue]  (not on Windows)
    said: list[str] = []

    def read() -> None:
        try:
            secret_files.read(str(pipe), "A")
        except FileProblem as problem:
            said.append(problem.phrase)

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    reader.join(5)
    if reader.is_alive():  # let it go, so the run does not hang on it
        with open(pipe, "wb"):
            pass
    assert said == ["is not a plain file"]
