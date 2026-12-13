# cats-eye: a removed job's pane

Date: 2026-12-13. Status: approved by the owner on 2026-12-13 ("go with your picks").

A small change to the stage 2 dashboard (`2026-12-10-cats-eye-stage-2-dashboard-design.md`). Where the two disagree, this note wins.

## Intent

A removed job keeps its pane, so its past runs can still be read. At the final check the owner opened one and saw it drawn like a job that is still scheduled: the On/Off switch, and Run now, Skip the next run, Move today's run and Stop, each with the reason `there is no job called "<key>"`, and "How it starts" with "When: at 1:20 AM". It reads as if the job could still run, and the reason under each button explains nothing. PR #10 fixed the same thing on the timeline row, which now says "removed". The pane should say it too, once, and leave out what can no longer be done.

## Goals

- The pane says the job is removed, and when, in one place: the heading row, where the On/Off switch is for a job that exists.
- No control is shown that the rules would refuse because the job is gone.
- What the job did stays readable: its rules, under a past-tense heading, and its recent runs.

## Non-goals

- No way to bring a removed job back from the page. `jobs load` with a file that has the job, and `--replace` for a job removed on the page, stays the only way.
- No change to the rules, the scheduler, the timeline, the job list or the command line.
- No change to a job that exists.

## Anti-goals

- Taking away Stop from a removed job whose run is still going. The rules accept that stop (`rules._stop`: "A removed job's run can still be stopped"), and the test `test_a_removed_job_still_has_its_pane` checks it. Hiding it would leave a run on the PC that cannot be stopped from the page.

## Approaches

1. **The pane's document says the job is removed; the page only draws it (chosen).** The document gains when the job was removed and shows only the controls a removed job can use. This follows the pane module's rule that the page decides nothing (`dashboard/pane.py`, module docstring).
2. **The page works it out from what it already gets**, for example "no Edit job link means removed". No change to the server, but it guesses from a side effect, and it breaks the day another reason to hide Edit job appears. Not chosen.

For the "How it starts" column, two choices were offered: keep it under a past-tense heading, or hide it. The owner took the designer's pick, **keep it, retitled "How it ran"**, so the command and folder the job used stay on the page, for example to add it back by hand.

## The design

What the owner sees on a removed job's pane:

```
Final check hello  [✓ succeeded (2s)]        removed Sun Dec 13, 1:05 AM   ✕ Back to all jobs
HOW IT RAN                                   RECENT RUNS
When       at 1:20 AM                        Usual length  1s
...                                          Sun Dec 13  12:44 AM to 12:44 AM  ✓ succeeded (2s)
Runs       python -c "print('hello')"
```

- **Heading row.** In place of the On/Off switch: "removed", then the day and time it was removed, in the page's usual form for a day and a time (as `clock.show` gives). The state pill stays: it is today's state from the timeline, as for any job.
- **Today's run.** The whole column is hidden, unless the job's run is still going. Then it shows Stop and nothing else, usable, as today. Run now, Run again, Skip the next run, Move today's run (its fields too) and the On/Off switch are never shown for a removed job. "Today's changes" needs nothing new: a removed job has no changes to come.
- **How it ran.** The column's heading reads "How it ran" in place of "How it starts". Its lines are the job's rules as before, with no Change links and no Edit job button, as already.
- **Recent runs.** Unchanged.
- **Live.** When a job is removed while its pane is open (from another tab, or by `jobs load`), the next redraw changes the pane to this form, as Edit job already goes today.

## Constraints

- The pane document stays the one place the page reads from: the page draws a removed job's pane from fields the document gives, not from guesses.
- The removal time comes from the `jobs` table's `removed_at` column, which `store.save_state` already writes. It is not on the `Job` record today; reading it is part of the change.
- Which controls are shown stays the rules' answer: for a removed job, Stop is shown exactly when the rules accept a stop request, that is when its run is still going (`rules.request`).
- Tests use made-up jobs only. They run on macOS and Windows, browser tests included.

## Left to the builder

- The document's field names, and whether the removal time reaches the pane through `store.get_job` or a separate read.
- How the column layout looks with "Today's run" hidden (the columns are a three-track grid, `.ce-cols` in `cats-eye.css`); the two columns left should fill the width sensibly.
- The exact words for the time, so long as they match how the page already shows a day and a time.
