"""Reading one key from a file the owner points at: `.toml`, `.json`, or `NAME=value` lines.

A problem is named by its kind only (`FileProblem.phrase`). The file's content and the error's own
text are never copied, since either could hold a secret."""

import json
import re
import tomllib
from typing import Any


class FileProblem(Exception):
    """The file cannot give the key. `phrase` finishes the sentence "the file <path> ..."."""

    def __init__(self, phrase: str) -> None:
        super().__init__(f"the file {phrase}")
        self.phrase = phrase


def _text(path: str) -> str:
    try:
        with open(path, encoding="utf-8-sig", newline=None) as handle:
            return handle.read()
    except FileNotFoundError:
        raise FileProblem("is not there") from None
    except (OSError, UnicodeDecodeError):
        raise FileProblem("cannot be read") from None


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
    unquoted one ends before a space (or tab) then #, as common .env readers read it."""
    typed = typed.strip()
    if typed[:1] in ('"', "'"):
        end = typed.find(typed[0], 1)
        if end > 0:
            return typed[1:end]
    return _COMMENT.split(typed, maxsplit=1)[0].strip()


def _env(text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for line in text.splitlines():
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
