import argparse
from collections.abc import Sequence
from pathlib import Path

from cats_eye import __version__, paths, scheduler
from cats_eye.clock import Clock, SystemClock


def _scheduler(args: argparse.Namespace) -> int:
    return scheduler.run(paths.home(str(args.home) if args.home else None), SystemClock())


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m cats_eye", description="A small job scheduler."
    )
    parser.add_argument("--version", action="version", version=f"cats-eye {__version__}")
    parser.add_argument("--home", type=Path, help="the data folder (overrides CATS_EYE_HOME)")
    # Every command is a subparser with set_defaults(func=...), where func(args) -> int.
    commands = parser.add_subparsers(dest="command", title="commands")
    commands.add_parser("scheduler", help="run the scheduler").set_defaults(func=_scheduler)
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
