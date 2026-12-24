import argparse
import getpass
import os
import sqlite3
import sys
import time
import tomllib
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, tzinfo
from pathlib import Path, PurePath

from cats_eye import (
    __version__,
    ask,
    connections,
    dashboard,
    db,
    doctor,
    jobsfile,
    keeper,
    mail,
    paths,
    proc,
    rules,
    runner,
    said,
    scheduler,
    secrets,
    setup_cmd,
    sql_launch,
    store,
    stored_secrets,
    today,
    tray,
)
from cats_eye.clock import Clock, SystemClock, local_zone, to_text
from cats_eye.connections import KINDS
from cats_eye.model import JobsFile, Request, State

STOP_WAIT_S = 60.0  # how long `restart` waits to see a scheduler that accepted it stop
SAY_WAITING_AFTER_S = 3.0  # `restart` says it is waiting once it has waited this long
DASHBOARD_STOP_WAIT_S = 15.0  # how long `restart dashboard` waits to see the dashboard stop
TRAY_START_WAIT_S = 10.0  # how long a command waits to see the tray icon it started
# why a tray icon that was asked to close may still be there, and what to do
ICON_HELD = "It may have been started as an administrator: right-click it and close it there."


def _scheduler(args: argparse.Namespace) -> int:
    return scheduler.run(paths.home(str(args.home) if args.home else None), args.clock)


def _dashboard(args: argparse.Namespace) -> int:
    # Imported here, so Flask and Waitress are needed by this command only.
    from cats_eye.dashboard import process

    return process.run(
        paths.home(str(args.home) if args.home else None), args.clock, port=args.port
    )


def _tray(args: argparse.Namespace) -> int:
    """`tray` shows the icon until it is closed. `tray on` makes it start at each sign-in and
    starts it now; `tray off` undoes both."""
    if tray.PLATFORM != "win32":
        return _windows_only()
    if args.what == "on":
        return _tray_on(args)
    if args.what == "off":
        return _tray_off(args)
    # Imported here, and its names unknown to a type checker elsewhere: they exist on Windows only.
    from cats_eye import tray_win

    show = tray_win.show  # pyright: ignore[reportAttributeAccessIssue]
    windowless = tray.is_windowless(Path(sys.executable))
    return show(_home(args), args.clock, _zone(args), windowless=windowless)


def _windows_only() -> int:
    print("The tray icon is Windows only.")
    return 1


def _tray_on(args: argparse.Namespace) -> int:
    """Save the command that starts the icon at each sign-in, then start the icon now when none is
    showing."""
    home = _home(args)
    parts = tray.windows_parts(home)
    python = tray.python_to_use(Path(sys.executable), parts.signed)
    value = tray.run_value(python, home)
    length = tray.run_length(value)
    if length > tray.RUN_LIMIT:
        print(
            f"Not done: the command to start the icon at sign-in is {length} characters long, "
            f"and Windows runs none longer than {tray.RUN_LIMIT}. Use a data folder or a Python "
            "with a shorter path, or start the icon after each sign-in with: "
            "python -m cats_eye tray"
        )
        return 1
    replaced = _folder_of_another(_sign_in_value(parts), home)
    try:
        parts.key.set(value)
    except OSError as error:
        print(f"Not done: the sign-in value could not be saved: {_why(error)}.")
        return 1
    print("Saved, for the tray icon to start at each sign-in, as the value cats-eye in")
    print(r"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Run:")
    print(f"  {value}")
    if replaced is not None:
        print(f"It replaces the one for the data folder {replaced}.")
    # `tray off` for another data folder than this one would leave the value.
    given = f"--home {setup_cmd.windows_quoted(str(home))} " if args.home else ""
    print(f"To undo this, run: python -m cats_eye {given}tray off")
    if not tray.is_windowless(python):
        print(
            "pythonw.exe is missing or not signed, so the tray starts through python.exe: a "
            "window shows for a moment at sign-in."
        )
    policy = parts.key.policy_off()
    if policy:
        print(
            "A policy keeps programs from starting at sign-in on this PC, so start the icon "
            "after each sign-in with: python -m cats_eye tray"
        )
    code = 0
    if parts.showing():
        print("The tray icon is already showing.")
    else:
        code = _start_icon(parts, python, home, "The tray icon is showing.")
    if not policy and parts.key.switched_off():
        # Only said: that switch is Windows' own, and the choice was the user's.
        print(
            "It is switched off in Windows' Startup apps, so it will not start at sign-in until "
            "you switch it on in Settings > Apps > Startup."
        )
    return code


def _tray_off(args: argparse.Namespace) -> int:
    """Remove the value that starts the icon at sign-in, unless it starts another data folder's,
    and close the icon of this session. Each is done whatever became of the other."""
    home = _home(args)
    parts = tray.windows_parts(home)
    code = 0
    try:
        other = _folder_of_another(parts.key.get(), home)
        if other is not None:
            print(
                f"The sign-in value starts the icon of another data folder ({other}), so it was "
                "left. To remove it, run: python -m cats_eye "
                f"--home {setup_cmd.windows_quoted(other)} tray off"
            )
        elif parts.key.delete():
            print("The sign-in value is removed: the tray icon no longer starts at sign-in.")
        else:
            print("The tray icon was not set to start at sign-in.")
    except OSError as error:
        print(f"The sign-in value could not be removed: {_why(error)}.")
        code = 1
    if not parts.showing():
        print("No tray icon was showing in this session.")
    elif _icon_closes(parts):
        print("The tray icon is closed.")
    else:
        print(f"The tray icon did not close. {ICON_HELD}")
        code = 1
    return code


def _sign_in_value(parts: tray.WindowsParts) -> str | None:
    """The saved command that starts an icon at sign-in; None too when it cannot be read."""
    try:
        return parts.key.get()
    except OSError:
        return None


def _folder_of_another(value: str | None, home: Path) -> str | None:
    """The data folder whose icon a sign-in value starts, when that is not `home`'s; None too for
    a value that no data folder can be read from."""
    folder = doctor.home_argument(value) if value is not None else None
    if folder is None or '"' in folder or doctor.same_folder(folder, str(home)):
        return None
    return folder


def _icon_closes(parts: tray.WindowsParts) -> bool:
    """Ask a showing icon to close; False when it still shows after `close`'s wait."""
    return parts.close() or not parts.showing()  # it may have been closed by hand just before


def _start_icon(parts: tray.WindowsParts, python: PurePath, home: Path, done: str) -> int:
    """Start the icon and print `done` once it is showing, else that it did not start; the
    command's exit code."""
    why = ""
    try:
        parts.start(tray.command(python, home))
    except OSError as error:
        why = f": {_why(error)}"
    except proc.CannotStart as error:
        why = f": {error}"
    else:
        began = time.monotonic()
        while time.monotonic() - began < TRAY_START_WAIT_S:
            if parts.showing():
                print(done)
                return 0
            time.sleep(0.1)
    logs = paths.logs_dir(home)
    print(f"The tray icon did not start{why}. See {logs / 'tray.out'} and {logs / 'tray.log'}.")
    return 1


def _why(error: OSError) -> str:
    return error.strerror or type(error).__name__


def _keeper(args: argparse.Namespace) -> int:
    return keeper.run(paths.home(str(args.home) if args.home else None), args.clock)


def _run(args: argparse.Namespace) -> int:
    return runner.run(paths.home(str(args.home) if args.home else None), args.run_id, args.clock)


def _sql(args: argparse.Namespace) -> int:
    from cats_eye import sql  # SQLAlchemy loads only for this command

    return sql.main(paths.home(str(args.home) if args.home else None), args.what, args.target)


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
    for result in results:
        print(f"{doctor.LABELS[result.level]:<4}  {result.text}")
    return 1 if any(result.level == "fail" for result in results) else 0


def _port(text: str) -> int:
    try:
        number = int(text)
    except ValueError:
        number = 0
    if not 1 <= number <= 65535:
        raise argparse.ArgumentTypeError("a port is a number from 1 to 65535")
    return number


def _dashboard_port(args: argparse.Namespace) -> int:
    """Show the dashboard's address, or save another port for it to use from its next start.

    The address of a running dashboard is the port it opened, which differs from the saved one
    after `port <number>` until it restarts, or when it was started with --port: then both are
    named. With no dashboard running, the saved port's."""
    with _database(args) as conn:
        if args.number is None:
            print(_where_the_dashboard_is(conn, args.clock.now()))
            return 0
        store.set_setting(conn, dashboard.PORT_SETTING, str(args.number))
    print(
        f"The dashboard will be at {dashboard.address(args.number)} once it restarts. "
        "Run: python -m cats_eye restart dashboard"
    )
    return 0


def _where_the_dashboard_is(conn: sqlite3.Connection, now: datetime) -> str:
    saved = dashboard.port_of(conn)
    serving = dashboard.running_port(conn, now)
    if serving is None or serving == saved:
        return f"The dashboard is at {dashboard.address(saved)}"
    return (
        f"The dashboard is at {dashboard.address(serving)}. It will be at "
        f"{dashboard.address(saved)} once it restarts. Run: python -m cats_eye restart dashboard"
    )


def _mail_set(args: argparse.Namespace) -> int:
    home = paths.home(str(args.home) if args.home else None)
    try:
        settings = mail.read(args.server, args.port, args.user, args.sender, args.to)
    except ValueError as refused:
        print(refused, file=sys.stderr)
        return 2
    if args.password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        password = getpass.getpass("Mail password: ")
    if not password:
        print(mail.NO_PASSWORD, file=sys.stderr)
        return 1
    conn = db.connect(home)
    try:
        mail.save_with_password(conn, settings, password)
    except secrets.Unavailable as error:
        print(mail.password_not_saved(error), file=sys.stderr)
        return 1
    finally:
        conn.close()
    print(mail.set_up_words(settings.sender))
    return 0


def _secrets_do(args: argparse.Namespace, act: stored_secrets.Act) -> int:
    try:
        with _database(args) as conn:
            lines = stored_secrets.change(conn, act)
    except stored_secrets.Refused as refused:
        print(f"Not done: {refused}.", file=sys.stderr)
        return 1
    except sqlite3.Error as error:
        said = f"Not done: the database could not be written: {type(error).__name__}."
        # The password store is used before the row is written (`change`).
        if act.value is not None:
            said += " The kept copy may already be saved; run 'secrets list' to see."
        elif act.kind in ("forget", "remove"):
            said += " The kept copy may already be forgotten; run 'secrets list' to see."
        print(said, file=sys.stderr)
        return 1
    for line in lines:
        print(line)
    return 0


def _secrets_keep(args: argparse.Namespace) -> int:
    try:
        stored_secrets.check_name(args.name)  # before the value is asked for
        if args.stdin:
            value = _stdin_line()
        else:
            value = getpass.getpass("Value: ")
            stored_secrets.check_value(value)  # before it is asked for again
            if getpass.getpass("Again: ") != value:
                print("The two did not match, so nothing was changed.", file=sys.stderr)
                return 1
    except stored_secrets.Refused as refused:
        print(f"Not done: {refused}.", file=sys.stderr)
        return 1
    return _secrets_do(args, stored_secrets.Act("set", args.name, value=value))


def _stdin_line() -> str:
    """One line of standard input without its line end, read as UTF-8 (a byte-order mark
    allowed) whatever the console's code page: on Windows that would turn a UTF-8 "\u00e4" into
    two other letters. Bytes that are not UTF-8 are refused, and never shown."""
    try:
        return sys.stdin.buffer.readline().decode("utf-8-sig").rstrip("\r\n")
    except UnicodeDecodeError:
        raise stored_secrets.Refused("what was given on standard input is not UTF-8 text") from None


def _secrets_file(args: argparse.Namespace) -> int:
    if args.no_file:
        if args.path is not None or args.key is not None:
            print("Give a path and a key, or --no-file alone.", file=sys.stderr)
            return 2
        return _secrets_do(args, stored_secrets.Act("unfile", args.name))
    if args.path is None or args.key is None:
        print("Give a path and a key, or --no-file.", file=sys.stderr)
        return 2
    return _secrets_do(args, stored_secrets.Act("set", args.name, file=args.path, key=args.key))


def _secrets_forget(args: argparse.Namespace) -> int:
    return _secrets_do(args, stored_secrets.Act("forget", args.name))


def _secrets_remove(args: argparse.Namespace) -> int:
    return _secrets_do(args, stored_secrets.Act("remove", args.name))


def _kept_copy_words(secret: stored_secrets.Secret) -> str:
    return stored_secrets.kept_state(secret) or "none"


def _file_words(secret: stored_secrets.Secret) -> str:
    return f"{secret.file}, key {secret.file_key} ({stored_secrets.file_state(secret)})"


def _secrets_list(args: argparse.Namespace) -> int:
    with _database(args) as conn, store.one_reading(conn):
        defined = store.stored_secrets(conn)
        jobs = store.jobs(conn).values()
        connected = store.connections(conn).values()
    if not defined:
        print("There are no stored secrets.")
        return 0
    for name, secret in defined.items():
        users = stored_secrets.users(name, jobs, connected)
        print(name)
        print(f"  kept copy: {_kept_copy_words(secret)}")
        if secret.file is not None:
            print(f"  file: {_file_words(secret)}")
        print(f"  used by: {', '.join(users) if users else 'no job'}")
    return 0


def _connection_from(args: argparse.Namespace) -> connections.Connection:
    return connections.Connection(
        args.name,
        args.kind,
        user=args.user,
        password=args.password_secret,
        server=args.server,
        port=args.port,
        database=args.database,
        tns=args.tns,
        tns_folder=args.tns_folder,
        url=args.url,
        thick=args.thick,
        client_folder=args.client_folder,
    )


def _connections_do(args: argparse.Namespace, act: connections.Act) -> int:
    try:
        with _database(args) as conn:
            lines = connections.change(conn, act)
    except connections.Refused as refused:
        print(f"Not done: {refused}.", file=sys.stderr)
        return 1
    except sqlite3.Error as error:
        print(
            f"Not done: the database could not be written: {type(error).__name__}.",
            file=sys.stderr,
        )
        return 1
    for line in lines:
        print(line)
    return 0


def _connections_add(args: argparse.Namespace) -> int:
    return _connections_do(args, connections.Act("add", _connection_from(args)))


def _connections_change(args: argparse.Namespace) -> int:
    return _connections_do(args, connections.Act("change", _connection_from(args)))


def _connections_remove(args: argparse.Namespace) -> int:
    return _connections_do(
        args, connections.Act("remove", connections.Connection(args.name, KINDS[0]))
    )


def _connections_list(args: argparse.Namespace) -> int:
    with _database(args) as conn, store.one_reading(conn):
        defined = store.connections(conn)
        jobs = store.jobs(conn).values()
        users = {name: connections.used_by(conn, name, jobs) for name in defined}
    if not defined:
        print("There are no database connections.")
        return 0
    for name, c in defined.items():
        print(f"{name}: {connections.describe(c)}")
        print(f"  password: {'the stored secret ' + c.password if c.password else 'none'}")
        used = ", ".join(f"{job} ({what})" for job, what in users[name])
        print(f"  used by: {used or 'no job'}")
    return 0


def _connections_test(args: argparse.Namespace) -> int:
    ok, sentence = sql_launch.test(_home(args), args.name)
    print(sentence)
    return 0 if ok else 1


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
    stored = mail.password_words()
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
        sent, sentence = mail.send_test(conn)
    finally:
        conn.close()
    print(sentence)
    return 0 if sent else 1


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
        folder = jobsfile.folder_of(job)
        if not Path(folder).is_dir():
            print(f"Warning: the folder of {job.name} does not exist: {folder}")
    # The file as it was read, not `jobsfile.to_dict(parsed)`: that drops defaults, and a reload
    # turns a job back on only when the file says `on = true`.
    request = Request("load_jobs", None, {"file": tomllib.loads(text), "replace": args.replace})
    with _database(args) as conn:
        set_up = store.stored_secrets(conn)
        for job in parsed.jobs.values():
            for secret in job.secrets.values():
                if secret not in set_up:
                    print(
                        f'Warning: {job.name} refers to the stored secret "{secret}", '
                        "which is not set up here."
                    )
        connected = store.connections(conn)
        for job in parsed.jobs.values():
            for connection in job.connection_names():
                if connection not in connected:
                    print(
                        f'Warning: {job.name} uses the database connection "{connection}", '
                        "which is not set up here."
                    )
        # Only the rules know whether the file would undo a change made on the page; ask them now,
        # so a file they refuse is refused in their words even when the scheduler does not answer.
        now = args.clock.now()
        _state, reason = rules.request(
            store.load_state(conn, now),
            request,
            now,
            _zone(args),
            live=ask.scheduler_is_live(conn, now),
        )
        if reason is not None:
            return _not_done(request, "refused", reason)
        return _carry_out(
            args,
            conn,
            request,
            lambda _before, _after: [f"{_count(len(parsed.jobs), 'job')} loaded."],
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
    """The header, then the day's rows, all read at one moment (`store.one_reading`): a run that
    ends meanwhile is not counted running above rows that show it ended."""
    now, tz = args.clock.now(), _zone(args)
    with _database(args) as conn, store.one_reading(conn):
        header = today.header(conn, now, tz)
        shown = today.shown(conn, now, tz)
    for line in header:
        print(line)
    if shown.plan_failed:
        print(today.PLAN_FAILED)
    rows = [entry.row for entry in shown.entries]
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


def _carry_out(
    args: argparse.Namespace,
    conn: sqlite3.Connection,
    request: Request,
    sentences: Callable[[State, State], list[str]],
) -> int:
    """Send the request; print `sentences(before, after)` when it is done, and the reason when it is
    not. `before` and `after` are the state loaded before the request was sent and once it was
    done."""
    before = store.load_state(conn, args.clock.now())
    outcome, reason = ask.send(conn, _home(args), request, args.clock, _zone(args))
    if outcome == "done":
        for line in sentences(before, store.load_state(conn, args.clock.now())):
            print(line)
        return 0
    return _not_done(request, outcome, reason)


def _not_done(request: Request, outcome: str, reason: str | None) -> int:
    """Say why a request `ask.send` gave back is not done; the command's exit code."""
    sentence, code = said.not_done(request, outcome, reason)
    print(sentence)
    return code


def _control(args: argparse.Namespace, kind: str, **request_args: object) -> int:
    """A control on one job: the request is sent and `said.done` gives the sentences."""
    tz = _zone(args)
    request = Request(kind, args.job, request_args)
    with _database(args) as conn:
        return _carry_out(
            args,
            conn,
            request,
            lambda before, after: said.done(request, _name(conn, args.job), before, after, tz),
        )


def _run_now(args: argparse.Namespace) -> int:
    followers = {"with_followers": True} if args.and_after else {}
    return _control(args, "run_now", **followers)


def _stop(args: argparse.Namespace) -> int:
    return _control(args, "stop")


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
    still be finishing that tick, whose slow steps (starting runners, looking up a check's stored
    secrets, ending a check's process tree) can each take seconds, and then closing, which waits
    a few seconds for its mail thread. No lock is taken: a new scheduler may be waiting for it.
    A wait longer than SAY_WAITING_AFTER_S is said, once, so the command is not silent while it
    waits."""
    answered = store.heartbeat(conn, "scheduler")
    watched = before or answered
    if watched is None or answered is None or not _same_process(answered, watched):
        return None
    began = time.monotonic()
    told = False
    while time.monotonic() - began < STOP_WAIT_S:
        if not told and time.monotonic() - began >= SAY_WAITING_AFTER_S:
            print("Waiting for the scheduler to stop...", flush=True)
            told = True
        time.sleep(ask.ASK_EVERY_S)
        beat = store.heartbeat(conn, "scheduler")
        if beat is None or not _same_process(beat, watched):
            return None
        if beat.beat_at != answered.beat_at:
            break
    return watched.pid


def _restart(args: argparse.Namespace) -> int:
    """`restart [scheduler|dashboard|tray|all]`; `restart` alone is the scheduler. `all` does the
    scheduler, then the dashboard, then the tray icon when one is showing, whatever became of the
    ones before, and gives the largest exit code. An error in the first two, such as a
    database they cannot open, comes out after the icon's part, which needs none."""
    if args.what == "dashboard":
        return _restart_dashboard(args)
    if args.what == "tray":
        return _restart_tray(args)
    if args.what == "all":
        try:
            code = max(_restart_scheduler(args), _restart_dashboard(args))
        except Exception:
            _restart_any_icon(args)
            raise
        return max(code, _restart_any_icon(args))
    return _restart_scheduler(args)


def _refused_with_no_keep_alive(part: str) -> int:
    print(
        f"Not done: the keep-alive is not checking in, so nothing would start the {part} again. "
        "Run: python -m cats_eye doctor"
    )
    return 1


def _restart_scheduler(args: argparse.Namespace) -> int:
    """Stop the scheduler for the keep-alive to start again. Refused, sending nothing, when
    nothing would start it again, unless forced (also the way to stop it with no keep-alive).

    Done only once the scheduler is seen to stop (`_still_running`): a scheduler running an older
    version accepts the request but has no way to stop, so it is named, with what to do."""
    with _database(args) as conn:
        works = scheduler.keepalive_works(conn, args.clock.now())
        if not works and not args.force:
            return _refused_with_no_keep_alive("scheduler")
        request = Request("shutdown")
        before = store.heartbeat(conn, "scheduler")
        outcome, reason = ask.send(conn, _home(args), request, args.clock, _zone(args))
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


def _restart_dashboard(args: argparse.Namespace) -> int:
    """Ask the dashboard to end, for the keep-alive to start again: END_ASKED names the dashboard
    by the heartbeat seen here. Refused when nothing would start it again, unless forced.

    Done only once that heartbeat is seen to go (an orderly end removes it) or another process's
    stands in its place (the keep-alive started a new one); otherwise END_ASKED is unset, so it
    cannot end the dashboard at some later moment, and the process is named."""
    with _database(args) as conn:
        works = scheduler.keepalive_works(conn, args.clock.now())
        if not works and not args.force:
            return _refused_with_no_keep_alive("dashboard")
        seen = store.heartbeat(conn, "dashboard")
        if seen is None or not scheduler.heartbeat_is_fresh(seen.beat_at, args.clock.now()):
            print("The dashboard is not running.")
            return 1
        store.set_setting(conn, dashboard.END_ASKED, f"{seen.pid}:{to_text(seen.started_at)}")
        if not _dashboard_stopped(conn, seen):
            store.set_setting(conn, dashboard.END_ASKED, None)
            then = (
                "the keep-alive then starts the current version"
                if works
                else "nothing will start the dashboard again until you start it or fix the "
                "keep-alive"
            )
            print(
                f"Not done: the dashboard (process {seen.pid}) did not stop. End that process, "
                f"or restart the PC; {then}."
            )
            return 1
    if works:
        print("The dashboard is stopping. The keep-alive starts it again within 5 minutes.")
    else:
        print(
            "The dashboard is stopping. Nothing will start it again until you start it or fix "
            "the keep-alive."
        )
    return 0


def _dashboard_stopped(conn: sqlite3.Connection, seen: store.Heartbeat) -> bool:
    """Whether the dashboard of the heartbeat `seen` stops within DASHBOARD_STOP_WAIT_S: its
    heartbeat is gone, or another process's stands in its place."""
    began = time.monotonic()
    while True:
        beat = store.heartbeat(conn, "dashboard")
        if beat is None or not _same_process(beat, seen):
            return True
        if time.monotonic() - began >= DASHBOARD_STOP_WAIT_S:
            return False
        time.sleep(ask.ASK_EVERY_S)


def _restart_tray(args: argparse.Namespace) -> int:
    """Close the tray icon of this session and start it again. No keep-alive has a part in it, so
    --force means nothing here."""
    if tray.PLATFORM != "win32":
        return _windows_only()
    code = _restart_showing_icon(args)
    if code is None:
        print(
            "Not done: no tray icon is showing in this session. "
            "Start it with: python -m cats_eye tray"
        )
        return 1
    return code


def _restart_any_icon(args: argparse.Namespace) -> int:
    """`restart all`'s part for the tray icon: 0, with nothing said, when there is none."""
    return (_restart_showing_icon(args) or 0) if tray.PLATFORM == "win32" else 0


def _restart_showing_icon(args: argparse.Namespace) -> int | None:
    """Close the icon of this session and start it again, with the Python it starts with at
    sign-in when that is one of this environment's and still there, else the one `tray on` would
    choose. The exit code; None, with nothing said, when no icon is showing."""
    home = _home(args)
    parts = tray.windows_parts(home)
    if not parts.showing():
        return None
    executable = Path(sys.executable)
    # Chosen before the icon closes, since reading a signature can take seconds.
    python = tray.python_named(_sign_in_value(parts), executable, home)
    if python is None or not Path(python).is_file():
        python = tray.python_to_use(executable, parts.signed)
    if not _icon_closes(parts):
        print(f"Not done: the tray icon did not close, so none was started. {ICON_HELD}")
        return 1
    return _start_icon(parts, python, home, "The tray icon was closed and started again.")


def _skip(args: argparse.Namespace) -> int:
    return _control(args, "skip")


def _move(args: argparse.Namespace) -> int:
    return _control(args, "move", to=args.to, **({"from": args.from_} if args.from_ else {}))


def _on(args: argparse.Namespace) -> int:
    return _control(args, "on")


def _off(args: argparse.Namespace) -> int:
    return _control(args, "off")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m cats_eye", description="A small job scheduler."
    )
    parser.add_argument("--version", action="version", version=f"cats-eye {__version__}")
    parser.add_argument("--home", type=Path, help="the data folder (overrides CATS_EYE_HOME)")
    # Every command is a subparser with set_defaults(func=...), where func(args) -> int.
    commands = parser.add_subparsers(dest="command", title="commands")
    commands.add_parser("scheduler", help="run the scheduler").set_defaults(func=_scheduler)
    commands.add_parser(
        "keeper", help="start the scheduler and the dashboard if they are not running"
    ).set_defaults(func=_keeper)
    dashboard_parser = commands.add_parser("dashboard", help="run the dashboard")
    dashboard_parser.add_argument(
        "--port", type=_port, help="listen on this port for this run only (it is not saved)"
    )
    dashboard_parser.set_defaults(func=_dashboard)
    tray_parser = commands.add_parser("tray", help="show the Windows tray icon until it is closed")
    tray_parser.add_argument(
        "what",
        nargs="?",
        choices=("on", "off"),
        help="on: start it at each sign-in, and now; off: no longer, and close it",
    )
    tray_parser.set_defaults(func=_tray)
    port = commands.add_parser("port", help="show the dashboard's address, or change its port")
    port.add_argument("number", nargs="?", type=_port, help="the port to use from its next start")
    port.set_defaults(func=_dashboard_port)
    run = commands.add_parser("run", help="run one try of a run (the scheduler starts this)")
    run.add_argument("run_id", type=int)
    run.set_defaults(func=_run)
    sql = commands.add_parser(
        "sql", help="used by cats-eye itself, to run a SQL job or test a connection"
    )
    sql.add_argument("what", choices=("export", "check", "test"))
    sql.add_argument("target")
    sql.set_defaults(func=_sql)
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
    secrets_parser = commands.add_parser("secrets", help="the secrets a job is given")
    secrets_commands = secrets_parser.add_subparsers(
        dest="secrets_command", title="secrets commands", required=True
    )
    secrets_commands.add_parser("list", help="show each secret, never its value").set_defaults(
        func=_secrets_list
    )
    secrets_keep = secrets_commands.add_parser("keep", help="keep a copy of a value")
    secrets_keep.add_argument("name")
    secrets_keep.add_argument(
        "--stdin", action="store_true", help="read the value from standard input"
    )
    secrets_keep.set_defaults(func=_secrets_keep)
    secrets_file = secrets_commands.add_parser("file", help="read a value from a file")
    secrets_file.add_argument("name")
    secrets_file.add_argument("path", nargs="?")
    secrets_file.add_argument("key", nargs="?")
    secrets_file.add_argument("--no-file", action="store_true", help="stop reading from a file")
    secrets_file.set_defaults(func=_secrets_file)
    secrets_forget = secrets_commands.add_parser("forget", help="forget the kept copy")
    secrets_forget.add_argument("name")
    secrets_forget.set_defaults(func=_secrets_forget)
    secrets_remove = secrets_commands.add_parser("remove", help="remove a secret")
    secrets_remove.add_argument("name")
    secrets_remove.set_defaults(func=_secrets_remove)
    connections_parser = commands.add_parser("connections", help="the databases a SQL job uses")
    connections_commands = connections_parser.add_subparsers(
        dest="connections_command", title="connections commands", required=True
    )
    connections_commands.add_parser("list", help="show each connection").set_defaults(
        func=_connections_list
    )
    for verb, func, summary in (
        ("add", _connections_add, "add a connection"),
        ("change", _connections_change, "replace a connection's whole definition"),
    ):
        one = connections_commands.add_parser(verb, help=summary)
        one.add_argument("name")
        one.add_argument("--kind", required=True, choices=KINDS)
        one.add_argument("--tns", help="an Oracle TNS name")
        one.add_argument("--tns-folder", help="the folder holding tnsnames.ora")
        one.add_argument(
            "--thick",
            action="store_true",
            default=None,
            help="use Oracle's thick mode (the Oracle Client libraries)",
        )
        one.add_argument("--client-folder", help="the Oracle Client folder, for thick mode")
        one.add_argument("--server")
        one.add_argument("--port", type=int)
        one.add_argument("--database", help="the service name, database or SQLite file")
        one.add_argument("--url", help="a SQLAlchemy URL, for an Other connection")
        one.add_argument("--user")
        one.add_argument("--password-secret", help="the name of the stored secret")
        one.set_defaults(func=func)
    connections_remove = connections_commands.add_parser("remove", help="remove a connection")
    connections_remove.add_argument("name")
    connections_remove.set_defaults(func=_connections_remove)
    connections_test = connections_commands.add_parser("test", help="try a connection")
    connections_test.add_argument("name")
    connections_test.set_defaults(func=_connections_test)
    jobs_parser = commands.add_parser("jobs", help="load, save and list the jobs")
    jobs_commands = jobs_parser.add_subparsers(
        dest="jobs_command", title="jobs commands", required=True
    )
    load = jobs_commands.add_parser("load", help="read a jobs file and make its jobs the jobs")
    load.add_argument("file", type=Path)
    load.add_argument(
        "--allow-empty", action="store_true", help="load a file with no jobs, removing every job"
    )
    load.add_argument(
        "--replace",
        action="store_true",
        help="load the file even if it undoes changes made on the page",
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
        "restart",
        help="stop the scheduler or the dashboard, for the keep-alive to start again, or "
        "restart the tray icon",
    )
    restart.add_argument(
        "what",
        nargs="?",
        choices=("scheduler", "dashboard", "tray", "all"),
        default="scheduler",
        help="what to restart (default: the scheduler); all takes the tray icon when it shows",
    )
    restart.add_argument(
        "--force",
        action="store_true",
        help="stop the scheduler or the dashboard even when no keep-alive would start it again",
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
