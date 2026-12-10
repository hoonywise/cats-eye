"""Takes the lock at argv[1] and holds it until killed. With "start-a-child" as argv[2], it then
starts a detached sleep_then_exit.py and prints that process's id."""

import sys
import time
from pathlib import Path

from cats_eye import proc

lock_file = Path(sys.argv[1])
# A test's probe takes the lock for a moment while it asks, so keep trying.
while (held := proc.Lock.acquire(lock_file)) is None:
    time.sleep(0.02)
if sys.argv[2:] == ["start-a-child"]:
    sleeper = Path(__file__).with_name("sleep_then_exit.py")
    child = proc.spawn_detached(
        [sys.executable, str(sleeper), "60", "0"], lock_file.with_name("child.log")
    )
    print(child.pid, flush=True)
time.sleep(60)
