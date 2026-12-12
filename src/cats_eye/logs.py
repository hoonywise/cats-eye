"""A rotating log file per part of cats-eye."""

import logging
import traceback
from collections.abc import Iterator
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path

from cats_eye import paths

MAX_BYTES = 1_000_000
KEEP = 5


def setup(home: Path, part: str) -> logging.Logger:
    """The logger for a part: logs/<part>.log, 1 MB each, 5 files kept. Safe to call twice."""
    logger = logging.getLogger(f"cats_eye.{part}")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    target = paths.logs_dir(home) / f"{part}.log"
    for handler in logger.handlers:
        if isinstance(handler, RotatingFileHandler) and Path(handler.baseFilename) == target:
            return logger
    target.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        target, maxBytes=MAX_BYTES, backupCount=KEEP - 1, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    return logger


@contextmanager
def scoped(home: Path, part: str) -> Iterator[logging.Logger]:
    """The part's logger, writing to its file for the block only: a handler this adds is removed
    and closed when the block ends, and one that was there already is left alone.

    For a process that writes another part's log for a moment and lives on, as the dashboard
    does when it answers a request with no scheduler running. A handler left open would hold the
    file open, and on Windows the part whose log it is could then never rotate it. Two threads
    must not be inside it for the same part at once: each could add a handler."""
    logger = logging.getLogger(f"cats_eye.{part}")
    there = list(logger.handlers)
    setup(home, part)
    added = [handler for handler in logger.handlers if handler not in there]
    try:
        yield logger
    finally:
        for handler in added:
            logger.removeHandler(handler)
            handler.close()


def where(error: BaseException) -> str:
    """The lines an error passed through, as file, line and function, for a log: not the error's
    text, nor the source lines, which can quote it."""
    frames = traceback.extract_tb(error.__traceback__)
    return "\n".join(f"  {frame.filename}:{frame.lineno} in {frame.name}" for frame in frames)
