# Releasing cats-eye

Follow this list for every release, from the top. Steps marked **first release only** are skipped later.

**Steps that change things outside the PC** are going public, uploading, removing the account-wide token, and the tag with the GitHub release. Each is done only when the owner says so at that moment. An earlier yes does not count.

**A file uploaded to PyPI cannot be replaced.** PyPI never takes the same file name again, also after you delete it. A mistake needs a new version. So everything before the upload is checked first. If anything changes after the build, start again at step 2.

The commands are for a Mac, run at the top of the repository, unless a step says otherwise. Set the version once in each new Terminal window:

```sh
V=0.1.0
```

You need `uv`, `gh` (signed in), and the repository's `.venv` with the `dev` and `browser` extras and Chromium:

```sh
.venv/bin/python -m pip install -e ".[dev,browser]"
PLAYWRIGHT_BROWSERS_PATH="$PWD/.browsers" .venv/bin/python -m playwright install chromium
```

`ruff` and `pyright` are not among those extras. Install them once, on their own:

```sh
uv tool install ruff
uv tool install pyright
```

## 1. Get the release commit ready

All of this goes to `main` through a pull request.

**Raise the version** (from the second release on). Change `__version__` in `src/cats_eye/__init__.py`. Then find the other places that name the old one, and change them too. The tests are one of them.

```sh
git grep -n "0\.1\.0" -- src tests README.md docs/setup.md
```

Put the old version in the command. A good result after the change: it prints nothing.

**Make the README's picture again** when the home page changed:

```sh
.venv/bin/python tools/readme_picture.py docs/images/dashboard.png
```

A good result: it prints "Saved" and the file's path. Open the picture and look at it. Everything in it is made up.

**Read `docs/deferred.md`.** The README points people to it as the known issues.

## 2. The checks

Start from a clean, current `main`, and write down the commit. This is the release commit.

```sh
git switch main
git pull --ff-only
git status --short
git rev-parse HEAD
```

A good result: `git status --short` prints nothing. Files that are not committed can end up in the package.

On a Mac:

```sh
ruff check .
ruff format --check .
pyright
.venv/bin/python -m pytest -q
```

A good result: "All checks passed!", every file "already formatted", "0 errors", and tests that pass with none failed. The tests take several minutes.

On a Windows PC, in a clone at the same commit, in PowerShell:

```powershell
git rev-parse HEAD
python -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[dev,browser]"
$env:PLAYWRIGHT_BROWSERS_PATH = "$PWD\.browsers"
.\.venv\Scripts\python -m playwright install chromium
.\.venv\Scripts\python -m pytest -q
```

A good result: the same commit, and tests that pass with none failed.

## 3. Build and look inside

`--clear` empties `dist/` first, so that only this version's files can be uploaded.

```sh
uv build --clear
uvx twine check --strict dist/*
ls dist
```

A good result: "Successfully built" for two files, `PASSED` for both, and `ls` shows only `cats_eye-$V.tar.gz` and `cats_eye-$V-py3-none-any.whl`. `--strict` makes a warning a failure.

The source archive:

```sh
tar -tzf "dist/cats_eye-$V.tar.gz" | cut -d/ -f2 | sort -u
tar -tzf "dist/cats_eye-$V.tar.gz" | grep /docs/
```

A good result: the first prints only `.gitignore`, `LICENSE`, `PKG-INFO`, `README.md`, `docs`, `pyproject.toml`, `src` and `tests`. That is what `[tool.hatch.build.targets.sdist]` in `pyproject.toml` names, and the build tool's own `PKG-INFO` and `.gitignore`. The second prints only `docs/setup.md`.

The wheel:

```sh
unzip -Z1 "dist/cats_eye-$V-py3-none-any.whl"
```

A good result: only `cats_eye/` and `cats_eye-$V.dist-info/`. Under `cats_eye/dashboard/` there are the templates and the static files, with `eye-bad.svg`, `eye-busy.svg`, `eye-good.svg` and `eye-none.svg`.

Note the two files' checksums. Do not build again after this: the files that are tested are the files that are uploaded.

```sh
shasum -a 256 dist/*
```

## 4. Fresh installs of the wheel

**Do these installs only on a Mac and on a Windows PC where cats-eye runs no real jobs.** An install cannot be kept apart from a real one. The password store, the keep-alive's task, the tray icon's start at sign-in and port 2287 are shared, whatever `--home` says. Another Windows account on the same PC is not enough: the task's name and the port belong to the whole PC.

See first whether cats-eye is in use. On a Windows PC, look for its task in a PowerShell window opened with "Run as administrator". Another window may not show a task of another account:

```powershell
Get-ScheduledTask -TaskName "cats-eye*" -ErrorAction SilentlyContinue
```

Then look for its data, in a normal window of the account that would run the jobs:

```powershell
Test-Path "$env:LOCALAPPDATA\cats-eye"; $env:CATS_EYE_HOME
```

On a Mac:

```sh
ls -d "$HOME/Library/Application Support/cats-eye"; printenv CATS_EYE_HOME
```

A PC that is free to use prints nothing for the first command and only `False` for the second. A Mac that is free says only "No such file or directory". Anything else means that cats-eye is or was used there, so treat it as real. If `CATS_EYE_HOME` is set, its folder is printed too: every command without `--home` opens that one. A computer where you know of jobs in a data folder given with `--home`, or in another account, is in use too: these commands do not see those.

### On a computer with no real jobs

Follow [the setup guide](setup.md) word for word, removal included, with one change: where a `pip install` command names `cats-eye`, also the one with `-U` that updates it, write the path of the `.whl` file in its place. Else pip gets it from PyPI. Do not add `--home`: the guide is tested as people will follow it. Before you start, see that the guide's folder for cats-eye does not exist yet, such as `~/cats-eye` on a Mac, because removal deletes it.

**On the Mac:** follow part 13. A good result: `--version` prints the version, `doctor` has no `FAIL` except for parts you did not do, and the dashboard page loads.

**On a Windows PC with a taskbar** (at the screen or over remote desktop, not over SSH): copy the wheel there, into a folder that holds no other wheel, and see that its checksum is the one from step 3:

```powershell
Get-FileHash .\cats_eye-*.whl
```

A good result: `--version`, `doctor` and the dashboard page as on the Mac, and then:

- The tray icon shows. Look at it.
- Write down the name Windows lists the icon under, in Settings > Personalization > Taskbar > "Other system tray icons", and in Settings > Apps > Startup. The guide can only say it "may" be Python.
- Write down what the administrator's window prints after the block is pasted. Compare it with part 4 of the guide.

If the guide is wrong anywhere, fix it through a pull request and start again at step 2. When you are done, remove the test install with part 12 of the guide, or with "Remove it" in part 13 on the Mac.

### If your only computer of one kind runs real jobs

There, do only what is in this list:

1. Make a new folder for the install, and another, empty one for the data.
2. In the install folder, make `.venv` and install the wheel.
3. Run `--version`.
4. Run `doctor`. It replaces the test value that all installs share, so run the real cats-eye's `doctor` afterwards.
5. Give the test install another port, then start its two parts by hand, as in "Without an administrator" in part 4 of the guide. Open the dashboard at that port.
6. To remove it, press Ctrl+C in the two windows and delete the two new folders. Delete nothing else.

Every `cats_eye` command there has `--home` and the new data folder. On Windows:

```powershell
.\.venv\Scripts\python -m cats_eye --home <data folder> --version
.\.venv\Scripts\python -m cats_eye --home <data folder> doctor
.\.venv\Scripts\python -m cats_eye --home <data folder> port 2300
.\.venv\Scripts\python -m cats_eye --home <data folder> scheduler
.\.venv\Scripts\python -m cats_eye --home <data folder> dashboard
```

The last two run one in each window. On a Mac, write `./.venv/bin/python`.

Enter no passwords. Do not run `setup`'s block, `tray`, `mail`, `secrets`, `connections` or `restart`, and do not follow the guide's removal steps. The block and the tray icon cannot be tested on such a PC: they need another one. If there is none, tell the owner that they were not tested.

## 5. Before going out

**First release only.**

```sh
git ls-remote --heads origin
```

A good result: only `refs/heads/main`.

Look once more that nothing from any organization is in the repository, its history, its pull requests or its issues. All of them become public.

Ask the owner for the names to look for, such as those of the organization, its servers and its tables. Type each at the prompt, so that it is not written in a file. `read` waits for it:

```sh
read -r WORD
```

Then search the files of every commit, the commit messages, and the issues and pull requests, for the name just as you typed it:

```sh
git grep -n -i -F -e "$WORD" $(git rev-list --all)
git log --all -i --fixed-strings --grep="$WORD" --oneline
gh search issues "\"$WORD\"" --repo hoonywise/cats-eye --include-prs
```

Do this first with a word that is surely there, `deferred`: each of the three must find something. (`q` closes a long list.) Then do it with each name.

A good result for a name: the first two print nothing, and the third says "no issues or pull requests matched your search". An error is not a good result. `gh` gives one for a name with a colon, such as a server with its port: leave out the colon and what follows it.

Then read through the pull requests and issues, with their comments, since a search does not find everything:

```sh
gh pr list --state all --limit 200
gh issue list --state all --limit 200
```

## 6. Go public (first release only, on the owner's word)

```sh
gh repo edit hoonywise/cats-eye --visibility public --accept-visibility-change-consequences
gh repo edit hoonywise/cats-eye \
  --description "A small job scheduler for one PC" \
  --homepage https://pypi.org/project/cats-eye/ \
  --add-topic scheduler,job-scheduler,task-scheduler,python,windows,dashboard
gh repo view hoonywise/cats-eye --json visibility,description,homepageUrl,repositoryTopics
```

A good result: `"visibility":"PUBLIC"`, with the description, the link and the topics. The PyPI link opens a page only after step 7.

Then open every link of the README while signed out, and see its picture. `curl` is signed out. This prints the status of each link:

```sh
grep -oE '\]\(https://[^)]+\)' README.md | sed 's/^](//; s/)$//' | sort -u |
  while read -r url; do
    curl -s -L -o /dev/null -w "%{http_code} $url\n" "$url"
  done
```

A good result: `200` on every line. Also open the repository in a private browser window and click through the README.

## 7. Upload to PyPI (on the owner's word)

The PyPI account needs a verified email address and two-factor authentication.

### Keep the token

The owner makes the token on PyPI: Account settings > "Add API token".

- **First release only:** the project does not exist yet, so the scope is "Entire account (all projects)".
- **Later:** the project's own token is kept already. Skip to "Upload".

Type it at keyring's prompt:

```sh
uvx keyring set https://upload.pypi.org/legacy/ __token__
```

Paste the token at "Password for '__token__'" and press Enter. Nothing shows. It goes into the Keychain.

- Never put the token in a command, a file or an environment variable.
- Never run `keyring get` for it: that prints it.

These are the service name and user name that twine looks up. `uvx keyring` and `uvx twine` run in different environments, but both use the same Keychain. To see that the entry is there, without its value:

```sh
security find-generic-password -s https://upload.pypi.org/legacy/ -a __token__ >/dev/null && echo kept
```

A good result: `kept`. Do not add `-w` or `-g` to this command: they print the token.

### Upload

A token in an environment variable or in `~/.pypirc` comes before the kept one. Check that there is none. Neither command prints a value:

```sh
env | grep -c '^TWINE_'
test -e ~/.pypirc && echo "there is a .pypirc"
```

A good result: `0`, and nothing from the second.

Check that the files are the tested ones, then upload:

```sh
shasum -a 256 dist/*
uvx twine upload --non-interactive dist/*
```

`--non-interactive` makes twine stop with an error instead of asking for anything. Do not add `--verbose`. macOS may ask whether Python may use the Keychain item: click "Allow".

A good result: a progress bar for each of the two files, and "View at:" with the project's address. "Credential not found" means that the token is not kept: nothing was uploaded.

**If the upload stops after the first file,** do not build again. Check that `shasum -a 256 dist/*` gives the sums from step 3, and run the same upload command again with the same `dist/`. PyPI takes a file that is byte for byte the one it has, without an error.

### Replace the account-wide token (first release only, on the owner's word)

1. The owner makes a second token on PyPI, with the scope "Project: cats-eye".
2. Run the `keyring set` command above again and paste the new token. It replaces the first.
3. On PyPI, in Account settings > "API tokens", remove the first token with "Remove token".

A good result: the first token is no longer in the list, and the project's token is. It is first used at the next release.

## 8. Tag and GitHub release (on the owner's word)

Use the release commit from step 2, not whatever `main` is now:

```sh
git tag -a "v$V" -m "cats-eye $V" <release commit>
git push origin "v$V"
```

Write the notes to a file outside the repository: what cats-eye does, the install line `python -m pip install cats-eye`, and a link to the setup guide. Then:

```sh
gh release create "v$V" --verify-tag --title "cats-eye $V" --notes-file <notes file>
gh release view "v$V" --web
```

`--verify-tag` stops the command if the tag is not on GitHub. A good result: the release page opens with the notes, and its setup guide link works.

## 9. Check what people get

A new release can take a minute to show up.

```sh
T=$(mktemp -d)
python3 -m venv "$T/env"
"$T/env/bin/python" -m pip install --no-cache-dir cats-eye
"$T/env/bin/python" -m cats_eye --version
```

A good result: it prints `cats-eye` and this version.

Open `https://pypi.org/project/cats-eye/`. A good result: the page shows this version, the README and its picture. Follow every link on the page, in the README and in the sidebar. Each one opens its page.

## 10. Move the PCs that run cats-eye

This is for the PCs that run cats-eye from a clone of the repository. First see that no job is running:

```powershell
.\.venv\Scripts\python -m cats_eye today
```

Then do all of this as one step:

```powershell
git pull --ff-only
git rev-parse HEAD
.\.venv\Scripts\python -m pip install -e .
.\.venv\Scripts\python -m cats_eye restart all
```

A good result: the release commit, or a later one if `main` has moved on, and `restart all` says that the scheduler and the dashboard are stopping. If it says "Not done", the old version still runs: part 11 of the setup guide says what to do.

Wait 5 minutes, then:

```powershell
.\.venv\Scripts\python -m cats_eye doctor
```

A good result: `ok` for the scheduler and the dashboard, each running since a time later than the restart. With an earlier time, `ok` is about the old version, which still runs.

A PC that installed from PyPI is updated with part 11 of the setup guide.
