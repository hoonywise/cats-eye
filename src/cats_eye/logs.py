"""A rotating log file per part of cats-eye."""

import logging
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
