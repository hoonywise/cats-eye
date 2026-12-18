# cats-eye stage 5: the release, implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Publish cats-eye on GitHub and PyPI with a true known-issues list, a Windows tray icon, a live tab icon, a README, a setup guide and an MIT licence.

**Architecture:** Three pull requests, then the release steps. PR 1 re-checks the 93 stage 1 findings and fixes what the owner approves. PR 2 adds `tray.py` (pure decisions, every platform), `tray_art.py` (the icon's pixels, pure), `tray_win.py` (the Windows calls through `ctypes`), the `tray` commands, two doctor lines and the tab icon. PR 3 adds the documents and package details. The tray reads the database through one new function in `dashboard/day.py` that the home header's code also uses.

**Tech Stack:** Python 3.12+, `ctypes` and `winreg` (standard library), Flask pages with plain JavaScript, pytest with Playwright for the browser tests, hatchling, uv, twine.

**Spec:** `docs/superpowers/specs/2026-12-17-cats-eye-stage-5-release-design.md` (approved 2026-12-17).

## Global Constraints

- Every process starts as `python -m cats_eye` (or the windowless `pythonw.exe -m cats_eye` for the tray). No `[project.scripts]`.
- Runtime dependencies stay pure Python; the tray adds none.
- Nothing from any organization in the repository, the package or the release notes. Examples are made up.
- Tests pass on macOS and Windows. Tests that need a taskbar skip where there is none, such as an SSH session.
- No secrets on screen: the PyPI token is never printed.
- The tray icon never writes to cats-eye's data and never starts or stops cats-eye's parts.
- Schedule rules stay in `rules.py`; the tray and tab add none.
- Before each commit: `ruff check .`, `ruff format --check .`, `pyright`, `.venv/bin/python -m pytest -q`.
- After each task: superpowers:requesting-code-review against this plan; fix Critical and Important before the next task.
- Deferred items go in `docs/deferred.md` in the pull request that defers them.
- Steps that change things outside the PC (push of a release tag, deleting branches, going public, uploading) happen only on the owner's word at that moment.

## Review Focus

- A data folder with spaces, or a drive root such as `D:\`, in the `Run` value: the sign-in command must still parse (test in Task 7).
- The database cannot be opened (locked, newer, missing): the icon turns grey with the reason, keeps running and recovers on the next tick (tests in Tasks 7 and 9).
- The dashboard runs on a port other than the saved one, or is down: double-click opens the port it actually opened, else the saved one (test in Task 7).
- A long job name makes the hover line longer than Windows allows: it is cut, never an error (test in Task 7).
- The README or guide drifts from the real commands: every documented `python -m cats_eye …` line must parse (test in Task 17).

---

## Part A: pull request 1, the re-check (branch `stage-5-recheck`, which already holds the spec)

### Task 1: Sort the 93 stage 1 findings

**Files:** Create `.superpowers/sdd/stage-5-recheck-sort.md` (scratch, gitignored).

- [ ] **Step 1:** Split the stage 1 section of `docs/deferred.md` by its four headings (PR #1: 31, PR #2: 9, PR #3: 40, PR #4: 13) and give each to its own reader, in parallel. Each reader reads the code each finding names as it is today; a finding that names a plan line is traced to the code that plan step became.
- [ ] **Step 2:** Each reader returns, per finding, one line: `PR#<n> #<k> | <pile> | <file:line evidence> | <what goes wrong, in plain words> | <anti-goal broken, or none>`. Piles: `fixed`, `gone`, `real-user`, `real-inside`. Plain words are needed only for `real-user`.
- [ ] **Step 3:** Merge the four results into the scratch file. Check: 93 lines, every line has a pile and evidence.

### Task 2: Confirm every "fixed" and "gone"

- [ ] **Step 1:** Fresh readers get each `fixed` or `gone` finding with only its text and the evidence location, not the first reader's reasoning, and answer `agree` or `disagree` with their own evidence.
- [ ] **Step 2:** A disagreement moves the finding to `real-user` or `real-inside` until Claude reads the code and settles it. Record the settled pile in the scratch file.

### Task 3: The owner's look

- [ ] **Step 1:** Show the owner the `real-user` pile as a list: what goes wrong in plain words, which anti-goal it breaks (if any), and the proposed handling: fix now (anti-goal, or a small fix) or stays listed.
- [ ] **Step 2:** Wait for the owner's go-ahead. Then add one fix task per finding, or per group touching one function, as Task 4a, 4b, … to this plan, each in the test-first shape below.

### Task 4: The fixes (one task each, added after Task 3)

Each fix task: a failing test with made-up jobs that shows the finding, the smallest fix, the four checks, a commit `fix: <finding in plain words> (stage 1 PR#<n> #<k>)`, then the per-task review.

### Task 5: Rewrite the stage 1 section and open pull request 1

**Files:** Modify `docs/deferred.md`.

- [ ] **Step 1:** The stage 1 section keeps only findings that stay open (the `real-user` ones not fixed), each re-worded against today's code with today's `file:line`. Its heading loses ", not re-checked"; the paragraph saying many may no longer apply is replaced by one saying it was re-checked on the date of the commit. The top paragraph's "The stage 1 list at the end was not checked against today's code." is removed.
- [ ] **Step 2:** Commit `docs: the stage 1 findings, re-checked against today's code`.
- [ ] **Step 3:** Push, open pull request 1. Its description lists every finding taken out, grouped by pile, each with its evidence.
- [ ] **Step 4:** `/crosscheck:review <PR#>`, triage with superpowers:receiving-code-review, fix the valid Critical and Important, push. The owner merges.
- [ ] **Step 5:** Branch clean-up, then `git switch main && git pull --ff-only`.

## Part B: pull request 2, the tray and tab icons (branch `stage-5-tray` from main)

### Task 6: One function for the eye and the summary

**Files:** Modify `src/cats_eye/dashboard/day.py`. Test: `tests/test_dashboard_day.py`.

**Interfaces:**
- Produces: `@dataclass(frozen=True) class Glance: eye: str; words: str; summary: str` and `glance(conn: sqlite3.Connection, now: datetime, tz: tzinfo) -> Glance` in `dashboard/day.py`, for today only.

- [ ] **Step 1: Write the failing test** `test_glance_says_what_the_home_header_says`, parametrized over four set-ups built with the existing helpers: scheduler heartbeat stale (`bad`), a failed run today (`bad`), one run running (`busy`), all runs passed (`good`). Assert `(g.eye, g.words, g.summary) == (doc["eye"], doc["eye_words"], doc["summary"])` where `doc = day.document(conn, now, tz)`.
- [ ] **Step 2:** Run `.venv/bin/python -m pytest tests/test_dashboard_day.py -k glance -q`. Expected: FAIL, `glance` not defined.
- [ ] **Step 3: Implement `glance`** inside `store.one_reading(conn)`: load the state, make today's `shown`, count running and waiting with `today.counts`, then call the same `_eye` and `_summary` that `_document` calls, and `_EYE_WORDS`. `_document` keeps calling them; nothing is copied.
- [ ] **Step 4:** Run the test. Expected: PASS.
- [ ] **Step 5:** Four checks, commit `feat: one function says the eye and the summary`.

### Task 7: The tray's decisions

**Files:** Create `src/cats_eye/tray.py`. Test: `tests/test_tray.py` (every platform).

**Interfaces:**
- Consumes: `day.glance`; `dashboard.serving_port`, `dashboard.port_of`, `dashboard.address`, `dashboard.DEFAULT_PORT`; `store.heartbeat(conn, "dashboard")` with `scheduler.heartbeat_is_fresh`; `db.connect`.
- Produces:
  - `TIP_LIMIT = 127`
  - `NOT_SERVING = "The dashboard is not running; the keep-alive starts it within 5 minutes."`
  - `@dataclass(frozen=True) class Shown: look: str; tip: str; address: str` (look is `good`, `busy`, `bad` or `none`)
  - `tip(words: str, summary: str, *, dashboard_running: bool) -> str`
  - `read(home: Path, now: datetime, tz: tzinfo) -> Shown` (never raises)
  - `run_value(python: PurePath, home: PurePath) -> str`
  - `windowless_python(executable: PurePath) -> PurePath` (the `pythonw.exe` beside it)
  - `lock_name(home: PurePath) -> str` and `window_title(home: PurePath) -> str`
  - `class RunKey(Protocol)`: `get() -> str | None`, `set(value: str) -> None`, `delete() -> bool`, `policy_off() -> bool | None`
  - `PLATFORM = sys.platform` and `windows_parts(home: Path) -> WindowsParts`, a frozen dataclass of `key: RunKey`, `showing: Callable[[], bool]`, `close: Callable[[], bool]`, `start: Callable[[Sequence[str]], None]`, `signed: Callable[[PurePath], str | None]` (the Authenticode status word, None when it could not be read). Tests replace both.

- [ ] **Step 1: Write the failing tests:**
  - `test_the_tip_is_the_eye_words_then_the_summary`: `tip("running or waiting", "1 running, all done by about 10:04", dashboard_running=True) == "cats-eye: running or waiting. 1 running, all done by about 10:04"`.
  - `test_the_tip_says_when_the_dashboard_is_not_running`: with `dashboard_running=False` it ends with `NOT_SERVING` and is at most 127 characters.
  - `test_a_long_tip_is_cut_to_127_characters`: a 200-character summary gives exactly 127 characters ending in `…`; with the dashboard down, `NOT_SERVING` stays whole at the end and the summary is what is cut.
  - `test_read_opens_the_port_the_dashboard_opened`: settings `dashboard.port` 2287 and `dashboard.serving_port` 2290 give `address == "http://127.0.0.1:2290"`.
  - `test_read_falls_back_to_the_saved_port`: no serving port, saved 2291 gives `http://127.0.0.1:2291`; neither gives 2287.
  - `test_read_says_the_header_look_and_words`: a failed run today gives `look == "bad"` and a tip starting `"cats-eye: needs attention. "`.
  - `test_read_is_grey_with_the_reason_when_the_database_cannot_open`: a database whose `user_version` is above `db.SCHEMA_VERSION` gives `look == "none"` and a tip starting `"cats-eye: cannot read its data: this database was made by a newer cats-eye"`; once the version is put back, the next `read` gives a coloured look.
  - `test_the_run_value_quotes_a_folder_with_spaces_and_a_drive_root`: `run_value(PureWindowsPath(r"C:\Program Files\Py\pythonw.exe"), PureWindowsPath(r"D:\cats eye")) == r'"C:\Program Files\Py\pythonw.exe" -m cats_eye --home "D:\cats eye" tray'`, and with home `PureWindowsPath("D:/")` the value ends `--home D:\ tray`.
  - `test_the_lock_and_title_follow_the_data_folder_whatever_its_case`: the same folder in two cases gives the same `lock_name`; two folders give two; `lock_name` starts with `Local\cats-eye-tray-`.
- [ ] **Step 2:** Run `.venv/bin/python -m pytest tests/test_tray.py -q`. Expected: FAIL, no module `cats_eye.tray`.
- [ ] **Step 3: Implement `tray.py`.** `run_value` is `subprocess.list2cmdline([...])`, which quotes spaces and doubles a backslash before a closing quote. `lock_name` and `window_title` use the first 16 hex digits of SHA-256 of the lower-cased folder text. `read` catches every `Exception` and turns it into the grey look, with `logs.where(error)` as the reason; when the database cannot be read, the address is `address(DEFAULT_PORT)`. `windows_parts` imports `tray_win` inside the function, so other platforms never import it.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Four checks, commit `feat: what the tray icon shows and how it starts at sign-in`.

### Task 8: The icon's pixels

**Files:** Create `src/cats_eye/tray_art.py`. Test: `tests/test_tray_art.py` (every platform).

**Interfaces:**
- Produces: `pixels(look: str, size: int) -> bytes`, `size * size * 4` bytes of top-down BGRA.
- The colours copy the header's: good `#0aac23`, busy `#fbb315`, bad `#dc3c3d`, none `#666666`, pupil `#0b0b0b`. The pupils copy the header's: good a slit, busy a small round pupil, bad a large round pupil with a ring outside the eye, none no pupil.

- [ ] **Step 1: Write the failing tests:**
  - `test_each_look_has_its_body_colour_and_a_clear_corner` (sizes 16 and 32).
  - `test_the_centre_is_the_pupil_except_when_grey`.
  - `test_the_slit_is_narrower_than_the_busy_pupil_which_is_smaller_than_the_bad_one`: count dark pixels on the middle row.
  - `test_only_the_bad_look_has_a_ring`: a pixel just outside the eye body is opaque for `bad` and clear for the others.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Implement `pixels`** in pure Python: each pixel's centre tested against the shapes' ellipses, an eye body 17/28 as tall as wide, as in `eye.svg`. Edge smoothing is the builder's choice.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5:** Four checks, commit `feat: the tray icon's eye in the header's four looks`.

### Task 9: The Windows tray

**Files:** Create `src/cats_eye/tray_win.py`. Test: `tests/test_tray_win.py` (Windows only).

**Interfaces:**
- Consumes: `tray.read`, `tray.lock_name`, `tray.window_title`, `tray.RunKey`, `tray_art.pixels`, `logs.setup(home, "tray")`.
- Produces:
  - `show(home: Path, clock: Clock, tz: tzinfo, *, windowless: bool) -> int`, which blocks until closed and returns 0. A second call for the same folder in the same session prints `The tray icon is already showing in this session.` and returns 0.
  - `showing(home: Path) -> bool`
  - `close(home: Path) -> bool`, which asks a showing icon to close and waits up to 5 s for it
  - `taskbar_present() -> bool`
  - `class WindowsRunKey`, implementing `tray.RunKey` on `HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Run`, with value name `"cats-eye"` unless given another. `policy_off` reads `DisableCurrentUserRun` under `Software\Microsoft\Windows\CurrentVersion\Policies\Explorer` in HKCU, then HKLM. It returns True when either is 1, None when neither can be read, else False.
- The window class name is `"cats-eye-tray"`.

- [ ] **Step 1: Write the failing tests** (`pytest.mark.skipif(sys.platform != "win32")`; the icon tests also skip unless `taskbar_present()`):
  - `test_the_run_key_sets_reads_and_deletes_its_value`: name `cats-eye-test-<uuid4>`, removed in a `finally`.
  - `test_policy_off_answers_without_error`: the answer is True, False or None.
  - `test_an_icon_shows_and_closes`: start `[sys.executable, "-m", "cats_eye", "--home", tmp, "tray"]`; `showing(tmp)` turns True within 10 s; `close(tmp)` is True; the process exits 0 within 10 s.
  - `test_a_second_icon_says_one_is_showing`.
  - `test_the_icon_stays_up_when_the_database_cannot_open`: a data folder whose database is newer; the icon still shows, and the tray log names the reason.
- [ ] **Step 2:** Run on hoonypc over SSH in the test clone. Expected: FAIL. The icon tests are skipped there, with no taskbar.
- [ ] **Step 3: Implement `tray_win.py`** with `ctypes`:
  - A named mutex (`lock_name`) for one icon per folder per session.
  - A hidden top-level window of class `cats-eye-tray`, titled `window_title(home)`. It is not a message-only window, so it receives `TaskbarCreated`.
  - `Shell_NotifyIconW` with the classic callback.
  - A 5 s `SetTimer` that calls `tray.read` and updates the icon and tip.
  - Each look's icon is made once from `tray_art.pixels`, at the small icon size, with `CreateIconIndirect`.
  - Double-click, or the default menu item "Open dashboard", opens `webbrowser.open(shown.address)`. "Close the tray icon" closes it.
  - `NIM_ADD` is tried again on every tick, and on `TaskbarCreated`, until it works, since the taskbar may not be ready at sign-in.
  - When `windowless` is False, it hides its console first (`GetConsoleWindow`, then `ShowWindow` with `SW_HIDE`).
  - Errors go to the `tray` log.
- [ ] **Step 3b:** Run `python -m cats_eye --home <scratch folder> tray` on hoonypc over SSH. It must not hang: with no taskbar it keeps trying. Then `close` ends it.
- [ ] **Step 4:** Run the tests on hoonypc. Expected: PASS, with the icon tests skipped.
- [ ] **Step 5:** Four checks on the Mac, commit `feat: the tray icon on Windows`.

### Task 10: The tray commands and `restart`

**Files:** Modify `src/cats_eye/cli.py`. Test: `tests/test_cli_tray.py` (every platform, with `tray.PLATFORM` and `tray.windows_parts` replaced by fakes).

**Interfaces:**
- Consumes: `tray.windows_parts`, `tray.run_value`, `tray.windowless_python`, `tray_win.show`, `proc.spawn_detached`.
- Produces: the commands `tray`, `tray on`, `tray off` and `restart tray`, and `restart all` including the icon.

- [ ] **Step 1: Write the failing tests:**
  - `test_tray_says_it_is_windows_only_elsewhere`: `PLATFORM = "darwin"`; each of `tray`, `tray on`, `tray off` and `restart tray` prints `The tray icon is Windows only.` and returns 1.
  - `test_tray_on_writes_the_windowless_python_and_starts_the_icon`: `signed` returns `"Valid"`. The key holds `run_value(windowless_python(executable), home)`, and `start` gets `[pythonw, "-m", "cats_eye", "--home", str(home), "tray"]`. The output shows the value.
  - `test_tray_on_uses_python_when_pythonw_is_missing_or_not_signed`: `signed` returns `"NotSigned"`, then None. The value names `sys.executable`, and the output says `pythonw.exe is missing or not signed, so the tray starts through python.exe and hides its window.`
  - `test_tray_on_does_not_start_a_second_icon`: `showing` is True, so `start` is not called. It prints `The tray icon is already showing.`
  - `test_tray_off_removes_the_value_and_closes_the_icon`.
  - `test_restart_tray_closes_and_starts_the_icon_again`: it starts with the Python named in the `Run` value, else as `tray on` would choose.
  - `test_restart_tray_with_no_icon_is_refused`: prints `Not done: no tray icon is showing in this session. Start it with: python -m cats_eye tray` and returns 1.
  - `test_restart_all_restarts_a_showing_icon_and_says_nothing_of_a_missing_one`.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - `tray` takes an optional positional argument, `on` or `off`.
  - `restart` gains the choice `tray`. `restart all` gives the largest of the scheduler, dashboard and tray codes, the tray's being 0 when none is showing.
  - Showing the icon calls `tray_win.show(..., windowless=Path(sys.executable).name.lower() == "pythonw.exe")`.
  - Starting the icon is `spawn_detached`, writing to the `tray` log file.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5:** Four checks, commit `feat: tray, tray on, tray off, and restart brings the icon back`.

### Task 11: doctor's two tray lines

**Files:** Modify `src/cats_eye/doctor.py`. Test: `tests/test_doctor.py`.

**Interfaces:**
- Consumes: `tray.windowless_python`, `tray.run_value`, `tray.RunKey`.
- Produces: `checks(..., run_key: tray.RunKey | None = None)`, with None meaning `WindowsRunKey()` on Windows. The signature reading in `_signature` becomes `_status(run, path) -> str | None`, shared by both lines.

- [ ] **Step 1: Write the failing tests** (`platform="win32"` with a fake `run` and a fake key, so they run everywhere):
  - `test_the_tray_python_line_is_ok_when_pythonw_is_signed`: the line is `Tray Python: pythonw.exe is signed`.
  - `test_the_tray_python_line_warns_when_pythonw_is_missing_or_not_signed`: the line is `Tray Python: pythonw.exe is not signed (status: NotSigned); tray on will use python.exe and hide its window`, or for a missing file `Tray Python: there is no pythonw.exe beside this Python; tray on will use python.exe and hide its window`.
  - `test_the_sign_in_line_says_whether_the_icon_starts_at_sign_in`: ok with the value; when unset, ok with `Tray at sign-in: off (optional; turn it on with: python -m cats_eye tray on)`.
  - `test_the_sign_in_line_warns_when_it_starts_another_python_or_data_folder`: a value equal, ignoring case, to either the `pythonw` or the `python` form for this Python and folder is ok; anything else warns `Tray at sign-in: it starts another Python or data folder (<value>); point it here with: python -m cats_eye tray on`.
  - `test_the_sign_in_line_warns_when_a_policy_turns_sign_in_programs_off`: `policy_off()` True warns `Tray at sign-in: a policy stops programs from starting at sign-in; start the icon with: python -m cats_eye tray`.
  - `test_no_tray_lines_off_windows`.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Implement** `_tray(run, platform, key)`, placed after the keep-alive task line, through `_safe`.
- [ ] **Step 4:** Run. Expected: PASS, with the existing signature tests unchanged.
- [ ] **Step 5:** Four checks, commit `feat: doctor checks the tray's Python and its sign-in start`.

### Task 12: The tab icon follows the eye

**Files:**
- Create `src/cats_eye/dashboard/static/eye-good.svg`, `eye-busy.svg`, `eye-bad.svg` and `eye-none.svg`.
- Modify `templates/base.html` (the icon link gets `id="tab-icon"`) and `static/home.js` (`drawEye`).
- Test: `tests/browser/test_home.py`.

- [ ] **Step 1: Write the failing tests** with the existing fixtures:
  - `test_the_tab_icon_and_title_follow_the_eye`: after a failure, the `#tab-icon` href ends `eye-bad.svg` and the title is `cats-eye · needs attention`. With all passed, `eye-good.svg` and `cats-eye · nothing needs attention`.
  - `test_the_tab_says_not_answering_when_the_dashboard_stops`: once the page's update fails, the href ends `eye-none.svg` and the title is `cats-eye · not answering`. The next answer puts both back.
  - `test_other_pages_keep_the_plain_eye`: the settings page's icon is `eye.svg` and its title is unchanged.
- [ ] **Step 2:** Run `.venv/bin/python -m pytest tests/browser/test_home.py -k tab -q`. Expected: FAIL.
- [ ] **Step 3: Implement.** The four SVGs copy `eye.svg`'s 28×17 shape with the header's colours and pupils (the bad one draws its ring inside a larger viewBox). `drawEye` sets the link's href to the look's file, and the title to `cats-eye · ${words}`, or `cats-eye · not answering` when `state` is null.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5:** Four checks, commit `feat: the tab's icon and title follow the eye`.

### Task 13: Windows checks and pull request 2

- [ ] **Step 1:** Push the branch. On hoonypc over SSH, fetch it into the test clone and run the whole suite. Expected: PASS, with the icon tests skipped. Run `doctor` there for section 7's item 1.
- [ ] **Step 2:** Send the owner the hand-check list for hoonypc over remote desktop:
  1. `doctor`, then `tray` by hand, then `tray on`.
  2. The icon's look and hover line.
  3. Double-click and the menu.
  4. `restart all` brings the icon back.
  5. Disconnect and reconnect: the icon is still there.
  6. Sign out and in: the icon starts.
  7. The tab icon in the browser.
  
  Fix what fails, test first, before the next step.
- [ ] **Step 3:** Open pull request 2, run `/crosscheck:review <PR#>`, triage, fix and push. The owner merges. Then branch clean-up.
- [ ] **Step 4:** workpc moves to main as one step (pull, install, `restart all`) at a quiet time. The owner runs the same list there. The release waits for it, and a failure is fixed in a follow-up pull request first.

## Part C: pull request 3, the documents (branch `stage-5-docs` from main)

### Task 14: Licence and package details

**Files:** Create `LICENSE`. Modify `pyproject.toml`.

- [ ] **Step 1:** `LICENSE` holds the MIT text with `Copyright (c) 2026 Jihoon Ahn`.
- [ ] **Step 2:** In `pyproject.toml`:
  - `requires = ["hatchling>=1.27"]`
  - `readme = "README.md"`, `license = "MIT"`, `license-files = ["LICENSE"]`
  - `authors = [{ name = "Jihoon Ahn", email = "hoonywise@proton.me" }]`
  - keywords, and classifiers for Windows, macOS, Python 3.12 and 3.13
  - `[project.urls]` for the repository, its issues and the setup guide
  - `[tool.hatch.build.targets.sdist] include = ["src", "tests", "README.md", "LICENSE", "docs/setup.md", "pyproject.toml"]`
  
  There is still no `[project.scripts]`.
- [ ] **Step 3:** `uv build`, then `unzip -l dist/*.whl`. Expected: it lists `templates/`, `static/` (with the four `eye-*.svg`), `tray.py`, `tray_art.py` and `tray_win.py`. `uvx twine check dist/*` passes once the README exists (Task 16), so run it again there.
- [ ] **Step 4:** Four checks, commit `build: MIT licence and the package details for PyPI`.

### Task 15: The README picture

**Files:** Create `tools/readme_picture.py` and `docs/images/dashboard.png`.

- [ ] **Step 1:** Write the script. It takes the output path as its argument, then:
  - fills a temporary data folder with the main design's made-up jobs (Warehouse build, Dashboard refresh, Weekly publish, Vendor download, Vendor load) and runs for one morning, through `store`;
  - starts the dashboard the way `tests/browser/conftest.py`'s `served` fixture does, with a fixed clock at 09:40 on a weekday;
  - takes a 1280×800 screenshot of the home page in the light theme with Playwright.
- [ ] **Step 2:** Run `.venv/bin/python tools/readme_picture.py docs/images/dashboard.png`. Expected: the PNG exists. Look at it: made-up names only, a running bar, a done bar and a planned bar.
- [ ] **Step 3:** Four checks, commit `docs: a script makes the README's picture`.

### Task 16: README.md

- [ ] **Step 1:** Write `README.md` in the spec's order (5.5):
  - what it is, with the picture by its full address, `https://raw.githubusercontent.com/hoonywise/cats-eye/main/docs/images/dashboard.png`;
  - why it exists, and what it does;
  - install and quick start;
  - a made-up jobs file;
  - security and limits, including the line that a PC where several people are signed in at once is out of scope;
  - links.
  
  Every command is `python -m …`, with one line on why.
- [ ] **Step 2:** `uv build && uvx twine check dist/*`. Expected: PASSED for both files.
- [ ] **Step 3:** Commit `docs: the README`.

### Task 17: The setup guide, and a test that keeps the documents true

**Files:** Create `docs/setup.md` and `tests/test_docs_commands.py`.

- [ ] **Step 1: Write the failing test** `test_every_documented_command_parses`. For each line in a code block of `README.md` and `docs/setup.md` that starts with `python -m cats_eye` (after an optional `<…>\` path or `.\.venv\Scripts\`), `cli.build_parser().parse_args(shlex.split(rest, posix=False))` must not exit. A second test, `test_the_documents_never_name_a_launcher`, finds no line that starts with `cats-eye `, `pip install` or `pip.exe`.
- [ ] **Step 2:** Run. Expected: FAIL, since `docs/setup.md` is missing.
- [ ] **Step 3:** Write `docs/setup.md` to the spec's list (5.6), with a made-up Instant Client path and the Windows 11 overflow step for the tray.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5:** Four checks, commit `docs: the setup guide, checked against the commands`.

### Task 18: The release checklist, and pull request 3

**Files:** Create `docs/releasing.md`. Modify `CLAUDE.md` (one line pointing at `docs/releasing.md`).

- [ ] **Step 1:** `docs/releasing.md` holds the spec's nine steps (5.8). The token is stored with `keyring set https://upload.pypi.org/legacy/ __token__` and read by twine; it is never printed.
- [ ] **Step 2:** Commit `docs: the release checklist`, push, open pull request 3, run `/crosscheck:review <PR#>` (the picture script runs code), triage, fix and push. The owner merges. Then branch clean-up.

## Part D: the release (each outward step on the owner's word)

### Task 19: Release 0.1.0

- [ ] **Step 1:** Follow `docs/releasing.md` from main:
  1. the checks, and the Windows suite on hoonypc;
  2. `uv build`, then `twine check`;
  3. fresh installs of the wheel on the Mac and on hoonypc, with the owner's look at the icon there.
- [ ] **Step 2:** On the owner's word, delete the seven merged branches on GitHub: `stage-1-base`, `stage-1-rules`, `stage-1-running`, `stage-1-watching`, `stage-2-see`, `stage-2-act` and `fix-doctor-signature-from-powershell-7`.
- [ ] **Step 3:** On the owner's word, make the repository public with `gh repo edit --visibility public --accept-visibility-change-consequences`, and set its description, topics and the PyPI link.
- [ ] **Step 4:** On the owner's word, upload with twine and the account-wide token the owner made. Then the owner makes a token for cats-eye only, which replaces the first in the Keychain, and deletes the first on PyPI.
- [ ] **Step 5:** On the owner's word, tag `v0.1.0`, push the tag, and run `gh release create v0.1.0` with the notes.
- [ ] **Step 6:** In a fresh environment, `python -m pip install cats-eye` from PyPI, then `python -m cats_eye --version` prints `0.1.0`. The PyPI page shows the README and the picture.
- [ ] **Step 7:** workpc moves to the release commit as one step. Then the checkpoint.
