# cats-eye

A small job scheduler for one PC. It runs your scripts and SQL exports by the rules you set, and shows the day as a timeline: what ran, what is running, what comes next and when each job should finish.

![The home page: a timeline of the day with five jobs, and the list of jobs below it](https://raw.githubusercontent.com/hoonywise/cats-eye/main/docs/images/dashboard.png)

The jobs in the picture are made up.

cats-eye is made for locked-down Windows PCs, where unsigned programs are blocked and changing a scheduled task needs admin rights. It also runs on macOS, without the keep-alive and the tray icon.

**Status:** version 0.1.0, a beta. The jobs file and the commands may still change. The known issues are in [docs/deferred.md](https://github.com/hoonywise/cats-eye/blob/main/docs/deferred.md).

## Why it exists

Windows Task Scheduler is the usual way to run daily jobs on a PC. It falls short when the jobs depend on each other:

- It has no simple way to start one job when another ends. You guess how long the first one takes and leave a gap.
- It cannot make two jobs take turns when both need something only one may use at a time, such as a sign-in token.
- It cannot wait until work done elsewhere is finished, such as a nightly build on a server.
- It does not tell you when today's jobs will finish.
- On a managed PC, changing a task needs admin rights, and often your password again.
- When a task stops starting, for example after a password change, nobody is told.

cats-eye needs only one task in Task Scheduler: the one that starts cats-eye again when it is not running.

## What it does

- **Start rules.** A job starts at set times on the days you choose, on a repeat such as every 6 hours, after another job, or only by hand. Times follow the PC's clock, also when daylight saving changes.
- **"Not yet".** A script can answer "not yet, try again later" with an exit code you choose. That is neither a success nor a failure. No alert is sent, and the jobs after it do not start.
- **Until it succeeds.** A repeating job can switch itself off after its first success, until you turn it on again. A success from "Run now" counts only if you also ticked "then run the jobs that start after it".
- **Retries and time limits.** A failed job can be tried again after a wait. A job that runs too long is stopped, together with everything it started.
- **Shared things.** Jobs that use the same thing, such as a sign-in token, take turns.
- **Checks.** A job can wait until a command or a SQL query says that the work it needs is ready.
- **The timeline.** cats-eye learns from past runs how long each job takes, and plans the rest of the day from that. You can drag a run that starts at a set time to another time, just for today or from now on.
- **Email alerts.** You get an email when a job fails, is interrupted, is still waiting long after its time, or is skipped because its check did not pass. You also get one after cats-eye itself was down.
- **SQL exports.** A job can save the rows of a query as a CSV file. It works with Oracle, PostgreSQL, MySQL, SQLite and other databases that SQLAlchemy can reach. You install the driver for your database yourself; SQLite needs none.
- **Stored secrets.** cats-eye can keep a password or a token in the PC's password store, and give it to a job as an environment variable when the job starts.
- **A tray icon** (Windows, optional). An eye by the clock is green when nothing needs attention, amber when a job is running or waiting, and red when something needs attention.

## Install and quick start on Windows

You need Python 3.12 or newer from [python.org](https://www.python.org/downloads/windows/). Installing it for yourself normally needs no admin rights. You need an administrator once, in step 3.

Every command here starts Python itself, with `python -m`. The small launcher programs that pip makes, such as `pip.exe`, are unsigned, and locked-down PCs often block them.

### Step 1: install cats-eye

Make a folder for it outside OneDrive, such as `C:\Users\pat\cats-eye`. Open the folder in File Explorer, click the address bar, type `powershell` and press Enter. A PowerShell window opens in that folder. Type the commands of all the steps there.

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install cats-eye
```

The first command makes `.venv`, a Python environment for cats-eye alone. If Windows does not find `python`, or finds one older than 3.12, type `py` in its place there. You do not have to activate the environment.

### Step 2: check the PC

```powershell
.\.venv\Scripts\python -m cats_eye doctor
```

This looks for the things that commonly go wrong on a locked-down PC. The first five lines should say `ok`: Python, Python signature, Data folder, Database and Time zone.

Some lines further down say `FAIL` or `WARN` now, and that is expected. The scheduler, the dashboard, the keep-alive and mail are not set up yet, there are no jobs, and the password store is checked fully only once the scheduler runs.

Where a message from cats-eye says `python -m cats_eye`, type `.\.venv\Scripts\python -m cats_eye`. Plain `python` does not know cats-eye.

### Step 3: set up the keep-alive

The keep-alive is the one task in Task Scheduler. It looks every 5 minutes, and when the PC starts, whether cats-eye is running, and starts it if not.

```powershell
.\.venv\Scripts\python -m cats_eye setup
```

This command changes nothing. It prints a block of PowerShell for you to use:

1. Copy the whole block.
2. Open a second PowerShell window with "Run as administrator".
3. Paste the block there and press Enter.
4. Type the password of the Windows account it names. That is your own account, the one the jobs will run as. Windows needs the password to run them when nobody is signed in.

cats-eye does not start at once. The keep-alive starts the scheduler and the dashboard at the next 5-minute mark, such as 10:05 or 10:10. A minute after that, run `doctor` again. The lines about the scheduler, the dashboard and the keep-alive should now say `ok`.

**No administrator at hand?** You can still try cats-eye. Open two more windows in the cats-eye folder, as in step 1, and run one of these in each. Keep the first window for the later steps. The two print nothing while all is well, and cats-eye runs until you close them.

```powershell
.\.venv\Scripts\python -m cats_eye scheduler
```

```powershell
.\.venv\Scripts\python -m cats_eye dashboard
```

### Step 4: open the dashboard

Open `http://127.0.0.1:2287` in a browser on the same PC.

- Click "Settings" and fill in "Mail", so cats-eye can tell you when something goes wrong. "Send a test" sends one email with the saved settings.
- Click "+ Add job" on the home page to add your first job.

If another program already uses port 2287, the dashboard cannot start. Choose another number:

```powershell
.\.venv\Scripts\python -m cats_eye port 2300
```

The keep-alive starts the dashboard there within 5 minutes. Without the keep-alive, run the `dashboard` command of step 3 again. Then open `http://127.0.0.1:2300`.

### Step 5: show the tray icon, if you like

```powershell
.\.venv\Scripts\python -m cats_eye tray on
```

The icon shows now and at each sign-in. Double-click it to open the dashboard. `tray off` in place of `tray on` undoes this.

## Jobs in a file

You can add and change every job in the dashboard. You can also write jobs in a text file and load it. These are the jobs in the picture:

```toml
[shared.bi-token]

[jobs.warehouse-build]
name = "Warehouse build"
command = 'C:\work\.venv\Scripts\python.exe build.py'
folder = 'C:\work\warehouse'
start = { at = ["05:30"], days = ["mon", "tue", "wed", "thu", "fri"] }
too_long = "2h"

[jobs.dashboard-refresh]
name = "Dashboard refresh"
command = 'C:\work\.venv\Scripts\python.exe refresh.py'
folder = 'C:\work\dashboards'
start = { at = ["08:45"] }
shares = ["bi-token"]
if_fails = { tries = 1, wait = "5m" }

[jobs.weekly-publish]
name = "Weekly publish"
command = 'C:\work\.venv\Scripts\python.exe publish.py'
folder = 'C:\work\dashboards'
start = { at = ["09:00"], days = ["fri"] }
shares = ["bi-token"]

[jobs.vendor-download]
name = "Vendor download"
command = 'C:\work\.venv\Scripts\python.exe download.py'
folder = 'C:\work\vendor'
start = { every = "12h", from = "06:00", until_success = true }
not_yet = [75]

[jobs.vendor-load]
name = "Vendor load"
command = 'C:\work\.venv\Scripts\python.exe load.py'
folder = 'C:\work\vendor'
start = { after = "vendor-download" }
```

- "Dashboard refresh" and "Weekly publish" share `bi-token`, so they never run at the same time.
- `download.py` ends with exit code 75 while the vendor's file is not there. cats-eye reads that as "not yet" and runs it again at its next time.
- Once the download succeeds, "Vendor load" starts. The download then stays off until you turn it on for the next file.

Change the `C:\work\...` folders and commands to your own first, or the jobs will start at their times, fail and send you email. Save the file as `jobs.toml` in the cats-eye folder and load it:

```powershell
.\.venv\Scripts\python -m cats_eye jobs load jobs.toml
```

The file replaces all jobs and shared things: what is not in it is removed. If that would undo a change you made to a job in the dashboard, nothing is loaded, and the command says what you can do. It does not ask about shared things you changed on the Settings page, or about a job you only turned on or off: a file that says `on = false` turns that job off again. To write the jobs you have now to a new file, use `jobs save` and a file name in place of `jobs load jobs.toml`.

## Security and limits

- **The dashboard is for this PC only.** It listens on 127.0.0.1, so other computers cannot reach it. Every change needs a secret token from the dashboard's own page, so another website in your browser cannot change your jobs.
- **There is no login.** Any program or person on this PC that can open the dashboard can read your jobs, what they printed and the settings. They can also change your jobs, and so run any command as your Windows account, such as one that prints a stored secret. That includes another person signed in at the same time, so a PC where several people are signed in at once is out of scope.
- **Jobs run as your Windows account,** without admin rights.
- **Passwords stay in the PC's password store:** Windows Credential Manager, or the Keychain on a Mac. cats-eye never writes the mail password or a stored secret to its database, a jobs file, a log or an email. A stored secret can also be read from a file of your own, such as `.env`.
- **What a job prints stays on the PC,** in cats-eye's data folder, `%LOCALAPPDATA%\cats-eye`. It is saved as it is, so a job that prints its secret has it there. It is never put in an email. It is removed after 30 days, and the history of runs after 90.
- **Nothing runs while the PC is off or asleep,** and nothing can tell you so until it is back. Then the latest run each job missed still starts, if it is up to 4 hours late. You can change that time for each job.
- **One PC, one person.** cats-eye does not spread jobs over several PCs, and jobs cannot pass data to each other.
- **On macOS** there is no keep-alive and no tray icon. You start the scheduler and the dashboard yourself.

## More

- [The setup guide](https://github.com/hoonywise/cats-eye/blob/main/docs/setup.md): each step in detail, mail, stored secrets, databases, updating and removing cats-eye, and macOS.
- [The design](https://github.com/hoonywise/cats-eye/blob/main/docs/superpowers/specs/2026-12-08-cats-eye-design.md): what cats-eye is meant to do, and why it works the way it does.
- [Known issues](https://github.com/hoonywise/cats-eye/blob/main/docs/deferred.md): bugs and rough edges that are put off.
- [The licence](https://github.com/hoonywise/cats-eye/blob/main/LICENSE): MIT.
