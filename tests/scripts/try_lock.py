"""Prints "acquired" or "refused": what this process gets when it asks for the lock at argv[1]."""

import sys
from pathlib import Path

from cats_eye import proc

held = proc.Lock.acquire(Path(sys.argv[1]))
print("acquired" if held is not None else "refused")
