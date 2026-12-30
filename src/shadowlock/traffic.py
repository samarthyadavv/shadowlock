"""Pretend to be the running app: steady reads and writes, timed from when they were due.

Timing from the due time matters. If a worker is stuck for 10 seconds and we only timed the
query it finally sent, one slow query would hide the hundreds that should have been sent
meanwhile (this mistake is called coordinated omission).
"""

from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import psycopg

from shadowlock.db import quote_table
from shadowlock.models import ShadowTable


@dataclass(frozen=True)
class Load:
    """How hard to push each table. Every connection sends one query at a time, like a real pool."""

    connections: int = 4  # half read, half write
    period_s: float = 0.02  # each connection sends 50 queries a second


@dataclass
class Sample:
    table: str
    kind: str
    due: float
    done: float
    error: str | None = None

    @property
    def ms(self) -> float:
        return (self.done - self.due) * 1000


@dataclass
class Traffic:
    connect: Callable[[], psycopg.Connection]
    tables: list[ShadowTable]
    load: Load = Load()
    samples: list[Sample] = field(default_factory=list)
    _stop: threading.Event = field(default_factory=threading.Event)
    _threads: list[threading.Thread] = field(default_factory=list)

    def start(self) -> None:
        for table in self.tables:
            for kind in ("read", "write") * (self.load.connections // 2):
                thread = threading.Thread(target=self._work, args=(table, kind), daemon=True)
                thread.start()
                self._threads.append(thread)

    def stop(self) -> list[Sample]:
        self._stop.set()
        for thread in self._threads:
            thread.join()
        return self.samples

    def _query(self, table: ShadowTable, kind: str) -> str:
        name = quote_table(table.name)
        if table.key and table.rows:
            row = f'"{table.key}" = ' + table.key_sql.replace("{i}", str(random.randint(1, table.rows)))
        else:
            row = "ctid = '(0,1)'"
        if kind == "read":
            # Name every column, like most ORMs, so dropping a column still in use shows up.
            columns = ", ".join(f'"{c}"' for c in table.columns)
            return f"SELECT {columns} FROM {name} WHERE {row}"
        if table.write_column is None:
            return f"DELETE FROM {name} WHERE false"  # takes a writer's lock without changing a row
        return f'UPDATE {name} SET "{table.write_column}" = "{table.write_column}" WHERE {row}'

    def _work(self, table: ShadowTable, kind: str) -> None:
        with self.connect() as conn:
            due = time.perf_counter() + random.random() * self.load.period_s
            while not self._stop.is_set():
                time.sleep(max(0.0, due - time.perf_counter()))
                error = None
                try:
                    conn.execute(self._query(table, kind)).close()
                except psycopg.Error as problem:
                    error = f"{problem.sqlstate}: {problem.diag.message_primary}"
                done = time.perf_counter()
                self.samples.append(Sample(table.name, kind, due, done, error))
                if conn.closed:
                    return
                missed = max(0, int((done - due) / self.load.period_s))
                due += (missed + 1) * self.load.period_s
