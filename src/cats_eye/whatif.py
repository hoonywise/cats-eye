"""What a request would do, said before it is sent (note 6.4).

Nothing here decides anything and nothing is written. Each line is read from one of three
places: the rules' answer to the request, the request's own sentence (`said`), and the plan for
the rest of the day made from the state before and from the state after (`today.plan_of`). The
plan assumes each try succeeds, so nothing is said about retries, but for the one line the rules
give when Off leaves the run going now no more tries (`rules.schedule_off`). A change to the
shared things is made outside the state: it is said from its table compared with the one stored
(`said.shared_changes`).
"""

import sqlite3
from collections.abc import Callable, Iterable, Sequence, Set
from dataclasses import dataclass
from datetime import datetime, tzinfo
from itertools import zip_longest

from cats_eye import forecast, rules, said, store, today
from cats_eye.clock import show_time
from cats_eye.model import ACTIVE, WORDS, Request, RunState, State

NOTHING = "Nothing would change."

# The states of a plan item that does not end without starting.
_GOING = frozenset({forecast.PLANNED, *(state.value for state in ACTIVE)})
# Requests after which nothing is said about the run going now: a stop is about that run, and
# Run now is refused while there is one.
_NOT_ABOUT_WHAT_STAYS = frozenset({"run_now", "stop"})
# Requests whose own sentence names the run of the change they make.
_NAME_A_RUN = frozenset({"skip", "move"})
# Requests that can give the job's runs new slots (a new time): its runs are matched in order.
_NEW_SLOTS = frozenset({"save_job"})

type _Names = Callable[[str], str]
type _Pair = tuple[forecast.PlanItem | None, forecast.PlanItem | None]


@dataclass(frozen=True)
class Preview:
    refusal: str | None  # the rules' reason, when they refuse
    lines: tuple[str, ...]  # what would happen, as sentences; empty when refused
    after: State | None  # the state the rules would give; None when refused


def preview(
    conn: sqlite3.Connection, request: Request, now: datetime, tz: tzinfo, *, live: bool
) -> Preview:
    """What the request would do if it were sent now: the rules' refusal, or the lines and the
    state the rules would give. Every read sees one moment (`store.one_reading`)."""
    with store.one_reading(conn):
        return _preview(conn, request, now, tz, live)


def _preview(
    conn: sqlite3.Connection, request: Request, now: datetime, tz: tzinfo, live: bool
) -> Preview:
    before = store.load_state(conn, now)
    after, refusal = rules.request(before, request, now, tz, live=live)
    if refusal is not None:
        return Preview(refusal, (), None)
    if request.kind == "set_shared":
        # Accepted, it leaves the state as it was: the scheduler saves the table outside it. What
        # it changes is said by comparing it with the table stored.
        found = said.shared_changes(store.shared(conn), request.args["things"])
        if not found:
            return Preview(None, (NOTHING,), after)
        return Preview(None, (said.will(request, "", before, after, tz), *found), after)
    if after == before:
        return Preview(None, (NOTHING,), after)  # accepted, and nothing changes
    name = _names(conn, after, before)
    key = request.job_key or ""
    # The request's own sentence first; for `off`, its warnings. When either plan cannot be
    # made, these and PLAN_FAILED are all that is said.
    own = [said.will(request, name(key), before, after, tz)]
    if request.kind == "off":
        own += said.off_warnings(after.jobs, key)
    try:
        planned = today.plan_of(conn, before, now, tz)
        will_be = today.plan_of(conn, after, now, tz)
    except (forecast.PlanTooLong, rules.DidNotSettle):
        return Preview(None, (*own, today.PLAN_FAILED), after)
    found = _differences(request, before, after, planned, will_be, name, now, tz)
    return Preview(None, (*own, *found, *_stays(request, after, will_be, name)), after)


def _names(conn: sqlite3.Connection, *states: State) -> _Names:
    """A job's name from the states' jobs; a removed job's from its row; else its key."""

    def name(key: str) -> str:
        for state in states:
            if key in state.jobs:
                return state.jobs[key].name
        job = store.get_job(conn, key)
        return key if job is None else job.name

    return name


# ---------------------------------------------------------------- the plan before and after


def _differences(
    request: Request,
    before: State,
    after: State,
    planned: Sequence[forecast.PlanItem],
    will_be: Sequence[forecast.PlanItem],
    name: _Names,
    now: datetime,
    tz: tzinfo,
) -> list[str]:
    """The lines for what differs between the two plans: the request's own job first, then the
    others by time and name."""
    own = request.job_key
    found: list[tuple[str, datetime | None, str]] = []  # job key, time, line

    # A run that waits before and has ended after is in no plan after: it is said from the state.
    now_runs = {run.id: run for run in after.runs}
    ended: set[int] = set()
    for run in before.runs:
        then = now_runs.get(run.id)
        if run.state in rules.WAITING and then is not None and then.state not in ACTIVE:
            ended.add(run.id)
            its = next((i for i in planned if i.run_id == run.id), None)
            moment = (None if its is None else _when(its)) or run.due_at
            line = f"{name(run.job_key)}'s run will be {_words(then.state.value, then.reason)}."
            found.append((run.job_key, moment, line))

    named = _named_slot(request, before, after)

    def is_named(item: forecast.PlanItem) -> bool:
        return named is not None and item.job_key == own and item.slot == named

    def kept(item: forecast.PlanItem) -> bool:
        return item.run_id not in ended and not is_named(item)

    listed = {item.job_key for item in will_be}
    # A saved job's changed time is a new slot: its runs to come are matched across slots, so
    # a run whose time changed is said to move.
    across = own if request.kind in _NEW_SLOTS else None
    pairs = _pairs([i for i in planned if kept(i)], [i for i in will_be if kept(i)], across)
    for was, will in pairs:
        if was is None:
            assert will is not None  # a pair has at least one side
            found.append((will.job_key, _when(will), _new(will, name, tz)))
        elif (line := _difference(was, will, name, tz, listed)) is not None:
            moment = _when(was) or (None if will is None else _when(will))
            found.append((was.job_key, moment, line))
    # The moved run, in the plan after, when it does not start at the time its sentence says.
    if request.kind == "move":
        for item in will_be:
            if is_named(item) and (line := _moved(item, name, tz)) is not None:
                found.append((item.job_key, _when(item), line))

    found.sort(key=lambda f: (f[0] != own, f[1] is None, f[1] or now, name(f[0])))
    return [line for _, _, line in found]


def _named_slot(request: Request, before: State, after: State) -> datetime | None:
    """For skip and move, the slot of the change the request made: the run its own sentence
    names, as `said` finds that change. None otherwise, and for a change with no slot."""
    if request.kind not in _NAME_A_RUN:
        return None
    change = said.made_change(before, after, request.job_key or "", request.kind)
    return change.slot if change else None


def _pairs(
    planned: Sequence[forecast.PlanItem],
    will_be: Sequence[forecast.PlanItem],
    across: str | None = None,
) -> list[_Pair]:
    """The items of the two plans, matched. An item of a run in the state is matched with the
    item of the same run; one whose run is in only one plan (a run the request made) is alone.
    The other items are matched by job and slot (`_same_start_first`); those of the job `across`
    by job alone, whatever their slots."""
    by_run = {i.run_id: i for i in will_be if i.run_id is not None}
    was_runs = {i.run_id for i in planned if i.run_id is not None}
    pairs: list[_Pair] = []
    groups: dict[tuple[str, datetime | None], tuple[list[forecast.PlanItem], ...]] = {}

    def group(item: forecast.PlanItem) -> tuple[str, datetime | None]:
        return item.job_key, None if item.job_key == across else item.slot

    for item in planned:
        if item.run_id is not None:
            pairs.append((item, by_run.get(item.run_id)))
        else:
            groups.setdefault(group(item), ([], []))[0].append(item)
    for item in will_be:
        if item.run_id is not None:
            if item.run_id not in was_runs:
                pairs.append((None, item))
        else:
            groups.setdefault(group(item), ([], []))[1].append(item)
    for olds, news in groups.values():
        pairs += _same_start_first(olds, news)
    return pairs


def _same_start_first(
    olds: Sequence[forecast.PlanItem], news: Sequence[forecast.PlanItem]
) -> list[_Pair]:
    """The items of one job and slot, matched: first the items with the same start, then the
    rest in order. A slot has one run, so this matters for items with no slot, as every run of a
    job that starts after another has: when a move takes one such run past another, the run
    that keeps its start is not taken to move. It matters too for a saved job's runs, matched
    across slots: a time that stays keeps its run, and a changed one moves."""
    rest = list(news)
    pairs: list[_Pair] = []
    unmatched: list[forecast.PlanItem] = []
    for item in olds:
        starts = [new.start for new in rest]
        same = starts.index(item.start) if item.start is not None and item.start in starts else None
        if same is None:
            unmatched.append(item)
        else:
            pairs.append((item, rest.pop(same)))
    return pairs + list(zip_longest(unmatched, rest))


def _difference(
    was: forecast.PlanItem,
    will: forecast.PlanItem | None,
    name: _Names,
    tz: tzinfo,
    listed: Set[str],
) -> str | None:
    """The line for an item of the plan before and its match in the plan after, if any; None
    when nothing worth saying differs. `listed`: the jobs with an item in the plan after."""
    job = name(was.job_key)
    if will is None:
        if _ends(was):
            return None  # it was not going to run anyway
        moment = _when(was)
        if moment is not None:
            return f"{job}'s {show_time(moment, tz)} run is no longer planned."
        # A job planned with no run of its own: the plan after has no such item for a job that
        # has a run there, and that job is still planned.
        return None if was.job_key in listed else f"{job} is no longer planned today."
    if _ends(will):
        if not _ends(was):
            return _will_end(job, _when(was), will, tz)
        # Neither runs. Matched across slots (a saved job's new time), the one after can be at
        # another time: it is said at its own time, so a new time that will not run is said.
        if _shown(_when(was), tz) == _shown(_when(will), tz):
            return None
        return _will_end(job, _when(will), will, tz)
    if was.start is not None and will.start is not None:
        old, new = show_time(was.start, tz), show_time(will.start, tz)
        if old == new:
            return None  # the same start as shown; only the end can differ
        return f"{job} moves from about {old} to about {new}."
    if was.start is None and will.start is None and not _ends(was):
        return None  # planned with no time, before and after
    # It had a time before and has none after, or the other way round, or it was not going to
    # run before: it is said as the plan after has it.
    return _new(will, name, tz)


def _will_end(job: str, moment: datetime | None, item: forecast.PlanItem, tz: tzinfo) -> str:
    """The line for an item of the plan after that ends without starting, named by `moment`."""
    words = _words(item.state, item.note)
    if moment is None:
        return f"{job}'s run will be {words}."
    return f"{job}'s {show_time(moment, tz)} run will be {words}."


def _shown(moment: datetime | None, tz: tzinfo) -> str | None:
    """The moment as the lines show it (to the minute); None for none."""
    return None if moment is None else show_time(moment, tz)


def _new(item: forecast.PlanItem, name: _Names, tz: tzinfo) -> str:
    """The line for an item that is only in the plan after."""
    job = name(item.job_key)
    if _ends(item):
        return f"{job}'s run will be {_words(item.state, item.note)}."
    if item.start is None:
        return f"{job} is planned, {item.note}." if item.note else f"{job} is planned."
    return _starts(job, item.start, item.end, tz, waits=item.note == forecast.WAITS_ITS_TURN)


def _moved(item: forecast.PlanItem, name: _Names, tz: tzinfo) -> str | None:
    """The line for the run a move moved, as the plan after has it; None when it starts at its
    new time (its due time), to the minute as shown, which the move's own sentence says. A run
    that starts later than that waited its turn: a check passes at once in the plan."""
    job = name(item.job_key)
    assert item.due is not None  # the item of a run
    if _ends(item):
        return f"{job}'s {show_time(item.due, tz)} run will be {_words(item.state, item.note)}."
    if item.start is None:
        return _new(item, name, tz)
    if show_time(item.start, tz) == show_time(item.due, tz):
        return None
    return _starts(job, item.start, item.end, tz, waits=True)


def _starts(job: str, start: datetime, end: datetime | None, tz: tzinfo, *, waits: bool) -> str:
    """The line for an item that starts in the plan: when, and when it ends."""
    starts = f"{job} {'waits its turn, ' if waits else ''}starts about {show_time(start, tz)}"
    if end is None:
        return f"{starts}, with no estimate yet for when it ends."
    return f"{starts}, and ends about {show_time(end, tz)}."


def _ends(item: forecast.PlanItem) -> bool:
    """It ends in the plan without starting: skipped, missed, stopped."""
    return item.state not in _GOING


def _when(item: forecast.PlanItem) -> datetime | None:
    """Its start, else its due time."""
    return item.start or item.due


def _words(state: str, why: str | None) -> str:
    words = WORDS[RunState(state)]
    return f"{words}: {why}" if why else words


# ---------------------------------------------------------------- what stays


def _stays(
    request: Request, after: State, will_be: Iterable[forecast.PlanItem], name: _Names
) -> list[str]:
    """What goes on as it is: the request's job's run going now, and the jobs still planned
    after it when they follow that run (`rules.reaches_followers`); and, for a move of a job that
    is off (a skip is refused), when it would matter. Turning off a job whose run going now is the
    schedule's gives that run no more tries (spec 6.2), which the rules say, not the plan."""
    key = request.job_key or ""
    job = after.jobs.get(key)
    found: list[str] = []
    going = next(
        (
            run
            for run in after.runs
            if run.job_key == key and run.state is RunState.RUNNING and not run.stop_requested
        ),
        None,
    )
    if going is not None and request.kind not in _NOT_ABOUT_WHAT_STAYS:
        if job is not None and rules.schedule_off(going, job):
            found.append("Its run going now is not stopped, but it gets no more tries.")
        else:
            found.append("Its run going now is not stopped.")
        after_it = {j.key for j in said.followers(after.jobs, key)}
        planned = sorted(
            {name(item.job_key) for item in will_be if not _ends(item) and item.job_key in after_it}
        )
        if planned and rules.reaches_followers(going, job):
            found.append(f"Still planned after it: {', '.join(planned)}.")
    if request.kind in _NAME_A_RUN and job is not None and not job.on:
        found.append(f"{name(key)} is off, so this only matters if it is turned on before then.")
    return found
