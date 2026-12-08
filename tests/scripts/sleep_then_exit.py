"""Sleeps argv[1] seconds, then exits with the code in argv[2]."""

import sys
import time

time.sleep(float(sys.argv[1]))
sys.exit(int(sys.argv[2]))
