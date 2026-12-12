"""Small builders for the jobs and start rules the tests need, and the World that plays them."""

from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

from cats_eye import durations, jobsfile, rules
from cats_eye.model import (
    ALL_DAYS,
    After,
    At,
    Effect,
    Every,
    Job,
    JobsFile,
    Request,
    Run,
    RunState,
    StartTry,
    State,
)

LA = ZoneInfo("America/Los_Angeles")
TUE = date(2026, 12, 8)
WED = date(2026, 12, 9)

_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def job(key: str, **settings: Any) -> Job:
    """A job named like its key with a capital, running `true` in `.`; settings replace fields."""
    return replace(Job(key, key.capitalize(), "true", "."), **settings)


def _days(names: str) -> frozenset[int]:
    return frozenset(_DAYS.index(name) for name in names.split()) or ALL_DAYS


def at(*times: str, days: str = "") -> At:
    return At(tuple(time.fromisoformat(t) for t in times), _days(days))


def every(text: str, *, start: str = "00:00", until_success: bool = False) -> Every:
    return Every(durations.parse(text) // 60, time.fromisoformat(start), ALL_DAYS, until_success)


def after(key: str, either_way: bool = False) -> After:
    return After(key, either_way)


def local(h: int, m: int = 0, s: int = 0, *, day: date = TUE, tz: tzinfo = LA) -> datetime:
    """That local clock time, as UTC (worked out by the standard library, not by cats-eye)."""
    return datetime(day.year, day.month, day.day, h, m, s, tzinfo=tz).astimezone(UTC)


class World:
    """A test driver on the pure rules. It plays the clock, the runners and the checks.

    Every running run gets a heartbeat before each tick, unless `runner_dies` stopped it.
    `effects` collects every effect since the start.
    """

    def __init__(self, *jobs: Job, start: datetime, tz: tzinfo = LA) -> None:
        a_day_before = start - timedelta(days=1)
        self.tz = tz
        self.now = start
        self.state = State(
            jobs={
                j.key: j if j.on_since is not None else replace(j, on_since=a_day_before)
                for j in jobs
            },
            runs=(),
            changes=(),
            scheduled_through=start,
            awake_since=start,
        )
        self.effects: list[Effect] = []
        self._known_jobs: dict[str, Job] = dict(self.state.jobs)  # removed jobs stay here
        self._dead: set[int] = set()  # runs with no heartbeat until they start another try

    # ------------------------------------------------------------ moving the clock

    def to(self, when: datetime) -> None:
        """Tick at each moment the rules ask for up to `when`, then at `when`."""
        if when <= self.now:
            self._tick(self.now)
            return
        while (moment := rules.next_time(self.state, self.now, self.tz)) is not None:
            if moment >= when:
                break
            self._tick(moment)
        self._tick(when)

    def down_until(self, when: datetime) -> None:
        """cats-eye was not running until `when`: one tick then, with nothing in between."""
        self.state = replace(self.state, awake_since=when)
        self._tick(when)

    # ------------------------------------------------------------ playing the runners and checks

    def finish(
        self,
        job_key: str,
        exit_code: int | None = 0,
        *,
        timed_out: bool = False,
        stopped: bool = False,
    ) -> None:
        """End the job's running try; an exit code of None is a try that could not start."""
        running = self._latest(job_key, RunState.RUNNING, "running run")
        done = rules.finish_try(
            running,
            self._known_jobs[job_key],
            self.now,
            exit_code=exit_code,
            timed_out=timed_out,
            stopped=stopped,
        )
        self._put(done)
        self._tick(self.now)

    def check(self, job_key: str, passed: bool) -> None:
        waiting = self._latest(job_key, RunState.WAITING_CHECK, "run waiting for a check")
        self.state = rules.check_result(self.state, waiting.id, passed, self.now)
        self._tick(self.now)

    def runner_dies(self, job_key: str) -> None:
        """No more heartbeats for that job's running run until it starts another try."""
        running = self._latest(job_key, RunState.RUNNING, "running run")
        self._dead.add(running.id)

    # ------------------------------------------------------------ requests

    def request(self, kind: str, job_key: str | None = None, **args: Any) -> str | None:
        self.state, refused = rules.request(
            self.state, Request(kind, job_key, args), self.now, self.tz, live=True
        )
        self._tick(self.now)
        return refused

    def load(
        self, *jobs: Job, says_on: tuple[str, ...] = (), replace_page: bool = False
    ) -> str | None:
        """Load these jobs as a jobs file that declares every shared thing they use.

        As `jobs save` writes it, a job that is off says `on = false` and a job that is on says
        nothing about it, unless its key is in `says_on`: then it says `on = true`. With
        `replace_page` the file is loaded even if it undoes changes made on the page.
        """
        shared: dict[str, str | None] = {thing: None for j in jobs for thing in j.shares}
        file = jobsfile.to_dict(JobsFile(jobs={j.key: j for j in jobs}, shared=shared))
        for key in says_on:
            assert file["jobs"][key].get("on", True), f'"{key}" is off, so it says on = false'
            file["jobs"][key]["on"] = True
        return self.request("load_jobs", file=file, replace=replace_page)

    # ------------------------------------------------------------ looking

    def runs(self, job_key: str) -> list[Run]:
        """The job's runs by due time (ties in the order they were made)."""
        return sorted((r for r in self.state.runs if r.job_key == job_key), key=lambda r: r.due_at)

    def run(self, job_key: str) -> Run:
        """The job's run with the latest due time (ties go to the one made last)."""
        found = self.runs(job_key)
        assert found, f'"{job_key}" has no runs'
        return found[-1]

    def states(self) -> dict[str, str]:
        """Each job that has a run, with its latest run's state."""
        keys = dict.fromkeys(r.job_key for r in self.state.runs)
        return {key: self.run(key).state.value for key in keys}

    # ------------------------------------------------------------ inside

    def _tick(self, when: datetime) -> None:
        self.now = when
        self._beat()
        self.state, effects = rules.tick(self.state, when, self.tz)
        self.effects.extend(effects)
        self._known_jobs.update(self.state.jobs)
        self._dead -= {e.run_id for e in effects if isinstance(e, StartTry)}  # a new runner

    def _beat(self) -> None:
        runs = tuple(
            replace(r, beat_at=self.now)
            if r.state is RunState.RUNNING and r.id not in self._dead
            else r
            for r in self.state.runs
        )
        self.state = replace(self.state, runs=runs)

    def _latest(self, job_key: str, state: RunState, what: str) -> Run:
        matching = [r for r in self.runs(job_key) if r.state is state]
        assert matching, f'"{job_key}" has no {what}'
        return matching[-1]

    def _put(self, run: Run) -> None:
        self.state = replace(
            self.state, runs=tuple(run if r.id == run.id else r for r in self.state.runs)
        )
