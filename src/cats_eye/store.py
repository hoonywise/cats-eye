"""Load and save the state. Every write takes its own transaction (db.transaction), so call
these functions outside one; a caller that already holds a transaction must not use them."""

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from cats_eye import db
from cats_eye.clock import from_text, to_text


@dataclass(frozen=True)
class Heartbeat:
    part: str
    pid: int
    started_at: datetime
    beat_at: datetime


def beat(conn: sqlite3.Connection, part: str, pid: int, now: datetime) -> None:
    """Record that a part is alive. Its start moment is kept while the process is the same one."""
    with db.transaction(conn):
        conn.execute(
            "INSERT INTO heartbeats (part, pid, started_at, beat_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(part) DO UPDATE SET "
            "started_at = CASE WHEN heartbeats.pid = excluded.pid "
            "THEN heartbeats.started_at ELSE excluded.started_at END, "
            "pid = excluded.pid, beat_at = excluded.beat_at",
            (part, pid, to_text(now), to_text(now)),
        )


def heartbeat(conn: sqlite3.Connection, part: str) -> Heartbeat | None:
    row = conn.execute("SELECT * FROM heartbeats WHERE part = ?", (part,)).fetchone()
    if row is None:
        return None
    return Heartbeat(
        row["part"], row["pid"], from_text(row["started_at"]), from_text(row["beat_at"])
    )


def get_setting(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return default if row is None else row["value"]


def set_setting(conn: sqlite3.Connection, key: str, value: str | None) -> None:
    """Save a setting; None deletes it."""
    with db.transaction(conn):
        if value is None:
            conn.execute("DELETE FROM settings WHERE key = ?", (key,))
        else:
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
