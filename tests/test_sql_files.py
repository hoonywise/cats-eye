import errno
import io
import os
import sys
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from cats_eye import sql_files
from cats_eye.sql_files import WriteFailed, file_name, file_name_problem, partial_path


def test_the_name_holds_the_runs_day():
    due = datetime(2026, 12, 16, 23, 30, tzinfo=ZoneInfo("America/Los_Angeles"))
    assert file_name("orders_{date}.csv", due) == "orders_2026-12-16.csv"
    assert file_name("orders_{date:%Y%m%d_%H%M}.csv", due) == "orders_20261216_2330.csv"


@pytest.mark.parametrize(
    ("pattern", "sentence"),
    [
        ("", "the file name cannot be empty"),
        ("orders_{day}.csv", "the file name may hold only {date} or {date:FORMAT}"),
        ("orders_{date.csv", "the file name may hold only {date} or {date:FORMAT}"),
        (
            "orders_{date:%Q}.csv",
            "the date code %Q is not one cats-eye knows; use codes such as %Y, %m and %d",
        ),
        ("a/b.csv", 'the file name cannot hold \\ / : * ? " < > | or a control character'),
        (
            "orders_{date:%H:%M}.csv",
            'the file name cannot hold \\ / : * ? " < > | or a control character',
        ),
        ("orders.", "the file name cannot end with a space or a dot"),
        ("{date:}", "the file name cannot be empty"),
    ],
)
def test_a_bad_name_is_refused_in_words(pattern: str, sentence: str):
    assert file_name_problem(pattern) == sentence


def test_a_good_name_has_no_problem():
    assert file_name_problem("orders_{date}.csv") is None
    assert file_name_problem("orders_{date:%Y%m%d_%H%M%S}.csv") is None


class _Lob:
    def read(self) -> str:
        return "long text"


_AT_SEVEN = datetime(2026, 12, 16, 7)


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (None, ""),
        (True, "true"),
        (7, "7"),
        (Decimal("1E+3"), "1000"),
        (Decimal("0.10"), "0.10"),
        (0.1, "0.1"),
        (date(2026, 12, 16), "2026-12-16"),
        (_AT_SEVEN, "2026-12-16 07:00:00"),
        (_AT_SEVEN.replace(microsecond=250000), "2026-12-16 07:00:00.250000"),
        (
            _AT_SEVEN.replace(tzinfo=timezone(timedelta(hours=-8))),
            "2026-12-16 07:00:00-08:00",
        ),
        (b"\x01\xff", "01ff"),
        (_Lob(), "long text"),
    ],
)
def test_values_are_written_plainly(value: object, text: str):
    assert sql_files.csv_text(value) == text


def test_the_file_has_a_bom_crlf_a_header_and_quotes_only_where_needed(tmp_path: Path):
    p = tmp_path / "out.csv"
    n = sql_files.write(p, ["id", "note"], [[(1, "plain"), (2, 'say "hi", then\nleave')]])
    assert n == 2
    assert p.read_bytes() == b'\xef\xbb\xbfid,note\r\n1,plain\r\n2,"say ""hi"", then\nleave"\r\n'


def test_no_rows_gives_only_the_header(tmp_path: Path):
    p = tmp_path / "out.csv"
    assert sql_files.write(p, ["id", "note"], []) == 0
    assert p.read_bytes() == b"\xef\xbb\xbfid,note\r\n"


def test_a_failure_midway_keeps_the_earlier_file_and_leaves_no_partial(tmp_path: Path):
    p = tmp_path / "out.csv"
    p.write_bytes(b"old")

    def batches():
        yield [(1, "a")]
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        sql_files.write(p, ["id", "note"], batches())
    assert p.read_bytes() == b"old"
    assert not partial_path(p).exists()


def test_a_missing_folder_is_said(tmp_path: Path):
    p = tmp_path / "nowhere" / "out.csv"
    with pytest.raises(WriteFailed) as caught:
        sql_files.write(p, ["id"], [])
    assert str(caught.value) == f"the folder does not exist: {p.parent}"
    assert not p.parent.exists()


def test_a_file_held_open_is_said_and_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    p = tmp_path / "out.csv"
    p.write_bytes(b"old")

    def refuse(src: object, dst: object) -> None:
        raise PermissionError

    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(WriteFailed) as caught:
        sql_files.write(p, ["id"], [[(1,)]])
    assert str(caught.value) == f"{p} is open in another program, so it was not replaced"
    assert p.read_bytes() == b"old"
    assert not partial_path(p).exists()


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses to replace an open file")
def test_a_file_really_held_open_is_said_and_kept(tmp_path: Path):
    p = tmp_path / "out.csv"
    p.write_bytes(b"old")
    with open(p, "rb"):
        with pytest.raises(WriteFailed) as caught:
            sql_files.write(p, ["id"], [[(1,)]])
    assert str(caught.value) == f"{p} is open in another program, so it was not replaced"
    assert p.read_bytes() == b"old"
    assert not partial_path(p).exists()


def _refused_on_open(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(sql_files, "open", refuse, raising=False)


def test_a_folder_that_cannot_be_written_in_is_not_said_to_be_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Only a refused replace means the file is open in another program: a partial file that
    cannot be made is a file that could not be written."""
    p = tmp_path / "out.csv"
    p.write_bytes(b"old")
    _refused_on_open(monkeypatch)
    with pytest.raises(WriteFailed) as caught:
        sql_files.write(p, ["id"], [[(1,)]])
    assert str(caught.value) == f"{p} could not be written (PermissionError)"
    assert p.read_bytes() == b"old"


class _FullDisk(io.StringIO):
    def write(self, text: str) -> int:
        raise OSError(errno.ENOSPC, "No space left on device")


def test_a_write_that_fails_midway_is_said_by_its_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    p = tmp_path / "out.csv"
    monkeypatch.setattr(sql_files, "open", lambda *args, **kwargs: _FullDisk(), raising=False)
    with pytest.raises(WriteFailed) as caught:
        sql_files.write(p, ["id"], [[(1,)]])
    assert str(caught.value) == f"{p} could not be written (OSError)"


def test_an_error_from_the_database_goes_on_up_as_it_is(tmp_path: Path):
    """A batch the database fails to give (a dropped connection is an OSError too) is the
    database's failure, not the file's: it goes on up unchanged, and the partial file is gone."""
    p = tmp_path / "out.csv"
    p.write_bytes(b"old")

    def batches():
        yield [(1,)]
        raise ConnectionResetError(errno.ECONNRESET, "the server went away")

    with pytest.raises(ConnectionResetError):
        sql_files.write(p, ["id"], batches())
    assert p.read_bytes() == b"old"
    assert not partial_path(p).exists()
