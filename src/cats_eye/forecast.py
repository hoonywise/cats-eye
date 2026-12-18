"""A job's usual length, and the plan for the rest of the day (spec 8).

The plan plays the scheduler's own rules forward on a copy of the state: `rules.tick` at each
moment `rules.next_time` names and at each moment a run is expected to end. Nothing here decides
when a run starts, so the plan is the one the scheduler follows when the day goes as expected
(spec 8, "One set of rule code"). What the plan cannot know, it assumes:

- A run ends its job's usual length after its try started, with exit code 0. A watcher (a repeat
  "until it succeeds" with "not yet" codes) ends with its lowest "not yet" code instead: it is
  assumed to keep saying "not yet". A run whose usual length is longer than its job's time limit
  is stopped at the limit and times out, as the runner would stop it. A run with no usual length
  ends at its job's time limit, the latest it can end, as any run ends in the plan (not timed
  out); with no time limit either, it never ends. So that a job's later runs are not called
  skipped only because the job has no length to go on, a run the rules drop while an earlier run
  of its job runs with no usual length is planned at its due time, with no estimate (note 6.3);
  not a run the owner asked to skip, which stays as the rules dropped it. The time-limit end
  still counts for the jobs after it and those it shares things with.
- A run asked to stop while it runs ends the moment the plan is made, stopped, as its runner
  ends it at once; the rules then do to the jobs after it what they do after a stop. A run of a
  removed job is the exception: with no job to end it with, the plan leaves it as it was.
- A check passes the moment it is asked.
- No runner vanishes: each tick sees every running run's heartbeat at that tick's moment, so
  the rules never call it interrupted; `rules.next_time` is asked with the heartbeats a day
  ahead, so it does not step once a minute.

Runs that end at one moment all end before the tick at that moment, as a scheduler tick just
after it would see them.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, tzinfo

from cats_eye import rules
from cats_eye.model import (
    ACTIVE,
    After,
    AskCheck,
    Change,
    Effect,
    Every,
    Job,
    Run,
    RunState,
    StartTry,
    State,
)

PLANNED = "planned"
LONGER_THAN_USUAL = "running longer than usual"
NO_ESTIMATE = "no estimate yet"
WAITS_ITS_TURN = "waits its turn"
BEING_STOPPED = "being stopped"

_HISTORY = 10  # a usual length is worked out from the newest lengths only
# `next_moment` asks the rules about a state whose running runs beat this far past the moment:
# the plan has no runner to go quiet, so the rules' own heartbeat checks name no moments in it.
_ALIVE_PAST_THE_PLAN = timedelta(days=1)
_MAX_STEPS = 20_000  # ticks; a plan that needs more raises instead of looping
_PAST_ITS_END = timedelta(seconds=60)  # how soon a run past its expected end is expected to end
# States a run keeps in the plan from when the plan was made (a run waiting its turn is planned).
_KEPT = frozenset({RunState.RUNNING, RunState.WAITING_CHECK, RunState.RETRYING})


class PlanTooLong(RuntimeError):
    """The plan did not end within `_MAX_STEPS` ticks."""


@dataclass(frozen=True)
class PlanItem:
    job_key: str
    # How it ends if it ends in the plan without starting (skipped, missed), except a run planned
    # with no estimate (note 6.3); else its state when the plan was made if that was running,
    # waiting for a check or trying again; else "planned".
    state: str
    # When the run started, in fact or in the plan, or its due time when it is planned with no
    # estimate (note 6.3); None if it never starts.
    start: datetime | None
    # When it ends in the plan; None if it never starts, or it has neither an estimate nor a time
    # limit to end by.
    end: datetime | None
    note: str
    due: datetime | None = None  # the run's due time; None for a job that gets no run
    run_id: int | None = None  # the run's id when it was in the state the plan was given
    slot: datetime | None = None  # the run's slot; None for a run that has none


def usual_length(lengths: Sequence[int], estimate_s: int | None) -> int | None:
    """The middle value of the newest 10 lengths (the list is newest first). With an even count,
    the mean of the two middle values, in whole seconds. Until there is one, the owner's estimate.
    """
    newest = sorted(lengths[:_HISTORY])
    if not newest:
        return estimate_s
    half = len(newest) // 2
    if len(newest) % 2:
        return newest[half]
    return (newest[half - 1] + newest[half]) // 2


def plan(
    state: State,
    now: datetime,
    until: datetime,
    tz: tzinfo,
    usual: Mapping[str, int | None],
    *,
    running_since: Mapping[int, datetime] | None = None,
) -> list[PlanItem]:
    """The plan from `now` to `until`: one item for each run waiting or running at `now` and each
    run the rules make on the way, and one item with no start for each job that is on, starts
    after another job and gets no run. Ordered by start, then job name; the items with no start
    last, by job name. `state` is not changed.

    `usual` maps a job's key to its usual length in seconds. `running_since` maps a running run's
    id to the start of its current try; without an entry, the run's own start is used.
    """
    day = _Day(state, now, tz, usual)
    since = running_since or {}
    for run in state.runs:
        if run.state is not RunState.RUNNING:
            continue
        if run.stop_requested and run.job_key in state.jobs:
            day.stop_now(run)
        else:
            day.expect_end(run, since.get(run.id) or run.started_at or now)
    moment: datetime | None = now
    while moment is not None and moment <= until:
        day.play(moment)
        moment = day.next_moment(moment)
    return day.items()


class _Day:
    """The copy of the state the plan plays forward, and what was seen on the way."""

    def __init__(
        self,
        given: State,
        now: datetime,
        tz: tzinfo,
        usual: Mapping[str, int | None],
    ) -> None:
        self.given = given
        self.now = now
        self.tz = tz
        self.usual = usual
        self.state = self._kept_alive(replace(given, awake_since=now), now)
        self.ends: dict[int, datetime] = {}  # run id -> the moment it ends in the plan
        self.longer: set[int] = set()  # runs already past their expected end at `now`
        self.waited: set[int] = set()  # runs seen waiting their turn once a tick had settled
        self.timing_out: set[int] = set()  # runs stopped at their job's time limit
        self.stopping: set[int] = set()  # runs asked to stop while they ran: they end at `now`
        # Runs the rules dropped as still busy while an earlier run of their job ran with no usual
        # length: they are planned, not skipped (note 6.3), unless the owner asked to skip.
        self.planned_anyway: set[int] = set()
        # The owner's skips that a dropped run kept from being planned anyway: each is for one run.
        self.skip_kept: set[int] = set()
        self.ticks = 0

    # ------------------------------------------------------------ playing

    def expect_end(self, run: Run, since: datetime) -> None:
        """A running try ends its length after `since` (`_try_length`), or just ahead of now once
        past that."""
        found = self._try_length(run.job_key)
        if found is None:
            return
        length, times_out = found
        if times_out:
            self.timing_out.add(run.id)
        end = since + length
        if end < self.now:
            end = self.now + _PAST_ITS_END
            if self._length(run.job_key) is not None:  # no usual length to be longer than
                self.longer.add(run.id)
        self.ends[run.id] = end

    def stop_now(self, run: Run) -> None:
        """A running run asked to stop ends now, stopped: its runner ends the try at once."""
        self.stopping.add(run.id)
        self.ends[run.id] = self.now

    def play(self, moment: datetime) -> None:
        """The runs expected to end by `moment` end, then the rules tick; each check they ask
        passes at once, and the rules tick again."""
        self.state = replace(
            self.state, runs=tuple(self._ended(r, moment) for r in self.state.runs)
        )
        effects = self._tick(moment)
        while asked := [e.run_id for e in effects if isinstance(e, AskCheck)]:
            for run_id in asked:
                self.state = rules.check_result(self.state, run_id, True, moment)
            effects = self._tick(moment)

    def next_moment(self, moment: datetime) -> datetime | None:
        """The earliest moment the rules name, or at which a running run is expected to end."""
        found = [
            self.ends[r.id]
            for r in self.state.runs
            if r.state is RunState.RUNNING and r.id in self.ends
        ]
        alive = self._kept_alive(self.state, moment + _ALIVE_PAST_THE_PLAN)
        if (named := rules.next_time(alive, moment, self.tz)) is not None:
            found.append(named)
        return min(found, default=None)

    def _ended(self, run: Run, moment: datetime) -> Run:
        end = self.ends.get(run.id)
        if run.state is not RunState.RUNNING or end is None or end > moment:
            return run
        # A run with an expected end has a job: `_length` and `plan` give none to a removed job's.
        job = self.state.jobs[run.job_key]
        return rules.finish_try(
            run,
            job,
            moment,
            exit_code=expected_exit_code(job),
            timed_out=run.id in self.timing_out,
            stopped=run.id in self.stopping,
        )

    def _tick(self, moment: datetime) -> list[Effect]:
        self.ticks += 1
        if self.ticks > _MAX_STEPS:
            raise PlanTooLong(f"the plan did not end within {_MAX_STEPS} steps, at {moment}")
        # The jobs running with no length to go on before the tick: no expected end, or only the
        # time limit to end by (note 6.3). `rules._turns` gives no turn while an ended run is
        # still unhandled, and once a turn is given nothing new ends within that tick (the plan's
        # runs end only in `play`). So a run that is running at the end of the tick but was
        # waiting before it started after every drop of the tick, and is not counted.
        known = {r.id for r in self.state.runs}
        endless = {
            r.job_key
            for r in self.state.runs
            if r.state is RunState.RUNNING
            and (r.id not in self.ends or self._length(r.job_key) is None)
        }
        skips = [c for c in self.state.changes if c.kind == "skip" and not c.used]
        self.state, effects = rules.tick(self._kept_alive(self.state, moment), moment, self.tz)
        for run in self.state.runs:
            if (
                run.id not in known
                and run.state is RunState.SKIPPED
                and run.reason == rules.STILL_BUSY
                and run.job_key in endless
                and not self._takes_a_skip(run, skips)
            ):
                self.planned_anyway.add(run.id)
        started = {e.run_id for e in effects if isinstance(e, StartTry)}
        for run in self.state.runs:
            if run.id in started:
                self.expect_end(run, moment)  # never past its end: `moment` is not before now
            if run.state is RunState.WAITING_TURN:
                # A settled tick starts every run whose shared things are free, so a run still
                # waiting its turn is waiting for something shared.
                self.waited.add(run.id)
        return effects

    def _takes_a_skip(self, run: Run, skips: Sequence[Change]) -> bool:
        """Whether one of the owner's skips (unused, from the state before the tick) is for this
        dropped run: the skip the rules would have used for it had its job not been busy. A run
        made for a time has the skip of its slot (`rules._due_for`); a run made after another
        job, a skip with no slot that has not expired by its due time (`rules._after_ended`). The
        run takes it: a later run does not find it again."""
        for change in skips:
            if change.job_key != run.job_key or change.id in self.skip_kept:
                continue
            if run.slot is not None:
                found = change.slot == run.slot
            else:  # as `rules._after_ended` takes a skip, `used` there being `skip_kept` here
                found = change.slot is None and change.expires_at > run.due_at
            if found:
                self.skip_kept.add(change.id)
                return True
        return False

    def _kept_alive(self, state: State, moment: datetime) -> State:
        """The runs running at `moment` have a heartbeat of that moment: the plan has no runner
        to go quiet (a beat dated ahead would be stale to the rules, as one dated behind is)."""
        runs = tuple(
            replace(r, beat_at=moment) if r.state is RunState.RUNNING else r for r in state.runs
        )
        return replace(state, runs=runs)

    # ------------------------------------------------------------ the items

    def items(self) -> list[PlanItem]:
        given = {r.id: r for r in self.given.runs}
        found: list[PlanItem] = []
        leads: set[str] = set()  # the jobs with a run in the plan that the jobs after it follow
        for run in self.state.runs:
            before = given.get(run.id)
            if before is not None and before.state not in ACTIVE:
                continue  # it had ended when the plan was made
            if run.id in self.planned_anyway:
                state, start, end, note = PLANNED, run.due_at, None, NO_ESTIMATE
            else:
                state, start, end = self._state(run, before), run.started_at, self.ends.get(run.id)
                note = self._note(run)
            run_id = None if before is None else run.id
            found.append(
                PlanItem(run.job_key, state, start, end, note, run.due_at, run_id, run.slot)
            )
            if rules.reaches_followers(run, self.given.jobs.get(run.job_key)):
                leads.add(run.job_key)
        listed = {item.job_key for item in found}
        follows = {
            key: job.start.job
            for key, job in self.given.jobs.items()
            if job.on and isinstance(job.start, After) and key not in listed
        }
        # A job that gets no run waits on the plan only if the job it follows is in the plan,
        # with a run it follows (`rules.reaches_followers`) or, further down a chain, waiting the
        # same way. A job after one that has run for the day, is off or runs by hand is not
        # waiting on today's plan, nor one after a run of the schedule's whose job is off.
        while ready := [key for key, earlier in follows.items() if earlier in leads]:
            for key in ready:
                earlier = follows.pop(key)
                note = NO_ESTIMATE if self._length(key) is None else f"after {self._name(earlier)}"
                found.append(PlanItem(key, PLANNED, None, None, note))
                leads.add(key)
        return sorted(
            found,
            key=lambda i: (
                i.start is None,
                i.start or self.now,
                self._name(i.job_key).casefold(),
                i.job_key,
            ),
        )

    def _state(self, run: Run, before: Run | None) -> str:
        """A run that ends in the plan without starting shows how it ends (skipped, missed). A
        run that was running, waiting for its check or trying again when the plan was made keeps
        that state, which says what the plan cannot. Any other run is planned: one waiting its
        turn when the plan was made, or made by the plan."""
        if _never_runs(run):
            return run.state.value
        if before is not None and before.state in _KEPT:
            return before.state.value
        return PLANNED

    def _note(self, run: Run) -> str:
        """Being stopped, for a run asked to stop while it ran. Then, for a run that never runs,
        its reason. Otherwise the first that applies: running longer than usual, no estimate yet,
        waits its turn."""
        if run.id in self.stopping:
            return BEING_STOPPED
        if run.id in self.longer:
            return LONGER_THAN_USUAL
        if _never_runs(run):
            return run.reason or ""  # a waiting run the owner stopped has no reason: "stopped"
        if self._length(run.job_key) is None:
            return NO_ESTIMATE
        if run.id in self.waited:
            return WAITS_ITS_TURN
        return ""

    # ------------------------------------------------------------ small helpers

    def _length(self, job_key: str) -> timedelta | None:
        """The job's usual length; None when it has none, or the job is gone."""
        seconds = self.usual.get(job_key)
        if seconds is None or job_key not in self.given.jobs:
            return None
        return timedelta(seconds=seconds)

    def _try_length(self, job_key: str) -> tuple[timedelta, bool] | None:
        """How long a try of the job lasts in the plan, and whether it times out: its usual
        length, or its time limit when the usual length is longer, since the runner stops it
        there. With no usual length, its time limit, the latest it can end: it ends there as a
        run ends in the plan, not timed out, since nothing says it will run that long, and the
        jobs after it show the latest time they can start (its own later runs are planned
        anyway, `_tick`). None when it has neither (or the job is gone)."""
        job = self.given.jobs.get(job_key)
        if job is None:
            return None
        limit = job.too_long_s
        length = self._length(job_key)
        if length is None:
            return None if limit is None else (timedelta(seconds=limit), False)
        if limit is not None and length > timedelta(seconds=limit):
            return timedelta(seconds=limit), True
        return length, False

    def _name(self, job_key: str) -> str:
        job = self.given.jobs.get(job_key)
        return job_key if job is None else job.name


def _never_runs(run: Run) -> bool:
    """It ended without a try ever starting: skipped or missed."""
    return run.started_at is None and run.state not in ACTIVE


def expected_exit_code(job: Job) -> int:
    """0, or for a watcher its lowest "not yet" code: it is assumed to keep saying "not yet"."""
    if isinstance(job.start, Every) and job.start.until_success and job.not_yet:
        return min(job.not_yet)
    return 0
