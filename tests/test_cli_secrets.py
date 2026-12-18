import io
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from cats_eye import db, secrets, store
from cats_eye.clock import utc
from cats_eye.model import Job, State
from tests.builders import job
from tests.cli_helpers import KEYRING_OFF, run_cli
from tests.conftest import FakeKeyring, RaisingKeyring, StuckKeyring

NOW = utc(2026, 12, 13, 16)
VALUE = "tok-123-secret"


def _asks(monkeypatch: pytest.MonkeyPatch, *answers: str) -> list[str]:
    prompts: list[str] = []
    given = iter(answers)

    def ask(prompt: str = "") -> str:
        prompts.append(prompt)
        return next(given)

    monkeypatch.setattr("getpass.getpass", ask)
    return prompts


def _save_jobs(home: Path, *jobs: Job) -> None:
    conn = db.connect(home)
    try:
        empty = State({}, (), (), NOW, NOW)
        with db.transaction(conn):
            store.save_state(conn, empty, State({j.key: j for j in jobs}, (), (), NOW, NOW), NOW)
    finally:
        conn.close()


def test_keep_asks_twice_and_keeps_the_value(
    home: Path, fake_keyring: FakeKeyring, monkeypatch: pytest.MonkeyPatch
):
    prompts = _asks(monkeypatch, VALUE, VALUE)
    code, out = run_cli(home, "secrets", "keep", "report-token")
    assert (code, out) == (0, "report-token is added.\n")
    assert prompts == ["Value: ", "Again: "]
    assert secrets.get("secret:report-token") == VALUE
    assert VALUE not in out


def test_keep_refuses_a_bad_name_before_asking_for_the_value(
    home: Path,
    fake_keyring: FakeKeyring,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    prompts = _asks(monkeypatch)
    code, out = run_cli(home, "secrets", "keep", "Report Token")
    assert (code, out, prompts) == (1, "", [])
    assert capsys.readouterr().err == (
        "Not done: a stored secret's name uses lowercase letters, digits and single hyphens, "
        "like report-token.\n"
    )
    assert fake_keyring.stored == {}


def test_keep_refuses_two_values_that_differ(
    home: Path,
    fake_keyring: FakeKeyring,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    _asks(monkeypatch, VALUE, "another-value")
    code, out = run_cli(home, "secrets", "keep", "report-token")
    shown = capsys.readouterr()
    assert code == 1
    assert "The two did not match, so nothing was changed." in out + shown.out + shown.err
    assert VALUE not in out + shown.out + shown.err
    assert secrets.get("secret:report-token") is None


def test_keep_from_stdin(
    home: Path,
    fake_keyring: FakeKeyring,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    monkeypatch.setattr("sys.stdin", _stdin(f"{VALUE}\r\nignored\n".encode()))
    code, out = run_cli(home, "secrets", "keep", "report-token", "--stdin")
    assert (code, out) == (0, "report-token is added.\n")
    assert secrets.get("secret:report-token") == VALUE
    assert VALUE not in capsys.readouterr().err


def _stdin(data: bytes) -> io.TextIOWrapper:
    """Standard input holding these bytes, read as text in Windows' usual console code page."""
    return io.TextIOWrapper(io.BytesIO(data), encoding="cp1252")


def test_keep_from_stdin_reads_utf8_whatever_the_console_code_page(
    home: Path, fake_keyring: FakeKeyring, monkeypatch: pytest.MonkeyPatch
):
    """On Windows the console's code page would read a UTF-8 "\u00e4" as two letters, and the
    wrong value would be kept without a word. A byte-order mark first is not part of it."""
    monkeypatch.setattr("sys.stdin", _stdin("\ufeffp\u00e4ss-123\r\n".encode()))
    code, out = run_cli(home, "secrets", "keep", "report-token", "--stdin")
    assert (code, out) == (0, "report-token is added.\n")
    assert secrets.get("secret:report-token") == "p\u00e4ss-123"


def test_keep_from_stdin_refuses_what_is_not_utf8_without_showing_it(
    home: Path,
    fake_keyring: FakeKeyring,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    monkeypatch.setattr("sys.stdin", _stdin(b"p\xe4ss-123\n"))
    code, out = run_cli(home, "secrets", "keep", "report-token", "--stdin")
    err = capsys.readouterr().err
    assert (code, out) == (1, "")
    assert err == "Not done: what was given on standard input is not UTF-8 text.\n"
    assert fake_keyring.stored == {}


def test_keep_refuses_a_value_too_long_before_asking_again(
    home: Path,
    fake_keyring: FakeKeyring,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    prompts = _asks(monkeypatch, "x" * 1281)
    code, out = run_cli(home, "secrets", "keep", "report-token")
    assert (code, out, prompts) == (1, "", ["Value: "])
    assert capsys.readouterr().err == (
        "Not done: the value is longer than the password store can keep (2,560 bytes).\n"
    )


def _unwritable(monkeypatch: pytest.MonkeyPatch) -> None:
    def busy(*args: object, **kwargs: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(store, "put_stored_secret", busy)


def test_a_database_that_cannot_be_written_is_said_after_a_value_was_kept(
    home: Path,
    fake_keyring: FakeKeyring,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    _asks(monkeypatch, VALUE, VALUE)
    _unwritable(monkeypatch)
    code, out = run_cli(home, "secrets", "keep", "report-token")
    err = capsys.readouterr().err
    assert (code, out) == (1, "")
    assert err == (
        "Not done: the database could not be written: OperationalError. The kept copy may "
        "already be saved; run 'secrets list' to see.\n"
    )
    assert VALUE not in err


def test_a_database_that_cannot_be_written_is_said_plainly_when_the_store_was_not_used(
    home: Path,
    fake_keyring: FakeKeyring,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
):
    _unwritable(monkeypatch)
    env = tmp_path / ".env"
    code, out = run_cli(home, "secrets", "file", "report-token", str(env), "REPORT_TOKEN")
    assert (code, out) == (1, "")
    assert capsys.readouterr().err == (
        "Not done: the database could not be written: OperationalError.\n"
    )


def test_file_sets_and_no_file_removes(home: Path, fake_keyring: FakeKeyring, tmp_path: Path):
    env = tmp_path / ".env"
    env.write_text(f"REPORT_TOKEN={VALUE}\n")
    code, out = run_cli(home, "secrets", "file", "report-token", str(env), "REPORT_TOKEN")
    assert (code, out) == (0, "report-token is added.\n")
    # A file-only secret has nothing left once its file goes, so it is refused.
    code, out = run_cli(home, "secrets", "file", "report-token", "--no-file")
    assert code == 1 and out == ""
    # With a kept copy as well, the file can go.
    secrets.put("secret:report-token", VALUE)
    conn = db.connect(home)
    try:
        row = store.stored_secrets(conn)["report-token"]
        store.put_stored_secret(conn, type(row)("report-token", True, row.file, row.file_key))
    finally:
        conn.close()
    code, out = run_cli(home, "secrets", "file", "report-token", "--no-file")
    assert (code, out) == (0, "The file of report-token is removed.\n")


def test_list_with_none(home: Path, fake_keyring: FakeKeyring):
    assert run_cli(home, "secrets", "list") == (0, "There are no stored secrets.\n")


def test_list_says_each_state_and_never_a_value(
    home: Path, fake_keyring: FakeKeyring, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    env = tmp_path / ".env"
    env.write_text(f"EXPORT_TOKEN={VALUE}\n")
    _asks(monkeypatch, VALUE, VALUE)
    assert run_cli(home, "secrets", "keep", "report-token")[0] == 0
    assert run_cli(home, "secrets", "file", "export-token", str(env), "EXPORT_TOKEN")[0] == 0
    assert run_cli(home, "secrets", "file", "lost-token", str(env), "NO_SUCH_KEY")[0] == 0
    _save_jobs(
        home,
        job("a-refresh", name="Report refresh", secrets={"T": "report-token"}),
        job("b-export", name="Report export", secrets={"T": "report-token"}),
    )
    code, out = run_cli(home, "secrets", "list")
    assert code == 0
    assert out == (
        "export-token\n"
        "  kept copy: none\n"
        f"  file: {env}, key EXPORT_TOKEN (found)\n"
        "  used by: no job\n"
        "lost-token\n"
        "  kept copy: none\n"
        f"  file: {env}, key NO_SUCH_KEY (the file has no key NO_SUCH_KEY)\n"
        "  used by: no job\n"
        "report-token\n"
        "  kept copy: stored\n"
        "  used by: Report export, Report refresh\n"
    )
    assert VALUE not in out


def test_list_counts_a_connection_that_names_the_secret(
    home: Path, fake_keyring: FakeKeyring, tmp_path: Path
):
    """A connection's password is a use too: a secret only a connection names is not unused."""
    from cats_eye.connections import Connection

    env = tmp_path / ".env"
    env.write_text("WH_PASSWORD=x\nRP_PASSWORD=y\n")
    assert run_cli(home, "secrets", "file", "warehouse-password", str(env), "WH_PASSWORD")[0] == 0
    assert run_cli(home, "secrets", "file", "reporting-password", str(env), "RP_PASSWORD")[0] == 0
    conn = db.connect(home)
    try:
        for name, secret in (
            ("warehouse", "warehouse-password"),
            ("reporting", "reporting-password"),
        ):
            store.put_connection(conn, Connection(name, "oracle", password=secret, tns="WH"))
    finally:
        conn.close()
    _save_jobs(home, job("orders", name="Orders export", secrets={"T": "warehouse-password"}))
    code, out = run_cli(home, "secrets", "list")
    assert code == 0
    assert out == (
        "reporting-password\n"
        "  kept copy: none\n"
        f"  file: {env}, key RP_PASSWORD (found)\n"
        "  used by: the database connection reporting\n"
        "warehouse-password\n"
        "  kept copy: none\n"
        f"  file: {env}, key WH_PASSWORD (found)\n"
        "  used by: Orders export, the database connection warehouse\n"
    )


def test_list_prints_in_a_code_page_without_arrows(
    home: Path, fake_keyring: FakeKeyring, tmp_path: Path
):
    """On Windows a redirected or piped output is encoded in the ANSI code page, as cp1252 here."""
    env = tmp_path / ".env"
    env.write_text(f"EXPORT_TOKEN={VALUE}\n")
    assert run_cli(home, "secrets", "file", "export-token", str(env), "EXPORT_TOKEN")[0] == 0
    child_env = {
        **os.environ,
        "CATS_EYE_HOME": str(home),
        "PYTHONIOENCODING": "cp1252",
        "PYTHON_KEYRING_BACKEND": KEYRING_OFF,
    }
    done = subprocess.run(
        [sys.executable, "-m", "cats_eye", "secrets", "list"],
        env=child_env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=60,
    )
    out = done.stdout.decode("cp1252")
    assert done.returncode == 0, done.stderr.decode("cp1252", "replace")
    assert f"  file: {env}, key EXPORT_TOKEN (found)" in out.splitlines()
    assert VALUE not in out


def test_list_says_a_kept_copy_is_missing_or_cannot_be_read(
    home: Path, fake_keyring: FakeKeyring, monkeypatch: pytest.MonkeyPatch
):
    _asks(monkeypatch, VALUE, VALUE)
    run_cli(home, "secrets", "keep", "report-token")
    fake_keyring.stored.clear()
    assert "  kept copy: missing\n" in run_cli(home, "secrets", "list")[1]


def test_list_says_when_the_store_cannot_be_read(
    home: Path, fake_keyring: FakeKeyring, monkeypatch: pytest.MonkeyPatch
):
    _asks(monkeypatch, VALUE, VALUE)
    run_cli(home, "secrets", "keep", "report-token")

    def broken(name: str) -> str | None:
        raise secrets.Unavailable("the password store failed: OSError")

    monkeypatch.setattr("cats_eye.secrets.get", broken)
    out = run_cli(home, "secrets", "list")[1]
    assert "  kept copy: cannot be read (the password store failed: OSError)\n" in out


def test_a_refusal_is_said_and_exits_1(
    home: Path,
    fake_keyring: FakeKeyring,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    _asks(monkeypatch, VALUE, VALUE)
    run_cli(home, "secrets", "keep", "report-token")
    _save_jobs(home, job("a-refresh", name="Report refresh", secrets={"T": "report-token"}))
    capsys.readouterr()
    code, out = run_cli(home, "secrets", "remove", "report-token")
    assert code == 1 and out == ""
    assert capsys.readouterr().err == (
        'Not done: "report-token" is used by Report refresh; change that job first.\n'
    )


def test_forget_and_remove(home: Path, fake_keyring: FakeKeyring, monkeypatch: pytest.MonkeyPatch):
    _asks(monkeypatch, VALUE, VALUE)
    run_cli(home, "secrets", "keep", "report-token")
    assert run_cli(home, "secrets", "remove", "report-token") == (
        0,
        "report-token is removed.\n",
    )
    assert secrets.get("secret:report-token") is None
    assert run_cli(home, "secrets", "list") == (0, "There are no stored secrets.\n")


def test_forget_names_what_it_did(home: Path, fake_keyring: FakeKeyring, tmp_path: Path):
    env = tmp_path / ".env"
    env.write_text(f"REPORT_TOKEN={VALUE}\n")
    secrets.put("secret:report-token", VALUE)
    conn = db.connect(home)
    try:
        from cats_eye.stored_secrets import Secret

        store.put_stored_secret(conn, Secret("report-token", True, str(env), "REPORT_TOKEN"))
    finally:
        conn.close()
    assert run_cli(home, "secrets", "forget", "report-token") == (
        0,
        "The kept copy of report-token is forgotten.\n",
    )
    assert secrets.get("secret:report-token") is None


def test_a_delete_that_failed_leaves_the_row_and_says_so(
    home: Path,
    stuck_keyring: StuckKeyring,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
):
    env = tmp_path / ".env"
    env.write_text(f"REPORT_TOKEN={VALUE}\n")
    secrets.put("secret:report-token", VALUE)
    conn = db.connect(home)
    try:
        from cats_eye.stored_secrets import Secret

        store.put_stored_secret(conn, Secret("report-token", True, str(env), "REPORT_TOKEN"))
    finally:
        conn.close()
    code, out = run_cli(home, "secrets", "forget", "report-token")
    shown = out + capsys.readouterr().err
    assert code != 0
    assert "the kept copy was not forgotten" in shown
    assert VALUE not in shown
    conn = db.connect(home)
    try:
        assert store.stored_secrets(conn)["report-token"].keep is True
    finally:
        conn.close()
    assert stuck_keyring.stored == {("cats-eye", "secret:report-token"): VALUE}


def test_a_failing_store_is_refused_without_its_text(
    home: Path,
    raising_keyring: RaisingKeyring,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    _asks(monkeypatch, VALUE, VALUE)
    code, out = run_cli(home, "secrets", "keep", "report-token")
    err = capsys.readouterr().err
    assert code == 1 and err.startswith("Not done: ")
    assert VALUE not in out + err
