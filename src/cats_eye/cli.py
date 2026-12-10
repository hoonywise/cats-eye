import argparse
import getpass
import os
import re
import sqlite3
import sys
import time
import tomllib
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta, tzinfo
from pathlib import Path

from cats_eye import (
    __version__,
    db,
    doctor,
    jobsfile,
    keeper,
    logs,
    mail,
    paths,
    proc,
    runner,
    scheduler,
    secrets,
    setup_cmd,
    store,
    today,
)
from cats_eye.clock import Clock, SystemClock, local_zone, show, show_time
from cats_eye.model import After, Change, JobsFile, Request

ANSWER_WAIT_S = 10.0  # how long a command waits for a running scheduler to answer a request
_ASK_EVERY_S = 0.2
STOP_WAIT_S = 60.0  # how long `restart` waits to see a scheduler that accepted it stop
SAY_WAITING_AFTER_S = 3.0  # `restart` says it is waiting once it has waited this long


def _scheduler(args: argparse.Namespace) -> int:
    return scheduler.run(paths.home(str(args.home) if args.home else None), args.clock)


def _keeper(args: argparse.Namespace) -> int:
    return keeper.run(paths.home(str(args.home) if args.home else None), args.clock)


def _run(args: argparse.Namespace) -> int:
    return runner.run(paths.home(str(args.home) if args.home else None), args.run_id, args.clock)


def _setup(args: argparse.Namespace) -> int:
    home = paths.home(str(args.home) if args.home else None)
    code, out = setup_cmd.command(sys.platform, os.environ, sys.executable, home)
    print(out)
    return code


def _doctor(args: argparse.Namespace) -> int:
    override = str(args.home) if args.home else None
    try:
        home = paths.home(override)
    except OSError as error:
        results = [doctor.folder_cannot_be_made(paths.chosen_home(override), error)]
    else:
        results = doctor.checks(home, args.clock)
    labels = {"ok": "ok", "warn": "WARN", "fail": "FAIL"}
    for result in results:
        print(f"{labels[result.level]:<4}  {result.text}")
    return 1 if any(result.level == "fail" for result in results) else 0


_ADDRESS = re.compile(r"[^@\s]+@[^@\s]+")


def _port(text: str) -> int:
    try:
        number = int(text)
    except ValueError:
        number = 0
    if not 1 <= number <= 65535:
        raise argparse.ArgumentTypeError("a port is a number from 1 to 65535")
    return number


def _mail_set(args: argparse.Namespace) -> int:
    home = paths.home(str(args.home) if args.home else None)
    recipients = tuple(part.strip() for part in args.to.split(",") if part.strip())
    if not recipients:
        print("Give at least one address after --to.", file=sys.stderr)
        return 2
    for address in (args.sender, *recipients):
        if not _ADDRESS.fullmatch(address):
            print(f"{address!r} is not an email address, so nothing was changed.", file=sys.stderr)
            return 2
    if args.password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        password = getpass.getpass("Mail password: ")
    if not password:
        print("No password was given, so nothing was changed.", file=sys.stderr)
        return 1
    settings = mail.Settings(
        args.server, args.port, args.user or args.sender, args.sender, recipients
    )
    try:
        secrets.put(mail.PASSWORD_NAME, password)
    except secrets.Unavailable as error:
        print(f"The password was not saved: {error}.", file=sys.stderr)
        return 1
    conn = db.connect(home)
    try:
        mail.save(conn, settings)
    finally:
        conn.close()
    print(f"Mail is set up to send from {settings.sender}.")
    return 0


def _mail_show(args: argparse.Namespace) -> int:
    home = paths.home(str(args.home) if args.home else None)
    conn = db.connect(home)
    try:
        settings = mail.load(conn)
    finally:
        conn.close()
    if settings is None:
        print("Mail is not set up.")
        return 1
    try:
        stored = "stored" if secrets.get(mail.PASSWORD_NAME) else "not stored"
    except secrets.Unavailable as error:
        stored = f"cannot be checked ({error})"
    print(f"server: {settings.server}")
    print(f"port: {settings.port}")
    print(f"user: {settings.user}")
    print(f"from: {settings.sender}")
    print(f"to: {', '.join(settings.to)}")
    print(f"password: {stored}")
    return 0


def _mail_test(args: argparse.Namespace) -> int:
    home = paths.home(str(args.home) if args.home else None)
    conn = db.connect(home)
    try:
        settings = mail.load(conn)
        mail.send_now(conn, "cats-eye: test", "This is a test from cats-eye.")
    except Exception as error:
        safe = (mail.SendFailed, mail.NotSetUp, secrets.Unavailable)
        print(f"Not sent: {error if isinstance(error, safe) else type(error).__name__}.")
        return 1
    finally:
        conn.close()
    recipients = ", ".join(settings.to) if settings else ""
    print(f"Sent a test email to {recipients}.")
    return 0


# ---------------------------------------------------------------- jobs, today, runs, controls


class _Stop(Exception):
    """A command cannot go on; `main` prints the sentence and returns the code."""

    def __init__(self, message: str, code: int) -> None:
        super().__init__(message)
        self.message = message
        self.code = code


def _home(args: argparse.Namespace) -> Path:
    return paths.home(str(args.home) if args.home else None)


def _zone(args: argparse.Namespace) -> tzinfo:
    """The zone to show and read times in: the one `main` was given, else the PC's."""
    if args.tz is None:
        try:
            args.tz = local_zone()
        except Exception:  # tzlocal raises several kinds of error
            raise _Stop(scheduler.NO_ZONE, 4) from None
    return args.tz


@contextmanager
def _database(args: argparse.Namespace) -> Iterator[sqlite3.Connection]:
    conn = db.connect(_home(args))
    try:
        yield conn
    finally:
        conn.close()


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _name(conn: sqlite3.Connection, key: str) -> str:
    job = store.get_job(conn, key)
    return key if job is None else job.name


def _read_jobs_file(path: Path) -> str:
    try:
        # utf-8-sig: Windows tools often put a byte-order mark first, which is not part of the text.
        return path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        raise _Stop(
            f"{path} is not saved as UTF-8 text. Save it as UTF-8 and load it again.", 2
        ) from None
    except OSError as error:
        why = error.strerror or type(error).__name__
        raise _Stop(f"The file {path} could not be read: {why}.", 2) from None


def _jobs_load(args: argparse.Namespace) -> int:
    text = _read_jobs_file(args.file)
    try:
        parsed = jobsfile.parse(text)
    except jobsfile.Problems as error:
        print("\n".join(error.problems))
        return 2
    if not parsed.jobs and not args.allow_empty:
        print(
            f"{args.file} has no jobs in it. Loading it would remove every job, so nothing was "
            "loaded. To remove them all on purpose, add --allow-empty."
        )
        return 2
    for job in parsed.jobs.values():
        if not Path(job.folder).is_dir():
            print(f"Warning: the folder of {job.name} does not exist: {job.folder}")
    # The file as it was read, not `jobsfile.to_dict(parsed)`: that drops defaults, and a reload
    # turns a job back on only when the file says `on = true`.
    request = Request("load_jobs", None, {"file": tomllib.loads(text)})
    with _database(args) as conn:
        return _carry_out(
            args, conn, request, lambda: [f"{_count(len(parsed.jobs), 'job')} loaded."]
        )


def _jobs_save(args: argparse.Namespace) -> int:
    if args.file.exists() and not args.force:
        print(f"Not saved: {args.file} already exists. Use --force to replace it.")
        return 1
    with _database(args) as conn:
        jobs = store.jobs(conn)
        text = jobsfile.dump(JobsFile(jobs, store.shared(conn)))
    try:
        args.file.write_text(text, encoding="utf-8")
    except OSError as error:
        why = error.strerror or type(error).__name__
        print(f"Not saved: {args.file} could not be written: {why}.")
        return 1
    print(f"{_count(len(jobs), 'job')} saved to {args.file}.")
    return 0


def _jobs_list(args: argparse.Namespace) -> int:
    with _database(args) as conn:
        lines = today.job_lines(conn, _zone(args))
    print("\n".join(lines) if lines else today.NO_JOBS)
    return 0


def _today(args: argparse.Namespace) -> int:
    with _database(args) as conn:
        now, tz = args.clock.now(), _zone(args)
        for line in today.header(conn, now, tz):
            print(line)
        rows = today.rows(conn, now, tz)
    if rows:
        print()
    width_time = max((len(row.time) for row in rows), default=0)
    width_job = max((len(row.job) for row in rows), default=0)
    for row in rows:
        print(f"{row.time:<{width_time}}  {row.job:<{width_job}}  {row.what}".rstrip())
    return 0


def _runs(args: argparse.Namespace) -> int:
    with _database(args) as conn:
        if args.job is not None and store.get_job(conn, args.job) is None:
            print(f'There is no job called "{args.job}".')
            return 1
        for line in today.run_lines(conn, args.clock.now(), _zone(args), args.job, args.days):
            print(line)
    return 0


def _positive(text: str) -> int:
    try:
        number = int(text)
    except ValueError:
        number = 0
    if number < 1:
        raise argparse.ArgumentTypeError("give a number of days from 1 up")
    return number


_LIVE_ONLY = frozenset({"shutdown"})  # only a running scheduler can carry these out
# Requests that must not take effect later, when the person has forgotten them: cancelled when
# no scheduler answers in time.
_NOW_OR_NEVER = frozenset({"run_now", "shutdown"})


def _answer_here(
    args: argparse.Namespace,
    conn: sqlite3.Connection,
    home: Path,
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
        logs.setup(home, "scheduler")  # a refusal can point the person at this log
        scheduler.handle_requests(conn, args.clock.now(), tz, live=False)
    finally:
        lock.release()
    return True


def _send(
    args: argparse.Namespace, conn: sqlite3.Connection, request: Request
) -> tuple[str, str | None]:
    """Add the request and get it answered. With no scheduler running (its lock is free) this
    process answers it; otherwise it waits for the scheduler. The outcome is "done", "refused"
    (with the reason), "cancelled" (a run-now or restart nobody answered), "not running" (a
    restart with no scheduler to stop) or "new" (still waiting)."""
    home, tz = _home(args), _zone(args)
    request_id = store.add_request(conn, request, args.clock.now())
    live_only = request_id if request.kind in _LIVE_ONLY else None
    here = False
    deadline = time.monotonic() + ANSWER_WAIT_S
    while True:
        # Each look tries the lock again: a holder that let go meanwhile means no scheduler is
        # running after all, and this process answers.
        if _answer_here(args, conn, home, tz, cancel=live_only):
            here = True
            break
        if store.request_result(conn, request_id)[0] != "new" or time.monotonic() >= deadline:
            break
        time.sleep(_ASK_EVERY_S)
    if request.kind in _NOW_OR_NEVER:
        store.cancel_request(conn, request_id)  # nothing when it was answered
    outcome, reason = store.request_result(conn, request_id)
    if here and outcome == "cancelled":
        # Cancelled by this process, so no scheduler had it. One that answered it and then let
        # go of the lock left it done.
        return "not running", None
    return outcome, reason


def _carry_out(
    args: argparse.Namespace,
    conn: sqlite3.Connection,
    request: Request,
    said: Callable[[], list[str]],
) -> int:
    """Send the request; print `said()` when it is done, and the reason when it is not."""
    outcome, reason = _send(args, conn, request)
    if outcome == "done":
        for line in said():
            print(line)
        return 0
    return _not_done(request, outcome, reason)


def _not_done(request: Request, outcome: str, reason: str | None) -> int:
    """Say why a request `_send` gave back is not done; the command's exit code."""
    if outcome == "refused" and reason is not None:
        print(f"Not done: {reason if reason.endswith('.') else reason + '.'}")
        return 1
    if outcome == "not running":
        print("The scheduler is not running.")
        return 1
    if request.kind in _NOW_OR_NEVER:
        print("Not done: the scheduler did not answer.")
        return 1
    print("Saved. The scheduler has not picked it up yet.")
    return 0


def _control(
    args: argparse.Namespace, kind: str, said: Callable[[str], str], **request_args: object
) -> int:
    """A control on one job: `said` gives the sentence for the job's name."""
    with _database(args) as conn:
        request = Request(kind, args.job, request_args)
        return _carry_out(args, conn, request, lambda: [said(_name(conn, args.job))])


def _run_now(args: argparse.Namespace) -> int:
    followers = {"with_followers": True} if args.and_after else {}
    return _control(args, "run_now", lambda name: f"{name} is starting.", **followers)


def _stop(args: argparse.Namespace) -> int:
    return _control(args, "stop", lambda name: f"{name} is being stopped.")


KEEPER_SEEN_WITHIN = timedelta(minutes=10)  # two keep-alive passes: `restart` relies on it


def _keep_alive_works(conn: sqlite3.Connection, now: datetime) -> bool:
    """The keep-alive checked in within KEEPER_SEEN_WITHIN and the scheduler has not found it
    silent, so something will start the scheduler again."""
    beat = store.heartbeat(conn, "keeper")
    return (
        beat is not None
        and now - beat.beat_at < KEEPER_SEEN_WITHIN
        and store.get_setting(conn, scheduler.KEEPALIVE_PROBLEM) is None
    )


def _same_process(a: store.Heartbeat, b: store.Heartbeat) -> bool:
    return (a.pid, a.started_at) == (b.pid, b.started_at)


def _still_running(conn: sqlite3.Connection, before: store.Heartbeat | None) -> int | None:
    """After a scheduler accepted a shutdown request: None once it is seen to stop, else the
    process id of the scheduler still running.

    The scheduler is known by its heartbeat's process and start moment: the heartbeat that was
    there when the request was made (`before`), else the one there once it was answered. It has
    stopped when that heartbeat is gone (a scheduler that stops removes it) or another process's
    stands in its place (the keep-alive started a new scheduler once it let go of its lock), so
    a new scheduler starting at once cannot hide the stop. It is still running when the same
    process beats again after it answered, since one that stops never beats after the tick that
    accepted, or when it has done neither within STOP_WAIT_S: a scheduler that is stopping may
    still be finishing that tick, whose mail alone can take 30 seconds a step. No lock is taken:
    a new scheduler may be waiting for it. A wait longer than SAY_WAITING_AFTER_S is said, once,
    so the command is not silent while it waits."""
    answered = store.heartbeat(conn, "scheduler")
    watched = before or answered
    if watched is None or answered is None or not _same_process(answered, watched):
        return None
    began = time.monotonic()
    said = False
    while time.monotonic() - began < STOP_WAIT_S:
        if not said and time.monotonic() - began >= SAY_WAITING_AFTER_S:
            print("Waiting for the scheduler to stop...", flush=True)
            said = True
        time.sleep(_ASK_EVERY_S)
        beat = store.heartbeat(conn, "scheduler")
        if beat is None or not _same_process(beat, watched):
            return None
        if beat.beat_at != answered.beat_at:
            break
    return watched.pid


def _restart(args: argparse.Namespace) -> int:
    """Stop the scheduler for the keep-alive to start again. Refused, sending nothing, when
    nothing would start it again, unless forced (also the way to stop it with no keep-alive).

    Done only once the scheduler is seen to stop (`_still_running`): a scheduler running an older
    version accepts the request but has no way to stop, so it is named, with what to do."""
    with _database(args) as conn:
        works = _keep_alive_works(conn, args.clock.now())
        if not works and not args.force:
            print(
                "Not done: the keep-alive is not checking in, so nothing would start the "
                "scheduler again. Run: python -m cats_eye doctor"
            )
            return 1
        request = Request("shutdown")
        before = store.heartbeat(conn, "scheduler")
        outcome, reason = _send(args, conn, request)
        if outcome != "done":
            return _not_done(request, outcome, reason)
        pid = _still_running(conn, before)
        if pid is not None:
            then = (
                "the keep-alive then starts the current version"
                if works
                else "nothing will start the scheduler again until you start it or fix the "
                "keep-alive"
            )
            print(
                f"Not done: the scheduler (process {pid}) accepted the restart but is still "
                "running. It may be an older version of cats-eye that cannot restart itself. "
                f"End that process, or restart the PC; {then}."
            )
            return 1
        if works:
            print("The scheduler is stopping. The keep-alive starts it again within 5 minutes.")
        else:
            print(
                "The scheduler is stopping. Nothing will start it again until you start it or "
                "fix the keep-alive."
            )
        return 0


def _changes(args: argparse.Namespace, conn: sqlite3.Connection, kind: str) -> dict[int, Change]:
    state = store.load_state(conn, args.clock.now())
    return {c.id: c for c in state.changes if c.job_key == args.job and c.kind == kind}


def _skip(args: argparse.Namespace) -> int:
    tz = _zone(args)
    with _database(args) as conn:
        before = _changes(args, conn, "skip")

        def said() -> list[str]:
            name = _name(conn, args.job)
            # The change the request made; a job that starts after another has no slot and no time.
            made = [c for c in _changes(args, conn, "skip").values() if before.get(c.id) != c]
            slot = max(made, key=lambda c: c.id).slot if made else None
            if slot is None:
                return [f"The next run of {name} will be skipped."]
            moved = [c for c in _changes(args, conn, "move").values() if c.slot == slot]
            due = next((c.new_due_at for c in moved if c.new_due_at), slot)
            return [f"The next run of {name} will be skipped ({show(due, tz)})."]

        return _carry_out(args, conn, Request("skip", args.job), said)


def _move(args: argparse.Namespace) -> int:
    request_args = {"to": args.to, **({"from": args.from_} if args.from_ else {})}
    tz = _zone(args)
    with _database(args) as conn:
        before = _changes(args, conn, "move")

        def said() -> list[str]:
            # The change the request made: the one that is new, or that now says something new.
            made = [c for c in _changes(args, conn, "move").values() if before.get(c.id) != c]
            due = max(made, key=lambda c: c.id).new_due_at if made else None
            when = args.to if due is None else show_time(due, tz)
            return [f"Today's run of {_name(conn, args.job)} moves to {when}."]

        return _carry_out(args, conn, Request("move", args.job, request_args), said)


def _on(args: argparse.Namespace) -> int:
    return _control(args, "on", lambda name: f"{name} is on.")


def _off(args: argparse.Namespace) -> int:
    with _database(args) as conn:

        def said() -> list[str]:
            lines = [f"{_name(conn, args.job)} is off."]
            for job in store.jobs(conn).values():
                if job.on and isinstance(job.start, After) and job.start.job == args.job:
                    lines.append(
                        f"Warning: {job.name} starts after it and will not start by itself "
                        "until it is on again."
                    )
            return lines

        return _carry_out(args, conn, Request("off", args.job), said)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m cats_eye", description="A small job scheduler."
    )
    parser.add_argument("--version", action="version", version=f"cats-eye {__version__}")
    parser.add_argument("--home", type=Path, help="the data folder (overrides CATS_EYE_HOME)")
    # Every command is a subparser with set_defaults(func=...), where func(args) -> int.
    commands = parser.add_subparsers(dest="command", title="commands")
    commands.add_parser("scheduler", help="run the scheduler").set_defaults(func=_scheduler)
    commands.add_parser("keeper", help="start the scheduler if it is not running").set_defaults(
        func=_keeper
    )
    run = commands.add_parser("run", help="run one try of a run (the scheduler starts this)")
    run.add_argument("run_id", type=int)
    run.set_defaults(func=_run)
    commands.add_parser("setup", help="print the keep-alive registration for Windows").set_defaults(
        func=_setup
    )
    commands.add_parser("doctor", help="check what commonly goes wrong on this PC").set_defaults(
        func=_doctor
    )
    mail_parser = commands.add_parser("mail", help="set up and test the email for alerts")
    mail_commands = mail_parser.add_subparsers(
        dest="mail_command", title="mail commands", required=True
    )
    mail_set = mail_commands.add_parser("set", help="save the mail settings and password")
    mail_set.add_argument("--server", required=True)
    mail_set.add_argument("--port", type=_port, default=587)
    mail_set.add_argument("--user", help="the sign-in name (default: the --from address)")
    mail_set.add_argument("--from", dest="sender", required=True, metavar="ADDRESS")
    mail_set.add_argument("--to", required=True, metavar="A[,B]", help="one or more addresses")
    mail_set.add_argument(
        "--password-stdin", action="store_true", help="read the password from standard input"
    )
    mail_set.set_defaults(func=_mail_set)
    mail_commands.add_parser("show", help="show the settings, never the password").set_defaults(
        func=_mail_show
    )
    mail_commands.add_parser("test", help="send one test email").set_defaults(func=_mail_test)
    jobs_parser = commands.add_parser("jobs", help="load, save and list the jobs")
    jobs_commands = jobs_parser.add_subparsers(
        dest="jobs_command", title="jobs commands", required=True
    )
    load = jobs_commands.add_parser("load", help="read a jobs file and make its jobs the jobs")
    load.add_argument("file", type=Path)
    load.add_argument(
        "--allow-empty", action="store_true", help="load a file with no jobs, removing every job"
    )
    load.set_defaults(func=_jobs_load)
    save = jobs_commands.add_parser("save", help="write the jobs to a jobs file")
    save.add_argument("file", type=Path)
    save.add_argument("--force", action="store_true", help="replace the file if it exists")
    save.set_defaults(func=_jobs_save)
    jobs_commands.add_parser("list", help="every job and how it starts").set_defaults(
        func=_jobs_list
    )
    commands.add_parser(
        "today", help="what is running, what is next, and what went wrong"
    ).set_defaults(func=_today)
    runs = commands.add_parser("runs", help="the history of runs, newest first")
    runs.add_argument("job", nargs="?", help="only this job")
    runs.add_argument("--days", type=_positive, default=5, help="how many days back (default 5)")
    runs.set_defaults(func=_runs)
    run_now = commands.add_parser("run-now", help="run a job now")
    run_now.add_argument("job")
    run_now.add_argument("--and-after", action="store_true", help="start the jobs after it too")
    run_now.set_defaults(func=_run_now)
    for name, helptext, func in (
        ("stop", "stop a job that is running or waiting", _stop),
        ("skip", "skip the next run of a job", _skip),
        ("on", "turn a job on", _on),
        ("off", "turn a job off", _off),
    ):
        control = commands.add_parser(name, help=helptext)
        control.add_argument("job")
        control.set_defaults(func=func)
    move = commands.add_parser("move", help="move today's next run of a job to another time")
    move.add_argument("job")
    move.add_argument("--to", required=True, metavar="HH:MM")
    move.add_argument("--from", dest="from_", metavar="HH:MM", help="which of today's runs")
    move.set_defaults(func=_move)
    restart = commands.add_parser(
        "restart", help="stop the scheduler; the keep-alive starts it again"
    )
    restart.add_argument(
        "--force", action="store_true", help="stop it even when no keep-alive would start it again"
    )
    restart.set_defaults(func=_restart)
    return parser


def main(
    argv: Sequence[str] | None = None, *, clock: Clock | None = None, tz: tzinfo | None = None
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    # Commands read the time from args.clock and the zone from args.tz, so tests can pass their own.
    args.clock = clock or SystemClock()
    args.tz = tz
    func = getattr(args, "func", None)
    if func is None:
        parser.print_help()
        return 2
    try:
        return func(args)
    except _Stop as stop:
        print(stop.message)
        return stop.code
