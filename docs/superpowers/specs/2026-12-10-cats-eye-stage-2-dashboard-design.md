# cats-eye stage 2: the dashboard

Date: 2026-12-10. Status: approved by the owner on 2026-12-10.

This note adds to the main design, `2026-12-08-cats-eye-design.md`. The main design already describes the dashboard (section 9), how the parts run (section 7), security (section 11) and the technology (section 13), and those sections still hold. This note records what two days of real use changed, the order of the build, and the calls made on 2026-12-10. Where the two disagree, this note wins.

The labels are the same as in the main design. **Owner's decision** means the owner chose it. **Designer's call** means the designer chose it; the owner said "go with your picks" for this stage, and section 9 lists each call so they can be checked.

## 1. Intent

Stage 1 runs the owner's real jobs on the target PC. Everything is done by typing: `today` prints the day's plan, `runs` prints the history, and each control is a command. The owner asked, on the first evening, whether they should be running the dashboard "to see visually". They want to look at the day, not read it.

Stage 2 is that view. It shows the day as a timeline that stays current by itself, and it lets the owner do from the page everything the command line can do.

It is for one person on one PC. The page is opened in a browser on that PC, through a remote desktop session when the owner is away.

## 2. What real use showed

These are the findings from running real jobs for two days. Each one is answered in section 6 or section 3.

1. The command line hides things the owner needed: `runs` and `today` do not show an exit code, `jobs list` and `today` do not show what a job shares, and `jobs list` prints nothing at all when there are no jobs.
2. On a job's first day, before it has ever run, the plan says its later runs that day are "skipped: its earlier run had not finished", and jobs that start after it have no time. With no length to go on, the plan assumes the first run never ends.
3. A job whose command writes to its own log file and prints nothing leaves cats-eye's saved output empty. Both of the owner's real jobs are like this.
4. A job can end "finished, but some of its outputs were refused". cats-eye can only call that a failure, a "not yet", or retry the whole command.
5. The owner wants cats-eye to keep named secrets, such as tokens for outside services, and to paste them in on a settings screen.
6. Three behaviours that were parked until the owner had used the app become one click away once there are buttons: turning off a job while it runs, skipping a job that is off, and asking for a run and then turning the job off.

## 3. Goals, non-goals and anti-goals

### Goals

- Everything in section 9 of the main design: the timeline-first home screen, the job list, the job pane, all seven controls, live updates, earlier days, the add and edit form, run output, settings, both themes, and dragging.
- The page shows what the command line hides: a failed run's exit code, and what a job shares.
- A job's first day is planned honestly (section 6.3).
- Before a control changes anything, the page says in a sentence what it will do. The sentence comes from the rules, not from text written for each button (section 6.4).

### Non-goals for this stage

- **Stored secrets.** Owner's decision: they are their own stage, directly after this one and before SQL. The settings screen is built so that a section can be added.
- A result between "succeeded" and "failed".
- A retry that runs a different command, such as "only what failed".
- Showing a job's own log file in place of its saved output.
- Opening the page from another device. The page answers only on the PC itself (main design, section 11). Reaching it from elsewhere needs a sign-in, which is a design of its own.
- SQL checks and exports (stage 3). The tray icon, the README and publishing (stage 4).

### Anti-goals

Each of these would make the stage a failure even if the page works.

- The browser working out any part of the plan. The plan, and every preview of a change, comes from the Python forecast.
- A second copy of a rule, in JavaScript or in the dashboard's Python. Rules stay in `rules.py`; the forecast stays in `forecast.py`.
- The dashboard starting or stopping a process. It reads the database and writes requests, as the command line does.
- Changing how the scheduler behaves because a button now makes a behaviour easy to reach.
- A build step, Node, or a launcher program.
- Anything from an organization in the repository: test data, screenshots and examples use made-up jobs.

## 4. Constraints

These come from the main design and from the repository's own rules. They are repeated here because each one bounds the build.

- The dashboard is a third always-on part, started as `python -m cats_eye dashboard`. The keep-alive starts it when it is not alive, as it does the scheduler. There is still one Task Scheduler entry.
- It listens on `127.0.0.1` only, refuses a request whose Host header is not the local address, requires a secret token issued to the page on every request that changes something, accepts such requests only from its own pages, and sends no headers that let another site read its answers. There is no sign-in. These hold from the first pull request, including while the page is read-only.
- Pages are made in Python with Flask and served by Waitress. The timeline is plain JavaScript with HTML or SVG. No build step.
- Runtime dependencies must work as pure Python: nothing to compile on install, and no compiled part that is required. Flask brings in one package, MarkupSafe, that ships an optional compiled speed-up and works without it. Designer's call: that is allowed, on one condition, which is the first task of the plan. On the target PC, which blocks unsigned executables and reports each blocked attempt, the owner's session there first looks at whether compiled modules already load in other virtual environments on that PC, then installs Flask and Waitress into a throwaway virtual environment, not the live one, and serves one page with the signed Python. If the compiled part is blocked or reported, the install uses MarkupSafe's pure-Python build and the plan says how. Nothing is built on Flask before this passes.
- Every state has a shape or symbol and a word, never colour alone.
- Tests pass on macOS and on Windows. The repository's automatic checks on GitHub are switched off, so each pull request is run on a Windows machine before it is merged.
- The dashboard is started by the keep-alive in a session with nobody logged on, and must work from there.
- Passwords are never in the database, a jobs file, a log, an email or a page. The mail password is written to the operating system's password store and is never shown back.

## 5. Approaches

### 5.1 The order of the build

| Approach | What it means | Trade-off |
|---|---|---|
| **See first** | A read-only page with the timeline first. Then live updates and the controls. Then the forms and settings. Dragging last. | The owner sees real jobs on a real timeline after the first pull request, which is also the cheapest test that the drawing and the forecast agree. The command line is still needed until the second. |
| Controls first | Buttons and forms as plain tables first, the timeline last. | The command line could be put away sooner. The timeline, which is the reason for the dashboard, comes last. |
| One build | Everything, then one check at the end. | Fewest hand-offs. The longest wait before anything is seen, and the most to redo if it looks wrong on real data. |

**Designer's call:** see first. The owner asked to see it.

### 5.2 How the page gets what it shows

| Approach | What it means | Trade-off |
|---|---|---|
| **One state document** | The Python side builds one description of the day (what happened, what is running, what is planned) from the same forecast `today` uses. The page asks for it every few seconds and redraws only what changed. | One place decides what the day looks like. Matches the prototypes, which draw from data. The page needs JavaScript to draw. |
| Pieces of page from Python | Python sends ready-made pieces of the page and the browser swaps them in. | Less JavaScript. The moving "now" line, the growing bar of a running job and a drag preview all need JavaScript anyway, so there would be two ways of drawing. |
| Pushed updates | The dashboard pushes each change to the page as it happens. | Changes show at once. A connection that must be kept open and watched, for a gain of a second or two on a one-person page. |

**Designer's call:** one state document, asked for every few seconds. The main design already says the page asks; this fixes what it asks for.

## 6. What is decided

### 6.1 Four pull requests

Each is reviewed and merged by itself. After the first two the owner checks the result on the target PC.

**A. See.** The dashboard part and a read-only home screen.

- The dashboard process: the Flask app served by Waitress, its heartbeat, and its log.
- All of the security rules in section 4.
- The keep-alive starts the dashboard when it is not alive. `doctor` reports on it as it does on the scheduler.
- `restart` learns the dashboard, because new dashboard code reaches the target PC with every pull request and something must end the old process safely. `restart` alone restarts the scheduler, as today. `restart dashboard` ends the dashboard for the keep-alive to start again, and `restart all` does both. The dashboard ends itself when asked, as the scheduler does; nobody ends a `python.exe` by hand, since a runner looks the same and ending one interrupts a job.
- The home screen without controls: the header with the eye and the day's summary, the timeline for today with the "now" line, the two time ranges, the job list underneath, and earlier days.
- Both themes, the switch, the system default, and the Dark Reader marker.
- The state document (5.2).
- The first-day plan (6.3), and the command-line fixes (6.2).

*Owner checkpoint A.* On the target PC, with the real jobs loaded: open the page before a run, while one runs and after it, and compare each time with `today`. Run `restart dashboard` and see the keep-alive bring it back. Run `restart` and see the page say that the scheduler is not running, then catch up. `doctor` shows no failure.

**B. Act.** The page changes things.

- Live updates: the page moves the "now" line and a running job's bar from its own clock, asks for the state document every few seconds, and changes only what changed. It says so when the dashboard is restarting, and catches up.
- The job pane: today's changes, the standing rules, the recent runs.
- Six of the seven controls, each through the request the command line already uses: run now, skip the next run, move today's run, turn off and on, stop, and run again after a failure with the jobs that wait on it.
- The sentence before each change (6.4).
- Run output: the saved output of one run. When a run printed nothing, the screen says that.
- The banners of the main design: mail that could not be sent, and a keep-alive that has stopped checking in.

*Owner checkpoint B.* On the target PC: use each of the six controls once and compare with `runs` and `today`. The made-up jobs for this are loaded the way the stage 1 live check did it: a jobs file that holds the real jobs unchanged plus made-up jobs that start by hand or a few minutes ahead, and the real file loaded again afterwards. There is one data folder and one scheduler throughout.

**C. Edit.** The forms.

- Add, change or remove one job (the seventh control), in plain sentences. This needs a request for one job; today the only way to change jobs is to load a whole file. The rule for it lives in `rules.py`.
- Settings: the mail settings with "send a test", shared things, the theme, and the checks `doctor` makes, shown as `doctor` words them.
- The master copy of the jobs (6.6).

**D. Drag.** Dragging on the timeline, as in the main design: only a run still to come that starts at a set time, snapping to 5 minutes, a preview from the Python forecast, the question "just today, or from now on", a reason when a run cannot move, and a button that does the same thing. For a job with several times a day, "from now on" replaces only the time that was dragged, on every day its rule covers. A job that repeats has no set time, so its runs cannot be dragged and say why; its rule is changed in the form.

### 6.2 What the command line gains

Designer's call: these are small, they are the same facts the page shows, and they go in pull request A.

- `runs` shows the exit code of a try that failed.
- `jobs list` shows what a job shares.
- `jobs list` says that no jobs are loaded when there are none.

### 6.3 A job's first day

Designer's call. Today, a job with no usual length and no runs yet is planned as never ending, so its own later runs that day are shown as skipped. From this stage, the plan does not skip a later run of a job only because an earlier run of the same job has no length to go on. The later run is shown as planned, with the note "no estimate yet".

Nothing else changes. A job that starts after it is still shown without a time: with "no estimate yet", or with "after" and that job's name when it has a usual length of its own. A job that shares something with it still waits. What the scheduler really does is not touched: it skips a run only when the earlier one is in fact still going. The change is in `forecast.py` and its tests.

### 6.4 The sentence before a change

Designer's call. The rules are pure functions: given the state and a request, they give the new state or a reason for refusing. So the dashboard can ask them what a request would do without doing it.

- Before a control changes anything, the page shows a sentence that says what will happen, and the owner confirms.
- The sentence is made by one piece of Python that serves every control. It decides nothing itself. It reads three things: whether the rules refuse the request and why; the plan for the rest of the day before and after the request, which gives the runs that would be added, moved, skipped or removed, with their times; and what is going on now and stays as it is, such as a run that is not stopped and the jobs still planned after it. Where the command line already has a sentence for a request, the page uses the same one, from one shared place.
- The sentence does not describe what the plan cannot show. The plan assumes each try succeeds, so the sentence says nothing about retries.
- A control that the rules would refuse is shown switched off, with the rules' reason. A control the rules accept stays available even when it may end up changing nothing; its sentence says so.
- After the change, the page shows the outcome the scheduler recorded for the request, including a refusal and its reason.

This is how the three parked behaviours are handled. The rules are not changed for any of them, on the page or on the command line, and the page states what each will do:

- Turning off a job while it runs: the sentence says that the run going now is not stopped, names the jobs still planned after it, and lists the planned runs that go away.
- Skipping a job that is off: the rules accept this and keep the skip for the job's next time, where it only matters if the job is turned back on before then. The control stays available and the sentence says exactly that.
- A run asked for by hand, then the job turned off before it starts: turning it off lists that run among those that will be skipped.

The owner judges these once they have seen them on the page. Changing any of them is a separate decision.

Changed on 2026-12-17: the owner decided all three, see `2026-12-17-cats-eye-off-switch-design.md`, which wins over this list. A run going when its job is turned off gets no more tries and the jobs after it do not start; Skip is refused for a job that is off; and turning a job off leaves a run asked for by hand alone. So the Off sentence now says one thing about retries, from the rules rather than the plan ("Its run going now is not stopped, but it gets no more tries."), and no longer names the jobs still planned after that run.

### 6.5 What stays as the main design says

The layout of the home screen and the job pane, the seven controls, live updates within about 3 seconds, earlier days (the last 5 offered, 90 days kept), the rules for dragging, the themes, and the other screens. The three prototypes in `docs/design/prototypes/` remain the reference for layout and behaviour.

### 6.6 The master copy of the jobs

Designer's call. The database is the master copy, as it is today: `jobs load` copies a file into it. Once jobs can be changed on the page, an older file loaded later would silently undo those changes, so:

- `jobs save` writes the jobs out at any time. The file is for keeping a copy and for moving jobs to another PC.
- `jobs load` still replaces every job. When that would change or remove a job that was last changed on the page, it refuses, names those jobs, and says to add `--replace` to go on.
- The page does not load or save whole files in this stage.

### 6.7 What the page offers, and what stays on the command line

Designer's call. The main design says stage 2 is done when everything in the stage 1 command line can be done from the dashboard. Read exactly, that would include commands that set cats-eye up or exist for the parts themselves. This is the line:

- **On the page:** the seven controls; adding, changing and removing a job; the day's plan and any earlier day that is kept; a run's output and exit code; the mail settings and the test email; shared things; the checks `doctor` makes.
- **Command line only:** `setup`; `restart`; loading and saving whole jobs files; and the commands that are the parts themselves (`scheduler`, `keeper`, `run`, `dashboard`).

## 7. What is left to the builder

- The default port, and how it is changed.
- The addresses of the pages and of the state document, and the shape of that document.
- How files are laid out inside the package.
- How the dashboard notices that nothing changed, so that asking every few seconds stays cheap.
- The shape of the request that adds, changes or removes one job, and how cats-eye remembers that a job was last changed on the page.
- How the dashboard is told to end itself for `restart dashboard`.
- How the page's own behaviour is tested. Server behaviour is tested with Flask's test client. A browser test tool may be added for development only, if it runs on macOS and Windows without Node being installed (the tool may bring its own driver program).
- The exact words on the page, in plain language.

## 8. Done when

- Everything on the "on the page" list in 6.7 can be done from the dashboard, and the timeline matches what the scheduler does.
- On the target PC, on a normal morning with the real jobs, the timeline shows each run as it happened.
- The owner has used each of the seven controls once, with made-up jobs.
- The dashboard comes back by itself after `restart dashboard` and after the PC restarts with nobody logged on. While the scheduler restarts, the dashboard keeps running, the page says the scheduler is not running, and it catches up when the scheduler is back.
- The Dark Reader marker is confirmed on the target PC (main design, section 15, item 5).

## 9. Who decided what

**Owner's decisions (2026-12-10)**

- Stage 2 is the dashboard as designed.
- Stored secrets are their own stage, directly after stage 2 and before SQL.
- For the rest of this stage: "go with your picks".

**Designer's calls, for the owner to check**

- The build order: see, act, edit, drag (5.1, 6.1).
- One state document, asked for every few seconds (5.2).
- The three command-line fixes (6.2).
- The change to a job's first day in the plan (6.3).
- The sentence before a change, made from the rules and the plan, and the three parked behaviours left as built (6.4).
- MarkupSafe's optional compiled speed-up is allowed, after a check on the target PC that is the plan's first task (section 4). This reads the repository's rule "runtime dependencies must be pure Python" as "must work as pure Python"; the rule's wording in `CLAUDE.md` is updated to match in the first pull request.
- `restart dashboard` and `restart all` (6.1).
- The database is the master copy of the jobs, and `jobs load` refuses to undo a change made on the page unless `--replace` is given (6.6).
- What the page offers and what stays on the command line, which narrows the main design's "done when" (6.7).
- Removing a job from the page, and a request for one job (6.1).
- Dragging a job with several times, and no dragging for a job that repeats (6.1).
- No change for a job that prints nothing: its saved output stays empty, and the run output screen says so. A command that also prints what it logs is the way to fill it.
- The page answers only on the PC itself; opening it from another device is out of this stage.
