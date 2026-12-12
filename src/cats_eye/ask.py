"""Send a request and wait for its answer: one way for the command line and the dashboard."""

import sqlite3
import time
from datetime import datetime, tzinfo
from pathlib import Path

from cats_eye import logs, paths, proc, scheduler, store
from cats_eye.clock import Clock
from cats_eye.model import Request

ANSWER_WAIT_S = 10.0  # how long to wait for a running scheduler to answer a request
ASK_EVERY_S = 0.2
LIVE_ONLY = frozenset({"shutdown"})  # only a running scheduler can carry these out
# Requests that must not take effect later, when the person has forgotten them, and changes to
# the jobs or the shared things, which the rules can refuse when they are carried out, where no
# one would see it: cancelled when no scheduler answers in time.
NOW_OR_NEVER = frozenset(
    {"run_now", "shutdown", "save_job", "remove_job", "set_shared", "load_jobs"}
)


def scheduler_is_live(conn: sqlite3.Connection, now: datetime) -> bool:
    beat = store.heartbeat(conn, "scheduler")
    return beat is not None and scheduler.heartbeat_is_fresh(beat.beat_at, now)


def _answer_here(
    conn: sqlite3.Connection,
    home: Path,
    clock: Clock,
    tz: tzinfo,
    *,
    cancel: int | None = None,
) -> bool:
    """Answer the pending requests in this process if no scheduler holds the lock; True if so.
    `cancel` is a request only a running scheduler can carry out: it is cancelled first, so the
    next scheduler to start does not obey it."""
    lock = proc.Lock.acquire(paths.lock_file(home))
    if lock is None:
        return False
    try:
        if cancel is not None:
            store.cancel_request(conn, cancel)
        # A refusal can point the person at the scheduler's log, so the answers are written there;
        # only while the lock is held, which one thread at a time can hold. The dashboard lives on
        # after it, and must not keep that log open.
        with logs.scoped(home, "scheduler"):
            scheduler.handle_requests(conn, clock.now(), tz, live=False)
    finally:
        lock.release()
    return True


def send(
    conn: sqlite3.Connection,
    home: Path,
    request: Request,
    clock: Clock,
    tz: tzinfo,
    *,
    wait_s: float | None = None,
) -> tuple[str, str | None]:
    """Add the request and get it answered. With no scheduler running (its lock is free) this
    process answers it; otherwise it waits for the scheduler (`wait_s`, else ANSWER_WAIT_S). The
    outcome is "done", "refused" (with the reason), "cancelled" (a request of NOW_OR_NEVER nobody
    answered), "not running" (a restart with no scheduler to stop) or "new" (still waiting)."""
    wait = ANSWER_WAIT_S if wait_s is None else wait_s
    request_id = store.add_request(conn, request, clock.now())
    live_only = request_id if request.kind in LIVE_ONLY else None
    here = False
    deadline = time.monotonic() + wait
    while True:
        # Each look tries the lock again: a holder that let go meanwhile means no scheduler is
        # running after all, and this process answers.
        if _answer_here(conn, home, clock, tz, cancel=live_only):
            here = True
            break
        if store.request_result(conn, request_id)[0] != "new" or time.monotonic() >= deadline:
            break
        time.sleep(ASK_EVERY_S)
    if request.kind in NOW_OR_NEVER:
        store.cancel_request(conn, request_id)  # nothing when it was answered
    outcome, reason = store.request_result(conn, request_id)
    if here and outcome == "cancelled":
        # Cancelled by this process, so no scheduler had it. One that answered it and then let
        # go of the lock left it done.
        return "not running", None
    return outcome, reason
