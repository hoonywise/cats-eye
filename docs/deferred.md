# Deferred items

Known bugs, review findings and rough edges that were put off instead of fixed. They are kept here so none is lost.

- **Adding:** an item goes in here in the same pull request that defers it. Say what goes wrong, where, why it waits, and where it came from.
- **Removing:** the pull request that fixes or drops an item takes it out in the same change.
- **GitHub issues:** an item becomes an issue only when the owner asks for one.

The newest work comes first. The stage 1 list at the end was not checked against today's code.

## Flaky tests

- `tests/browser/test_sql_page.py::test_a_sql_export_cannot_wait_for_a_command` failed once in a full macOS run on 2026-12-17. It waits up to 5 s for the form's error message. It passed 5 times out of 5 alone and in the full rerun, and why it was slow is not known.
- During stage 1, one GitHub Windows job failed once in a runner test that checks a killed process is gone at once. It could not be repeated in 40 tries on a Windows PC. Four such tests now wait up to 5 s, and the cause was never pinned down.

## PR #18: the Off switch (2026-12-17)

- An interrupted run that was put back in line, then turned off, ends skipped, not interrupted (`rules._skip_waiting`). The design says a run waiting its turn is skipped. Ending it interrupted would need an alert from a step that makes none. The owner got the "being run again" email before that.
- The Off preview's "but it gets no more tries" line also shows when previewing another request (a move, say) on a job that is already off while its run goes (`whatif._stays`). The line is true, but it is not about that request.
- When the runner cannot start after Off, its own reason ("its runner could not be started: ...") replaces "the job was turned off" (`scheduler._fail_unstarted`). Otherwise the run ends as the design says. No scheduler test covers that path.
- A job turned off during its try, then removed before the try ends, gets "the job was turned off" instead of "the job was removed". Wording only.
- A database updated while an off job's run of the schedule's is already waiting to retry still gets that retry. It was made under the old rule. Updating only when nothing runs avoids it.
- Tests not written:
  - the Off preview while a Run now is running;
  - the Off preview for a run waiting to try again ("A's run will be failed: the job was turned off.");
  - the command line's `skip` on a job that is off ("Not done: it is off.", exit code 1).
- `rules._skip_waiting` writes out `origin != "manual"` instead of using a small `_by_hand` helper.

## Stage 4: SQL (PRs #14 and #16, 2026-12-16)

- Narrow races:
  - a stopped export's `_drop_partial` and a newer try (PR #14, #14);
  - a connection changed during the password lookup (PR #14, #16);
  - a reload changing `sql.file` during the lookup (PR #14, second half of #3);
  - the runner's kept names when `store.connections` fails at start;
  - a save racing a connection's removal. The window is seconds wide, and the run says why it failed (PR #16, #4).
- SQLite on a Windows share (UNC path) fails through `as_uri` (PR #14, #5).
- `doctor` tests connections one at a time (PR #14, #25).
- Old notices: a start that looks nothing up records nothing, so an old notice can come back until the next start.
- A file-fallback notice still names the stored secret, not the connection (stage 3 wording).
- ODBC: a braced value (`Extra={PWD=x}`) is not scanned for a password.
- Upgrade note: a stored job whose values use a `CATS_EYE_DB_PASSWORD_` name would stop jobs loading. The prefix is new, so none should exist.
- A CRLF inside a query: tomllib already gives LF, and only an explicit `\r` escape makes one (PR #16, #2). A CRLF query written by hand comes back with LF once saved from the page (m17).
- The export folder and file name are trimmed. Win32 strips trailing spaces anyway, and this is the plan's ruling (PR #16, #5).
- Test holds a dashboard thread while it runs (PR #16, #8).
- Page details:
  - Cancel can leave a not-set-up secret's name in the password list until the next redraw (m6);
  - a Test answer can still show for a connection removed while it ran (m7);
  - after changing a non-Oracle connection, switching the editor to Oracle defaults to "by server" (m9).
- Tests not written:
  - the query-check line with anything but "skip" (m10);
  - the file-name route without its `pattern` argument (m11);
  - the folder warning for a malformed `sql` entry (m12);
  - a late file-name answer being ignored (m16).
- Smaller:
  - the `connections_for` docstring says None but returns `{}`;
  - a parent that is a file is called a missing folder;
  - case-folded passwords are not masked;
  - the export path is computed in two places;
  - the two connection routes repeat the same refusal handling (m3);
  - a few loose test asserts and inline imports;
  - cleanups #16 to #20 from PR #16's review.

## Stage 3: stored secrets (PRs #12 and #13)

- Secret files:
  - a non-text TOML/JSON value is reported as "has no key" (disputed in review);
  - a dotted key can collide with a nested one;
  - an unclosed or trailing-text quoted `.env` value.
- Kept copies:
  - concurrent `keep`s can leave the other value;
  - a failed `keep` while the database is locked keeps the new copy.
- `secret_uses` rows are not pruned for removed jobs.
- `doctor` does not warn about a broken fallback file while the kept copy works.
- "used by" is computed in three places.
- The home page's header reads all jobs and their uses on each render.
- Several stuck check lookups in one tick add up, 10 s each.
- `mail set --password-stdin` has the same code-page issue that `secrets keep --stdin` had.
- Settings page:
  - a failed re-read after "Run the checks" is reported under the checks;
  - the editor stays open on a secret just removed by a row button, and its preview still says "will be added";
  - "Change file" plus Save with nothing changed is now refused, where before it re-saved the same file.
- State reads that hang:
  - while a read hangs, a change to the other source of the same secret also shows "did not answer" until it ends;
  - if a read thread cannot be started, that secret's state stays "did not answer" until the dashboard restarts.
- Removing a secret while a form save naming it is still queued can leave the job naming a secret that is not set up. That shows as "not given" at start, a notice, and a `doctor` warning.
- Tests not written:
  - the browser happy paths of keep, forget, unfile and remove;
  - a removed job's pane having no secrets;
  - a notice clearing live;
  - assorted others from PR #12.

## PR #11: the removed job's pane

- The hidden switch of a removed job stays enabled. It cannot be reached, and the server refuses the request anyway.
- Stop's browser test checks that it is enabled, not that it is visible. There is no browser test for a job brought back while its pane is open (a document test covers it).
- `store.removed_at`'s None branches have no direct test. The comment on `day.REMOVED` names only the timeline row.

## Stage 2: the dashboard (PRs #6 to #9)

### Left for later

- `jobs load` replaces the shared things with the file's `[shared]` table. A name or an unused thing set on the settings page is replaced without a word. Only names and unused things can be lost, and `jobs save` writes the names.
- The mail password is stored a moment before the settings, as `mail set` does (also stage 1, PR #3 #12).
- A failed refresh after a successful mail save.
- `jobs list`'s "last" looks at the newest ten runs.
- After "Do it" on an unchanged shared table, the outcome says "The shared things are saved." "Nothing was changed." is judged before the send.
- Each preview answer draws the whole timeline.
- A save from the page drops a move onto a new time whose own run was moved away.
- After a dashboard restart, the drag's box still offers "Just today". It is then refused, and the page reloads.
- On the whole-day view, a drag in the last five minutes before midnight is refused (it gives 00:00 the next day).
- The done-drag test's "asked at once" check is weak.
- A few reads made twice, and small repeated sentence building in `cli.py`.

### Known and left as built

- A run put back in line after an interruption, that then waits its turn, is planned from its first start, and its cut-off try has no mark on the timeline.
- On Windows, two dashboards started in the same instant can both open the port, because Waitress's socket can be shared there. Closing this means binding the socket ourselves.
- The summary's "all done by about" ignores a planned job that has no start time.
- The keep-alive waits up to 30 s on every pass for a dashboard that cannot start, as it does for the scheduler.
- A job that shares something with a first-day job still has its later runs shown as skipped. The first-day rule covers only a later run of the same job.
- A NAME given twice in a job's values keeps the last line. Refusing it would put a rule in the page's script.
- With no shared things at all, the form's line reads "It uses these shared things, one job at a time: and a new one called".
- The pane's typed Move keeps its meaning on the night the clocks go back: `01:15` is the first 1:15.
- A "From now on" whose new time is earlier than now is refused ("that time has already passed"), from the pane too. The job form changes a rule to any time.

## PR #5: doctor and PowerShell 7

- The warning does not carry PowerShell's own error text.
- The stage 1 plan still describes the old signature rule and "two start times".

## Stage 1: the engine (PRs #1 to #4, 2026-12-09), not re-checked

These are the minor findings that each stage 1 pull request's CrossCheck review left for later. Each line gives the finding's number in that review and the place it named then. The code has changed a great deal since, and many of these may no longer apply. PR #4's #11 ("Started late" lists runs still waiting) was fixed in PR #18 and is left out.

The list was kept only in the plan's scratch folder, and branch clean-up cleared it. It was recovered on 2026-12-17 from the record of the session that built stage 1.

### PR #1: base and keep-alive (31)

- #8 `docs/superpowers/plans/2026-12-08-cats-eye-stage-1-engine.md:1902`: The plan commits schedule state before recording or carrying out its effects, so effects can be lost permanently.
- #9 `docs/superpowers/plans/2026-12-08-cats-eye-stage-1-engine.md:1306`: A run is declared interrupted from the runner's stale heartbeat alone. Nothing ends the job's process tree, and the runner keeps no kill-on-close handle. When a runner dies or stalls while the job lives, the job keeps running after cats-eye has released its shared things or started it again.
- #10 `src/cats_eye/setup_cmd.py:20`: Data folder is wrapped in plain double quotes inside the task's -Argument string. A folder ending in a backslash, such as a drive root, breaks the command line.
- #15 `docs/superpowers/plans/2026-12-08-cats-eye-stage-1-engine.md:1907`: The scheduler sends pending mail synchronously in its scheduling loop.
- #18 `docs/superpowers/plans/2026-12-08-cats-eye-stage-1-engine.md:2263`: A failed keeper alert is discarded instead of being retained for retry.
- #19 `src/cats_eye/doctor.py:143`: The data-folder check is a substring test, so a task that points at a different folder whose name starts with this one is reported as using this data folder
- #20 `src/cats_eye/setup_cmd.py:43`: On non-Windows, `setup` drops the chosen data folder (and does not quote the Python path), so the command it tells you to run uses a different folder
- #25 `src/cats_eye/keeper.py:62`: Keeper reports 'running but not responding' when it meets a scheduler that has just started [same root cause also at: docs/superpowers/plans/2026-12-08-cats-eye-stage-1-engine.md:2269]
- #26 `src/cats_eye/doctor.py:293`: doctor writes a new probe to the keyring and then stores its hash, with no ordering protection against the scheduler's self-check. [same root cause also at: src/cats_eye/doctor.py:252, src/cats_eye/doctor.py:235]
- #27 `src/cats_eye/doctor.py:249`: Doctor reports an old scheduler password-store result as confirmation of a newly written probe.
- #28 `src/cats_eye/doctor.py:241`: The Windows keep-alive check decodes schtasks /XML output using the OEM codepage, but the XML declares its own encoding. [same root cause also at: docs/superpowers/plans/2026-12-08-cats-eye-stage-1-engine.md:786]
- #30 `src/cats_eye/proc.py:110`: The Windows command can start descendants before it is assigned to its job object.
- #32 `src/cats_eye/logs.py:21`: setup() compares the new handler's file with `handler.baseFilename` using Path(...) == target, and the logger name is global per part, not per home. [same root cause also at: src/cats_eye/logs.py:24]
- #33 `src/cats_eye/keeper.py:87`: Start-wait loop never checks whether the spawned scheduler already exited, so a crash at startup costs a full 30 s wait.
- #35 `tests/test_doctor.py:90`: Many tests call doctor.checks without platform= or run=, so on Windows they run the real powershell.exe and schtasks (default_run) and behave differently from macOS
- #37 `.github/workflows/tests.yml:31`: The checks job installs `ruff` and `pyright` unpinned, and the dev extra lists only pytest. A new ruff or pyright release can turn CI red on a commit that changed no Python, and local and CI versions drift apart.
- #40 `src/cats_eye/proc.py:218`: `kill_tree` on POSIX signals the process group by the shell's pid even after the shell was reaped, so a recycled pid could be hit. [same root cause also at: src/cats_eye/proc.py:226]
- #41 `src/cats_eye/secrets.py:68`: forget() swallows every PasswordDeleteError, not just 'no such password'
- #42 `src/cats_eye/store.py:32`: beat() treats an equal pid as the same process, so a reused pid keeps the old started_at
- #43 `src/cats_eye/proc.py:309`: Lock.acquire leaks the open file when _lock raises anything other than the expected 'held' error
- #44 `src/cats_eye/proc.py:249`: spawn_detached drops the Popen object without ever waiting on it
- #45 `src/cats_eye/setup_cmd.py:11`: `_q` only doubles the ASCII apostrophe, but PowerShell also treats curly single quotes as quote characters.
- #46 `src/cats_eye/doctor.py:176`: The data-folder check overwrites and deletes an existing file named .write-check.
- #47 `tests/test_secrets.py:36`: The broken-store test never exercises the keyring.get_keyring() failure path in secrets._store, so that branch has no coverage.
- #48 `tests/helpers.py:22`: script() builds a shell string with only double quotes, so $, backtick or embedded quote characters in a path or argument are not escaped
- #49 `src/cats_eye/durations.py:19`: `text(0)` returns '0d', which `parse` rejects, so the documented round trip fails for zero. [same root cause also at: src/cats_eye/durations.py:22, tests/test_durations.py:22]
- #50 `src/cats_eye/paths.py:13`: The Linux and other-platform branch ignores XDG_DATA_HOME.
- #51 `src/cats_eye/doctor.py:156`: The Python minimum-version check can never fail
- #55 `src/cats_eye/secrets.py:25`: get/put/forget call _store() only for its side effect, then call the keyring module functions again, which look up the backend a second time
- #56 `tests/test_cli.py:22`: The version string "cats-eye 0.1.0" is hardcoded in two tests
- #57 `tests/test_proc.py:187`: Fixed time.sleep(1) stands in for waiting until the command has ended

### PR #2: the rules (9)

- #6 `src/cats_eye/rules.py:182`: The heartbeat check `now - _last_beat(run) < _HEARTBEAT_LIMIT` is also true when the last beat is in the future. A clock set back never reads as stale.
- #7 `src/cats_eye/rules.py:82`: A valid long dependency chain can exhaust the fixed-point limit and crash the tick.
- #8 `src/cats_eye/rules.py:1490`: _move accepts a move to the exact moment the job was turned on, but `_counts` needs the time to be later than on_since, so the moved run is never made [same root cause also at: src/cats_eye/rules.py:672]
- #9 `src/cats_eye/rules.py:229`: A failure alert's not_run_after count includes the followers of a job that was still busy, but those followers are never skipped
- #10 `src/cats_eye/jobsfile.py:470`: job_to_dict omits if_fails.wait when tries > 0 and retry_wait_s == 0, which from_dict rejects
- #14 `src/cats_eye/rules.py:593`: A passing check result is accepted after the check deadline.
- #15 `src/cats_eye/rules.py:484`: Turn ties are broken by a case-sensitive sort of job names, so 'Refresh' goes before 'build'
- #16 `src/cats_eye/times.py:47`: slots() rebuilds every wall time for every padded day with a costly local_to_utc on each call
- #17 `src/cats_eye/rules.py:954`: HH:MM parsing re-implemented: _HHMM regex and _clock_time duplicate jobsfile's _TIME regex and clock_time

### PR #3: running jobs (40)

- #2 `src/cats_eye/runner.py:55`: A runner can execute a reloaded job specification while holding the shared resources from the previous specification.
- #8 `src/cats_eye/scheduler.py:143`: A check that passes before its deadline can be discarded because the scheduler applies the deadline before polling completed checks.
- #10 `src/cats_eye/today.py:109`: `today` adds every plan item without keeping to the local day. When the scheduler has been down since an earlier day, the catch-up 'missed' runs from those days are listed as today's rows, showing only a time of day.
- #11 `src/cats_eye/mail.py:112`: Partially refused SMTP deliveries are treated as fully successful.
- #12 `src/cats_eye/cli.py:105`: `mail set` writes the password to the password store before the settings are saved, so a later database failure leaves the new password with the old settings. [same root cause also at: src/cats_eye/cli.py:95]
- #13 `src/cats_eye/alerts.py:156`: A DB failure while marking an alert sent is not caught, so send_pending can raise after the mail was already sent
- #14 `src/cats_eye/today.py:105`: forecast.plan can raise RuntimeError (the _MAX_STEPS guard) or a rules error, and today.rows does not catch it, so `today` crashes with a traceback and shows no plan.
- #15 `src/cats_eye/runner.py:217`: _finish counts only its own 3 s sleeps toward GIVE_UP_AFTER_S, not sqlite's 30 s busy wait inside each attempt, so a database that is really locked is retried for about 55 minutes rather than 5
- #16 `src/cats_eye/runner.py:213`: The `_finish` retry loop catches every sqlite3.OperationalError, not just 'database is locked', and uses a `now` taken once before the loop.
- #19 `src/cats_eye/today.py:93`: Ended runs are picked by due_at within the local day, so a run due late yesterday that ended today appears nowhere on today's timeline
- #20 `src/cats_eye/today.py:96`: `rows` reads the ended runs and the active state in separate statements with no read transaction. A run that ends between the two reads appears in neither list. [same root cause also at: src/cats_eye/today.py:93]
- #21 `src/cats_eye/alerts.py:163`: `alerts.waiting` returns the error of the newest alert by id, not the newest error. The `today` header can name a stale failure reason.
- #22 `src/cats_eye/runner.py:161`: On a stop request or timeout, Outcome(child.poll(), ...) may record exit_code None or a signal code. The stop-request and time-limit checks also run only when the child has not just exited.
- #23 `src/cats_eye/scheduler.py:254`: _fail_unstarted does not record the failure in a way the rules see if the process dies after spawn failure
- #24 `src/cats_eye/mail.py:85`: A UnicodeError at login is always blamed on the password, but the user name is encoded in the same step
- #25 `src/cats_eye/store.py:286`: `success_lengths` does not clamp negative durations caused by a backward clock jump during a try.
- #26 `src/cats_eye/today.py:237`: `runs` prints a negative length when a run's end was recorded before its start (the clock was set back). `_ended_row` clamps this case to zero; `_run_line` does not. [same root cause also at: src/cats_eye/today.py:243, src/cats_eye/today.py:99]
- #27 `src/cats_eye/forecast.py:274`: A job with a time limit but no usual length is planned to run forever, though the runner stops it at the limit.
- #28 `src/cats_eye/runner.py:65`: The environment is built as {**os.environ, **job.env}, a plain dict merge. On Windows os.environ keys are upper-cased and the job's env keys keep their own case, so one variable can end up in the dict twice.
- #31 `tests/test_runner.py:152`: Test relies on a fixed 0.8 s real sleep outracing a 0.3 s command that must also start Python [same root cause also at: tests/test_runner.py:176]
- #33 `tests/test_runner.py:209`: `test_a_run_already_called_interrupted_keeps_that_but_the_try_is_recorded` races `interrupt_after=0.3` against runner startup and initial heartbeat.
- #34 `tests/test_cli_jobs.py:1049`: wait_until accepts only the states 'failed' and 'succeeded' as the end of the run, so any other end state makes the test time out.
- #35 `tests/test_scheduler.py:240`: Wall-clock assertion `longest < 1` on real ticks while a check hangs is timing-sensitive
- #36 `tests/test_scheduler.py:211`: test_a_check_that_passed_since_the_last_tick uses real 1.2 s sleeps and depends on the check's exit timing
- #37 `src/cats_eye/today.py:116`: Rows that share the same moment are not sorted by job name. Timed rows get an empty tie-break key, so their order depends on the order of insertion (ended runs first, then the plan). The docstring promises order by moment, with job name only for rows that have no time.
- #38 `src/cats_eye/today.py:142`: The `rows` docstring says a row's moment is its start, or its due time when it has no start. A planned run that never starts in the plan has a known due time, yet it is shown with no time and sorted last.
- #39 `tests/test_runner.py:205`: test_it_keeps_checking_in_while_the_job_runs compares beat_at with the module-import time NOW, so one heartbeat at start passes it; it does not check that the runner keeps checking in
- #40 `tests/test_store_state.py:247`: test_jobs_come_in_order_of_name_without_the_removed_ones sets up no removed job, so it checks nothing about leaving removed jobs out
- #41 `src/cats_eye/cli.py:297`: _skip and _move work out what the request did by diffing the changes table before and after, instead of the answer carrying it [same root cause also at: src/cats_eye/cli.py:300]
- #42 `src/cats_eye/cli.py:140`: _mail_test loads the mail settings twice and keeps `settings` only to print recipients
- #43 `src/cats_eye/store.py:3`: The module docstring says to call each writing function outside a transaction. This PR's own code calls them inside one and relies on the new joined transactions.
- #44 `src/cats_eye/alerts.py:133`: send_pending calls mail.send_now once per alert, so each alert re-reads the settings and the keyring password and opens a new SMTP connection with STARTTLS and login
- #45 `src/cats_eye/today.py:50`: today.header loads the full state just to count runs, and rows() loads it again in the same `today` command [same root cause also at: src/cats_eye/today.py:89]
- #46 `src/cats_eye/cli.py:75`: New code repeats `paths.home(str(args.home) if args.home else None)` and opens/closes db by hand even though `_home` and `_database` helpers are added in the same diff [same root cause also at: src/cats_eye/cli.py:34, src/cats_eye/cli.py:98]
- #47 `src/cats_eye/store.py:467`: save_state writes the scheduled_through setting with a hand-written upsert that duplicates store.set_setting
- #48 `src/cats_eye/runner.py:94`: The `if outcome is None: ... _finish(None) else: _finish(outcome)` branch repeats an identical call; _watch also repeats the beat logic before and inside its loop
- #49 `tests/cli_helpers.py:326`: a_scheduler sends the child's stdout and stderr to DEVNULL. If the scheduler crashes at startup, the only symptom is a 20-second wait_until timeout with no cause shown. terminate() on Windows also hard-kills the scheduler, so the runner it started is not stopped.
- #50 `tests/helpers.py:178`: state_of repeats latest()'s connect/recent_runs/close block
- #51 `tests/test_runner.py:89`: Opening a connection, get_run and closing is repeated inline; the `stored` helper is defined later and not used here
- #52 `tests/test_scheduler.py:336`: The keyring-null env dict is built twice; test_two_schedulers_at_once repeats scheduler_process's env

### PR #4: watching itself (13)

- #1 `src/cats_eye/scheduler.py:316`: A start whose first tick cannot decide saves its own heartbeat before the downtime is told, so a restart or crash before the rules recover loses the earlier outage for good [same root cause also at: src/cats_eye/scheduler.py:471]
- #3 `src/cats_eye/scheduler.py:355`: `_lived_through_gap` leaves `self._back_at` stale when a gap occurs while an earlier downtime has not yet been reported.
- #4 `src/cats_eye/cli.py:412`: Restart treats a keeper heartbeat arbitrarily far in the future as recent. [same root cause also at: src/cats_eye/scheduler.py:594]
- #7 `src/cats_eye/scheduler.py:356`: A tick that runs longer than AWAKE_GAP (10 s) is treated as a lived-through downtime gap. [same root cause also at: src/cats_eye/scheduler.py:108, src/cats_eye/scheduler.py:908]
- #12 `src/cats_eye/scheduler.py:893`: Scheduler.__init__ cancels every pending shutdown request, including one made for the scheduler that is just starting. [same root cause also at: src/cats_eye/scheduler.py:256]
- #14 `src/cats_eye/keeper.py:86`: The keeper judges the scheduler 'not responding' from a heartbeat that the scheduler's slow mail step can leave stale, and then emails it.
- #15 `src/cats_eye/runner.py:195`: Time limit moved from wall clock to time.monotonic, which on macOS/Linux stops while the PC sleeps
- #16 `src/cats_eye/keeper.py:574`: The keeper emails only once per episode, so a problem that changes kind is never emailed and the first email may be the only one. [same root cause also at: src/cats_eye/keeper.py:144]
- #17 `src/cats_eye/proc.py:120`: A Windows command can spawn descendants before it is assigned to its job object.
- #21 `src/cats_eye/cli.py:226`: _keep_alive_works re-implements a freshness test of the keeper heartbeat with its own KEEPER_SEEN_WITHIN, separate from doctor's KEEPER_SILENT_S and scheduler's KEEPALIVE_QUIET_S
- #22 `src/cats_eye/keeper.py:584`: keeper._note re-implements alerts._reason's safe-error test (isinstance NotSetUp|SendFailed|Unavailable) instead of sharing it
- #23 `src/cats_eye/store.py:103`: clean_up re-selects and re-checks the output folder of every run older than 30 days on every daily pass
- #24 `src/cats_eye/store.py:140`: _remove_output resolves the output root again for every run and repeats the same containment check twice
