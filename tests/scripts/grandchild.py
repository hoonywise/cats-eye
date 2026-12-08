"""Starts a grandchild that writes its own process id into the file argv[1], then both sleep."""

import os
import subprocess
import sys
import time
from pathlib import Path

if sys.argv[2:] == ["grandchild"]:
    target = Path(sys.argv[1])
    partial = target.with_name(target.name + ".partial")
    partial.write_text(str(os.getpid()))
    os.replace(partial, target)  # whoever sees the file sees the whole number
else:
    grandchild = subprocess.Popen([sys.executable, __file__, sys.argv[1], "grandchild"])
time.sleep(60)
