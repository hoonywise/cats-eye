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
- **Fix tasks (4a to 4aa)** fix stage 1 review findings the owner chose to fix ("fix all if they are valid", 2026-12-17). Each finding's full sort line, with the evidence as `file:line` and the situation in plain words, is in `.superpowers/sdd/2026-12-17-cats-eye-stage-5-release/stage-5-recheck-sort.md` (search for its id, such as `PR#1 #18`); the original wording is in `docs/deferred.md`'s stage 1 section. Shape: write the failing tests first, with made-up jobs; run them and see them fail for the reason the finding gives; make the smallest fix; run them and see them pass; the four checks; commit `fix: <the finding in plain words> (stage 1 PR#<n> #<k>)`. **A finding no honest test can reproduce is not valid:** stop and report it as NOT_VALID with the test you tried and why it passes, instead of changing code. Each fix task also removes its findings from `docs/deferred.md`'s stage 1 section in the same commit.

## Review Focus

- A data folder with spaces, or a drive root such as `D:\`, in the `Run` value: the sign-in command must still parse (test in Task 7).
- The database cannot be opened (locked, newer, missing): the icon turns grey with the reason, keeps running and recovers on the next tick (tests in Tasks 7 and 9).
- The dashboard runs on a port other than the saved one, or is down: double-click opens the port it actually opened, else the saved one (test in Task 7).
- A long job name makes the hover line longer than Windows allows: it is cut, never an error (test in Task 7).
- The README or guide drifts from the real commands: every documented `python -m cats_eye …` line must parse (test in Task 17).

---

## Part A: pull request 1, the re-check (branch `stage-5-recheck`, which already holds the spec)

### Task 1: Sort the 93 stage 1 findings

**Files:** Create `.superpowers/sdd/2026-12-17-cats-eye-stage-5-release/stage-5-recheck-sort.md` (scratch, gitignored), the path the fix tasks read (Global Constraints).

- [ ] **Step 1:** Split the stage 1 section of `docs/deferred.md` by its four headings (PR #1: 31, PR #2: 9, PR #3: 40, PR #4: 13) and give each to its own reader, in parallel. Each reader reads the code each finding names as it is today; a finding that names a plan line is traced to the code that plan step became.
- [ ] **Step 2:** Each reader returns, per finding, one line: `PR#<n> #<k> | <pile> | <file:line evidence> | <what goes wrong, in plain words> | <anti-goal broken, or none>`. Piles: `fixed`, `gone`, `real-user`, `real-inside`. Plain words are needed only for `real-user`.
- [ ] **Step 3:** Merge the four results into the scratch file. Check: 93 lines, every line has a pile and evidence.

### Task 2: Confirm every "fixed" and "gone"

- [ ] **Step 1:** Fresh readers get each `fixed` or `gone` finding with only its text and the evidence location, not the first reader's reasoning, and answer `agree` or `disagree` with their own evidence.
- [ ] **Step 2:** A disagreement moves the finding to `real-user` or `real-inside` until Claude reads the code and settles it. Record the settled pile in the scratch file.

### Task 3: The owner's look

- [ ] **Step 1:** Show the owner the `real-user` pile as a list: what goes wrong in plain words, which anti-goal it breaks (if any), and the proposed handling: fix now (anti-goal, or a small fix) or stays listed.
- [ ] **Step 2:** Wait for the owner's go-ahead. Then add one fix task per finding, or per group touching one function, as Task 4a, 4b, … to this plan, each in the test-first shape below.

### Task 4a: The keep-alive's alert is tried again until it is sent

**Findings:** PR#1 #18, PR#4 #16. **Files:** `src/cats_eye/keeper.py`; test `tests/test_keeper.py`.

- [ ] **Step 1: Failing tests.** `test_a_keeper_alert_that_could_not_be_sent_is_tried_on_the_next_pass`: pass 1 finds the scheduler unable to start and the mail send raises; no alert is recorded as sent. Pass 2 finds the same problem with mail working: exactly one email goes out. Pass 3 sends nothing more. `test_a_different_keeper_problem_is_emailed_again`: "did not start" is emailed, then a later pass finds "running but not responding", which is emailed too.
- [ ] **Step 2:** Run. Expected: FAIL (today `keeper.alerted` is set even when the send failed).
- [ ] **Step 3: Fix.** `keeper.alerted` is set only after a send succeeded, and holds which problem it was for; a pass that finds a different problem emails again. A healthy pass still clears it.
- [ ] **Step 4:** Run, PASS; four checks; commit; `docs/deferred.md` loses both findings.

### Task 4b: Heartbeats dated in the future, and two keep-alive limits

**Findings:** PR#4 #4, PR#2 #6, PR#4 #21. **Files:** `src/cats_eye/cli.py` (`_keep_alive_works`), `src/cats_eye/scheduler.py` (keep-alive quiet check), `src/cats_eye/doctor.py` (`_keeper`), `src/cats_eye/rules.py` (`_interrupted`), `src/cats_eye/runner.py` (its beat); tests in `tests/test_cli.py`, `tests/test_scheduler.py`, `tests/test_doctor.py`, `tests/test_rules_waiting.py` (or the rules test file that holds `_interrupted`'s tests), `tests/test_runner.py`.

- [ ] **Step 1: Failing tests.**
  - `test_a_keepalive_beat_dated_ahead_counts_as_silent`: a keeper beat 3 h ahead of now. `restart` is refused as for a silent keep-alive; the scheduler records the keep-alive problem after the quiet limit; doctor fails the keep-alive line and says the beat is in the future.
  - `test_a_run_beat_dated_ahead_is_interrupted`: a running run whose last beat is 30 min ahead of now becomes interrupted once the heartbeat limit has passed, as one with an old beat does.
  - `test_a_runner_beats_after_the_clock_is_set_back`: a live runner whose clock now reads earlier than its last beat still writes a beat, so it is not taken for dead.
  - `test_restart_and_doctor_agree_on_a_quiet_keep_alive` (revised by ruling R6b): a keeper beat 5 min old: `restart` is allowed and doctor's line is ok. 12 min old: `restart` is refused, and doctor's line is a warning that says `restart` will be refused until the keep-alive checks in again. 25 min old: `restart` is refused and doctor fails.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Fix.** Every keep-alive and run heartbeat test is two-sided, as `scheduler.heartbeat_is_fresh` already is (`abs`). The runner writes its beat whatever its last beat's time. Two limits, each defined once in `scheduler.py` and used everywhere it applies: keep-alive silence that is alerted and fails doctor, 20 minutes (the main design, section 7); and the silence after which `restart` is refused (two missed keep-alive passes) and doctor warns, 10 minutes.
- [ ] **Step 4:** Run, PASS; four checks; commit.

### Task 4c: A move to the moment a job was turned on is not lost

**Findings:** PR#2 #8. **Files:** `src/cats_eye/rules.py` (`_move`, `_counts`); test `tests/test_rules_drag.py` (or the file holding `_move`'s tests).

- [ ] **Step 1: Failing test** `test_a_move_to_the_moment_the_job_was_turned_on_makes_its_run`: the job "report" (daily 10:00) is turned on and its 10:00 run moved to 09:00 in one tick that reads 09:00:00. The 09:00 run is made, or the move is refused with a reason; never "done" with no run.
- [ ] **Step 2:** Run. Expected: FAIL (the move is "done" and no run is made).
- [ ] **Step 3: Fix.** `_move` accepts only a time `_counts` would count, and refuses any other with a reason the dashboard shows. Ruling for the builder: refuse, with "that is before the job was turned on".
- [ ] **Step 4:** Run, PASS; four checks; commit.

### Task 4d: The failure email counts only the jobs that were skipped

**Findings:** PR#2 #9. **Files:** `src/cats_eye/rules.py` (`_after_ended`, `not_run_after`); test `tests/test_rules_after.py`.

- [ ] **Step 1: Failing test** `test_the_failure_email_counts_only_skipped_followers`: "load" starts after "extract", "report" after "load"; "load" is still running when "extract" fails. The alert says 1 job after it did not run, and only "load" has a skipped run.
- [ ] **Step 2:** Run. Expected: FAIL (it says 2).
- [ ] **Step 3: Fix.** The count is taken from the runs actually skipped.
- [ ] **Step 4:** Run, PASS; four checks; commit.

### Task 4e: Turns at the same moment go alphabetically, ignoring case

**Findings:** PR#2 #15. **Files:** `src/cats_eye/rules.py:547`, `src/cats_eye/forecast.py:316`, `src/cats_eye/alerts.py:114`; tests `tests/test_rules_waiting.py`, `tests/test_forecast.py`.

- [ ] **Step 1: Failing tests.** `test_turns_at_the_same_moment_go_alphabetically_ignoring_case`: "Refresh dashboards" and "build extract", both at 06:00 and sharing "warehouse": "build extract" gets the turn first. `test_the_plan_orders_ties_the_same_way`: the forecast shows the same order.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Fix.** Ties sort by the name's `casefold()`, then the key, in all three places.
- [ ] **Step 4:** Run, PASS; four checks; commit.

### Task 4f: A long chain of jobs settles

**Findings:** PR#2 #7. **Files:** `src/cats_eye/rules.py` (`_MAX_PASSES`, the pass loop); test `tests/test_rules_after.py`.

- [ ] **Step 1: Failing test** `test_a_chain_of_150_jobs_settles_when_its_first_fails`: 150 jobs, each starting after the one before; the first fails. `rules.tick` settles, and the 149 jobs after it each have a skipped run.
- [ ] **Step 2:** Run. Expected: FAIL with `DidNotSettle`.
- [ ] **Step 3: Fix.** The pass limit grows with the number of jobs, or a skip travels down a chain within one pass; the builder picks, and `DidNotSettle` stays for a real loop.
- [ ] **Step 4:** Run, PASS; four checks; commit.

### Task 4g: A check is judged by when it finished, not when it was read

**Findings:** PR#3 #8, PR#2 #14. **Files:** `src/cats_eye/scheduler.py` (`_settle_check`, the order of a tick), `src/cats_eye/rules.py` (`check_result`, the deadline at :497); tests `tests/test_scheduler.py`, `tests/test_rules_waiting.py`.

- [ ] **Step 1: Failing tests.**
  - `test_a_check_that_passed_before_its_deadline_runs_the_job`: `then = "skip"`, and the check exits 0 a moment before the deadline but is read on the tick after it. The run starts, and no "skipped" alert is sent.
  - `test_a_check_that_passed_after_its_deadline_does_not_run_a_skip_job`: `then = "skip"`, and the check exits 0 30 s after the deadline. The run is skipped.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Fix.** A finished check's result carries the moment it ended. The tick settles finished checks before it applies deadlines, and `check_result` compares that moment with `check_deadline`.
- [ ] **Step 4:** Run, PASS; four checks; commit.

### Task 4h: The plan ends a new job at its time limit

**Findings:** PR#3 #27. **Files:** `src/cats_eye/forecast.py` (`_try_length`); test `tests/test_forecast.py`.

- [ ] **Step 1: Failing test** `test_a_job_with_no_usual_length_is_planned_to_end_by_its_time_limit`: new job A, with no usual length and a 1 h limit, starts at 8:00; B shares "warehouse" and repeats every 30 min. The plan has A ending by 9:00, and B's 9:00 and later runs planned, not "skipped: its earlier run had not finished".
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Fix.** With no usual length and no estimate, a try's planned length is its time limit when it has one. The timeline still says "no estimate yet" for its length.
- [ ] **Step 4:** Run, PASS; four checks; commit.

### Task 4i: A job that repeats every minute does not slow the page

**Findings:** PR#2 #16. **Files:** `src/cats_eye/times.py` (`slots`, lines 46-64); test `tests/test_times.py`.

- [ ] **Step 1: Failing test** `test_slots_convert_a_day_with_few_zone_lookups`: count calls to `local_to_utc` (monkeypatch a counting wrapper) while finding a one-minute job's slots for one ordinary day. At most 10 calls, against today's thousands. The existing daylight-saving tests in `tests/test_times.py` must pass unchanged.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Fix.** Convert wall times to UTC by the day's offset, consulting the zone only around a change of offset; the results are identical.
- [ ] **Step 4:** Run, PASS. Then time `forecast.plan` from midnight for a one-minute job on the Mac: expected under 1 s (it was 22 s); note the figure in the commit message. Four checks; commit.

### Task 4j: A run from another day says its day

**Findings:** PR#3 #10. **Files:** `src/cats_eye/today.py` (:212-216, :322-325); tests `tests/test_today.py`, `tests/test_dashboard_day.py`.

- [ ] **Step 1: Failing test** `test_a_run_missed_yesterday_says_yesterday`: the scheduler was down since 22:00 yesterday; today's plan marks yesterday's 23:00 "Nightly export" missed. Its row says "yesterday, 11:00 PM" (or the date when older), never "11:00 PM" alone.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Fix.** A row whose time falls on another local day shows that day, wherever rows are shown.
- [ ] **Step 4:** Run, PASS; four checks; commit.

### Task 4k: Today's eye sees a failure that ended today

**Findings:** PR#3 #19. **Files:** `src/cats_eye/dashboard/day.py` (`_eye`), `src/cats_eye/today.py` (the header's notices); tests `tests/test_dashboard_day.py`, `tests/test_today.py`.

- [ ] **Step 1: Failing test** `test_a_run_due_yesterday_that_failed_today_turns_todays_eye_red`: "Nightly build" is due 23:30 yesterday and fails at 00:40 today. At 08:00, today's eye is `bad`, and a notice names it: "Nightly build (due yesterday) failed at 12:40 AM". Yesterday's page still shows the run.
- [ ] **Step 2:** Run. Expected: FAIL (the eye is `good`).
- [ ] **Step 3: Fix.** Ruling: runs stay on the day they are due (stage 2's rule), but the eye and the notices for today also weigh runs that ended today, due on an earlier day. The tray's `glance` (Task 6) then agrees by construction.
- [ ] **Step 4:** Run, PASS; four checks; commit.

### Task 4l: A length is never negative

**Findings:** PR#3 #25, PR#3 #26. **Files:** `src/cats_eye/store.py:489-492`, `src/cats_eye/today.py:471-473`; tests `tests/test_forecast.py`, `tests/test_today.py`.

- [ ] **Step 1: Failing tests.** `test_a_try_that_ended_before_it_began_counts_as_zero`: a try with end 90 s before its start, on a new job with one other successful run. The usual length is never negative, and the list shows no "-". `test_runs_never_prints_a_negative_length`: `runs` prints `0s` for that run.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Fix.** Lengths are clamped at 0 where they are made, so every reader agrees.
- [ ] **Step 4:** Run, PASS; four checks; commit.

### Task 4m: Mail says which recipient was refused, and which sign-in part is wrong

**Findings:** PR#3 #11, PR#3 #24. **Files:** `src/cats_eye/mail.py` (:118-119, :142, :145, `read` :54-69); test `tests/test_mail.py`.

- [ ] **Step 1: Failing tests.** `test_a_refused_recipient_is_an_error_that_names_it`: the fake server accepts the first of two addresses and refuses the second. The send reports a failure naming the refused address, and `mail test` says so. `test_a_non_ascii_sign_in_name_is_not_blamed_on_the_password`: a sign-in name with "é" gives a message naming the sign-in name, not the password.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Fix.** The dict of refused recipients that `send_message` returns is checked, and the alert's failure names them. `mail set` refuses a non-ASCII sign-in name with that sentence, and the sign-in error tells the name from the password.
- [ ] **Step 4:** Run, PASS; four checks; commit.

### Task 4n: Alerts show the latest error, and an alert is never sent twice in a row

**Findings:** PR#3 #21, PR#3 #13. **Files:** `src/cats_eye/alerts.py` (:224-229, :237-240), `src/cats_eye/scheduler.py:279`; test `tests/test_alerts.py`.

- [ ] **Step 1: Failing tests.**
  - `test_the_unsent_notice_shows_the_latest_error`: alert #6 fails at 8:35 with "could not connect", then alert #5 fails at 8:40 with "refused the sign-in". The notice says "refused the sign-in".
  - `test_an_alert_whose_sent_mark_failed_is_not_sent_again`: the send succeeds, marking it sent raises `sqlite3.OperationalError`, and the next two passes run with the database fine. The fake server got the email once, and the alert ends marked sent.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Fix.**
  - Each alert's last error carries when it happened, and the notice picks the newest.
  - An alert sent but not yet marked is remembered by the sending process, so the next pass retries only the mark. A scheduler that dies in between may send it once more, which is acceptable: a duplicate is better than a lost alert.
- [ ] **Step 4:** Run, PASS; four checks; commit.

### Task 4o: `mail set` saves the password last

**Findings:** PR#3 #12 (also listed in `docs/deferred.md`'s stage 2 "Left for later", which loses it too). **Files:** `src/cats_eye/cli.py:147-153`, `src/cats_eye/dashboard/app.py:765-780`; tests `tests/test_cli.py`, `tests/test_dashboard_settings.py`.

- [ ] **Step 1: Failing tests** `test_mail_set_that_fails_to_save_keeps_the_old_password` (command line) and `test_the_mail_form_that_fails_to_save_keeps_the_old_password` (page). Saving the settings raises, and the password store still holds the old password.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Fix.** Save the settings, then the password. If the password save then fails, put the old settings back, or say plainly that the password was not changed.
- [ ] **Step 4:** Run, PASS; four checks; commit.

### Task 4p: Mail is sent outside the tick, and a long tick is not downtime

**Findings:** PR#1 #15, PR#4 #7, PR#4 #14. **Files:** `src/cats_eye/scheduler.py` (:241-247, :277-279, :388-392), `src/cats_eye/alerts.py` (`send_pending`); tests `tests/test_scheduler.py`, `tests/test_watching.py`.

- [ ] **Step 1: Failing tests.**
  - `test_a_slow_mail_server_does_not_delay_a_start`: the fake SMTP takes 40 s for a step, and a job is due 2 s later. The job starts on time, and the heartbeat stays fresh.
  - `test_a_slow_tick_is_not_reported_as_downtime`: one tick takes 70 s (a stand-in for a slow step), and a run due in it starts late. No "cats-eye was not running" alert is sent.
  - `test_the_keeper_does_not_call_a_busy_scheduler_not_responding`: alerts take over 60 s to send. The keeper's pass in that time records no problem.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Fix.**
  - Pending alerts are sent by one mail thread in the scheduler process, with its own database connection. The tick only wakes it.
  - Downtime is measured from the end of the last tick, not its start.
  - The heartbeat is written at the end of each tick as well as at its start.
  - Shutdown waits for the thread at most a few seconds.
- [ ] **Step 4:** Run, PASS; four checks; commit.

### Task 4q: Downtime that has not been told survives a restart

**Findings:** PR#4 #1, PR#4 #3. **Files:** `src/cats_eye/scheduler.py` (:215-219, :259-264, :341-351, :388-390), `src/cats_eye/alerts.py:124`; test `tests/test_watching.py`.

- [ ] **Step 1: Failing tests.**
  - `test_untold_downtime_survives_a_scheduler_restart`: the PC is off 22:00 to 07:00. At 07:00 the rules raise, and the scheduler restarts at 07:20 before they work. When they work, the email says cats-eye was not running from 22:00 to 07:00.
  - `test_a_second_gap_while_rules_fail_is_in_the_email`: rules failing since 07:00, then a gap from 07:30 to 09:00. The email states both periods, and lists 08:00's missed run under the second.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Fix.** The untold downtime, every gap still to tell, is kept in a setting, not only in memory. The heartbeat no longer stands for "alive since" while it is untold. The email lists each gap.
- [ ] **Step 4:** Run, PASS; four checks; commit.

### Task 4r: `restart` while a scheduler is starting is carried out

**Findings:** PR#4 #12. **Files:** `src/cats_eye/scheduler.py:230-236`, `src/cats_eye/ask.py:79-89`; tests `tests/test_scheduler.py`, `tests/test_cli.py`.

- [ ] **Step 1: Failing test** `test_a_restart_sent_while_a_scheduler_starts_is_carried_out`: a shutdown request is made after a new scheduler took its lock and before its first read of requests. The command reports the restart done, and that scheduler stops.
- [ ] **Step 2:** Run. Expected: FAIL ("did not answer").
- [ ] **Step 3: Fix.** A starting scheduler cancels only shutdown requests made before it took its lock; later ones it carries out.
- [ ] **Step 4:** Run, PASS; four checks; commit.

### Task 4s: doctor's password-store line says how old its answer is

**Findings:** PR#1 #27, PR#1 #26. **Files:** `src/cats_eye/doctor.py` (:326-339), `src/cats_eye/scheduler.py` (:833-841); test `tests/test_doctor.py`.

- [ ] **Step 1: Failing tests.**
  - `test_doctor_does_not_pass_off_an_old_probe_result_as_new`: the scheduler checked the old probe an hour ago, and doctor writes a new one. The line says the scheduler has not yet read the new probe and gives the old result's age; it does not say "ok".
  - `test_a_probe_and_its_hash_are_written_together`: the scheduler's check run between doctor's two writes cannot record "cannot read the probe". Write both in one transaction, and test that the check sees both or neither.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Fix.** Probe and hash are written in one transaction. The scheduler's result records which probe it read and when. Doctor compares the two and words the line to match.
- [ ] **Step 4:** Run, PASS; four checks; commit.

### Task 4t: doctor matches the keep-alive task's data folder exactly

**Findings:** PR#1 #19. **Files:** `src/cats_eye/doctor.py:171-175`; test `tests/test_doctor.py`.

- [ ] **Step 1: Failing test** `test_a_task_for_a_folder_that_starts_with_this_one_is_not_this_folder`: the data folder is `C:\cats-eye` and the task's arguments name `C:\cats-eye-test`. The line warns that the task keeps another data folder.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Fix.** Read the `--home` value out of the task's arguments, the way the task's command line is parsed, and compare whole paths, ignoring case.
- [ ] **Step 4:** Run, PASS; four checks; commit.

### Task 4u: The setup text survives a drive root, a curly apostrophe and a Mac

**Findings:** PR#1 #10, PR#1 #45, PR#1 #20. **Files:** `src/cats_eye/setup_cmd.py`; test `tests/test_setup_cmd.py`.

- [ ] **Step 1: Failing tests.**
  - `test_a_drive_root_data_folder_keeps_its_closing_quote`: with home `E:\`, the task's argument string parses, by the Windows command-line rules (`subprocess.list2cmdline` round trip), to `--home`, `E:\`, `keeper`.
  - `test_a_curly_apostrophe_is_escaped_for_powershell`: a folder `C:\Users\Kim\Kim’s jobs` appears in the block with `’` doubled inside each single-quoted string. The same goes for `‘`, `‚` and `‛`, which PowerShell also takes as quotes.
  - `test_the_mac_hint_names_the_data_folder_and_quotes_paths`: on a Mac, the hint is `<python> -m cats_eye --home <folder> scheduler`, each path quoted with `shlex.quote`.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Fix** in `_q` and `text`, and in the Mac branch of `command`.
- [ ] **Step 4:** Run, PASS; four checks; commit.

### Task 4v: `secrets forget` checks the password is really gone

**Findings:** PR#1 #41. **Files:** `src/cats_eye/secrets.py:61-67`; tests `tests/test_secrets.py`, `tests/test_cli_secrets.py`.

- [ ] **Step 1: Failing test** `test_a_delete_that_failed_is_not_reported_as_forgotten`: the fake keyring raises `PasswordDeleteError` but still holds the password. The command reports that it could not be forgotten, and the row is unchanged.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Fix.** After `PasswordDeleteError`, read the entry back. Only a missing entry counts as forgotten.
- [ ] **Step 4:** Run, PASS; four checks; commit.

### Task 4w: A new process with an old process id gets its own start time

**Findings:** PR#1 #42. **Files:** `src/cats_eye/store.py:65-75`; test `tests/test_store_basics.py`.

- [ ] **Step 1: Failing test** `test_a_new_process_with_the_same_pid_gets_a_new_start_time`: a heartbeat row left by process 4242, which started at 06:00, and then a new process 4242 that starts at 09:00 beats. `started_at` reads 09:00.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Fix.** A part passes its own start moment with each beat, and the row keeps `started_at` only when both pid and start moment match.
- [ ] **Step 4:** Run, PASS; four checks; commit.

### Task 4x: A try cats-eye stopped has no exit code of its own

**Findings:** PR#3 #22. **Files:** `src/cats_eye/runner.py:342-346`, `src/cats_eye/alerts.py:59-60`, the run page's try line; tests `tests/test_runner.py`, `tests/test_alerts.py`.

- [ ] **Step 1: Failing tests.**
  - `test_a_timed_out_try_records_no_exit_code`: a command that sleeps past its limit gets an exit code of None, on Mac and Windows.
  - `test_the_timed_out_email_has_no_exit_code_line`: the email says it was stopped at its time limit, with no "Exit code: 1".
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Fix.** A try ended by cats-eye (its time limit, or Stop) records no exit code. The email and the run page say who ended it.
- [ ] **Step 4:** Run, PASS; four checks; commit.

### Task 4y: Time limits count time asleep, on every system

**Findings:** PR#4 #15. **Files:** `src/cats_eye/runner.py` (:4-5, :119, :344); test `tests/test_runner.py`.

- [ ] **Step 1: Failing test** `test_the_runner_measures_its_limit_with_a_clock_that_counts_sleep`. The runner's clock function is `time.monotonic` on Windows, `time.clock_gettime(time.CLOCK_MONOTONIC)` on macOS (Apple's `CLOCK_MONOTONIC` keeps counting while asleep; `time.monotonic` there does not) and `time.clock_gettime(time.CLOCK_BOOTTIME)` on Linux. Assert the choice by platform. Sleep itself cannot be simulated in a test.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Fix.** One `_awake_clock()` chosen by platform, used for the limit. Before relying on it, confirm Apple's behaviour from the `clock_gettime` man page on this Mac (`man clock_gettime`) and quote it in the commit message.
- [ ] **Step 4:** Run, PASS; four checks; commit.

### Task 4z: The runner runs the job as it was when its run took its turn

**Findings:** PR#3 #2. **Files:** `src/cats_eye/db.py` (a new upgrade step), `src/cats_eye/store.py`, `src/cats_eye/rules.py` (where a run takes its turn, :566), `src/cats_eye/runner.py:61`; tests `tests/test_runner.py`, `tests/test_db.py`, `tests/test_scheduler.py`.

- [ ] **Step 1: Failing test** `test_a_job_changed_as_its_runner_starts_runs_as_it_was_given_its_turn`. The run takes its turn with command A and shares `warehouse`; the job is then saved with command B, sharing `warehouse` and `token`, before the runner reads it. The runner runs A, and the scheduler's holds match what ran. `test_db.py` checks the new upgrade step on a database of the previous version.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Fix.** When a run takes its turn, the job as it is then (command, folder, environment, secrets named, time limit, "not yet" codes) is saved on the run as JSON in a new column, through a new `db` upgrade step. The runner runs that. A run made before the upgrade, with no saved job, falls back to reading the job as today.
- [ ] **Step 4:** Run, PASS; four checks; commit.

### Task 4aa: On Windows, a command dies with its runner and starts inside its job

**Findings:** PR#1 #9, PR#1 #30, PR#4 #17. **Files:** `src/cats_eye/proc.py` (:104-129, :159-161); test `tests/test_proc.py` (Windows-only tests, run on hoonypc over SSH; they need no desktop).

- [ ] **Step 1: Failing tests** (`skipif(sys.platform != "win32")`).
  - `test_a_command_ends_when_its_runner_dies`: a runner-like parent starts a long command through `proc`, then is killed. The command is gone within 5 s.
  - `test_a_program_a_batch_file_starts_at_once_is_inside_the_job`: a `.bat` that starts `tests/scripts/sleep_then_exit.py` on its first line. Stopping the try ends that program too; repeat 20 times in a loop to cover the race.
- [ ] **Step 2:** Run on hoonypc. Expected: FAIL.
- [ ] **Step 3: Fix.**
  - The job object gets `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`. Ruling: this also ends, when a run ends normally, any program its command left running. That is accepted, since a run's processes belong to the run. Write down in the report what happened to such programs before, so the pull request can say what changed.
  - The command is started with `CREATE_SUSPENDED`, assigned to the job, then resumed through `ctypes`, with no helper program: the process's first thread is found with `CreateToolhelp32Snapshot` and resumed with `ResumeThread`.
- [ ] **Step 4:** Run on hoonypc, PASS; four checks on the Mac; commit.

### Task 5: Rewrite the stage 1 section and open pull request 1

**Files:** Modify `docs/deferred.md`.

- [ ] **Step 1:** The stage 1 section keeps only findings that stay open (the `real-user` ones not fixed), each re-worded against today's code with today's `file:line`. Its heading loses ", not re-checked"; the paragraph saying many may no longer apply is replaced by one saying it was re-checked on the date of the commit. The top paragraph's "The stage 1 list at the end was not checked against today's code." is removed.
- [ ] **Step 2:** Commit `docs: the stage 1 findings, re-checked against today's code`.
- [ ] **Step 3:** Push, open pull request 1. Its description lists every finding taken out, grouped by pile, each with its evidence.
- [ ] **Step 4:** `/crosscheck:review <PR#>`, triage with superpowers:receiving-code-review, fix the valid Critical and Important, push. The owner merges.
- [ ] **Step 5:** Branch clean-up, then `git switch main && git pull --ff-only`.

## Part B: pull request 2, the tray and tab icons (branch `hoonywise/tray-implementation` from main)

Settled on 2026-12-23, before the first task; the tasks below already say it:

- The tray opens the database **read-only**. `db.connect` makes a missing database and upgrades an older one, which would break "the tray icon never writes to cats-eye's data".
- It reads **on a thread of its own**, and waits 5 seconds or ten times as long as the last read took, whichever is longer. One read takes about 10 ms with a dozen ordinary jobs, but about 7 s with a job that repeats every minute (measured); read every 5 s, that would keep a processor core busy all day, and freeze the icon's menu.
- When `python.exe` gave it a console of its own, it **starts itself again with no window** and lets that console close, in place of hiding it: Windows Terminal, the usual terminal on Windows 11, only minimizes a console asked to hide (seen on Windows 11 while building Task 9). Started by hand from a terminal, the console is that terminal's, and stays.
- What a started icon prints goes to `logs/tray.out`, as the other parts' output does; its log is `logs/tray.log`.
- `close` says True once the icon's **lock is free**, not once its window is gone; else a restart could start an icon that finds the old one's lock and ends.
- The review at the pull request is `/peer-review`; CrossCheck is on hold.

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

**Files:** Create `src/cats_eye/tray.py`. Modify `src/cats_eye/db.py`. Test: `tests/test_tray.py`, `tests/test_db.py` (every platform).

**Interfaces:**
- Consumes: `day.glance`; `dashboard.serving_port`, `dashboard.port_of`, `dashboard.address`, `dashboard.DEFAULT_PORT`; `store.heartbeat(conn, "dashboard")` with `scheduler.heartbeat_is_fresh`; `db.NewerDatabase`.
- Produces in `db.py`:
  - `connect_to_read(home: Path) -> sqlite3.Connection`: the database opened read-only (`paths.db_file(home).as_uri() + "?mode=ro"` with `uri=True`), with the same `row_factory`, `timeout` and `isolation_level` as `connect`. It never makes the folder or the database and never upgrades one. It raises `NoDatabase` when there is no file, `OlderDatabase` when the version is below `SCHEMA_VERSION`, `NewerDatabase` (the sentence `connect` gives) when above.
  - `class NoDatabase(Exception)`, with the text `there is no database in the data folder`, and `class OlderDatabase(Exception)`, with the text `the database is from an older cats-eye; the scheduler updates it when it starts`.
- Produces in `tray.py`:
  - `TIP_LIMIT = 127`
  - `NOT_SERVING = "The dashboard is not running; the keep-alive starts it within 5 minutes."`
  - `@dataclass(frozen=True) class Shown: look: str; tip: str; address: str` (look is `good`, `busy`, `bad` or `none`)
  - `tip(words: str, summary: str, *, dashboard_running: bool) -> str`
  - `read(home: Path, now: datetime, tz: tzinfo) -> Shown` (never raises; opens with `db.connect_to_read` and closes it again)
  - `READ_EVERY_S = 5.0`, `READ_SHARE = 10` and `wait_after(took_s: float) -> float`, which is `max(READ_EVERY_S, READ_SHARE * took_s)`
  - `console_is_its_own(attached: Collection[int], pid: int, parent: int, *, in_venv: bool) -> bool`: whether only the icon uses its console, so it may let it close. `attached` is every process attached to the console. True when each is `pid`, or, in a virtual environment, `parent` (there `python.exe` is a small launcher that starts the real Python and stays attached). False when `attached` is empty.
  - `run_value(python: PurePath, home: PurePath) -> str`
  - `windowless_python(executable: PurePath) -> PurePath` (the `pythonw.exe` beside it)
  - `lock_name(home: PurePath) -> str` and `window_title(home: PurePath) -> str`
  - `class RunKey(Protocol)`: `get() -> str | None`, `set(value: str) -> None`, `delete() -> bool`, `policy_off() -> bool | None`
  - `PLATFORM = sys.platform` and `class WindowsParts`, a frozen dataclass of `key: RunKey`, `showing: Callable[[], bool]`, `close: Callable[[], bool]`, `start: Callable[[Sequence[str]], None]`, `signed: Callable[[PurePath], str | None]` (the Authenticode status word, None when it could not be read). The function that makes one, `windows_parts(home: Path) -> WindowsParts`, is written in Task 10, once `tray_win` exists. Tests replace both.

- [ ] **Step 1: Write the failing tests:**
  - `test_the_tip_is_the_eye_words_then_the_summary`: `tip("running or waiting", "1 running, all done by about 10:04", dashboard_running=True) == "cats-eye: running or waiting. 1 running, all done by about 10:04"`.
  - `test_the_tip_says_when_the_dashboard_is_not_running`: with `dashboard_running=False` it ends with `NOT_SERVING` and is at most 127 characters.
  - `test_a_long_tip_is_cut_to_127_characters`: a 200-character summary gives exactly 127 characters ending in `…`; with the dashboard down, `NOT_SERVING` stays whole at the end and the summary is what is cut.
  - `test_read_opens_the_port_the_dashboard_opened`: settings `dashboard.port` 2287 and `dashboard.serving_port` 2290 give `address == "http://127.0.0.1:2290"`.
  - `test_read_falls_back_to_the_saved_port`: no serving port, saved 2291 gives `http://127.0.0.1:2291`; neither gives 2287.
  - `test_read_says_the_header_look_and_words`: a failed run today gives `look == "bad"` and a tip starting `"cats-eye: needs attention. "`.
  - `test_read_is_grey_with_the_reason_when_the_database_cannot_open`: a database whose `user_version` is above `db.SCHEMA_VERSION` gives `look == "none"` and a tip starting `"cats-eye: cannot read its data: this database was made by a newer cats-eye"`; once the version is put back, the next `read` gives a coloured look.
  - `test_the_run_value_quotes_a_folder_with_spaces_and_a_drive_root`: `run_value(PureWindowsPath(r"C:\Program Files\Py\pythonw.exe"), PureWindowsPath(r"D:\cats eye")) == r'"C:\Program Files\Py\pythonw.exe" -m cats_eye --home "D:\cats eye" tray'`, and with home `PureWindowsPath("D:/")` the value ends `--home D:\ tray`.
  - `test_read_writes_nothing`: reading a folder with no database is grey, with a tip starting `"cats-eye: cannot read its data: there is no database"`, and leaves the folder empty; a folder that does not exist is still not there after; an older database (its `user_version` set one lower) is grey and keeps its version.
  - `test_a_slow_read_waits_longer`: `wait_after(0.01) == 5.0`, `wait_after(7.0) == 70.0`.
  - `test_a_console_shared_with_a_terminal_is_not_its_own`: alone, True; with its virtual environment's launcher, True; the same two outside a virtual environment, False (the parent is a shell); with a launcher and a shell, False; none, False.
  - In `tests/test_db.py`: `connect_to_read` reads what `connect` wrote while a writer is open, refuses a write, works for a data folder whose name holds a space, `#` and `%20`, and raises each of its three errors.
  - `test_the_lock_and_title_follow_the_data_folder_whatever_its_case`: the same folder in two cases gives the same `lock_name`; two folders give two; `lock_name` starts with `Local\cats-eye-tray-`.
- [ ] **Step 2:** Run `.venv/bin/python -m pytest tests/test_tray.py -q`. Expected: FAIL, no module `cats_eye.tray`.
- [ ] **Step 3: Implement `tray.py`.** `run_value` is `subprocess.list2cmdline([...])`, which quotes spaces and doubles a backslash before a closing quote. `lock_name` and `window_title` use the first 16 hex digits of SHA-256 of the lower-cased folder text. `read` catches every `Exception` and turns it into the grey look. The reason is the error's own text for the three `db` errors, `sqlite3.Error` and `OSError`, else the error's type name, because another error's text could hold a secret. When the database cannot be read, the address is `address(DEFAULT_PORT)`.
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

**Files:** Create `src/cats_eye/tray_win.py`. Modify `src/cats_eye/cli.py` (the bare `tray` command, which the tests start). Test: `tests/test_tray_win.py` (Windows only), `tests/test_cli_tray.py`.

**Interfaces:**
- Consumes: `tray.read`, `tray.wait_after`, `tray.console_is_its_own`, `tray.lock_name`, `tray.window_title`, `tray.RunKey`, `tray_art.pixels`, `logs.setup(home, "tray")`.
- Produces:
  - `show(home: Path, clock: Clock, tz: tzinfo, *, windowless: bool) -> int`, which blocks until closed and returns 0. A second call for the same folder in the same session prints `The tray icon is already showing in this session.` and returns 0.
  - `showing(home: Path) -> bool`: the icon's process holds its lock in this session, whether or not the taskbar has taken the icon yet
  - `close(home: Path) -> bool`, which asks a showing icon to close and waits up to 5 s for its lock to be free; False when none is showing or it is still held
  - `taskbar_present() -> bool`
  - `class WindowsRunKey`, implementing `tray.RunKey` on `HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Run`, with value name `"cats-eye"` unless given another. `policy_off` reads `DisableCurrentUserRun` under `Software\Microsoft\Windows\CurrentVersion\Policies\Explorer` in HKCU, then HKLM. It returns True when either is 1, None when neither can be read, else False.
- The window class name is `"cats-eye-tray"`.

- [ ] **Step 1: Write the failing tests** (`pytest.mark.skipif(sys.platform != "win32")`). The window and the lock need no taskbar, so these run over SSH too; only a test of the icon itself skips unless `taskbar_present()`:
  - `test_the_run_key_sets_reads_and_deletes_its_value`: name `cats-eye-test-<uuid4>`, removed in a `finally`.
  - `test_policy_off_answers_without_error`: the answer is True, False or None.
  - `test_an_icon_shows_and_closes`: start `[sys.executable, "-m", "cats_eye", "--home", tmp, "tray"]`; `showing(tmp)` turns True within 10 s; `close(tmp)` is True; the process exits 0 within 10 s.
  - `test_a_second_icon_says_one_is_showing`.
  - `test_a_closed_icon_can_be_started_again_at_once`: `close`, then a start straight after; `showing` turns True again and that process stays up.
  - `test_ctrl_c_closes_the_icon`: the way Ctrl+C reaches it (`CTRL_BREAK_EVENT` to its own process group, if Ctrl+C itself cannot be sent) ends it cleanly.
  - `test_the_taskbar_holds_the_icon` (needs a taskbar): `Shell_NotifyIconGetRect` finds the icon.
  - `test_the_icon_stays_up_when_the_database_cannot_open`: a data folder whose database is newer; the icon still shows, and the tray log names the reason.
- [ ] **Step 2:** Run on hoonypc over SSH in the test clone. Expected: FAIL. The taskbar test is skipped there.
- [ ] **Step 3: Implement `tray_win.py`** with `ctypes`:
  - A named mutex (`lock_name`) for one icon per folder per session.
  - A hidden top-level window of class `cats-eye-tray`, titled `window_title(home)`. It is not a message-only window, so it receives `TaskbarCreated`.
  - `Shell_NotifyIconW` with the classic callback.
  - A thread of its own that calls `tray.read`, hands the result to the window with `PostMessageW`, and waits `tray.wait_after(<how long the read took>)`. Only the window's thread touches the icon. The icon is added with the first result. The wait ends at once when the icon closes.
  - Each look's icon is made once per size from `tray_art.pixels`, at the taskbar's small icon size, with `CreateIconIndirect`. The process says it is aware of the screen's scaling before it makes a window, so Windows does not blur the icon; when the size changes (a remote desktop session can change it) the icon is drawn again.
  - Double-click, or the default menu item "Open dashboard", opens `webbrowser.open(shown.address)`. "Close the tray icon" closes it.
  - `NIM_ADD` is tried again every 5 s (a `SetTimer` of the window's), and on `TaskbarCreated`, until it works, since the taskbar may not be ready at sign-in.
  - When `windowless` is False, its console has a window, and `tray.console_is_its_own(...)` says so (from `GetConsoleProcessList`), it starts itself again with `proc.spawn_detached`, which gives it no window, and ends; it never does so twice. A terminal it was typed into stays.
  - Ctrl+C closes it: a `SetConsoleCtrlHandler` handler that posts the close message, since a `KeyboardInterrupt` raised inside a window callback is lost, and a Python `signal` handler waits for the next window message.
  - Errors go to the `tray` log. A grey look's reason is logged when it changes, not at every read.
- [ ] **Step 3b:** Run `python -m cats_eye --home <scratch folder> tray` on hoonypc over SSH. It must not hang: with no taskbar it keeps trying. Then `close` ends it.
- [ ] **Step 4:** Run the tests on hoonypc. Expected: PASS, with the taskbar test skipped.
- [ ] **Step 5:** Four checks, commit `feat: the tray icon on Windows`.

### Task 10: The tray commands and `restart`

**Files:** Modify `src/cats_eye/cli.py`, `src/cats_eye/tray.py`, `src/cats_eye/doctor.py`. Test: `tests/test_cli_tray.py` (every platform, with `tray.PLATFORM` and `tray.windows_parts` replaced by fakes).

**Interfaces:**
- Consumes: `tray.WindowsParts`, `tray.run_value`, `tray.windowless_python`, everything `tray_win` produces, `proc.spawn_detached`, `doctor._signature`.
- Produces: `tray.windows_parts(home) -> WindowsParts`, which imports `tray_win` inside the function, so other platforms never import it (cli imports `tray_win` the same way, inside the Windows branch); `doctor.signature_status(run, path) -> str | None`, the Authenticode status word cut out of `_signature`, which keeps using it; the commands `tray on`, `tray off` and `restart tray` (the bare `tray` exists since Task 9), and `restart all` including the icon.

- [ ] **Step 1: Write the failing tests:**
  - `test_tray_says_it_is_windows_only_elsewhere`: `PLATFORM = "darwin"`; each of `tray`, `tray on`, `tray off` and `restart tray` prints `The tray icon is Windows only.` and returns 1.
  - `test_tray_on_writes_the_windowless_python_and_starts_the_icon`: `signed` returns `"Valid"`. The key holds `run_value(windowless_python(executable), home)`, and `start` gets `[pythonw, "-m", "cats_eye", "--home", str(home), "tray"]`. The output shows the value.
  - `test_tray_on_uses_python_when_pythonw_is_missing_or_not_signed`: `signed` returns `"NotSigned"`, then None. The value names `sys.executable`, and the output says `pythonw.exe is missing or not signed, so the tray starts through python.exe: a window shows for a moment at sign-in.`
  - `test_tray_on_does_not_start_a_second_icon`: `showing` is True, so `start` is not called. It prints `The tray icon is already showing.`
  - `test_tray_off_removes_the_value_and_closes_the_icon`.
  - `test_restart_tray_closes_and_starts_the_icon_again`: it starts with the Python named in the `Run` value when that value is one this Python and data folder would write (either form), else as `tray on` would choose.
  - `test_restart_tray_with_no_icon_is_refused`: prints `Not done: no tray icon is showing in this session. Start it with: python -m cats_eye tray` and returns 1.
  - `test_restart_all_restarts_a_showing_icon_and_says_nothing_of_a_missing_one`.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - `tray` takes an optional positional argument, `on` or `off`.
  - `restart` gains the choice `tray`. `restart all` gives the largest of the scheduler, dashboard and tray codes, the tray's being 0 when none is showing.
  - Showing the icon calls `tray_win.show(..., windowless=Path(sys.executable).name.lower() == "pythonw.exe")`.
  - Starting the icon is `spawn_detached`, its output going to `logs/tray.out`.
  - When the old icon does not close in time, `restart tray` says so, starts none and returns 1.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5:** Four checks, commit `feat: tray, tray on, tray off, and restart brings the icon back`.

### Task 11: doctor's two tray lines

**Files:** Modify `src/cats_eye/doctor.py`. Test: `tests/test_doctor.py`.

**Interfaces:**
- Consumes: `tray.windowless_python`, `tray.run_value`, `tray.RunKey`.
- Produces: `checks(..., run_key: tray.RunKey | None = None)`, with None meaning `WindowsRunKey()` on Windows. `signature_status` (Task 10) reads both signatures.

- [ ] **Step 1: Write the failing tests** (`platform="win32"` with a fake `run` and a fake key, so they run everywhere):
  - `test_the_tray_python_line_is_ok_when_pythonw_is_signed`: the line is `Tray Python: pythonw.exe is signed`.
  - `test_the_tray_python_line_warns_when_pythonw_is_missing_or_not_signed`: the line is `Tray Python: pythonw.exe is not signed (status: NotSigned); tray on will use python.exe, whose window shows for a moment at sign-in`, or for a missing file `Tray Python: there is no pythonw.exe beside this Python; tray on will use python.exe, whose window shows for a moment at sign-in`.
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

- [ ] **Step 1:** Push the branch. On hoonypc over SSH, fetch it into the test clone and run the whole suite. Expected: PASS, with the taskbar test skipped. Run `doctor` there for section 7's item 1.
- [ ] **Step 2:** Send the owner the hand-check list for hoonypc over remote desktop:
  1. `doctor`, then `tray` by hand (the terminal it is typed into must stay), then `tray on`.
  2. The icon's look and hover line.
  3. Double-click and the menu.
  4. `restart all` brings the icon back.
  5. Disconnect and reconnect: the icon is still there.
  6. Sign out and in: the icon starts.
  7. The tab icon in the browser.
  
  Fix what fails, test first, before the next step.
- [ ] **Step 3:** Open pull request 2, run `/peer-review <PR#>`, triage, fix and push. The owner merges. Then branch clean-up.
- [ ] **Step 4:** workpc moves to main as one step (pull, install, `restart all`) at a quiet time. The owner runs the same list there. The release waits for it, and a failure is fixed in a follow-up pull request first.

## Part C: pull request 3, the documents (branch `hoonywise/stage-5-docs` from main)

Settled on 2026-12-24, before the first task: the package can only name `README.md` once it exists, so that line and `twine check` come in Task 16; the review at the pull request is `/peer-review`, since CrossCheck is on hold.

### Task 14: Licence and package details

**Files:** Create `LICENSE`. Modify `pyproject.toml`.

- [ ] **Step 1:** `LICENSE` holds the MIT text with `Copyright (c) 2026 Jihoon Ahn`.
- [ ] **Step 2:** In `pyproject.toml`:
  - `requires = ["hatchling>=1.27"]`
  - `license = "MIT"`, `license-files = ["LICENSE"]` (`readme = "README.md"` comes in Task 16: the build fails without the file)
  - `authors = [{ name = "Jihoon Ahn", email = "hoonywise@proton.me" }]`
  - keywords, and classifiers for Windows, macOS, Python 3.12, 3.13 and 3.14 (3.14 added on the owner's word, 2026-12-24)
  - `[project.urls]` for the repository, its issues and the setup guide
  - `[tool.hatch.build.targets.sdist] include = ["/src", "/tests", "/README.md", "/LICENSE", "/docs/setup.md", "/pyproject.toml"]` (without the leading `/` each matches in any folder)
  
  There is still no `[project.scripts]`.
- [ ] **Step 3:** `uv build`, then `unzip -l dist/*.whl`. Expected: it lists `templates/`, `static/` (with the four `eye-*.svg`), `tray.py`, `tray_art.py` and `tray_win.py`. `dist/` is gitignored; add it there if it is not. `twine check` waits for the README (Task 16).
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
  - links, each a full `https://` address (the README is also the PyPI page, where a relative link leads nowhere).
  
  Every command is `python -m …`, with one line on why.
- [ ] **Step 2:** Add `readme = "README.md"` to `pyproject.toml`, then `uv build && uvx twine check dist/*`. Expected: PASSED for both files.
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
- [ ] **Step 2:** Commit `docs: the release checklist`, push, open pull request 3, run `/peer-review <PR#>` (the picture script runs code), triage, fix and push. The owner merges. Then branch clean-up.

## Part D: the release (each outward step on the owner's word)

### Task 19: Release 0.1.0

- [ ] **Step 1:** Follow `docs/releasing.md` from main:
  1. the checks, and the Windows suite on hoonypc;
  2. `uv build`, then `twine check`;
  3. fresh installs of the wheel on the Mac and on hoonypc, with the owner's look at the icon there.
- [ ] **Step 2:** Check that only `main` is left on GitHub (`git ls-remote --heads origin`). The seven merged branches this step was to delete were already gone on 2026-12-24.
- [ ] **Step 3:** On the owner's word, make the repository public with `gh repo edit --visibility public --accept-visibility-change-consequences`, and set its description, topics and the PyPI link.
- [ ] **Step 4:** On the owner's word, upload with twine and the account-wide token the owner made. Then the owner makes a token for cats-eye only, which replaces the first in the Keychain, and deletes the first on PyPI.
- [ ] **Step 5:** On the owner's word, tag `v0.1.0`, push the tag, and run `gh release create v0.1.0` with the notes.
- [ ] **Step 6:** In a fresh environment, `python -m pip install cats-eye` from PyPI, then `python -m cats_eye --version` prints `0.1.0`. The PyPI page shows the README and the picture, and each of its links opens its page.
- [ ] **Step 7:** workpc moves to the release commit as one step. Then the checkpoint.
