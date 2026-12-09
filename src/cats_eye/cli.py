import argparse
import getpass
import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path

from cats_eye import (
    __version__,
    db,
    doctor,
    keeper,
    mail,
    paths,
    runner,
    scheduler,
    secrets,
    setup_cmd,
)
from cats_eye.clock import Clock, SystemClock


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
    home = paths.home(str(args.home) if args.home else None)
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
    return parser


def main(argv: Sequence[str] | None = None, *, clock: Clock | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    # Commands read the time from args.clock, so tests can pass a fake one.
    args.clock = clock or SystemClock()
    func = getattr(args, "func", None)
    if func is None:
        parser.print_help()
        return 2
    return func(args)
