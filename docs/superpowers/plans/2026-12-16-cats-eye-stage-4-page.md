# cats-eye stage 4, pull request B: the page — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The dashboard can set up, test and remove database connections, and its job form can make and change a SQL export and a query check, so the page no longer refuses jobs that run SQL.

**Architecture:** Pull request A (#14, #15) built the engine: `connections.py` (the definition, `preview`/`change`, `describe`, `used_by`), `sql_launch.test` (the SQL program's Test), the jobs-file shape (`sql = {connection, query, folder, file}`, `waits_for = {connection, query, every, up_to, then}`) and doctor's lines. B only adds the page. Connection changes follow the stored-secrets pattern: routes of their own that call `connections.preview`/`connections.change` directly, through the dialog's `routes` option. The job form builds the same jobs-file entry the rules already read. The server-side refusal of SQL jobs goes.

**Tech Stack:** Python 3.12+, Flask on waitress, plain ES modules (no build step), pytest, Playwright (Chromium in `.browsers`) for the browser tests.

**Spec:** `docs/superpowers/specs/2026-12-16-cats-eye-stage-4-sql-design.md` (sections 5.8, 5.9, 5.3's "the page says that a query is for reading"), with `docs/superpowers/specs/2026-12-16-cats-eye-oracle-thick-mode-design.md` (the thick-mode and client-folder fields). The PR #14 CrossCheck items deferred to B: #12 (the job pane's lines for SQL jobs) and #26 (the form's query check).

## Global Constraints

- The repository is public: tests and examples use made-up names only (`warehouse`, `report_user`, `warehouse-password`, `WH`, `orders_{date}.csv`, `db.example.com`).
- Every process starts as `python -m cats_eye`; no `[project.scripts]`; no new dependency.
- The dashboard never imports SQLAlchemy at module level (spec 5.2). `connections._check_url` imports it inside the function, which is allowed.
- A password value never appears in an answer, a page, a log line or the requests table. A connection holds only its stored secret's *name*.
- No row of data is ever shown on the page. Test connects and signs in; it runs no query of the owner's.
- Every change says what it will do before it does it (the dialog's preview, then "Do it").
- Every word on the page is the page's (template) or the dashboard's; JavaScript draws text only through `make` (`dom.js`) or `textContent`, never `innerHTML`.
- Test answers within 30 seconds (`sql_launch.test`'s `within_s=30.0`); the page waits `LONG_WAIT_MS` (120 s) for it, as for the mail test.
- Before each commit: `ruff check .`, `ruff format --check .`, `pyright`, `.venv/bin/python -m pytest -q`. Tests must pass on macOS and Windows: build paths with `tmp_path`/`os.path.join`, never a hard-coded `C:\`.
- Browser test modules start with `pytest.importorskip("playwright")`, as the existing ones do.

## Review Focus

1. **A job naming a connection that is not set up here** (loaded from a jobs file, or its connection removed on another PC's copy): the form must keep the name, show it as not set up, and refuse to save with the sentence, leaving the job as it was. Tests: Task 4 (API), Task 5 (browser).
2. **A query kept exactly as pasted:** line breaks, quotes, `%`, a trailing `;`, non-ASCII letters all survive page → job → form unchanged. Test: Task 5.
3. **A kind switched in the connection editor after typing another kind's fields:** only the chosen kind's fields are sent (a stale TNS name would be refused as "tns is not used by a PostgreSQL connection"). Test: Task 2.
4. **A port typed as text** (`15x`, `1 521`, `-1`): refused in the dialog with the module's sentence, never a 400 or "Something went wrong". Test: Task 1.
5. **A command job with stored secrets switched to a SQL export:** saved with no command, folder or secrets, rather than refused for its old secrets. Test: Task 5.

---

### Task 1: The connections' routes and the settings document

**Files:**
- Create: `src/cats_eye/dashboard/databases.py`
- Modify: `src/cats_eye/connections.py` (one constant)
- Modify: `src/cats_eye/dashboard/app.py` (settings document, three routes)
- Test: `tests/test_dashboard_connections.py` (new)

**Interfaces:**
- Consumes: `connections.Connection`, `Act`, `Refused`, `KINDS`, `preview(conn, act) -> list[str]`, `change(conn, act) -> list[str]`, `describe(c) -> str`, `to_spec(c) -> dict`, `used_by(conn, name, jobs) -> list[tuple[str, str]]`; `sql_launch.test(home, name) -> tuple[bool, str]`; `store.connections(conn) -> dict[str, Connection]`.
- Produces:
  - `connections.BAD_PORT = "the port must be a whole number from 1 to 65535"`, used by `_check` in place of its inline text.
  - `databases.NOT_A_CONNECTION_CHANGE = "That is not a database connection change."`
  - `class databases.NotAChange(Exception)`
  - `databases.document(conn: sqlite3.Connection, defined: Mapping[str, Connection], jobs: Iterable[Job]) -> list[dict[str, Any]]`: one dict per connection, in `defined`'s order: `{"name": str, "kind": str, "description": describe(c), "password": c.password (str | None), "used_by": ["Orders export (export)", "Report (check)"], "fields": to_spec(c)}`. `used_by` words are `f"{job} ({how})"` from `connections.used_by`, as `connections list` prints them.
  - `databases.read_act(body: object) -> connections.Act`: raises `NotAChange` for a body of the wrong shape, `connections.Refused(BAD_PORT)` for a port typed as text that is not digits.
  - `databases.tested_line(name: str, sentence: str) -> str`: `f"{name}: {sentence[:1].upper()}{sentence[1:]}."` (not named `test_…`, so a test module importing it does not collect it).
  - `GET /api/settings` gains `"connections": databases.document(...)`, computed inside the existing `store.one_reading` block.
  - `POST /api/settings/connections/preview` → `{"refusal": str | None, "lines": list[str]}`.
  - `POST /api/settings/connections` → `{"outcome": "done" | "refused", "lines": list[str]}`; a refusal's line is `f"Not done: {refused}."`.
  - `POST /api/settings/connections/test`, body `{"name": str}` → `{"ok": bool, "lines": [tested_line(name, sentence)]}`.
  - Any of the three with a body of the wrong shape → 400 `{"error": NOT_A_CONNECTION_CHANGE}`.

`read_act` rules (the page sends every field as text as typed, or null):
- The body is a dict whose keys are within `act, name, kind, user, password, server, port, database, tns, tns_folder, url, thick, client_folder`; `act` is `"add"`, `"change"` or `"remove"`; `name` is text.
- `remove` makes `Act("remove", Connection(name, KINDS[0]))`, as the CLI does; other keys are ignored.
- `add`/`change` need `kind` as text; each text field is text or null; `thick` is `true`, `false` or null (false is kept as None); `port` is null, an int (not a bool), or text: blank text is None, digits (after strip) are their int, anything else raises `Refused(BAD_PORT)`.

- [ ] **Step 1: Write the failing tests** in `tests/test_dashboard_connections.py`, using `tests.dash_helpers` (`client_for`, `post`, `ORIGIN`), `tests.cli_helpers.saved`/`morning_in_the_database`, `tests.builders` (`job`, `World`, `local`, `LA`) and the `fake_keyring` fixture. A helper stores the secret `warehouse-password` with `stored_secrets.change(conn, stored_secrets.Act("set", "warehouse-password", "pw-123", None, None))`.

```python
WAREHOUSE = {"act": "add", "name": "warehouse", "kind": "oracle", "tns": "WH",
             "user": "report_user", "password": "warehouse-password"}

def test_a_connection_is_added_after_its_preview(home, fake_keyring):
    # preview, then change; nothing written by the preview
    assert post(client, "/api/settings/connections/preview", WAREHOUSE).get_json() == {
        "refusal": None, "lines": ["warehouse will be added: Oracle, TNS name WH, as report_user."]}
    assert store.connections(conn) == {}            # after the preview
    assert post(client, "/api/settings/connections", WAREHOUSE).get_json() == {
        "outcome": "done", "lines": ["warehouse is added."]}
    assert store.connections(conn)["warehouse"] == Connection(
        "warehouse", "oracle", user="report_user", password="warehouse-password", tns="WH")

def test_the_settings_document_lists_each_connection_and_who_uses_it(home, fake_keyring, tmp_path):
    # stored: warehouse (thick, client folder str(tmp_path)); jobs "orders" (sql=SqlExport("warehouse", ...),
    # command="", folder="") and "report" (waits_for=Check("", connection="warehouse", query="select 1"))
    assert doc["connections"] == [{
        "name": "warehouse", "kind": "oracle",
        "description": f"Oracle, TNS name WH, thick mode (client {tmp_path}), as report_user",
        "password": "warehouse-password",
        "used_by": ["Orders (export)", "Report (check)"],
        "fields": {"kind": "oracle", "user": "report_user", "password": "warehouse-password",
                   "tns": "WH", "thick": True, "client_folder": str(tmp_path)}}]
    assert "pw-123" not in response.get_data(as_text=True)

def test_a_connection_a_job_uses_cannot_be_removed(home, fake_keyring): ...
    # preview → {"refusal": '"warehouse" is used by Orders; change that job first', "lines": []}
    # change  → {"outcome": "refused", "lines": ['Not done: "warehouse" is used by Orders; change that job first.']}

@pytest.mark.parametrize("port", ["15x", "1 521", "-1", "1.5"])
def test_a_port_typed_as_text_is_refused_in_words(home, fake_keyring, port):
    body = {**WAREHOUSE, "kind": "postgresql", "tns": None, "server": "db.example.com",
            "database": "reports", "port": port}
    assert post(client, "/api/settings/connections/preview", body).get_json() == {
        "refusal": "the port must be a whole number from 1 to 65535", "lines": []}
    assert post(client, "/api/settings/connections", body).get_json()["outcome"] == "refused"

def test_a_port_typed_as_digits_or_left_blank_is_read(home, fake_keyring):
    # " 5433 " → port 5433 in the line "…, db.example.com:5433/reports, …"; "" → None, line shows 5432

@pytest.mark.parametrize("body", [
    [], {"act": "rename", "name": "warehouse"}, {"act": "add", "name": 5},
    {**WAREHOUSE, "user": 5}, {**WAREHOUSE, "thick": "yes"}, {**WAREHOUSE, "port": True},
    {**WAREHOUSE, "value": "pw-123"}, {**WAREHOUSE, "kind": None}])
def test_a_body_of_the_wrong_shape_is_not_a_change(home, fake_keyring, body):
    for route in ("/api/settings/connections/preview", "/api/settings/connections"):
        answer = post(client, route, body)
        assert answer.status_code == 400
        assert answer.get_json() == {"error": "That is not a database connection change."}

def test_test_answers_with_the_sql_programs_sentence(home, monkeypatch):
    # monkeypatch.setattr(sql_launch, "test", stand_in) recording (home, name),
    # returning (True, 'connected to "warehouse" as report_user in 1.2 s')
    assert post(client, "/api/settings/connections/test", {"name": "warehouse"}).get_json() == {
        "ok": True, "lines": ['warehouse: Connected to "warehouse" as report_user in 1.2 s.']}

def test_test_reaches_a_real_sqlite_database(home, tmp_path):
    # a real file made with sqlite3.connect(tmp_path / "local.db"); Connection("local", "sqlite",
    # database=str(tmp_path / "local.db")) put with store.put_connection
    answer = post(client, "/api/settings/connections/test", {"name": "local"}).get_json()
    assert answer["ok"] is True
    assert re.fullmatch(r'local: Connected to "local" in \d+\.\d s\.', answer["lines"][0])

@pytest.mark.parametrize("body", [[], {}, {"name": 5}])
def test_test_wants_a_name(home, body):  # 400 NOT_A_CONNECTION_CHANGE

def test_the_connection_routes_need_the_token(home):
    # each POST route without the token header → 403, as test_the_settings_routes_need_the_token does
```

- [ ] **Step 2: Run them to see them fail**

Run: `.venv/bin/python -m pytest tests/test_dashboard_connections.py -q`
Expected: FAIL (404s on the new routes, no `"connections"` key, no module `databases`).

- [ ] **Step 3: Add `BAD_PORT` to `connections.py`**, used in `_check`; write `databases.py` with `document`, `read_act`, `tested_line`; add the routes to `app.py` beside the stored-secret routes, each opening and closing its own `db.connect(home)` as they do. The Test route calls `sql_launch.test(home, name)` through the module (`from cats_eye import sql_launch`), so the test's stand-in is the one called, and logs nothing.

- [ ] **Step 4: Run the tests to see them pass**

Run: `.venv/bin/python -m pytest tests/test_dashboard_connections.py tests/test_connections.py tests/test_dashboard_settings.py -q`
Expected: PASS.

- [ ] **Step 5: Gate and commit**

Run ruff, format, pyright and the whole suite (Global Constraints), then:

```bash
git add src/cats_eye/connections.py src/cats_eye/dashboard/databases.py src/cats_eye/dashboard/app.py tests/test_dashboard_connections.py
git commit -m "feat: the dashboard's routes for database connections, and Test"
```

---

### Task 2: The Database connections section of the settings page

**Files:**
- Modify: `src/cats_eye/dashboard/templates/settings.html`
- Modify: `src/cats_eye/dashboard/static/settings.js`
- Modify: `src/cats_eye/dashboard/static/cats-eye.css` (only if a rule is needed; reuse `.ce-list`, `.ce-used-by`, `.ce-add`, `.ce-shared-acts`)
- Modify: `tests/browser/conftest.py` (receives `Settings` and `settings_served`, moved unchanged from `tests/browser/test_edit.py`)
- Modify: `tests/browser/test_edit.py` (fixture moved out; `test_the_settings_page` counts 6 sections and names "Database connections")
- Test: `tests/browser/test_sql_page.py` (new)

**Interfaces:**
- Consumes: Task 1's routes and document; the dialog's `ask(title, body, { routes, previewBody })`; `failureWords`; `doc.secrets[].name` for the password list.
- Produces (ids the browser tests use): section `#connections` (after `#secrets`, before `#theme`), titled "Database connections"; table `#connections-list` with rows `tr[data-name=<name>]`, each with a `.ce-conn-where` cell (the description, then `password: the stored secret <name>` or `password: none`, the latter left out for SQLite), a `.ce-used-by` list (`data-unused="No job uses it."`) and buttons `data-act` = `test`, `change`, `remove` labelled Test, Change, Remove; `#connections-none` ("There are no database connections."); `#connections-waiting` ("Testing…"); `#connections-said` (a list) and `#connections-error`. The editor: form `#connection-edit`, fieldset `#connection-parts`, fields `#c-name`, `#c-kind` (options `oracle`, `postgresql`, `mysql`, `sqlite`, `other` shown as Oracle, PostgreSQL, MySQL, SQLite, Other), radios `name="c-oracle-by"` (`tns` checked, `server`), `#c-tns`, `#c-tns-folder`, `#c-server`, `#c-port`, `#c-service`, `#c-database`, `#c-file`, `#c-url`, `#c-user`, select `#c-password` (first option value `""` "none", then each stored secret), checkbox `#c-thick`, `#c-client-folder`, buttons `#c-cancel` and `#c-save` ("Add", or "Save" when changing).

Which fields show and are sent, by *shape* (the kind, with Oracle split by `c-oracle-by`). Every wrapper carries `data-shapes="…"`; `settings.js` hides each wrapper not listing the current shape, and sends only that shape's fields, each `null` when blank (text is sent as typed; `port` as typed text, which Task 1 reads):

| Shape | Sent |
|---|---|
| `oracle-tns` | `tns`, `tns_folder`, `user`, `password`, `thick`, `client_folder` |
| `oracle-server` | `server`, `port`, `database` ← `#c-service`, `user`, `password`, `thick`, `client_folder` |
| `postgresql`, `mysql` | `server`, `port`, `database` ← `#c-database`, `user`, `password` |
| `sqlite` | `database` ← `#c-file` |
| `other` | `url`, `password` |

`thick` is `true` when ticked, else `null`. The port field's placeholder is the kind's port (1521, 5432, 3306). Hints, in the page's words: beside the TNS folder "Leave it empty to use TNS_ADMIN."; beside thick mode "For a database that needs Oracle's network encryption. The client folder is where the Oracle Client is; leave it empty to use PATH."; beside SQLite "The full path of the file. It is opened read-only."; beside Other "A SQLAlchemy URL, without a password."; under the section title "A SQL export or a query check reaches its database through one of these. Its password is a stored secret. A connection a job uses cannot be removed." The Checks section's hint becomes "…They put a test value in the password store, sign in to the mail server and connect to each database connection; no email is sent."

Behaviour:
- Add sends `{act: "add", name, kind, …shape's fields}` through `ask(\`${button.textContent} · ${name}\`, body, { routes: CONNECTION_ROUTES })`; Change opens the editor filled from the row's `fields` (name read-only, shape from `fields.tns` present or not, `database` into the kind's box, `port` as text) and sends `act: "change"`; Remove sends `{act: "remove", name}`. When done: `reload()` draws shared things, secrets and connections again (a connection naming a secret changes the secret's users), and the editor is reset; a Remove or Change done on the row the editor is open on resets it too (as `secretAct` does).
- Test posts `{name}` to `/api/settings/connections/test` with `{ within: LONG_WAIT_MS }`; every Test button is disabled and `#connections-waiting` shown until it answers; `ok` → its line in `#connections-said`, else in `#connections-error`; a failure to ask → `failureWords`.
- `#connection-parts` is enabled in `openPage` with the other sections.

- [ ] **Step 1: Move the fixture.** Move `Settings` and `settings_served` from `tests/browser/test_edit.py` to `tests/browser/conftest.py` unchanged (with their imports). Run `.venv/bin/python -m pytest tests/browser -q` — expected PASS, same count.

- [ ] **Step 2: Write the failing browser tests** in `tests/browser/test_sql_page.py`. The plain helpers come from `tests.browser.test_edit` (`saved_from_the_dialog`, `stored`, `rule_line`, `requests_made`). A local fixture `with_secret(settings_served)` stores `warehouse-password` through `stored_secrets.change` (the fake keyring is autouse).

```python
def test_a_sqlite_connection_is_added_tested_changed_and_removed(settings_served, page, tmp_path):
    # file made with sqlite3; Add: kind SQLite, name "local", #c-file str(file)
    saved_from_the_dialog(page, f"local will be added: SQLite, {file}.", "local is added.")
    row = page.locator("#connections-list tr[data-name=local]")
    expect(row.locator(".ce-used-by li")).to_have_text(["No job uses it."])
    row.get_by_role("button", name="Test").click()
    expect(page.locator("#connections-said li")).to_have_text(re.compile(r'^local: Connected to "local" in \d+\.\d s\.$'))
    row.get_by_role("button", name="Change").click()
    expect(page.locator("#c-name")).to_have_value("local")
    expect(page.locator("#c-name")).to_have_attribute("readonly", "")
    expect(page.locator("#c-file")).to_have_value(str(file))
    row.get_by_role("button", name="Remove").click()
    saved_from_the_dialog(page, "local will be removed.", "local is removed.")
    expect(page.locator("#connections-none")).to_be_visible()

def test_an_oracle_connection_by_tns_name_in_thick_mode(settings_served, with_secret, page, tmp_path):
    # Oracle, TNS name WH, user report_user, password warehouse-password, thick, client str(tmp_path)
    saved_from_the_dialog(page,
        f"warehouse will be added: Oracle, TNS name WH, thick mode (client {tmp_path}), as report_user.",
        "warehouse is added.")
    expect(row.locator(".ce-conn-where")).to_contain_text("password: the stored secret warehouse-password")
    # the secret's row now says it is used by "the database connection warehouse"

def test_fields_of_another_kind_are_not_sent(settings_served, with_secret, page):
    # type #c-tns "WH" under Oracle, then choose PostgreSQL; server db.example.com, database reports,
    # user report_user; record POST bodies to /api/settings/connections/preview
    saved_from_the_dialog(page,
        "warehouse will be added: PostgreSQL, db.example.com:5432/reports, as report_user.",
        "warehouse is added.")
    assert all('"tns"' not in body for body in previews)
    expect(page.locator("#c-tns")).to_be_hidden()   # before Add

def test_a_connection_a_job_uses_cannot_be_removed_on_the_page(settings_served, page, tmp_path):
    # a connection "warehouse" and the morning's "publish" job stored with waits_for a query on it
    # Remove → the dialog's refusal reads '"warehouse" is used by Publish; change that job first'

def test_a_test_that_fails_is_shown_as_a_failure(settings_served, page, tmp_path):
    # SQLite connection to a file that does not exist (stored directly with store.put_connection)
    # Test → #connections-error visible and starting with "local: "; #connections-said hidden
```

Also change `test_the_settings_page` in `test_edit.py`: `to_have_count(6)` and the titles `("Mail", "Shared things", "Stored secrets", "Database connections", "Theme", "Checks")`.

- [ ] **Step 3: Run them to see them fail**

Run: `.venv/bin/python -m pytest tests/browser/test_sql_page.py tests/browser/test_edit.py::test_the_settings_page -q`
Expected: FAIL (no `#connections` section).

- [ ] **Step 4: Write the section** in `settings.html` and the drawing, editor and Test code in `settings.js` (a `CONNECTION_ROUTES = { preview: "/api/settings/connections/preview", send: "/api/settings/connections" }`, a `SHAPES` table as above, `drawConnections`, `resetConnectionEditor`, `openConnectionEditor`, `editedConnection`, `saveConnection`, `testConnection`). Update the file's head comment with a "Database connections:" paragraph in its style.

- [ ] **Step 5: Run the tests to see them pass**

Run: `.venv/bin/python -m pytest tests/browser -q`
Expected: PASS.

- [ ] **Step 6: Gate and commit**

```bash
git add src/cats_eye/dashboard/templates/settings.html src/cats_eye/dashboard/static/settings.js src/cats_eye/dashboard/static/cats-eye.css tests/browser/conftest.py tests/browser/test_edit.py tests/browser/test_sql_page.py
git commit -m "feat: the Database connections section of the settings page, with Test"
```

---

### Task 3: The job pane's lines for a SQL export and a query check (#12)

**Files:**
- Modify: `src/cats_eye/dashboard/pane.py` (`_rules`, `_waits_for`, the Runs line)
- Test: `tests/test_dashboard_pane.py`

**Interfaces:**
- Consumes: `Job.sql: SqlExport | None`, `Check.connection`, `Check.query`.
- Produces: the "Runs" line of a SQL export is `{"label": "Runs", "text": "a SQL export on <connection>", "more": "saved to " + os.path.join(sql.folder, sql.file)}`; a command's line is unchanged. The "Waits for" line of a query check is `"a query on <connection>, asked every <every> for up to <up_to>, then <it is skipped | it runs anyway>"`, with `durations.show` as the command check's line uses. The `edit` links stay `runs` and `check`.

- [ ] **Step 1: Write the failing tests**

```python
def test_the_runs_line_of_a_sql_export(home, tmp_path):
    export = SqlExport("warehouse", "select 1", str(tmp_path), "orders_{date}.csv")
    conn = saved(home, World(job("orders", command="", folder="", sql=export), start=local(8)))
    doc = pane.document(conn, "orders", local(8), LA, live=True)
    assert without_edit([runs_line(doc)]) == [{"label": "Runs", "text": "a SQL export on warehouse",
        "more": f"saved to {os.path.join(str(tmp_path), 'orders_{date}.csv')}"}]

def test_the_waits_for_line_of_a_query_check(home):
    check = Check("", every_s=300, up_to_s=2700, then="skip", connection="warehouse", query="select 1")
    # → "a query on warehouse, asked every 5m for up to 45m, then it is skipped"
```

- [ ] **Step 2: Run them to see them fail**

Run: `.venv/bin/python -m pytest tests/test_dashboard_pane.py -q -k "sql_export or query_check"`
Expected: FAIL (`'the check "", asked every…'`, and a Runs text of `""`).

- [ ] **Step 3: Implement** in `pane.py`: a `_runs_line(job) -> dict[str, str]` used in `_rules`, and the query branch in `_waits_for`.

- [ ] **Step 4: Run** `.venv/bin/python -m pytest tests/test_dashboard_pane.py -q` — expected PASS.

- [ ] **Step 5: Gate and commit**

```bash
git add src/cats_eye/dashboard/pane.py tests/test_dashboard_pane.py
git commit -m "feat: the job pane says what a SQL export and a query check do"
```

---

### Task 4: The job form's server side: connections offered and checked, SQL jobs accepted

**Files:**
- Modify: `src/cats_eye/dashboard/forms.py`
- Modify: `src/cats_eye/dashboard/app.py`
- Test: `tests/test_dashboard_forms.py`
- Modify: `tests/browser/test_edit.py` (delete `test_a_job_that_waits_for_a_query_is_not_changed_by_its_form`; Task 5 replaces it)

**Interfaces:**
- Consumes: `store.connections(conn)`; `sql_files.file_name(pattern, due) -> str`, `sql_files.file_name_problem(pattern) -> str | None`; `model.SECRET_NAME`.
- Produces:
  - `forms.CONNECTION_UNKNOWN = 'the database connection "{name}" is not set up here; add it on the settings page first'`
  - `forms.unknown_connections(entry: Mapping[str, Any], defined: Collection[str]) -> list[str]`: one mistake per connection name the entry's `sql` and `waits_for` give (each only when it is a Mapping) that is text matching `SECRET_NAME` and not `defined`; each name once, in order of name. A name that cannot be one is left for the rules to name, as `unknown_secrets` does.
  - `forms.folder_warning(entry)` also warns for a SQL export: when the entry's `sql` is a Mapping, its `folder` is the one looked at.
  - `forms.file_name_today(pattern: str, now: datetime, tz: tzinfo) -> dict[str, str | None]`: `{"name": None, "problem": <sentence>}` when `file_name_problem` gives one, else `{"name": file_name(pattern, now.astimezone(tz)), "problem": None}`.
  - The form documents (`GET /api/new-job`, `GET /api/jobs/<key>/entry`) gain `"connections": list[str]`, the names set up here, read in `_form_reads` with the shared things and secrets.
  - `GET /api/file-name?pattern=<text>` → `forms.file_name_today(pattern, clock.now(), tz)`.
  - In `app.py`: `SQL_ON_THE_PAGE` and `_runs_sql` are removed, with both of their uses; `_unknown_secrets` becomes `_not_set_up(conn, asked) -> list[str]`: the secrets' mistakes, then the connections' (still only for `save_job`).

- [ ] **Step 1: Write the failing tests.** Replace `SQL_ON_THE_PAGE`, `test_a_job_that_runs_sql_is_not_saved_from_the_page` and `test_a_job_that_would_run_sql_is_not_saved_from_the_page` with these (the `_runs_sql` helper stays, renamed `_make_it_run_sql`). A helper puts `Connection("warehouse", "sqlite", database=str(tmp_path / "w.db"))` with `store.put_connection`.

```python
@pytest.mark.parametrize("how", ["export", "query check"])
def test_a_job_that_runs_sql_is_saved_from_the_page_as_it_came(home, tmp_path, how):
    # warehouse set up; job made to run SQL; the form's document sent back unchanged as `was`
    # with one change (its name) → preview refusal None, request outcome "done",
    # and the stored job is the one before with only its name changed

def test_a_new_sql_export_is_added_from_the_page(home, tmp_path):
    sql = {"connection": "warehouse", "query": "select 1", "folder": str(tmp_path), "file": "orders_{date}.csv"}
    # save({"name": "Orders export", "sql": sql}, key="orders-export", new=True) → "done";
    # stored job.sql == SqlExport("warehouse", "select 1", str(tmp_path), "orders_{date}.csv"), job.command == ""

def test_a_connection_not_set_up_here_is_refused(home, tmp_path):
    entry = {"name": "Orders export", "sql": {**sql, "connection": "gone"},
             "waits_for": {"connection": "gone", "query": "select 1"}}
    mistake = 'the database connection "gone" is not set up here; add it on the settings page first'
    assert post(client, "/api/preview", body).get_json() == {"refusal": mistake, "mistakes": [mistake], "lines": []}
    assert post(client, "/api/requests", body).get_json() == {"outcome": "refused", "lines": [f"Not done: {mistake}."]}

def test_unknown_connections_names_each_once_in_order():
    entry = {"sql": {"connection": "zeta"}, "waits_for": {"connection": "alpha"}}
    assert forms.unknown_connections(entry, {"warehouse"}) == [
        CONNECTION_UNKNOWN.format(name="alpha"), CONNECTION_UNKNOWN.format(name="zeta")]
    assert forms.unknown_connections({"sql": "x", "waits_for": {"connection": "Ware_House"}}, set()) == []

def test_the_folder_warning_looks_at_an_exports_folder(tmp_path):
    missing = str(tmp_path / "missing")
    assert forms.folder_warning({"sql": {"folder": missing}}) == forms.FOLDER_MISSING.format(folder=missing)
    assert forms.folder_warning({"sql": {"folder": str(tmp_path)}}) is None

def test_the_form_documents_offer_the_connections(home, tmp_path):
    # both /api/new-job and /api/jobs/report/entry have "connections": ["warehouse"]

def test_the_file_name_for_today(home):
    # client_for(home) at START; /api/file-name?pattern=orders_{date}.csv
    # → {"name": sql_files.file_name("orders_{date}.csv", START.astimezone(LA)), "problem": None}
    # pattern "orders_{time}.csv" → {"name": None, "problem": "the file name may hold only {date} or {date:FORMAT}"}
```

- [ ] **Step 2: Run them to see them fail**

Run: `.venv/bin/python -m pytest tests/test_dashboard_forms.py -q`
Expected: FAIL (SQL jobs still refused; no `unknown_connections`, no route).

- [ ] **Step 3: Implement** the `forms.py` functions and the `app.py` changes above; update the docstrings that mention the SQL refusal (the `preview` and `send_request` routes, `_form_reads`, `_entry_document`) and the module docstring of `forms.py` ("a job saved from the page may name only secrets and database connections set up here").

- [ ] **Step 4: Run** `.venv/bin/python -m pytest tests/test_dashboard_forms.py tests/test_dashboard_app.py tests/browser/test_edit.py -q` — expected PASS.

- [ ] **Step 5: Gate and commit**

```bash
git add src/cats_eye/dashboard/forms.py src/cats_eye/dashboard/app.py tests/test_dashboard_forms.py tests/browser/test_edit.py
git commit -m "feat: the page saves jobs that run SQL, and refuses a connection not set up here"
```

---

### Task 5: The job form's choices: a SQL export, and a query to wait for (#26)

**Files:**
- Modify: `src/cats_eye/dashboard/templates/job_form.html` (the `runs` and `check` parts)
- Modify: `src/cats_eye/dashboard/static/form.js`
- Test: `tests/browser/test_sql_page.py`

**Interfaces:**
- Consumes: Task 4's `doc.connections` and `GET /api/file-name`; the jobs-file entry shapes `sql = {connection, query, folder, file}` and `waits_for = {connection, query, every?, up_to?, then?}`.
- Produces (ids): in `#runs`, radios `name="runs"` (`command` checked by default, `sql`), each in its own `.ce-choice` so typing in a choice's field chooses it. The command choice holds `#f-command`, `#f-folder`, `#f-secrets` and `#f-secrets-known` (stored secrets are for a command only). The SQL choice holds select `#f-sql-connection`, textarea `#f-sql-query` (rows 6), `#f-sql-folder` (placeholder `C:\exports`), `#f-sql-file` (placeholder `orders_{date}.csv`), `#f-sql-today` (hint), `#f-connections-known` (hint). `#f-env` stays after both choices: values go to either. In `#check`, radios `name="check"` = `none`, `command`, `query`; the query choice holds select `#f-check-connection` and textarea `#f-check-query` (rows 4); `#f-check-every`, `#f-check-up-to` and `check-then` move out of the command choice into a line of their own after the choices, shared by both.

Words, in the page's style:
- SQL choice label: "It saves a query's rows as a CSV file"; then "on the connection", "the query:", "saved in the folder", "as".
- Under the query: "The query is for reading: cats-eye never keeps a change it makes. In the name, {date} is the run's day, as 2026-12-16; {date:%Y%m%d} writes it another way."
- `#f-sql-today`: "Today that is <name>." or "That name cannot be used: <problem>." (empty when the field is empty).
- `#f-connections-known`: "There are no database connections yet. Add them on the settings page." when none, else empty.
- Command check hint: "A command check passes when its command exits with code 0. A SQL export can wait only for a query."
- Query check hint: "It passes when the first value is not empty, zero or NULL; no rows means not yet. It must answer within a minute."
- Both query textareas: class `ce-field ce-wide` (fixed-width already), `spellcheck="false"`, `autocomplete="off"`, `autocapitalize="off"`.

Behaviour in `form.js`:
- `fill(entry)`: `entry.sql` present → choose `sql`, fill its four fields; else `command`. `fillCheck`: `check.query !== undefined` → choose `query`, select its connection, fill the textarea; else `command`. The connection selects list `doc.connections`; a name the entry gives that is not among them gets an option of its own, value the name, text `<name> (not set up here)`, so the name goes back as it came and the server's refusal names it.
- `entryOf()`: `runs` is `sql` → `entry.sql = {connection, query, folder, file}` with the query exactly as the textarea holds it and the folder and file trimmed, and no `command`, `folder` or `secrets`; otherwise as now. `checkOf()`: `query` → `{connection, query}` plus `every`/`up_to`/`then` as for a command.
- `#f-sql-today` is asked from `GET /api/file-name?pattern=…` when the form is filled and on each input in `#f-sql-file`; an answer for a pattern no longer in the box is let go (as `makeKey` does).
- The head comment and the `fillCheck` comment no longer say the server refuses SQL.

- [ ] **Step 1: Write the failing browser tests** in `tests/browser/test_sql_page.py`. A fixture `warehouse(served, tmp_path)` puts `Connection("warehouse", "sqlite", database=str(tmp_path / "w.db"))`. `START`/`LA` come from `tests.dash_helpers`/`tests.builders`.

```python
QUERY = "select 'a;b' as x,\n  100 % 7 as y -- café\nfrom dual;\n"

def test_a_sql_export_is_added_from_the_form(served, warehouse, page, tmp_path):
    # /jobs/new: name "Orders export", choose "It saves a query's rows…", connection warehouse,
    # query QUERY, folder str(tmp_path), file "orders_{date}.csv"
    expect(page.locator("#f-sql-today")).to_have_text(
        f"Today that is {sql_files.file_name('orders_{date}.csv', START.astimezone(LA))}.")
    # Save → dialog → done; stored job:
    assert job.sql == SqlExport("warehouse", QUERY, str(tmp_path), "orders_{date}.csv")
    assert (job.command, job.folder, dict(job.secrets)) == ("", "", {})

def test_a_query_is_kept_exactly_as_pasted(served, warehouse, page, tmp_path):
    # stored("report", {"name": "Report", "sql": {..., "query": QUERY}}); open its form
    expect(page.locator("#f-sql-query")).to_have_value(QUERY)
    # change only the name, save; stored job.sql.query == QUERY

def test_a_query_check_comes_back_as_it_was(served, warehouse, page):
    query = {"connection": "warehouse", "query": QUERY, "every": "10m", "up_to": "1h", "then": "skip"}
    before = stored(home, "report", {"name": "Report", "command": "true", "folder": ".", "waits_for": query})
    # form: radio check=query checked; #f-check-connection "warehouse"; #f-check-query QUERY
    # Save with no change → saved_unchanged(page, home, "report", before)

def test_a_connection_not_set_up_here_is_kept_and_refused(served, page):
    query = {"connection": "gone", "query": "select 1"}
    before = stored(home, "report", {"name": "Report", "command": "true", "folder": ".", "waits_for": query})
    expect(page.locator("#f-check-connection option:checked")).to_have_text("gone (not set up here)")
    # Save → #form-mistakes reads the CONNECTION_UNKNOWN sentence for "gone";
    assert requests_made(home) == 0   # and the job is as before

def test_a_command_job_switched_to_a_sql_export_leaves_its_command_behind(served, warehouse, page, tmp_path):
    # stored "report" with secrets {"REPORT_TOKEN": "report-token"} (secret set up in the fake keyring)
    # choose SQL export, fill it, Save → done; stored job: command "", folder "", secrets {}, sql set

def test_a_sql_export_cannot_wait_for_a_command(served, warehouse, page, tmp_path):
    # SQL export plus a command check → #form-mistakes contains "a SQL export can wait only for a query"
```

- [ ] **Step 2: Run them to see them fail**

Run: `.venv/bin/python -m pytest tests/browser/test_sql_page.py -q -k "form or query or export or connection_not"`
Expected: FAIL (no `runs` radios, no query choice).

- [ ] **Step 3: Write the template parts and the `form.js` changes.**

- [ ] **Step 4: Run the whole browser suite and the form tests**

Run: `.venv/bin/python -m pytest tests/browser tests/test_dashboard_forms.py -q`
Expected: PASS. Existing form tests that typed into `#f-check-every` to choose a command check must still choose it by typing in `#f-check-command` or clicking its radio; fix such a test only by doing what a person would.

- [ ] **Step 5: Gate and commit**

```bash
git add src/cats_eye/dashboard/templates/job_form.html src/cats_eye/dashboard/static/form.js tests/browser/test_sql_page.py
git commit -m "feat: the job form makes and changes a SQL export and a query check"
```

---

## After the branch

- Whole-branch review, then the pull request, then `/crosscheck:review <PR#>` (CLAUDE.md's review process).
- Windows run on hoonypc (bundle into `cats-eye-wintest`, Python 3.13 and 3.12, browser tests skipped there unless Chromium is installed).
- After merge, on workpc (spec section 8): give the morning job its SQL check on the page, schedule one export, and see the CSV written and opened in Excel (spec 7.4: the "could not be replaced" sentence while it is open).
