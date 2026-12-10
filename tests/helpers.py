"""Helpers for the tests that start real processes."""

import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

SCRIPTS = Path(__file__).parent / "scripts"


def script(name: str, *args: object) -> str:
    """A command line running tests/scripts/<name> with the test's own Python, every part quoted."""
    parts = (sys.executable, SCRIPTS / name, *args)
    return " ".join(f'"{part}"' for part in parts)


def wait_until(condition: Callable[[], object], *, seconds: float = 10) -> None:
    """Return once condition() is true; fail the test if it is still false after `seconds`."""
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError(f"still not true after {seconds} seconds")
        time.sleep(0.05)


def is_alive(pid: int) -> bool:
    if sys.platform == "win32":
        listed = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            check=True,
        )
        return f'"{pid}"' in listed.stdout
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # it exists, but belongs to someone else
    return True
