"""The export file of a SQL job: how it is named, how each value is written, and the write itself.

Pure Python, with no database. A file is written whole under a partial name, then put in place, so
a failed run never leaves half a file under the real name nor loses the earlier one."""

import contextlib
import csv
import os
import re
from collections.abc import Iterable, Iterator, Sequence
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

PARTIAL = ".cats-eye-partial"

_DATE = re.compile(r"\{date(?::([^{}]*))?\}")
_CODE = re.compile(r"%(.?)", re.DOTALL)
_KNOWN_CODES = "aAbBdHIjmMpSUWyYGVuw%"
_NOT_IN_A_NAME = '\\/:*?"<>|'
_SAMPLE = datetime(2026, 12, 16, 7, 5, 9)


def partial_path(path: Path) -> Path:
    return path.with_name(path.name + PARTIAL)


def file_name(pattern: str, due: datetime) -> str:
    """The name for a run due at `due` (local time): `{date}` is its day, `{date:F}` is
    `due.strftime(F)`."""
    return _DATE.sub(
        lambda m: due.strftime("%Y-%m-%d" if m.group(1) is None else m.group(1)), pattern
    )


def file_name_problem(pattern: str) -> str | None:
    """None when the pattern makes a usable file name, else the first sentence that applies."""
    if not pattern.strip():
        return "the file name cannot be empty"
    if "{" in _DATE.sub("", pattern) or "}" in _DATE.sub("", pattern):
        return "the file name may hold only {date} or {date:FORMAT}"
    for match in _DATE.finditer(pattern):
        for code in _CODE.finditer(match.group(1) or ""):
            letter = code.group(1)
            if not letter or letter not in _KNOWN_CODES:
                return (
                    f"the date code %{letter} is not one cats-eye knows; "
                    "use codes such as %Y, %m and %d"
                )
    rendered = file_name(pattern, _SAMPLE)
    if not rendered.strip():  # such as {date:}
        return "the file name cannot be empty"
    if any(c in _NOT_IN_A_NAME or ord(c) < 32 for c in rendered):
        return 'the file name cannot hold \\ / : * ? " < > | or a control character'
    if rendered.endswith((" ", ".")):
        return "the file name cannot end with a space or a dot"
    return None


def csv_text(value: object) -> str:
    """One value as the text of a CSV cell."""
    if value is None:
        return ""
    read = getattr(value, "read", None)
    if callable(read):  # a LOB
        return csv_text(read())
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="seconds" if value.microsecond == 0 else "auto")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bytes | bytearray | memoryview):
        return value.hex()
    return str(value)


class WriteFailed(Exception):
    """The file could not be written. The text is the reason."""


def write(
    path: Path,
    columns: Sequence[str],
    batches: Iterable[Sequence[Sequence[object]]],
) -> int:
    """Write the header and every row to `path`, and return the number of rows. UTF-8 with a
    byte-order mark so Excel reads it, and CRLF line ends.

    `WriteFailed` says what went wrong with the file: the real one refused its replace (it is open
    in another program), or the partial one could not be made or written. A failure of `batches`
    (the database's, a dropped connection among them) goes on up as it is. Either way the partial
    file is removed and the earlier file is left as it was."""
    if not path.parent.is_dir():
        raise WriteFailed(f"the folder does not exist: {path.parent}")
    partial = partial_path(path)
    count = 0
    try:
        with _the_file(path):
            handle = open(partial, "w", encoding="utf-8-sig", newline="")
        try:
            out = csv.writer(handle)
            with _the_file(path):
                out.writerow(columns)
            for batch in batches:
                for row in batch:
                    cells = [csv_text(v) for v in row]  # a LOB is read from the database here
                    with _the_file(path):
                        out.writerow(cells)
                    count += 1
        except BaseException:
            with contextlib.suppress(OSError):
                handle.close()
            raise
        with _the_file(path):
            handle.close()
        try:
            os.replace(partial, path)
        except PermissionError:
            raise WriteFailed(
                f"{path} is open in another program, so it was not replaced"
            ) from None
        except OSError as error:
            raise WriteFailed(f"{path} could not be written ({type(error).__name__})") from None
    except BaseException:
        with contextlib.suppress(OSError):
            partial.unlink(missing_ok=True)
        raise
    return count


@contextlib.contextmanager
def _the_file(path: Path) -> Iterator[None]:
    """An `OSError` from making or writing the partial file of `path` is `WriteFailed`, named by
    its kind only."""
    try:
        yield
    except OSError as error:
        raise WriteFailed(f"{path} could not be written ({type(error).__name__})") from None
