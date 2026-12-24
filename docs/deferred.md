# Deferred items

Known bugs, review findings and rough edges that were put off instead of fixed. They are kept here so none is lost.

- **Adding:** an item goes in here in the same pull request that defers it. Say what goes wrong, where, why it waits, and where it came from.
- **Removing:** the pull request that fixes or drops an item takes it out in the same change.
- **GitHub issues:** an item becomes an issue only when the owner asks for one.

The newest work comes first.

## Flaky tests

- `tests/browser/test_sql_page.py::test_a_sql_export_cannot_wait_for_a_command` failed once in a full macOS run on 2026-12-17. It waits up to 5 s for the form's error message. It passed 5 times out of 5 alone and in the full rerun, and why it was slow is not known.
- During stage 1, one GitHub Windows job failed once in a runner test that checks a killed process is gone at once. It could not be repeated in 40 tries on a Windows PC. Four such tests now wait up to 5 s, and the cause was never pinned down.

## Stage 5, the documents (2026-12-24)

- In the home page's job list, the lines between the rows sit one pixel lower under "Last 5 days" and stop short before "On or off". The style meant for the day boxes of the job form, `.ce-days` (`src/cats_eye/dashboard/static/cats-eye.css:1047-1051`), also takes the list's "Last 5 days" cells, which carry the same class (`src/cats_eye/dashboard/static/home.js:232`), so they are no longer table cells. Looks only. It shows in the README's picture, so the picture is made again when this is fixed. Fix idea: `.ce-form .ce-days`. (Seen while making the README's picture.)
- The message for a missing PostgreSQL driver says to install `psycopg` (`src/cats_eye/sql.py:194-197`, the name from `src/cats_eye/connections.py:30`). On a PC without PostgreSQL's client library that install succeeds in pip, and the driver then fails with "no pq wrapper available". The guide says `psycopg[binary]`. Fix idea: the message says `"psycopg[binary]"` for this driver. (Seen while writing the setup guide.)
- `restart all --force` says "The keep-alive starts it again within 5 minutes" when the keep-alive's task was just deleted (`src/cats_eye/cli.py:835` and `:874`): for 10 minutes after its last check cats-eye still counts the keep-alive as working. The guide's removal steps warn about it. It waits: the message is wrong only while cats-eye is being removed or the task was just deleted. (Seen while writing the setup guide.)
- For a database made by a newer cats-eye, `doctor` prints only "Database: this check could not run (NewerDatabase)" (`src/cats_eye/doctor.py:670`), not the sentence that says to update (`src/cats_eye/db.py:127-130`). Fix idea: `open_db` in `doctor.py` puts that sentence in its line. (Seen while writing the setup guide.)
- The job form's hint says of a query "cats-eye never keeps a change it makes" (`src/cats_eye/dashboard/templates/job_form.html:39`), but some statements cannot be undone: Oracle keeps a `drop table` at once. The guide says so. Fix idea: change the hint to say that cats-eye undoes what it can, and to use a read-only account. (Seen while writing the setup guide.)
- No command removes the mail password or `doctor`'s test value from the password store (`secrets forget` and `secrets remove` reach stored secrets only; the two are written at `src/cats_eye/mail.py:20` and `src/cats_eye/doctor.py:489`), so the guide's removal steps send people to Credential Manager. It waits: removing cats-eye is rare. (Seen while writing the setup guide.)
- `jobs load` refuses a file saved a moment ago and then edited, when the edited job was last changed on the page, and says the load would undo a change made there (`src/cats_eye/rules.py:1038-1090`, `_load_jobs` and `_undone`). Its advice, to save first, goes in a circle: only `--replace` ends it. The guide says so. It waits: telling an older file from a newer one needs the file to say when it was saved. (Seen while writing the setup guide.)
- Turning a job on or off does not count as a change made on the page: `changed_on_page` is not set (`src/cats_eye/rules.py:1015-1035`, `_on` and `_off`). So loading an older file that says `on = false` turns off again a job that was turned on since, with no refusal, unless the job had another change from the page. Fix idea: `_on` and `_off` set `changed_on_page`, or `_undone` compares on and off for every job. (Seen while writing the setup guide.)

## PR #21: the tray and tab icons (2026-12-24)

- An icon started from an administrator's terminal runs as an administrator, also after `restart all` or `restart tray` there. A normal terminal then cannot close it: Windows refuses the message, and `tray off` and `restart` say it did not close and to close it from its own menu (`src/cats_eye/tray_win.py:317-342`, `src/cats_eye/cli.py:46`). Not tried with a real administrator icon. (Reviews of the tray window and the tray commands.)
- An account has one sign-in value, named `cats-eye` (`src/cats_eye/cli.py:84-136`), so with two data folders only one icon starts at sign-in. (Review of the tray commands.)
- `tray on` and `tray off` run at the same moment can each report success and leave the icon showing with no sign-in value (`src/cats_eye/cli.py:84-167`). (Peer review of PR #21, Codex.)
- `tray on` in a session with no taskbar, such as SSH, says the icon is showing: its process runs, but nobody can see it (`src/cats_eye/cli.py:192-211`). The same words come when the taskbar has not taken the icon yet, right after sign-in or during a slow first read. (Review of the tray commands; peer review of PR #21, Codex.)
- An icon started by hand in a virtual environment (`python -m cats_eye tray`, or `pythonw.exe`) keeps the folder it was typed in from being renamed or deleted, since the environment's small launcher stays in it. One started by `tray on` or `restart` does not (`src/cats_eye/tray.py:162-178`). (Review of doctor's tray lines.)
- With `python.exe` in place of `pythonw.exe`, an icon that cannot start itself again without a window runs in the first process, and its console window stays open (`src/cats_eye/tray_win.py:392-407`). (Review of the tray window.)
- When the `pythonw.exe` that the sign-in value names is no longer there, doctor still says the icon starts at each sign-in (`src/cats_eye/doctor.py:324-354`). The line above it does warn that there is no `pythonw.exe`. (Seen while fixing the peer review of PR #21.)
- With a data folder on a network path (`\\server\share`), the icon would be grey: SQLite does not take the address that `Path.as_uri` makes of one (`src/cats_eye/db.py:155`). Not tried on Windows. The database's mode (WAL) does not work over a network anyway. (Review of the tray's decisions.)
- With a job that repeats every minute, one look at the day takes seconds, so the icon waits up to about a minute between looks (`src/cats_eye/tray.py:100-103`). The slow plan itself is under PR #20 below. (Measured before the tray was built.)
- At 16 pixels the red tab icon's ring is paler above and below the eye than the tray's, which is drawn to whole pixels (`src/cats_eye/dashboard/static/eye-bad.svg`). (Review of the tab icon.)
- No test that the home page keeps the plain eye and the title "cats-eye" before its first answer (`src/cats_eye/dashboard/static/home.js:86-94`). (Review of the tab icon.)

## PR #20: the stage 1 re-check (2026-12-18)

Found while fixing the stage 1 findings: by the review of each fix, by the final review of the whole pull request, and by CrossCheck's review of it. Each line ends with the fix or the review it came from.

### The scheduler and the keep-alive

- A sleep that begins in the middle of a tick is told as downtime only when a run was missed in it (`src/cats_eye/scheduler.py:555-563`). With only runs that start late, or nothing due, no email says cats-eye was not running, since the gap is measured from the end of the last tick, read after the sleep (`:421-431`). Runners still get their time to check in again, since that is measured from the tick's start. (Review of the fix for stage 1 PR#4 #7; narrowed by CrossCheck on PR #20, #2.)
- If every tick took more than 10 s, `awake_since` would be reset at each one, and a runner that vanished would never be judged gone (`src/cats_eye/scheduler.py:421-423`). Unlikely now that mail is sent outside the tick, but a tick of about 9 s is enough: with a check every minute whose stored-secret lookup hangs (`CHECK_LOOKUP_S`, 10 s), interrupted runners and a silent keep-alive are never judged. (Review of the fix for stage 1 PR#4 #7; from CrossCheck on PR #20, #6.)
- The runs made missed or late by ticks whose rules failed are kept in memory only (`src/cats_eye/scheduler.py:596-599`). If the scheduler restarts before the rules work again, the downtime email leaves them out. The dashboard still shows them missed. Keeping their ids in `scheduler.downtime` would fix it. (Review of the fix for stage 1 PR#4 #1.)
- A run that came due while cats-eye ran but its rules failed is listed in the downtime email under the period before it (`src/cats_eye/alerts.py:98-108`). It is told, but under a period when cats-eye was in fact running. (Review of the fix for stage 1 PR#4 #1.)
- A check that passes after its run's time for it was up is logged as "its check ended with code 0", next to the line that skips the run (`src/cats_eye/scheduler.py:872`). Wording only. (Review of the fix for stage 1 PR#3 #8.)
- The main design's section 6.4 does not say that a check counts by when it ended, not when the scheduler read it (`docs/superpowers/specs/2026-12-08-cats-eye-design.md:177-190`). (Review of the fix for stage 1 PR#3 #8.)
- The keep-alive emails each change of its problem. A problem that goes A, then B, then back to A sends three emails, since only the last problem emailed is remembered (`src/cats_eye/keeper.py:224`); two problems that take turns pass after pass are each emailed every time. Left as built: a different problem is worth an email. (Review of the fix for stage 1 PR#1 #18; CrossCheck on PR #20, #14.)
- After the clock is set back, a keep-alive heartbeat dated ahead now raises the "keep-alive has stopped checking in" alert, and the email ("last checked in at <that time>") and the scheduler's log give that check-in as a time still ahead, with no word that it is dated ahead (`src/cats_eye/alerts.py:166`, `src/cats_eye/scheduler.py:952-954`). Rare: the clock must have run fast while the keep-alive checked in. (Review of the fix for stage 1 PR#4 #4; CrossCheck on PR #20, #12.)
- Each run keeps its copy of its job (`runs.job_at_turn`) after it ends, until the clean-up deletes the run after 90 days (`src/cats_eye/store.py:367-382`, `:813`). For a job that runs every minute that is about 0.4 MB a day, and the history reads that select every column load it too. (Review of the fix for stage 1 PR#3 #2.)
- A check's result is read once `proc.Child`'s wait thread has stored its end (`src/cats_eye/scheduler.py:863-865`, `src/cats_eye/proc.py:471-473`). A check that has exited but not yet been stored still reads as going, so `_settle_check` can end a check that passed and count it as not yet (`src/cats_eye/scheduler.py:887-893`). (From CrossCheck on PR #20, #8.)
- A starting scheduler cancels only the shutdown requests made before it took its lock (`src/cats_eye/scheduler.py:401`, `src/cats_eye/store.py:571-580`). A stale request made in the same second, or one dated ahead because the clock was set back since, is kept and stops the new scheduler at its first tick. (From CrossCheck on PR #20, #10.)
- `keeper.alerted` now holds the problem that was emailed, where the older version kept a time (`src/cats_eye/keeper.py:224`, `:238`). A value the older version wrote matches no problem, so a problem standing across the upgrade is emailed once more. (From CrossCheck on PR #20, #13.)
- `keeper.alerted` is set only once the email is sent (`src/cats_eye/keeper.py:230-238`), so an email that keeps failing is tried again at every 5-minute pass, and each try can wait on a mail server that does not answer. (From CrossCheck on PR #20, #15.)
- When a tick's rules mark a run missed and no downtime is waiting to be told, the time since the last tick began is told as "cats-eye was not running" (`src/cats_eye/scheduler.py:554-565`). When nothing slept, that makes up a short period: a tick slower than a job's catch-up window, the first tick after the rules recover from failing, or the first tick after rolled-back ticks. The missed run is still told. Also, if the tick right after a sleep inside a tick rolls back before that point (for example the state cannot be read from a locked database), the long period is lost and the next tick tells about a one-second one. (From the review of the fix for CrossCheck #2 on PR #20.)
- The tick that slept still writes its closing heartbeat at the wake moment, before the gap inside it is known (`src/cats_eye/scheduler.py:476-480`). If the scheduler dies in the second before the next tick, the restart tells the miss under the wrong period (it is still told). Fix idea: skip that beat when the tick itself took longer than `AWAKE_GAP`. (From the same review.)

### The plan, the timeline and `today`

- The plan for a job that repeats every minute still takes about 2.75 s on the Mac, down from 22 s. A day of such a job makes some 1,440 runs, and the rules scan every run at each tick (`src/cats_eye/rules.py:129`, `:612`, `:1350`, `:1383`), as do the plan's own steps (`src/cats_eye/forecast.py:198-202`, `:278-284`). With such a job the timeline refreshes about every 3 s at best, and its pane opens as slowly. Making those scans cheaper is a change to the rules' core, beyond the finding. (The fix for stage 1 PR#2 #16.)
- A running run with no usual length that is already past its time limit is planned to end 60 s from now, not as timed out (`src/cats_eye/forecast.py:163-177` with `:382`). Until its runner records the time-out, within about 20 s, the jobs after it show as planned instead of skipped. Fix idea: treat such a run as timing out when its limit is already behind now. (Final review of this pull request, on the fix for stage 1 PR#3 #27.)
- `today`'s "ends about 1:10 AM" gives no day for an end after midnight, so it can read as earlier today (`src/cats_eye/today.py:359`). (Review of the fix for stage 1 PR#3 #10.)
- On the dashboard, a run missed yesterday is drawn at the left edge of today's timeline, and its label says only "missed: cats-eye was not running". Its day is in its tooltip alone (`src/cats_eye/dashboard/day.py:229-244`). (Review of the fix for stage 1 PR#3 #10.)
- `store.runs_ended_between` filters on `runs.ended_at`, which has no index (`src/cats_eye/store.py:459-465`). The dashboard's today page and `today` run it at each refresh, over every run kept (90 days). (From CrossCheck on PR #20, #37.)
- Carried runs are ordered by `ended_at` (whole seconds), then id (`src/cats_eye/today.py:164-165`, `src/cats_eye/store.py:462`), so a "still busy" skip and the busy run's failure ending in the same second can hide the failure from today's eye and notices. Rare. (From the review of the fix for CrossCheck #4 on PR #20.)

### Mail and alerts

- With a mail server slower than 3 s, the scheduler's last mail pass as it closes can be cut off mid-send. The alert then stays unsent, or sent but not marked, and the next scheduler sends it again (`src/cats_eye/scheduler.py:273-284`, called at `:1112`; the 3 s is `MAIL_STOP_WAIT_S`, `:96`). The bound keeps a restart from waiting on a slow server. (Final review of this pull request, on the fix for stage 1 PR#1 #15; CrossCheck on PR #20, #16.)
- An alert that was sent but could not be marked sent (the database stayed locked) still counts as waiting. `today` and the page then say "1 alert has not been sent" with no reason, since only a failed send keeps one (`src/cats_eye/alerts.py:224-242`, `:307-320`). Rare. (Review of the fix for stage 1 PR#3 #13.)
- `mail.py` and `alerts.py` log to the `cats_eye.scheduler` logger (`src/cats_eye/mail.py:18`, `src/cats_eye/alerts.py:13`). When the keep-alive, a command or the dashboard sends mail (`_send_saved`), their lines do not reach that part's own log: warnings go to the console, the rest nowhere. (Review of the fix for stage 1 PR#3 #13; CrossCheck on PR #20, #25.)
- The time of a standing mail refusal is read from the PC's clock, not from the clock cats-eye is given (`src/cats_eye/mail.py:273`). Display only. (Review of the fix for stage 1 PR#3 #11.)
- When `mail set` has saved the new settings but the password store then fails, the old settings are put back, in a new transaction while the password store's error is handled. If that write fails too, its error replaces the password store's, and the new settings stay with the old password (`src/cats_eye/mail.py:127-133`). It needs two failures in a row. (Review of the fix for stage 1 PR#3 #12; CrossCheck on PR #20, #9.)
- `mail set` and the settings page save the new settings before the password (`src/cats_eye/mail.py:124-128`, through `src/cats_eye/dashboard/app.py:774`), so for a moment a reader, such as the mail thread or the keep-alive, can pair the new settings with the old password. (From CrossCheck on PR #20, #19.)
- The scheduler's mail thread opens its database connection once and keeps it for its life (`src/cats_eye/scheduler.py:286-311`). After a pass fails, the next one uses the same connection, not a new one. (From CrossCheck on PR #20, #20.)
- Disputed: with no separate sign-in name, `mail.read` takes the sender's address as the sign-in name, so a sender's address that is not plain ASCII is refused with the sign-in name's sentence, though no sign-in name was typed (`src/cats_eye/mail.py:77-79`). (From CrossCheck on PR #20, #21, disputed in its review.)

### doctor and setup

- A `probe.replacing` mark whose text is not a time makes each hourly password-store check fail, with the error in the log (`src/cats_eye/scheduler.py:328-333`). (Review of the fix for stage 1 PR#1 #26.)
- A self-check skipped because doctor was replacing the probe is not tried again for a full hour (`src/cats_eye/scheduler.py:470-473`, `:1072`). doctor then says the scheduler has not read the new probe for up to an hour. (Review of the fix for stage 1 PR#1 #26.)
- Two doctors run at the same moment can leave one's probe in the password store under the other's hash (`src/cats_eye/doctor.py:417-432`). The scheduler then says "cannot read the probe" until the next doctor sees the mismatch and writes a new probe, so it heals itself. (Review of the fix for stage 1 PR#1 #26.)
- doctor's line for a scheduler answer about an earlier probe reads awkwardly: "read by the scheduler: not yet for the probe left now; its last answer, ok, was 5m ago, for an earlier one" (`src/cats_eye/doctor.py:458-465`). (Review of the fix for stage 1 PR#1 #27.)
- doctor's Windows command-line splitter drops both quotes of a doubled quote inside quotes, where Windows keeps one (`src/cats_eye/doctor.py:186-223`). A Windows path cannot hold `"`, so no data folder is misread. (Review of the fix for stage 1 PR#1 #19.)
- doctor counts `E:` and `E:\` as the same data folder (`tray.plain_folder`, `src/cats_eye/tray.py:181-184`). Harmless: the folder setup writes into the task is always a full path. (Review of the fix for stage 1 PR#1 #19.)
- doctor's `home_argument` takes the first `--home` in the keep-alive task's arguments or the icon's sign-in value, where argparse, which reads the command, takes the last (`src/cats_eye/doctor.py:227-238`). Only one edited by hand to name two would be misread. (From CrossCheck on PR #20, #23.)
- When the password store refuses a delete and then cannot be read back either, `secrets forget` says only "the password store failed: <kind>", and loses that the delete was refused (`src/cats_eye/secrets.py:67-70`, through `get` at `:45-50`). Wording. (Review of the fix for stage 1 PR#1 #41.)

### Processes, the runner and SQL

- If the thread that watches a check cannot be started (`src/cats_eye/proc.py:454-455`), the error goes up after the check has started, and nothing holds the check: on a Mac it runs on with no time limit. On Windows, letting it go ends it through its job. It needs a process that cannot start one more thread. (Review of the fix for stage 1 PR#3 #8.)
- If Windows refuses the kill-on-close limit (`SetInformationJobObject`, `src/cats_eye/proc.py:227-233`), the job object is kept without it and nothing is logged. Stop and the time limit still end the whole tree, but programs left at a normal end, and a command whose runner dies, are not ended. (Review of the fix for stage 1 PR#1 #9.)
- A thread that something else had also suspended counts as resumed after one `ResumeThread` (its count was 2 or more), though it is still suspended (`src/cats_eye/proc.py:263-266`, `:272-282`). Unlikely. (From the same review.)
- On a Mac, `Child.poll()` asks the process again while the thread `_note_end` waits in `popen.wait()` (`src/cats_eye/proc.py:462-464`, `:471-473`), so it can say None for a command that has ended until that thread has collected it. (From CrossCheck on PR #20, #24.)
- A SQL export or check whose kept job copy cannot be read says "run N is not a SQL export" or "run N has no query to ask", not that its job cannot be read as the runner's log does (`src/cats_eye/sql.py:228-230`, `:275-278`, `:320`). `tests/test_sql.py:323` pins the export's sentence. Nearly unreachable: the scheduler writes the copy itself. (Review of the fix for stage 1 PR#3 #2; CrossCheck on PR #20, #22.)

### Code tidiness

- Jobs at the same moment are ordered by name, ignoring case, in three places that must agree (`src/cats_eye/rules.py:586`, `src/cats_eye/forecast.py:324-330`, `src/cats_eye/alerts.py:134`). The downtime email's order has no test. (Review of the fix for stage 1 PR#2 #15.)
- The runner's "is a beat due" test is written twice, in `_Waiting.go_on` (`src/cats_eye/runner.py:219-220`) and in `_watch` (`:369-370`), and only `_watch`'s copy is tested with a clock set back (`tests/test_runner.py:1158-1173`). (Review of the fix for stage 1 PR#2 #6; the duplication was stage 1 PR#3 #48.)
- `today._time_on` (`src/cats_eye/today.py:387-395`) repeats `today._moment` (`:525-528`), which could take its "yesterday" branch. (Review of the fix for stage 1 PR#3 #10.)
- "Timed out or stopped", the tries whose exit code would be cats-eye's kill, is spelled in two places (`src/cats_eye/alerts.py:43`, `src/cats_eye/today.py:514`). (Review of the fix for stage 1 PR#3 #22; CrossCheck on PR #20, #43.)
- `src/cats_eye/doctor.py:469-470` looks for "not checked yet" and "no probe yet", but neither reaches it: the scheduler never saves the first, and saves the second with no probe, which line 458 has already answered. (Review of the fix for stage 1 PR#1 #27; CrossCheck on PR #20, #40.)
- `setup_cmd.windows_quoted`'s docstring could say that a Windows path never holds `"`, which is why only trailing backslashes are doubled (`src/cats_eye/setup_cmd.py:20-24`). (Review of the fix for stage 1 PR#1 #10.)
- `mail.send_test` loads the settings, then `_send_saved` loads them again (`src/cats_eye/mail.py:299-300`). (From CrossCheck on PR #20, #26.)
- doctor reads the probe from the password store twice in a row, in `_current_probe` and again just after (`src/cats_eye/doctor.py:407`, `:444`). (From CrossCheck on PR #20, #38.)
- The downtime email clamps the seconds between two moments itself instead of using `durations.between` (`src/cats_eye/alerts.py:156-158`). (From CrossCheck on PR #20, #39.)

### Tests not written, or brittle

- The test helper `_lived_end` (`tests/test_forecast.py:728-736`) treats a run with no usual length as never ending, while the plan now ends it at its time limit. So the tests that compare the plan with a lived day do not cover a job with only a time limit. (Review of the fix for stage 1 PR#3 #27.)
- `today._time_on` has no test on a day the clocks change, nor for a moment on the next day (`src/cats_eye/today.py:387-395`). (Review of the fix for stage 1 PR#3 #10.)
- No test for a carried-over run due two or more days before it ended (the date branch of `carried_notice`, `src/cats_eye/today.py:184`). (Review of the fix for stage 1 PR#3 #19.)
- `_ask_check` reads a check that has ended before it asks the next one (`src/cats_eye/scheduler.py:771-772`). That branch lost its test when checks began to be read at the start of each tick. (Review of the fix for stage 1 PR#3 #8.)
- The `SetBack` test clock sets itself back at its fourth reading, so its test depends on how often the runner reads the clock before its first beat (`tests/test_runner.py:1144-1155`). (Review of the fix for stage 1 PR#2 #6; CrossCheck on PR #20, #44.)
- No test that an alert from before the upgrade, with no `error_at`, loses to a newer failure (`src/cats_eye/alerts.py:307-314`). (Review of the fix for stage 1 PR#3 #21.)
- No test of a first `mail set`, with no settings before, whose password cannot be saved (`src/cats_eye/mail.py:119-133`). (Review of the fix for stage 1 PR#3 #12.)
- The settings page's branch for a password store that fails on save has no test, and the page test does not check the reply's status (`src/cats_eye/dashboard/app.py:772-779`). (Review of the fix for stage 1 PR#3 #12.)
- `test_the_keeper_does_not_call_a_busy_scheduler_not_responding` relies on the scheduler's close waiting for the mail thread, not on a signal (`tests/test_watching.py:1025-1055`). Slow, not wrong. (Review of the fix for stage 1 PR#4 #14.)
- No test that a kept downtime's "stopped on purpose" flag is read back (`src/cats_eye/scheduler.py:162-166`). (Review of the fix for stage 1 PR#4 #1.)
- No test for a restart request made in the same second the starting scheduler took its lock (it is kept: `src/cats_eye/store.py:571-580`), and none through `python -m cats_eye restart` itself. (Review of the fix for stage 1 PR#4 #12.)
- No tests for the probe mark's edges: a mark older than 5 minutes is ignored, the hash changes with no mark, and a real "cannot read the probe" while the hash stays the same (`src/cats_eye/scheduler.py:324-333`, `:1088-1102`). (Review of the fix for stage 1 PR#1 #26.)
- A doctor test picks its data folder by looking for "My Data" in its parameter (`tests/test_doctor.py:98-110`). (Review of the fix for stage 1 PR#1 #19.)
- The curly-apostrophe setup test's last check looks only at the folder's own apostrophe (`tests/test_setup_cmd.py:148-149`). (Review of the fix for stage 1 PR#1 #45.)
- The test helper `_argument` undoes PowerShell's doubled quotes with a pattern that would also join two real quotes side by side (`tests/test_setup_cmd.py:111-115`). (Review of the fix for stage 1 PR#1 #45.)
- No test checks the start moment the dashboard writes with its heartbeats (`src/cats_eye/dashboard/process.py:151`, `:230`). The scheduler's and the keep-alive's are tested. (Review of the fix for stage 1 PR#1 #42.)
- No test for a job turned off between its run's turn and the end of its try. The try is judged by the job it started with, while off, tries and the wait come from the job as it is now (`src/cats_eye/runner.py:411-415`). (Review of the fix for stage 1 PR#3 #2.)
- No test for `CreateToolhelp32Snapshot` or `OpenThread` failing while a command is let run (`src/cats_eye/proc.py:245-247`, `:275-277`). The `Thread32First` and `ResumeThread` failures are tested. (Review of the fix for stage 1 PR#1 #30.)
- `test_kill_tree_ends_the_grandchild_too` (every platform) waits for its pidfile outside `try`/`finally`, so a failure there can leave a grandchild running (`tests/test_proc.py:75-87`). (From the same review.)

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

## Stage 1: the engine (PRs #1 to #4, 2026-12-09)

These are the minor findings that each stage 1 pull request's CrossCheck review left for later. Each line gives the finding's number in that review and the places it names in today's code.

The list was re-checked on 2026-12-18 against the code of stage 5's first pull request (#20). Of its 93 findings, 7 had been fixed before. The 42 a user could meet were fixed in that pull request, all but the Mac half of PR #1's #9, below. The 44 only inside the code (wording, tidiness, a test gap) were dropped, all but PR #1's #40, below, which can still reach a user. PR #4's #11 ("Started late" lists runs still waiting) was fixed earlier, in PR #18, and is not counted.

The list was kept only in the plan's scratch folder, and branch clean-up cleared it. It was recovered on 2026-12-17 from the record of the session that built stage 1.

### PR #1: base and keep-alive (2)

- #9 (the Mac half) `src/cats_eye/proc.py:350-366`, `src/cats_eye/rules.py:183-229`: On a Mac, a runner that is killed leaves its command running, since a process group has no kill-on-close. A minute later the run is marked interrupted and its shared things are freed while the command goes on. Programs a command leaves running also outlive a normal end on a Mac, while Windows now ends them. Fixed on Windows by kill-on-close (stage 5).
- #40 `src/cats_eye/scheduler.py:863` and `:893`, `src/cats_eye/runner.py:176-177`, `src/cats_eye/proc.py:383-389`: On a Mac, `kill_tree` sends SIGTERM, then SIGKILL if the group is still there, to the command's process group by the command's process id, even after that process was collected. `scheduler._settle_check` reads `child.ended()` (:863), then calls `kill_tree()` (:893); a check that ends in between is collected by its exit-watch thread. The runner does the same when recording a try that ended long before fails (runner.py:176-177). An unrelated program is ended only if a new process has taken that number as its own group's in the meantime, so it is rare. Windows uses the job object instead. The re-check sorted it as inside the code; it stays because the final review showed the scheduler's window remains.
