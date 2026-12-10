"""Starts write_later.py detached, to write the file argv[1] in 2 seconds with its output in the
file argv[2], then exits at once."""

import sys
from pathlib import Path

from cats_eye import proc

write_later = Path(__file__).with_name("write_later.py")
proc.spawn_detached([sys.executable, str(write_later), sys.argv[1], "2"], Path(sys.argv[2]))
