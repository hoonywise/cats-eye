# The cats-eye setup guide

This guide takes you from an empty PC to a working cats-eye, one part at a time. The [README](https://github.com/hoonywise/cats-eye/blob/main/README.md) has the short version and says what cats-eye does.

Do parts 1 to 5 in order. Take the others when you need them.

1. [Install Python](#1-install-python)
2. [Install cats-eye](#2-install-cats-eye)
3. [Check the PC](#3-check-the-pc)
4. [Set up the keep-alive](#4-set-up-the-keep-alive)
5. [Open the dashboard](#5-open-the-dashboard)
6. [Set up mail](#6-set-up-mail)
7. [Add jobs](#7-add-jobs)
8. [Stored secrets](#8-stored-secrets)
9. [Databases](#9-databases)
10. [The tray icon](#10-the-tray-icon)
11. [Update cats-eye](#11-update-cats-eye)
12. [Remove cats-eye](#12-remove-cats-eye)
13. [macOS](#13-macos)
14. [Read doctor's lines](#14-read-doctors-lines)

Parts 1 to 12 are written for Windows. On a Mac, start with [part 13](#13-macos).

**How to type the commands.** Type them in a PowerShell window that is open in your cats-eye folder. Part 2 shows how to open one. Where a message from cats-eye says `python -m cats_eye`, type `.\.venv\Scripts\python -m cats_eye`. To see what a command can take, add `--help` to it:

```powershell
.\.venv\Scripts\python -m cats_eye mail set --help
```

The names, addresses and folders in the examples are made up. Put your own in their place.

## 1. Install Python

You need Python 3.12 or newer. Open PowerShell from the Start menu and see whether you have it:

```powershell
python --version
```

If not, get it from [python.org](https://www.python.org/downloads/windows/). There are two ways, and both work:

- **The Python install manager** is the way python.org recommends now. Open the file you downloaded and click "Install". Then open a new PowerShell window. If the PC has no Python yet, type `python`: this downloads the newest one. Type `exit()` to leave Python again. If the PC has an older Python, type `pymanager install 3.14`.
- **The older installer** is a file for one version of Python. Open it, tick the box that adds Python to PATH, and click "Install Now". It installs Python for you alone, and normally needs no admin rights.

If Windows does not find `python`, or opens the Microsoft Store, try `py` in its place. If that does not work either, click Start, open "Manage app execution aliases", and check that the lines named "Python (default)" are switched on.

**Look at `python --version` again,** in a new PowerShell window. A PC that had an older Python, such as 3.11, may still start that one. That is no harm: part 2 says how to name the new one.

## 2. Install cats-eye

Make a folder for cats-eye outside OneDrive, such as `C:\Users\pat\cats-eye`. Open the folder in File Explorer, click the address bar, type `powershell` and press Enter. A PowerShell window opens in that folder.

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install cats-eye
```

The first command makes the folder `.venv`: a Python environment for cats-eye alone. The second puts cats-eye in it. You do not have to activate the environment.

If `python --version` shows a version older than 3.12, name the new one in the first command, with the number you installed: `py -3.14 -m venv .venv`. With the older Python, the second command refuses to install cats-eye.

See whether it worked:

```powershell
.\.venv\Scripts\python -m cats_eye --version
```

This prints the version, such as `cats-eye 0.1.0`.

**Where your data is.** cats-eye keeps its jobs, settings, history and logs in its data folder, `%LOCALAPPDATA%\cats-eye`. That is not the folder you just made. You can use another data folder by adding `--home` right after `cats_eye`:

```powershell
.\.venv\Scripts\python -m cats_eye --home "D:\cats-eye-data" doctor
```

Then add it to every command, `setup` and `tray on` included. A command without it uses the usual data folder. Choose a folder on a disk of this PC, not in OneDrive.

## 3. Check the PC

```powershell
.\.venv\Scripts\python -m cats_eye doctor
```

`doctor` looks for the things that commonly go wrong on a locked-down PC. Each line starts with `ok`, `WARN` or `FAIL`. The first five should say `ok` now: Python, Python signature, Data folder, Database and Time zone. Some lines below them say `FAIL` or `WARN` until you have done the parts they are about.

Run `doctor` again after each part of this guide. [Part 14](#14-read-doctors-lines) says what each line means and what to do about it. The dashboard shows the same lines: click "Settings", then "Run the checks".

`doctor` puts a test value in the PC's password store, signs in to your mail server and connects to your databases. It sends no email.

## 4. Set up the keep-alive

The keep-alive is one task in Windows Task Scheduler. It looks every 5 minutes, and when the PC starts, whether cats-eye is running, and starts it if not. Making the task needs an administrator, once.

**First, in your own window.** Sign in to Windows as the account that will run the jobs. In your cats-eye folder, run:

```powershell
.\.venv\Scripts\python -m cats_eye setup
```

This changes nothing. It prints a block of PowerShell with your account, your Python and your data folder in it. Do not run `setup` in the administrator's window. If that window belongs to another account, the block would name that account and its data folder instead of yours.

**Then, in an administrator's window:**

1. Copy the whole block.
2. Click Start, type `Windows PowerShell`, right-click it and choose "Run as administrator". Use Windows PowerShell, which is part of Windows, and not PowerShell 7. Windows PowerShell asks for the password in a small window of its own.
3. Paste the block and press Enter. If Windows warns that you are pasting several lines, go on.
4. A small window asks for a password and shows an account. Check that it is your account, then type its Windows password. Type the password itself, not your PIN: Task Scheduler signs in with the password, and a PIN cannot take its place.

Windows may ask for the name and password of an administrator in step 2. That can be another person's account. The task still runs as your account, because the block names it, so you type your own password in step 4.

When it worked, the window shows a line with the task's name, `cats-eye keep-alive`, and then a date and time. If it shows an error about the user name or password, paste the block again and type the password once more.

**Then wait.** The keep-alive starts the scheduler and the dashboard at the next 5-minute mark, such as 10:05 or 10:10. A minute after that, run `doctor` again. The lines about the scheduler, the dashboard and the keep-alive should say `ok`.

### When your Windows password changes

The task keeps the password you gave it. After you change your Windows password, Windows may no longer start the task.

You may not notice at first, because the parts that already run go on. But after the next restart of the PC, nothing would start cats-eye. These are the signs:

- An email says "cats-eye: the keep-alive has stopped checking in". It comes about 20 minutes after the last check, if mail is set up.
- `doctor` says `FAIL` on the line "Keep-alive". The lines "Keep-alive task" can still say `ok`: `doctor` cannot see that the password is old.
- `restart` says that the keep-alive is not checking in.

To repair it, do this part again: run `setup` in your own window, paste the block in the administrator's window, and type the new password. The new task replaces the old one. Your jobs and settings stay as they are.

### Without an administrator

You can start the two parts yourself. Open two more windows in the cats-eye folder and run one of these in each:

```powershell
.\.venv\Scripts\python -m cats_eye scheduler
```

```powershell
.\.venv\Scripts\python -m cats_eye dashboard
```

They print nothing while all is well. cats-eye runs until you close the windows, press Ctrl+C in them or sign out. Nothing starts it again for you.

## 5. Open the dashboard

Open `http://127.0.0.1:2287` in a browser on the same PC. This prints the address:

```powershell
.\.venv\Scripts\python -m cats_eye port
```

If another program already uses port 2287, choose another number:

```powershell
.\.venv\Scripts\python -m cats_eye port 2300
.\.venv\Scripts\python -m cats_eye restart dashboard
```

The keep-alive starts the dashboard at the new address within 5 minutes. If the second command says "The dashboard is not running", that is fine: the keep-alive starts it all the same. Without a keep-alive, press Ctrl+C in the dashboard's window and run its command again.

## 6. Set up mail

cats-eye emails you when something needs you. You choose for each job what it emails about, under "Email me" in the job's form.

You need a mail server that takes a user name and a password over STARTTLS, which is usually port 587. Port 465 works another way, and cats-eye cannot use it. A server that only lets you sign in through a web page does not work either.

**In the dashboard:** click "Settings", fill in "Mail" and click "Save". Then click "Send a test".

**An example: Gmail.** Google does not take your normal password here. You need an app password, a code of 16 characters for one program:

1. Turn on 2-Step Verification for your Google account, if it is off.
2. Open [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords) and make an app password.
3. Fill in the settings like this:

| Field | What to fill in |
|---|---|
| The mail server is | `smtp.gmail.com` |
| on port | `587` |
| Sign in as | leave it empty |
| Send from | your Gmail address |
| Send to | the address that gets the alerts; put commas between several |
| Password | the app password, without spaces |

Some work and school accounts cannot make app passwords. Google's page [Sign in with app passwords](https://support.google.com/accounts/answer/185833) says when. Google also cancels your app passwords when you change your Google password. Then make a new one and save it here.

**With commands:**

```powershell
.\.venv\Scripts\python -m cats_eye mail set --server smtp.gmail.com --from pat@example.com --to "pat@example.com,sam@example.com"
.\.venv\Scripts\python -m cats_eye mail test
```

The first command asks for the password. Nothing shows while you type it. Put quotes around the addresses after `--to` when there are several. For a server that uses another port or sign-in name, add `--port` or `--user`. To see what is saved, but never the password:

```powershell
.\.venv\Scripts\python -m cats_eye mail show
```

## 7. Add jobs

**In the dashboard:** click "+ Add job" on the home page. Give the job a name, the command it runs, the folder it runs in and when it starts. To change a job later, click it, then click "Change" next to the part you want to change.

Your scripts do not run in cats-eye's own environment. Give the full path of the Python they need, such as `C:\work\.venv\Scripts\python.exe report.py`.

**In a file:** you can also write jobs in a text file. The README has [an example](https://github.com/hoonywise/cats-eye/blob/main/README.md#jobs-in-a-file). The easiest start is to save the jobs you have to a file:

```powershell
.\.venv\Scripts\python -m cats_eye jobs save my-jobs.toml
```

Change the file, then load it:

```powershell
.\.venv\Scripts\python -m cats_eye jobs load my-jobs.toml
```

A loaded file replaces all jobs and shared things. What is not in the file is removed. Shared things that you changed on the Settings page are replaced without asking. So is the switch of a job that you only turned on or off: an older file that says `on = false` turns it off again.

**If it says "Not saved",** the file is there already, and it still holds the older jobs. To save over it, add `--force`. Do this each time before you change the file again:

```powershell
.\.venv\Scripts\python -m cats_eye jobs save my-jobs.toml --force
```

**If it says "this file would undo that",** nothing is loaded. The message names jobs that you added, changed or removed in the dashboard.

- If you have changed no job since you saved the file, in the dashboard or with a command such as `off`, the difference is your own change. Load the file with `--replace`.
- Otherwise loading it can undo what you changed since. Save the jobs again with `--force`, which also replaces the changes you made in the file. Make those once more, then load the file. If it is refused again, load it with `--replace`.

```powershell
.\.venv\Scripts\python -m cats_eye jobs load my-jobs.toml --replace
```

**To try a job,** use its key, the short name such as `daily-report`:

```powershell
.\.venv\Scripts\python -m cats_eye jobs list
.\.venv\Scripts\python -m cats_eye run-now daily-report
.\.venv\Scripts\python -m cats_eye today
.\.venv\Scripts\python -m cats_eye runs daily-report
```

These list the jobs with their keys, start one, show the day, and show how that job's last runs went.

## 8. Stored secrets

A stored secret is a password or a token that cats-eye gives to a job when the job starts. So it does not have to be in the job's command or in a jobs file. Its value can come from two places:

- **A kept copy** in the PC's password store, Windows Credential Manager.
- **A file of your own,** such as a `.env` file, and the key to read in it. `.toml` and `.json` files work too.

If a secret has both, the kept copy is used first.

**In the dashboard:** click "Settings" and go to "Stored secrets".

**With commands:** the first one asks for the value twice and keeps it. The second one names a file and a key in place of a value. Give the file's full path.

```powershell
.\.venv\Scripts\python -m cats_eye secrets keep report-token
.\.venv\Scripts\python -m cats_eye secrets file vendor-token "C:\work\vendor\.env" VENDOR_TOKEN
.\.venv\Scripts\python -m cats_eye secrets list
```

A name has lowercase letters, digits and single hyphens. The list shows each secret, where its value comes from and which jobs use it. It never shows a value.

**To give it to a job,** write a line such as `API_TOKEN=report-token` in the job's form, under "It is given these stored secrets". In a jobs file, write:

```toml
secrets = { API_TOKEN = "report-token" }
```

The script then finds the value in the environment variable `API_TOKEN`. Do not let the script print it: what a job prints is saved as it is.

To change a value, run `secrets keep` again. This removes a secret, with its kept copy:

```powershell
.\.venv\Scripts\python -m cats_eye secrets remove report-token
```

It is refused while a job or a database connection uses the secret.

## 9. Databases

A job can save the rows of a query as a CSV file, or wait until a query says that the data is ready. For both, cats-eye needs a database connection. You make one in three steps: the driver, the password, the connection.

### Install the driver

The driver is the Python package that talks to your kind of database. Install it into cats-eye's own environment, with the command for your database. SQLite needs no driver.

For Oracle:

```powershell
.\.venv\Scripts\python -m pip install oracledb
```

For PostgreSQL:

```powershell
.\.venv\Scripts\python -m pip install "psycopg[binary]"
```

Do not leave out `[binary]`, even where a message from cats-eye says only `psycopg`. Without it, the driver also needs PostgreSQL's own client library on the PC.

For MySQL:

```powershell
.\.venv\Scripts\python -m pip install pymysql
```

If your MySQL server uses the sign-in method `caching_sha2_password` or `sha256_password`, install `"pymysql[rsa]"` in place of `pymysql`.

Normally, nothing has to be built on your PC. But `oracledb`, `psycopg[binary]` and what `[rsa]` adds hold compiled files, and a locked-down PC may block those. `pymysql` is plain Python. For PostgreSQL there is a plain Python driver too, `pg8000`: see "Another database" below.

You do not have to restart cats-eye after installing a driver.

### Keep the password

Keep the database password as a stored secret. The connection then uses it by its name.

```powershell
.\.venv\Scripts\python -m cats_eye secrets keep warehouse-password
```

Use a database account that can only read, if you can get one. cats-eye undoes any change a query makes, but some statements cannot be undone. Oracle, for one, keeps a `drop table` at once.

### Add the connection

You can do this in the dashboard, under "Settings", "Database connections". Or use the command for your database.

Oracle, by server and service name. The service name goes after `--database`:

```powershell
.\.venv\Scripts\python -m cats_eye connections add warehouse --kind oracle --server db.example.com --database WH --user report_user --password-secret warehouse-password
```

Oracle, by a TNS name. The folder is the one that holds your `tnsnames.ora`:

```powershell
.\.venv\Scripts\python -m cats_eye connections add warehouse --kind oracle --tns WH --tns-folder "C:\oracle\network\admin" --user report_user --password-secret warehouse-password
```

PostgreSQL. For MySQL, write `--kind mysql`:

```powershell
.\.venv\Scripts\python -m cats_eye connections add orders --kind postgresql --server db.example.com --database orders --user report_user --password-secret warehouse-password
```

SQLite, by the full path of its file:

```powershell
.\.venv\Scripts\python -m cats_eye connections add local-data --kind sqlite --database "C:\work\data\local.db"
```

If the server does not use the usual port, add `--port` and the number. Then test the connection by its name:

```powershell
.\.venv\Scripts\python -m cats_eye connections test warehouse
```

It says `connected to "warehouse"`, or why it could not connect.

To change a connection, use `connections change` with the whole definition, not only the part that changes. What you leave out is gone.

### Oracle's thin and thick mode

The Oracle driver has two modes. cats-eye uses thin mode unless you say otherwise. Thin mode needs nothing but the driver, and works with Oracle Database 12.1 and newer.

You need thick mode if the database asks for Oracle's own network encryption, or is older. A test that says `DPY-3001` is the sign of that encryption. Thick mode needs Oracle's client files on the PC:

1. Download the "Basic" or "Basic Light" package of [Oracle Instant Client for Windows](https://www.oracle.com/database/technologies/instant-client/winx64-64-downloads.html). A 64-bit Python needs the 64-bit package. For a database older than 12.1, take version 19.
2. Unzip it, for example to `C:\oracle\instantclient`. The folder you need is the one with `oci.dll` in it.
3. Install Microsoft's [Visual C++ Redistributable](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist), if the PC does not have it. This can need an administrator.
4. Change the connection. In the dashboard, tick "Use thick mode" and fill in the folder. Or use the command:

```powershell
.\.venv\Scripts\python -m cats_eye connections change warehouse --kind oracle --server db.example.com --database WH --user report_user --password-secret warehouse-password --thick --client-folder "C:\oracle\instantclient"
```

### Another database

cats-eye reaches databases through SQLAlchemy, so other kinds can work too. Install the driver, then give the connection an address in SQLAlchemy's form. Write the user in the address, but never the password. cats-eye refuses an address when it recognizes a password in it, but it does not recognize every one. Make sure yourself that there is none: the address is saved as plain text.

This is PostgreSQL with the plain Python driver:

```powershell
.\.venv\Scripts\python -m pip install pg8000
.\.venv\Scripts\python -m cats_eye connections add orders --kind other --url "postgresql+pg8000://report_user@db.example.com:5432/orders" --password-secret warehouse-password
```

SQLAlchemy's page on [database addresses](https://docs.sqlalchemy.org/en/21/core/engines.html#database-urls) shows the form for other kinds.

### Use the connection

In a job's form, choose "It saves a query's rows as a CSV file", or "It waits for a query" under "A check to wait for". In a jobs file, a job that saves a CSV file each morning looks like this:

```toml
[jobs.daily-orders]
name = "Daily orders"
start = { at = ["07:00"] }

[jobs.daily-orders.sql]
connection = "orders"
query = "select * from orders"
folder = 'C:\exports'
file = "orders_{date}.csv"
```

`{date}` becomes the day of the run, such as `2026-12-24`.

## 10. The tray icon

The tray icon is an eye by the clock. It shows how the day is going while the browser is closed. It is optional.

| The eye | What it means |
|---|---|
| green | nothing needs attention |
| amber | a job is running or waiting |
| red | something needs attention |
| grey | the icon cannot read cats-eye's data |

Point at it to read more. Double-click it to open the dashboard. Right-click it for its menu. The icon only shows things: closing it does not stop cats-eye or your jobs.

Do these steps in order. On a locked-down PC, this way you see that the icon works before Windows starts it by itself.

1. Run `doctor` and read the line "Tray Python". If it says `ok`, the icon can run without a window. If it says `WARN`, the icon works too, but a window shows for a moment at each sign-in.

2. Show the icon once by hand:

   ```powershell
   .\.venv\Scripts\python -m cats_eye tray
   ```

   The window is busy for as long as the icon shows. If you do not see the eye, click the `^` arrow by the clock. When you have seen it, right-click it and choose "Close the tray icon".

3. Make it start each time you sign in:

   ```powershell
   .\.venv\Scripts\python -m cats_eye tray on
   ```

   This also starts it now. It prints the value it saves in Windows' registry, and the command that undoes it, `tray off`.

**Keep it in sight.** Windows 11 may put a new icon behind the `^` arrow. Click the arrow and drag the eye onto the taskbar, next to the clock. Or open Settings > Personalization > Taskbar, open "Other system tray icons" and switch the eye on. Windows may list it there as Python.

**When it does not start at sign-in,** run `doctor` and read the line "Tray at sign-in":

- **It is switched off in Windows' Startup apps.** Switch it on in Settings > Apps > Startup. Windows may list it there as Python.
- **A policy stops programs from starting at sign-in.** Then your organization does not allow it, and `tray on` cannot change that. Start the icon by hand after each sign-in. This command starts it without a window and leaves yours free:

  ```powershell
  .\.venv\Scripts\pythonw -m cats_eye tray
  ```

  If the line "Tray Python" says `WARN`, use `python` in place of `pythonw`, and keep the window open.

Only one icon for each Windows account can start at sign-in. If you use two data folders, the last `tray on` counts.

## 11. Update cats-eye

An update is one step of two commands. Always run both:

```powershell
.\.venv\Scripts\python -m pip install -U cats-eye
.\.venv\Scripts\python -m cats_eye restart all
```

The first command puts the new version on the disk. But the scheduler, the dashboard and the tray icon that are running keep the old version until they restart, and that can be days or weeks. Until then, old and new parts work side by side, and the fix you updated for may not be there.

`restart all` stops the scheduler and the dashboard, and the keep-alive starts them again within 5 minutes. The tray icon restarts at once, if it shows. Jobs that are running go on to their end.

If `doctor` says on the line "Keep-alive" that "it stays running", the keep-alive itself keeps the old version until the PC restarts.

**If it says "Not done: the keep-alive is not checking in",** nothing would start the scheduler and the dashboard again, so they were not stopped. They still run the old version. Run `doctor`, repair the keep-alive as in [part 4](#4-set-up-the-keep-alive), and run `restart all` again.

**Without a keep-alive,** press Ctrl+C in the two windows where the scheduler and the dashboard run, and start each of them again, as in [part 4](#without-an-administrator). If you cannot find the windows, this command stops both parts. Then start them again yourself:

```powershell
.\.venv\Scripts\python -m cats_eye restart all --force
```

To see that it worked, wait 5 minutes, then run `doctor`. The lines "Scheduler" and "Dashboard" say since when each part runs. That must be later than your restart. If it is earlier, the old version still runs, also when the line says `ok`. Right after `restart all` they say `FAIL`, because the parts are stopped and not yet started again.

This does not update a database driver. For that, use the install command from [part 9](#install-the-driver) with `-U`:

```powershell
.\.venv\Scripts\python -m pip install -U "psycopg[binary]"
```

Write the name as you did when you installed the driver: `oracledb`, `"psycopg[binary]"`, `pymysql` or `"pymysql[rsa]"`. Without the part in brackets, a piece of the driver keeps its old version. A driver needs no restart.

## 12. Remove cats-eye

The order matters. First go the things that would start cats-eye again, then the parts that run, then what they leave behind.

**Before you start,** see that nothing is running:

```powershell
.\.venv\Scripts\python -m cats_eye today
```

**Then save your jobs,** if you may want them again. Use a new file name, not one you saved to before:

```powershell
.\.venv\Scripts\python -m cats_eye jobs save jobs-to-keep.toml
```

A good answer gives the number of your jobs, such as "5 jobs saved to jobs-to-keep.toml." If it says "Not saved", stop: the jobs you have now are not in that file. Save them under another name first. When the answer is good, move the file out of the cats-eye folder. It holds your jobs and shared things only, not your mail settings, stored secrets or database connections.

**Then move out what else you want to keep.** Steps 5 and 6 delete the data folder and the cats-eye folder with everything in them, also your own scripts and the CSV files that jobs saved there.

1. **The tray icon.** This closes it and removes its start at sign-in:

   ```powershell
   .\.venv\Scripts\python -m cats_eye tray off
   ```

2. **The keep-alive.** Do this in a Windows PowerShell window opened with "Run as administrator":

   ```powershell
   Stop-ScheduledTask -TaskName "cats-eye keep-alive"
   Unregister-ScheduledTask -TaskName "cats-eye keep-alive" -Confirm:$false
   ```

3. **The scheduler and the dashboard.** Wait a minute after step 2. Then, back in your own window, stop them:

   ```powershell
   .\.venv\Scripts\python -m cats_eye restart all --force
   ```

   The answer may say that the keep-alive starts them again within 5 minutes. It does not, because its task is gone. An answer that one is not running is fine too. If you started them yourself in two windows, close those windows.

   If it says "Not done: the dashboard (process 4321) did not stop", step 2 has probably ended the dashboard already: for a minute after that, cats-eye still counts it as running. Wait a minute and run the command again. If it says the same again, restart the PC. Nothing starts cats-eye again after that.

4. **The passwords.** Click Start, type `credential manager` and open it. Choose "Windows Credentials". Under "Generic Credentials", remove each entry named exactly `cats-eye` and each one that ends with `@cats-eye`, and no others. They are the mail password, the kept copies of your stored secrets, and the test value of `doctor`. Do not run `doctor` or "Run the checks" after this, because they leave a new test value.

5. **The data folder.** In File Explorer, type `%LOCALAPPDATA%` in the address bar, press Enter, and delete the folder `cats-eye` there. It holds your jobs, settings, history and logs. If you used `--home`, delete that folder instead.

6. **The cats-eye folder** you made in part 2, with `.venv` in it. Close the PowerShell windows that are open in it first, or Windows will not delete it.

Your scripts and the CSV files in other folders are not touched. If you installed Python for cats-eye alone, you can remove it in Settings > Apps > Installed apps.

## 13. macOS

Everything works on a Mac but the keep-alive and the tray icon. You start cats-eye yourself.

**Install it.** Get Python 3.12 or newer from [python.org](https://www.python.org/downloads/macos/). Then open Terminal:

```sh
mkdir ~/cats-eye
cd ~/cats-eye
python3 -m venv .venv
./.venv/bin/python -m pip install cats-eye
./.venv/bin/python -m cats_eye doctor
```

In the rest of this guide, type `./.venv/bin/python` where it says `.\.venv\Scripts\python`.

`doctor` says `WARN` for "Keep-alive" and "Keep-alive task" on a Mac. It has no lines about the signature of Python or the tray icon.

**Start it.** Open two Terminal windows. Type `cd ~/cats-eye` in each, then run one of these in each:

```sh
./.venv/bin/python -m cats_eye scheduler
```

```sh
./.venv/bin/python -m cats_eye dashboard
```

They print nothing while all is well. Keep both windows open. Nothing starts cats-eye again after you close them, sign out or restart the Mac. No job runs while the Mac sleeps.

Then open `http://127.0.0.1:2287`. Mail, jobs, stored secrets and databases work as in parts 6 to 9. The password store is the Mac's Keychain.

**Update it.** Install the new version, then press Ctrl+C in both windows and start the scheduler and the dashboard again. Until you do, they run the old version.

```sh
./.venv/bin/python -m pip install -U cats-eye
```

**Remove it.** Steps 3 and 4 delete two folders with everything in them. First move out what you want to keep, such as your own scripts and CSV files that jobs saved there.

1. Press Ctrl+C in both windows.
2. Open the app Keychain Access and search for `cats-eye`. Delete only the entries whose name is exactly `cats-eye`. The search can also find entries of other programs.
3. In Finder, choose Go > Go to Folder, type `~/Library/Application Support` and delete the folder `cats-eye` there. That is the data folder.
4. Delete the folder `cats-eye` in your home folder.

## 14. Read doctor's lines

```powershell
.\.venv\Scripts\python -m cats_eye doctor
```

`ok` means that there is nothing to do. `WARN` means that something is worth a look, but cats-eye can work. `FAIL` means that something does not work, or is not set up yet. The text after the name says what was found.

The lines come in this order:

| Line | `ok` means | What to do on `WARN` or `FAIL` |
|---|---|---|
| Python | The version is 3.12 or newer. | Install a newer Python and make the environment again: parts 1 and 2. |
| Python signature (Windows) | The Python that runs cats-eye is signed. | `FAIL`: the PC may block this Python. Use the one in `.venv`. If this is the one in `.venv`, install Python from python.org and make `.venv` again. `WARN`: the signature could not be read. Run `doctor` again. |
| Data folder | cats-eye can write in it. | `FAIL`: choose another folder with `--home`: part 2. `WARN`: it is in OneDrive, which can lock the database. Choose a folder outside it. |
| Database | It opens. | If the line says `NewerDatabase`, a newer cats-eye has used this data: update this one, part 11. Else close any other program that has the file `cats-eye.db` open, and run `doctor` again. |
| Time zone | The PC's time zone could be read. | Set it in Settings > Time & language > Date & time. No job is started without it. |
| Scheduler | It is running, and the line says since when. | Wait for the next 5-minute mark. If it still does not run, look at the "Keep-alive" lines. Without a keep-alive, start it yourself: part 4. |
| Dashboard | It is running, and the line gives its address. | The same as for the scheduler. If another program uses its port, choose another: part 5. |
| Keep-alive | It checked in less than 10 minutes ago. "It exits after each check" and "it stays running" are both fine. | `WARN`: it missed a check. Wait 5 minutes and run `doctor` again. `FAIL`: it never checked in, or has stopped for 20 minutes or more. Do part 4. A changed Windows password is a common reason. |
| Keep-alive task (six lines on Windows) | The task is switched on, follows the PC's clock, runs also when nobody is signed in, has no time limit, starts this Python and uses this data folder. | Run `setup` and paste its block again, whichever of the lines it is: part 4. |
| Tray Python (Windows) | `pythonw.exe` is there and signed, so the icon needs no window. | Nothing, if you like. The icon starts through `python.exe`, and a window shows for a moment. |
| Tray at sign-in (Windows) | The icon starts at each sign-in, or it is off because you did not turn it on. | It is switched off in Startup apps, a policy stops it, or it starts another Python or data folder. For the last one, run `tray on` again. For the others, see part 10. |
| Password store | cats-eye can keep a password and read it back, and the scheduler can read it too. | `WARN`: the scheduler has not looked yet. It looks when it starts and then once an hour. `FAIL`: run `doctor` in a normal window of the account that runs the jobs. If only the scheduler cannot read it, do part 4 again, so that the task runs as that account. |
| Mail | cats-eye could sign in to the mail server. Nothing was sent. | Set it up, or type the password again: part 6. The line says whether the server was not reached or refused the sign-in. |
| Stored secret, with its name | A job that uses it gets a value. There is one line for each secret that a job or a connection uses. | The line says what is missing: the kept copy, the file, or the secret itself. Set it again: part 8. |
| Database connection, with its name | cats-eye could connect. There is one line for each connection. | The line says why not, such as a missing driver or a refused password: part 9. |
| Jobs | Jobs are loaded, and their folders exist. | `WARN` when there are no jobs yet: part 7. |
| The folder of a job does not exist | This line shows only when it is so. | Correct the folder in the job, or make it. |
| A job waits for a job that is off | This line shows only when it is so. | Turn on the job it waits for, or change when it starts. |
| Alerts have not been sent | This line shows only when emails are waiting. | Look at the "Mail" line. cats-eye tries again every 5 minutes. |
| The keep-alive, the scheduler or the dashboard reported | This line shows only when one of them has a problem. | The line names the problem. For more, look in the folder `logs` in the data folder. |

Two texts can come after any name:

- **"this check could not run"** means that the check itself met an error. The word in brackets is the kind of error. Run `doctor` again. If it stays, it may be a bug. Please report it on the [issues page](https://github.com/hoonywise/cats-eye/issues).
- **"not checked, because the database did not open"** means that you repair the "Database" line first. The names "Stored secrets", "Database connections", "Unsent alerts" and "Recorded problems" show only then.
