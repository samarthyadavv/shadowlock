"""Run the migration once against a fresh copy, with app traffic, and time the damage.

`busy=True` adds one long-running query that is already reading the tables. The migration
then has to queue for its lock, and every app query queues behind the migration.
"""

from __future__ import annotations

import secrets
import threading
import time
import uuid

import psycopg
from psycopg import sql

from shadowlock import db
from shadowlock.lock_watch import LockWatch
from shadowlock.models import Freeze, Migration, Policy, Run, Shadow, ShadowlockError, StatementRun
from shadowlock.traffic import Load, Sample, Traffic

DEFAULT_LOAD = Load()
WARMUP_S = 1.0
COOLDOWN_S = 0.3
BUSY_HEAD_START_S = 0.3
LOCK_TIMEOUT = "55P03"
KILLED = "57P01"
BROKEN_BY_SCHEMA = ("42703", "42P01")  # undefined column, undefined table


def execute(conn: psycopg.Connection, migration: Migration) -> tuple[str, str | None, list[StatementRun]]:
    done: list[StatementRun] = []
    steps = [s.sql for s in migration.statements]
    if migration.mode == "transaction":
        steps = ["BEGIN", *steps, "COMMIT"]
    for statement in steps:
        start = time.perf_counter()
        try:
            conn.execute(statement)
        except psycopg.Error as error:
            done.append(StatementRun(statement, start, time.perf_counter(), str(error).strip()))
            if conn.closed or error.sqlstate == KILLED:
                return "timeout", "Stopped: it ran longer than max_run_seconds.", done
            conn.execute("ROLLBACK")
            outcome = "lock_timeout" if error.sqlstate == LOCK_TIMEOUT else "error"
            return outcome, f"{error.sqlstate}: {error.diag.message_primary}", done
        done.append(StatementRun(statement, start, time.perf_counter()))
    return "applied", None, done


def hold_tables(conn: psycopg.Connection, tables: list[str], seconds: float) -> None:
    with conn.transaction():
        for table in tables:
            conn.execute(f"SELECT 1 FROM {db.quote_table(table)} LIMIT 1").close()
        conn.execute("SELECT pg_sleep(%s)", (seconds,))


def worst_freeze(samples: list[Sample], statements: list[StatementRun]) -> Freeze:
    if not samples:
        return Freeze()
    worst = max(samples, key=lambda s: s.ms)
    overlap = lambda s: min(s.end, worst.done) - max(s.start, worst.due)  # noqa: E731
    blamed = max(statements, key=overlap)
    return Freeze(round(worst.ms, 1), worst.table, worst.kind, blamed.sql)


def percentile_99(samples: list[Sample]) -> float:
    ordered = sorted(s.ms for s in samples)
    return round(ordered[int(len(ordered) * 0.99)], 1) if ordered else 0.0


def run(
    server_dsn: str,
    shadow: Shadow,
    migration: Migration,
    tables: list[str],
    policy: Policy,
    busy: bool,
    cooldown_s: float = COOLDOWN_S,
    load: Load = DEFAULT_LOAD,
) -> Run:
    copy = f"{db.PREFIX}run_{uuid.uuid4().hex[:12]}"
    password = secrets.token_hex(16)
    server = db.connect(server_dsn)
    try:
        # An earlier migration may have changed this role's own defaults, such as lock_timeout.
        server.execute(sql.SQL("ALTER ROLE {} RESET ALL").format(sql.Identifier(shadow.role)))
        server.execute(
            sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(shadow.role), sql.Literal(password))
        )
        server.execute(
            sql.SQL("CREATE DATABASE {} OWNER {} TEMPLATE {} STRATEGY FILE_COPY").format(
                sql.Identifier(copy), sql.Identifier(shadow.role), sql.Identifier(shadow.template)
            )
        )

        def as_app() -> psycopg.Connection:
            return db.connect(server_dsn, dbname=copy, user=shadow.role, password=password)

        with as_app() as migrator, as_app() as blocker, db.connect(server_dsn, dbname=copy) as watcher:
            pid = migrator.info.backend_pid
            traffic = Traffic(as_app, [shadow.tables[t] for t in tables], load)
            watch = LockWatch(watcher, pid)
            holder = threading.Thread(
                target=hold_tables, args=(blocker, tables, policy.busy_seconds + BUSY_HEAD_START_S)
            )
            deadline = threading.Timer(
                policy.max_run_seconds, lambda: server.execute("SELECT pg_terminate_backend(%s)", (pid,))
            )
            traffic.start()
            try:
                time.sleep(WARMUP_S)
                if busy:
                    holder.start()
                    time.sleep(BUSY_HEAD_START_S)
                watch.start()
                deadline.start()
                start = time.perf_counter()
                outcome, error, statements = execute(migrator, migration)
                end = time.perf_counter()
                time.sleep(cooldown_s)
            finally:
                deadline.cancel()
                samples = traffic.stop()
            locks = watch.stop()
            if busy:
                holder.join()
    finally:
        db.drop_database(server, copy)
        server.close()

    before = [s for s in samples if s.done < start]
    failed = next((s for s in before if s.error), None)
    if failed:  # traffic that errors instead of working would make any migration look better
        raise ShadowlockError(
            f"Test {failed.kind}s on {failed.table} fail even without the migration: {failed.error}"
        )
    during = [s for s in samples if s.done >= start and s.due <= end]
    broken = {s.table: s.error for s in samples if s.error and s.error.startswith(BROKEN_BY_SCHEMA)}
    return Run(
        rows=max((shadow.tables[t].rows for t in tables), default=0),
        outcome=outcome,
        duration_ms=round((end - start) * 1000, 1),
        freeze=worst_freeze(during, statements),
        baseline_p99_ms=percentile_99(before),
        broken_queries=broken if outcome == "applied" else {},
        locks=locks,
        statements=statements,
        error=error,
        queries=[(s.kind, s.due - start, s.done - start) for s in samples if not s.error],
    )
