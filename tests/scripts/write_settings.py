"""Child process for test_three_processes_share_the_file: argv is home folder and a prefix."""

import sys
from pathlib import Path

from cats_eye import db

conn = db.connect(Path(sys.argv[1]))
for n in range(200):
    with db.transaction(conn):
        conn.execute("INSERT INTO settings VALUES (?, ?)", (f"{sys.argv[2]}-{n}", "x"))
