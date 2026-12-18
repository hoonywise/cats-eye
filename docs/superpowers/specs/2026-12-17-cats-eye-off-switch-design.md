# cats-eye: the Off switch, and the other parked behaviour answers

Date: 2026-12-17. Status: approved by the owner on 2026-12-17 ("go with your picks").

This note changes a few rules of the main design (`2026-12-08-cats-eye-design.md`), and the three parked behaviours in section 6.4 of the stage 2 note (`2026-12-10-cats-eye-stage-2-dashboard-design.md`). Where they disagree, this note wins. On 2026-12-09 the owner parked five behaviour questions until they had used cats-eye on real jobs. After stage 4 they still found them hard to picture with only two jobs, asked for Claude's takes, and approved all of them.

## Why

One rule settles three of the questions: **Off turns off the job's schedule, not what the owner starts by hand. Stop ends what is running.** Today the result of Off depends on when it is clicked:

- A job turned off during a try keeps its retries, and the jobs after it still start. Turned off a minute later, between tries, the run is skipped at once.
- The Off dialog warns that a job after it "will not start by itself until it is on again", yet one does when the run that was going ends.
- A Run now that waits its turn is dropped when the job is turned off, but Run now on a job that is already off is allowed. The order of two clicks decides.

## Approaches

1. **Chosen: Off ends the schedule's part at once, except the try that is running.** The try finishes; nothing more comes of it. A Run now stays the owner's.
2. **Off stops only future scheduled starts; whatever has started goes on,** retries and the jobs after it included. Rejected: a failing job keeps trying, and the owner's email keeps coming, after the owner turned it off, and the dialog's warning stays wrong.
3. **Off also stops the running try.** Rejected: that is what Stop is for, and a refresh stopped halfway is worse than one that finishes.

## The design

A run is **by hand** when its origin is `manual` (Run now, and Run again). Every other run (`schedule` and `after`) is the schedule's.

1. **A job turned off while its run goes (the schedule's run).**
   - The try that is running finishes as it would.
   - If it fails with tries left, the run ends failed: no other try comes. Today it tries again.
   - If the job was turned off while the run waited to try again, or, that wait over, waited its turn behind something it shares, the run also ends failed, with the reason "the job was turned off". Today it is skipped. So the run ends the same way whichever moment Off came.
   - A run whose runner vanished is not put back in line, even for a job set to "run again if interrupted". It is interrupted.
   - When the run ends, however it ends, the jobs after it do not start: no run is made for them, as for a run of an off job that was skipped while it waited. The alert about the run counts 0 jobs that did not run after it.
   - Whether the jobs after a run follow it is settled when the run ends, by the job as it is then, and the run keeps that answer. Turning the job off or on after the run ended, before the scheduler has handled it (while the scheduler is down, say), changes nothing.
   - The usual failure or interruption email is sent. It may be the owner's first news of the failure, since a failed try with tries left sends none.
   - Runs that wait for their check, or for their turn with no failed try behind them, are skipped, as today.
2. **A run by hand is left alone by Off,** whether Off comes from the dashboard, the command line or a jobs file that says the job is off. It waits, runs, tries again and starts the jobs after it (when its box was ticked) as it would for a job that is on. Stop cancels it.
3. **Skip on a job that is off is refused** with "it is off". The dashboard's Skip button shows that reason, as it shows its others. Turning the job on and then skipping does the same thing on purpose. A skip made while the job was on stays and expires as today.
4. **The Off confirmation** (the what-if lines shown before the request is sent) already says "Its run going now is not stopped." For a run of the schedule's it says instead: "Its run going now is not stopped, but it gets no more tries." The jobs after it are no longer said to be still planned after it.
5. **The downtime email's "Started late:" line becomes "Starting late:".** A run listed there may still be waiting for its check, which can take a long time.

## Not changed

- **The clock set back after it was ahead:** kept as built. An automatic repair would have to run again times cats-eye believes it already handled. That is a guess, and a job that sends something would send it twice. The warning, the one email and Run now stay.
- Stop, Move and On.

## Where it goes

- The rules in `rules.py`, as pure functions, so the scheduler, the runner and the forecast all follow them: `finish_try`, `_interrupted`, `_after_ended`, `_not_run`, `_skip_waiting` and `_skip`, with one public helper, `reaches_followers(run, job)`, that the forecast and the what-if lines ask instead of deciding it themselves.
- The confirmation in `whatif.py`, the email line in `alerts.py`.
- The main design: section 6.2 gains a "Turned off" paragraph, 6.7 says Skip is refused for a job that is off and Run now is not dropped by Off, and 6.8, 7 and 10 say "starting late".
- Tests first, in the rules, forecast, what-if, downtime email and pane tests, with made-up jobs.

## Also answered (no code)

- No "as built" appendix for the stage 1 plan: the README and setup guide of the release stage will describe how cats-eye behaves.
- The deferred minor review findings get one pass later: strike those later stages changed, fix only those a user could meet, drop the rest.
