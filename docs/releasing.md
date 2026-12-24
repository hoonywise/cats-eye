# Releasing cats-eye

Follow this list for every release, from the top. Steps marked **first release only** are skipped later.

**Steps that change things outside the PC** are going public, uploading, and the tag with the GitHub release. Each is done only when the owner says so at that moment. An earlier yes does not count.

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

## 1. Get the release commit ready

All of this goes to `main` through a pull request.

**Raise the version** (from the second release on). Change `__version__` in `src/cats_eye/__init__.py`. Then find the other places that name the old one, and change them too. The tests are one of them.

```sh
grep -rn "0\.1\.0" src tests README.md docs/setup.md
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

Do this on a Mac and on a Windows PC. Follow [the setup guide](setup.md) word for word, with two changes:

- In place of `pip install cats-eye`, install the wheel: `pip install` and the path of the `.whl` file.
- Use a temporary data folder, so that no real job is touched: add `--home <folder>` right after `cats_eye` in every command.

**`--home` does not separate everything.** The password store is the real one, and `doctor` writes to it. The keep-alive's task, the tray icon's start at sign-in and port 2287 are also the same for every data folder. So on a PC where cats-eye runs real jobs, skip parts 4 and 10 of the guide, do not delete password entries, and use another port. Do parts 4 and 10 on a PC or account that runs none.

**On a Mac:** follow part 13 in a new folder. A good result: `--version` prints the version, `doctor` has no `FAIL` except for parts you did not do, and the dashboard page loads.

**On a Windows PC with a taskbar** (at the screen or over remote desktop, not over SSH): copy the wheel there, and check that its checksum is the same:

```powershell
Get-FileHash .\cats_eye-0.1.0-py3-none-any.whl
```

A good result: `--version`, `doctor` and the dashboard page as on the Mac, and then:

- The tray icon shows. Look at it.
- Write down the name Windows lists the icon under, in Settings > Personalization > Taskbar > "Other system tray icons", and in Settings > Apps > Startup. The guide can only say it "may" be Python.
- Write down what the administrator's window prints after the block is pasted. Compare it with part 4 of the guide.

If the guide is wrong anywhere, fix it through a pull request and start again at step 2. When you are done, remove the test install with part 12 of the guide, keeping to the warning above.

## 5. Before going out

**First release only.**

```sh
git ls-remote --heads origin
```

A good result: only `refs/heads/main`.

Look once more that nothing from any organization is in the repository, its history, or its pull requests. All of them become public.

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

### Replace the account-wide token (first release only)

1. The owner makes a second token on PyPI, with the scope "Project: cats-eye".
2. Run the `keyring set` command above again and paste the new token. It replaces the first.
3. On PyPI, in Account settings > "API tokens", remove the first token with "Remove token".

A good result: the list shows only the project's token. It is first used at the next release.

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

This is for the PCs that run cats-eye from a clone of the repository. See that no job is running, then do all of it as one step:

```powershell
.\.venv\Scripts\python -m cats_eye today
git pull --ff-only
git rev-parse HEAD
.\.venv\Scripts\python -m pip install -e .
.\.venv\Scripts\python -m cats_eye restart all
.\.venv\Scripts\python -m cats_eye doctor
```

A good result: the release commit, or a later one if `main` has moved on, and after up to 5 minutes `doctor` says `ok` for the scheduler and the dashboard. A PC that installed from PyPI is updated with part 11 of the setup guide.
