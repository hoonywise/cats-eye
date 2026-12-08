"""Waits argv[2] seconds, then writes the file argv[1]."""

import sys
import time
from pathlib import Path

time.sleep(float(sys.argv[2]))
Path(sys.argv[1]).write_text("done")
