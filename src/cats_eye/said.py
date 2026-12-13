"""Every sentence about a request: what was done, what would be done, and why it was not.

The command line and the dashboard both say these, so they are made here and nowhere else."""

from collections.abc import Mapping
from datetime import datetime, tzinfo

from cats_eye import ask, rules
from cats_eye.clock import show, show_time
from cats_eye.model import After, Change, Job, Request, State


def _changes(state: State, job_key: str, kind: str) -> dict[int, Change]:
    return {c.id: c for c in state.changes if c.job_key == job_key and c.kind == kind}


def _differ(before: State, after: State, job_key: str, kind: str) -> list[Change]:
    """The changes of this kind for the job that are in `after` and not the same in `before`."""
    was = _changes(before, job_key, kind)
    return [c for c in _changes(after, job_key, kind).values() if was.get(c.id) != c]


def made_change(before: State, after: State, job_key: str, kind: str) -> Change | None:
    """The change a request made: the newest change of this kind for the job that is in `after`
    and is not the same in `before`."""
    return max(_differ(before, after, job_key, kind), key=lambda c: c.id, default=None)


def _move_made(
    before: State, after: State, job_key: str, to: str, from_: str | None, tz: tzinfo
) -> Change | None:
    """The change a move made. Between `before` and `after` a live scheduler's tick can also
    change another move of the job (it uses one), and a move of a run already moved keeps its
    change's id. So first the move that differs whose new time, in local time, is `to`, and whose
    slot is `from_` when one was given; else the newest that differs (`made_change`)."""

    def local(moment: datetime) -> str:
        return moment.astimezone(tz).strftime("%H:%M")

    for change in _differ(before, after, job_key, "move"):
        if (
            change.new_due_at is not None
            and local(change.new_due_at) == to
            and (from_ is None or (change.slot is not None and local(change.slot) == from_))
        ):
            return change
    return made_change(before, after, job_key, "move")


def skipped(name: str, job_key: str, before: State, after: State, tz: tzinfo) -> str:
    """The next run of the job will be skipped. About the change the request made: the skip that
    is in `after` and was not in `before`. A job that starts after another has no slot, so no
    time."""
    change = made_change(before, after, job_key, "skip")
    slot = change.slot if change else None
    if slot is None:
        return f"The next run of {name} will be skipped."
    due = rules.due_after_moves(after.changes, job_key, slot)
    return f"The next run of {name} will be skipped ({show(due, tz)})."


def moved(
    name: str,
    job_key: str,
    to: str,
    before: State,
    after: State,
    tz: tzinfo,
    *,
    from_: str | None = None,
) -> str:
    """Today's run moves. It is named by its slot's time and moves to the new change's time; `to`
    (what the person typed) is used only when no change can be found. `to` and `from_` (the
    request's "from") pick the change (`_move_made`)."""
    change = _move_made(before, after, job_key, to, from_, tz)
    due = change.new_due_at if change else None
    when = to if due is None else show_time(due, tz)
    if change is None or change.slot is None:
        return f"Today's run of {name} moves to {when}."
    return f"Today's {show_time(change.slot, tz)} run of {name} moves to {when}."


def followers(jobs: Mapping[str, Job], job_key: str) -> list[Job]:
    """The jobs that start after this job, on or off."""
    return [
        job for job in jobs.values() if isinstance(job.start, After) and job.start.job == job_key
    ]


def off_warnings(jobs: Mapping[str, Job], job_key: str) -> list[str]:
    return [
        f"Warning: {job.name} starts after it and will not start by itself until it is on again."
        for job in followers(jobs, job_key)
        if job.on
    ]


def shared_changes(stored: Mapping[str, str | None], table: Mapping[str, str | None]) -> list[str]:
    """What saving the shared things `table` would change in the `stored` ones, one sentence a
    thing that differs, in key order; none when they are the same."""
    lines: list[str] = []
    for key in sorted(stored.keys() | table.keys()):
        if key not in table:
            lines.append(f"{key} will be removed.")
            continue
        name = table[key]
        if key not in stored:
            lines.append(
                f"{key} will be added." if name is None else f"{key} will be added, named {name}."
            )
        elif name != stored[key]:
            lines.append(
                f"{key} will lose its name." if name is None else f"{key} will be renamed {name}."
            )
    return lines


def _unknown(request: Request) -> ValueError:
    return ValueError(f"no sentence for a {request.kind} request")


NOTHING_CHANGED = "Nothing was changed."  # what a request that changed nothing says once done


def done(request: Request, name: str, before: State, after: State, tz: tzinfo) -> list[str]:
    """What to say once the request is done."""
    key = request.job_key or ""
    match request.kind:
        case "run_now":
            return [f"{name} is starting."]
        case "stop":
            return [f"{name} is being stopped."]
        case "skip":
            return [skipped(name, key, before, after, tz)]
        case "move":
            to = str(request.args.get("to", ""))
            from_ = request.args.get("from")
            return [moved(name, key, to, before, after, tz, from_=from_)]
        case "on":
            return [f"{name} is on."]
        case "off":
            return [f"{name} is off.", *off_warnings(after.jobs, key)]
        case "save_job":
            return [f"{name} is saved."]
        case "remove_job":
            return [f"{name} is removed."]
        case "set_shared":
            return ["The shared things are saved."]
        case _:
            raise _unknown(request)


def will(request: Request, name: str, before: State, after: State, tz: tzinfo) -> str:
    """What the request will do, said before it is sent."""
    match request.kind:
        case "run_now":
            if request.args.get("with_followers"):
                return f"{name} will be asked to run now, and then the jobs that start after it."
            return f"{name} will be asked to run now."
        case "stop":
            return f"{name} will be stopped."
        case "skip" | "move":
            return done(request, name, before, after, tz)[0]
        case "on":
            return f"{name} will be on. Its times count from now."
        case "off":
            return f"{name} will be off until it is turned on again."
        case "save_job":
            return f"{name} will be saved."
        case "remove_job":
            return f"{name} will be removed. Its past runs are kept."
        case "set_shared":
            return "The shared things will be saved."
        case _:
            raise _unknown(request)


def not_done(request: Request, outcome: str, reason: str | None) -> tuple[str, int]:
    """Say why a request `ask.send` gave back is not done: the sentence and the exit code."""
    if outcome == "refused" and reason is not None:
        return f"Not done: {reason if reason.endswith('.') else reason + '.'}", 1
    if outcome == "not running":
        return "The scheduler is not running.", 1
    if request.kind in ask.NOW_OR_NEVER:
        return "Not done: the scheduler did not answer.", 1
    return "Saved. The scheduler has not picked it up yet.", 0
