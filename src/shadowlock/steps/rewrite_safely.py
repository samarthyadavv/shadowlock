"""Rewrite a migration with the standard low-lock patterns.

This only proposes. The pipeline rehearses the proposal too, and an agent sees it only if it
passed, so it never has to trust a rule of thumb.
"""

from __future__ import annotations

import postgast
from postgast import pg_query_pb2 as pg

from shadowlock.models import Migration
from shadowlock.steps.parse_migration import NO_TRANSACTION, full_name, is_concurrent

HEADER = f"""{NO_TRANSACTION}
-- Each statement must commit on its own. In one transaction, the first lock is held to the end."""


def to_sql(node_name: str, message) -> str:
    raw = pg.RawStmt()
    getattr(raw.stmt, node_name).CopyFrom(message)
    return postgast.deparse(pg.ParseResult(version=postgast.PG_VERSION_NUM, stmts=[raw]))


def table_sql(relation) -> str:
    name = postgast.quote_ident(relation.relname)
    return f"{postgast.quote_ident(relation.schemaname)}.{name}" if relation.schemaname else name


def safer_not_null(table: str, relname: str, column: str) -> list[str]:
    check = postgast.quote_ident(f"{relname}_{column}_not_null_check"[:63])
    name = postgast.quote_ident(column)
    return [
        f"ALTER TABLE {table} ADD CONSTRAINT {check} CHECK ({name} IS NOT NULL) NOT VALID",
        f"ALTER TABLE {table} VALIDATE CONSTRAINT {check}",
        f"ALTER TABLE {table} ALTER COLUMN {name} SET NOT NULL",
        f"ALTER TABLE {table} DROP CONSTRAINT {check}",
    ]


def safer_constraint(statement, command, table: str, relname: str) -> list[str] | None:
    constraint = getattr(command, "def").constraint
    columns = [k.string.sval for k in constraint.keys] or [a.string.sval for a in constraint.fk_attrs]

    if constraint.contype in (pg.CONSTR_FOREIGN, pg.CONSTR_CHECK) and not constraint.skip_validation:
        suffix = "fkey" if constraint.contype == pg.CONSTR_FOREIGN else "check"
        constraint.conname = constraint.conname or "_".join([relname, *columns, suffix])[:63]
        constraint.skip_validation, constraint.initially_valid = True, False
        name = postgast.quote_ident(constraint.conname)
        return [to_sql("alter_table_stmt", statement), f"ALTER TABLE {table} VALIDATE CONSTRAINT {name}"]

    if constraint.contype == pg.CONSTR_UNIQUE and columns and not constraint.indexname:
        name = postgast.quote_ident((constraint.conname or "_".join([relname, *columns, "key"]))[:63])
        listed = ", ".join(postgast.quote_ident(c) for c in columns)
        return [
            f"CREATE UNIQUE INDEX CONCURRENTLY {name} ON {table} ({listed})",
            f"ALTER TABLE {table} ADD CONSTRAINT {name} UNIQUE USING INDEX {name}",
        ]
    return None


def split_alter_table(statement) -> list[str]:
    table, relname = table_sql(statement.relation), statement.relation.relname
    result = []
    for command in statement.cmds:
        single = pg.AlterTableStmt()
        single.CopyFrom(statement)
        del single.cmds[:]
        single.cmds.add().CopyFrom(command)
        inner = single.cmds[0].alter_table_cmd
        safer = None
        if inner.subtype == pg.AT_SetNotNull:
            safer = safer_not_null(table, relname, inner.name)
        elif inner.subtype == pg.AT_AddConstraint:
            safer = safer_constraint(single, inner, table, relname)
        result.extend(safer or [to_sql("alter_table_stmt", single)])
    return result


def run(migration: Migration, existing: set[str], lock_timeout_ms: int, must_change: bool) -> str | None:
    """Return a safer script, or None when we have nothing better.

    `must_change` means a lock timeout alone won't do, because a statement holds its lock too long.
    """
    if migration.mode == "file" or migration.opaque:
        return None

    statements: list[str] = []
    for statement in migration.statements:
        node = postgast.parse(statement.sql).stmts[0].stmt
        if statement.kind == "index_stmt" and full_name(node.index_stmt.relation) in existing:
            node.index_stmt.concurrent = True
            statements.append(to_sql("index_stmt", node.index_stmt))
        elif statement.kind == "alter_table_stmt" and full_name(node.alter_table_stmt.relation) in existing:
            statements.extend(split_alter_table(node.alter_table_stmt))
        else:
            statements.append(statement.sql)

    originals = [
        to_sql(s.kind, getattr(postgast.parse(s.sql).stmts[0].stmt, s.kind)) for s in migration.statements
    ]
    unchanged = [postgast.deparse(postgast.parse(s)) for s in statements] == originals
    has_timeout = any("lock_timeout" in s.sql.lower() for s in migration.statements)
    if unchanged and (has_timeout or must_change):
        return None

    # A timeout partway through CONCURRENTLY leaves an invalid index behind, and CONCURRENTLY
    # never blocks reads or writes, so the timeout is lifted around it.
    script, timeout_on = [], False
    for sql in statements:
        concurrent = is_concurrent(postgast.parse(sql).stmts[0].stmt)
        if not has_timeout and concurrent == timeout_on:
            script.append(f"SET lock_timeout = {repr('0') if concurrent else repr(f'{lock_timeout_ms}ms')}")
            timeout_on = not concurrent
        script.append(sql)
    if not has_timeout and script[0].startswith("SET lock_timeout = '0'"):
        script.pop(0)

    stepwise = any("CONCURRENTLY" in s or "VALIDATE CONSTRAINT" in s for s in script)
    return (HEADER + "\n" if stepwise else "") + ";\n".join(script) + ";\n"
