"""Reading one key from a file the owner points at: `.toml`, `.json`, or `NAME=value` lines.

A problem is named by its kind only (`FileProblem.phrase`). The file's content and the error's own
text are never copied, since either could hold a secret."""

import codecs
import json
import os
import re
import stat
import tomllib
from typing import Any

# The most read from a file: one that holds keys is far smaller, and a larger one (a log pasted by
# mistake) is not read into memory.
MAX_FILE_BYTES = 1024 * 1024
_TOO_LARGE = "is too large to read (over 1 MB)"


class FileProblem(Exception):
    """The file cannot give the key. `phrase` finishes the sentence "the file <path> ..."."""

    def __init__(self, phrase: str) -> None:
        super().__init__(f"the file {phrase}")
        self.phrase = phrase


def _text(path: str) -> str:
    """The file's text, with every line ending made "\\n". UTF-8, with a byte-order mark allowed;
    or UTF-16 when it starts with one, as Windows PowerShell 5.1's ">" and Notepad's "Unicode"
    save it.

    Only a plain file is opened: a folder, a device or a named pipe is refused first, since opening
    a pipe to read waits for something to write to it. One larger than `MAX_FILE_BYTES` is not
    read, nor is one that grew past it since."""
    try:
        info = os.stat(path)
        if not stat.S_ISREG(info.st_mode):
            raise FileProblem("is not a plain file")
        if info.st_size > MAX_FILE_BYTES:
            raise FileProblem(_TOO_LARGE)
        with open(path, "rb") as handle:
            data = handle.read(MAX_FILE_BYTES + 1)
    except FileNotFoundError:
        raise FileProblem("is not there") from None
    except OSError:
        raise FileProblem("cannot be read") from None
    if len(data) > MAX_FILE_BYTES:
        raise FileProblem(_TOO_LARGE)
    utf16 = data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
    try:
        text = data.decode("utf-16" if utf16 else "utf-8-sig")  # each drops its byte-order mark
    except UnicodeDecodeError:
        raise FileProblem("cannot be read") from None
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _flatten(table: dict[str, Any], prefix: str = "") -> dict[str, str]:
    found: dict[str, str] = {}
    for name, value in table.items():
        dotted = f"{prefix}{name}"
        if isinstance(value, dict):
            found.update(_flatten(value, f"{dotted}."))
        elif isinstance(value, str) and value:
            found[dotted] = value
    return found


_EXPORT = re.compile(r"export\s+")
_COMMENT = re.compile(r"\s#")


def _env_value(typed: str) -> str:
    """A quoted value is what lies between its quotes, and the rest of the line is let go. An
    unquoted one ends before a space (or tab) then #, as common .env readers read it: the
    comment is cut before the spaces around the value, so `TOKEN= # set me` is empty."""
    quoted = typed.strip()
    if quoted[:1] in ('"', "'"):
        end = quoted.find(quoted[0], 1)
        if end > 0:
            return quoted[1:end]
    return _COMMENT.split(typed, maxsplit=1)[0].strip()


def _env(text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for line in text.split("\n"):  # not splitlines(): it also breaks at \x0b, \x85, U+2028...
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        exported = _EXPORT.match(line)
        if exported:
            line = line[exported.end() :]
        name, _, value = line.partition("=")
        name = name.strip()
        value = _env_value(value)
        if name and value:
            found[name] = value
        else:
            found.pop(name, None)
    return found


def _values(path: str) -> dict[str, str]:
    text = _text(path)
    kind = path.lower()
    if kind.endswith(".toml"):
        try:
            return _flatten(tomllib.loads(text))
        except tomllib.TOMLDecodeError:
            raise FileProblem("is not valid TOML") from None
    if kind.endswith(".json"):
        try:
            data = json.loads(text)
        except ValueError:
            raise FileProblem("is not valid JSON") from None
        return _flatten(data) if isinstance(data, dict) else {}
    return _env(text)


def keys(path: str) -> list[str]:
    """The keys whose values are non-empty text, in file order. Nested tables give dotted keys."""
    return list(_values(path))


def read(path: str, key: str) -> str:
    """The value of `key`. A missing or empty key is a problem."""
    value = _values(path).get(key)
    if not value:
        raise FileProblem(f"has no key {key}")
    return value
