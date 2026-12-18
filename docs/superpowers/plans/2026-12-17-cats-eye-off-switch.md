# The Off switch, and the other parked answers: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Off turns off a job's schedule and nothing the owner started by hand; Skip is refused for a job that is off; the downtime email says "Starting late".

**Architecture:** Every rule change is in `rules.py`, as pure functions that the scheduler, the runner, the forecast and the what-if lines already call. One new public helper, `rules.reaches_followers`, replaces `followers_follow` wherever the question is "do the jobs after this run follow it". (As built: `rules.schedule_off` is public too, since the what-if lines ask it; and a run records the answer as it ends, in its `with_followers`, so phase 3 reads `followers_follow` again.) Wording changes are in `whatif.py` and `alerts.py`.

**Tech Stack:** Python 3.12+, pytest; the `World` test driver in `tests/builders.py`.

**Spec:** `docs/superpowers/specs/2026-12-17-cats-eye-off-switch-design.md` (changes rules of `docs/superpowers/specs/2026-12-08-cats-eye-design.md`).

## Global Constraints

- The repository is public: tests and docs use made-up jobs only (`a`, `next`, `holder`, "Dashboard refresh"), never real job names, servers, tables, paths or addresses.
- Schedule rules live in `src/cats_eye/rules.py` as pure functions. The forecast and the what-if lines ask the rules; they never copy a rule.
- A run is **by hand** when `run.origin == "manual"`. Runs with origin `schedule` or `after` are the schedule's.
- The reason for a run Off ended is the existing constant `rules.TURNED_OFF` ("the job was turned off").
- Before each commit: `ruff check .`, `ruff format --check .`, `pyright`, `.venv/bin/python -m pytest -q`, all clean.
- Tests must pass on macOS and Windows (no OS-specific paths or timing in the new tests).

## Review Focus

1. A job turned off and back on while its try runs: when the try ends the job is on, so it retries and starts the jobs after it as usual (the job as it is when the run ends decides). Test in Task 1.
2. A try that could not start (no exit code) after Off: it ends failed, reason "the job was turned off", no retry. Test in Task 1.
3. A jobs file that turns a job off while its scheduled run waits to try again: the run ends failed exactly as with Off, and a Run now is left alone. Test in Task 1.
4. A removed job's runs keep their own ending (`_end_removed`, reason "the job was removed"): do not route them through the new rule. Existing tests in `tests/test_rules_jobs.py` must stay green untouched.
5. The timeline forecast for a job after an off job whose run is going, with no estimate for that run: no "after A" item. Test in Task 1.

---

### Task 1: Off turns off the schedule, not what the owner starts by hand

**Files:**
- Modify: `src/cats_eye/rules.py` (`finish_try`, `_interrupted`, `_after_ended`, `_not_run`, `_skip_waiting`, `_turn_off` docstring; new `reaches_followers`)
- Modify: `src/cats_eye/forecast.py` (the `follows` loop near line 296)
- Modify: `src/cats_eye/whatif.py` (`_stays`, module docstring)
- Modify: `docs/superpowers/specs/2026-12-08-cats-eye-design.md` (6.2, 6.7, 6.9)
- Test: `tests/test_rules_after.py`, `tests/test_forecast.py`, `tests/test_whatif.py`

**Interfaces:**
- Produces: `rules.reaches_followers(run: Run, job: Job | None) -> bool`: true when `followers_follow(run)` and not (`job` is not None, `job.on` is false, and `run.origin != "manual"`). `job` is None for a removed job; then only `followers_follow` counts.
- Keeps: `rules.followers_follow(run) -> bool` unchanged (it still answers only "was this a Run now without the box").

- [ ] **Step 1: Write the failing rules tests** in `tests/test_rules_after.py`, in a new section after "on and off, beyond the brief": `# ---- Off turns off the schedule, not what the owner starts by hand (2026-12-17)`.

```python
@pytest.mark.parametrize("off_while", ["trying", "waiting to try again"])
def test_a_job_turned_off_ends_its_run_the_same_whichever_moment(off_while):
    w = World(
        job("a", start=at("08:00"), tries=1, retry_wait_s=600),
        job("next", start=after("a", either_way=True)),
        start=local(7),
    )
    w.to(local(8))
    if off_while == "trying":
        assert w.request("off", "a") is None
        w.finish("a", exit_code=1)
    else:
        w.finish("a", exit_code=1)
        assert w.request("off", "a") is None
    w.to(local(9))
    r = w.run("a")
    assert (r.state, r.reason, r.tries_used) == ("failed", "the job was turned off", 1)
    assert w.runs("next") == []
    assert alerts(w) == [Alert("failed", r.id, "a", not_run_after=0)]


def test_a_try_that_could_not_start_after_off_is_not_tried_again():
    w = World(job("a", start=at("08:00"), tries=2, retry_wait_s=60), start=local(7))
    w.to(local(8))
    w.request("off", "a")
    w.finish("a", exit_code=None)
    assert (w.run("a").state, w.run("a").reason) == ("failed", "the job was turned off")


def test_the_jobs_after_a_run_whose_job_was_turned_off_while_it_ran_do_not_start():
    w = World(job("a", start=at("08:00")), job("next", start=after("a")), start=local(7))
    w.to(local(8))
    w.request("off", "a")
    w.finish("a")
    assert w.run("a").state == "succeeded" and w.runs("next") == []


def test_a_job_turned_off_and_on_again_while_it_runs_ends_as_a_job_that_is_on():
    w = World(
        job("a", start=at("08:00"), tries=1, retry_wait_s=600),
        job("next", start=after("a", either_way=True)),
        start=local(7),
    )
    w.to(local(8))
    w.request("off", "a")
    w.request("on", "a")
    w.finish("a", exit_code=1)
    assert w.run("a").state == "retrying"
    w.to(local(8, 10))
    w.finish("a", exit_code=1)
    assert w.run("a").state == "failed" and w.run("next").state == "running"


def test_a_run_whose_job_was_turned_off_is_not_run_again_when_interrupted():
    w = World(job("a", start=at("08:45"), if_interrupted="run_again"), start=local(8))
    w.to(local(8, 45))
    w.request("off", "a")
    w.runner_dies("a")
    w.to(local(8, 46))
    r = w.run("a")
    assert (r.state, r.tries_used) == ("interrupted", 1)
    assert alerts(w) == [Alert("interrupted", r.id, "a", not_run_after=0)]


def test_turning_a_job_off_leaves_a_run_now_alone():
    w = World(
        job("holder", start=at("08:00"), shares=("t",)),
        job("a", start=at("10:00"), shares=("t",), tries=1, retry_wait_s=300),
        job("next", start=after("a")),
        start=local(7),
    )
    w.to(local(8))
    assert w.request("run_now", "a", with_followers=True) is None  # waits behind holder
    assert w.request("off", "a") is None
    assert w.run("a").state == "waiting_turn"
    w.finish("holder")
    w.finish("a", exit_code=1)
    assert w.run("a").state == "retrying"  # a run by hand keeps its tries
    w.to(local(8, 5))
    w.finish("a")
    assert w.run("a").state == "succeeded" and w.run("next").state == "running"


def test_a_reload_that_turns_a_job_off_fails_its_retry_and_leaves_a_run_now_alone():
    jobs_on = (
        job("holder", start=at("08:00"), shares=("t",)),
        job("a", start=at("08:00"), tries=1, retry_wait_s=600),
        job("h", shares=("t",)),
    )
    w = World(*jobs_on, start=local(7))
    w.to(local(8))
    w.finish("a", exit_code=1)  # a waits to try again
    assert w.request("run_now", "h", with_followers=False) is None  # h waits behind holder
    off = (jobs_on[0], replace(jobs_on[1], on=False), replace(jobs_on[2], on=False))
    assert w.load(*off) is None
    assert (w.run("a").state, w.run("a").reason) == ("failed", "the job was turned off")
    assert w.run("h").state == "waiting_turn"
```

Also change the existing `test_turning_a_job_off_skips_a_run_waiting_for_its_check_or_to_try_again`: rename it `test_turning_a_job_off_skips_a_run_waiting_for_its_check_and_fails_one_waiting_to_try_again`, and replace its assertions after the two `off` requests with:

```python
    assert (w.run("a").state, w.run("a").reason, w.run("a").ended_at) == (
        "skipped", "the job was turned off", local(8)
    )
    assert (w.run("b").state, w.run("b").reason, w.run("b").ended_at) == (
        "failed", "the job was turned off", local(8)
    )
    w.to(local(9))
    assert w.states() == {"a": "skipped", "b": "failed"}
    assert alerts(w) == [Alert("failed", w.run("b").id, "b", not_run_after=0)]
```

- [ ] **Step 2: Write the failing forecast and what-if tests.**

In `tests/test_forecast.py`, after `test_a_job_after_one_that_is_off_or_runs_by_hand_has_no_item`:

```python
def test_a_job_after_a_run_whose_job_was_turned_off_has_no_item():
    w = World(job("a", start=at("08:00")), job("next", start=after("a")), start=local(7))
    w.to(local(8))
    w.request("off", "a")
    plan = forecast.plan(w.state, local(8), local(23, 59), LA, {})  # a has no estimate
    assert [i.job_key for i in plan] == ["a"]
```

In `tests/test_whatif.py`, change two tests:
- `test_turning_off_a_job_while_it_runs`: keep the `said[:2]` and "12:00 PM run" assertions; replace the last two with
  `assert "Its run going now is not stopped, but it gets no more tries." in said`,
  `assert "Still planned after it: B." not in said`, and
  `assert "B is no longer planned today." in said`.
- `test_turning_off_a_job_whose_run_was_asked_for_by_hand`: replace its assertion with
  `assert said == ("X will be off until it is turned on again.",)`.

- [ ] **Step 3: Run the new and changed tests to see them fail**

Run: `.venv/bin/python -m pytest -q tests/test_rules_after.py tests/test_forecast.py tests/test_whatif.py`
Expected: the tests from Steps 1 and 2 fail (retries still happen, `next` starts, the Run now is skipped, `B` is still planned); every other test passes.

- [ ] **Step 4: Implement the rule in `src/cats_eye/rules.py`.**
  - Add `reaches_followers(run: Run, job: Job | None) -> bool` next to `followers_follow`, as in Interfaces, with a docstring naming spec 6.2 "Turned off". A private `_schedule_off(run, job) -> bool` (job off and run not by hand) may serve the other functions. (As built: public `schedule_off`, which `whatif._stays` also asks for its "no more tries" line.)
  - `finish_try`: where it would return `RETRYING`, a run of the schedule's whose job is off instead ends `FAILED` with `reason=TURNED_OFF`. Stopped, timed out, succeeded and not yet are unchanged.
  - `_interrupted`: a run of the schedule's whose job is off is not put back in line; it is interrupted.
  - `_after_ended`: skip making follower runs when `not reaches_followers(run, job)` (replacing the `followers_follow` test there; keep the `NOT_YET` test). The failure or interruption alert is still sent.
  - `_not_run`: return 0 when `not reaches_followers(run, jobs.get(run.job_key))`.
  - `_skip_waiting`: leave runs by hand alone. A `RETRYING` run of the schedule's ends `FAILED` with the reason and `ended_at=now`, and is **not** marked `followers_done`, so phase 3 sends its alert (with count 0) and makes no follower runs. `WAITING_CHECK` and `WAITING_TURN` runs are skipped as today. Update its docstring and `_turn_off`'s and `_off`'s.

- [ ] **Step 5: Make the forecast and the what-if lines ask the rule.**
  - `forecast.py`, the `follows` loop: a job with no run waits on the plan only after an earlier job that has, in the plan, a run that `rules.reaches_followers(run, self.given.jobs.get(run.job_key))` accepts, or after a job the loop itself added. Keep `listed` for "already has an item". Update the comment above the loop.
  - `whatif.py`, `_stays`: use `rules.reaches_followers(going, after.jobs.get(key))` instead of `rules.followers_follow(going)`. For an `off` request whose going run is the schedule's, the line is `"Its run going now is not stopped, but it gets no more tries."` instead of `"Its run going now is not stopped."`. In the module docstring, say that this one line comes from the rules, not the plan.

- [ ] **Step 6: Update the main design** (`docs/superpowers/specs/2026-12-08-cats-eye-design.md`):
  - 6.2, after "**Turned back on.**": a "**Turned off.**" paragraph: Off turns off the job's schedule. Its runs waiting for a check or a turn are skipped. A run going finishes its try, gets no more tries (it ends failed if that try fails, or at once if it was waiting to try again), is not run again if interrupted, and the jobs after it do not start. A run by hand (Run now) is left alone. Stop ends what is going.
  - 6.7, the Run now bullet: add "Turning the job off does not drop it."
  - 6.9, the "follows a switched-off job" bullet: add "This holds too for a run that was going when its job was turned off."

- [ ] **Step 7: Run the whole suite and the checks**

Run: `ruff check . && ruff format --check . && pyright && .venv/bin/python -m pytest -q`
Expected: all clean. If a `test_whatif.py` or `test_rules_cadence.py` test that turns a job off while a run of the schedule's goes now fails, read it: update it only if the new rule explains the difference exactly, and say which in the commit message.

- [ ] **Step 8: Commit**

```bash
git add src/cats_eye/rules.py src/cats_eye/forecast.py src/cats_eye/whatif.py tests/test_rules_after.py tests/test_forecast.py tests/test_whatif.py docs/superpowers/specs/2026-12-08-cats-eye-design.md
git commit -m "feat: Off turns off the schedule, not a run the owner started by hand"
```

### Task 2: Skip is refused for a job that is off

**Files:**
- Modify: `src/cats_eye/rules.py` (`_skip`)
- Modify: `docs/superpowers/specs/2026-12-08-cats-eye-design.md` (6.7)
- Test: `tests/test_rules_due.py`, `tests/test_dashboard_pane.py`, `tests/test_whatif.py`

**Interfaces:**
- Produces: the refusal text `"it is off"` from `rules.request(..., Request("skip", key))` for a job that is off and has a start rule.

- [ ] **Step 1: Write the failing tests.**

In `tests/test_rules_due.py`:

```python
def test_skip_is_refused_for_a_job_that_is_off():
    w = World(
        job("a", start=at("08:00"), on=False),
        job("next", start=after("a"), on=False),
        job("hand", on=False),
        start=local(7),
    )
    assert w.request("skip", "a") == "it is off"
    assert w.request("skip", "next") == "it is off"
    assert w.request("skip", "hand") == "it only runs by hand"
    assert w.state.changes == ()
```

Change `test_a_skip_for_a_time_the_job_was_off_is_never_used_and_expires` so the skip is made while the job is on: build the job on, request the skip, then turn it off with `w.state = replace(w.state, jobs={"build": replace(w.state.jobs["build"], on=False)})` before `w.to(local(12))`. The rest stays.

In `tests/test_dashboard_pane.py`:

```python
def test_skip_says_it_is_off_for_a_job_that_is_off(home):
    w = World(job("build", start=at("08:45"), on=False), start=local(8))
    conn = saved(home, w)
    doc = pane.document(conn, "build", local(8), LA, live=True)
    assert doc is not None
    assert doc["controls"]["skip"] == {"shown": True, "off": "it is off"}
```

In `tests/test_whatif.py`, replace `test_skipping_a_job_that_is_off` with one that checks the preview is refused:

```python
def test_skipping_a_job_that_is_off_is_refused(home):
    w = World(job("a", start=at("08:00"), on=False), start=local(7))
    conn = saved(home, w)
    found = whatif.preview(conn, Request("skip", "a", {}), local(7), LA, live=True)
    assert found.refusal == "it is off"
```

- [ ] **Step 2: Run them to see them fail**

Run: `.venv/bin/python -m pytest -q tests/test_rules_due.py tests/test_dashboard_pane.py tests/test_whatif.py`
Expected: the three new tests fail (the skip is accepted).

- [ ] **Step 3: Implement.** In `rules._skip`, after the "it only runs by hand" refusal, refuse a job that is off with `"it is off"`. In `whatif._stays`, `_NAME_A_RUN`'s "is off" line now only ever applies to `move`; leave it, since a move of a job that is off is still accepted.

- [ ] **Step 4: Update 6.7 of the main design:** the Skip bullet gains "Refused for a job that is off."

- [ ] **Step 5: Run the whole suite and the checks**

Run: `ruff check . && ruff format --check . && pyright && .venv/bin/python -m pytest -q`
Expected: all clean. A browser test under `tests/browser/` that skips a job that is off would now be refused: update it to skip while on.

- [ ] **Step 6: Commit**

```bash
git add src/cats_eye/rules.py tests/test_rules_due.py tests/test_dashboard_pane.py tests/test_whatif.py docs/superpowers/specs/2026-12-08-cats-eye-design.md
git commit -m "feat: Skip is refused for a job that is off"
```

### Task 3: The downtime email says "Starting late"

**Files:**
- Modify: `src/cats_eye/alerts.py` (`compose_downtime`: the line and its docstring)
- Modify: `src/cats_eye/scheduler.py` (the comments at `LATE_AFTER_S` and in `_record_downtime`)
- Modify: `docs/superpowers/specs/2026-12-08-cats-eye-design.md` (6.8, the table in 7, 10)
- Test: `tests/test_watching.py`

**Interfaces:** none.

- [ ] **Step 1: Change the three expected bodies in `tests/test_watching.py`** from `"Started late: …"` to `"Starting late: …"` (lines near 188, 236 and 265), the rest of each line unchanged.

- [ ] **Step 2: Run them to see them fail**

Run: `.venv/bin/python -m pytest -q tests/test_watching.py`
Expected: those three fail on "Started late".

- [ ] **Step 3: Implement.** `alerts.compose_downtime` writes `f"Starting late: {listed(late)}"`; its docstring and the two scheduler comments say "starting late". The design's 6.8, section 7's table row and section 10 say "starting late". Leave the stage 1 plan as it is: it is history.

- [ ] **Step 4: Run the whole suite and the checks**

Run: `ruff check . && ruff format --check . && pyright && .venv/bin/python -m pytest -q`
Expected: all clean.

- [ ] **Step 5: Commit**

```bash
git add src/cats_eye/alerts.py src/cats_eye/scheduler.py tests/test_watching.py docs/superpowers/specs/2026-12-08-cats-eye-design.md
git commit -m "fix: the downtime email says Starting late, since a listed run may still wait"
```
