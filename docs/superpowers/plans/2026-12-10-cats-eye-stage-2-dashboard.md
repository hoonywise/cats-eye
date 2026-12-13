# cats-eye Stage 2 (the dashboard) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A page on the PC itself that shows the day as a live timeline and does everything the command line can do: the seven controls, the job form, run output and settings.

**Architecture:** A third always-on part, `python -m cats_eye dashboard`: a Flask app served by Waitress on `127.0.0.1`, started by the keep-alive as the scheduler is. It reads the database and writes requests, as the command line does. Python builds one "day document" from the same forecast `today` uses, and plain JavaScript only draws it. What a control would do is worked out by running `rules.request` and `forecast.plan` on a copy of the state, never in the browser.

**Tech Stack:** Python 3.12+, Flask 3.1+, Waitress 3.0+, SQLite, plain JavaScript (ES modules, no build step), HTML and CSS. pytest, ruff, pyright. Playwright for Python as an optional extra for a few browser tests on development machines only.

**Spec:** `docs/superpowers/specs/2026-12-10-cats-eye-stage-2-dashboard-design.md` (called "the note" below), which adds to `docs/superpowers/specs/2026-12-08-cats-eye-design.md` (called "the main design"), sections 7, 8, 9, 11, 13, 14 and 15. Where the two disagree the note wins. Executors read both. The three prototypes in `docs/design/prototypes/` are the reference for layout and behaviour.

## As built: pull request A

This part was written when pull request A was finished. Where it differs from the text below, it is what the code does. Tasks 9 and 10 were done in pull request A, while Task 1 waited for the owner; pull request B starts at Task 11.

Order of the work
- Tasks 10 and 9 were done right after Task 3, on the branch of pull request A, while the check on the target PC (Task 1) was waiting. They belong to pull request A now.

The forecast (`forecast.py`), after Tasks 2 and 10
- `PlanItem` ends with `run_id` (the run's id when the run was in the state the plan was given, else None) and `slot` (the run's slot). `forecast.expected_exit_code(job)` is public.
- A job's first day: a run the plan drops as "its earlier run had not finished" while that job's earlier run is running with no expected end is shown as planned, at its due time, with the note `no estimate yet`. The check is made on the state before the tick that drops it.
- A stop request: a run that is running when the plan is made and has `stop_requested` ends at `now`, stopped. Its item keeps the state `running`, has `end == now` and the note `forecast.BEING_STOPPED` ("being stopped"), checked before every other note; `today` words it `running, being stopped`. A removed job's running run is left as it was (running, no end): the plan has no Job for it.
- For anything that draws a running run: no "expected" part when the item's note is `forecast.LONGER_THAN_USUAL` or `forecast.BEING_STOPPED`.

The command line (`today.py`, `cli.py`), after Task 3
- `today.exit_words(tries)`, `today.shares_words(job, shared)`, `today.NO_JOBS`. In `runs`: `failed (exit code 3)`; any other state with a failed try: `<words> (an earlier try failed: exit code 3)`.

The dashboard part (`dashboard/process.py`, `dashboard/app.py`), after Task 4
- `process.run` returns 0 (ended when asked, or on a signal), 3 (another process's `dashboard` heartbeat is fresh, whatever port was asked for; or the port is taken by one), 4 (no time zone), 5 (the port could not be opened), 6 (its server stopped by itself). `dashboard.PROBLEM` holds `port <n> could not be opened (<class name>)`, `its server stopped (<class name>)` or `its server stopped`; a start that opens the port unsets it.
- Every orderly end (asked, a signal, the server stopped) removes the `dashboard` heartbeat. A heartbeat that is still there and stale means the process died.
- `dashboard.END_ASKED` names a dashboard as `f"{pid}:{clock.to_text(heartbeat.started_at)}"`. The dashboard clears its heartbeat before its first beat, so `started_at` is that process's own start. An END_ASKED naming another process is removed once the port is open.
- Waitress sets SO_REUSEADDR on every system, so before `waitress.create_server(app, host=HOST, port=port, threads=4)` `run` opens and closes a plain `socket.create_server((HOST, port))` to find a port in use (Windows would otherwise share it). The server is closed inside Waitress's own loop thread; an error while closing is logged by class name only.
- The app: the Host and Origin names leave the port out when it is 80 (Werkzeug and browsers do). `app.debug` is set False explicitly. An error in a view is logged as `<method> <path> failed: <class name>` with frames through `logs.where(error)`, never the error's text. `create_app(home, clock, tz, *, port, token, boot)` gives every template the token; `base.html` has a `main` block.
- `tests/dash_helpers.py`: `PORT`, `TOKEN`, `ORIGIN`, `app_for`, `client_of`, `client_for`, `post`, `free_port`. Tests that run a real dashboard make the database first (`db.connect(home).close()`): two connections making a brand-new database at the same moment can fail in stage 1's `db.connect`.
- The two parts must never make a brand-new database together: the keeper opens the database itself before it starts either part.

The keep-alive, `doctor` and `restart`, after Task 5
- `dashboard.ENDED_AT = "dashboard.ended_at"`: set to `to_text(clock.now())` at every orderly end of a dashboard, in the write that removes its heartbeat; unset by a start that opens the port. `doctor` with no dashboard heartbeat says `Dashboard: not running; it ended at <moment>` when it is set, and `Dashboard: not running, and it has never run` when it is not.
- `keeper.DASHBOARD_PROBLEM`, `keeper.DASHBOARD_DID_NOT_START`. The keeper looks at the scheduler first, then at the dashboard inside its own `try`; nothing about the dashboard can stop or fail the scheduler's part. A test that runs `keeper.run` and is not about the dashboard saves a fresh dashboard heartbeat first (`dashboard_running(home, now)` in the tests), before each pass when it loops.
- `restart [scheduler|dashboard|all]`; `restart` alone is the scheduler. `restart dashboard` writes `dashboard.END_ASKED` and waits up to `cli.DASHBOARD_STOP_WAIT_S` (15 s).

The day document (`today.py`, `dashboard/day.py`, `GET /api/day`), after Task 6
- `today.Entry`, `today.Shown`, `today.shown(conn, now, tz, day=None, *, state=None)`, `today.PLAN_FAILED`, `today.usual_lengths`. `today.shown` catches exactly `forecast.PlanTooLong` and `rules.DidNotSettle` (both `RuntimeError`s) and then gives the ended runs with `plan_failed` true; any other error goes up. `clock.show_day(day)` gives `Tue Dec 8`.
- `day.document(conn, now, tz, day=None, *, state=None, boot="")` has the shape in the plan's Task 6 (task-6-brief.md, "The document"), with these differences and additions:
  - It raises `day.NoSuchDay(ValueError)` for a day after today (`day.NOT_YET`, "That day has not come yet.") or before `oldest` (`day.NOT_KEPT`, "That day is no longer kept."). Its text is made to be shown. The route answers 400 `{"error": <that text>}`, and 400 with `app.NOT_A_DAY` for a value that is not a date.
  - `day_before` is null on the oldest kept day; `day_after` is null on today.
  - `notices` holds `today.header`'s lines after the first on every day shown (they describe cats-eye now); `PLAN_FAILED` only on today. The eye follows its rules for the day shown.
  - When the plan could not be made, today's summary is the counts only (`1 running, 1 waiting`, or `nothing running`).
  - A removed job that has an entry on the day has a row with `"on": false`.
  - Marks: while a run is running, its last try is the current one (one `run` mark from that try's start to `"now"`), whatever the try's own end. No `expected` mark when the item's note is `forecast.LONGER_THAN_USUAL` or `forecast.BEING_STOPPED`. A try with no end that is not a running run's current try is `bad` from its start to the next try's start, or to the run's end; no mark when neither exists. The one-minute threshold applies to every `wait` mark.
  - For today, rows and the job list use the jobs of the state the plan was made from (a given `state` shows a changed job's new rule).
- Known and left as built, waiting for the owner: a run put back in line after an interruption that then waits its turn has a plan item starting at its FIRST start, so `today` and the document show a planned bar from there. Do not work around it in `dashboard/`.
  - Added in Task 7: the document carries `"today"` (the local day of `now`, as `YYYY-MM-DD`) on every day shown, and each entry of `jobs` carries `"on_words"` (`on` or `off`, from `today.on_words`, which `today.job_lines` also uses). No script does date arithmetic or makes a word.

The home page (`templates/home.html`, `static/*.js`), after Task 7
- `api.js`: `get(path)`, `post(path, body)`. `timeline.js`: `draw(root, doc, rangeId, nowMs)`, `position(range, ms)`. The chosen day is in `?day=YYYY-MM-DD`; the chosen range in `localStorage["cats-eye-range"]`; the theme in `localStorage["cats-eye-theme"]`.
- The app sends `.js`, `.css` and `.svg` with their own content types (Windows would otherwise take them from the registry, and `nosniff` would refuse a script sent as text/plain).
- A piece's label sits after its last mark; when the end of the track would cut it and the full label fits on the left of the piece's first mark, it sits there; otherwise it is cut short. Its `title` always holds the full tip.
- Browser tests: `tests/browser/conftest.py` gives `served` (url, clock, home) and `page` (1280 by 900, headless; it fails a test on a console error or a page error). `pytest.importorskip("playwright.sync_api")` is at the top of each browser test file, not in the conftest. The helpers that run a real dashboard in a thread are in `tests/dash_helpers.py`.

After pull request A's fixes 1 (they override the lines above where they differ)
- `store.one_reading(conn)`: a read transaction (BEGIN ... ROLLBACK) so that every read that makes one document sees the same moment. `day.document` uses it, and `today.shown` when it is called outside a transaction. Nothing is written inside it.
- `dashboard.PROBLEM` is unset by a start that opens the port AND by every beat of a serving dashboard: it always means "why no dashboard is serving".
- Marks: a run the plan makes that ends in the plan without starting (no run yet, a due time, no start, state not `forecast.PLANNED`: skipped or missed) has one `none` mark at its due time. A planned item with no start has no marks.
- Summary: an item whose note is `forecast.LONGER_THAN_USUAL` counts as having no end, so the summary reads `..., no estimate yet for when all is done`.
- An eye with none of the classes `good`, `busy`, `bad` is a neutral grey (the page knows nothing yet, or the dashboard is not answering).

After pull request A's fixes 2 (the review of pull request #6; they override the lines above where they differ)
- `process.run` also returns 7: an error in its own once-a-second loop. It is logged by class name and frames, the server is closed, the heartbeat removed with `ENDED_AT` set, `PROBLEM` is `it ended with an error (<class name>)`, and it prints `The dashboard ended: <that problem>.`. Each step of that last bookkeeping is guarded, so a failing database cannot stop the close.
- `dashboard.SERVING_PORT = "dashboard.serving_port"`, `dashboard.serving_port(conn) -> int | None`: the port the running dashboard opened; set by a start that opens the port, unset at every orderly end. `doctor`'s running line shows it. `port` with no number, when a dashboard is serving on another port than the saved one: `The dashboard is at http://127.0.0.1:<serving>. It will be at http://127.0.0.1:<saved> once it restarts. Run: python -m cats_eye restart dashboard`.
- `oldest` is `today - store.RUNS_KEPT + 1 day`: only whole days are offered (2026-09-10 in the fixture whose today is 2026-12-08).
- `today.exit_words`, mixed case: every failed try in order, joined by `, then `: `failed (no exit code, then exit code 1)`.
- Marks: a run that has not started, is still active in the database, and whose plan item ends without starting (no scheduler has ticked since a stop was asked, or its check's time ran out) takes the item's state and has one `none` mark at its due time.
- The forecast's first-day rule leaves a dropped run skipped when the owner asked to skip that run (a slot skip, or an "after" job's skip, taken once as `rules._after_ended` takes it).
- The command `today` does all its reads in one `store.one_reading`.
- The `keeper` command's help: `start the scheduler and the dashboard if they are not running`.

After pull request A's fixes 3 (the page)
- Labels in a row: every label has an anchor after its piece's last mark; a piece with no marks is anchored after everything else drawn in its row (at the left of the track when it is the row's only piece). A label's room runs to the nearest mark, or label already placed, to its right. Room is given first to pieces that are running or still to come, left to right, then to the others. A label with less than 24 px of room is not shown; its piece's marks hold the full tip as their `title`. A label lying over another piece's mark has no background. A label the end of the track would cut still moves to the left of its piece's first mark when it fits there.
- The eye: its pupil differs by state (a slit for `good`, round for `busy`, wide with a ring for `bad`, none when nothing is known), and its words are shown as text after the name, on every state.
- The last hour of a range is always labelled. A request that has no answer after 10 seconds is given up as `The dashboard is not answering.`, and the page asks again at its usual pace.

For later tasks (found by the review of pull request A; no code yet):
- Tasks 11, 16 and 18: a request the rules accept that leaves the state as it was (`set_shared`) must not be previewed as "Nothing would change."; its preview shows the sentences `said.will` gives for it. (Done in pull request C: a `set_shared` preview lists what the table changes, and says "Nothing would change." only for a table equal to the stored one.)
- Task 20: the refusals of a retime ("it has no run at that time", "it already has a run at that time", the repeat refusal, "that time has already passed") and the earliest time a drag may choose are schedule rules. They go in `rules.py` and are called from `forms.py` and `day.py`, as `rules.move_refusal` is.
- The task that adds the first request that changes something: each dashboard process makes a new token, so a page left open across `restart dashboard` holds an old one. The document's `boot` is there so the page can reload itself, or say so, in place of reporting that the dashboard is not answering.

Found by the review of pull request A and left for later:
- The summary's "all done by about" ignores a planned job that has no start time. A right answer needs the plan to say whether such a job will run today.
- A run put back in line after an interruption that then waits its turn is planned from its first start, and its cut-off try has no mark.
- The keep-alive waits up to 30 seconds on every pass for a dashboard that cannot start, as it does for the scheduler.
- On Windows, two dashboards started in the same instant can both open the port: Waitress's socket can be shared there. Closing this means binding the socket ourselves and handing it to Waitress.
- One document reads the state, the usual lengths and each run's tries more than once.
- `cli.py` builds the "keep-alive or not" sentences twice, once for the scheduler and once for the dashboard.

## As built: pull request B

This part was written when pull request B was merged (pull request #7). Where it differs from Tasks 11 to 14 below, it is what the code does.

What a request would do (`whatif.py`), after Task 11 and the review's fixes
- `whatif.preview(conn, request, now, tz, *, live) -> Preview(refusal, lines, after)`, all read in one `store.one_reading`. `whatif.NOTHING` ("Nothing would change.") is decided in one place: the rules accept and `after == before` (from pull request C, a `set_shared` instead compares its table with the stored one).
- The lines: the request's own sentence (`said.will`) first, and for `off` its warnings; then what differs between `today.plan_of` made from the state before and from the state after, the request's own job first, then by time and name; then the jobs still planned after a run that goes now. When either plan cannot be made, the own lines and `today.PLAN_FAILED` are all that is said.
- Plan items are matched by run id first; the rest by job and slot, and inside a group with no slot, the same start first, then in order. A waiting run that has ended in the state after is said from the state: `<name>'s run will be <words>.` For a move, the moved run gets a line when, in the plan after, it does not start at the time its sentence names (skipped because the earlier run is still busy, or it waits its turn).
- `today.plan_of(conn, state, now, tz)`: the plan to the end of the local day, made as `today.shown` makes it.

Rules and sentences (`rules.py`, `said.py`, `today.py`)
- `rules.WAITING`, `rules.FAILED`, `rules.followers_follow(run)` (returns `run.with_followers`), `rules.move_refusal(state, job_key, now, tz)`, `rules.runs_to_come_today`, `rules.changes_to_come`, `rules.due_after_moves`.
- `said.made_change(before, after, job_key, kind)` finds the change a request made (for a move, matched by `to` and `from` first); `said.followers(jobs, key)`. The move sentence names the run: `Today's 12:00 PM run of Download moves to 7:00 PM.` The command line's `move` prints it too.
- `today.exit_note(run, tries)`: `an earlier try failed: exit code N` under a run in any state other than failed; `today.try_exit_words`, `today.run_words`.
- `logs.scoped(home, part)`: a log file is open only inside the block. `ask._answer_here` opens `scheduler.log` only while it holds the lock (Windows would otherwise keep the file open in the dashboard's process).

The job pane and the controls (`dashboard/pane.py`, `dashboard/app.py`), after Task 12
- `pane.document(conn, key, now, tz, *, live) -> dict | None`: `key`, `name`, `on`, `state`, `today`, `moves`, `controls`, `rules`, `usual`, `runs` (the last `pane.RECENT_RUNS`, 10). A removed job has a pane: its Stop works, its other controls are shown switched off with the rules' `there is no job called` reason. None (the route's 404) only for a key that was never a job.
- `app.PAGE_KINDS = {run_now, skip, move, stop, on, off}`; `_PAGE_ARGS` gives each kind's allowed `args` and their types. A body is checked for its shape only (`NOT_A_REQUEST`); what the values mean is for the rules.
- `POST /api/preview` answers `{"refusal", "lines"}`. `POST /api/requests` sends as the command line does (`ask.send`, waiting up to `PAGE_WAIT_S`, 5 s) and answers `{"outcome", "lines"}`: `said.done`'s lines when done, else `said.not_done`'s sentence.
- Late starts in the pane read `no alert: late starts are not emailed` when the job does not email them.

The run page (`GET /runs/<id>`, `templates/run.html`), after Task 14
- Its own classes (`ce-runpage`, `ce-runpage-state`, `ce-runpage-times`). Each try shows its own exit code, `succeeded (exit code 0)` included; a try with no result is `running` when it is the running run's last try, else `interrupted`. A running try with no output yet says `Nothing printed yet.` (`OUTPUT_NOT_YET`).
- Output is read only inside `home/output` (every `..` and link resolved), the last `OUTPUT_SHOWN_BYTES` (200 KB) with `OUTPUT_CUT` said; bytes that are not UTF-8 are replaced. A file that cannot be read says `The output of this try could not be read.` and is logged by class name.

The page (`static/*.js`, `templates/base.html`), after Task 13 and the review's fixes
- `api.js` errors carry `status` (0 when no answer came) and `answered` (true only when the dashboard's JSON carried the `error`). `NOT_ANSWERING`; the long line shown while asking again is `The dashboard is not answering. It may be restarting. This page will catch up by itself.`
- `dialog.js`: `ask(title, body)` previews, sends on "Do it", and resolves true when the answer says done (false when closed before "Do it"); `SENT` is dispatched on `document` once a request has gone; `reloadWhenFree()`. The dialog's markup and its fixed sentences are in `base.html`. A 403 after the dashboard restarted (the day document's `boot` differs from `<meta name="cats-eye-boot">`) says `Not done: the dashboard has restarted. This page will reload.` and reloads on close.
- `pane.js`: `chosenJob()`, `choose(key)`, `sync()`, `askPane()`. `dom.js`: `make(tag, className, text)`, `part(...)`. `home.js`: `refresh()`.
- Job names are buttons, so the keyboard reaches them; a row drawn again keeps the focus on its job's name. A run picked for Move that is no longer offered is forgotten. The day is drawn before the pane, and an error in the pane's ask does not stop the day's redraw.

Found by the review of pull request B (#7) and left for later (minor):
- A "Do it" whose answer takes longer than `PAGE_WAIT_S` but less than the scheduler's 10 s give-up says "not answering" though the request may be carried out; a second press is refused harmlessly.
- `today.last_words` (the jobs list's "last") picks the latest ended run by due time, not by when it ended. Fixed in pull request C.
- Tests: the 0.5 s window in the refresh test (fixed in pull request C: a long poll pace in that test, so only the ask made at once can satisfy it); the log rotation test proves nothing on macOS; the Tab loop is copied in two browser tests.
- Reads: `plan_of` reads the state twice per preview; the pane makes one tries query per recent run (fixed in pull request C); `timeline.js` keeps each row's data twice (fixed in pull request C).

## As built: pull request C

This part was written when pull request C was merged (pull request #8). Where it differs from Tasks 16 to 18 below, it is what the code does.

The rules (`rules.py`), after Task 16 and the review's fixes
- `_take_jobs(state, jobs, says_on, now)` is the one way the jobs change: `load_jobs`, `save_job` and `remove_job` all use it.
- `save_job`: refused with `the job needs a key` for an empty key. Its `args` may hold `was`, the entry the form was filled from (`rules.entry_of`); when the job's entry differs from it, refused with `<name> was changed since this form was opened. Open it again to see the change`. The command line never sends `was`.
- `rules.Refusal(str)`: a refusal that names several mistakes; its text is them joined with `; `, and `mistakes` keeps each whole (a mistake can itself hold `; `). `rules.mistakes_of(refusal)` gives the list, one a line. `save_job` refuses with one.
- `rules.entry_of(job)`: the job's entry as a jobs file holds it, without `on`. `forms.entry_of` calls it.
- The undo refusal of `load_jobs` reads `these jobs were last changed on the page, and this file would undo that: <names>. To keep a copy of the jobs as they are now, run jobs save first; to load this file anyway, add --replace`.
- Known and left as built: a load replaces the shared table, so a name or an unused thing set on the settings page goes without a word (a used thing must be in the file). Guarding it means the shared things joining `State`.

The store, the scheduler and the command line
- Database version 3 adds `jobs.changed_on_page`. `store.job_keys(conn)` gives every key the database has held, removed jobs included. `store.tries_of(conn, run_ids)` reads the tries of several runs at once.
- `ask.NOW_OR_NEVER` holds `run_now`, `shutdown`, `save_job`, `remove_job`, `set_shared` and `load_jobs`: when no scheduler answers in time the request is cancelled and the answer is `Not done: the scheduler did not answer.`
- `jobs load` asks `rules.request` on the current state before it sends, so a file the rules refuse is refused with their reason and nothing is sent.
- `today.last_words` picks the run that ended last. The mail sentences shared by `mail set` and the page are in `mail.py`; `doctor.LABELS` holds the checks' level words.

What a request would do (`whatif.py`)
- A `set_shared` preview compares the table with `store.shared(conn)`: `whatif.NOTHING` for an equal table, else its own sentence and one line per difference (`said.shared_changes`: `<key> will be added.`, `<key> will be added, named <name>.`, `<key> will be renamed <name>.`, `<key> will lose its name.`, `<key> will be removed.`).
- `save_job` can give its job's runs new slots, so that job's runs are matched in order across slots (`A moves from about 10:00 AM to about 11:00 AM.`). A moved time that the plan after will skip is said.

The routes (`dashboard/app.py`, `dashboard/forms.py`), after Tasks 17 and 18
- A new job's form document is `GET /api/new-job` (`?name=` gives the key made from it), not `/api/jobs/new/entry`, which is the entry of a job whose key is `new`. The suggested key avoids every key in `store.job_keys`.
- `POST /api/preview` answers `{"refusal", "mistakes", "lines"}`, and for `save_job` also `"warning"`.
- `GET /api/settings` gives `"user": ""` when the stored user equals the sender, so a later change of "Send from" also changes who signs in.
- `forms.PART_OF_RULE`, `forms.edit_link(key, label)`, `forms.EMAIL_EVENTS`, `forms.defaults()`. `forms.folder_warning` uses `os.path.isdir`: a folder that cannot be looked at is warned about, never an error.
- Ruling (said in the pull request for the owner): the page may run `doctor`'s checks. The anti-goal "the dashboard never starts or stops a process" is about cats-eye's parts and the jobs; the checks are short read-only commands that end within the request.

The page (`static/*.js`, templates)
- `api.js`: `post(path, body, { within })`; the test send and the checks wait up to 2 minutes. `dialog.restartedBy(error)` is the one test for "the dashboard has restarted", used by the dialog, the form and settings. `<html data-every-ms>` lets a test set how often the home page asks.
- The form sends the values box as it was loaded unless it was edited, ticks and typed shared things without repeats, and the tries and "counted from" as text fields. A refusal shows `mistakes`, one a line.

Found by the review of pull request C (#8) and left for later (minor):
- After "Do it" on an unchanged shared table the outcome says `The shared things are saved.`, though the preview said `Nothing would change.` (fixed in pull request D: it says `Nothing was changed.`).
- With no shared things in the table, the form reads `It uses these shared things, one job at a time:  and a new one called` (fixed in pull request D: `It uses a shared thing, one job at a time, called`).
- The password is put in the password store before the settings are saved, as `mail set` does.
- A failed refresh after a successful mail save; `jobs load` asks the rules twice; `send_test` reads the settings twice; the edit page reads every job; the jobs list's "last" looks at ten runs by due time (an every-minute job running for more than ten minutes).
- A removed job's pane shows its controls switched off (the owner's taste, left as built).

## As built: pull request D

This part was written before pull request D (#9) was merged. Where it differs from Tasks 20 and 21 below, it is what the code does.

The rules (`rules.py`)
- `rules.NEW_TIME_STEP_MIN` (5); `rules.earliest_new_time(now, tz)`: the first moment at or after `now` whose local clock is a whole step.
- `rules.retime_refusal(state, job_key, from_at, to_at, now, tz)`: why a set time cannot change from now on, in this order: `_has_no_time`'s words; `it repeats, so it has no set time to change`; `it has no run at that time`; `that time has already passed`; `it already has a run at that time` (one of its times, by clock or by moment, or the start of another of today's runs to come).
- `rules.time_at(job, moment, tz)`: the job's time whose run is at `moment`: among those, the one whose clock reads the moment first, then a time in the spring-forward gap (a 02:30 job runs at 3:00 that day).
- `rules.clock_time`, `rules.NOT_A_TIME`: `move`'s reading of HH:MM, shared with the page's retime.
- A save from the page (`save_job`) keeps the unused changes of the job for the times its new rule still has (`_for_times_kept`), but not a move onto one of the new rule's times today. `load_jobs` drops them all, as in stage 1.

What a drag becomes (`dashboard/forms.py`, `dashboard/app.py`)
- `forms.Refused`; `forms.move_request(job, from_at, to_at, now, tz)`: a `move` in clock times, refused with `forms.ONLY_TODAY` for a moment not on today and `forms.TWICE_TODAY` for the second copy of a repeated hour; seconds are dropped. `forms.retime_request(state, job_key, from_at, to_at, now, tz, to_time=None)`: a `save_job` with that one time replaced and `was` set; `to_time` (the time typed in the pane) is saved as typed. `forms.today_at(text, now, tz)`.
- The page kind `retime` takes `from_at`/`to_at` (a drag) or `from`/`to` (the pane's Move dialog); `move` takes either too, never a mix. A moment more than 400 days from now is not a moment. The preview of a move or retime given as moments also answers `day` (the day as it would be, read in the same reading as the preview), `to_label` and `question` (`Move B from 10:00 AM to 11:50 AM?`).

The day document (`dashboard/day.py`)
- Each piece has `drag` (`from_at` its slot, `at` where it would now start, `min_at`, `step_s`) or `no_drag` (the sentence). Whether a run can move is the rules' answer (`runs_to_come_today`, `move_refusal`); `day.py` only chooses the sentence. A piece with no run whose time passed says `Its time has passed, so it cannot be moved.`

The page (`static/drag.js`, `home.js`, `dialog.js`)
- `home.js`: `pause()` holds only the timeline and the range buttons; the rest of the page keeps updating. `resume()` draws the latest day; `resumeWithNext()` keeps a done drag's preview until the next day comes; `drawPreview(day, range)` keeps the rows in their places; `drawActual(range)` draws the real day under a refused or failed preview.
- `drag.js`: one preview ask on its way at a time, the latest moment asked when it returns; the moment follows the pointer that pressed (others are ignored; Escape stops the drag), never moves against it, and is the run's own `at` when the pointer is back within half a step. A drop waits for an ask on its way. `#pop` asks the question; after a refused "From now on", "Just today" is offered again (in the pane's dialog too).

Found by the review of pull request D (#9) and left for later (minor):
- After "Do it" on shared things already so, `Nothing was changed.` is judged before the send.
- Each preview answer draws the whole timeline (rows compare once).
- A save from the page also drops a move onto a new time whose own run was moved away today.

## Global Constraints

- Nothing from any organization in the repository: test data, screenshots and examples use made-up jobs. Use the names the tests already use (Build, Refresh, Publish, Download, Load, Report, shared thing `bi-token`).
- Every process starts as `python -m cats_eye ...`. `pyproject.toml` never gets `[project.scripts]`.
- Runtime dependencies must work as pure Python: nothing to compile on install, and no compiled part that is required. This stage adds exactly two: `flask>=3.1` and `waitress>=3.0`.
- Rules stay in `rules.py` and the forecast in `forecast.py`. No rule and no part of the plan is worked out in JavaScript or in `dashboard/`. JavaScript turns moments into positions and draws; every word and every time shown is made in Python, in the PC's local time.
- The dashboard never starts or stops a process. It reads the database and writes requests, as the command line does.
- The scheduler's behaviour does not change in this stage. In particular these three stay as built: turning off a job while it runs does not stop the run; skipping a job that is off is accepted and kept for its next time; a run asked for by hand is skipped when its job is turned off before it starts.
- No build step, no Node, no launcher program.
- The dashboard listens on `127.0.0.1` only, refuses a request whose Host header is not the local address, requires a secret token issued to the page on every request that changes something, accepts such requests only from its own pages, and sends no headers that let another site read its answers. There is no sign-in. These hold from the first pull request.
- The scheduler, the runner, the keeper and every command except `dashboard` must work when Flask or Waitress is missing or broken: none of them imports either.
- Every state has a shape or symbol and a word, never colour alone.
- Passwords are never in the database, a jobs file, a log, an email or a page. The mail password is written to the operating system's password store and is never shown back.
- The dashboard is started by the keep-alive in a session with nobody logged on, and must work from there.
- Tests pass on macOS and on Windows. GitHub's automatic checks are switched off for this repository, so each pull request is run on a Windows machine before it is merged.
- Tests never touch the real data folder or the real password store: they use the `home` fixture and the fake keyrings in `tests/conftest.py`, and never connect to a real mail server.
- Words shown to a person are plain sentences, and use the state names of `model.WORDS`.
- Before every commit all four are green: `ruff check .`, `ruff format --check .`, `pyright`, `.venv/bin/python -m pytest -q`.

## Calls this plan makes where the note leaves it to the builder

Each is the builder's call, for the owner to check when reviewing the plan.

1. **The default port is 2287** (c-a-t-s on a phone keypad). `python -m cats_eye port` prints the address; `python -m cats_eye port 8080` saves another port, used from the next `restart dashboard`.
2. **`restart dashboard` waits for the keep-alive**, as `restart` does for the scheduler, so the page can be gone for up to 5 minutes after an update. Starting it from the owner's own session would tie it to that session.
3. **The label on the timeline is a symbol and the same words `today` prints**, so the page and the command line can be compared word for word.
4. **The eye is red when something needs attention**: the scheduler is not running, a job's latest run of the day failed, timed out, was interrupted or was missed, or a run is waiting to try again. Otherwise amber while anything runs or waits, otherwise green. Red wins over amber.
5. **Every banner arrives in pull request A**, not B. The line "The scheduler is not running", which checkpoint A needs, comes from the same list as the mail and keep-alive banners.
6. **The job list shows the five days before today** for each job, the same five days the page offers as earlier days. A date field reaches any day that is still kept.
7. **The plan treats a run that was asked to stop as ending at once, stopped** (Task 10, in `forecast.py`). Without this the sentence before "stop" could not name the jobs after it that will be skipped. The scheduler is not touched.
8. **Run now has a tick box, "then run the jobs that start after it".** "Run again after a failure" is the same request with the box ticked, offered on a job whose latest run failed or timed out.
9. **A shared thing named in a job's form is created if it does not exist.** Settings can rename a shared thing, and remove one that no job uses.
10. **`jobs load` also refuses to bring back a job that was removed on the page**, unless `--replace` is given. The note names only jobs changed on the page; a removal undone by an older file is the same surprise.
11. **Browser tests use Playwright for Python**, installed only on development machines as the extra `browser`. It needs no Node install, but it carries its own driver program, so it is never installed on the target PC, where those tests are skipped. Selenium is the alternative if the owner prefers no bundled driver.
12. **A final check on the target PC after pull request D** covers what C and D add (the form, settings, the test email from the page, dragging). The note names checkpoints only after A and B; its "done when" list needs these tried there too.
13. **The mark for a run that never started** (skipped, missed) is a small hollow cross at its due time, with its words beside it.

## File structure

```
pyproject.toml                 + flask, waitress; the optional extra "browser"
CLAUDE.md                      the pure-Python rule, reworded
src/cats_eye/
  forecast.py                  first-day plan (Task 2); a stop request in the plan (Task 10)
  today.py                     entries shared with the page; exit codes; shares (Tasks 3, 6)
  cli.py                       dashboard, port, restart [what], jobs load --replace
  keeper.py                    also starts the dashboard
  doctor.py                    also reports the dashboard
  ask.py                       send a request and wait for its answer (from cli.py, Task 9)
  said.py                      the sentences for a request, shared by the command line and the page (Task 9)
  whatif.py                    what a request would do: refusal, effects, the state after (Task 11)
  rules.py                     move_refusal (Task 12); save_job, remove_job, set_shared, load --replace (Task 16)
  model.py, db.py, store.py    a job last changed on the page (Task 16)
  dashboard/
    __init__.py                names only: settings keys, the default port, the address. No Flask.
    process.py                 run(): the server thread, the heartbeat, ending when asked
    app.py                     create_app(): the security rules and every route
    day.py                     the day document
    pane.py                    the job pane document (Task 12)
    forms.py                   a job as a form entry; "from now on" for a drag (Tasks 17, 20)
    templates/                 base.html, home.html, run.html, job_form.html, settings.html, error.html
    static/                    cats-eye.css, theme.js, api.js, timeline.js, home.js, pane.js,
                               dialog.js, form.js, settings.js, drag.js, eye.svg
tests/
  dash_helpers.py              a test app, a client that sends the token, a free port
  test_dashboard_app.py        security rules and pages
  test_dashboard_process.py    the process: heartbeat, ending, port in use
  test_dashboard_day.py        the day document
  test_dashboard_pane.py       the pane document and the control routes
  test_dashboard_runs.py       the run output page
  test_dashboard_forms.py      the job form routes and helpers
  test_dashboard_settings.py   settings
  test_ask.py, test_whatif.py, test_rules_jobs.py
  browser/                     conftest.py and a few Playwright tests; skipped where Playwright is missing
```

## Pull requests and owner checkpoints

| Pull request | Branch | Tasks | Then |
|---|---|---|---|
| A. See | `stage-2-see`, from `stage-2-design` | 1 to 10 | Owner checkpoint A on the target PC |
| B. Act | `stage-2-act`, from `main` | 11 to 15 | Owner checkpoint B on the target PC |
| C. Edit | `stage-2-edit`, from `main` | 16 to 19 | |
| D. Drag | `stage-2-drag`, from `main` | 20 to 22 | Final check on the target PC |

Each pull request ends the same way (its last task says so): the four checks green on the Mac; a quick `/code-review`; the branch run on Windows; the pull request opened; `/crosscheck:review <PR#>` once, each finding triaged as valid, wrong or minor, the valid Critical and Important ones fixed and pushed to the same pull request; then merged with a merge commit. Pushing, opening and merging need the owner's go-ahead, asked once for all four when the plan is approved.

**The Windows run.** As in stage 1: a git bundle of the branch goes to the test clone on the owner's own Windows machine, which is not the target PC. There: `python -m pip install -e ".[dev,browser]"`, once `python -m playwright install chromium` (with `PLAYWRIGHT_BROWSERS_PATH` set as below, so the browser is kept inside the test clone), then `python -m pytest -q` on Python 3.13 and on 3.12, with `PYTHON_KEYRING_BACKEND=keyring.backends.null.Keyring` and `PLAYWRIGHT_BROWSERS_PATH` set to a folder inside the test clone. No scheduled task is created, the real Credential Manager is not used and nothing outside the test clone is touched. The Python tests must pass. The browser tests must pass if Chromium starts there; if it does not, say so in the pull request.

**The target PC** has no SSH. The owner's Claude session there does each step, with the owner's yes for anything that changes something, and reports back. Real job names stay on that PC.

## Review Focus

Five things the specs imply that are most likely to bite. Each has its test in the task named.

1. **A job name, a command or run output that contains HTML** (`<b>`, `<script>`, quotes) is shown as text and never runs. Tests in Task 7 (no `innerHTML` in any script; a job named `<b>Build</b>` shown as typed) and Task 14 (output shown escaped).
2. **A control pressed on a page that is out of date**: the state changed since the sentence was shown. The rules refuse, the page shows their reason, and nothing breaks. Test in Task 12.
3. **A plan that cannot be made** (the forecast stops after 20,000 steps and raises). The page still shows what has happened today, with a line that says the plan could not be worked out. Test in Task 6.
4. **A day that is 23 or 25 hours long.** The hours on the whole-day view are each local hour that exists, and a bar sits at its real moment. Test in Task 6.
5. **Run output that is very large or is not valid UTF-8.** The page shows the end of it, says that it did, and replaces bytes it cannot read. Test in Task 14.

---

## Pull request A: see

### Task 1: The check on the target PC

This task is done by the controller with the owner's session on the target PC. It is not given to an implementer, and it changes nothing in the repository. Tasks 2 and 3 do not use Flask and may go ahead while it waits. **Task 4 and everything after it wait until this passes.**

**What it settles:** whether Flask and Waitress install and serve a page on the target PC with nothing blocked and nothing reported, MarkupSafe's optional compiled part included (the note, section 4).

- [ ] **Step 1: Ask the session on the target PC to look first.** Do other virtual environments on that PC already load compiled modules (`.pyd` files from packages such as numpy or pandas) in jobs that run every day with nothing reported? It answers yes or no with what it looked at. Nothing is installed in this step.

- [ ] **Step 2: With the owner's yes there, make a throwaway virtual environment.** In the data folder, never the live one: `<data folder>\flask-check\venv`, made with the same signed Python the live environment uses. Install with `venv\Scripts\python.exe -m pip install "flask>=3.1" "waitress>=3.0"`. No launcher is run at any point.

- [ ] **Step 3: Serve one page with it.** The session saves this as `<data folder>\flask-check\check.py` and runs it with the throwaway environment's `python.exe`:

```python
import importlib
import importlib.metadata as md
import sys
import threading
import urllib.request

from flask import Flask, render_template_string
from waitress import create_server

app = Flask(__name__)


@app.get("/")
def page():
    return render_template_string("<p>{{ word }}</p>", word="<ok>")


server = create_server(app, host="127.0.0.1", port=0)
threading.Thread(target=server.run, daemon=True).start()
url = f"http://127.0.0.1:{server.effective_port}/"
print("served:", urllib.request.urlopen(url, timeout=10).read().decode())
server.close()
try:
    importlib.import_module("markupsafe._speedups")
    print("compiled part: loaded")
except ImportError as error:
    print("compiled part: not loaded,", type(error).__name__)
print("python:", sys.version.split()[0], sys.executable)
for name in ("flask", "waitress", "werkzeug", "jinja2", "markupsafe"):
    print(name, md.version(name))
```

Expected: `served: <p>&lt;ok&gt;</p>`, then whether the compiled part loaded, then the versions.

- [ ] **Step 4: Look for anything blocked or reported.** The session checks, for the minutes of steps 2 and 3, the same places a blocked launcher showed up in stage 1.

- [ ] **Step 5: Record the result in the ledger and decide.**

| Result | What follows |
|---|---|
| The page is served, and nothing is blocked or reported | Pass. The install line for the target PC is the ordinary one: `python -m pip install -e .` |
| The page is served, but the compiled part is blocked or reported | The session makes a second throwaway environment, installs with `python -m pip install --no-binary markupsafe "flask>=3.1" "waitress>=3.0"`, checks that no `_speedups*.pyd` exists in it, and repeats steps 3 and 4. A pass makes that the install line for the target PC, written into Task 8's checkpoint steps. |
| Neither way passes | Stop. Nothing is built on Flask. Bring it to the owner: it is a design question. |

The throwaway folders are left in place (nothing is deleted without the owner asking).

### Task 2: A job's first day in the plan

**Files:**
- Modify: `src/cats_eye/forecast.py`
- Test: `tests/test_forecast.py`, `tests/test_today.py`

**Interfaces:**
- Consumes: `rules.STILL_BUSY`, `forecast.plan`, `forecast._Day`.
- Produces: `PlanItem` gains two fields at the end, both defaulting to `None`: `run_id: int | None` (the id of the run when it already exists in the state the plan was given, else `None`) and `slot: datetime | None` (the run's `slot`). `forecast._exit_code` is renamed `forecast.expected_exit_code(job: Job) -> int` and is public. Later tasks use all three.

The rule (the note, 6.3): a run the plan drops with the reason `rules.STILL_BUSY`, **at a moment when that job's earlier run is running in the plan with no expected end**, is not shown as skipped. Its item is `PlanItem(job_key, PLANNED, start=run.due_at, end=None, note=NO_ESTIMATE, due=run.due_at)`. Every other skip stays as it is: a drop while the earlier run has an expected end, or while the earlier run is waiting, is still "skipped: its earlier run had not finished". `rules.py` is not touched.

- [ ] **Step 1: Write the failing tests** in `tests/test_forecast.py`

```python
def test_a_later_run_of_a_job_with_no_length_is_planned_not_skipped():
    w = World(job("a", start=at("07:00", "12:00")), start=local(6))
    items = forecast.plan(w.state, local(6), local(23, 59), LA, {"a": None})
    assert [(i.state, i.start, i.end, i.note, i.due) for i in items] == [
        ("planned", local(7), None, "no estimate yet", local(7)),
        ("planned", local(12), None, "no estimate yet", local(12)),
    ]


def test_a_later_run_is_still_skipped_when_the_earlier_run_has_an_expected_end():
    w = World(job("a", start=every("5m", start="07:00")), start=local(6, 58))
    items = forecast.plan(w.state, local(6, 58), local(7, 6), LA, {"a": 600})
    assert [(i.state, i.note, i.due) for i in items] == [
        ("planned", "", local(7)),
        ("skipped", rules.STILL_BUSY, local(7, 5)),
    ]


def test_a_job_after_a_first_day_job_still_has_no_time():
    w = World(job("a", start=at("07:00", "12:00")), job("b", start=after("a")), start=local(6))
    plan = forecast.plan(w.state, local(6), local(23, 59), LA, {"a": None, "b": 60})
    assert [(i.job_key, i.start, i.note) for i in plan if i.job_key == "b"] == [
        ("b", None, "after A")
    ]


def test_a_job_that_shares_with_a_first_day_job_still_waits():
    w = World(
        job("a", start=at("07:00", "12:00"), shares=("t",)),
        job("c", start=at("08:00"), shares=("t",)),
        start=local(6),
    )
    plan = forecast.plan(w.state, local(6), local(23, 59), LA, {"a": None, "c": 60})
    assert [(i.start, i.note) for i in plan if i.job_key == "c"] == [(None, "waits its turn")]


def test_an_item_names_its_run_once_the_run_exists():
    w = morning()
    by_job = {i.job_key: i for i in forecast.plan(w.state, local(9, 30), local(9, 31), LA, USUAL)}
    assert by_job["refresh"].run_id == w.run("refresh").id
    assert by_job["refresh"].slot == local(8, 45)
```

Add one more, `test_a_run_the_plan_makes_has_no_run_id`: in the first test's plan, every item has `run_id is None` and `slot == due`.

In `tests/test_today.py`, `test_a_first_day_shows_its_later_run_as_planned`: save a world with job `a` at 07:00 and 12:00 and no estimate (`saved(home, w)`), then `today.rows(conn, local(6), LA)` is `[Row("7:00 AM", "A", "planned, no estimate yet"), Row("12:00 PM", "A", "planned, no estimate yet")]`.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_forecast.py tests/test_today.py -q`
Expected: the first test fails with the second item `("skipped", None, None, "its earlier run had not finished", ...)`; the `run_id` tests fail with `AttributeError`.

- [ ] **Step 3: Implement in `forecast.py`.** In `_Day._tick`, after `rules.tick`, note each run that is new in this tick, is `SKIPPED` with the reason `rules.STILL_BUSY`, and whose job has a `RUNNING` run with no entry in `self.ends`. `items()` gives those the item above. `items()` also fills `run_id` (the run's id when it is in `self.given.runs`, else `None`) and `slot`. Rename `_exit_code`.

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/cats_eye/forecast.py tests/test_forecast.py tests/test_today.py
git commit -m "feat: a job's first day is planned without calling its later runs skipped"
```

### Task 3: What the command line gains

**Files:**
- Modify: `src/cats_eye/today.py`, `src/cats_eye/cli.py`
- Test: `tests/test_today.py`, `tests/test_cli_jobs.py`

**Interfaces:**
- Produces, in `today.py`, for the page to use later:
  - `exit_words(tries: Sequence[Try]) -> str`: `""` when no try has the result `"failed"`; `"exit code 3"` for one failed try; `"exit codes 3, 1"` for several different codes, in the order they first happened; a failed try with no exit code counts as `"no exit code"`.
  - `shares_words(job: Job, shared: Mapping[str, str | None]) -> str`: `""` when the job shares nothing, else `"shares "` and each thing's name (its key when it has no name), joined with `", "`.
  - `NO_JOBS = "No jobs are loaded."`

The three fixes (the note, 6.2):
- `runs`: a run's words gain the exit codes of its failed tries: `failed (exit code 3)`; `succeeded (an earlier try failed: exit code 3)`.
- `jobs list`: each line gains the shares words as a part of its own, after how the job starts, and no part when the job shares nothing.
- `jobs list` with no jobs prints `No jobs are loaded.`

- [ ] **Step 1: Write the failing tests**

In `tests/test_today.py`:

```python
def _try(number, result, exit_code):
    return Try(number, 1, number, local(9), local(9, 1), exit_code, result, "o")


def test_exit_words():
    assert today.exit_words([_try(1, "succeeded", 0)]) == ""
    assert today.exit_words([_try(1, "failed", 3)]) == "exit code 3"
    assert today.exit_words([_try(1, "failed", 3), _try(2, "failed", 3)]) == "exit code 3"
    assert today.exit_words([_try(1, "failed", 3), _try(2, "failed", 1)]) == "exit codes 3, 1"
    assert today.exit_words([_try(1, "failed", None)]) == "no exit code"
    assert today.exit_words([_try(1, "timed_out", None)]) == ""


def test_shares_words():
    plain, sharing = job("a"), job("b", shares=("bi-token", "disk"))
    assert today.shares_words(plain, {}) == ""
    assert today.shares_words(sharing, {"bi-token": "BI token", "disk": None}) == (
        "shares BI token, disk"
    )
```

In `tests/test_cli_jobs.py`, three tests through `run_cli`:
- `test_runs_shows_the_exit_code_of_a_failed_try`: a run of `refresh` that failed with exit code 3 (a world where `w.finish("refresh", exit_code=3)`, saved with a try row whose `exit_code` is 3 and `result` is `"failed"`); `runs refresh` prints a line that contains `failed (exit code 3)`.
- `test_jobs_list_shows_what_a_job_shares`: after `loaded(home, tmp_path)`, the line for Dashboard refresh contains `   shares bi-token   ` and the line for Warehouse build does not contain `shares`.
- `test_jobs_list_says_when_there_are_no_jobs`: on a new data folder `jobs list` prints exactly `No jobs are loaded.\n` and returns 0.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_today.py tests/test_cli_jobs.py -q`
Expected: FAIL, `today` has no `exit_words`.

- [ ] **Step 3: Implement** the three functions and constant in `today.py`, use them in `_run_line` and `job_lines`, and print `NO_JOBS` in `cli._jobs_list` when there are no lines.

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass. An older test that compares a whole `jobs list` or `runs` line is updated to the new line.

- [ ] **Step 5: Commit**

```bash
git add src/cats_eye/today.py src/cats_eye/cli.py tests/test_today.py tests/test_cli_jobs.py
git commit -m "feat: runs shows exit codes, jobs list shows shares and says when it is empty"
```

### Task 4: The dashboard part: the process, the app and its security rules

Not started until Task 1 has passed.

**Files:**
- Create: `src/cats_eye/dashboard/__init__.py`, `src/cats_eye/dashboard/process.py`, `src/cats_eye/dashboard/app.py`, `src/cats_eye/dashboard/templates/base.html`, `src/cats_eye/dashboard/templates/error.html`, `src/cats_eye/dashboard/static/cats-eye.css`, `src/cats_eye/dashboard/static/eye.svg`
- Create: `tests/dash_helpers.py`, `tests/test_dashboard_app.py`, `tests/test_dashboard_process.py`
- Modify: `pyproject.toml`, `CLAUDE.md`, `.gitignore`, `src/cats_eye/cli.py`, `tests/test_cli.py`

**Interfaces:**

```python
# cats_eye/dashboard/__init__.py  (imports nothing from Flask or Waitress)
HOST = "127.0.0.1"
DEFAULT_PORT = 2287
PORT_SETTING = "dashboard.port"
PROBLEM = "dashboard.problem"      # why the dashboard could not start; unset after a good start
END_ASKED = "dashboard.end_asked"  # "<pid>:<started_at as clock.to_text>": that dashboard should end
BEAT_EVERY_S = 5

def port_of(conn: sqlite3.Connection) -> int: ...      # the saved port, else DEFAULT_PORT
def address(port: int) -> str: ...                     # "http://127.0.0.1:2287"

# cats_eye/dashboard/app.py
TOKEN_HEADER = "X-Cats-Eye-Token"
def create_app(home: Path, clock: Clock, tz: tzinfo, *, port: int, token: str, boot: str) -> Flask: ...

# cats_eye/dashboard/process.py
def run(home: Path, clock: Clock, *, port: int | None = None,
        sleep: Callable[[float], None] = time.sleep, max_loops: int | None = None) -> int: ...
```

`run` returns 0 when it ended on request or on SIGINT or SIGTERM, 3 when a dashboard is already running, 4 when the PC's time zone could not be read (it prints `scheduler.NO_ZONE`), and 5 when the port could not be opened.

```python
# tests/dash_helpers.py
PORT = 2287
TOKEN = "test-token"
ORIGIN = f"http://127.0.0.1:{PORT}"
def app_for(home: Path, clk: Clock | None = None) -> Flask: ...   # clock: FakeClock(local(9, 30)); zone LA; boot "test"
def client_of(app: Flask) -> FlaskClient: ...   # every request goes to ORIGIN unless it names a base_url
def client_for(home: Path, clk: Clock | None = None) -> FlaskClient: ...  # client_of(app_for(home, clk))
def post(client: FlaskClient, path: str, body: object) -> TestResponse: ...  # JSON, with the token and Origin
def free_port() -> int: ...
```

**How the process works.** `run` reads the zone, makes the token (`os.urandom(32).hex()`) and the boot id (`os.urandom(8).hex()`), makes the app, and opens the server with `waitress.create_server(app, host=HOST, port=port, threads=4)`. Waitress's loop runs in a daemon thread (`server.run`). The main thread loops once a second: every `BEAT_EVERY_S` it writes the heartbeat `store.beat(conn, "dashboard", os.getpid(), now)`, and each pass it reads `END_ASKED`. When that names this process (its pid and the `started_at` of its own heartbeat), or a signal came, it calls `server.close()`, removes its heartbeat and the setting if it was asked to end, and returns. `END_ASKED` naming another process is removed at the start. When the port cannot be opened: if another process's dashboard heartbeat is fresh it prints `The dashboard is already running.` and returns 3; otherwise it sets `PROBLEM` to `port <number> could not be opened (<the error's class name>)` and returns 5. A start that opens the port unsets `PROBLEM`. Flask and Waitress are imported inside `run`, not at the top of any module the rest of cats-eye imports. Its log is `logs/dashboard.log` through `logs.setup(home, "dashboard")`, with Waitress's own logger sent there too. There is no access log.

**The security rules,** all in one `before_request` and one `after_request` in `create_app`:
- Host: `request.host` must be exactly `127.0.0.1:<port>` or `localhost:<port>`. Anything else: 403.
- A request that is not GET or HEAD must carry `X-Cats-Eye-Token` equal to the token (compared with `hmac.compare_digest`), and an `Origin` header equal to `http://127.0.0.1:<port>` or `http://localhost:<port>`. Anything else, a missing Origin included: 403. OPTIONS gets 403 too.
- Every answer carries `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cross-Origin-Resource-Policy: same-origin`, and `Content-Security-Policy: default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'`. Pages and JSON carry `Cache-Control: no-store`; files under `/static/` carry `Cache-Control: no-cache`. No answer ever carries an `Access-Control-` header.
- The policy above allows no inline script and no inline style, so templates have neither.
- The token is given to the page as `<meta name="cats-eye-token" content="...">` in `base.html`, and appears in no JSON answer.
- Debug mode is never on. An error in a view is logged and answered with `error.html` (for a path under `/api/`, with `{"error": "Something went wrong. The dashboard log has details."}`), status 500, with no traceback and none of the error's own text.

In this task the only page is `/`, a shell from `base.html` that says "cats-eye". `base.html` has `<meta name="darkreader-lock">`, `<meta name="color-scheme" content="light dark">`, the token meta, the stylesheet link and the icon link.

- [ ] **Step 1: Add the dependencies and install them**

`pyproject.toml`: `dependencies = ["keyring>=25", "tzlocal>=5", "tzdata", "flask>=3.1", "waitress>=3.0"]`, and under optional dependencies `browser = ["playwright>=1.49"]`. `.gitignore` gains `.browsers/`. In `CLAUDE.md` the line "Runtime dependencies must be pure Python." becomes "Runtime dependencies must work as pure Python: nothing to compile on install, and no compiled part that is required."

Run: `.venv/bin/python -m pip install -e ".[dev,browser]"`
Expected: Flask and Waitress install.

- [ ] **Step 2: Write the failing tests** in `tests/test_dashboard_app.py`

```python
def test_the_page_is_served_to_the_local_address_only(home):
    client = client_for(home)
    assert client.get("/").status_code == 200
    assert client.get("/", base_url=f"http://localhost:{PORT}").status_code == 200
    for host in ("evil.example", f"evil.example:{PORT}", "127.0.0.1:9999", "127.0.0.1"):
        assert client.get("/", base_url=f"http://{host}").status_code == 403


def _changing(home):
    """An app with one route that changes something, as later tasks add."""
    app = app_for(home)
    app.add_url_rule("/api/change", "change", lambda: {"done": True}, methods=["POST"])
    return client_of(app)


def test_a_change_needs_the_token_and_our_own_origin(home):
    client = _changing(home)
    good = {TOKEN_HEADER: TOKEN, "Origin": ORIGIN}
    assert client.post("/api/change", headers=good).status_code == 200
    for headers in (
        {"Origin": ORIGIN},  # no token
        {TOKEN_HEADER: "wrong", "Origin": ORIGIN},
        {TOKEN_HEADER: TOKEN},  # no Origin
        {TOKEN_HEADER: TOKEN, "Origin": "http://evil.example"},
        {TOKEN_HEADER: TOKEN, "Origin": "http://127.0.0.1:9999"},
    ):
        assert client.post("/api/change", headers=headers).status_code == 403


def test_no_answer_lets_another_site_read_it(home):
    client = _changing(home)
    answers = [
        client.get("/"),
        client.get("/static/cats-eye.css"),
        client.get("/nothing-here"),
        client.options("/api/change", headers={"Origin": "http://evil.example"}),
        client.post("/api/change", headers={"Origin": "http://evil.example"}),
    ]
    for answer in answers:
        assert not [n for n in answer.headers.keys() if n.lower().startswith("access-control-")]
        assert answer.headers["X-Content-Type-Options"] == "nosniff"
        assert answer.headers["X-Frame-Options"] == "DENY"
        assert answer.headers["Cross-Origin-Resource-Policy"] == "same-origin"
        assert answer.headers["Content-Security-Policy"] == (
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
    assert answers[0].headers["Cache-Control"] == "no-store"
    assert answers[1].headers["Cache-Control"] == "no-cache"
    assert answers[3].status_code == 403
```

Further tests, one behaviour each:
- `test_the_page_carries_the_token_and_the_dark_reader_marker`: the body of `/` contains `<meta name="cats-eye-token" content="test-token">` and `<meta name="darkreader-lock">`.
- `test_the_page_has_no_inline_script_or_style`: the body of `/` has no `<script>` without a `src`, no `<style`, no `style="` and no `onclick=`.
- `test_an_error_in_a_view_says_nothing_about_itself`: a test route that raises `RuntimeError("secret-text")` answers 500; the body does not contain `secret-text` or `Traceback`; `logs/dashboard.log` contains `RuntimeError`.
- `test_debug_is_off`: `app_for(home).debug is False`.

In `tests/test_dashboard_process.py` (each runs `process.run` in a thread on `free_port()`, with a `FakeClock` and `max_loops` or an end request to finish it):
- `test_it_serves_the_page_and_beats`: while it runs, `urllib.request.urlopen(address(port) + "/")` answers 200 and `store.heartbeat(conn, "dashboard").pid == os.getpid()`.
- `test_it_listens_on_the_local_address_only`: with `waitress.create_server` replaced by a stand-in that records its arguments, `host == "127.0.0.1"`.
- `test_it_ends_when_asked_and_removes_its_heartbeat`: setting `END_ASKED` to its own `"<pid>:<started_at>"` makes `run` return 0; afterwards `store.heartbeat(conn, "dashboard") is None` and `END_ASKED` is unset.
- `test_an_end_asked_of_an_earlier_dashboard_is_forgotten`: `END_ASKED = "1:2020-01-01T00:00:00Z"` before the start; the dashboard runs its `max_loops` and the setting is unset.
- `test_a_port_in_use_is_a_problem`: with a socket listening on the port, `run` returns 5 and `store.get_setting(conn, PROBLEM)` starts with `port {port} could not be opened`; a later good start unsets it.
- `test_a_second_dashboard_says_one_is_running`: a fresh heartbeat of another pid and the port in use: `run` returns 3 and sets no problem.
- `test_the_saved_port_is_used`: with `PORT_SETTING` saved and `port=None`, it listens there.

In `tests/test_cli.py`:
- `test_nothing_but_the_dashboard_imports_flask`: `subprocess.run([sys.executable, "-c", "import sys, cats_eye.cli, cats_eye.scheduler, cats_eye.keeper, cats_eye.runner, cats_eye.doctor; sys.exit(int('flask' in sys.modules or 'waitress' in sys.modules))"])` returns 0.
- `test_port_prints_and_saves_the_address`: `port` prints `The dashboard is at http://127.0.0.1:2287`; `port 8080` prints `The dashboard will be at http://127.0.0.1:8080 once it restarts. Run: python -m cats_eye restart dashboard` and saves it; `port 0` and `port 70000` are refused by the parser.

- [ ] **Step 3: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_dashboard_app.py tests/test_dashboard_process.py tests/test_cli.py -q`
Expected: FAIL, `No module named 'cats_eye.dashboard'`.

- [ ] **Step 4: Implement** the three modules, the two templates, the stylesheet (the colours and classes of `docs/design/prototypes/home-and-job-pane.html`, as variables on `:root` with `[data-theme="dark"]` and the system setting; no rules for parts that do not exist yet) and `eye.svg`. In `cli.py` add the command `dashboard` (option `--port`, used for that one run and not saved), whose function imports `cats_eye.dashboard.process` inside itself, and the command `port [number]`.

- [ ] **Step 5: Run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass.

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml CLAUDE.md .gitignore src/cats_eye/dashboard src/cats_eye/cli.py tests/dash_helpers.py tests/test_dashboard_app.py tests/test_dashboard_process.py tests/test_cli.py
git commit -m "feat: the dashboard part, with its security rules"
```

### Task 5: The keep-alive starts it, `doctor` reports it, `restart` learns it

**Files:**
- Modify: `src/cats_eye/keeper.py`, `src/cats_eye/doctor.py`, `src/cats_eye/cli.py`
- Test: `tests/test_keeper.py`, `tests/test_doctor.py`, `tests/test_cli.py`

**Interfaces:**
- Consumes: `dashboard.END_ASKED`, `dashboard.PROBLEM`, `dashboard.port_of`, `dashboard.address`, `scheduler.heartbeat_is_fresh`.
- Produces: `keeper.DASHBOARD_PROBLEM = "keeper.dashboard_problem"`; `keeper.DASHBOARD_DID_NOT_START = "the dashboard did not start"`; the command `restart [scheduler|dashboard|all]`, where `restart` alone means `scheduler` as before.

**The keeper.** In `keeper.run`, after `_pass` and its note, each pass also looks at the dashboard, inside its own `try` so that nothing about the dashboard can stop or fail the scheduler's part. When the heartbeat of `"dashboard"` is missing or not fresh, it starts `[sys.executable, "-m", "cats_eye", "--home", str(home), "dashboard"]` with the log `logs/dashboard.out`, and waits up to `START_WAIT_S` for a heartbeat newer than the start, as it does for the scheduler. If none comes it sets `DASHBOARD_PROBLEM` to `DASHBOARD_DID_NOT_START`; a pass that finds the dashboard running unsets it. It sends no email about the dashboard. If the dashboard could not leave the process group, the keeper stays, as it does for the scheduler.

**`doctor`.** A check `Dashboard`, after `Scheduler`: `Dashboard: running since <moment>, at http://127.0.0.1:<port>` is ok; `Dashboard: not running, and it has never run` and `Dashboard: not running; it was last seen <moment>` are failures. "Recorded problems" also reads `dashboard.PROBLEM` (as `The dashboard reported: ...`) and `keeper.DASHBOARD_PROBLEM` (as `The keep-alive reported: ...`).

**`restart dashboard`.** Refused, as for the scheduler, when the keep-alive is not checking in and `--force` is not given: `Not done: the keep-alive is not checking in, so nothing would start the dashboard again. Run: python -m cats_eye doctor`. With no fresh dashboard heartbeat: `The dashboard is not running.`, code 1. Otherwise it writes `END_ASKED` for the heartbeat it sees and waits up to `DASHBOARD_STOP_WAIT_S = 15.0` for that heartbeat to go or to belong to another process. Then: `The dashboard is stopping. The keep-alive starts it again within 5 minutes.` (or, forced with no keep-alive, `The dashboard is stopping. Nothing will start it again until you start it or fix the keep-alive.`), code 0. If it did not stop: it unsets `END_ASKED` and prints `Not done: the dashboard (process <pid>) did not stop. End that process, or restart the PC; the keep-alive then starts the current version.`, code 1. `restart all` does the scheduler and then the dashboard, and returns the larger code.

- [ ] **Step 1: Write the failing tests**

`tests/test_keeper.py`. The stand-in `Started` first learns to beat for the part its command names (`args[-1]`), so the scheduler tests keep their meaning; each existing test that expects no start, or exactly one, gets a fresh dashboard heartbeat first. New tests:

```python
DASHBOARD = "dashboard"


def test_a_missing_dashboard_is_started(home: Path):
    clk = FakeClock(NOW)
    conn = db.connect(home)
    store.beat(conn, "scheduler", 1, NOW)
    spawn = started(home, clk)
    assert keeper.run(home, clk, spawn=spawn, sleep=no_sleep) == 0
    assert spawn.calls == [
        (
            [sys.executable, "-m", "cats_eye", "--home", str(home), DASHBOARD],
            paths.logs_dir(home) / "dashboard.out",
        )
    ]
    assert store.get_setting(conn, keeper.DASHBOARD_PROBLEM) is None
```

- `test_a_running_dashboard_is_left_alone`: both heartbeats fresh, `spawn.calls == []`.
- `test_a_dashboard_that_never_beats_is_noted_and_nothing_is_emailed`: the stand-in does not beat for the dashboard; `DASHBOARD_PROBLEM == keeper.DASHBOARD_DID_NOT_START`, `keeper.PROBLEM` is unset, and the `send` stand-in was never called. A later pass with a fresh dashboard heartbeat unsets it.
- `test_a_dashboard_that_cannot_be_started_does_not_stop_the_scheduler_being_started`: a spawn that raises `OSError` for the dashboard command and beats for the scheduler: `run` returns 0, the scheduler was started, and `keeper.PROBLEM` is unset.
- `test_it_stays_when_windows_would_not_let_the_dashboard_leave`: `left=False` for the dashboard only: `keeper.mode` is `stays`.

`tests/test_doctor.py`: `test_the_dashboard_check` for the three sentences above (a fresh heartbeat with the saved port 8080 gives `... at http://127.0.0.1:8080`), and `test_recorded_problems_include_the_dashboard`. An existing test that counts the checks or expects no failure gets a fresh dashboard heartbeat.

`tests/test_cli.py`:
- `test_restart_dashboard_asks_it_to_end_and_sees_it_stop`: a keeper heartbeat and a dashboard heartbeat are saved; a thread removes the dashboard heartbeat as soon as `END_ASKED` is set; the command prints the "is stopping" line and returns 0, and `END_ASKED` named that heartbeat's pid and start.
- `test_restart_dashboard_says_when_it_did_not_stop`: with `cli.DASHBOARD_STOP_WAIT_S` set to 0.3 and nothing removing the heartbeat: the "did not stop" line, code 1, `END_ASKED` unset.
- `test_restart_dashboard_with_none_running`, `test_restart_dashboard_is_refused_without_a_keep_alive`, `test_restart_all_does_both`, and `test_restart_alone_still_means_the_scheduler` (the existing restart tests pass unchanged).

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_keeper.py tests/test_doctor.py tests/test_cli.py -q`
Expected: FAIL, `keeper` has no `DASHBOARD_PROBLEM`.

- [ ] **Step 3: Implement** as described above.

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/cats_eye/keeper.py src/cats_eye/doctor.py src/cats_eye/cli.py tests/test_keeper.py tests/test_doctor.py tests/test_cli.py
git commit -m "feat: the keep-alive starts the dashboard, doctor reports it, restart can end it"
```

### Task 6: The day document

**Files:**
- Create: `src/cats_eye/dashboard/day.py`, `tests/test_dashboard_day.py`
- Modify: `src/cats_eye/today.py`, `src/cats_eye/dashboard/app.py`, `tests/test_today.py`

**Interfaces:**

```python
# today.py
@dataclass(frozen=True)
class Entry:
    job_key: str
    job: str                          # the job's name
    moment: datetime | None           # the moment it is shown at; None for a row with no time
    row: Row
    run: Run | None                   # the run, when it exists; None for a run the plan makes
    item: forecast.PlanItem | None    # its plan item, for one that is going or still to come

@dataclass(frozen=True)
class Shown:
    entries: tuple[Entry, ...]
    plan_failed: bool                 # the plan could not be made; the entries are what has ended

PLAN_FAILED = "The plan for the rest of the day could not be worked out."

def shown(conn, now: datetime, tz: tzinfo, day: date | None = None,
          *, state: State | None = None) -> Shown: ...
def rows(conn, now, tz) -> list[Row]: ...     # as before: the rows of shown(conn, now, tz).entries
def usual_lengths(conn, jobs: Mapping[str, Job]) -> dict[str, int | None]: ...
```

`shown` for today (`day` is `None` or the local day of `now`) gives what `rows` builds now, in the same order. For an earlier day it gives the runs due that day and no plan: an ended run as `_ended_row` words it, a run still going by its state's words. `state`, when given, is used in place of the state loaded from the database (Task 20 uses it). When `forecast.plan` raises `RuntimeError`, `shown` gives the ended runs only, with `plan_failed` true. The command `today` then prints `PLAN_FAILED` as the last line of its header, where it used to end with a traceback.

```python
# dashboard/day.py
SYMBOLS = {
    "succeeded": "✓", "failed": "✕", "timed_out": "✕", "interrupted": "✕", "stopped": "■",
    "skipped": "⤼", "missed": "⤼", "not_yet": "◇", "running": "●", "waiting_check": "⏸",
    "waiting_turn": "⏸", "retrying": "↻", "planned": "○",
}
WAIT_SHOWN_S = 60       # a wait shorter than this before a start draws no line
EARLIER_DAYS = 5
def document(conn, now: datetime, tz: tzinfo, day: date | None = None,
             *, state: State | None = None, boot: str = "") -> dict[str, Any]: ...
```

The route is `GET /api/day`, with an optional `?day=YYYY-MM-DD`. A value that is not a date, or a day after today, answers 400 with `{"error": "..."}`.

**The document.** Every moment is text as `clock.to_text` writes it. A mark's `start` or `end` may also be the word `"now"`, which the page replaces with its own moving now.

```
{
  "boot": "test", "now": "2026-12-08T17:30:00Z",
  "day": "2026-12-08", "title": "Tue Dec 8", "is_today": true,
  "day_before": {"day": "2026-12-07", "title": "Mon Dec 7"},
  "day_after": null,                           // the same shape; null on today
  "earlier": [{"day": "2026-12-07", "title": "Mon Dec 7"}, ... five, newest first],   // the five days before today
  "oldest": "2026-09-09",                      // today less store.RUNS_KEPT
  "eye": "busy", "eye_words": "running or waiting",
  "summary": "1 running, 1 waiting, no estimate yet for when all is done",
  "notices": [],                               // today.header's lines after the first, then PLAN_FAILED if so
  "now_label": "now, 9:30 AM",                 // null on an earlier day
  "ranges": [
    {"id": "busy", "label": "5 AM to 7 PM", "start": "...", "end": "...",
     "ticks": [{"at": "...", "label": "5 AM"}, ...]},
    {"id": "day", "label": "Whole day", "start": "...", "end": "...", "ticks": [...]}
  ],
  "rows": [
    {"key": "refresh", "name": "Refresh", "on": true, "rule": "at 8:45 AM · shares bi-token",
     "pieces": [
       {"run": 3, "state": "running", "symbol": "●", "words": "running, ends about 10:02 AM",
        "tip": "Refresh, 8:45 AM: running, ends about 10:02 AM",
        "marks": [{"look": "run", "start": "2026-12-08T16:45:00Z", "end": "now"},
                  {"look": "expected", "start": "now", "end": "2026-12-08T18:02:00Z"}],
        "label_at": "2026-12-08T18:02:00Z"}
     ]}
  ],
  "jobs": [
    {"key": "refresh", "name": "Refresh", "on": true, "starts": "at 8:45 AM", "shares": "shares bi-token",
     "usual": "1h 17m", "last": "never ran",
     "days": [{"day": "2026-12-03", "title": "Thu Dec 3", "symbol": "–", "words": "no run"}, ... five, oldest first]}
  ]
}
```

The decisions inside it:

- **Rows.** One for each job that is not removed, and one for a removed job that has an entry on the day. Jobs with entries come first, in the order of each job's earliest entry (then name); jobs with none come last, by name, with no pieces. `rule` is `today.start_words` and, when the job shares, ` · ` and `today.shares_words`.
- **Pieces.** One for each entry, in the order `today.shown` gives. `words` is the entry's `row.what`. `state` is the run's own state when the run exists, else the item's state. `symbol` is `SYMBOLS[state]`. `tip` is the job's name, the row's time when it has one, and the words. `run` is the run's id or `null`.
- **Marks,** by `look`:
  - A try that ended: `ok` for the result succeeded; `bad` for failed, timed out or interrupted; `stopped` for stopped; each from the try's start to its end. A try that ended "not yet" is one `not_yet` mark with `end` null, at its start.
  - A run that ended without starting: one `none` mark with `end` null, at its due time.
  - `wait`, from the due time to the first try's start, when that gap is `WAIT_SHOWN_S` or more. For a run that is waiting and has not started, from the due time to its planned start (the item's `start`), or to `"now"` when the plan gives no start.
  - A running run: `run` from the current try's start to `"now"`; then `expected` from `"now"` to the item's `end`, only when the item has an end and its note is not `forecast.LONGER_THAN_USUAL`.
  - A run trying again: its ended tries, then one `planned` mark with `end` null at the run's `retry_at`.
  - A run still to start, whether it waits now or the plan makes it: `planned` from the item's `start` to its `end` (`end` null when there is no estimate). When `forecast.expected_exit_code(job)` is not 0, a `not_yet_planned` mark with `end` null at the start takes its place.
  - An item with no start has no marks.
  - `label_at` is the end of the last mark, or its start when it has no end, or null when there are no marks.
- **Ranges.** `day` is the local day, start to end. `busy` runs from the hour that holds the earliest moment of any mark to one hour after the hour boundary at or after the latest moment of any mark (a mark's moments are its start and its end; `"now"` counts as now), with now itself counted today. It is widened to 8 hours when shorter (later first, then earlier) and kept inside the day. Its label is the two hours, as `5 AM to 7 PM`. A day with no marks that is not today has only `day`. `ticks` has one entry for each local hour boundary in the range, both ends included, each with its hour as the label (`5 AM`). The page may print only some of the labels when they would crowd.
- **Summary.** Today, with anything running or waiting: `"{r} running, {w} waiting"` (the counts `today.header` uses), then `", all done by about {time}"` when every plan item that has a start has an end (the latest end), else `", no estimate yet for when all is done"`. With nothing running or waiting: `"nothing running, next: {job} at {time}"` for the first planned item with a start, else `"nothing running, nothing more today"`. An earlier day: its runs counted by state in the order of `model.WORDS`, as `"5 succeeded, 1 failed"`, or `"no runs"`.
- **The eye.** `bad` when, today, the scheduler is not running; or a job's latest ended run due that day is failed, timed out, interrupted or missed; or any run is trying again. Else `busy` when, today, any run is waiting or running. Else `good`. The words: `needs attention`, `running or waiting`, `nothing needs attention`.
- **The job list.** `starts` is `today.start_words`, `shares` is `today.shares_words`, `usual` is `durations.show` of the usual length or `"no estimate yet"`, `last` is as `today.job_lines` words it. `days` covers the five days before today; each is decided by the job's latest run due that day: its state's symbol and words, or `–` and `no run`.

- [ ] **Step 1: Write the failing tests** in `tests/test_dashboard_day.py`

```python
def morning_document(home, *, scheduler_beats=True):
    conn = morning_in_the_database(home)
    if scheduler_beats:
        store.beat(conn, "scheduler", 1, local(9, 29, 30))
    return day.document(conn, local(9, 30), LA, boot="test")


def test_the_mornings_rows_and_words(home):
    doc = morning_document(home)
    assert [row["key"] for row in doc["rows"]] == [
        "build", "download", "refresh", "publish", "report", "load",
    ]
    said = {row["key"]: [f"{p['symbol']} {p['words']}" for p in row["pieces"]] for row in doc["rows"]}
    assert said == {
        "build": ["✓ succeeded (42m)"],
        "download": [
            "◇ not yet (1m)",
            "○ planned, ends about 12:01 PM",
            "○ planned, ends about 6:01 PM",
        ],
        "refresh": ["● running, ends about 10:02 AM"],
        "publish": ["⏸ planned, waits its turn, ends about 10:04 AM"],
        "report": ["○ planned, no estimate yet"],
        "load": ["○ after Download"],
    }


def t(*hour_minute):
    return to_text(local(*hour_minute))


def test_the_mornings_marks(home):
    doc = morning_document(home)
    marks = {
        row["key"]: [[(m["look"], m["start"], m["end"]) for m in p["marks"]] for p in row["pieces"]]
        for row in doc["rows"]
    }
    assert marks["build"] == [[("ok", t(5, 30), t(6, 12))]]
    assert marks["refresh"] == [[("run", t(8, 45), "now"), ("expected", "now", t(10, 2))]]
    assert marks["publish"] == [[("wait", t(9), t(10, 2)), ("planned", t(10, 2), t(10, 4))]]
    assert marks["report"] == [[("planned", t(10, 4), None)]]
    assert marks["download"] == [
        [("not_yet", t(6), None)],
        [("not_yet_planned", t(12), None)],
        [("not_yet_planned", t(18), None)],
    ]
    assert marks["load"] == [[]]


def test_the_mornings_header(home):
    doc = morning_document(home)
    assert (doc["eye"], doc["eye_words"]) == ("busy", "running or waiting")
    assert doc["summary"] == "1 running, 1 waiting, no estimate yet for when all is done"
    assert (doc["title"], doc["is_today"], doc["now_label"]) == ("Tue Dec 8", True, "now, 9:30 AM")
    assert doc["day_before"] == {"day": "2026-12-07", "title": "Mon Dec 7"}
    assert doc["day_after"] is None and doc["oldest"] == "2026-09-09"
    assert doc["notices"] == []
    assert [d["title"] for d in doc["earlier"]] == [
        "Mon Dec 7", "Sun Dec 6", "Sat Dec 5", "Fri Dec 4", "Thu Dec 3",
    ]
    assert [r["label"] for r in doc["ranges"]] == ["5 AM to 7 PM", "Whole day"]


def test_the_eye_is_red_and_says_so_when_the_scheduler_is_not_running(home):
    doc = morning_document(home, scheduler_beats=False)
    assert doc["eye"] == "bad" and "The scheduler is not running." in doc["notices"]
```

Further tests, one behaviour each:
- `test_the_eye_is_red_after_a_failure_and_green_when_all_passed`: a saved world in which `refresh` failed with no tries left gives `bad`; one in which every run succeeded and nothing waits gives `good` and `nothing needs attention`.
- `test_all_done_by_is_the_latest_expected_end`: a world with one running job that has a usual length and nothing after it gives `1 running, 0 waiting, all done by about <time>`.
- `test_a_failed_try_then_a_retry_that_worked`: a run whose first try failed and second succeeded has the marks `bad` then `ok`, and the words `succeeded (...)`.
- `test_a_wait_before_a_start_draws_a_line_only_when_it_is_a_minute_or_more`.
- `test_a_run_that_never_started_has_a_none_mark_at_its_due_time`: a run skipped by the owner.
- `test_a_run_longer_than_usual_has_no_expected_mark`: the morning at 10:30.
- `test_an_earlier_day_shows_what_happened_and_no_plan`: a world played through Tuesday, asked on Wednesday for Tuesday: `is_today` false, `now_label` null, no piece is planned, the summary counts the runs, and the ranges' moments are Tuesday's.
- `test_the_job_list`: for the morning, `refresh` has `starts == "at 8:45 AM"`, `shares == "shares bi-token"`, `usual == "1h 17m"`, and five `days` each `–` and `no run`; a run saved on Monday makes Monday's entry `✓` and `succeeded`.
- `test_a_job_that_is_off_and_a_job_with_no_runs_today_still_have_rows`.
- `test_a_removed_job_with_a_run_today_has_a_row`.
- Review Focus 4, `test_days_of_23_and_25_hours`: `day.document(conn, <noon>, LA, date(2026, 3, 8))` has 24 ticks in the `day` range (23 hours, both ends) and no `2 AM`; for `date(2026, 11, 1)` it has 26, with `1 AM` twice; each tick's `at` is later than the one before.
- Review Focus 3, `test_a_plan_that_cannot_be_made_still_shows_the_day`: with `forecast._MAX_STEPS` set to 1, the morning's document still has the pieces of `build` and of the first `download`, has no planned piece, and `notices` contains `today.PLAN_FAILED`.
- `test_a_busy_day_takes_under_a_second`: twenty jobs at twenty different times, each with a usual length, and one job every 15 minutes; asked at 5 AM, `document` returns in under 1.0 second.

Through the test client (`client_for(home)`):
- `test_the_day_route`: `GET /api/day` answers 200 with the document for the clock's day; `?day=2026-12-07` gives that day; `?day=tomorrow`, `?day=2026-12-09` (after today) answer 400 with an `error`.

In `tests/test_today.py`:
- `test_shown_is_the_rows_with_their_runs_and_items`: for the morning, the rows of `today.shown(conn, local(9, 30), LA).entries` equal `today.rows(conn, local(9, 30), LA)`, the entry for `refresh` has its run and its item, the entry for `report` has no run, and `plan_failed` is false.
- `test_today_says_when_the_plan_could_not_be_made`: with `forecast._MAX_STEPS` set to 1, `today.shown(...)` has `plan_failed` true and only ended entries, and the command `today` prints `today.PLAN_FAILED` and returns 0.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_dashboard_day.py tests/test_today.py -q`
Expected: FAIL, `No module named 'cats_eye.dashboard.day'`.

- [ ] **Step 3: Implement** `today.shown` (with `rows` built on it, and the line in `cli._today`), `day.document` and the route. Each request to the route opens its own connection with `db.connect(home)` and closes it.

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass, the existing `today` tests unchanged.

- [ ] **Step 5: Commit**

```bash
git add src/cats_eye/today.py src/cats_eye/cli.py src/cats_eye/clock.py src/cats_eye/dashboard/day.py src/cats_eye/dashboard/app.py tests/test_dashboard_day.py tests/test_today.py
git commit -m "feat: the day document, from the same plan today prints"
```

### Task 7: The home screen, read-only

**Files:**
- Create: `src/cats_eye/dashboard/templates/home.html`, `src/cats_eye/dashboard/static/theme.js`, `src/cats_eye/dashboard/static/api.js`, `src/cats_eye/dashboard/static/timeline.js`, `src/cats_eye/dashboard/static/home.js`
- Create: `tests/browser/__init__.py`, `tests/browser/conftest.py`, `tests/browser/test_home.py`
- Modify: `src/cats_eye/dashboard/templates/base.html`, `src/cats_eye/dashboard/static/cats-eye.css`, `src/cats_eye/dashboard/app.py`, `tests/test_dashboard_app.py`

**Interfaces:**
- Consumes: the day document of Task 6.
- Produces, for later tasks:
  - `api.js`: `export async function get(path)`, `export async function post(path, body)` (sends the token from the page's meta tag and JSON; resolves to the parsed answer; rejects with an `Error` whose message is the answer's `error` text or `"The dashboard is not answering."`).
  - `timeline.js`: `export function draw(root, doc, rangeId, nowMs)` redraws the hours, the rows, the now line and the foot from a document; `export function position(range, ms)` gives a moment's place as a number from 0 to 100.
  - The page keeps the chosen day in `?day=YYYY-MM-DD` and the chosen range in `localStorage` under `cats-eye-range`.
  - `tests/browser/conftest.py`: the fixture `served` gives `(url, clock, home)` for a dashboard on a free port with the morning in its database, the scheduler's heartbeat fresh, and a `FakeClock` at 9:30; the fixture `page` gives a Playwright page 1280 wide and 900 high, and skips the test with a sentence that says what to install when Chromium cannot start. The module skips itself when Playwright is not installed (`pytest.importorskip("playwright.sync_api")`). It sets `PLAYWRIGHT_BROWSERS_PATH` to `<repository>/.browsers` unless it is already set.

**The page,** laid out as `docs/design/prototypes/home-and-job-pane.html` without the job pane:
- The header: the eye (its colour class and, as `title` and `aria-label`, the eye's words), "cats-eye", the summary, the day's title, and the theme switch with three choices: System, Light, Dark.
- The notices, one line each, above the timeline. Hidden when there are none.
- The timeline section: the day's title; one button for each range; buttons for the day before, the day after (not shown on today) and Today; a list to pick one of the five earlier days; and a date field from `oldest` to today for any older day that is kept. Then the hours, one row for each job (name and rule on the left, the track on the right), and the foot with the now label. On an earlier day there is no now line.
- In a track each mark is drawn by its look: `ok`, `bad`, `stopped`, `run`, `expected` and `planned` as bars (a small pill when the mark has no end); `wait` as a dotted line; `not_yet` and `not_yet_planned` as diamonds; `none` as a small hollow cross. Each piece's label, its symbol and words, sits after its last mark, or at the left of the track when it has no marks. A label is cut short with an ellipsis where the next piece's first mark begins, and its `title` always holds the full tip.
- The job list under the timeline: name, how it starts and what it shares, usual length, the five days (each a symbol with its day and words as `title`, and a link to that day), on or off as a word, and its last run.
- A `<noscript>` line says the page needs JavaScript.

**Behaviour in this task:** `home.js` gets the document when the page opens and again every 3 seconds, and redraws everything each time. Marks that say `"now"` use the document's `now`. Task 13 replaces this with updates that touch only what changed.

**Themes.** `theme.js` is an ordinary script in the head, so it runs before the page is painted: it reads `localStorage["cats-eye-theme"]` (`light`, `dark`, or nothing for the system's setting) and sets `data-theme` on `<html>`. The stylesheet's dark colours apply to `[data-theme="dark"]`, and to no `data-theme` when the system prefers dark.

**No script builds HTML from text.** Every script creates elements and sets `textContent`. No script uses `innerHTML`, `outerHTML`, `insertAdjacentHTML` or `document.write`.

- [ ] **Step 1: Install the browser for the tests**

Run: `PLAYWRIGHT_BROWSERS_PATH=.browsers .venv/bin/python -m playwright install chromium`
Expected: Chromium is downloaded into `.browsers/`, which git ignores.

- [ ] **Step 2: Write the failing tests**

In `tests/test_dashboard_app.py`:

```python
def test_the_home_page_is_a_shell_the_scripts_fill(home):
    body = client_for(home).get("/").get_data(as_text=True)
    assert '<script type="module" src="/static/home.js"></script>' in body
    assert '<script src="/static/theme.js"></script>' in body
    assert "<noscript>" in body


def test_no_script_builds_html_from_text():
    static = Path(dashboard.__file__).parent / "static"
    scripts = sorted(static.glob("*.js"))
    assert scripts
    for script in scripts:
        text = script.read_text(encoding="utf-8")
        for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
            assert banned not in text, f"{script.name} uses {banned}"
```

In `tests/browser/test_home.py`:

```python
def test_the_morning_is_drawn(served, page):
    url, _, _ = served
    page.goto(url)
    page.wait_for_selector(".ce-row[data-job=refresh] .ce-lab")
    assert page.locator(".ce-row[data-job]").evaluate_all("rows => rows.map(r => r.dataset.job)") == [
        "build", "download", "refresh", "publish", "report", "load",
    ]
    refresh = page.locator(".ce-row[data-job=refresh]")
    assert refresh.locator(".ce-lab").inner_text() == "● running, ends about 10:02 AM"
    assert refresh.locator(".ce-bar.ce-run").count() == 1
    assert refresh.locator(".ce-bar.ce-exp").count() == 1
    assert page.locator(".ce-sum").first.inner_text().startswith("1 running, 1 waiting")
    assert page.locator(".ce-eye").get_attribute("title") == "running or waiting"
    assert page.locator(".ce-foot").inner_text() == "▲ now, 9:30 AM"
```

Further browser tests, one behaviour each:
- `test_the_now_line_is_where_now_is`: with the `Whole day` range chosen, the now line's left edge is 39.6 percent of the track's width, within 0.5 (9:30 of 24 hours).
- `test_the_two_ranges`: the range buttons read `5 AM to 7 PM` and `Whole day`; choosing `Whole day` changes the first hour label to `12 AM`; after a reload it is still chosen.
- `test_the_theme_switch`: choosing Dark sets `data-theme="dark"` on `<html>` and changes the page's background colour; it survives a reload; System removes the attribute.
- `test_an_earlier_day`: the button for the day before loads `?day=2026-12-07`, shows `Mon Dec 7`, no now line, and a `Today` button that returns.
- `test_a_notice_is_shown`: with the scheduler's heartbeat made stale, the page shows `The scheduler is not running.` within 4 seconds and the eye's title is `needs attention`.
- Review Focus 1, `test_a_job_name_with_html_in_it_is_shown_as_typed`: a job named `<b>Build</b>` in the database appears in its row and in the job list with those exact characters, and the page has no `<b>` element inside `.ce-name`.
- `test_the_job_list`: one line for each job; the line for `refresh` contains `at 8:45 AM`, `shares bi-token` and `1h 17m`.

- [ ] **Step 3: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_dashboard_app.py tests/browser -q`
Expected: FAIL: the page has no script tags; the browser tests time out waiting for `.ce-row`.

- [ ] **Step 4: Implement** the template, the stylesheet and the four scripts.

- [ ] **Step 5: Run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass, the browser tests included.

- [ ] **Step 6: Commit**

```bash
git add src/cats_eye/dashboard tests/browser tests/test_dashboard_app.py
git commit -m "feat: the home screen: today's timeline, earlier days, the job list, both themes"
```

### Task 8: Pull request A, and owner checkpoint A

Done by the controller.

- [ ] **Step 1:** On the Mac: `ruff check .`, `ruff format --check .`, `pyright`, `.venv/bin/python -m pytest -q`, all green. Then a quick `/code-review` of the branch against `main`; fix what it finds that is real.
- [ ] **Step 2:** Run the branch on Windows, as "The Windows run" above says. Record the counts in the ledger.
- [ ] **Step 3:** With the owner's go-ahead: push `stage-2-see`, open the pull request, run `/crosscheck:review <PR#>` once, triage, fix the valid Critical and Important findings in the same pull request, run the checks and the Windows run again if code changed, and merge.
- [ ] **Step 4: Owner checkpoint A,** on the target PC, through the owner's session there. Pick a time when no job is running or about to start.
  1. `git pull`, then at once the install line Task 1 settled (`python -m pip install -e .`, or the `--no-binary markupsafe` form).
  2. `python -m cats_eye restart`, so the scheduler runs the current version. Within 5 minutes the keep-alive has started the scheduler and the dashboard. `python -m cats_eye doctor` shows no failure, and its Dashboard line gives the address. If `doctor` says the keep-alive stays (it does not exit after each check), that process still holds the earlier version and will not start the dashboard: end it once, at a time when no job is running (the scheduler it started ends with it), and let the scheduled task start it again.
  3. The owner opens the address in the PC's browser: before a run, while one runs, and after it. Each time the session prints `python -m cats_eye today` and the owner compares the words.
  4. `python -m cats_eye restart dashboard`: the page stops answering; within 5 minutes it is back.
  5. `python -m cats_eye restart`: the page says the scheduler is not running, then catches up.
  6. Both themes, and with the Dark Reader extension switched on in that browser the dark theme is left as it is (the main design, section 15, item 5).
  7. If the PC can be restarted: after a restart, before anyone signs in, wait 10 minutes, then sign in and run `doctor`. The Dashboard line says it has been running since before the sign-in.
- [ ] **Step 5:** Record the outcome in the ledger. Tell the owner this is a good moment to compact.

---

## Pull request B: act

Tasks 9 and 10 below were done in pull request A. Pull request B starts at Task 11.

### Task 9: One way to send a request, one place for its sentences

A move of code with no change in what the command line prints. The page needs both pieces, and the note (6.4) asks for one shared place.

**Files:**
- Create: `src/cats_eye/ask.py`, `src/cats_eye/said.py`, `tests/test_ask.py`
- Modify: `src/cats_eye/cli.py`, and the three tests that set `cli.ANSWER_WAIT_S` (two in `tests/test_cli_jobs.py`, one in `tests/test_watching.py`)

**Interfaces:**

```python
# cats_eye/ask.py  (from cli._send and cli._answer_here, unchanged in what they do)
ANSWER_WAIT_S = 10.0
ASK_EVERY_S = 0.2
LIVE_ONLY = frozenset({"shutdown"})
NOW_OR_NEVER = frozenset({"run_now", "shutdown"})
def send(conn, home: Path, request: Request, clock: Clock, tz: tzinfo,
         *, wait_s: float | None = None) -> tuple[str, str | None]: ...   # None: ANSWER_WAIT_S
def scheduler_is_live(conn, now: datetime) -> bool: ...    # its heartbeat is fresh

# cats_eye/said.py  (every sentence about a request)
def skipped(name: str, job_key: str, before: State, after: State, tz: tzinfo) -> str: ...
def moved(name: str, job_key: str, to: str, before: State, after: State, tz: tzinfo) -> str: ...
def off_warnings(jobs: Mapping[str, Job], job_key: str) -> list[str]: ...
def done(request: Request, name: str, before: State, after: State, tz: tzinfo) -> list[str]: ...
def will(request: Request, name: str, before: State, after: State, tz: tzinfo) -> str: ...
def not_done(request: Request, outcome: str, reason: str | None) -> tuple[str, int]: ...
```

`send` gives the outcome `"done"`, `"refused"`, `"cancelled"`, `"not running"` or `"new"`, as `cli._send` does now. `before` and `after` are the state loaded before the request was sent and after it was done.

The sentences, exactly as the command line prints them today:

| Request | `done` | `will` |
|---|---|---|
| `run_now` | `{name} is starting.` | `{name} will be asked to run now.` With `with_followers`: `{name} will be asked to run now, and then the jobs that start after it.` |
| `stop` | `{name} is being stopped.` | `{name} will be stopped.` |
| `skip` | `skipped(...)`: `The next run of {name} will be skipped ({day and time}).`, or without the bracket for a job that starts after another | the same sentence |
| `move` | `moved(...)`: `Today's run of {name} moves to {time}.` | the same sentence |
| `on` | `{name} is on.` | `{name} will be on. Its times count from now.` |
| `off` | `{name} is off.`, then `off_warnings`: one `Warning: {other} starts after it and will not start by itself until it is on again.` for each job that is on and starts after it | `{name} will be off until it is turned on again.` |

`not_done` gives the sentence and the command's exit code: `Not done: {reason}.` and 1 for a refusal; `The scheduler is not running.` and 1; `Not done: the scheduler did not answer.` and 1 for a `NOW_OR_NEVER` request nobody answered; else `Saved. The scheduler has not picked it up yet.` and 0.

- [ ] **Step 1: Write the failing tests** in `tests/test_ask.py`

```python
def test_with_no_scheduler_running_the_request_is_answered_here(home):
    conn = morning_in_the_database(home)
    request = Request("skip", "refresh")
    assert ask.send(conn, home, request, FakeClock(local(9, 30)), LA) == ("done", None)


def test_a_run_now_nobody_can_carry_out_is_refused(home):
    conn = morning_in_the_database(home)
    outcome = ask.send(conn, home, Request("run_now", "build"), FakeClock(local(9, 30)), LA)
    assert outcome == ("refused", rules.NOT_LIVE)


def test_the_scheduler_is_live_while_its_heartbeat_is_fresh(home):
    conn = morning_in_the_database(home)
    assert not ask.scheduler_is_live(conn, local(9, 30))
    store.beat(conn, "scheduler", 1, local(9, 29, 30))
    assert ask.scheduler_is_live(conn, local(9, 30))
```

And `test_the_sentences`: one assertion for each cell of the table above, with states built by `World` (for `skip` and `move`, the state before and after `w.request(...)`).

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_ask.py -q`
Expected: FAIL, `No module named 'cats_eye.ask'`.

- [ ] **Step 3: Move the code.** `cli.py` keeps its commands and calls `ask.send` and `said.*`. The command `jobs load` keeps its own count line.

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass. No test of the command line's output changes; a test that set `cli.ANSWER_WAIT_S` now sets `ask.ANSWER_WAIT_S`.

- [ ] **Step 5: Commit**

```bash
git add src/cats_eye/ask.py src/cats_eye/said.py src/cats_eye/cli.py tests
git commit -m "refactor: sending a request and its sentences move out of the command line"
```

### Task 10: The plan honours a stop request

**Files:**
- Modify: `src/cats_eye/forecast.py`, `src/cats_eye/today.py`
- Test: `tests/test_forecast.py`, `tests/test_today.py`

**Interfaces:**
- Produces: `forecast.BEING_STOPPED = "being stopped"`.

The rule: a run that is running when the plan is made and has `stop_requested` ends in the plan at `now`, stopped (`rules.finish_try(..., stopped=True)`). Its item keeps the state `running`, has `end == now` and the note `BEING_STOPPED`, which comes before every other note. `today` words it `running, being stopped`. The jobs after it then follow the rules' own table: skipped. `rules.py` and the scheduler are not touched.

- [ ] **Step 1: Write the failing tests** in `tests/test_forecast.py`

```python
def test_a_run_asked_to_stop_ends_now_in_the_plan():
    w = morning()
    assert w.request("stop", "refresh") is None
    plan = {i.job_key: i for i in forecast.plan(w.state, local(9, 30), local(11), LA, USUAL)}
    refresh, publish = plan["refresh"], plan["publish"]
    assert (refresh.state, refresh.end, refresh.note) == ("running", local(9, 30), "being stopped")
    assert (publish.start, publish.end) == (local(9, 30), local(9, 32))  # the token is free


def test_the_jobs_after_a_run_asked_to_stop_are_skipped_in_the_plan():
    w = World(job("a", start=at("08:00")), job("b", start=after("a")), start=local(7))
    w.to(local(8, 10))
    assert w.request("stop", "a") is None
    plan = {i.job_key: i for i in forecast.plan(w.state, local(8, 10), local(9), LA, {"a": 3600})}
    assert (plan["b"].state, plan["b"].note) == ("skipped", "A was stopped")
```

In `tests/test_today.py`, `test_a_run_being_stopped_says_so`: the morning with the stop request saved; the row for Refresh is `Row("8:45 AM", "Refresh", "running, being stopped")`.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_forecast.py tests/test_today.py -q`
Expected: FAIL: `refresh.end` is 10:02, and `plan["b"]` is `planned`.

- [ ] **Step 3: Implement** in `forecast.plan` and `_Day`, and the wording in `today._plan_row`.

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/cats_eye/forecast.py src/cats_eye/today.py tests/test_forecast.py tests/test_today.py
git commit -m "feat: the plan treats a run asked to stop as ending now"
```

### Task 11: What a request would do

**Files:**
- Create: `src/cats_eye/whatif.py`, `tests/test_whatif.py`
- Modify: `src/cats_eye/today.py`

**Interfaces:**

```python
# today.py
def plan_of(conn, state: State, now: datetime, tz: tzinfo) -> list[forecast.PlanItem]: ...
    # the plan from now to the end of the local day, as `shown` makes it; raises what forecast.plan raises

# whatif.py
NOTHING = "Nothing would change."

@dataclass(frozen=True)
class Preview:
    refusal: str | None            # the rules' reason, when they refuse
    lines: tuple[str, ...]         # what would happen, as sentences; empty when refused
    after: State | None            # the state the rules would give; None when refused

def preview(conn, request: Request, now: datetime, tz: tzinfo, *, live: bool) -> Preview: ...
```

`preview` writes nothing. It decides nothing: each line is read from one of three places (the note, 6.4).

1. **The rules.** `rules.request(state, request, now, tz, live=live)` on the loaded state. A refusal gives `Preview(refusal, (), None)`. When the state it gives equals the state it was given, the lines are `(NOTHING,)`.
2. **The request's own sentence,** `said.will(...)`, first. For `off`, `said.off_warnings` follow it.
3. **The plan before and after,** `today.plan_of` on both states. Items are matched by job and slot; items with no slot are matched in order within their job. The request's own job comes first, then the others by time and name. The run that the own sentence already names (for `skip` and `move`, the run of the change the request made) is left out.

   | Difference | Line |
   |---|---|
   | A run that waits in the state before and has ended in the state after | `{Job}'s run will be {state's words}: {its reason}.` |
   | Only in the plan after, with a start | `{Job} starts about {start}, and ends about {end}.` With no end: `{Job} starts about {start}, with no estimate yet for when it ends.` With the note `waits its turn`: `{Job} waits its turn, starts about {start}, ...` |
   | Only in the plan after, with no start | `{Job} is planned, {note}.` |
   | Only in the plan after, ending without starting | `{Job}'s run will be {state's words}: {note}.` |
   | Only in the plan before | `{Job}'s {time} run is no longer planned.` (its start, else its due time; `{Job} is no longer planned today.` when it has neither) |
   | In both; after, it ends without starting | `{Job}'s {time} run will be {state's words}: {note}.` |
   | In both, with different starts | `{Job} moves from about {old} to about {new}.` |
   | In both, only the end differs | no line |

4. **What stays.** When the request's job has a run that is running in the state after and has no stop request, and the request is not `run_now` or `stop`: `Its run going now is not stopped.`, and, when jobs that start after it have items in the plan after, `Still planned after it: {names}.` When the request is `skip` or `move` and its job is off: `{Name} is off, so this only matters if it is turned on before then.`

Nothing is said about retries: the plan assumes each try succeeds. When either plan cannot be made, the lines are the own sentence and `today.PLAN_FAILED`.

- [ ] **Step 1: Write the failing tests** in `tests/test_whatif.py`

```python
def lines(conn, kind, key, now, *, live=True, **args):
    found = whatif.preview(conn, Request(kind, key, args), now, LA, live=live)
    assert found.refusal is None
    return found.lines


def test_turning_off_a_job_while_it_runs(home):
    w = World(job("a", start=at("08:00", "12:00")), job("b", start=after("a")), start=local(7))
    w.to(local(8, 10))
    conn = saved(home, w, {"a": 3600, "b": 60})
    said = lines(conn, "off", "a", local(8, 10))
    assert said[:2] == (
        "A will be off until it is turned on again.",
        "Warning: B starts after it and will not start by itself until it is on again.",
    )
    assert "A's 12:00 PM run is no longer planned." in said
    assert "Its run going now is not stopped." in said
    assert "Still planned after it: B." in said


def test_skipping_a_job_that_is_off(home):
    w = World(job("a", start=at("08:00"), on=False), start=local(7))
    conn = saved(home, w)
    assert lines(conn, "skip", "a", local(7)) == (
        "The next run of A will be skipped (Tue Dec 8, 8:00 AM).",
        "A is off, so this only matters if it is turned on before then.",
    )


def test_turning_off_a_job_whose_run_was_asked_for_by_hand(home):
    w = World(job("y", start=at("08:00"), shares=("t",)), job("x", shares=("t",)), start=local(7))
    w.to(local(8, 10))
    assert w.request("run_now", "x") is None  # it waits its turn behind y
    conn = saved(home, w, {"y": 3600, "x": 60})
    said = lines(conn, "off", "x", local(8, 10))
    assert "X's run will be skipped: the job was turned off." in said


def test_a_move_takes_the_jobs_after_it_along(home):
    w = World(job("a", start=at("10:00")), job("b", start=after("a")), start=local(9))
    conn = saved(home, w, {"a": 600, "b": 60})
    assert lines(conn, "move", "a", local(9), to="11:00") == (
        "Today's run of A moves to 11:00 AM.",
        "B moves from about 10:10 AM to about 11:10 AM.",
    )


def test_run_now(home):
    conn = morning_in_the_database(home)
    assert lines(conn, "run_now", "build", local(9, 30)) == (
        "Build will be asked to run now.",
        "Build starts about 9:30 AM, and ends about 10:12 AM.",
    )


def test_a_refusal_is_the_rules_own_reason(home):
    conn = morning_in_the_database(home)
    asked = Request("run_now", "build")
    assert whatif.preview(conn, asked, local(9, 30), LA, live=False) == whatif.Preview(
        rules.NOT_LIVE, (), None
    )
    busy = whatif.preview(conn, Request("run_now", "publish"), local(9, 30), LA, live=True)
    assert busy.refusal == "it is already running or waiting"


def test_a_request_that_changes_nothing_says_so(home):
    conn = morning_in_the_database(home)
    assert lines(conn, "on", "build", local(9, 30)) == (whatif.NOTHING,)
```

Further tests, one behaviour each:
- `test_stopping_a_run_names_the_jobs_after_it`: job `a` at 8:00 with a usual length of an hour, running at 8:10, with `b` after it: the lines are `A will be stopped.` and `B's 9:00 AM run will be skipped: A was stopped.`
- `test_a_preview_writes_nothing`: every row of `jobs`, `runs`, `changes`, `requests` and `settings` is the same before and after a preview of each of the six kinds.
- `test_a_plan_that_cannot_be_made_is_said`: with `forecast._MAX_STEPS` set to 1, the lines are the own sentence and `today.PLAN_FAILED`.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_whatif.py -q`
Expected: FAIL, `No module named 'cats_eye.whatif'`.

- [ ] **Step 3: Implement** `today.plan_of` (used by `today.shown` too) and `whatif.preview`.

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/cats_eye/whatif.py src/cats_eye/today.py tests/test_whatif.py
git commit -m "feat: what a request would do, read from the rules and the plan"
```

### Task 12: The job pane document and the routes for the six controls

**Files:**
- Create: `src/cats_eye/dashboard/pane.py`, `tests/test_dashboard_pane.py`
- Modify: `src/cats_eye/rules.py`, `src/cats_eye/dashboard/app.py`, `tests/test_rules_due.py`

**Interfaces:**

```python
# rules.py  (taken out of _move, which now calls them; no rule changes)
def move_refusal(state: State, job_key: str, now: datetime, tz: tzinfo) -> str | None: ...
    # why no run of the job can be moved today, whatever the time; None when one can
def runs_to_come_today(state: State, job_key: str, now: datetime, tz: tzinfo) -> dict[datetime, datetime]: ...
    # each slot still to come today, with the moment its run would start; empty for an unknown job

# dashboard/pane.py
def document(conn, key: str, now: datetime, tz: tzinfo, *, live: bool) -> dict[str, Any] | None: ...

# dashboard/app.py
PAGE_KINDS = frozenset({"run_now", "skip", "move", "stop", "on", "off"})
PAGE_WAIT_S = 5.0
```

**The pane document** (`GET /api/jobs/<key>`, 404 for a key that is not a job):

```
{
  "key": "publish", "name": "Publish", "on": true,
  "state": "⏸ planned, waits its turn, ends about 10:04 AM",   // its first piece today that has not ended; else its last; else "nothing today"
  "today": ["Its 9:00 AM run is moved to 10:15 AM."],        // each unused change, in words; a skip: "Its next run (Wed Dec 9, 9:00 AM) will be skipped.", or "Its next run will be skipped." for a job that starts after another
  "moves": [{"from": "09:00", "label": "9:00 AM"}],           // rules.runs_to_come_today, for the Move control
  "controls": {
    "run_now": {"shown": true, "off": "it is already running or waiting"},
    "rerun":   {"shown": false, "off": null},
    "skip":    {"shown": true, "off": null},
    "move":    {"shown": true, "off": "it has no run left today"},
    "stop":    {"shown": true, "off": null},
    "on":      {"shown": false, "off": null},
    "off":     {"shown": true, "off": null}
  },
  "rules": [{"label": "When", "text": "at 9:00 AM"}, ...],
  "usual": "2m",
  "runs": [{"id": 4, "day": "Tue Dec 8", "span": "", "symbol": "⏸", "words": "waiting its turn",
            "exit": "", "output": "/runs/4"}, ... the latest ten]
}
```

- A control's `off` is the rules' own refusal for that request now: `rules.request(state, Request(kind, key), now, tz, live=live)[1]` for `run_now`, `skip`, `stop`, `on` and `off`, and `rules.move_refusal` for `move`. `live` is `ask.scheduler_is_live`. `rerun` is `run_now`'s, and is shown when the job's latest ended run failed or timed out. `on` is shown for a job that is off, `off` for a job that is on.
- `rules` has these lines, in this order, each a plain sentence built from the job: When (`today.start_words`); Shares (each thing, then `: one job at a time`; `nothing` when none); Waits for (`nothing`, or `the check "<command>", asked every 5m for up to 45m, then it runs anyway` / `... then it is skipped`); If it fails (`it does not try again`, or `it tries again 2 times, 5m apart`); Too long (`no limit`, or `it is stopped after 2h`); If missed (`it may still start up to 4h late`); Late start (`an alert after 1h of waiting`); If interrupted (`it is left as it is` or `it runs again, once`); Not yet (only when it has such codes: `exit code 75 means not yet`); Email me (`when it fails, is interrupted, starts late or its check runs out`, with only the events it has, or `never`); Runs (the command, with `"more": "in <folder>"`); Usual length (`1h 17m, from its last good runs`, `20m, your estimate`, or `no estimate yet`).
- `runs`: `span` is `8:45 AM to 10:02 AM` for a run that started and ended, its start for one still going, and empty for one that never started; `words` is as `today` words an ended run; `exit` is `today.exit_words` of its tries.

**The two routes that act.** Both take the JSON body `{"kind": "...", "job": "...", "args": {...}}`. The kind must be in `PAGE_KINDS`, the job a text, and `args` may hold only `with_followers` (true or false) for `run_now` and `to` and `from` (`HH:MM`) for `move`; anything else answers 400 with `{"error": "..."}` and writes nothing.
- `POST /api/preview` answers `{"refusal": null, "lines": [...]}` from `whatif.preview`, or `{"refusal": "...", "lines": []}`.
- `POST /api/requests` loads the state, sends the request with `ask.send(..., wait_s=PAGE_WAIT_S)`, and answers `{"outcome": "...", "lines": [...]}`: the lines of `said.done` when it is done, else the sentence of `said.not_done`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_rules_due.py`: `test_move_refusal_is_the_reason_move_gives` (for a job that runs by hand, a job after another, a job with no run left today and an unknown key, `rules.move_refusal` equals the refusal `w.request("move", key, to="23:00")` gives; for a job with a run left it is `None`), and `test_runs_to_come_today`.

In `tests/test_dashboard_pane.py`:

```python
def test_the_pane_of_a_job_that_waits_its_turn(home):
    conn = morning_in_the_database(home)
    doc = pane.document(conn, "publish", local(9, 30), LA, live=True)
    assert doc is not None
    assert doc["state"] == "⏸ planned, waits its turn, ends about 10:04 AM"
    off = {name: control["off"] for name, control in doc["controls"].items() if control["shown"]}
    assert off == {
        "run_now": "it is already running or waiting",
        "skip": None,
        "move": "it has no run left today",
        "stop": None,
        "off": None,
    }
    assert doc["rules"][0] == {"label": "When", "text": "at 9:00 AM"}
    assert doc["rules"][1] == {"label": "Shares", "text": "bi-token: one job at a time"}


def test_run_now_is_switched_off_while_the_scheduler_is_not_running(home):
    conn = morning_in_the_database(home)
    doc = pane.document(conn, "build", local(9, 30), LA, live=False)
    assert doc is not None and doc["controls"]["run_now"]["off"] == rules.NOT_LIVE


def test_a_control_asks_first_and_then_acts(home):
    conn = morning_in_the_database(home)
    client = client_for(home)
    body = {"kind": "skip", "job": "publish", "args": {}}
    asked = post(client, "/api/preview", body).get_json()
    assert asked == {"refusal": None, "lines": ["The next run of Publish will be skipped (Wed Dec 9, 9:00 AM)."]}
    assert conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 0
    done = post(client, "/api/requests", body).get_json()
    assert done == {"outcome": "done", "lines": ["The next run of Publish will be skipped (Wed Dec 9, 9:00 AM)."]}


def test_a_control_pressed_on_a_page_that_is_out_of_date_shows_the_rules_reason(home):
    morning_in_the_database(home)
    client = client_for(home)
    body = {"kind": "skip", "job": "publish", "args": {}}
    assert post(client, "/api/requests", body).get_json()["outcome"] == "done"
    again = post(client, "/api/requests", body).get_json()   # the page had not caught up
    assert again == {
        "outcome": "refused",
        "lines": ["Not done: that run is already going to be skipped."],
    }
```

Further tests, one behaviour each:
- `test_each_rule_line`: a job with every setting, and one with none, give the sentences listed above.
- `test_rerun_is_offered_after_a_failure`.
- `test_recent_runs_show_exit_codes_and_link_to_their_output`.
- `test_todays_changes_are_listed_in_words`: after a move and a skip.
- `test_an_unknown_job_is_not_found`: `GET /api/jobs/nothing` answers 404.
- `test_only_the_six_controls_can_be_sent`: `shutdown`, `load_jobs` and `nonsense` answer 400 and add no row to `requests`; so do `args` with an unknown name, a `with_followers` that is not true or false, and a body that is not an object.
- `test_the_routes_that_act_need_the_token`: without it, 403 and no row.
- `test_run_now_with_a_scheduler_running`: with a real scheduler on the data folder (the helper `a_scheduler`, as the run-now tests of the command line use it), `POST /api/requests` for `run_now` answers `{"outcome": "done", "lines": ["... is starting."]}`.
- `test_move_with_a_time_from_the_page`: `{"kind": "move", "job": "download", "args": {"to": "13:00"}}` is done with `Today's run of Download moves to 1:00 PM.`, and a `to` of `25:00` is refused with the rules' reason.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_dashboard_pane.py tests/test_rules_due.py -q`
Expected: FAIL, `rules` has no `move_refusal`.

- [ ] **Step 3: Implement** the two rule functions (with `_move` calling them), `pane.document` and the three routes.

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/cats_eye/rules.py src/cats_eye/dashboard/pane.py src/cats_eye/dashboard/app.py tests/test_dashboard_pane.py tests/test_rules_due.py
git commit -m "feat: the job pane document and the routes for the six controls"
```

### Task 13: Live updates and the job pane on the page

**Files:**
- Create: `src/cats_eye/dashboard/static/pane.js`, `src/cats_eye/dashboard/static/dialog.js`, `tests/browser/test_act.py`
- Modify: `src/cats_eye/dashboard/static/home.js`, `src/cats_eye/dashboard/static/timeline.js`, `src/cats_eye/dashboard/static/cats-eye.css`, `src/cats_eye/dashboard/templates/home.html`

**Interfaces:**
- Consumes: `GET /api/day`, `GET /api/jobs/<key>`, `POST /api/preview`, `POST /api/requests`.
- Produces: `dialog.js`: `export async function ask(title, body)` shows the sentence for the request `body`, and on "Do it" sends it and shows the outcome; it resolves to `true` when the request was done. Tasks 17, 18 and 21 use it. `home.js`: `export function refresh()` asks for the document at once.

**Live updates** (the main design, section 9):
- The page asks for the document every 3 seconds. Its own now is the document's `now` plus the time passed since that answer arrived, measured with `performance.now()`. Once a second it moves the now line and every mark that says `"now"`. The now label's words change only when a new document arrives.
- A new document changes only what changed: a row is redrawn only when its part of the document differs from what was last drawn; the same for the header, the notices and the job list. An open pane, an open dialog and a field being typed in are never rebuilt by an update.
- When an ask fails, the page shows `The dashboard is not answering. It may be restarting. This page will catch up by itself.` and keeps asking; the line goes when an answer comes. When an answer's `boot` differs from the first one's, the dashboard was restarted and may be a new version: the page reloads itself, at once when no dialog is open, else when it closes.

**The job pane** (laid out as `docs/design/prototypes/home-and-job-pane.html`):
- Clicking a job's row, or its line in the job list, opens the pane in place of the job list; the timeline stays on top and the row is marked as chosen. The choice is kept in the address as `#job=<key>`, so a reload keeps it. "Back to all jobs" closes it.
- Its head: the name, the state as a pill, and the on or off switch.
- Left, "Today's run": Run now, with the tick box "then run the jobs that start after it"; "Run again, then the jobs after it" when the document shows it; Skip the next run; Move today's run, with a time field (5-minute steps) and, when the job has more than one run left today, a choice of which; Stop. Under them, today's changes. A control whose `off` is set is disabled and shows that reason beside it.
- Middle, "How it starts": the rule lines.
- Right, "Recent runs": the usual length, then the runs, each linking to its output.
- The pane's document is asked for with each ask of the day's document while the pane is open.

**Before a change** (the note, 6.4): pressing a control opens a dialog titled with the control's name and the job. It shows the lines `POST /api/preview` gives and the buttons "Do it" and "Cancel"; for a refusal it shows `Not possible: {reason}.` and only "Close". "Do it" sends `POST /api/requests`, shows the lines of the answer, and then asks for the documents at once.

- [ ] **Step 1: Write the failing tests** in `tests/browser/test_act.py`

```python
def test_a_control_says_what_it_will_do_and_then_does_it(served, page):
    url, _, _ = served
    page.goto(url)
    page.click(".ce-row[data-job=publish] .ce-name")
    page.click("button[data-control=skip]")
    dialog = page.locator("dialog[open]")
    assert dialog.locator("li").all_inner_texts() == [
        "The next run of Publish will be skipped (Wed Dec 9, 9:00 AM)."
    ]
    dialog.get_by_role("button", name="Do it").click()
    page.wait_for_selector("dialog[open] .ce-outcome")
    assert "will be skipped" in page.locator("dialog[open] .ce-outcome").inner_text()
```

Further browser tests, one behaviour each:
- `test_the_pane_opens_and_stays_open_through_updates`: after opening Publish's pane, a marker set on the pane's element from the test is still there after three asks, and the address ends `#job=publish`; a reload shows the pane again.
- `test_a_control_the_rules_refuse_is_switched_off_with_the_reason`: in Publish's pane, Run now is disabled and `it is already running or waiting` is shown beside it.
- `test_the_now_line_moves_between_asks`: with the server's clock moved on 10 minutes, the now line's place is further right after the next ask; and with the server's clock still, it has moved after 2 seconds without any new answer changing it.
- `test_only_what_changed_is_redrawn`: a marker set on Build's row from the test survives three asks.
- `test_the_page_says_when_the_dashboard_does_not_answer`: with asks for `/api/day` made to fail in the browser, the line appears; when they work again it goes.
- `test_cancel_changes_nothing`: after "Cancel", the `requests` table is empty.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/browser/test_act.py -q`
Expected: FAIL, there is no `button[data-control=skip]`.

- [ ] **Step 3: Implement.** `test_no_script_builds_html_from_text` covers the new scripts.

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/cats_eye/dashboard tests/browser/test_act.py
git commit -m "feat: live updates, the job pane and its six controls"
```

### Task 14: Run output

**Files:**
- Create: `src/cats_eye/dashboard/templates/run.html`, `tests/test_dashboard_runs.py`
- Modify: `src/cats_eye/dashboard/app.py`, `src/cats_eye/dashboard/static/cats-eye.css`

**Interfaces:**
- Produces: the page `GET /runs/<run id>`, made in Python with the template (escaping on); `OUTPUT_SHOWN_BYTES = 200_000` in `app.py`.

The page shows the job's name, the run's state in words with its symbol, when it was due, started and ended, and then each try: its number, its start and end, its result in words, its exit code, and its saved output in a `<pre>`.
- The output is the file `home / try.output`. It is read only when that path, resolved, is inside `home / "output"`; any other path is treated as no file.
- Only the last `OUTPUT_SHOWN_BYTES` bytes are shown, decoded as UTF-8 with unreadable bytes replaced; above a cut output the page says `Showing the end of the output (the last 200 KB).`
- An empty file: `This try printed nothing. A job that writes to its own log file prints nothing here.` No file: `No output is kept for this try.`
- A run id that does not exist answers 404. The page links back to the home screen with the job chosen.

- [ ] **Step 1: Write the failing tests** in `tests/test_dashboard_runs.py`

```python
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


def test_the_output_is_shown_as_text(home):
    run_id = a_run_with_output(home, b"loaded 3 rows\n<script>alert(1)</script>\n")
    body = client_for(home).get(f"/runs/{run_id}").get_data(as_text=True)
    assert "loaded 3 rows" in body and "succeeded" in body and "Build" in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body and "<script>alert(1)" not in body


def test_only_the_end_of_a_very_large_output_is_shown(home):
    run_id = a_run_with_output(home, b"A" * 300_000 + b"the last line\n")
    body = client_for(home).get(f"/runs/{run_id}").get_data(as_text=True)
    assert "Showing the end of the output (the last 200 KB)." in body
    assert "the last line" in body and body.count("A") < 250_000


def test_output_that_is_not_utf8_is_still_shown(home):
    run_id = a_run_with_output(home, b"caf\xe9 ok\n")
    answer = client_for(home).get(f"/runs/{run_id}")
    assert answer.status_code == 200 and "caf� ok" in answer.get_data(as_text=True)
```

Further tests: `test_a_try_that_printed_nothing_says_so`, `test_a_try_with_no_file_says_so`, `test_a_failed_try_shows_its_exit_code`, `test_an_output_path_outside_the_output_folder_is_not_read` (a try row whose `output` is `../cats-eye.db` is shown as having no file), `test_an_unknown_run_is_not_found`.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_dashboard_runs.py -q`
Expected: FAIL with 404 for `/runs/<id>`.

- [ ] **Step 3: Implement** the route and the template.

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/cats_eye/dashboard tests/test_dashboard_runs.py
git commit -m "feat: the run output page"
```

### Task 15: Pull request B, and owner checkpoint B

Done by the controller.

- [ ] **Step 1:** The four checks on the Mac, a quick `/code-review`, and the Windows run.
- [ ] **Step 2:** With the owner's go-ahead: push `stage-2-act`, open the pull request, `/crosscheck:review <PR#>` once, triage, fix, merge.
- [ ] **Step 3: Owner checkpoint B,** on the target PC, at a time when no real job is running or about to start.
  1. `python -m cats_eye jobs save <data folder>\before-checkpoint-b.toml`, so the real jobs are kept as they are.
  2. `git pull`, the install line, `python -m cats_eye restart all`. Wait for `doctor` to show both running.
  3. The session writes a jobs file in the data folder that holds the real jobs unchanged plus made-up jobs: one that runs by hand and takes about a minute; one a few minutes ahead with a second job that starts after it; one that fails at once. It loads that file.
  4. On the page the owner uses each of the six controls once: run now (once with the tick box); skip the next run; move today's run; turn off and on; stop the one-minute job while it runs; run again after the failure, with the job after it. Before each "Do it" the owner reads the sentence, and after each the session prints `python -m cats_eye runs` and `today` for the owner to compare.
  5. The owner opens one run's output from the pane.
  6. The session loads `before-checkpoint-b.toml` again and shows `jobs list`: only the real jobs.
- [ ] **Step 4:** Record the outcome in the ledger, with what the owner said about the three parked behaviours now that the page states them. Tell the owner this is a good moment to compact.

---

## Pull request C: edit

### Task 16: Requests for one job, shared things, and the master copy of the jobs

**Files:**
- Create: `tests/test_rules_jobs.py`
- Modify: `src/cats_eye/model.py`, `src/cats_eye/rules.py`, `src/cats_eye/jobsfile.py`, `src/cats_eye/db.py`, `src/cats_eye/store.py`, `src/cats_eye/scheduler.py`, `src/cats_eye/said.py`, `src/cats_eye/cli.py`
- Test: `tests/test_db.py`, `tests/test_store_state.py`, `tests/test_scheduler.py`, `tests/test_cli_jobs.py`, `tests/test_ask.py`

**Interfaces:**

```python
# model.py
class Job:    ...; changed_on_page: bool = False     # last changed on the page; never in a jobs file
class State:  ...; removed_on_page: frozenset[str] = frozenset()   # keys of jobs removed on the page

# db.py: step 3
"ALTER TABLE jobs ADD COLUMN changed_on_page INTEGER NOT NULL DEFAULT 0;"

# jobsfile.py
def shared_from_dict(raw: object) -> dict[str, str | None]: ...   # raises Problems; from_dict uses it

# store.py
def add_shared(conn, keys: Iterable[str]) -> None: ...   # adds the keys that are not there, with no name

# rules.py: three new requests, and one more argument for load_jobs
Request("save_job", key, {"job": {<the job as a jobs file writes it>}, "new": bool})
Request("remove_job", key)
Request("set_shared", None, {"things": {key: name or None}})
Request("load_jobs", None, {"file": {...}, "replace": bool})
```

**The rules.** The way a jobs file changes the jobs (`_load_jobs`: whether a job is on, when its times start to count, which unused changes are dropped, what happens to the waiting runs of a job that is removed or turned off) moves into one helper that all of these use, so one job saved on the page behaves exactly as that job changed in a loaded file.

- **`save_job`.** Refused with `there is already a job with the key "<key>"` when `new` is true and the key is a job, and with the usual "no job called" reason when `new` is false and it is not. The entry is read as a jobs file reads it, in a file made of the jobs in their order with this one in its place (at the end when it is new), with every shared thing any of them names taken as declared; its mistakes are the refusal, joined with `; ` as `load_jobs` does. So a wrong time, a job that would start after itself, a chain that loops and a name another job has are all refused with the jobs file's own words. The saved job has `changed_on_page` true, and its key leaves `removed_on_page`.
- **`remove_job`.** Refused when another job starts after it: `Load starts after it; change or remove it first` (several: `Load, Report start after it; change or remove them first`). The job is removed as a loaded file without it would remove it, and its key joins `removed_on_page`.
- **`set_shared`.** The rules check it and change no state: the keys must be as a jobs file allows, and a thing some job shares must stay: `"bi-token" is shared by Refresh, Publish; change those jobs first`.
- **`load_jobs`.** Without `replace`, refused when the file would change or remove a job whose `changed_on_page` is true (after the rule that keeps a job on or off when the file does not say), or holds a key in `removed_on_page`: `these jobs were last changed on the page, and this file would undo that: <names>. Save the jobs first (jobs save), or add --replace to load the file anyway`. A file whose entry for such a job equals the job is not an undo. A load that is carried out leaves every job with `changed_on_page` false and `removed_on_page` empty.

**The store and the scheduler.** `changed_on_page` is a column of `jobs`, never part of the job's spec. `load_state` fills `removed_on_page` from the removed rows that have the column set; `save_state` writes the column for saved and removed jobs, and clears it on removed rows whose key left the set. When the scheduler accepts `save_job` it adds the shared things the job names (`store.add_shared`); when it accepts `set_shared` it replaces the table.

**The command line.** `jobs load` gains `--replace`. `said` gains: `save_job`: done `{name} is saved.`, will `{name} will be saved.`; `remove_job`: done `{name} is removed.`, will `{name} will be removed. Its past runs are kept.`; `set_shared`: done `The shared things are saved.`, will `The shared things will be saved.`

- [ ] **Step 1: Write the failing tests** in `tests/test_rules_jobs.py`

```python
REPORT = {"name": "Report", "command": "true", "folder": ".", "start": {"at": ["10:00"]}}


def test_a_job_is_added_and_its_times_count_from_now():
    w = World(job("a", start=at("08:00")), start=local(7))
    assert w.request("save_job", "report", job=REPORT, new=True) is None
    added = w.state.jobs["report"]
    assert (added.name, added.start, added.on, added.on_since) == (
        "Report", at("10:00"), True, local(7),
    )
    assert added.changed_on_page and not w.state.jobs["a"].changed_on_page


def test_a_changed_rule_counts_from_now_and_drops_the_changes_made_for_the_old_one():
    w = World(job("a", start=at("08:00")), start=local(7))
    assert w.request("skip", "a") is None
    later = {"name": "A", "command": "true", "folder": ".", "start": {"at": ["09:00"]}}
    assert w.request("save_job", "a", job=later, new=False) is None
    assert w.state.changes == () and w.state.jobs["a"].on_since == local(7)
    w.to(local(9))
    assert [(r.due_at, r.state.value) for r in w.runs("a")] == [(local(9), "running")]


def test_a_job_that_is_off_stays_off_when_its_entry_does_not_say():
    w = World(job("a", start=at("08:00"), on=False), start=local(7))
    entry = {"name": "A", "command": "true", "folder": ".", "start": {"at": ["08:00"]}}
    assert w.request("save_job", "a", job=entry, new=False) is None
    assert w.state.jobs["a"].on is False


@pytest.mark.parametrize(
    "key, entry, new, reason",
    [
        ("a", REPORT, True, 'there is already a job with the key "a"'),
        ("nothing", REPORT, False, 'there is no job called "nothing"'),
        ("report", {**REPORT, "start": {"at": ["25:00"]}}, True, "report: "),
        ("report", {**REPORT, "start": {"after": "report"}}, True, "report: it cannot start after itself"),
        ("report", {**REPORT, "name": "A"}, True, '"A" is the name of two jobs: a, report'),
        ("a", {**REPORT, "name": "A", "start": {"after": "b"}}, False, "the chain a, b loops back on itself"),
    ],
)
def test_a_job_that_cannot_be_saved_is_refused_in_the_jobs_files_words(key, entry, new, reason):
    w = World(job("a", start=at("08:00")), job("b", start=after("a")), start=local(7))
    before = w.state
    refused = w.request("save_job", key, job=entry, new=new)
    assert refused is not None and reason in refused and w.state.jobs == before.jobs


def test_removing_a_job():
    w = World(job("a", start=at("08:00")), job("b", start=after("a")), start=local(7))
    assert w.request("remove_job", "a") == "B starts after it; change or remove it first"
    assert w.request("remove_job", "b") is None
    assert list(w.state.jobs) == ["a"] and w.state.removed_on_page == {"b"}


def test_a_file_that_would_undo_a_change_made_on_the_page_is_refused():
    a = job("a", start=at("08:00"))
    w = World(a, start=local(7))
    later = {"name": "A", "command": "true", "folder": ".", "start": {"at": ["09:00"]}}
    assert w.request("save_job", "a", job=later, new=False) is None
    refused = w.load(a)  # the older file
    assert refused is not None and refused.startswith(
        "these jobs were last changed on the page, and this file would undo that: A."
    )
    assert w.load(replace(a, start=at("09:00"))) is None  # a file that says the same is no undo
    assert not w.state.jobs["a"].changed_on_page
```

`World.load` gains the keyword `replace_page: bool = False`, sent as the request's `replace`. Further tests, one behaviour each:
- `test_replace_loads_the_file_anyway`: the older file with `replace_page=True` loads, and every flag is cleared.
- `test_a_file_that_brings_back_a_job_removed_on_the_page_is_refused`, and `test_saving_a_job_again_takes_it_off_the_removed_list`.
- `test_a_removed_jobs_waiting_run_is_skipped_and_its_running_run_goes_on`.
- `test_a_job_shared_thing_may_be_new`: `save_job` with `shares: ["new-thing"]` is accepted.
- `test_set_shared`: accepted for a set that keeps every thing in use; refused with the sentence above when it drops one; refused for a key with a capital letter.

In the other test files:
- `tests/test_db.py`: `test_a_version_2_database_gains_the_column`, in the way the existing upgrade test does it; the jobs are kept.
- `tests/test_store_state.py`: `test_changed_on_page_and_removed_on_page_survive_a_save_and_a_load`, and `test_a_jobs_file_never_holds_changed_on_page` (`jobsfile.job_to_dict` of such a job has no such key).
- `tests/test_scheduler.py`: `test_saving_a_job_adds_the_shared_things_it_names`, `test_set_shared_replaces_the_table`.
- `tests/test_cli_jobs.py`: `test_load_refuses_to_undo_the_page_and_replace_goes_on`: the first prints `Not done: these jobs were last changed on the page, ...` and returns 1; with `--replace` it prints the count line.
- `tests/test_ask.py`: the new sentences.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_rules_jobs.py -q`
Expected: FAIL: `"save_job" is not something cats-eye can do`.

- [ ] **Step 3: Implement,** rules first, then the store and the scheduler, then the command line.

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass, the existing `load_jobs` tests unchanged.

- [ ] **Step 5: Commit**

```bash
git add src/cats_eye tests
git commit -m "feat: requests for one job and for shared things; jobs load will not undo the page"
```

### Task 17: The job form

**Files:**
- Create: `src/cats_eye/dashboard/forms.py`, `src/cats_eye/dashboard/templates/job_form.html`, `src/cats_eye/dashboard/static/form.js`, `tests/test_dashboard_forms.py`, `tests/browser/test_edit.py`
- Modify: `src/cats_eye/dashboard/app.py`, `src/cats_eye/dashboard/pane.py`, `src/cats_eye/dashboard/static/pane.js`, `src/cats_eye/dashboard/templates/home.html`, `src/cats_eye/dashboard/static/cats-eye.css`, `tests/test_whatif.py`

**Interfaces:**

```python
# dashboard/forms.py
def entry_of(job: Job) -> dict[str, Any]: ...     # jobsfile.job_to_dict(job) without "on"
def key_from_name(name: str, taken: Collection[str]) -> str: ...
    # lowercase; each run of characters other than a-z and 0-9 becomes one hyphen; hyphens at the
    # ends are dropped; "job" when nothing is left; "-2", "-3"... added until it is not in `taken`
def folder_warning(entry: Mapping[str, Any]) -> str | None: ...
    # "The folder does not exist on this PC: <folder>" when it is text and not a folder
```

- `PAGE_KINDS` gains `save_job` and `remove_job`. For `save_job` the `args` are `job` (an object) and `new` (true or false).
- `GET /jobs/new` and `GET /jobs/<key>/edit` (404 for an unknown key) give the form page. `GET /api/jobs/<key>/entry` gives `{"key", "entry", "names": {key: name of every other job}, "shared": [keys]}`; `GET /api/jobs/new/entry` gives the same with an empty entry.
- `POST /api/preview` for `save_job` adds `"warning": folder_warning(entry)` to its answer (null when there is none).
- The pane document's rule lines gain `"edit": "/jobs/<key>/edit#<part>"`, and the home page's header gains "+ Add job".

**The form** has one part for each line of the main design's 6.1, each a plain sentence with its fields, in this order: the name; what it runs (the command, the folder, and values given to it, one `NAME=value` a line); when it starts (one of: at these times on these days; every so many minutes or hours, counted from a time, on these days, with "until it succeeds, then switch itself off"; after another job, "only if it succeeded" or "either way"; only by hand); what it shares (a tick for each shared thing, and a field to name a new one); a check to wait for (the command, how often, for how long, and then: run it anyway, or skip it); exit codes that mean "not yet"; if it fails (how many more tries, how long between them); too long (a limit, or none); if missed; late start; if interrupted; email me (a tick for each of the four events); the usual length to assume until it has run.

- A new job's key is suggested from its name by `key_from_name` and can be typed over; an existing job's key is shown and cannot change.
- The script builds the entry exactly as a jobs file would hold it (durations as `30m`, times as `08:45`, days as `mon`), leaving out a setting that is at its default. It works out nothing else.
- "Save" asks `POST /api/preview`. A refusal is shown at the top of the form, one mistake a line (the refusal split at `; `). Otherwise the dialog of Task 13 shows the lines and the folder warning, and "Do it" sends the request and returns to the home page with the job chosen.
- "Remove this job", on an existing job, goes the same way with `remove_job`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_dashboard_forms.py`:

```python
def test_a_key_from_a_name():
    assert forms.key_from_name("Dashboard refresh", ()) == "dashboard-refresh"
    assert forms.key_from_name("  Año 2026: Q1!  ", ()) == "a-o-2026-q1"
    assert forms.key_from_name("!!!", ()) == "job"
    assert forms.key_from_name("Build", ("build", "build-2")) == "build-3"


def test_the_entry_of_a_job_reads_back_as_the_same_job():
    refresh = jobsfile.parse(EXAMPLE).jobs["dashboard-refresh"]
    entry = forms.entry_of(replace(refresh, on=False))
    assert "on" not in entry
    assert jobsfile.job_from_dict("dashboard-refresh", entry) == refresh


def test_saving_a_job_from_the_page(home, tmp_path):
    morning_in_the_database(home)
    client = client_for(home)
    entry = {"name": "Report", "command": "true", "folder": str(tmp_path), "start": {"at": ["11:00"]}}
    body = {"kind": "save_job", "job": "report", "args": {"job": entry, "new": False}}
    asked = post(client, "/api/preview", body).get_json()
    assert asked["refusal"] is None and asked["warning"] is None
    assert asked["lines"][0] == "Report will be saved."
    assert post(client, "/api/requests", body).get_json() == {
        "outcome": "done", "lines": ["Report is saved."],
    }
```

Further tests: `test_a_folder_that_does_not_exist_is_a_warning_not_a_refusal`; `test_a_mistake_in_the_form_is_the_refusal` (a time of `25:00` gives a refusal that starts `report: `); `test_the_entry_route` (the entry, the other jobs' names and the shared keys; 404 for an unknown key); `test_the_form_pages` (200 for `/jobs/new` and `/jobs/build/edit`, 404 for `/jobs/nothing/edit`); `test_removing_a_job_from_the_page`.

In `tests/test_whatif.py`: `test_saving_a_new_time_says_what_moves` (a job at 10:00 with a job after it, saved with 11:00 at 9:00: the lines are `A will be saved.`, `A moves from about 10:00 AM to about 11:00 AM.` and `B moves from about 10:10 AM to about 11:10 AM.`); `test_removing_a_job_says_which_runs_go`.

In `tests/browser/test_edit.py`:
- `test_adding_a_job`: "+ Add job"; the name `Weekly extract`; the key field shows `weekly-extract`; a command, an existing folder, "at 11:00"; Save; the dialog's first line is `Weekly extract will be saved.`; after "Do it" the home page has a row for it with a planned mark.
- `test_changing_a_jobs_time`: from Report's pane, "Change" beside When opens the form with its settings filled in; a new time is saved and the row's words change.
- `test_a_mistake_is_shown_on_the_form`: an empty command shows the jobs file's sentence for it and nothing is sent.
- `test_removing_a_job`.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_dashboard_forms.py tests/browser/test_edit.py -q`
Expected: FAIL, `No module named 'cats_eye.dashboard.forms'`.

- [ ] **Step 3: Implement.**

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/cats_eye/dashboard tests
git commit -m "feat: add, change and remove a job on the page"
```

### Task 18: Settings

**Files:**
- Create: `src/cats_eye/dashboard/templates/settings.html`, `src/cats_eye/dashboard/static/settings.js`, `tests/test_dashboard_settings.py`
- Modify: `src/cats_eye/mail.py`, `src/cats_eye/cli.py`, `src/cats_eye/dashboard/app.py`, `src/cats_eye/dashboard/templates/home.html`, `src/cats_eye/dashboard/static/cats-eye.css`, `tests/browser/test_edit.py`

**Interfaces:**

```python
# mail.py  (the checks cli._mail_set makes, moved so the page makes the same ones)
def read(server: str, port: int, user: str | None, sender: str, to: str) -> Settings: ...
    # raises ValueError with a sentence both the command line and the page can show:
    # "Give at least one address to send to."  /  "'x' is not an email address, so nothing was changed."
```

`mail set` prints these sentences. Its one sentence that named the option, "Give at least one address after --to.", becomes the first of them, and the test that compares it is updated.

- `PAGE_KINDS` gains `set_shared`, with the `args` `things`.
- `GET /settings`: the page. `GET /api/settings` answers `{"mail": {"server", "port", "user", "from", "to", "password": "stored" | "not stored" | "cannot be checked (...)"} or null, "shared": [{"key", "name", "used_by": [job names]}], "address": "http://127.0.0.1:2287"}`.
- `POST /api/settings/mail`, body `{"server", "port", "user", "from", "to", "password"}`: reads it with `mail.read`; a password that is given is put in the password store first, as the command does; a missing or empty password is accepted only when one is already stored; then `mail.save`. Answers `{"ok": true, "lines": ["Mail is set up to send from <address>."]}`, or 400 with `{"error": "<the sentence>"}` and nothing saved.
- `POST /api/settings/mail/test`: as `mail test`. Answers `{"ok": true, "lines": ["Sent a test email to <addresses>."]}` or `{"ok": false, "lines": ["Not sent: <reason>."]}`.
- `POST /api/settings/checks`: runs `doctor.checks(home, clock)` and answers `{"checks": [{"level": "ok" | "warn" | "fail", "text": "..."}]}`, each as `doctor` words it. It is a POST because the checks write a probe to the password store and sign in to the mail server. The route calls `app.config["CHECKS"]`, which `create_app` sets to `doctor.checks`, so a test can put a stand-in there.

**The password** is never in any answer, page or log. The mail routes log nothing from the request. An error from the password store or the mail server is answered and logged only as the safe sentences of `mail.SendFailed`, `mail.NotSetUp` and `secrets.Unavailable`; any other error by its class name alone.

**The page** has four parts, each its own `<section>`, so that a part for stored secrets can be added later: Mail (the fields, a password field that is always empty with the word stored or not stored beside it, "Save" and "Send a test"); Shared things (each with its name and the jobs that use it; rename, add, and remove for one no job uses, each through the dialog of Task 13 and `set_shared`); Theme (the same three choices as the header); Checks ("Run the checks", then each line with its level as a word and a symbol). The address of the dashboard is shown at the top. The home page's header gains a link to it.

- [ ] **Step 1: Write the failing tests** in `tests/test_dashboard_settings.py`

```python
MAIL = {"server": "mail.example", "port": 587, "user": "", "from": "a@example.com",
        "to": "b@example.com, c@example.com", "password": "s3cret-xyz"}


def test_saving_the_mail_settings_stores_the_password_and_never_shows_it(home, fake_keyring):
    client = client_for(home)
    saved_answer = post(client, "/api/settings/mail", MAIL)
    assert saved_answer.get_json() == {"ok": True, "lines": ["Mail is set up to send from a@example.com."]}
    assert fake_keyring.stored[("cats-eye", "mail")] == "s3cret-xyz"
    shown = client.get("/api/settings")
    assert shown.get_json()["mail"] == {
        "server": "mail.example", "port": 587, "user": "a@example.com", "from": "a@example.com",
        "to": "b@example.com, c@example.com", "password": "stored",
    }
    everything = shown.get_data(as_text=True) + client.get("/settings").get_data(as_text=True)
    log = (home / "logs" / "dashboard.log").read_text(encoding="utf-8")
    assert "s3cret-xyz" not in everything + saved_answer.get_data(as_text=True) + log
    for file in home.glob("cats-eye.db*"):  # the database and its write-ahead log
        assert b"s3cret-xyz" not in file.read_bytes()


def test_the_other_settings_can_change_without_typing_the_password_again(home, fake_keyring):
    client = client_for(home)
    post(client, "/api/settings/mail", MAIL)
    assert post(client, "/api/settings/mail", {**MAIL, "port": 465, "password": ""}).status_code == 200
    assert fake_keyring.stored[("cats-eye", "mail")] == "s3cret-xyz"


def test_a_first_save_needs_a_password(home, fake_keyring):
    answer = post(client_for(home), "/api/settings/mail", {**MAIL, "password": ""})
    assert answer.status_code == 400
    assert answer.get_json() == {"error": "No password was given, so nothing was changed."}
```

Further tests, one behaviour each:
- `test_an_address_that_is_not_one_is_refused_and_nothing_is_saved`.
- `test_a_password_store_that_cannot_be_used_is_said_safely` (with the fixture `failing_keyring`: 400, `The password was not saved: ...`, and `mail.load` is still `None`).
- `test_an_unexpected_error_from_the_password_store_names_only_its_class` (with `raising_keyring`: the answer and the log hold the class name and not the error's text).
- `test_send_a_test`: with `smtplib.SMTP` replaced by `FakeSMTP`, the answer is `Sent a test email to b@example.com, c@example.com.`; with mail not set up, `{"ok": false, "lines": ["Not sent: ..."]}`. No real server is reached.
- `test_the_checks_are_doctors_own_words`: with `app.config["CHECKS"]` set to a function that calls `doctor.checks` with stand-ins for `run`, `platform` and `smtp`, the answer's levels and texts equal what that function returns.
- `test_shared_things_and_who_uses_them`, `test_removing_a_shared_thing_in_use_is_refused`.
- `test_the_settings_routes_need_the_token`.
- The existing tests of `mail set` pass, with the one sentence above updated.

In `tests/browser/test_edit.py`: `test_the_settings_page` (the four parts are there; the password field is empty though one is stored; "Run the checks" lists lines that start with a level word).

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_dashboard_settings.py -q`
Expected: FAIL with 404 for `/api/settings/mail`.

- [ ] **Step 3: Implement.**

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/cats_eye tests
git commit -m "feat: settings: mail, shared things, the theme and the checks"
```

### Task 19: Pull request C

Done by the controller: the four checks on the Mac, a quick `/code-review`, the Windows run, and with the owner's go-ahead the push of `stage-2-edit`, the pull request, `/crosscheck:review <PR#>` once with its triage and fixes, and the merge. The target PC is updated together with pull request D (Task 22). Tell the owner this is a good moment to compact.

---

## Pull request D: drag

### Task 20: A day as it would be, and what can be dragged

**Files:**
- Modify: `src/cats_eye/dashboard/day.py`, `src/cats_eye/dashboard/forms.py`, `src/cats_eye/dashboard/app.py`
- Test: `tests/test_dashboard_day.py`, `tests/test_dashboard_forms.py`, `tests/test_dashboard_pane.py`

**Interfaces:**

```python
# dashboard/forms.py
class Refused(Exception): ...     # its text is the reason, in the rules' words where they have one
def move_request(job: Job, from_at: datetime, to_at: datetime, tz: tzinfo) -> Request: ...
    # Request("move", key, {"from": "09:00", "to": "10:15"}): both as local clock times
def retime_request(job: Job, from_at: datetime, to_at: datetime, tz: tzinfo) -> Request: ...
    # Request("save_job", key, {"job": <its entry with that one time replaced>, "new": False})
```

- A piece in the day document gains one of two things. `"drag": {"from_at": "<its slot>", "min_at": "<the first 5-minute moment at or after now>"}` when it can be dragged: a run still to come that no run exists for yet, of a job that starts at set times. Otherwise `"no_drag": "<why>"`:

  | The piece | `no_drag` |
  |---|---|
  | It has ended | `Already done. A finished run cannot be moved.` |
  | It is running | `Already running. You can stop it, but not move it.` |
  | Its run exists and waits | `Already due. You can stop it, but not move it.` |
  | To come, of a job that starts after another | `It starts after {Name}, so it follows that job. Drag {Name} instead.` |
  | To come, of a job that repeats | `It repeats, so it has no set time to drag. Use "Move today's run", or change its rule.` |

- The two acting routes accept, for `move`, the `args` `from_at` and `to_at` (moments) in place of `from` and `to`, and turn them into the request with `forms.move_request`. `PAGE_KINDS` gains `retime`, with the same two `args`, turned into a `save_job` request with `forms.retime_request`. A `forms.Refused` is answered as a refusal.
- `retime_request` replaces, in the job's times, the one that equals `from_at`'s local clock time with `to_at`'s, and keeps the days. It refuses a job that does not start at set times (with `rules.move_refusal`'s reason, or the repeat sentence above), a `from_at` that is not one of its times (`it has no run at that time`), and a time it already has (`it already has a run at that time`).
- For `move` and `retime`, `POST /api/preview` also answers `"day"`: the day document made from the state the rules would give (`day.document(..., state=preview.after)`), and `"to_label"`: the new time in words (`10:15 AM`). For a refusal `day` is null.

- [ ] **Step 1: Write the failing tests**

In `tests/test_dashboard_day.py`:

```python
def test_what_can_be_dragged_and_why_not(home):
    w = World(
        job("a", start=at("08:00")),
        job("b", start=at("10:00")),
        job("c", start=after("b")),
        job("d", start=every("6h")),
        start=local(7),
    )
    w.to(local(8, 10))  # a is running; d's first run in this world is at noon
    conn = saved(home, w, {"a": 3600, "b": 600, "c": 60, "d": 60})
    doc = day.document(conn, local(8, 10), LA)
    drag = {
        row["key"]: [(p.get("drag"), p.get("no_drag")) for p in row["pieces"]] for row in doc["rows"]
    }
    assert drag["a"] == [(None, "Already running. You can stop it, but not move it.")]
    assert drag["b"] == [({"from_at": t(10), "min_at": t(8, 10)}, None)]
    assert drag["c"] == [(None, "It starts after B, so it follows that job. Drag B instead.")]
    assert drag["d"][0][1].startswith("It repeats, so it has no set time to drag.")
```

Further tests: `test_min_at_is_the_next_five_minutes` (at 8:12:30 it is 8:15); `test_an_ended_and_a_waiting_piece_say_why`; `test_a_day_as_it_would_be` (the document for the state after a move of `b` to 11:00 has `b`'s planned mark at 11:00 and `c`'s at 11:10, and the database is unchanged).

In `tests/test_dashboard_forms.py`:

```python
def test_from_now_on_replaces_only_the_time_that_was_dragged():
    twice = job("a", start=at("09:00", "15:00", days="mon tue"))
    asked = forms.retime_request(twice, local(9), local(10, 15), LA)
    assert (asked.kind, asked.job_key, asked.args["new"]) == ("save_job", "a", False)
    assert asked.args["job"]["start"] == {"at": ["10:15", "15:00"], "days": ["mon", "tue"]}


def test_a_drag_becomes_a_move_in_local_clock_times():
    asked = forms.move_request(job("a", start=at("09:00")), local(9), local(10, 15), LA)
    assert asked == Request("move", "a", {"from": "09:00", "to": "10:15"})
```

And `test_retime_refusals` (a repeating job, a job after another, a `from_at` that is not one of its times, a `to_at` it already has).

In `tests/test_dashboard_pane.py`: `test_a_preview_of_a_drag_carries_the_day_as_it_would_be` (`POST /api/preview` with `{"kind": "move", "job": "b", "args": {"from_at": ..., "to_at": ...}}` answers the lines, `"to_label": "11:00 AM"` and a `day` whose row for `c` has its planned mark at 11:10; a `to_at` in the past answers the refusal `that time has already passed` and a null `day`), and `test_retime_is_sent_as_a_saved_job`.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/test_dashboard_day.py tests/test_dashboard_forms.py tests/test_dashboard_pane.py -q`
Expected: FAIL, the pieces have no `drag`.

- [ ] **Step 3: Implement.**

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/cats_eye/dashboard tests
git commit -m "feat: the day as a move would leave it, and which runs can be dragged"
```

### Task 21: Dragging on the timeline

**Files:**
- Create: `src/cats_eye/dashboard/static/drag.js`, `tests/browser/test_drag.py`
- Modify: `src/cats_eye/dashboard/static/home.js`, `src/cats_eye/dashboard/static/timeline.js`, `src/cats_eye/dashboard/static/pane.js`, `src/cats_eye/dashboard/static/dialog.js`, `src/cats_eye/dashboard/static/cats-eye.css`

**Interfaces:**
- Consumes: a piece's `drag` and `no_drag`; `POST /api/preview` and `POST /api/requests` with `move` and `retime`.

**Behaviour** (the main design, section 9, and `docs/design/prototypes/drag.html`):
- A piece with `drag` shows that it can be dragged (a solid outline, a grab cursor). Pressing a piece with `no_drag` shows that reason in a bubble above it for about 3 seconds. As in the prototype, the bubble is the element `#bubble` and the question is `#pop`; while a preview is drawn the element `.ce-app` has the class `previewing`.
- While a piece is dragged, its moment is the pointer's place in the range, rounded to 5 minutes and never earlier than `min_at`, nor later than the range's end. Each time that moment changes the page asks `POST /api/preview` for the move, and when the answer comes draws the timeline from its `day`, marked as a preview, with a bubble that says the answer's `to_label` and the dragged piece's words; for a refusal the bubble says the reason. Only the answer to the latest ask is drawn. The page works out no time and no plan itself.
- Asking for the day's document is paused while a piece is dragged and while the question is open.
- Letting go where it started, or after a refusal, puts everything back. Otherwise the page asks, beside the piece: `Move {Name} from {old time} to {new time}?` with the preview's lines and three buttons: "Just today", "From now on", "Cancel". "Just today" sends the `move`. "From now on" asks `POST /api/preview` for `retime`, shows its lines in the same box with "Do it" and "Cancel", and then sends it. "Cancel" puts everything back.
- Every drag has a button that does the same thing: the dialog of "Move today's run" in the pane gains the same choice between "Just today" and "From now on".

- [ ] **Step 1: Write the failing tests** in `tests/browser/test_drag.py`. The fixture `served_for_drag` is the world of Task 20's first test at 8:10. A helper `drag(page, selector, dx)` presses the middle of the element, moves the mouse in ten steps and stops without letting go; `drop(page)` lets go.

```python
def test_a_drag_snaps_previews_and_asks(served_for_drag, page):
    url, _, home = served_for_drag
    page.goto(url)
    bar = ".ce-row[data-job=b] .ce-bar.ce-plan"
    page.wait_for_selector(bar)
    before = page.locator(".ce-row[data-job=c] .ce-bar.ce-plan").bounding_box()["x"]
    drag(page, bar, 97)                      # an odd distance, so the time must snap
    page.wait_for_selector(".ce-app.previewing")
    said = page.locator("#bubble").inner_text()
    assert re.match(r"1[01]:[0-5][05] AM", said)          # a 5-minute time
    assert page.locator(".ce-row[data-job=c] .ce-bar.ce-plan").bounding_box()["x"] > before
    drop(page)
    question = page.locator("#pop")
    assert question.inner_text().startswith("Move B from 10:00 AM to ")
    assert [b.inner_text() for b in question.get_by_role("button").all()] == [
        "Just today", "From now on", "Cancel",
    ]
    question.get_by_role("button", name="Just today").click()
    page.wait_for_selector(".ce-app:not(.previewing)")
    conn = db.connect(home)
    assert [c.kind for c in store.load_state(conn, local(8, 10)).changes] == ["move"]
```

Further browser tests, one behaviour each:
- `test_cancel_puts_it_back`: after "Cancel" the bar is where it was and there is no change in the database.
- `test_from_now_on_changes_the_rule`: after "From now on" and "Do it", the job's times in the database are the new time.
- `test_a_run_that_cannot_move_says_why`: pressing `a`'s running bar shows `Already running. You can stop it, but not move it.`; pressing `c`'s shows the sentence that names B.
- `test_a_run_cannot_be_dragged_into_the_past`: dragged far to the left, the bubble's time is not earlier than 8:10 and no refusal is shown.
- `test_the_move_button_offers_the_same_choice`.

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest tests/browser/test_drag.py -q`
Expected: FAIL, the page never gets the class `previewing`.

- [ ] **Step 3: Implement.** `test_no_script_builds_html_from_text` covers `drag.js`.

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/cats_eye/dashboard tests/browser/test_drag.py
git commit -m "feat: drag a run to a new time, for today or from now on"
```

### Task 22: Pull request D, and the final check on the target PC

Done by the controller.

- [ ] **Step 1:** The four checks on the Mac, a quick `/code-review`, the Windows run; with the owner's go-ahead the push of `stage-2-drag`, the pull request, `/crosscheck:review <PR#>` once with its triage and fixes, and the merge.
- [ ] **Step 2: The final check,** on the target PC, at a time when no real job is running or about to start. It covers pull requests C and D and the note's "done when" list.
  1. `python -m cats_eye jobs save <data folder>\before-final-check.toml`. Then `git pull`, the install line, `python -m cats_eye restart all`, and `doctor` with no failure.
  2. On the page the owner adds a made-up job that runs by hand (a command that prints one line, in a folder that exists), runs it, and reads its output.
  3. The owner changes that job to start a few minutes ahead (the seventh control), reads the sentence, and saves. Then drags it 10 minutes later, "Just today"; then drags it again, "From now on". The session prints `today` and `jobs list` for the owner to compare.
  4. Settings: the mail settings are shown with no password; "Send a test" arrives; "Run the checks" shows what `doctor` prints.
  5. The owner turns the made-up job off and removes it on the page. The session runs `python -m cats_eye jobs load <data folder>\before-final-check.toml`: nothing on the page changed a real job, so it loads without `--replace`, and `jobs list` shows only the real jobs. If it is refused, the session shows the reason to the owner before anything else is done.
  6. On the next normal morning the owner looks at the page after the real jobs have run: the timeline shows each run as it happened, and the session's `runs` says the same.
- [ ] **Step 3:** Record the outcome in the ledger, and each line of the note's "done when" with what confirmed it. Stage 2 is complete. Tell the owner, and that this is a good moment to compact.

---

## What this plan leaves for later

- **Stored secrets:** their own stage, directly after this one (the note, section 3). The settings page is built in separate sections so one can be added.
- **A plan for a job that repeats every minute or two is slow to work out**, on the page as it already is in `today`: the forecast keeps every run it makes. Dropping ended runs from its copy of the state, as the store does for the real scheduler, is the likely fix. Until then the page is tested at the size in Task 6.
- **Undoing a skip.** The rules have no request for it, so the page does not offer it.
- **Loading and saving whole jobs files on the page,** `setup` and `restart`: command line only (the note, 6.7).
- **Opening the page from another device, a result between succeeded and failed, a retry that runs a different command, a job's own log file in place of its saved output:** non-goals of this stage (the note, section 3).
- **The tray icon, the README, publishing:** stage 4.
