import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from cats_eye import __version__, doctor, keeper, paths, runner, scheduler, setup_cmd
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
