# cats-eye stage 3: stored secrets

Date: 2026-12-13. Status: approved 2026-12-13; part A built (PR #12); part B built (branch `stage-3-page`).

This note adds to the main design (`2026-12-08-cats-eye-design.md`, section 11) and to the stage 2 note (`2026-12-10-cats-eye-stage-2-dashboard-design.md`). Where they disagree, this note wins. **Owner's decision** marks what the owner chose. **Designer's call** marks what the designer chose; the owner said "go with your recommendation", and section 9 lists every call so it can be checked.

## 1. Intent

The owner's jobs sign in to outside services with tokens. Today each job's own project keeps its token in its own settings file (a `.env`, a `secrets.toml`), and cats-eye knows nothing about it. The owner made a token for cats-eye alone and wants cats-eye to be able to hold it for the jobs it runs, pasted in once on the settings page, so that renewing it is one paste. They also keep the project-level files exactly as they are, as a fallback (owner's decision).

So a job can get a secret from cats-eye as an environment value when it starts. cats-eye takes that value from its own kept copy in the PC's password store, or from a file the owner points it at, or both: its own copy first, the file when the copy is missing (owner's decision). A job's own project can then read the value from the environment first and its own file otherwise. Changing the owner's projects that way is the owner's own work, outside this repository.

## 2. What exists

- **The password store works on the target PC**, from the background parts with nobody signed in: the mail password is read there every day (main design, section 15, item 1). `secrets.py` wraps it: `get`, `put`, `forget`, and `Unavailable` for any failure, worded without the store's own text.
- **Jobs already take plain values**: `env` in the jobs file, and the job form's box "It is given these values, one NAME=value a line". The runner adds them to the environment it starts the command with (`runner._start`), and the scheduler gives the same values to a job's check (`scheduler.py`, where the check is started).
- **The settings page was built to take a new section** (stage 2, section on stored secrets). "Shared things" is the pattern: a list, Add, Rename and Remove.
- **The runner already writes a plain reason into a try's output** when a command cannot start (`runner.py`, `_NotStarted`).
- **The mail password never goes through the requests table**: the dashboard process puts it in the password store itself (`app.py`, `save_mail`), and only then saves the settings.

## 3. Goals, non-goals and anti-goals

### Goals

1. A **stored secret** has a name, and one or both of two sources: a **kept copy** (its value in the password store) and a **file** (a path and the key to read in it).
2. A job names the stored secrets it needs, each under the environment name it reads, as `secrets = { REPORT_TOKEN = "report-token" }`.
3. When the job, or its check, starts, cats-eye gives each one: from the kept copy if there is one; else from the file; else not at all. The job starts in every case.
4. A fallback is never silent, and it reaches the owner without being looked for. The home page shows a notice while a job's latest start did not get a secret from its usual source (owner's decision, section 5.7). The try's output also says where each value came from, or why it was not given; the settings page shows each secret's state; `doctor` has a line for each secret a job uses.
5. Secrets are added, changed and removed on the settings page and on the command line. A value is pasted in once and never shown again.

### Non-goals

- cats-eye does not know whether a token works. Only the job signs in. There is no second try with the other source when a service refuses a token (owner's decision, on the designer's recommendation: the two sources often hold the same token).
- No change to how a job's own project reads its settings. A project that reads only its own file is not helped until it reads the environment first; that change is the owner's, in each project.
- Not a vault: no sharing between users or PCs, no history of old values, no expiry dates.
- cats-eye does not clean a job's own output. A job that prints its token writes it into its run output, as it would today.
- The mail password stays where it is and is not a stored secret.

### Anti-goals

- A value shown back on the page, or written anywhere but the password store: the database, a jobs file, the requests table, a log line, an email, an answer to the page, an error text.
- A fallback nobody notices, so that a lost copy or a moved file goes unseen until every source has stopped working.
- A run that fails only because cats-eye could not get a value, when the job could have read its own file. That is why "not given" still starts the job.

## 4. Approaches

1. **Chosen: definitions in the database, a separate setting on the job.** Each stored secret is a row in cats-eye's database: its name, whether a copy is kept, and an optional file and key. Its value lives only in the password store. A job's `secrets` names them under environment names, apart from its plain `env`. Values are filled in at start.
2. **A marker inside the plain values**, such as `REPORT_TOKEN = "secret:report-token"`. Fewer fields, but a real value that starts with `secret:` would be read as a reference, and secrets would sit among plain text in the form. Not chosen.
3. **Definitions in the jobs file.** They would travel with the jobs, but a file path belongs to one PC, a jobs file is copied between PCs and kept in places a password store is not, and since stage 2 the database is the master copy. Not chosen.

## 5. The design

### 5.1 A stored secret

- **Its name** follows the rules of a job's key: lowercase letters, digits and single hyphens, such as `report-token` (designer's call). There is no separate display name. A secret cannot be renamed; remove it and add it again (designer's call).
- **A kept copy.** Its value is in the password store under the service `cats-eye` and the item name `secret:<name>`, which cannot meet the mail password's item or the `probe` item `doctor` writes. The database records that the secret is meant to keep a copy, so the page can say "kept copy missing" when the store has lost it.
- **A file.** An absolute path and a key. The file is read each time a value is needed, never copied and never cached, so the file stays the one place to change it.
- A secret has at least one of the two. Removing the last source removes nothing: it is refused, with a sentence saying so.

### 5.2 Reading a file

The kind of file goes by its name (designer's call):

| File | Read as | Keys offered |
|---|---|---|
| ends in `.toml` | TOML (`tomllib`) | every text value, nested ones as a dotted path (`service.token`) |
| ends in `.json` | JSON | the same |
| anything else (`.env`, no ending) | `NAME=value` lines: blank lines and `#` lines skipped, an optional `export` and a space in front; a quoted value is what lies between its quotes, the rest of the line let go; an unquoted one ends before a space then `#` (a comment), so `TOKEN= # set me` is empty; a line ends only at a line break | each name |

The file is read as UTF-8, with a byte-order mark allowed, or as UTF-16 when it starts with a UTF-16 byte-order mark, as Windows PowerShell 5.1's `>` and Notepad's "Unicode" save it. A key whose value is empty counts as missing. When the file cannot be read, is not valid for its kind, or lacks the key, the reason is named by its kind only ("the file is not there", "it is not valid TOML", "it has no key PAT"), never with the file's content. Only a plain file of at most 1 MB is read: a folder, a device or a named pipe is "not a plain file", and a larger file "is too large to read".

On the settings page the path is pasted, as a job's folder is: a page in a browser cannot learn a file's full path, and a window opened by cats-eye would not show, since cats-eye runs in the background (designer's call). After the path is pasted, "Read its keys" lists the keys the file has, names only, and the owner picks one. The list is made by the dashboard, which answers with names only, within 5 seconds as the states are read; a read still waiting is not started again, and a list that comes for a path since changed is let go.

### 5.3 A job's secrets

- In the jobs file: `secrets = { REPORT_TOKEN = "report-token", OTHER = "other-token" }`, a table of environment names to secret names, written inline like `env`.
- An environment name follows the rules `env` already has. A name cannot be both in `env` and in `secrets`. On Windows, where a name is the same whatever its case, that holds in any case, and two names of one table that differ only in case are refused, saying `"Token" and "TOKEN" differ only in case`.
- On the job form, under the values box: "It is given these stored secrets, one NAME=secret a line", with the names of the stored secrets listed beneath it. Saving from the page refuses a secret name that is not defined, with a sentence naming it.
- `jobs load` accepts a secret name that is not defined, because a jobs file can come from another PC, and says so in its output: "Report refresh refers to the stored secret "report-token", which is not set up here." At start that value is not given (5.4), and `doctor` warns (designer's call).
- The job pane's "Runs" line adds, under the command, "with the stored secret report-token as REPORT_TOKEN", names only.
- `jobs save` writes each job's `secrets`, never a value or a file path.

### 5.4 When a job starts

For each entry of the job's `secrets`, the runner, as it starts a try:

1. reads the kept copy, if the secret keeps one;
2. if there is no value yet, reads the file, if the secret has one;
3. if there is still no value, gives none: the name is left out of the environment, and removed from it if the account's own environment has a value of that name (amended 2026-12-13, see below).

`env` and `secrets` cannot both name it. The command then starts as before.

Why the inherited value is removed: an account can already hold a variable of the same name for something else, such as another token for another tool. Left in place, it would reach the job silently whenever the stored secret could not be read, the job would sign in with the wrong token, and a job that falls back to its own file would never do so. A name a job lists under `secrets` comes only from cats-eye. A project that reads the environment first should also read a name that the account does not already set for something else. It always starts: a value that cannot be found is never a reason not to start (anti-goal 3).

Before the command's own output, the runner writes one line into the try's output for each entry, names and reasons only (designer's call):

- `cats-eye: REPORT_TOKEN is the kept copy of the stored secret "report-token".`
- `cats-eye: REPORT_TOKEN comes from the file C:\work\reports\.env, because the stored secret "report-token" has no kept copy here.` (or `because the password store failed: Exception`, naming the kind of error only)
- `cats-eye: REPORT_TOKEN was not given: the stored secret "report-token" has no kept copy here and the file C:\work\reports\.env has no key TOKEN.`
- `cats-eye: REPORT_TOKEN was not given: there is no stored secret "report-token" here.`
- `cats-eye: REPORT_TOKEN was not given: the stored secrets could not be read here: OperationalError.` (the database could not say what the stored secrets are)
- `cats-eye: REPORT_TOKEN was not given: looking it up took longer than 10 seconds.` (a check only, below)

A job's check gets the same values, in the same order, and the same lines go at the top of its `check.log`.

Looking the values up never stalls anything (amended 2026-12-13, after the review of PR #12). A read can take a long time: a file on a share that does not answer, or a password store waiting on a dialog. So the values are looked up on a thread of their own:

- **The runner** waits as long as they take, and meanwhile keeps the run's heartbeat and looks for a stop request. A stop asked meanwhile ends the try without starting the command, as a stop asked before it began does. The job's time limit (`too_long`) counts from the command's start, not from the lookup.
- **The scheduler** waits at most 10 seconds for a check's values, so its tick is never held up for long. An entry not found by then is not given ("looking it up took longer than 10 seconds"), the check is asked all the same, and the lookup ends on its own. The check's own 60 seconds count from its start, after the lookup.
- A job that names no stored secret does nothing more at its start than it did before stored secrets.

A secret that is removed while a job that names it is running changes nothing for that try: the value was given when it started.

Each start also records, for each entry, where its value came from: the kept copy, the file, nothing, or "no such secret here". It records names, that one word and the reason a source gave nothing (the words of its output line), never a value or a file's content. The notice (5.7) reads it.

### 5.5 The settings page

A new section, **Stored secrets**, after Shared things:

```
Stored secrets
  report-token   kept copy: stored
                 if that is missing, read: C:\work\reports\.env → TOKEN (found)
                 used by: Report refresh, Report export
                 [Replace copy] [Forget copy] [Change file] [Remove file] [Remove]

  other-token    kept copy: missing — the password store has no value for it
                 used by: no job
                 [Keep a copy] [Remove]

  Add a stored secret named [________]
     ( ) keep a copy: [paste the value]      ( ) read it from a file: [path] [Read its keys] [key ▾]
     [Add]
```

- Each row shows the kept copy's state (stored; missing; the password store cannot be read, with the kind of error) and the file's (found; the file is not there; it has no such key; it cannot be read), read when the page loads and again on "Run the checks". Reading them never stalls the page: a state not read within 5 seconds is shown as not answering, and a read still waiting is not started again (a secret pointed at another file is another read).
- A value is typed or pasted into a password field. It is sent once, by the dashboard straight to the password store, as the mail password is, and never through the requests table. It is never sent back to the page, not even as dots.
- "Remove" is refused while a job names the secret, with a sentence naming the jobs; removing a secret also forgets its kept copy. Each change says what it will do before it does it, as every change on the page does, and the page changes only after the answer.

### 5.6 The command line

- `secrets list`: each secret, its kept copy's state, its file and key, and the jobs that use it.
- `secrets keep <name>`: asks for the value twice, with nothing shown as it is typed, and keeps it. It adds the secret when there is none of that name.
- `secrets file <name> <path> <key>`: sets the file, and adds the secret when there is none of that name. `--no-file` removes the file.
- `secrets forget <name>`: forgets the kept copy.
- `secrets remove <name>`: removes the secret, refused while a job names it.

The same rules hold as on the page: at least one source; no removal while a job uses it.

### 5.7 The notice on the home page

Owner's decision: a fallback reaches the owner as a notice on the home page, in the strip that already warns about the scheduler, the clock, the keep-alive and unsent mail. There is no email for it: a fallback that worked is not a failure, and when no source works and the job's sign-in fails, the job's own failure email already goes out.

- **The usual source** of a secret is its kept copy when it keeps one, else its file.
- **A notice is shown** for each job whose latest start (a try or its check) did not get a secret from its usual source: it came from the file instead, it was not given, or the secret is not set up here. For example: "Report refresh did not get the kept copy of report-token when it last started (Tue Dec 8, 8:45 AM); it used the file." or "Report refresh was not given REPORT_TOKEN when it last started (Tue Dec 8, 8:45 AM): the stored secret "report-token" has no kept copy here and the file C:\work\reports\.env has no key TOKEN." The notice names when, since it can stay up past that day.
- **It stays** while that is so, and **goes** at the job's next start that gets every secret from its usual source.
- **The job's pane** shows the same sentence near the top, so it is there when the job is opened.
- The eye keeps its meaning: a fallback alone does not make it red (designer's call). The job still got a value, or may still read its own file; when that fails, the failed run makes the eye red as any failure does.

### 5.8 doctor

One line for each stored secret that a job names:

- ok: the kept copy can be read, or the secret has only a file and it gives a value;
- warning: the kept copy is missing or cannot be read and the file gives the value (the fallback is in use), or nothing gives a value;
- warning: a job names a secret that is not set up here.

A value is never printed. `doctor` reads it only to see that there is one.

## 6. Constraints

- Everything starts as `python -m cats_eye`. Runtime dependencies stay pure Python: `tomllib` and `json` are in the standard library; nothing new is installed.
- Values are only in the password store, in the memory of the process that reads one, and in the environment of the job it starts. Any user who can read that process's environment on the PC can read them; that is the same as today, when they sit in plain files.
- A Windows Credential Manager item holds at most 2,560 bytes. A longer value is refused when it is kept, with a sentence saying so.
- Tests never touch a real password store: they use a store of their own, and the Windows runs keep the null backend in the environment.
- The repository is public: examples and tests use made-up names only.
- Tests pass on macOS and Windows.

## 7. Build order

Two pull requests (designer's call):

- **A: the engine** (built, PR #12). The database table, the password store items, reading files, a job's `secrets` in the jobs file and the model, giving values at start (runner and check) with the output lines and the record of where each came from, `jobs load` and `jobs save`, the command line, and `doctor`. It also took in the home-page notice (5.7), through the home page's existing strip, and the job form's carry-through: saving a job from its form keeps the stored secrets it is given, as it came, until B gives the form its box.
- **B: the page.** The Stored secrets section, the form box, and the pane's lines.

After B, the owner checks on the target PC: keep the cats-eye token as a kept copy, point the same secret at a project's own file, name it on both real jobs, and read the output lines of the next morning's runs. The owner's project changes, reading the environment first, go in separately, before that check.

## 8. What changes for the owner's two jobs

Nothing, until their projects read the environment first. After that: the cats-eye token is given from cats-eye's kept copy; if that copy is ever lost, from the file the owner set; if neither, the project reads its own file, as it does today. The output's first lines say which happened. A project that needs the token's name as well as its value is given the name as a plain value on the job, so the pair always matches.

## 9. Designer's calls

1. A secret's name follows a job key's rules and has no display name; secrets cannot be renamed.
2. The password store item is `secret:<name>` under the service `cats-eye`.
3. File kinds go by the file's ending: TOML, JSON, and `NAME=value` lines for anything else.
4. The path is pasted, and the dashboard lists the file's keys to pick from.
5. "Not given" still starts the job (anti-goal 3).
6. One output line per secret on every start, also when nothing fell back, so the output always says where a value came from.
7. A job's check gets the same values and lines.
8. The page refuses an undefined secret name on save; `jobs load` accepts it and says so, and `doctor` warns.
9. A value goes from the dashboard straight to the password store, never through the requests table.
10. Two pull requests: the engine, then the page.
11. A fallback notice does not make the eye red.

## 10. Left to the builder

- The table's shape, and where the reading and resolving code lives (a module of its own, beside `secrets.py`; it is not a schedule rule, so it does not go in `rules.py`).
- How definitions reach the database: through the rules as a request, like shared things, or written by the dashboard; either way never with a value.
- The shape of the record of where each value came from, and how long it is kept (at least as long as the notice needs it).
- The exact wording of the page's sentences, in the page's usual plain words.
