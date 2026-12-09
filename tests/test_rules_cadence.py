"""How often `tick` runs must not change what happens.

Each random scenario is played twice: once ticking only at the moments `rules.next_time` gives,
and once with an extra tick every 13 minutes as well (except while cats-eye is down). Both plays
must end in the same state, with the same effects and the same answers to requests. Every tick of
both plays is also checked: no job has two runs for one slot, and `scheduled_through` never moves
back.
"""

import random
from dataclasses import replace
from datetime import date, datetime, timedelta
from typing import Any

from cats_eye.model import At, Check, Effect, Job, RunState, StartTry, State
from tests.builders import LA, TUE, World, after, at, every, job, local

SEED = 20261208
SCENARIOS = 300
DAYS = (TUE, date(2027, 3, 13), date(2027, 11, 6))  # an ordinary night, and both clock changes
GRID = timedelta(minutes=13)
KINDS = (
    "skip",
    "move",
    "move",
    "check",
    "check",
    "dies",
    "stop",
    "off",
    "on",
    "down",
    "run_now",
    "reload",
)
# One quiet job and nothing but changes: ticks are few, so a rule that depends on them shows.
CHANGES_ONLY = ("skip", "move", "move", "move", "off", "off", "on", "on")

Event = tuple[datetime, str, str, dict[str, Any]]


class Played(World):
    """A World whose runners end each try after a planned length, and that checks every tick.

    A try's length and ending come from its own seeded random, so both plays of a scenario give
    the same try the same plan, whatever order things happen in. Every moment in a scenario is a
    whole minute, and while a run runs both plays tick every minute (its heartbeat), so a try
    ends at the same moment in both.
    """

    def __init__(self, *jobs: Job, start: datetime, seed: str) -> None:
        super().__init__(*jobs, start=start)
        self.seed = seed
        self.began: dict[int, datetime] = {}  # run id -> when its current try started
        self.ending = False

    def _tick(self, when: datetime) -> None:
        through, made = self.state.scheduled_through, len(self.effects)
        super()._tick(when)
        assert self.state.scheduled_through >= through, "scheduled_through moved back"
        slots = [(r.job_key, r.slot) for r in self.state.runs if r.slot is not None]
        assert len(slots) == len(set(slots)), "a job has two runs for one slot"
        self.began.update((e.run_id, when) for e in self.effects[made:] if isinstance(e, StartTry))
        if not self.ending:  # finish() ticks too
            self.ending = True
            while (ends := self._a_try_that_ends()) is not None:
                self.finish(ends[0], **ends[1])
            self.ending = False

    def _a_try_that_ends(self) -> tuple[str, dict[str, Any]] | None:
        for run in self.state.runs:
            if run.state is not RunState.RUNNING or run.id in self._dead:
                continue
            if run.stop_requested:
                return run.job_key, {"exit_code": None, "stopped": True}
            plan = random.Random(f"{self.seed}/{run.id}/{run.tries_used}")
            minutes = plan.choice((1, 1, 2, 3, 5, 8, 20))
            ending = plan.choice(
                (
                    {"exit_code": 0},
                    {"exit_code": 0},
                    {"exit_code": 1},
                    {"exit_code": 75},
                    {"exit_code": None},
                    {"exit_code": None, "timed_out": True},
                )
            )
            if self.now - self.began[run.id] >= timedelta(minutes=minutes):
                return run.job_key, ending
        return None


def _hhmm(minutes: int) -> str:
    minutes = max(0, min(minutes, 24 * 60 - 1))
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _jobs(rng: random.Random) -> list[Job]:
    def times() -> tuple[str, ...]:
        return tuple(sorted({_hhmm(rng.randrange(7 * 60, 23 * 60)) for _ in range(2)}))

    check = Check(
        "ready",
        every_s=rng.choice((300, 1200)),  # 20 minutes leaves its late start between two asks
        up_to_s=rng.choice((900, 2700)),
        then=rng.choice(("run", "skip")),
    )
    jobs = [
        job(
            "a",
            start=at(*times()),
            shares=("token",),
            tries=rng.choice((0, 1, 2)),
            retry_wait_s=rng.choice((60, 300, 1200)),
        ),
        job(
            "b",
            start=at(*times()),
            shares=rng.choice(((), ("token",))),
            waits_for=check,
            late_start_s=rng.choice((600, 3600)),
        ),
        job(
            "c",
            start=every(rng.choice(("4h", "6h", "8h")), until_success=rng.random() < 0.3),
            shares=rng.choice(((), ("token",))),
            not_yet=frozenset({75}),
            if_interrupted=rng.choice(("leave", "run_again")),
        ),
    ]
    # Fewer jobs mean fewer ticks between the moments that matter, where cadence bugs hide.
    chosen = sorted(rng.sample(jobs, rng.choice((1, 1, 2, 3))), key=lambda j: j.key)
    if rng.random() < 0.5:  # and sometimes a job that starts after one of them
        rule = after(rng.choice(chosen).key, either_way=rng.random() < 0.5)
        chosen.append(job("d", start=rule, shares=rng.choice(((), ("token",)))))
    return chosen


def _events(rng: random.Random, jobs: list[Job], start: datetime) -> list[Event]:
    events: list[Event] = []
    kinds = CHANGES_ONLY if len(jobs) == 1 and rng.random() < 0.5 else KINDS
    for _ in range(rng.randint(5, 25)):
        moment = start + timedelta(minutes=rng.randrange(26 * 60))
        kind, key = rng.choice(kinds), rng.choice([j.key for j in jobs])
        args: dict[str, Any] = {}
        if kind == "move":
            clock = moment.astimezone(LA)
            args["to"] = _hhmm(clock.hour * 60 + clock.minute + rng.randrange(-30, 6 * 60))
            rule = next(j.start for j in jobs if j.key == key)
            if rng.random() < 0.3 and isinstance(rule, At):
                args["from"] = rng.choice(rule.times).strftime("%H:%M")
        if kind == "check":
            key, args["passed"] = "b", rng.random() < 0.5
        if kind == "dies":  # sometimes the whole PC restarts, and cats-eye with it
            args["down"] = rng.choice((0, 0, rng.randrange(1, 120)))
        if kind == "down":
            args["minutes"] = rng.randrange(5, 6 * 60)
        if kind == "run_now":
            args["with_followers"] = rng.random() < 0.5
        if kind == "reload":
            args["shares"] = rng.choice(((), ("token",), ("token", "printer")))
        events.append((moment, kind, key, args))
    return sorted(events, key=lambda e: e[0])


def _do(w: Played, kind: str, key: str, args: dict[str, Any]) -> str | None:
    """Carry out one event; the answer to a request, or a note of what happened."""
    if kind in ("skip", "move", "stop", "off", "on", "run_now"):
        return w.request(kind, key, **args)
    if kind == "reload":  # new shares for a running job when there is one: what it holds stays
        running = [r.job_key for r in w.state.runs if r.state is RunState.RUNNING]
        target = running[0] if running else key
        jobs = [
            replace(j, shares=args["shares"]) if j.key == target else j
            for j in w.state.jobs.values()
        ]
        return w.load(*jobs)
    if kind == "down":
        w.down_until(w.now + timedelta(minutes=args["minutes"]))
        return "back"
    if kind == "check" and any(r.state is RunState.WAITING_CHECK for r in w.runs(key)):
        w.check(key, args["passed"])
        return "answered"
    alive = [r for r in w.state.runs if r.state is RunState.RUNNING and r.id not in w._dead]
    if kind == "dies" and alive:  # whichever runner is alive, so that deaths are not rare
        w.runner_dies(alive[0].job_key)
        if args["down"]:
            w.down_until(w.now + timedelta(minutes=args["down"]))
        return f"{alive[0].job_key} died"
    return None


def _settled(state: State) -> State:
    """The state without what depends on the cadence itself: heartbeats and waking."""
    runs = tuple(replace(r, beat_at=None) for r in state.runs)
    return replace(state, runs=runs, awake_since=state.scheduled_through)


def _play(number: int, *, grid: bool) -> tuple[list[str | None], State, list[Effect]]:
    rng = random.Random(f"{SEED}/{number}")
    jobs = _jobs(rng)
    start = local(7, day=rng.choice(DAYS))
    events = _events(rng, jobs, start)
    w = Played(*jobs, start=start, seed=f"{SEED}/{number}")
    answers: list[str | None] = []
    for moment, kind, key, args in [*events, (start + timedelta(hours=27), "end", "", {})]:
        if grid:
            extra = w.now + GRID
            while extra < moment:
                w.to(extra)
                extra += GRID
        w.to(moment)
        answers.append(_do(w, kind, key, args))
    return answers, _settled(w.state), w.effects


def test_how_often_tick_runs_never_changes_what_happens():
    for number in range(SCENARIOS):
        straight = _play(number, grid=False)
        gridded = _play(number, grid=True)
        assert straight == gridded, f"scenario {number} depends on how often tick runs"
