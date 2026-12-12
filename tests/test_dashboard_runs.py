import pathlib

import pytest

from cats_eye import db, paths, store
from cats_eye.dashboard.app import OUTPUT_SHOWN_BYTES
from tests.cli_helpers import morning_in_the_database
from tests.dash_helpers import client_for


def a_run_with_output(home, data: bytes | None):
    """The morning, with Build's try given that output file (None: no file). Its run id."""
    conn = morning_in_the_database(home)
    run = store.recent_runs(conn, "build", 1)[0]
    (attempt,) = store.tries(conn, run.id)
    if data is not None:
        path = home / attempt.output
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return run.id


def running_now(home, run_id):
    """The run is running, on its one try."""
    conn = db.connect(home)
    conn.execute("UPDATE runs SET state = 'running', ended_at = NULL WHERE id = ?", (run_id,))
    conn.execute(
        "UPDATE tries SET result = NULL, ended_at = NULL, exit_code = NULL WHERE run_id = ?",
        (run_id,),
    )
    conn.commit()
    conn.close()


def page(home, run_id):
    return client_for(home).get(f"/runs/{run_id}").get_data(as_text=True)


def test_the_output_is_shown_as_text(home):
    run_id = a_run_with_output(home, b"loaded 3 rows\n<script>alert(1)</script>\n")
    body = client_for(home).get(f"/runs/{run_id}").get_data(as_text=True)
    assert "loaded 3 rows" in body and "succeeded" in body and "Build" in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body and "<script>alert(1)" not in body


def test_the_page_shows_when_the_run_was_due_started_and_ended(home):
    body = page(home, a_run_with_output(home, b"x\n"))
    assert "Due" in body and "Started" in body and "Ended" in body
    assert "5:30" in body and "6:12" in body
    assert "Try 1" in body
    assert 'href="/#job=build"' in body


def test_only_the_end_of_a_very_large_output_is_shown(home):
    run_id = a_run_with_output(home, b"A" * 300_000 + b"the last line\n")
    body = client_for(home).get(f"/runs/{run_id}").get_data(as_text=True)
    assert "Showing the end of the output (the last 200 KB)." in body
    assert "the last line" in body and body.count("A") < 250_000


def test_output_that_is_not_utf8_is_still_shown(home):
    run_id = a_run_with_output(home, b"caf\xe9 ok\n")
    answer = client_for(home).get(f"/runs/{run_id}")
    assert answer.status_code == 200 and "caf� ok" in answer.get_data(as_text=True)


def test_a_try_that_printed_nothing_says_so(home):
    body = page(home, a_run_with_output(home, b""))
    assert (
        "This try printed nothing. A job that writes to its own log file prints nothing here."
        in body
    )


def test_a_try_with_no_file_says_so(home):
    body = page(home, a_run_with_output(home, None))
    assert "No output is kept for this try." in body
    assert "Showing the end" not in body


def test_a_short_output_does_not_say_it_was_cut(home):
    assert "Showing the end" not in page(home, a_run_with_output(home, b"short\n"))


def test_a_failed_try_shows_its_exit_code(home):
    run_id = a_run_with_output(home, b"boom\n")
    conn = db.connect(home)
    conn.execute("UPDATE tries SET result = 'failed', exit_code = 7 WHERE run_id = ?", (run_id,))
    conn.commit()
    conn.close()
    body = page(home, run_id)
    assert "failed" in body and "exit code 7" in body


def a_try_line(body: str, number: int = 1) -> str:
    """The line under "Try <number>": its times, its result and its exit code."""
    after = body.split(f"<h2>Try {number}</h2>", 1)[1]
    return after.split("<p>", 1)[1].split("</p>", 1)[0]


def test_a_succeeded_try_shows_its_exit_code(home):
    body = page(home, a_run_with_output(home, b"done\n"))  # `saved` wrote exit code 0
    assert a_try_line(body).endswith(": succeeded (exit code 0)")


def test_a_not_yet_try_shows_its_exit_code(home):
    run_id = a_run_with_output(home, b"not there yet\n")
    conn = db.connect(home)
    conn.execute("UPDATE tries SET result = 'not_yet', exit_code = 75 WHERE run_id = ?", (run_id,))
    conn.commit()
    conn.close()
    assert a_try_line(page(home, run_id)).endswith(": not yet (exit code 75)")


def test_a_try_still_running_shows_no_exit_code(home):
    run_id = a_run_with_output(home, b"working\n")
    running_now(home, run_id)
    assert a_try_line(page(home, run_id)).endswith(" AM: running")


@pytest.mark.parametrize("data", [b"", None], ids=["empty file", "no file yet"])
def test_a_running_try_with_no_output_yet_says_nothing_printed_yet(home, data):
    run_id = a_run_with_output(home, data)
    running_now(home, run_id)
    body = page(home, run_id)
    assert "Nothing printed yet." in body
    assert "This try printed nothing" not in body and "No output is kept" not in body


def test_a_running_try_that_printed_shows_it(home):
    run_id = a_run_with_output(home, b"halfway\n")
    running_now(home, run_id)
    body = page(home, run_id)
    assert "halfway" in body and "Nothing printed yet." not in body


def test_an_output_path_outside_the_output_folder_is_not_read(home):
    run_id = a_run_with_output(home, b"fine\n")
    (home / "secret.txt").write_text("TOP SECRET")
    for outside in ("../cats-eye.db", "secret.txt", "output/../secret.txt"):
        conn = db.connect(home)
        conn.execute("UPDATE tries SET output = ? WHERE run_id = ?", (outside, run_id))
        conn.commit()
        conn.close()
        body = page(home, run_id)
        assert "No output is kept for this try." in body
        assert "TOP SECRET" not in body


def test_a_link_that_leads_out_of_the_output_folder_is_not_read(home):
    run_id = a_run_with_output(home, b"fine\n")
    outside = home / "secret.txt"
    outside.write_text("TOP SECRET")
    link = home / "output" / "link.txt"
    try:
        link.symlink_to(outside)
    except OSError:  # Windows without the right to make links
        pytest.skip("links cannot be made here")
    conn = db.connect(home)
    conn.execute("UPDATE tries SET output = 'output/link.txt' WHERE run_id = ?", (run_id,))
    conn.commit()
    conn.close()
    assert "TOP SECRET" not in page(home, run_id)


def test_a_run_whose_job_was_removed_still_shows(home):
    run_id = a_run_with_output(home, b"kept\n")
    conn = db.connect(home)
    conn.execute("UPDATE jobs SET removed_at = '2026-12-08T17:00:00Z' WHERE key = 'build'")
    conn.commit()
    conn.close()
    assert "kept" in page(home, run_id) and "Build" in page(home, run_id)


def test_a_run_whose_job_is_gone_from_the_database_uses_the_key(home):
    run_id = a_run_with_output(home, b"kept\n")
    conn = db.connect(home)
    conn.execute("DELETE FROM jobs WHERE key = 'build'")
    conn.commit()
    conn.close()
    body = page(home, run_id)
    assert "kept" in body and "build" in body


def test_an_unknown_run_is_not_found(home):
    morning_in_the_database(home)
    assert client_for(home).get("/runs/99999").status_code == 404


def test_a_failed_try_with_no_exit_code_says_so(home):
    run_id = a_run_with_output(home, b"x\n")
    conn = db.connect(home)
    conn.execute("UPDATE tries SET result = 'failed', exit_code = NULL WHERE run_id = ?", (run_id,))
    conn.commit()
    conn.close()
    assert "no exit code" in page(home, run_id)


def test_a_try_cut_off_on_an_interrupted_run_says_interrupted(home):
    run_id = a_run_with_output(home, b"x\n")
    conn = db.connect(home)
    conn.execute("UPDATE runs SET state = 'interrupted' WHERE id = ?", (run_id,))
    conn.execute("UPDATE tries SET result = NULL, ended_at = NULL WHERE run_id = ?", (run_id,))
    conn.commit()
    conn.close()
    body = page(home, run_id)
    assert "AM: interrupted" in body and "AM: running" not in body


def test_a_cut_off_try_is_interrupted_and_the_one_running_now_is_running(home):
    run_id = a_run_with_output(home, b"x\n")
    conn = db.connect(home)
    conn.execute("UPDATE runs SET state = 'running' WHERE id = ?", (run_id,))
    conn.execute("UPDATE tries SET result = NULL, ended_at = NULL WHERE run_id = ?", (run_id,))
    first = store.tries(conn, run_id)[0]
    store.add_try(conn, run_id, 2, first.started_at, f"output/{run_id}/try-2.log")
    conn.close()
    body = page(home, run_id)
    assert "AM: interrupted" in body and "AM: running" in body


def test_an_output_of_exactly_the_shown_size_is_not_cut(home):
    body = page(home, a_run_with_output(home, b"A" * (OUTPUT_SHOWN_BYTES - 5) + b"last\n"))
    assert "last" in body
    assert "Showing the end" not in body


def test_output_that_cannot_be_read_says_so(home, monkeypatch):
    run_id = a_run_with_output(home, b"fine\n")
    opened = pathlib.Path.open

    def refuse(self, *args, **kwargs):
        if self.name.startswith("try-"):
            raise PermissionError("secret detail of the error")
        return opened(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "open", refuse)
    body = page(home, run_id)
    assert "The output of this try could not be read." in body
    assert "No output is kept" not in body
    log = (paths.logs_dir(home) / "dashboard.log").read_text(encoding="utf-8")
    assert f"run {run_id}: its output could not be read (PermissionError)" in log
    assert "secret detail" not in log
