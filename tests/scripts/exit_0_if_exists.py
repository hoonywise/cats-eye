"""Exits 0 if the file argv[1] exists, else 1: a check that passes once the file is there."""

import sys
from pathlib import Path

sys.exit(0 if Path(sys.argv[1]).exists() else 1)
