from pathlib import Path

from cats_eye import db, store
from cats_eye.clock import utc


def test_heartbeat_keeps_its_start_while_the_process_is_the_same(home: Path):
    conn = db.connect(home)
    assert store.heartbeat(conn, "scheduler") is None
    start = utc(2026, 12, 8, 16)
    store.beat(conn, "scheduler", 100, utc(2026, 12, 8, 16), started_at=start)
    store.beat(conn, "scheduler", 100, utc(2026, 12, 8, 17), started_at=start)
    assert store.heartbeat(conn, "scheduler") == store.Heartbeat(
        "scheduler", 100, utc(2026, 12, 8, 16), utc(2026, 12, 8, 17)
    )
    store.beat(conn, "scheduler", 200, utc(2026, 12, 8, 18), started_at=utc(2026, 12, 8, 18))
    beat = store.heartbeat(conn, "scheduler")
    assert beat is not None and beat.started_at == utc(2026, 12, 8, 18)


def test_a_new_process_with_the_same_pid_gets_a_new_start_time(home: Path):
    conn = db.connect(home)
    # Process 4242 started at 14:00 UTC and left its beat; the PC restarted, and a new process
    # got 4242 at 17:00.
    store.beat(conn, "scheduler", 4242, utc(2026, 12, 8, 14), started_at=utc(2026, 12, 8, 14))
    store.beat(conn, "scheduler", 4242, utc(2026, 12, 8, 17), started_at=utc(2026, 12, 8, 17))
    beat = store.heartbeat(conn, "scheduler")
    assert beat == store.Heartbeat("scheduler", 4242, utc(2026, 12, 8, 17), utc(2026, 12, 8, 17))


def test_settings(home: Path):
    conn = db.connect(home)
    assert store.get_setting(conn, "a", "none") == "none"
    store.set_setting(conn, "a", "1")
    assert store.get_setting(conn, "a") == "1"
    store.set_setting(conn, "a", "2")
    assert store.get_setting(conn, "a") == "2"
    store.set_setting(conn, "a", None)
    assert store.get_setting(conn, "a") is None
