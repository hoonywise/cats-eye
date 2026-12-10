"""Writes its own process id into the file argv[1], then sleeps argv[2] seconds."""

import os
import sys
import time
from pathlib import Path

target = Path(sys.argv[1])
partial = target.with_name(target.name + ".partial")
partial.write_text(str(os.getpid()))
os.replace(partial, target)  # whoever sees the file sees the whole number
time.sleep(float(sys.argv[2]))
