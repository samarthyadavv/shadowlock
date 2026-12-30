"""Record the strongest lock the migration held on each table."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field

import psycopg

STRENGTH = [
    "AccessShareLock",
    "RowShareLock",
    "RowExclusiveLock",
    "ShareUpdateExclusiveLock",
    "ShareLock",
    "ShareRowExclusiveLock",
    "ExclusiveLock",
    "AccessExclusiveLock",
]

HELD = """
SELECT n.nspname || '.' || c.relname, l.mode
FROM pg_locks l JOIN pg_class c ON c.oid = l.relation JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE l.pid = %s AND l.granted AND c.relkind = 'r'
  AND n.nspname NOT IN ('pg_catalog', 'information_schema')
"""

POLL_S = 0.01  # locks held for less than this can be missed; they also freeze nothing we'd report


@dataclass
class LockWatch:
    conn: psycopg.Connection
    pid: int
    strongest: dict[str, str] = field(default_factory=dict)
    _stop: threading.Event = field(default_factory=threading.Event)
    _thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._watch, daemon=True)
        self._thread.start()

    def stop(self) -> dict[str, str]:
        self._stop.set()
        self._thread.join()
        return self.strongest

    def _watch(self) -> None:
        while not self._stop.wait(POLL_S):
            for table, mode in self.conn.execute(HELD, (self.pid,)):
                known = self.strongest.get(table)
                if known is None or STRENGTH.index(mode) > STRENGTH.index(known):
                    self.strongest[table] = mode
