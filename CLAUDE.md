# cats-eye

A small job scheduler for one PC. Design: `docs/superpowers/specs/2026-12-08-cats-eye-design.md`.

- This repository is public. Nothing from any organization goes in it: no real job names, servers, tables, paths or addresses. Examples are made up.
- Every process starts as `python -m cats_eye ...`. Never add `[project.scripts]`: the launcher programs pip creates are unsigned and blocked on the target PC.
- Runtime dependencies must work as pure Python: nothing to compile on install, and no compiled part that is required.
- A database driver (such as oracledb) is the user's own install into cats-eye's environment, never a dependency or an extra. SQLAlchemy is a dependency and pure Python; only cats_eye.sql imports it at module level (connections imports make_url inside the function that checks an Other URL).
- Schedule rules live in `src/cats_eye/rules.py` as pure functions. The scheduler and the forecast both call them. Do not put a rule anywhere else.
- Before a commit: `ruff check .`, `ruff format --check .`, `pyright`, `.venv/bin/python -m pytest -q`.
- Tests must pass on macOS and Windows.
- Deferred bugs, review findings and known issues go in `docs/deferred.md`, added in the pull request that defers them and removed in the one that fixes or drops them. A GitHub issue only when the owner asks for one.
- Making a release: follow `docs/releasing.md`. Its outward steps need the owner's word each time.
