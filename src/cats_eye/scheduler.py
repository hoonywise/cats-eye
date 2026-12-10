"""The scheduler: one process, one lock, a loop that beats and checks itself."""

import hashlib
import os
import signal
import sqlite3
import threading
import time
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, tzinfo
from pathlib import Path
from types import FrameType

from cats_eye import db, logs, paths, proc, secrets, store
from cats_eye.clock import Clock, local_zone, to_text

STALE_AFTER_S = 60
BEAT_EVERY_S = 5
SELFCHECK_EVERY = timedelta(hours=1)

_Spawn = Callable[[Sequence[str], Path], proc.Spawned]


def heartbeat_is_fresh(beat_at: datetime, now: datetime) -> bool:
    """True when a scheduler heartbeat says it is running: less than STALE_AFTER_S seconds from
    now, before or after. One further ahead was written before the clock was set back, so it
    says nothing about now."""
    return abs(now - beat_at) < timedelta(seconds=STALE_AFTER_S)


def _due(now: datetime, last: datetime | None, every: timedelta) -> bool:
    """True the first time, once `every` has passed, or when the clock stepped back."""
    return last is None or now < last or now - last >= every


class Scheduler:
    def __init__(
        self,
        home: Path,
        clock: Clock,
        *,
        tz: tzinfo | None = None,
        spawn: _Spawn = proc.spawn_detached,
    ) -> None:
        self.home = home
        self.clock = clock
        self.tz = tz or local_zone()
        self.spawn = spawn
        self.conn: sqlite3.Connection = db.connect(home)
        self.log = logs.setup(home, "scheduler")
        self._last_beat: datetime | None = None
        self._last_selfcheck: datetime | None = None

    def tick(self) -> None:
        now = self.clock.now()
        if _due(now, self._last_beat, timedelta(seconds=BEAT_EVERY_S)):
            store.beat(self.conn, "scheduler", os.getpid(), now)
            self._last_beat = now
        if _due(now, self._last_selfcheck, SELFCHECK_EVERY):
            self._selfcheck(now)
            self._last_selfcheck = now

    def _selfcheck(self, now: datetime) -> None:
        store.set_setting(self.conn, "selfcheck.at", to_text(now))
        store.set_setting(self.conn, "selfcheck.password_store", self._password_store_state())
        key = getattr(self.tz, "key", None) or str(self.tz)
        store.set_setting(self.conn, "selfcheck.time_zone", key)

    def _password_store_state(self) -> str:
        expected = store.get_setting(self.conn, "probe.sha256")
        if expected is None:
            return "no probe yet"
        try:
            value = secrets.get("probe")
        except secrets.Unavailable:
            return "unavailable"
        if value is None or hashlib.sha256(value.encode()).hexdigest() != expected:
            return "cannot read the probe"
        return "ok"

    def close(self) -> None:
        self.conn.close()


def run(
    home: Path,
    clock: Clock,
    *,
    sleep: Callable[[float], None] = time.sleep,
    max_ticks: int | None = None,
) -> int:
    """Run the scheduler until SIGINT or SIGTERM (or max_ticks, for tests). 3: already running."""
    home.mkdir(parents=True, exist_ok=True)
    lock = proc.Lock.acquire(paths.lock_file(home))
    if lock is None:
        print("The scheduler is already running.")
        return 3
    stopping = False

    def stop(signum: int, frame: FrameType | None) -> None:
        nonlocal stopping
        stopping = True

    previous: dict[int, object] = {}
    scheduler: Scheduler | None = None
    try:
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGINT, signal.SIGTERM):
                previous[sig] = signal.signal(sig, stop)
        scheduler = Scheduler(home, clock)
        ticks = 0
        while not stopping and (max_ticks is None or ticks < max_ticks):
            scheduler.tick()
            ticks += 1
            if not stopping and (max_ticks is None or ticks < max_ticks):
                sleep(1)
        return 0
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)  # type: ignore[arg-type]
        if scheduler is not None:
            scheduler.close()
        lock.release()
