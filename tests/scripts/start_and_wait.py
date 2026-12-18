"""Starts the command argv[1] through proc.Child.start, as a runner does, with its output in the
file argv[2]; prints its own process id; then waits an hour."""

import os
import sys
import time
from pathlib import Path

from cats_eye import proc

output = Path(sys.argv[2])
# Kept, as a runner keeps its command's, until this process ends.
child = proc.Child.start(sys.argv[1], cwd=str(output.parent), env=os.environ, output=output)
print(os.getpid(), flush=True)  # the process that holds the command's job
time.sleep(3600)
