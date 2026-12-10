"""Prints "out", then "err" to stderr, then the bytes ff fe."""

import sys

print("out", flush=True)
print("err", file=sys.stderr, flush=True)
sys.stdout.buffer.write(b"\xff\xfe")
sys.stdout.buffer.flush()
