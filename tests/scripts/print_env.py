"""Prints the value of the environment variable named in argv[1]."""

import os
import sys

print(os.environ.get(sys.argv[1], "(not set)"))
