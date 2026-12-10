"""Adds "<argv[2]>-start" to the file argv[1], sleeps argv[3] seconds, then adds "<argv[2]>-end"."""

import sys
import time
from pathlib import Path

log, key, seconds = Path(sys.argv[1]), sys.argv[2], float(sys.argv[3])
with open(log, "a") as out:
    out.write(f"{key}-start\n")
time.sleep(seconds)
with open(log, "a") as out:
    out.write(f"{key}-end\n")
