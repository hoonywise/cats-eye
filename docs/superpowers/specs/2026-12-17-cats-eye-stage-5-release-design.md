# cats-eye stage 5: the release

Date: 2026-12-17. Status: written, waiting for the owner's approval.

This note designs the last stage of the main design (`2026-12-08-cats-eye-design.md`, section 12, where it is called "Stage 4: release"; stage 4 became SQL, so release is stage 5). Where they disagree, this note wins. **Owner's decision** means the owner chose it in the conversation of 2026-12-17. **Designer's call** means Claude chose it; the owner handed over the how ("go with your picks") and can still correct any of them. Section 10 lists them.

## 1. Intent

The owner wants other people with a locked-down Windows PC to be able to find cats-eye, trust it and install it without help. The release is what turns a tool that runs on one office laptop into one a stranger can pick up: a public repository, a package on PyPI, a README and a setup guide, a licence, and an honest list of known issues.

The owner also wants to see cats-eye's state at a glance with the browser closed: a tray icon on Windows, and a browser tab whose icon follows the header eye.

## 2. What exists

- **The GitHub repository is private** (checked 2026-12-17), though CLAUDE.md calls it public. Going public publishes all 355 commits.
- **The history is clean of the owner's organization.** A scan of every commit found no organization names, servers or addresses; every email address in the files is an `example.com` or `example.org` one. The plans name the owner's own machines (workpc, hoonypc), which are personal.
- **19 merge commits made on GitHub's website carry the owner's Gmail address** as author. That address is already public in three of the owner's public repositories, so going public reveals nothing new. The history is left as it is.
- **Seven old branches on GitHub** (`stage-1-base`, `stage-1-rules`, `stage-1-running`, `stage-1-watching`, `stage-2-see`, `stage-2-act`, `fix-doctor-signature-from-powershell-7`) are all merged into main.
- **`cats-eye` is free on PyPI** (checked 2026-12-17). The owner registered a PyPI account on 2026-12-17 with two verified addresses: Gmail and `hoonywise@proton.me`.
- **There is no README and no licence.** The version is `0.1.0` (`src/cats_eye/__init__.py`). `pyproject.toml` declares no launcher scripts, so a PyPI install works with `python -m cats_eye` alone.
- **GitHub Actions is off on purpose.** Nothing is built or uploaded by a workflow.
- **The header eye** is decided in Python (`dashboard/day.py`, `_eye`, inside `document`): `bad` (red, a large round pupil and a ring) when, today, the scheduler is not running, or a job's latest ended run that day failed, timed out, was interrupted or missed, or a run is trying again; `busy` (amber, a round pupil) while a run runs or waits; else `good` (green, a slit pupil). The page draws a fourth look, grey with no pupil, when the dashboard does not answer (`home.js`, `drawEye`). Its words are "needs attention", "running or waiting" and "nothing needs attention". Only the home page's eye is live; other pages show a plain eye.
- **The tab icon** is a fixed amber eye (`dashboard/static/eye.svg`), and the tab title is "cats-eye".
- **The dashboard's address** is `http://127.0.0.1:<port>`. The port it actually opened is the setting `dashboard.serving_port`; the saved one is `dashboard.port`, default 2287 (`dashboard/__init__.py`).
- **`doctor`** already checks on Windows that `python.exe` is signed, through Windows PowerShell's `Get-AuthenticodeSignature` (`doctor._signature`).
- **`docs/deferred.md`** ends with 93 stage 1 review findings that were never checked against today's code. The Off switch note promised them one pass: "strike those later stages changed, fix only those a user could meet, drop the rest."
- **workpc** runs cats-eye from a git clone, installed with `pip install -e .`, and is updated as one step: pull, install, `restart all`.

## 3. Goals, non-goals and anti-goals

### Goals

1. Someone can install cats-eye with `python -m pip install cats-eye` and set it up from the README and the setup guide alone.
2. The repository is public, with an MIT licence.
3. On Windows, a tray icon shows the eye's state and opens the dashboard, with the browser closed.
4. The home page's tab icon and title follow the header eye.
5. The known-issues list that goes public is true of today's code.

### Non-goals

- A tray icon on macOS or Linux.
- Tray actions beyond opening the dashboard and closing the icon (no Run now, no pop-up notices: email does alerts).
- Publishing from GitHub Actions, trusted publishing, or TestPyPI.
- Rewriting git history.
- A full `/crosscheck:audit` of the code. It can come later, on the owner's word.
- A changelog file. Release notes live in the GitHub release.

### Anti-goals

- The tray icon or the tab says something the header eye would not.
- The tray icon changes cats-eye's data, or starts or stops anything but itself and the browser. (SQLite may put its own `-wal` and `-shm` files beside a database that the icon reads.)
- Anything from the owner's organization in the public repository or on PyPI.
- A PyPI token printed on screen, written to a file or committed.
- The README or guide tells people to run a launcher program (`cats-eye`, `pip.exe`), which locked-down PCs block.
- A package on PyPI that is missing files, so the dashboard or the tray cannot start.

## 4. Approaches

**Where it is published (owner's decision):** GitHub and PyPI. GitHub alone would make people install with `pip install git+https://…`, which needs git on the PC and a long command. PyPI costs an account and a short release checklist, and is the path most likely to work on a locked-down PC.

**The licence (owner's decision):** MIT. It matches the owner's swot repository and is the simplest fit for a tool meant to be picked up. Apache 2.0 adds a patent promise and length; GPL 3.0 would bind anyone who shares a changed copy.

**The tray icon is in the release (owner's decision),** with the tab icon as well. The owner wants the state visible when the browser is closed.

**How the tray icon is built (designer's call):**

1. **Chosen: Python's own Windows calls** (`ctypes`). No new dependency, nothing compiled.
2. The pystray library as an optional extra. Rejected: it needs Pillow, which is compiled, for one icon.
3. A PowerShell script with a .NET tray icon. Rejected: locked-down PCs often block scripts or the .NET calls it needs.

**Where the tray gets the state (designer's call):**

1. **Chosen: from the database, through the same Python code that decides the header eye.** It works while the dashboard is down and cannot disagree with the header.
2. By asking the dashboard. Rejected: grey at every dashboard restart, and it needs the page's token.

**How the tray starts at sign-in (designer's call):**

1. **Chosen: a value under the account's own `Run` key in the registry,** written with Python's `winreg`. No admin, no file to make, and Windows' Startup apps page shows it with an on/off switch.
2. A shortcut in the Startup folder. Rejected: Python can make one only through COM or a PowerShell line, and both can be blocked.
3. A second Task Scheduler task. Rejected: it needs the elevated window again.

**How the stage 1 findings are handled (owner's decision):** re-checked thoroughly against today's code, rather than shipped as they are or audited afresh.

## 5. The design

### 5.1 The tray icon

What the owner sees:

```
 [eye]  in the taskbar corner, green / amber / red / grey
   hover:        cats-eye: running or waiting. 1 running, all done by about 10:04
   double-click: opens http://127.0.0.1:2287/ in the default browser
   right-click:  Open dashboard  (the default item)
                 Close the tray icon
```

**Commands (Windows):**

- `python -m cats_eye tray` shows the icon in this session until it is closed. A second one in the same session for the same data folder does nothing and says so.
- `python -m cats_eye tray on` makes the icon start at every sign-in, then starts it now if it is not running. It writes one value, named `cats-eye`, under `HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Run`: the full path of this environment's `pythonw.exe` (the windowless Python next to `sys.executable`), then `-m cats_eye --home "<data folder>" tray`. The data folder is always written, so the icon reads the same data whatever the environment says at sign-in. It prints what it wrote. When the start was switched off in Windows' Startup apps, it says so and leaves that switch alone.
- **When `pythonw.exe` is missing or not signed** (doctor's check, 5.3), `tray on` writes `python.exe` instead and says so; the icon then starts itself again with no window and lets its console close, so only a brief flash shows at sign-in. A terminal it was typed into is not its own, and stays. A blocked start is reported to IT on a locked-down PC, so the setup guide's order is: `doctor` first (it checks the signature without running anything), then `tray` once by hand, then `tray on`.
- `python -m cats_eye tray off` removes that value and closes the icon running in this session. A value that starts another data folder's icon stays, and the command that removes it is printed. An account has one such value, so `tray on` for a second data folder replaces the first's, and says so.
- `python -m cats_eye restart all` also closes the icon running in this session and starts it again, when one is running. `restart tray` does only that. So the workpc update step (pull, install, `restart all`) brings the icon onto the new code too.
- On macOS, each of these says the tray icon is Windows only and exits with an error code.

**What it shows.** Every 5 seconds it reads the database, opened read-only so it can neither make, upgrade nor change one, and asks the same code that makes the home page's header for the eye and the summary line. When a read is slow (a job that repeats every minute makes a long plan), it waits ten times as long as the read took, so the icon never keeps the PC busy, but never more than 2 minutes: when the PC sleeps during a read, the hours asleep count as reading time. If that code lives inside `day.document`, the part that decides the eye and the summary is moved to a function that both call, so there is one way to decide it.

- **The icon** is the eye in the header's four looks: green with a slit pupil, amber with a round pupil, red with a large round pupil and a ring, grey with no pupil. Colour is never the only sign.
- **Grey** means the icon could not read cats-eye's data. The hover line gives the reason, for example "cats-eye: cannot read its data: this database was made by a newer cats-eye".
- **The hover line** is "cats-eye: " + the eye's words + ". " + the summary, cut to Windows' limit of 127 characters. When the dashboard is not running (its heartbeat is stale) the line ends with "The dashboard is not running; the keep-alive starts it within 5 minutes." in place of the summary's tail if needed; with no working keep-alive, by the rule `restart` uses, it ends with "The dashboard is not running." only.
- It always shows today, whatever day an open page shows.

**What it does.**

- Double-click, or **Open dashboard**, opens the dashboard's address in the default browser: the port the dashboard opened, else the saved port.
- **Close the tray icon** ends it until the next sign-in or the next `tray`.
- It never writes to the database and never starts or stops cats-eye's parts.
- It ends with the session. It keeps running while a remote desktop session is disconnected.
- When Explorer restarts, the icon is put back (Windows' `TaskbarCreated` message).
- Its errors go to its own log in the data folder's log folder, like the other parts.

**Finding the running icon.** The icon owns a hidden window with a fixed class name. `tray off` and `restart` find it in the current session and ask it to close. The one-per-session rule uses a named lock in the session's own namespace, keyed by the data folder.

**Windows 11** puts a new tray icon in the hidden overflow. The setup guide says how to keep it on the taskbar. cats-eye does not change that setting.

### 5.2 The tab icon

- On the home page, each time the header eye is drawn, the tab's icon becomes the same eye: one small SVG per look (good, busy, bad, none), made to match the header's colours and pupils.
- The tab title becomes "cats-eye · " + the eye's words, for example "cats-eye · needs attention". When the dashboard does not answer, it is "cats-eye · not answering", not the full error sentence. When it answers with a reason instead of a day, such as a day no longer kept, the tab has the grey eye and the plain title "cats-eye".
- It follows the header exactly, so an earlier day shown on the page shows that day's eye, as the header does.
- Other pages keep the plain eye and the title they have.

### 5.3 doctor

On Windows, two new lines:

- **Tray Python:** `pythonw.exe` next to this Python exists and is signed, checked as `python.exe` is. Missing or not signed is a warning, not a failure: the tray icon is optional.
- **Tray at sign-in:** whether the `Run` value is set. When set, a warning if it names another Python or another data folder than this one. A warning too when a policy switches off the account's `Run` list (the "Do not process the run list" policy, read from the registry where it can be read); the line then says to start the icon with `tray` by hand. And a warning when the start was switched off in Windows' Startup apps (Settings or Task Manager), which leaves the `Run` value there; the line says where to switch it on.

### 5.4 The re-check of the stage 1 findings

This is the pass the Off switch note promised, done thoroughly.

1. **Sort.** For each of the 93 findings in the stage 1 section of `docs/deferred.md`, read the code it names as it is today and put it in one of four piles, with the file and line as evidence:
   - **fixed:** today's code no longer does it (name the change if it can be found);
   - **gone:** the code it was about was removed or rewritten, so the finding no longer applies;
   - **still real, a user could meet it;**
   - **still real, only inside the code** (wording, tidiness, a test gap no user meets).
2. **Confirm.** A second reader checks every finding marked fixed or gone, from the code, without seeing the first reader's reasoning. A disagreement goes back to "still real" until settled.
3. **Show the owner.** Before any fix, the owner sees the "still real, a user could meet it" pile as a table: what goes wrong, in plain words, and the proposed handling. The size of that pile is not known yet.
4. **Handle.**
   - A finding that breaks one of the main design's anti-goals (a job silently not running, a password in a plain file, a timeline the scheduler would not follow, and the rest of section 3) is fixed before the release, test first.
   - Other findings a user could meet are fixed in this stage when the fix is small; otherwise they stay listed, re-worded against today's code.
   - Findings only inside the code are dropped, per the Off switch note.
5. **Record.** The stage 1 section of `docs/deferred.md` keeps only what stays open, in today's terms, and loses "not re-checked" from its heading. The pull request lists every removed finding with its pile and evidence.

### 5.5 The README

`README.md` at the top of the repository, which is also the PyPI page:

1. What cats-eye is, in two sentences, and one screenshot of the home page with made-up jobs.
2. Why it exists: the Task Scheduler gaps from the main design's section 2, shortened.
3. What it does: the start rules, "not yet", retries and time limits, shared things, checks, the forecast timeline, email alerts, SQL exports and checks, stored secrets, the tray icon.
4. Install and quick start, Windows first: Python 3.12 or newer, a virtual environment, `python -m pip install cats-eye`, `python -m cats_eye doctor`, `python -m cats_eye setup` and the elevated paste, then the dashboard's address. Every command is `python -m …`, with one line on why.
5. A short made-up jobs file.
6. Security and limits: the dashboard listens on the PC only, with a token and no login; a PC where several people are signed in at once is out of scope (the main design requires saying this); passwords stay in the operating system's password store; run output stays on the PC.
7. Links: the setup guide, the design, `docs/deferred.md`, the licence.

The screenshot is `docs/images/dashboard.png`, made by a script in the repository that fills a temporary data folder with made-up jobs and runs, starts the dashboard and takes the picture with the browser tests' Playwright. The README links it by its full `raw.githubusercontent.com` address, so it shows on PyPI too.

Every link in the README is a full `https://` address, the picture and the links of item 7 alike: on pypi.org a relative link such as `docs/setup.md` leads nowhere, and someone who installed from PyPI could not reach the setup guide.

### 5.6 The setup guide

`docs/setup.md`, every command checked against `--help`:

- **Windows:** install Python (per user, no admin); make a virtual environment; install cats-eye; `doctor`; mail (`mail`, with a Gmail app password as the tested example); the keep-alive (`setup`, and the case where the elevated window belongs to another admin account); jobs from the dashboard or a jobs file; stored secrets; SQL connections and drivers (installing a driver into cats-eye's environment; Oracle's thick mode with a made-up Instant Client path); the tray icon (`tray on`, and keeping it out of Windows 11's overflow); updating (`python -m pip install -U cats-eye`, then `restart all`); removing cats-eye (`tray off`, deleting the keep-alive task in an elevated window, the data folder); reading `doctor`'s lines.
- **macOS:** what works (everything but the keep-alive and the tray), and starting the scheduler and dashboard by hand.

### 5.7 The licence and the package details

- `LICENSE`: the MIT text, "Copyright (c) 2026 Jihoon Ahn".
- `pyproject.toml`: `readme = "README.md"`, `license = "MIT"`, `license-files = ["LICENSE"]`, authors `Jihoon Ahn <hoonywise@proton.me>`, keywords, classifiers (Windows and macOS, Python 3.12, 3.13 and 3.14), and links to the GitHub repository, its issues and the setup guide. No launcher scripts, as now.
- The source archive holds `src/`, `tests/`, `README.md`, `LICENSE`, `docs/setup.md` and `pyproject.toml` only, besides the build tool's own `PKG-INFO` and `.gitignore`.
- The version stays `0.1.0`. A version below 1.0 tells people the jobs file and commands may still change, which fits the owner's open decision to settle behaviour after using the app.

### 5.8 Making the release

`docs/releasing.md` holds the checklist, so a later release repeats it:

1. The four checks green on the Mac, and the tests green on Windows (hoonypc).
2. Build the wheel and source archive (`uv build`) and check them (`twine check`).
3. Install the built wheel into a fresh environment on the Mac and on hoonypc: `--version`, `doctor`, the dashboard page loads, and on hoonypc the tray icon shows (the owner looks, over remote desktop).
4. Delete the seven merged branches on GitHub.
5. Make the repository public, with its description, topics and a link to PyPI.
6. Upload to PyPI. The first upload uses a token for the whole account, since the project does not exist yet; then a token for cats-eye only replaces it, and the first is deleted. The owner makes the tokens; the token is kept in the Keychain through `keyring` and read by `twine`, never printed or written to a file.
7. Tag `v0.1.0` on the release commit and make a GitHub release with notes: what cats-eye does, the install line, the setup guide.
8. From a fresh environment, `python -m pip install cats-eye` from PyPI works, and the PyPI page shows the README and its picture. Each link on the PyPI page is followed and opens its page (none is relative, section 5.5).
9. workpc moves to the release commit as one step (pull, install, `restart all`).

Steps 4 to 7 change things outside the PC; Claude does each only on the owner's word at that moment.

## 6. Constraints

- Every process starts as `python -m cats_eye` (or the windowless `pythonw.exe -m cats_eye` for the tray). No `[project.scripts]`.
- Runtime dependencies stay pure Python; the tray adds none.
- Nothing from any organization in the repository, the package or the release notes. Examples are made up.
- Tests pass on macOS and Windows. The tray's decisions (look, words, address, the `Run` value's text) are plain functions tested everywhere; the registry and lock are tested on Windows. Tests that need a taskbar skip where there is none, such as an SSH session, and the icon itself is checked by hand.
- No secrets on screen: the PyPI token is never printed.

## 7. To confirm by hand

On hoonypc first, then on workpc. On hoonypc, Claude checks item 1 with `doctor` over SSH and the owner checks the rest over remote desktop; on workpc the owner checks all five.

1. `pythonw.exe` in cats-eye's environment is signed and allowed to run.
2. The `Run` value starts the icon at a remote desktop sign-in (a policy can switch the `Run` key off).
3. The icon shows in a remote desktop session and is still there after disconnecting and reconnecting.
4. Double-click opens the default browser at the dashboard.
5. `restart all` brings the icon back on the new code.

## 8. Build order

1. **Pull request 1: the re-check** (5.4), with the owner's look at the table before the fixes.
2. **Pull request 2: the tray icon, the tab icon and doctor** (5.1 to 5.3). Claude runs the Windows tests on hoonypc over SSH; the owner checks the icon itself on hoonypc over remote desktop (owner's decision), with section 7's list. It merges after its review and that check. workpc then moves to main as one step (pull, install, `restart all`), never onto an unmerged branch, and the owner runs section 7 there in the guide's order: `doctor`, `tray` by hand, `tray on`, then disconnect and reconnect, and sign out and in.
3. **The release waits for that check.** A failure is fixed in a follow-up pull request first. If the `Run` list is switched off by policy, that is not a failure: the guide's "start it by hand" line covers it.
4. **Pull request 3: the README, the setup guide, the licence, the package details, the screenshot script and the release checklist** (5.5 to 5.8).
5. **The release steps** (5.8), on the owner's word.

Each pull request gets the project's usual review at the PR. Pull request 3 has one script that runs (the screenshot), so it is reviewed too.

## 9. What the owner does

- Optionally, turn on GitHub's **Keep my email addresses private** (Settings → Emails), so later merges on the website use the no-reply address.
- Make the PyPI tokens when the upload step comes.
- Look at the tray icon on hoonypc over remote desktop before pull request 2 merges, and on workpc after it (section 7). Claude reaches hoonypc only over SSH, which has no taskbar.
- Say the word for each outward step in 5.8.

## 10. Designer's calls

- The tray icon is built on `ctypes`, reads the database, and starts at sign-in from the `Run` key (section 4).
- `tray on` falls back to `python.exe`, whose console closes at once, when `pythonw.exe` is missing or not signed; the guide's order is doctor, `tray` by hand, then `tray on`.
- doctor warns when a policy switches off the `Run` list.
- Pull request 2 merges before the workpc check, and the release waits for that check.
- `tray on`, `tray off`, `restart tray`, and `restart all` including the icon.
- The tray refreshes every 5 seconds, or later after a slow read, and always shows today.
- The tray's menu is only "Open dashboard" and "Close the tray icon".
- The tab title carries the eye's words; "not answering" when the dashboard does not answer.
- doctor's two tray lines are warnings at most.
- The re-check's four piles, the second reader, the owner's look before fixes, and the rule for what is fixed now.
- The README's order and its one screenshot, linked by full address.
- `docs/setup.md` and `docs/releasing.md` as the two new documents.
- The author line uses the Proton address, and the copyright line names Jihoon Ahn.
- The source archive's contents; version `0.1.0`; no changelog file; no TestPyPI.

## 11. Left to the builder

- Drawing the tray's icons: `.ico` files made once by a script and shipped in the package, or drawn in memory at start.
- The names of the hidden window's class and the lock.
- The exact wording of the README, the guide and the release notes, within this note.
- How the shared eye-and-summary function is cut out of `day.document`.
- The screenshot's jobs, as long as they are made up.
