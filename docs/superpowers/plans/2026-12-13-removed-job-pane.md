# A removed job's pane: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A removed job's pane says "removed" and when, once, in its heading row. It shows Stop only while its run is still going and no other control, and lists its rules under "How it ran".

**Architecture:** The pane document (`dashboard/pane.py`) gains a `removed` field (its words, or null) and shows only the controls a removed job can use. The page (`static/pane.js`, `templates/home.html`) draws from those fields and decides nothing. It hides the On/Off switch, the "Today's run" column when none of its controls is shown, and retitles the rules column.

**Tech Stack:** Python 3.12+, Flask on Waitress, SQLite, plain ES modules, pytest, Playwright for Python (browser tests).

**Spec:** `docs/superpowers/specs/2026-12-13-removed-job-pane-design.md`

## Global Constraints

- The repository is public: tests and docs use made-up jobs only (the test jobs Build, Refresh, Download and so on).
- Tests must pass on macOS and Windows, browser tests included.
- Before each commit: `ruff check .`, `ruff format --check .`, `pyright`, `.venv/bin/python -m pytest -q`.
- Schedule rules stay in `src/cats_eye/rules.py`. Nothing here adds or changes a rule. Whether a control can be used is still `rules.request`'s answer.
- The page draws a removed job's pane from fields the document gives, not from guesses (for example, never "no Edit job link means removed").
- Commit messages end with the two lines:
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` and
  `Claude-Session: https://claude.ai/code/session_01FoyCrBVd9BsA8hDFC75A3b`

## Review Focus

1. A job removed while its run is going, whose run then ends. The pane shows Stop only, then on the next redraw no "Today's run" column at all. (Task 1: `test_a_removed_job_still_has_its_pane`; Task 2: `test_a_removed_jobs_run_can_be_stopped_until_it_ends`)
2. A job removed while its pane is open, from another tab or by `jobs load`. The open pane changes to the removed form by itself. (Task 2: `test_a_job_removed_while_its_pane_is_open_says_so_once`)
3. A removed job whose last run failed. "Run again" must not appear. (Task 1: `test_a_removed_job_whose_last_run_failed_has_no_run_again`)
4. A removed job brought back by `jobs load`. Its whole pane comes back, with no "removed". (Task 1: `test_a_job_brought_back_has_its_whole_pane_again`)
5. Going from a removed job's pane to another job's pane on the same page. The switch, the column and "How it starts" come back. (Task 2: `test_the_next_job_after_a_removed_one_has_its_whole_pane`)

---

### Task 1: The pane document says a removed job is removed, and offers only Stop

**Files:**
- Modify: `src/cats_eye/store.py` (add `removed_at`, next to `get_job`)
- Modify: `src/cats_eye/dashboard/pane.py`
- Modify: `tests/cli_helpers.py` (add `removed`)
- Test: `tests/test_dashboard_pane.py`

**Interfaces:**
- Produces: `store.removed_at(conn: sqlite3.Connection, key: str) -> datetime | None`: the job's `removed_at` column. None for a job that is not removed, or no such job.
- Produces: the pane document's new field `"removed": str | None`. It is `"removed Tue Dec 8, 9:30 AM"` (`day.REMOVED`, a space, then `clock.show(removed_at, tz)`) for a removed job, and None for a job that exists. If a removed job has no `removed_at`, it is `day.REMOVED` alone.
- Produces: for a removed job, `controls[kind]["shown"]` is False for `run_now`, `rerun`, `skip`, `move`, `on` and `off`. `controls["stop"]["shown"]` is True exactly when the rules accept a stop (`off` is None), and then `off` is None.
- Produces (test helper): `tests.cli_helpers.removed(conn: sqlite3.Connection, key: str, now: datetime) -> None`. The job is removed in the database as a jobs file without it would leave it. `store.load_state` at `now`, the same state without the key, `store.save_state` in a transaction. Its row and runs are kept, and a running run goes on.

- [ ] **Step 1: Write the failing tests** in `tests/test_dashboard_pane.py`. Import `removed` from `tests.cli_helpers`.

```python
def shown(doc):
    """The controls the pane shows."""
    return {name for name, control in doc["controls"].items() if control["shown"]}


def test_a_removed_job_says_when_it_was_removed_and_offers_nothing_to_do(home):
    conn = morning_in_the_database(home)
    removed(conn, "build", local(9, 30))  # Build is done for the day
    doc = pane.document(conn, "build", local(9, 31), LA, live=True)
    assert doc is not None
    assert doc["removed"] == "removed Tue Dec 8, 9:30 AM"
    assert shown(doc) == set()
    assert all(control["off"] is None for control in doc["controls"].values())
    assert doc["rules"][0]["label"] == "When" and doc["runs"]  # what it did stays


def test_a_removed_job_whose_last_run_failed_has_no_run_again(home):
    w = World(job("build", start=at("08:45")), job("hand"), start=local(8))
    w.to(local(8, 50))
    w.finish("build", exit_code=1)  # no retries: failed
    conn = saved(home, w)
    assert shown(pane.document(conn, "build", local(8, 55), LA, live=True)) >= {"rerun"}
    removed(conn, "build", local(8, 55))
    doc = pane.document(conn, "build", local(9), LA, live=True)
    assert doc is not None and shown(doc) == set()


def test_a_job_brought_back_has_its_whole_pane_again(home):
    conn = morning_in_the_database(home)
    removed(conn, "build", local(9, 30))
    before = store.load_state(conn, local(9, 40))
    back = store.get_job(conn, "build")
    assert back is not None
    with db.transaction(conn):
        store.save_state(conn, before, replace(before, jobs={**before.jobs, "build": back}), local(9, 40))
    doc = pane.document(conn, "build", local(9, 41), LA, live=True)
    assert doc is not None and doc["removed"] is None
    assert shown(doc) >= {"run_now", "skip", "move", "stop"}
    assert all("edit" in line for line in doc["rules"])
```

Also extend two existing tests:
- `test_a_removed_job_still_has_its_pane`: add `assert doc["removed"] == "removed Tue Dec 8, 8:50 AM"` and `assert shown(doc) == {"stop"}`. Leave its `stop == {"shown": True, "off": None}` line as is, and replace its `run_now` "off" assertion with `assert doc["controls"]["run_now"] == {"shown": False, "off": None}`.
- `test_the_pane_of_a_job_that_waits_its_turn`: add `assert doc["removed"] is None`.

- [ ] **Step 2: Run the tests and see them fail**

Run: `.venv/bin/python -m pytest tests/test_dashboard_pane.py -q`
Expected: FAIL. `KeyError: 'removed'`, and the removed-job tests fail on the shown set.

- [ ] **Step 3: Add `store.removed_at`** in `src/cats_eye/store.py`. It is one `SELECT removed_at FROM jobs WHERE key = ?` read through `from_text`.

- [ ] **Step 4: Change `pane._document` and `pane._controls`** in `src/cats_eye/dashboard/pane.py`.
- `_document` adds `"removed"` (see Interfaces). It reads `store.removed_at` inside the same `store.one_reading` as everything else, and only when `removed`. Put the words in a small helper `_removed_words(at: datetime | None, tz: tzinfo) -> str`.
- `_controls` gains a keyword `removed: bool`. When it is True, it returns every control not shown, except `stop`, shown when `off["stop"] is None`. When False, it behaves as today.
- Update the module docstring's first paragraph so it says a removed job's pane says when it was removed and offers only Stop, while its run still goes.

- [ ] **Step 5: Add the helper `removed`** in `tests/cli_helpers.py`, as in Interfaces. Then change `test_a_removed_job_still_has_its_pane` to use it in place of its own four lines.

- [ ] **Step 6: Run the tests and see them pass**

Run: `.venv/bin/python -m pytest tests/test_dashboard_pane.py tests/test_dashboard_app.py -q`
Expected: PASS.

- [ ] **Step 7: Run the whole gate, then commit**

Run: `ruff check . && ruff format --check . && pyright && .venv/bin/python -m pytest -q`
Expected: all clean. pytest passes, browser tests included (none look at these fields yet).

```bash
git add src/cats_eye/store.py src/cats_eye/dashboard/pane.py tests/cli_helpers.py tests/test_dashboard_pane.py
git commit -m "feat: a removed job's pane says when it was removed and offers only Stop"
```

---

### Task 2: The page draws a removed job's pane

**Files:**
- Modify: `src/cats_eye/dashboard/templates/home.html`
- Modify: `src/cats_eye/dashboard/static/pane.js`
- Modify: `src/cats_eye/dashboard/static/cats-eye.css`
- Test: `tests/browser/test_act.py`

**Interfaces:**
- Consumes: the pane document's `removed` (str | null) and `controls[kind].shown`, from Task 1. Also `tests.cli_helpers.removed` and `tests.cli_helpers.ended_elsewhere(home, job_key, now)`.
- Produces (element ids the tests use):
  - `#pane-removed`: a `<span class="ce-removed">` in the heading row (`.ce-deth`), just before `#pane-head-act`. Its text is `doc.removed`, and it is hidden when that is null.
  - `#pane-head-act` (the On/Off switch): hidden when `doc.removed` is not null.
  - `#pane-today-col`: the id put on the first `.ce-col` ("Today's run"). Hidden when none of the five controls inside it (`run_now`, `rerun`, `skip`, `move`, `stop`) is shown. While it is hidden, `#pane-cols` has the class `ce-two`.
  - `#pane-rules-title`: the "How it starts" `<h3>`, with `data-starts="How it starts"` and `data-ran="How it ran"`. Its text is `data-ran` when `doc.removed` is not null, else `data-starts`. The words live in the template, as `data-change="Change"` does.

- [ ] **Step 1: Write the failing browser tests** in `tests/browser/test_act.py`. Import `removed` and `ended_elsewhere` from `tests.cli_helpers`, plus `closing`, `db` and `local` as needed. The served morning is 9:30 on Tue Dec 8: Build is done and Refresh has been running since 8:45.

```python
def test_a_job_removed_while_its_pane_is_open_says_so_once(served, page):
    url, _, home = served
    open_pane(page, url, "build")
    expect(page.locator("#pane-head-act")).to_be_visible()
    with closing(db.connect(home)) as conn:
        removed(conn, "build", local(9, 30))
    expect(page.locator("#pane-removed")).to_have_text("removed Tue Dec 8, 9:30 AM", timeout=10_000)
    expect(page.locator("#pane-head-act")).to_be_hidden()
    expect(page.locator("#pane-today-col")).to_be_hidden()
    expect(page.locator("#pane-cols")).to_have_class(re.compile(r"\bce-two\b"))
    expect(page.locator("#pane-rules-title")).to_have_text("How it ran")
    expect(page.locator("#pane-rules .ce-rule").first).to_be_visible()
    expect(page.locator("#pane-runs li")).to_have_count(1)
    expect(page.locator("#pane").get_by_text(re.compile("there is no job called"))).to_have_count(0)


def test_a_removed_jobs_run_can_be_stopped_until_it_ends(served, page):
    url, _, home = served
    with closing(db.connect(home)) as conn:
        removed(conn, "refresh", local(9, 30))  # its 8:45 run goes on
    open_pane(page, url, "refresh")
    expect(page.locator("#pane-today-col")).to_be_visible()
    expect(page.locator("button[data-control=stop]")).to_be_enabled()
    for kind in ("run_now", "rerun", "skip", "move"):
        expect(page.locator(f"#pane-cols button[data-control={kind}]")).to_be_hidden()
    expect(page.locator("#pane-head-act")).to_be_hidden()
    ended_elsewhere(home, "refresh", local(9, 30))
    expect(page.locator("#pane-today-col")).to_be_hidden(timeout=10_000)


def test_the_next_job_after_a_removed_one_has_its_whole_pane(served, page):
    url, _, home = served
    with closing(db.connect(home)) as conn:
        removed(conn, "build", local(9, 30))
    open_pane(page, url, "build")
    expect(page.locator("#pane-removed")).to_be_visible()
    page.click(".ce-row[data-job=download] .ce-name")
    expect(page.locator("#pane-name")).to_have_text("Download")
    expect(page.locator("#pane-removed")).to_be_hidden()
    expect(page.locator("#pane-head-act")).to_be_visible()
    expect(page.locator("#pane-today-col")).to_be_visible()
    expect(page.locator("#pane-cols")).not_to_have_class(re.compile(r"\bce-two\b"))
    expect(page.locator("#pane-rules-title")).to_have_text("How it starts")
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/browser/test_act.py -q -k "removed"`
Expected: FAIL, because `#pane-removed`, `#pane-today-col` and `#pane-rules-title` do not exist.

- [ ] **Step 3: Change the template** `templates/home.html` as in Interfaces: add `#pane-removed` (with `hidden`), put the id `pane-today-col` on the first column, and add the id and data attributes on the "How it starts" `<h3>`.

- [ ] **Step 4: Change `pane.js`**
- `drawPane`: `#pane-head-act` hidden when `doc.removed !== null`, in place of always shown. A new part `part("removed", doc.removed, drawRemoved)` sets `#pane-removed`'s text and `hidden`, and `#pane-rules-title`'s text.
- `drawControls`: after the loop, hide `#pane-today-col` when no button in it was shown, and toggle `ce-two` on `#pane-cols` to match.
- `sync()` (another job chosen) and `drawMissing`: hide `#pane-removed`. Everything else is drawn again from the next document, because `drawn` is emptied.
- Update the file's header comment in one line: a removed job's pane says so, and shows only what can still be done.

- [ ] **Step 5: Add the CSS** in `cats-eye.css`, next to `.ce-cols`: `.ce-cols.ce-two { grid-template-columns: 1.5fr 1.1fr; }` (the two tracks the rules and runs columns have today), and `.ce-removed { color: var(--ink2); }`.

- [ ] **Step 6: Run the browser tests and see them pass**

Run: `.venv/bin/python -m pytest tests/browser -q`
Expected: PASS, the three new tests and every existing one, including `test_a_removed_job_has_no_edit_job` in `test_edit.py`.

- [ ] **Step 7: Run the whole gate, then commit**

Run: `ruff check . && ruff format --check . && pyright && .venv/bin/python -m pytest -q`
Expected: all clean.

```bash
git add src/cats_eye/dashboard/templates/home.html src/cats_eye/dashboard/static/pane.js src/cats_eye/dashboard/static/cats-eye.css tests/browser/test_act.py
git commit -m "feat: a removed job's pane says removed once and hides what it cannot do"
```

---

### After both tasks

- Windows: run the whole suite on hoonypc (Python 3.13 and 3.12, browser tests included), and run the browser tests five times to catch flakiness, as for PR #10.
- Then the pull request, a quick `/code-review`, and `/crosscheck:review <PR#>` as the owner's rules ask for a pull request with code that runs.
