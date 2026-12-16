"""The data folder and what is in it."""

import os
import sys
from collections.abc import Mapping
from pathlib import Path


def default_home(platform: str, env: Mapping[str, str], user_home: Path) -> Path:
    if platform == "win32":
        local = env.get("LOCALAPPDATA")
        if not local:
            raise RuntimeError("LOCALAPPDATA is not set, so the data folder cannot be found")
        return Path(local) / "cats-eye"
    if platform == "darwin":
        return user_home / "Library" / "Application Support" / "cats-eye"
    return user_home / ".local" / "share" / "cats-eye"


def chosen_home(override: str | None = None) -> Path:
    """The data folder as a full path: the option, else CATS_EYE_HOME, else the default. A relative
    one is taken from the current folder (links are kept as they are). Not created."""
    chosen = override or os.environ.get("CATS_EYE_HOME")
    folder = Path(chosen) if chosen else default_home(sys.platform, os.environ, Path.home())
    return folder.absolute()


def home(override: str | None = None) -> Path:
    """The data folder (chosen_home), created if missing."""
    folder = chosen_home(override)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def db_file(home: Path) -> Path:
    return home / "cats-eye.db"


def output_dir(home: Path, run_id: int) -> Path:
    return home / "output" / str(run_id)


def logs_dir(home: Path) -> Path:
    return home / "logs"


def lock_file(home: Path) -> Path:
    return home / "scheduler.lock"


def is_full(path: str) -> bool:
    """A full path. On Windows it starts with a drive or a share: `\\reports\\.env` alone would
    be read on whatever drive is current."""
    return os.path.isabs(path) and (os.name != "nt" or bool(os.path.splitdrive(path)[0]))
