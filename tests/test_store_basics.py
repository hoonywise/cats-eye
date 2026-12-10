from pathlib import Path

from cats_eye import db, store
from cats_eye.clock import utc


def test_heartbeat_keeps_its_start_while_the_process_is_the_same(home: Path):
    conn = db.connect(home)
    assert store.heartbeat(conn, "scheduler") is None
    store.beat(conn, "scheduler", 100, utc(2026, 12, 8, 16))
    store.beat(conn, "scheduler", 100, utc(2026, 12, 8, 17))
    assert store.heartbeat(conn, "scheduler") == store.Heartbeat(
        "scheduler", 100, utc(2026, 12, 8, 16), utc(2026, 12, 8, 17)
    )
    store.beat(conn, "scheduler", 200, utc(2026, 12, 8, 18))
    beat = store.heartbeat(conn, "scheduler")
    assert beat is not None and beat.started_at == utc(2026, 12, 8, 18)


def test_settings(home: Path):
    conn = db.connect(home)
    assert store.get_setting(conn, "a", "none") == "none"
    store.set_setting(conn, "a", "1")
    assert store.get_setting(conn, "a") == "1"
    store.set_setting(conn, "a", "2")
    assert store.get_setting(conn, "a") == "2"
    store.set_setting(conn, "a", None)
    assert store.get_setting(conn, "a") is None
