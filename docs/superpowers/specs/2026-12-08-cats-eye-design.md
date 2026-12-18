# cats-eye: design

Date: 2026-12-08. Status: draft, waiting for the owner's approval.

Two labels are used throughout. **Owner's decision** means the project owner chose it. **Designer's call** means the designer chose it and the owner has not confirmed it yet; section 16 lists every one.

## 1. Summary

cats-eye is a small job scheduler for one PC. It starts each job at the right moment, shows the day as a timeline with expected finish times, and tells you when a job fails or does not start.

It is built for a locked-down Windows PC: no admin rights day to day, no unsigned programs, no services, no Docker. A job is a command or script you already have. You set jobs up in a dashboard, without writing code.

cats-eye replaces Windows Task Scheduler for the jobs it manages. Task Scheduler keeps one small task, whose only purpose is to keep cats-eye running.

## 2. Why

### The problems it solves

Task Scheduler is the usual way to run daily data jobs on a Windows PC. For jobs that depend on each other it falls short:

- **It only knows start times.** It cannot start a job when another one ends, so you guess how long the first job takes and leave a gap.
- **It cannot take turns.** Two jobs that use something only one program may use at a time, such as a sign-in token, can collide.
- **It cannot wait for outside work.** A job often needs something cats-eye does not run, such as a nightly warehouse build on a server, to be finished first.
- **It remembers only the last run.** There is no history of durations, so nothing can tell you when today's jobs will finish.
- **Changing a task needs admin rights** on a managed PC, and the account password again.
- **A job that never starts is silent.** An expired password or a disabled task stops the job and nobody is told.
- **Its start times can drift.** A trigger saved with a UTC offset fires an hour off after a daylight-saving change, while the screen still shows the old time. This is the fault that started the project.

### Who it is for

People with repeated jobs on one machine that need watching and quick schedule changes, and anyone planning daily tasks that depend on each other. Data pipelines are the first use, not the only one.

The owner's first use is an always-on office laptop, reachable only by remote desktop, that runs daily dashboard refreshes and a "download a file when it appears, then load it" chain.

### What already exists

- **Airflow, Prefect and Dagster** are open-source job schedulers with dependencies, retries and history. They are built for engineering teams with servers. Airflow does not run on Windows. Prefect could run the owner's jobs, but it is a large install with its own concepts and screens.
- **A projected timeline** was not found in any open-source scheduler. Commercial schedulers have it (Control-M "Forecast"; HCL Workload Automation averages earlier runs).
- **Small Python schedulers with a web page** exist (Plombery, ndscheduler). They run Python functions on a timer and do nothing more.

cats-eye's place is narrow on purpose: one locked-down PC, existing scripts run unchanged, setup without code, and a forecast of the day.

## 3. Goals, non-goals and anti-goals

### Goals

1. Start jobs by four kinds of rule: at a time, on a repeat, after another job, and under two conditions (take turns on a shared thing; wait for a check to pass).
2. Let a job answer "not yet, try again later", separate from success and failure.
3. Retry failed jobs, stop jobs that run too long, and catch up on jobs missed while cats-eye was down.
4. Keep a history of every run: result, start, end and duration.
5. Show today as a live timeline: what ran, what is running, what is planned, and when each should finish, estimated from past runs.
6. Let the owner change the schedule from the dashboard, including by dragging a job on the timeline, with no admin rights.
7. Send an email when a job fails, does not start, or when cats-eye itself was down.
8. Run SQL as a job: paste a query and save the result as a CSV file in a chosen folder.
9. Be safe to publish: a general tool with nothing from any organization in the repository.

### Non-goals

- More than one machine, or jobs spread across machines.
- More than one user, logins or roles.
- Passing data between jobs. Jobs only start, stop and report a result.
- Built-in FTP or SFTP. A script that says "not yet" covers it (section 6).
- Emailing data or exported files.
- Cron expressions.
- Docker, a Windows service, or a packaged `.exe`.
- A React front end. It may be tried later as a side experiment on one screen.
- Telling you the PC itself is off. Nothing on the PC can do that.

### Anti-goals

Any of these would make cats-eye a failure even if it otherwise works:

- A job silently does not run and nobody is told.
- Daily use needs admin rights.
- It needs an unsigned executable, or anything the PC's security rules block.
- Job output or query results leave the PC, for example inside an alert email.
- A fault in the dashboard stops a job from running.
- A daylight-saving change moves a job's start time.
- Defining a job needs code.
- A password sits in a plain file, the database or the repository.
- The timeline shows a plan the scheduler would not follow.

## 4. Constraints

These come from the owner's target PC and from the plan to publish.

| Constraint | Consequence |
|---|---|
| The PC's security rules block unsigned executables, including the small launcher programs that `pip` creates. Every blocked attempt is reported to IT. | Everything starts as `python -m cats_eye ...` through the virtual environment's own `python.exe`, which is signed. cats-eye declares no launcher scripts of its own. |
| No admin rights day to day. One elevated setup step is acceptable. | Jobs, rules and schedule changes live in cats-eye's own database. Only the keep-alive task needs an elevated window, once. |
| Nothing can connect in to the PC. The owner sees it only over remote desktop. | The dashboard listens on the PC itself only. Alerts go out by email. |
| The PC can restart with nobody logged in. | cats-eye must start at boot with no desktop session. A tray icon can only ever be an extra. |
| Outbound mail to common mail servers on port 587 works. | Alerts use ordinary mail-server settings. |
| The owner develops on a Mac. | The core must run on macOS too. Only the keep-alive setup is Windows-specific at first. |
| The repository will be public. | No organization's job names, servers, tables or paths. Examples in the code and docs are made up. A user's own jobs live only in their local data folder. |

## 5. Approaches considered

### 5.1 What cats-eye is to Task Scheduler

| Approach | What it means | Trade-off |
|---|---|---|
| Show only | A dashboard reads Task Scheduler and displays it. | Least to build. Waiting and retries would have to be written into every project. On the target PC the owner's account can only read tasks, so an on/off button would need admin, and Windows keeps about 5 days of task history for the whole machine. |
| Task Scheduler is the clock, cats-eye runs the job | Each task calls cats-eye at its time. | Survives cats-eye being down. Cannot do "after that job ends" or a projected timeline, and every schedule change still needs admin and the password. |
| **cats-eye is the scheduler** | cats-eye decides every start. Task Scheduler only keeps it alive. | Nothing runs while cats-eye is down, so it needs a keep-alive and catch-up. Schedule changes need no admin, chains work, and the timeline can be trusted. |

**Owner's decision:** cats-eye is the scheduler. The reason is that "start B when A ends", quick schedule changes and a projected day all need cats-eye to own the timing.

### 5.2 How the app is split

| Approach | What it means | Trade-off |
|---|---|---|
| One program | Scheduler and dashboard in one process. | Simplest. Any restart stops both, and a run's result is lost if the process dies mid-run. |
| **Three parts around one database** | A scheduler, a runner for each run, and a dashboard (section 7). | Each part can restart without hurting the others. More pieces to keep alive. |
| Build on Prefect | Prefect supplies scheduling, history and screens. | Least scheduler code. Heavy install; its screens and terms are not ours to reshape; its upgrades could break us. |

**Owner's decision:** three parts around one database.

### 5.3 What the dashboard is built with

| Approach | Trade-off |
|---|---|
| **Pages made in Python, with a little plain JavaScript** | Small install, `pip` only, no build step. Gives the exact layout of the prototypes. Live updates and drag-and-drop both work, as the prototypes showed. |
| Streamlit | Fast for tables and forms. It reruns the page's script on every click, which fights a live timeline, and the look would be Streamlit's. |
| React with a Python back end | Smoothest interactions on a large app. Needs a second language and toolchain that the owner cannot read yet. On a dashboard this size the gain is small. |

**Owner's decision:** pages made in Python with a little plain JavaScript.

## 6. The model

### 6.1 Jobs

A job is one thing to run, with its rules. A job has:

| Part | Meaning |
|---|---|
| Name | Unique. Shown everywhere. |
| On or off | Off means cats-eye never starts it by itself. It can still be run by hand. |
| What it runs | A command line and the folder to run it in. The job gets the same environment cats-eye itself runs with, plus any plain values set on the job. Stage 3 adds values taken from the password store, and a second kind of job: a SQL query saved to a CSV file. |
| Start rule | Exactly one of the rules in 6.2, or none (run by hand only). |
| Shares | Zero or more shared things (6.3). |
| Waits for | Zero or one check (6.4). |
| "Not yet" codes | Exit codes that mean "nothing to do yet" (6.5). Empty by default. |
| If it fails | How many times to try again, and how long to wait between tries. Default: no retries. |
| Too long | A time limit. When it is reached the run is stopped. Default: none. |
| If missed | How long after its time a missed run may still start (6.8). Default: 4 hours. |
| Late start | How long after its due time the job may still be waiting before an alert is sent. Default: 1 hour. The job keeps waiting after the alert. |
| Email me | Which events send an alert for this job (section 10). |
| Usual length | Worked out from history (section 8). The owner can give an estimate to use until there is history. |

A job succeeds when its command exits with code 0. Any other code is a failure, unless it is one of the job's "not yet" codes.

**Due time.** A run's due time is the moment it should start. For a job that starts at a time or on a repeat, it is that clock time. For a job that starts after another job, it is the moment that job's run ended.

### 6.2 Start rules

| Rule | Example | Notes |
|---|---|---|
| At a time | 7:00 AM on weekdays | One or more times of day, on chosen days of the week. Times are the PC's local clock time (section 8). |
| On a repeat | every 6 hours | An interval in minutes or hours, counted from a time of day (midnight unless the owner sets another) and starting again each day. "Every 6 hours" means 12:00 AM, 6:00 AM, 12:00 PM and 6:00 PM. Option: "until it succeeds, then switch itself off". |
| After another job | after "Warehouse build" | Starts when that job's run ends. Option: "only if it succeeded" (default) or "either way". |

Jobs that start after another job form chains. A chain may not loop back on itself; cats-eye refuses to save one that does. What a following job does for each way the earlier run can end is in 6.9.

**One run at a time.** If a job comes due while its earlier run is still waiting, running or trying again, the new start is dropped and recorded as skipped, with that reason. No email is sent for it.

**Turned back on.** A job that is turned on again first runs at its next due time.

**Turned off.** Off turns off the job's schedule, not what the owner starts by hand; Stop ends what is going (owner's decision, 2026-12-17). The job's runs waiting for a check or a turn are skipped. A run going finishes its try and gets no more tries: it ends failed if that try fails, or at once if it was waiting to try again (or, that wait over, for its turn), and it is not run again if interrupted. The jobs after it do not start. Whether they follow a run is settled when the run ends, by the job as it is then. A run started with Run now is left alone.

### 6.3 Shared things

A shared thing is a name, such as "BI token", for something only one job may use at a time. Jobs that list the same shared thing never overlap. A job that is due while the thing is in use waits its turn. Turns are given in order of due time; ties go to the job name.

A shared thing is held only while a job is actually running. It is released during the wait between retries.

### 6.4 Checks

A check is a question that must be answered "yes" before the job starts. cats-eye asks again every few minutes.

| Kind | Passes when | Stage |
|---|---|---|
| Command | The command exits with code 0. Any other code means "not yet". | 1 |
| SQL | The first value of the first row is not empty, not zero and not NULL. No rows means "not yet". | 3 |

A check has three settings: how often to ask (default every 5 minutes), how long to keep asking (default 45 minutes), and what to do when that time is up: run the job anyway, or skip it and send an alert.

The check is asked first. Only when it passes does the job take its turn for any shared thing, so a job waiting on a check never blocks other jobs.

A check is for work cats-eye does not run. When cats-eye runs the earlier job itself, use "after another job".

### 6.5 "Not yet"

A job can end with a "not yet" code. This is neither success nor failure. It sends no alert, uses no retry, and does not start the jobs after it.

With a repeat rule this makes any script a watcher. Example: a download script exits 75 while a vendor's file has not been posted. Set the job to repeat every 6 hours, with 75 as its "not yet" code and "until it succeeds, then switch itself off". The loading job starts after it. The first time the download succeeds, the load runs and the watcher switches itself off until the owner turns it on for the next cycle.

### 6.6 What a run can be

| State | Meaning |
|---|---|
| Planned | Due later today. |
| Waiting for a check | Due, and the check has not passed. |
| Waiting its turn | Due, and a shared thing is in use. |
| Running | Started and not finished. |
| Trying again | A try failed and another is coming. |
| Succeeded | Exit code 0. |
| Not yet | Ended with a "not yet" code. |
| Failed | Failed and no tries are left. |
| Timed out | Reached its time limit and was stopped. |
| Stopped | Stopped by the owner. |
| Skipped | Skipped by the owner, or its check ran out of time with "skip", or the job before it failed. |
| Missed | cats-eye was not running at its time, and the catch-up time passed. |
| Interrupted | The PC restarted or the runner died mid-run. The result is unknown. |

A run keeps every try: start, end, exit code and where its output is.

### 6.7 Changes for one day

Three changes apply to one day only and then expire:

- **Skip the next run.** Refused for a job that is off.
- **Move today's run** to another time.
- **Run now.** The job runs outside its schedule. It still waits its turn for anything it shares. It does not start the jobs after it unless the owner ticks "then run the jobs that start after it". Turning the job off does not drop it.

"Run again after a failure, with the jobs that wait on it" is Run now with that box ticked, offered on a failed run.

A change to the standing rules is a separate action and lasts until changed again.

### 6.8 Missed and interrupted runs

- **Missed.** When the scheduler starts, it looks for runs whose due time passed while it was down. For each job it considers only the latest one. If that run is still inside the job's catch-up time, it starts now, under the usual conditions. Every other one is marked missed. One email lists everything that was missed or is starting late (section 10).
- **Interrupted.** A run whose runner has vanished is marked interrupted and an alert is sent. It is not run again by itself, because the job may have half-finished. A job can opt in to "run again if interrupted", except for a run of the schedule's whose job is off (6.2).
- **Stopped and timed out.** The whole process tree is ended, not only the first process. Neither is retried.
- **The jobs after it** follow the table in 6.9.

### 6.9 What the jobs after it do

When a job's run ends, each job set to start after it does one of three things: it starts, it is skipped for the day, or it keeps waiting.

| The earlier run ends as | Job set to "only if it succeeded" | Job set to "either way" |
|---|---|---|
| Succeeded | starts | starts |
| Failed, or timed out | skipped | starts |
| Skipped or missed | skipped | starts, at the moment the earlier run is marked |
| Stopped by the owner, or interrupted | skipped | skipped |
| Not yet | keeps waiting | keeps waiting |

- **"Either way" means the result does not matter.** It does not override the owner stopping a run, and it does not continue past a run whose result is unknown.
- **A job skipped here gets a skipped run**, with the reason, so it shows in history and on the timeline. Its own following jobs are then handled by the "Skipped or missed" row.
- **An alert about the earlier run** says how many jobs after it did not run.
- **A job that follows a switched-off job** does not start by itself. This holds too for a run that was going when its job was turned off. The dashboard shows "waits for a job that is off", and warns when the owner switches off a job that others follow.
- **A run started with Run now** follows 6.7 instead. The jobs after it start only if the owner ticked the box. Otherwise they are left alone, not skipped.

## 7. How it runs

```
                 Task Scheduler (one task, set up once)
                        | at startup and every 5 minutes
                        v
                    keeper  -- starts whichever part is not alive, then exits
                   /        \
          scheduler          dashboard  <---- browser on the same PC
          (always on)        (always on)
              |  starts            |
              v                    |
     runner (one per run)          |
              |                    |
              v                    v
        +-------------------------------+
        |  one local database + run     |
        |  output files, in the user's  |
        |  own data folder              |
        +-------------------------------+
```

| Part | Started as | What it does |
|---|---|---|
| Scheduler | `python -m cats_eye scheduler` | Decides when each job starts. Asks checks. Gives turns on shared things. Starts a runner for each run. Carries out requests written by the dashboard or the command line. Sends alerts. Writes a heartbeat. |
| Runner | `python -m cats_eye run <run>` | One per run, started detached so it outlives the scheduler. Starts the command, saves its output to a file, enforces the time limit, records the result and writes a heartbeat. Stops the whole process tree when asked. |
| Dashboard | `python -m cats_eye dashboard` | A web page on the PC itself. It only reads the database and writes requests into it. It never starts a job directly. |
| Keeper | `python -m cats_eye keeper` | Run by Task Scheduler. Writes its own heartbeat, starts the scheduler or dashboard if theirs is stale, then exits. Emails if it cannot start the scheduler. |

**The database** is one SQLite file. It holds jobs and their rules, shared things, runs and tries, one-day changes, requests, settings, heartbeats and the alerts already sent. Passwords are never in it (section 11).

**Requests.** The dashboard and the command line change things by writing a request, such as "run this job now" or "stop that run". The scheduler picks requests up within about a second and marks each done or refused, with the reason.

**The keep-alive task** is the only Task Scheduler entry. It runs whether or not anyone is logged on, as the account that owns the jobs, and its start time is stored as local clock time with no UTC offset. It is registered once from an elevated window, which on some PCs belongs to a different admin account. So `python -m cats_eye setup`, run as the job account, prints a ready-to-paste command that names the account, the full path of `python.exe` and the data folder. The command never relies on the window it is pasted into.

**The keep-alive is watched too.** A task can exist and still stop firing, for example after the account's password changes or IT disables it. cats-eye would then run until the next restart and never come back. The keeper writes a heartbeat each time it runs. If the scheduler sees none for 20 minutes, it sends an alert and the dashboard shows a banner.

**What happens when something breaks:**

| Event | Result |
|---|---|
| Dashboard dies | Jobs are unaffected. The keeper restarts it. |
| Scheduler dies while a job runs | The runner finishes and records the result. The keeper restarts the scheduler, which picks up where things stand. |
| Scheduler was down past a job's time | Catch-up or missed, as in 6.8. The scheduler sends one email saying how long it was down and what was missed or is starting late. |
| PC restarts mid-run | The run is marked interrupted and an alert is sent. |
| The keeper cannot start the scheduler | The keeper sends the alert itself. |
| The keep-alive task is missing or has stopped firing | The scheduler sends one email, the dashboard shows a banner, and `python -m cats_eye doctor` reports it. |

## 8. Time and forecasts

### Time

- Every job time is the PC's **local clock time**. "8:45 AM" means 8:45 on the wall clock all year.
- Moments are stored in UTC and shown in local time.
- On the day clocks go forward, a time that does not exist runs at the next minute that does. On the day clocks go back, a time that happens twice runs once, the first time.
- Tests cover both changes, in a northern and a southern time zone.

### Forecasts

- A job's **usual length** is the middle value (median) of its last 10 successful runs. Until it has one, the owner's estimate is used. With neither, the timeline says "no estimate yet".
- A running job's expected end is its start plus its usual length. Once it runs past that, the expected end keeps moving just ahead of now and the timeline says "running longer than usual".
- The **plan for the rest of the day** is worked out by playing the rules forward from the current state: due times, chains, turns on shared things and usual lengths.
- **One set of rule code.** The plan must be produced by the same code the scheduler uses to decide real starts, run against a copy of the state. This is what keeps the timeline honest.
- A check's result cannot be forecast. A job waiting on a check is planned at its due time and shown as "waiting for a check" once it is due.

## 9. The dashboard

### Home screen

**Owner's decision:** timeline first. The day's timeline is on top and the job list is underneath, on one page.

```
+--------------------------------------------------------------------------+
| (eye) cats-eye   1 running, 1 held, all done by about 10:04   [Light|Dark]|
+--------------------------------------------------------------------------+
| Today  [5 AM to 1 PM] [Whole day]                    [< Mon] [Today]     |
|                    5    6    7    8    9   |10   11   12    1            |
| Warehouse build      [=====] done 5:30-6:12|                             |
| Dashboard refresh                 ..[####//|//] running, ends about 10:02|
| Weekly publish                            .|....[ ] held, starts 10:02   |
| Vendor download        <> not yet          |              <>             |
| Vendor load          waits for Vendor download                           |
|                                            ^ now                         |
+--------------------------------------------------------------------------+
| Jobs: name, usual length, last 5 days, on/off, Run now                   |
+--------------------------------------------------------------------------+
```

- **What the timeline draws:** done, failed, running, the expected rest of a running job, planned, waiting, and "looked, not yet". Every state has a shape or symbol and a word, never colour alone.
- **The eye** in the header is green when every job passed, amber while one runs or waits, and red when one has failed.
- **Earlier days.** The same view shows any past day, with what really happened. The owner asked for the last 5 days; runs are kept for 90 days (designer's call).
- **Click a job** and the lower half becomes that job: today's changes on the left, its standing rules in the middle, its recent runs on the right. The timeline stays on top.

### Controls

**Owner's decision:** all seven.

1. Run now.
2. Skip the next run.
3. Move today's run only.
4. Change the regular time or rules.
5. Turn a job off until turned back on.
6. Stop a running job.
7. Run again after a failure, with the jobs that wait on it.

### Live updates

**Owner's decision:** the timeline updates without reloading the page.

- The browser moves the "now" line and the running bar by itself, from its own clock.
- Every few seconds it asks the dashboard for the latest state and changes only what changed. A change shows within about 3 seconds.
- An update never disturbs an open job pane or a drag in progress.
- If the dashboard is restarting, the page says so and catches up.

### Dragging

**Owner's decision:** a job can be dragged to a new time on the timeline.

- Only a run that is still to come and starts at a set time can be dragged.
- Times snap to 5 minutes and cannot go into the past.
- While dragging, the rest of the day redraws as a preview: jobs that start after it move with it, and a job that shares something still waits its turn. The preview comes from the Python forecast, not from logic copied into the browser.
- On letting go, cats-eye asks: just today, or from now on.
- A finished, running or following job says why it cannot move.
- Every drag has a button that does the same thing.

### Themes

**Owner's decision:** a light theme and a dark theme, with a switch. The default follows the system setting. The page should also tell the Dark Reader browser extension to leave it alone, because that extension recolours a page that is already dark (section 15).

### Other screens

- **Add or edit a job:** a form with the parts in 6.1, in plain sentences.
- **Run output:** the saved output of one run.
- **Settings:** mail settings with a "send a test" button, shared things, the theme, and the state of the keep-alive.

### Reference prototypes

Three prototypes that the owner tried and approved are in `docs/design/prototypes/`, with made-up job names. They are the reference for layout and behaviour. Colours and spacing in them are rough and can be refined.

| File | What it settles |
|---|---|
| `home-and-job-pane.html` | The home screen with one job selected: the timeline, the three columns of the job pane and both themes. Static. |
| `drag.html` | Dragging: what can move, snapping, the preview, the question on letting go, and the reasons a job cannot move. |
| `live-updates.html` | How each state looks and changes over a morning: running, longer than usual, held, failed, trying again and done, with the eye and the header. |

In `drag.html` and `live-updates.html` the browser works out the plan, only to keep each file self-contained. In cats-eye the plan comes from Python (section 8). The job list under the timeline, the forms, run output and settings have no prototype; they follow the descriptions in this section.

## 10. Alerts

**Owner's decision:** alerts go by email, through a Gmail account with an app password at first.

- **Sending** uses ordinary mail-server settings (server, port, user, password, sender, recipients), so any mail provider works. Gmail with an app password is the tested default. Signing in with Google was rejected: it needs a Google Cloud project whose authorization expires every 7 days in testing mode.
- **An email is sent when:**
  - a job fails with no tries left, or times out;
  - a run is interrupted;
  - a job is still waiting when its late-start time passes (6.1);
  - a check runs out of time and the job is skipped;
  - the scheduler was down: one email with how long, what was missed and what is starting late;
  - the keeper cannot start the scheduler;
  - the keep-alive has stopped checking in (section 7).
- **An email contains** the job name, what happened, when, and the exit code. It never contains job output or data.
- One email per event. The same event is not sent twice for one run.
- If sending fails, the dashboard shows a banner and the scheduler tries again later.

## 11. Security and privacy

A local web page that can run commands must be protected, even on a single-user PC. A web page open in the same browser could otherwise make the dashboard run something.

- The dashboard listens on `127.0.0.1` only.
- It refuses any request whose Host header is not the local address.
- Every request that changes something must carry a secret token issued to the page, and must come from the dashboard's own pages.
- It sends no headers that let other sites read its answers.
- There is no login. The PC's own sign-in is the gate. On a PC where several people are signed in at once, another local user could reach the page; that case is out of scope and the README must say so.

Secrets and data:

- Passwords (mail, and database connections in stage 3) are kept in the operating system's own password store: Windows Credential Manager, or the Keychain on a Mac. They are never in the database, a jobs file, a log or an email.
- Stage 1 stores one secret, the mail password, set from the command line. Jobs get their own secrets the way they do today, from their own settings files or the account's environment.
- From stage 3, a job can refer to a stored secret by name, and cats-eye hands it to the job as an environment value when the job starts. Stored secrets are added and removed on the settings screen.
- Run output may contain sensitive data. It stays in the user's data folder and is removed after 30 days (designer's call).
- A SQL export writes its rows only to the file the owner chose. cats-eye does not keep or show them.

## 12. Build stages

Each stage is usable when it is done.

### Stage 1: the engine

The database, the scheduler, the runner, the keeper and its setup command. Start rules (at a time, on a repeat, after another job). Shared things. Command checks. "Not yet". Retries, time limits, missed and interrupted runs, one-day changes. The forecast. Email alerts. A command line:

- load and save all jobs as one text file;
- show today's plan and each job's state;
- run now, stop, skip, move, turn on and off;
- set and test the mail settings;
- `doctor`, which checks the things that commonly go wrong on a locked-down PC.

**Done when:** the owner's real jobs, including one chain and one pair that share something, run from cats-eye on the target PC with no Task Scheduler task except the keep-alive; a forced failure sends an email; and jobs resume after a restart with nobody logged in.

### Stage 2: the dashboard

The home screen with the live timeline and earlier days, the job list, the job pane with all seven controls, the add and edit forms, run output, settings, and both themes. Dragging is the last step.

**Done when:** everything in stage 1's command line can be done from the dashboard, and the timeline matches what the scheduler does.

### Stage 3: SQL

Saved database connections, the SQL check, and the SQL-to-CSV job: a pasted query, a connection, a folder and a file name that can include the date. Also stored secrets that a job can refer to by name.

**Done when:** a pasted query is saved as a CSV file on a schedule, and a job waits on a SQL check.

### Stage 4: release

An optional tray icon for a logged-in session, the README and a setup guide, a licence, and publishing.

### Later, not planned

A React version of the timeline as an experiment. A helper that copies an existing Task Scheduler task into cats-eye. Instant updates pushed from Python. A built-in "file has arrived" check. An alert for a job running far longer than usual. Keep-alive setup for macOS and Linux.

## 13. Technology

All of these are designer's calls unless marked.

| Choice | Why |
|---|---|
| Python 3.12 or newer | The target PC has 3.13. |
| SQLite, through Python's own `sqlite3` | No database to install. One file. Several processes can read while one writes. |
| Flask for pages, served by Waitress | Flask is small and easy to read. Waitress is a pure-Python web server that runs on Windows and is started from Python code, so no launcher is needed. Checked against Waitress's current documentation. |
| Plain JavaScript and HTML or SVG for the timeline | No build step and no Node. Owner's decision (5.3). |
| `keyring` for passwords | It uses Windows Credential Manager and the macOS Keychain. Its Windows reads never show a prompt, so they work with nobody logged on. Checked against its source. |
| SQLAlchemy for stage 3 connections | One way to reach many databases. The user installs the driver for their own database. |
| pytest, ruff and pyright | The owner's existing checks. |
| No launcher scripts | `pip` launchers are unsigned and blocked on the target PC. cats-eye is always started as `python -m cats_eye`. |

The data folder is `%LOCALAPPDATA%\cats-eye` on Windows and `~/Library/Application Support/cats-eye` on a Mac. An environment value, `CATS_EYE_HOME`, overrides it.

A jobs file looks roughly like this. The shape is an illustration, not a final format:

```toml
[shared.bi-token]

[jobs.warehouse-build]
name = "Warehouse build"
command = "python build_warehouse.py"
folder = 'C:\work\warehouse'
start = { at = ["05:30"], days = ["mon", "tue", "wed", "thu", "fri"] }
too_long = "2h"

[jobs.dashboard-refresh]
name = "Dashboard refresh"
command = "python -m refresh"
folder = 'C:\work\dashboards'
start = { at = ["08:45"] }
shares = ["bi-token"]
waits_for = { command = "python check_server_build.py", every = "5m", up_to = "45m", then = "run" }
if_fails = { tries = 1, wait = "5m" }

[jobs.vendor-download]
name = "Vendor download"
command = "python download_return_file.py"
folder = 'C:\work\vendor'
start = { every = "6h", until_success = true }
not_yet = [75]

[jobs.vendor-load]
name = "Vendor load"
command = "python load_return_file.py"
folder = 'C:\work\vendor'
start = { after = "vendor-download", only_if = "succeeded" }
```

## 14. Testing

- **Rules and forecasts** are plain functions with a clock that tests control. They get table-style tests, including both daylight-saving changes.
- **The runner** is tested with tiny scripts: exit codes, "not yet", a time limit, and stopping a process that started other processes. These run on both macOS and Windows.
- **Restarts** are tested: the scheduler is killed while a run is in progress and must recover the result.
- **The dashboard** gets tests of its data answers, its request protections, and a few scripted browser tests of the timeline and of dragging.
- **The target PC.** `doctor` lets the owner confirm the Windows-only parts on the real machine.

## 15. To confirm while building

These are expected to work but have not been tried on the target PC:

1. Reading Windows Credential Manager from a Task Scheduler session with a stored password and nobody logged on.
2. Ending a whole process tree on Windows without any unsigned helper.
3. Starting a runner so that it outlives the scheduler on Windows.
4. Three processes sharing one SQLite file on a local disk.
5. The marker that tells the Dark Reader extension to skip a page.

Left to the builder: the table layout, the default port, the exact wording of forms, and the final shape of the jobs file.

## 16. Who decided what

**Owner's decisions**

- A personal project, to be published; nothing from any organization in the repository.
- The name cats-eye; the Python module is `cats_eye`.
- cats-eye is the scheduler and replaces Task Scheduler for its jobs.
- The start rules, shared things, checks, retries, history and the projected timeline.
- SQL-to-CSV as a job; exports are never emailed.
- No built-in FTP for now: a script's "not yet" answer does that work.
- Email alerts through Gmail with an app password, with the rules in section 10.
- Four build stages in the order of section 12.
- Timeline-first home screen; the job pane; all seven controls.
- Live updates, dragging, and light and dark themes.
- Three parts around one database.
- Pages made in Python with a little plain JavaScript.

**Designer's calls, for the owner to confirm**

- One Task Scheduler task keeps cats-eye alive; cats-eye catches up on what it missed.
- "Until it succeeds, then switch itself off" for repeating watchers (6.5).
- Run now does not start the following jobs unless a box is ticked (6.7).
- A shared thing is released between retries; turns go in order of due time (6.3).
- A check is asked before a job takes its turn; defaults of every 5 minutes for 45 minutes (6.4).
- Catch-up within 4 hours; interrupted runs are not run again unless the job opts in; timed-out runs are not retried (6.8).
- The daylight-saving rules in section 8.
- Usual length is the median of the last 10 successful runs.
- Runs kept 90 days and run output 30 days.
- No login; the protections in section 11.
- The command line and the jobs file in stage 1, before any dashboard exists.
- Flask, Waitress, SQLite, `keyring` and SQLAlchemy.
- The core runs on macOS for development; keep-alive is Windows-only at first.
- What the jobs after a run do for each way it can end (6.9).
- A repeat is counted from a time of day, and a job never overlaps its own earlier run (6.2).
- A late-start alert 1 hour after the due time, by default (6.1).
- One catch-up run per job and one summary email after cats-eye was down (6.8).
- The scheduler emails when the keep-alive stops checking in, and `setup` prints a command with every value named (section 7).
- Secrets for jobs wait for stage 3; stage 1 stores only the mail password (section 11).
- Clean copies of three prototypes are the reference for stage 2 (section 9).
