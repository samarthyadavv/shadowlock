"""Wire the steps together: parse, build, rehearse, estimate, judge, then test a safer version."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from shadowlock import db
from shadowlock.models import Migration, Project, Report, Run, Shadow
from shadowlock.steps import (
    build_shadow,
    estimate_freeze,
    judge,
    parse_migration,
    rehearse_once,
    rewrite_safely,
)

SMALL_SHARE = 4  # the second size used for estimates is a quarter of the first
MAX_TRAFFIC_TABLES = 4

# Two rehearsals at once would slow each other down and spoil both measurements. The lock lives in
# Postgres so it also covers a second agent or terminal using the same shadow server.
ONE_AT_A_TIME = "SELECT pg_advisory_lock(hashtext('shadowlock'))"


def tables_to_watch(migration: Migration, shadow: Shadow) -> list[str]:
    touched = {shadow.index_owner.get(name, name) for name in migration.tables} & set(shadow.tables)
    if migration.opaque:
        touched |= set(shadow.tables)
    return sorted(touched, key=lambda name: -shadow.tables[name].rows)[:MAX_TRAFFIC_TABLES]


def measure(
    server_dsn: str, project: Project, migration: Migration, say: Callable[[str], None]
) -> tuple[Shadow, Run, Run | None, float]:
    policy = project.policy
    say("Building a production-sized copy with fake rows")
    shadow = build_shadow.run(server_dsn, project, policy.max_rows)
    tables = tables_to_watch(migration, shadow)

    say("Rehearsing under normal traffic")
    quiet = rehearse_once.run(server_dsn, shadow, migration, tables, policy, busy=False)
    if quiet.outcome != "applied":
        return shadow, quiet, None, quiet.freeze.ms

    small = None
    production_rows = max((project.tables[t].rows for t in tables), default=0)
    if quiet.rows < production_rows:
        say("Rehearsing at a smaller size to estimate the full one")
        smaller = build_shadow.run(server_dsn, project, policy.max_rows // SMALL_SHARE)
        small = rehearse_once.run(server_dsn, smaller, migration, tables, policy, busy=False)

    busy = None
    if tables:
        say("Rehearsing again while a slow query holds the tables")
        busy = rehearse_once.run(server_dsn, shadow, migration, tables, policy, busy=True)
    return shadow, quiet, busy, estimate_freeze.run(small, quiet, production_rows)


def notes_for(migration: Migration, estimated: bool, busy: Run | None) -> list[str]:
    notes = []
    if estimated:
        notes.append(
            "The largest table was rehearsed smaller than production and projected in a straight line."
        )
    if migration.adds_data_rule:
        notes.append(
            "This adds a rule about your data. The rows here are fake, so check separately that no real "
            "row breaks it."
        )
    if busy and busy.outcome == "lock_timeout":
        step = len(busy.statements)
        notes.append(
            "With a slow query in the way it hit its lock timeout and stopped without freezing the app. "
            + (
                "Nothing was applied, so just retry it."
                if migration.mode == "transaction"
                else f"It stopped at statement {step} of {len(migration.statements)}. Earlier ones stay "
                "applied, so retry from there."
            )
        )
    if migration.mode == "transaction":
        notes.append("Rehearsed inside one transaction, as most migration tools run it.")
    elif migration.mode == "autocommit":
        notes.append(
            "Rehearsed with each statement committing on its own. Your migration tool must do the same: "
            "disable_ddl_transaction! in Rails, atomic = False in Django, autocommit_block() in Alembic."
        )
    if migration.opaque:
        notes.append("Part of this migration is procedural code, so the largest tables got the traffic.")
    notes.append("Timings come from the rehearsal machine. A slower production disk means longer freezes.")
    return notes


def judge_once(
    server_dsn: str, project: Project, sql: str, say: Callable[[str], None]
) -> tuple[Report, Migration]:
    migration = parse_migration.run(sql)
    shadow, quiet, busy, freeze_ms = measure(server_dsn, project, migration, say)
    policy = project.policy
    watched = tables_to_watch(migration, shadow)
    tested_rows = {name: shadow.tables[name].rows for name in watched}
    production_rows = {name: project.tables[name].rows for name in watched}
    estimated = quiet.outcome == "applied" and tested_rows != production_rows
    reasons = judge.run(quiet, busy, freeze_ms, estimated, policy)
    if reasons:
        summary = f"Do not ship this. {reasons[0].message}"
    else:
        summary = f"Safe to ship. The longest any app query waited was {judge.seconds(freeze_ms)}."
    report = Report(
        verdict="unsafe" if reasons else "safe",
        summary=summary,
        reasons=reasons,
        freeze_ms=freeze_ms,
        freeze_is_estimate=estimated,
        busy_freeze_ms=busy.freeze.ms if busy else None,
        max_freeze_ms=policy.max_freeze_ms,
        tested_rows=tested_rows,
        production_rows=production_rows,
        locks=quiet.locks,
        notes=notes_for(migration, estimated, busy),
    )
    return report, migration


def run(
    server_dsn: str, project: Project, sql: str, say: Callable[[str], None] = lambda message: None
) -> Report:
    with db.connect(server_dsn) as gate:
        gate.execute(ONE_AT_A_TIME)
        report, migration = judge_once(server_dsn, project, sql, say)
        problems = {reason.code for reason in report.reasons}
        if not problems or problems - {"table_freeze", "lock_queue"}:
            return report

        proposal = rewrite_safely.run(
            migration,
            set(project.tables),
            lock_timeout_ms=project.policy.max_freeze_ms // 2,
            must_change="table_freeze" in problems,
        )
        if proposal is None:
            return report
        say("Rehearsing a safer version")
        retried, _ = judge_once(server_dsn, project, proposal, say)
        if retried.verdict == "safe":
            return replace(report, safer_sql=proposal, safer_sql_freeze_ms=retried.freeze_ms)
        return report
