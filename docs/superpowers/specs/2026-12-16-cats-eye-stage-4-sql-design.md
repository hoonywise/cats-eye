# cats-eye stage 4: SQL

Date: 2026-12-16. Status: approved in outline on 2026-12-16 ("sounds right, run with it"); this document writes that outline out.

This note adds to the main design (`2026-12-08-cats-eye-design.md`: goal 8, section 6.4 and stage 3 of section 12) and to the stage 3 note (`2026-12-13-cats-eye-stage-3-stored-secrets-design.md`). Where they disagree, this note wins. The main design's "Stage 3: SQL" became this stage when stored secrets were split out on 2026-12-10, so this is stage 4, and release becomes stage 5 (designer's call). **Owner's decision** marks what the owner approved. **Designer's call** marks what the designer chose; the owner said "run with it", and section 10 lists every call so it can be checked.

## 1. Intent

cats-eye can already wait for outside work, but only through a script the owner writes, and it can save query results only through a script too. This stage lets cats-eye talk to a database itself, in two ways (owner's decision):

- **A SQL check.** A job waits until a query says yes. The first use: a morning job that starts at a fixed time today, guessing when an outside warehouse build has finished, instead waits until a query on the warehouse says the build is done.
- **A SQL export.** A job runs a pasted query and saves its rows as a CSV file in a chosen folder, with the date in the file name. No script is needed.

Connections are saved once, on the settings page. Each connection's password is a stored secret (stage 3), so renewing a password is still one paste.

## 2. What exists

- **Checks and jobs run as separate programs that end with a code.** The runner starts a job's command through `proc.Child.start`, writes its output to `try-N.log`, enforces the time limit and stops the whole process tree (`runner._run`, `runner._start`). The scheduler starts a check the same way, writes `check.log`, and reads exit code 0 as yes and anything else as not yet (`scheduler._ask_check`, `_settle_check`).
- **A check is cut off after 60 seconds** and counts as not yet (`CHECK_LIMIT_S` in `scheduler.py`).
- **Stored secrets** give a job values at start, looked up on a thread of their own: the kept copy first, then the file. Each start records where each value came from, the try's output says so, and the home page shows a notice when a value did not come from its usual source (`stored_secrets.look_up`, `look_up_while`, `output_lines`, `store.record_secret_uses`). The scheduler waits at most 10 seconds for a check's values (`CHECK_LOOKUP_S`).
- **The jobs file** reads `command` and `folder` as required text, and `waits_for` as `{ command, every, up_to, then }` (`jobsfile._read_job`, `waits_for`). `jobs save` writes tables inline, and text as one-line strings (`jobsfile.dump`).
- **The settings page** has sections for Mail, Shared things and Stored secrets, each with a list and buttons that say what they will do first. Stored secrets is the pattern for a new section.
- **The job form** has "What it runs" (a command, a folder, plain values, stored secrets) and "Waits for" (a command check with its settings).
- **`doctor`** has one line for each stored secret a job names.
- **Dependencies:** `keyring`, `tzlocal`, `tzdata`, `flask`, `waitress`. The repository rule is that runtime dependencies work as pure Python, with nothing to compile and no compiled part that is required.

## 3. Goals, non-goals and anti-goals

### Goals

1. A **database connection** has a name, a kind of database, where the database is, a user, and the stored secret that gives its password (owner's decision).
2. A job can be a **SQL export**: a connection, a pasted query, a folder and a file name that can hold the run's date (owner's decision).
3. A job can **wait for a query**: it passes when the query's first value is not empty, zero or NULL, with the usual "every", "up to" and "then" settings (owner's decision, from main design 6.4).
4. A SQL export and a SQL check get everything a job and a check already have: time limits, Stop, retries, run output, the timeline, the forecast, alerts.
5. Connections are added, changed, tested and removed on the settings page and on the command line. `doctor` reports each one (owner's decision).

### Non-goals

- **Parameters in a query** (bind variables). A query that needs today's date uses the database's own date function.
- **More than one statement per query**, scripts, or blocks that give no rows.
- **Writing to a database.** cats-eye never commits (5.3).
- **Formats other than CSV**, compression, or sending the file anywhere.
- **Showing rows on the page.** There is no results preview. The Test button connects and signs in, and runs no query of the owner's.
- **Oracle's thick mode** (Instant Client). Thin mode only, in this stage (designer's call; see section 7).
- **A pass rule other than "not empty, zero or NULL"**, such as "more than 100".
- **SQL Server as a named kind.** It is reached through "Other", with a URL.

### Anti-goals

- A row of data anywhere except the file the owner chose: not in run output, a check's log, the page, an email or the database (main design, section 11).
- A password on a command line, in the database, in a jobs file, in a log or an email, in an answer to the page, or in an error text.
- A half-written file under the real file name.
- cats-eye changing data in a database.
- The scheduler's tick held up by a database that does not answer.
- A cats-eye dependency with a compiled part that is required.

## 4. Approaches

1. **Chosen: cats-eye's own small program runs the SQL** (owner's decision). It is started by the runner for an export, by the scheduler for a check and by the dashboard for a Test, through the same `proc.Child` as a command. The scheduler and the runner keep their shape: time limits, Stop, the process tree, output files, retries and exit codes all work as they do. It uses SQLAlchemy, which the main design named. Connections live in cats-eye's database.
2. **SQL inside the scheduler and runner processes.** This needs no new program. But a database that hangs would hold the scheduler's tick while a check is asked, and Stop and the time limit would have to cancel a query instead of ending a process. Not chosen.
3. **Plain database drivers, without SQLAlchemy.** This is one dependency fewer. But cats-eye would carry its own connection code and its own fixes for each database's quirks, such as Oracle's large text values and TNS names. SQLAlchemy reaches every database the user has a driver for, and since version 2.1 it is pure Python (5.2). Not chosen.

**Connections in the jobs file** were not chosen, for the reason stored secrets are not there (stage 3, section 4): where a database is belongs to one PC, and a jobs file is copied between PCs (owner's decision).

## 5. The design

### 5.1 A connection

- **Its name** follows a job key's rules: lowercase letters, digits and single hyphens, such as `warehouse`. A connection cannot be renamed. To rename it, remove it and add it again (designer's call, as for stored secrets).
- **Its kind**, and where the database is for that kind (designer's call):

| Kind | Where it is | Driver it needs | Port if left blank |
|---|---|---|---|
| Oracle | a TNS name (and, if wanted, the folder that holds its `tnsnames.ora`), or a server, port and service name | `oracledb`, thin mode | 1521 |
| PostgreSQL | a server, port and database | `psycopg` | 5432 |
| MySQL | a server, port and database | `pymysql` | 3306 |
| SQLite | the full path of a database file, opened read-only, so a mistyped path fails instead of making an empty database | built into Python | - |
| Other | a SQLAlchemy connection URL, without a password | whatever the URL names | - |

- **A user**, for every kind except SQLite. For Other, the user is part of the URL.
- **Its password:** the name of a stored secret, or none, for a database that signs in another way. A URL with a password in it is refused, with a sentence saying to keep the password as a stored secret.
- An Oracle TNS name is looked up in the `tnsnames.ora` of the connection's own TNS folder when it has one. Otherwise it is looked up in the folder that cats-eye's own `TNS_ADMIN` environment value names, which is where thin mode looks. Because the folder belongs to the connection and not to a job, exports, checks, Test and `doctor` all find the name the same way (designer's call).
- A stored secret cannot be removed while a connection names it, as stage 3 already refuses while a job names it. The sentence names the connections.
- The definition is kept in cats-eye's database. It holds names, the kind, where, the user and the stored secret's name, never a value. A connection is made fresh for each export, check or test, and closed after it.

### 5.2 Drivers, and what cats-eye installs

- **SQLAlchemy 2.1 or newer is an ordinary dependency of cats-eye** (designer's call). It is published as a pure-Python wheel and needs only `typing-extensions`. Its compiled speed-ups are optional, and `greenlet` comes only with its asyncio extra, which cats-eye does not use. It is imported only by the SQL program, never by the scheduler, the runner or the dashboard when they start.
- **The driver is the user's own install, never a cats-eye dependency or extra.** The user installs it into cats-eye's own environment, as `python -m pip install oracledb` run with cats-eye's `python`. That installs no launcher programs. `doctor` and the Test button name the exact line when a driver is missing. The repository's `CLAUDE.md` gains a line saying this, next to the pure-Python rule.
- `oracledb` and its own dependency `cryptography` have compiled parts. That is the user's choice for their own database. It does not affect cats-eye's rule.

### 5.3 How SQL runs

- **The SQL program** is `python -m cats_eye sql ...`, started with the same Python as the process that starts it, through `proc.Child`. It does one of three things: an export, one ask of a check, or a test.
- **The password reaches it only through its environment**, never its command line, under a name of cats-eye's own. It is looked up exactly as a job's stored secrets are: by the runner for an export, waiting as long as it takes while keeping the heartbeat; by the scheduler for a check, for at most 10 seconds; and by the dashboard for a test. It is the kept copy first, then the file. The record of where the value came from, the try's output line and the home-page notice work as they do for any stored secret, worded with the connection's name. An export whose password was not given still starts and fails at sign-in, so it is reported as a failure, with the reason.
- **A job's plain values** reach the SQL program too, as they would reach a command. A connection's own settings, such as its TNS folder, belong on the connection, so that Test and `doctor` see them too.
- **One statement.** One trailing `;` and the blank space around the query are removed before it is sent. Oracle's driver refuses a trailing `;`, and a query pasted from a SQL editor often has one. Nothing else in the query is changed.
- **cats-eye never commits.** Each connection is rolled back and closed at the end. A statement that changes data is undone, though a database may keep some changes by itself, such as Oracle's table changes. The page says that a query is for reading.
- **No row is ever written anywhere but the export file.** Messages from the database go into the run output or the check's log. Before any message is written, the password's text is replaced with `***` (designer's call, belt and braces: drivers do not normally repeat a password).

### 5.4 A SQL export

- **What it runs:** a connection, a query, a folder and a file name (owner's decision). A SQL export has no command and no working folder.
- **It waits only for a query**, or for nothing. A command check on a SQL export is refused, with a sentence saying so. A command check runs in its job's folder with its job's stored secrets, and an export has neither (designer's call; a command check with its own folder can come later if a use appears).
- **Its result:** success when the file is written, failure otherwise. A failure goes through the job's usual tries, alerts and following jobs. A statement that gives no rows, such as an `UPDATE`, fails with "the statement gives no rows to save; a SQL export needs a query".
- **Its time limit** is the job's "too long". Stop works as it does for a command.
- **Its output** (`try-N.log`) says, for example:
  - `cats-eye: the password came from the kept copy of "warehouse-password".` (the stored-secret line, as in stage 3)
  - `cats-eye: connecting to "warehouse" (Oracle, TNS name WH) as report_user.`
  - `cats-eye: wrote 12,345 rows and 6 columns to C:\exports\orders_2026-12-16.csv in 41 s.`
  - on a failure, the database's own message, or a plain reason such as "the folder does not exist: C:\exports".
- **Rows are fetched in batches and written as they come**, so a large result does not fill memory.

### 5.5 The file

- **The folder** is a full path. It must already exist and is never created, because a mistyped folder should fail rather than make a stray one (designer's call). A missing folder fails the run with its name.
- **The file name** may hold `{date}`, which becomes the run's day as `2026-12-16`, or `{date:FORMAT}` with Python's date codes, as in `{date:%Y%m%d}` (designer's call). `{date:FORMAT}` formats the run's due moment in local time, so time codes such as `%H%M` work too. The run's day is the local date of the run's due time (owner's decision). So a catch-up run after midnight, for the evening before, uses the evening's date, and Run now uses today. No other `{...}` is allowed. A name may not hold `\ / : * ? " < > |` or a control character, or end in a space or a dot. That is Windows's rule, applied on every system, so a jobs file moves between PCs. A date code that would make such a character, such as `%H:%M`, is refused when the job is saved.
- **Writing.** The rows go to a file beside the real one, named `<name>.cats-eye-partial`. When it is complete, it replaces the real name in one step (owner's decision). A run that fails or is stopped removes its partial file and leaves the earlier file as it was. A partial file left by a run cut off by a restart says what it is, and the next run of that file name replaces it.
- **Running again** for the same day replaces the file (owner's decision). If the replace is refused, for example because the file is open in Excel on Windows, the run fails with "C:\exports\orders_2026-12-16.csv could not be replaced; it may be open in another program, or the folder or file may be read-only (PermissionError)", and the job's tries apply.
- **Format** (designer's calls; owner's decision that it opens correctly in Excel):
  - The file is UTF-8 with a byte-order mark, so Excel reads accented letters correctly.
  - Values are separated by commas, and lines end in `\r\n`.
  - The first row holds the column names, as the database gives them.
  - A value is quoted only when it needs to be.
- **Values** (designer's calls):

| The database gives | Written as |
|---|---|
| NULL | an empty field |
| text | as it is; line breaks inside it are kept, and the field is quoted |
| a whole number | its digits |
| a decimal number | plain notation, never an exponent or thousands separators |
| a floating-point number | its shortest exact form |
| a date | `2026-12-16` |
| a date and time | `2026-12-16 07:00:00`, with a fraction only when it is not zero, and the offset when the value has one |
| true or false | `true` or `false` |
| binary | hexadecimal |
| large text (such as Oracle's CLOB) | read in full, as text |

- **No rows:** the file has only the header row, the run succeeds, and the output says "0 rows" (owner's decision).

### 5.6 A SQL check

- **What it asks:** a connection and a query (owner's decision).
- **It passes** when the first value of the first row is not NULL, not empty or blank text, not a number equal to zero, and not false. No rows means not yet. An error also means not yet, and its reason goes into the check's log (owner's decision).
- **Its settings** are "every", "up to" and "then", as for a command check (owner's decision).
- **One minute.** Connecting and the query together must finish within the check's 60 seconds (`CHECK_LIMIT_S`). A slower query never passes. The form says so beside the query.
- **Its log** (`check.log`) gets one line for each ask, with the answer's kind and never its value. For example: `cats-eye: asked "warehouse": not yet, the first value is zero.`, `... not yet, no rows.`, `... yes.`, or `... not yet: <the database's message>`.
- **Any job can wait for a query**, whether it runs a command or is a SQL export. A SQL export can wait only for a query (5.4).

### 5.7 The jobs file

The shape below is a designer's call. The final spelling is left to the builder.

```toml
[jobs.orders-export]
name = "Orders export"
start = { at = ["06:30"], days = ["mon", "tue", "wed", "thu", "fri"] }
waits_for = { connection = "warehouse", query = "select count(*) from load_log where load_day = current_date", every = "5m", up_to = "2h", then = "skip" }

[jobs.orders-export.sql]
connection = "warehouse"
folder = 'C:\exports'
file = "orders_{date}.csv"
query = '''
select region, count(*) as orders
from orders
group by region
'''
```

- A job has exactly one of `command` and `sql`. A job with `sql` has no `folder` of its own, and no `secrets`: its password comes from its connection, and `secrets` there is refused with a sentence saying so. `env` is allowed.
- `waits_for` has exactly one of `command` and `query`. A `query` needs a `connection`. On a job with `sql`, `waits_for` must be a `query`.
- **Connections are not in the jobs file.** `jobs load` accepts a connection name that is not set up here and says so, as it does for stored secrets: `Warning: Orders export uses the database connection "warehouse", which is not set up here.` At run time, such an export fails with "there is no database connection "warehouse" here", and such a check stays not yet with that reason. `doctor` warns.
- **`jobs save` writes a query as a multi-line string**, so the file reads as the query was pasted.

### 5.8 The settings page

A new section, **Database connections**, after Stored secrets:

```
Database connections
  warehouse     Oracle, TNS name WH, as report_user
                password: the stored secret warehouse-password
                used by: Orders export (export), Report refresh (check)
                [Test] [Change] [Remove]

  Add a database connection named [________]
     kind [Oracle ▾]   (•) TNS name [____]  in the folder [__________] (blank: TNS_ADMIN)
                       ( ) server [______] port [1521] service [______]
     user [________]   password from the stored secret [warehouse-password ▾]  (or none)
     [Add]
```

- **The fields follow the kind** (5.1). The stored secret is picked from the ones that are set up, or none.
- **Test** connects and signs in, then closes, and answers within 30 seconds (designer's call). Examples:
  - "Connected to warehouse as report_user in 1.2 s."
  - "The driver oracledb is not installed in cats-eye's Python. To install it, run: <the exact line>."
  - "The stored secret warehouse-password gave no value: <stage 3's reason>."
  - The database's own message.

  The dashboard runs the test itself through the SQL program. It is not a job and leaves no run, so the scheduler is not involved.
- **Remove** is refused while a job uses the connection, with a sentence naming the jobs. Each change says what it will do before it does it, as every change on the page does.

### 5.9 The job form and the job pane

```
What it runs
  (•) a command   It runs [__________] in the folder [__________]
  ( ) a SQL export
        on the connection [warehouse ▾]
        the query  [                                   ]
                   [                                   ]
        saved in the folder [C:\exports        ]  as [orders_{date}.csv]
        Today that is orders_2026-12-16.csv.
  It is given these values, one NAME=value a line: [...]
  It is given these stored secrets, one NAME=secret a line: [...]   (a command only)

Waits for
  ( ) nothing   ( ) a command [...]   (a command only, not for a SQL export)
  ( ) a query on [warehouse ▾]  [query box]
      It passes when the first value is not empty, zero or NULL; no rows means not yet.
      It must answer within a minute.
  asked every [5m] for up to [45m], then [run it anyway ▾]
```

- The query box uses a fixed-width font with spell checking off, and keeps the query exactly as pasted.
- **Saving refuses:**
  - a connection that is not set up here;
  - an empty query;
  - a folder that is not a full path;
  - a file name that breaks 5.5.

  A folder that does not exist now is accepted, because it may be on a drive that is not connected at the moment. The run fails if it is still missing then.
- **The job pane's "Runs" line** reads "a SQL export on warehouse, saved to C:\exports\orders_{date}.csv". Its "Waits for" line reads "a query on warehouse, asked every 5 minutes for up to 2 hours, then skip".

### 5.10 The command line

- `connections list`: each connection, its kind, where it is, its user, its password's stored secret, and the jobs that use it.
- `connections add <name>` and `connections change <name>`, with options for the same fields as the page.
- `connections remove <name>`: refused while a job uses it.
- `connections test <name>`: the page's Test, with the same answers.

The page's rules hold here too.

### 5.11 doctor

There is one line for each connection (owner's decision):

- **ok:** it connects and signs in within 30 seconds;
- **warning:** the driver is not installed (with the exact install line), the password's stored secret gives no value, or it cannot connect (the database's message);
- **warning:** a job uses a connection that is not set up here.

A password is never printed.

## 6. Constraints

- Everything starts as `python -m cats_eye`, the SQL program included.
- Runtime dependencies stay pure Python: SQLAlchemy 2.1 or newer is the only new one (5.2).
- A password is only in the password store or its file (stage 3), in the memory of the process that looks it up, and in the SQL program's environment.
- Rows are only in the export file.
- **Tests use SQLite through SQLAlchemy.** It is built into Python, so every test runs on macOS and on Windows with no database server. Oracle is tried only on the target PC, by hand.
- Tests never touch a real password store.
- The repository is public: examples and tests use made-up names only.

## 7. To confirm on the target PC

1. `oracledb` and `cryptography` install into cats-eye's environment, and their compiled parts load. Stage 2 showed that compiled parts from wheels load on that PC.
2. A TNS name resolves from cats-eye's background parts, through `TNS_ADMIN` or the connection's TNS folder. On that PC, `TNS_ADMIN` is a user-level setting.
3. Thin mode reaches the owner's databases. Thin mode fails on a database that requires Oracle's native network encryption. The owner's own thin connections to two of those databases already work, so this is expected to pass. If one fails, thick mode becomes a small follow-up.
4. Replacing a CSV file that is open in Excel fails with the sentence in 5.5.

## 8. Build order

Two pull requests, as in stage 3 (designer's call):

- **A: the engine.** The connections table, the model and the jobs file, the SQL program (export, check and test), the hookup in the runner and the scheduler with the stored-secret lookup, the command line, `doctor`, the dependency and the `CLAUDE.md` line.
- **B: the page.** The Database connections section with Test, the form's choices, and the pane's lines.

After B, the owner checks on the target PC:

1. Install `oracledb` and set up one connection.
2. Give the morning job a SQL check.
3. Schedule one export.

The stage is done when a pasted query is saved as a CSV file on a schedule and a job waits on a SQL check, both there (main design, section 12).

## 9. What changes for the owner's two jobs

Nothing changes until the owner gives one of them a SQL check. Then that job is asked at its due time and starts once the owner's "is the build done" query says yes. Its due time can then move earlier, because the check now does the waiting. That query and the connection live only in the owner's cats-eye database, never in this repository.

## 10. Designer's calls

1. This stage is numbered 4, and release becomes stage 5.
2. The kinds Oracle, PostgreSQL, MySQL, SQLite and Other, with the drivers and fields in 5.1; thin mode only for Oracle.
3. A connection cannot be renamed; its name follows a job key's rules.
4. SQLAlchemy 2.1 or newer is an ordinary dependency, imported only by the SQL program; the driver is the user's own install.
5. The password reaches the SQL program only through its environment, and is replaced with `***` in any message.
6. One trailing `;` is removed; nothing else in a query is changed.
7. cats-eye never commits.
8. A statement that gives no rows fails an export.
9. The folder must exist and is never created; the date codes and the file-name rules in 5.5.
10. The partial file's name, `<name>.cats-eye-partial`.
11. The CSV format and the value table in 5.5.
12. A check's log names the kind of answer, never the value.
13. A SQL export has no stored-secrets box and refuses `secrets`; plain values are allowed.
14. The jobs-file shape in 5.7.
15. Test and `doctor` allow 30 seconds; the dashboard runs Test itself, outside the scheduler.
16. The form accepts a folder that does not exist yet.
17. Two pull requests: the engine, then the page.
18. An Oracle connection can name the folder of its `tnsnames.ora`; when it does not, cats-eye's own `TNS_ADMIN` is used. A job's plain values do not set it, so Test and `doctor` agree with the jobs.
19. A SQL export waits only for a query, never for a command.
20. A stored secret cannot be removed while a connection names it.
21. SQLite is opened read-only; `{date:FORMAT}` formats the due moment, so time codes work.

## 11. Left to the builder

- How the SQL program learns what to do (reading the job and connection from the database by run id, or something handed to it), as long as the password never travels on its command line.
- Whether `proc.Child` gains a way to start a program from a list of arguments, or the command line is quoted for the shell.
- The table's shape, and how a connection's fields become a SQLAlchemy URL.
- How a connection change reaches the database: through the rules as a request, like shared things, or written by the dashboard.
- The model's shape for a SQL export and a SQL check.
- How the stored-secret record and the home-page notice word a connection's password.
- The size of a fetch batch.
- The exact wording of the page's sentences, in the page's usual plain words.
