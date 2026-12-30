"""Fill an empty schema with fake rows that match the exported statistics.

Every value is a SQL expression of the row number, so a foreign key can be computed
from its parent's row number and the whole load runs inside Postgres.
"""

from __future__ import annotations

from dataclasses import dataclass

import psycopg

from shadowlock.db import quote_table
from shadowlock.models import ColumnStats, Project, ShadowlockError, ShadowTable

SHUFFLE_PRIME = 2_147_483_647
SHUFFLED_BELOW = 0.5  # pg_stats correlation under this means the column is stored out of order

COLUMNS = """
SELECT a.attname,
       coalesce(base.typname, t.typname),
       format_type(a.atttypid, a.atttypmod),
       coalesce(base.typtype, t.typtype)::text,
       a.attnotnull,
       a.atttypmod,
       a.attidentity = 'a',
       t.typlen = -1 AND t.typelem <> 0 AND t.typcategory = 'A'
FROM pg_attribute a
JOIN pg_type t ON t.oid = a.atttypid
LEFT JOIN pg_type base ON base.oid = nullif(t.typbasetype, 0)
WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped AND a.attgenerated = ''
ORDER BY a.attnum
"""

UNIQUE_KEYS = """
SELECT i.indisprimary, array_agg(a.attname::text ORDER BY k.ord)
FROM pg_index i
CROSS JOIN LATERAL unnest(i.indkey::int2[]) WITH ORDINALITY AS k(attnum, ord)
JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum
WHERE i.indrelid = %s::regclass AND i.indisunique
GROUP BY i.indexrelid, i.indisprimary
"""

FOREIGN_KEYS = """
SELECT child.attname::text, n.nspname || '.' || p.relname, parent.attname::text
FROM pg_constraint c
JOIN pg_class p ON p.oid = c.confrelid
JOIN pg_namespace n ON n.oid = p.relnamespace
JOIN pg_attribute child ON child.attrelid = c.conrelid AND child.attnum = c.conkey[1]
JOIN pg_attribute parent ON parent.attrelid = c.confrelid AND parent.attnum = c.confkey[1]
WHERE c.conrelid = %s::regclass AND c.contype = 'f' AND array_length(c.conkey, 1) = 1
"""

LOW_CARDINALITY = {"bool", "enum"}


@dataclass(frozen=True)
class Column:
    name: str
    base: str
    sql_type: str
    is_enum: bool
    not_null: bool
    typmod: int
    always_generated: bool  # GENERATED ALWAYS AS IDENTITY, which UPDATE may not set
    is_array: bool

    @property
    def can_be_unique(self) -> bool:
        return self.base != "bool" and not self.is_enum and not self.is_array


@dataclass(frozen=True)
class Parent:
    rows: int
    width: int


def value_sql(column: Column, i: str, width: int) -> str | None:
    """SQL for this column's value in row `i`, or None if we don't know the type."""
    if column.is_array:
        return f"'{{}}'::{column.sql_type}"
    if column.is_enum:
        values = f"enum_range(NULL::{column.sql_type})"
        return f"({values})[1 + (({i}) % array_length({values}, 1))::int]"
    if column.base == "int2":
        return f"(({i}) % 32000)::int2"
    if column.base in ("int4", "int8", "float4", "float8"):
        return f"({i})::{column.base}"
    if column.base == "numeric":
        if column.typmod < 4:
            return f"({i})::numeric"
        precision, scale = (column.typmod - 4) >> 16, (column.typmod - 4) & 0x7FF
        return f"(({i}) % {10 ** min(precision - scale, 18)})::{column.sql_type}"
    if column.base in ("text", "varchar", "bpchar", "citext"):
        limit = column.typmod - 4 if column.typmod >= 4 else 1_000_000
        length = max(1, min(limit, width - (1 if width < 127 else 4)))
        # Never cut digits off: a shortened number could repeat and break a unique index.
        return f"rpad(({i})::text, least({limit}, greatest(length(({i})::text), {length})), 'x')"
    if column.base == "uuid":
        return f"md5(({i})::text)::uuid"
    if column.base == "bool":
        return f"(({i}) % 2 = 0)"
    if column.base in ("timestamp", "timestamptz"):
        return f"('2025-01-01'::{column.base} + ({i}) * interval '1 second')"
    if column.base == "date":
        return f"('2020-01-01'::date + (({i}) % 2000)::int)"
    if column.base in ("json", "jsonb"):
        return f"json_build_object('k', rpad(({i})::text, {max(1, width - 12)}, 'x'))::{column.base}"
    if column.base == "bytea":
        return f"convert_to(rpad(({i})::text, {max(1, width)}, 'x'), 'UTF8')"
    if column.base == "inet":
        return f"('10.0.0.0'::inet + (({i}) % 16000000))"
    return None


def distinct_values(stats: ColumnStats, rows: int) -> int:
    count = -stats.n_distinct * rows if stats.n_distinct < 0 else stats.n_distinct
    return max(1, min(rows, round(count or rows)))


def read_columns(conn: psycopg.Connection, table: str) -> list[Column]:
    rows = conn.execute(COLUMNS, (quote_table(table),)).fetchall()
    return [Column(n, base, typ, kind == "e", *rest) for n, base, typ, kind, *rest in rows]


def plan_row_numbers(
    table: str,
    rows: int,
    columns: list[Column],
    stats: dict[str, ColumnStats],
    unique_keys: list[list[str]],
    parents: dict[str, int],
) -> dict[str, str]:
    """Decide which row number feeds each column, so that unique keys hold."""
    by_name = {c.name: c for c in columns}
    numbers = {}
    for column in columns:
        shape = stats.get(column.name, ColumnStats())
        distinct = parents.get(column.name) or distinct_values(shape, rows)
        source = f"((g * {SHUFFLE_PRIME}) % {rows})" if abs(shape.correlation) < SHUFFLED_BELOW else "(g - 1)"
        numbers[column.name] = f"({source} % {distinct}) + 1"

    unique = {key[0] for key in unique_keys if len(key) == 1}
    for name in unique:
        if parents.get(name, rows) < rows:
            raise ShadowlockError(
                f"{table}.{name} is unique but its parent table has fewer rows. Fix profile.json."
            )
        numbers[name] = "g"

    for key in unique_keys:
        if len(key) == 1 or unique & set(key):
            continue
        free = [n for n in key if n not in parents and by_name[n].can_be_unique]
        linked = [n for n in key if n in parents]
        if free:
            numbers[free[-1]] = "g"
        elif len(linked) >= 2 and parents[linked[0]] * parents[linked[1]] >= rows:
            first, second = linked[0], linked[1]
            numbers[first] = f"((g - 1) % {parents[first]}) + 1"
            numbers[second] = f"(((g - 1) / {parents[first]}) % {parents[second]}) + 1"
        else:
            raise ShadowlockError(
                f"Can't make unique rows for {table} ({', '.join(key)}). "
                'Add an entry under "overrides" in profile.json.'
            )
    return numbers


def read_links(conn: psycopg.Connection, table: str, sizes: dict[str, int]) -> dict[str, tuple[str, str]]:
    """Map each foreign key column to its (parent table, parent column)."""
    rows = conn.execute(FOREIGN_KEYS, (quote_table(table),))
    return {child: (parent, column) for child, parent, column in rows if sizes.get(parent)}


def fake_value(
    project: Project, table: str, column: Column, row_number: str, links: dict[str, tuple[str, str]]
) -> str:
    override = project.overrides.get(f"{table}.{column.name}")
    if override:
        return override
    # A foreign key copies its parent's width, so that text values match exactly.
    source_table, source_column = links.get(column.name, (table, column.name))
    width = project.tables[source_table].columns.get(source_column, ColumnStats()).avg_width
    value = value_sql(column, row_number, width)
    if value is None:
        raise ShadowlockError(
            f"Don't know how to fake {table}.{column.name} ({column.sql_type}). Add an SQL expression "
            'for it under "overrides" in profile.json, using g as the row number.'
        )
    return value


def with_nulls(column: Column, value: str, null_frac: float) -> str:
    if null_frac <= 0 or column.not_null:
        return value
    # ceil: one null in a million still has to fail a SET NOT NULL here.
    return f"CASE WHEN (g - 1) % 1000 < ceil({null_frac} * 1000) THEN NULL ELSE {value} END"


def insert_rows(conn: psycopg.Connection, table: str, rows: int, values: dict[str, str]) -> None:
    names = ", ".join(f'"{name}"' for name in values)
    try:
        conn.execute(
            f"INSERT INTO {quote_table(table)} ({names}) OVERRIDING SYSTEM VALUE "
            f"SELECT {', '.join(values.values())} FROM generate_series(1::bigint, {rows}) g"
        )
    except psycopg.errors.IntegrityError as error:
        raise ShadowlockError(
            f"Fake rows for {table} broke a constraint: {error.diag.message_primary}. "
            'Add an "overrides" entry in profile.json for the column involved.'
        ) from error


def fill_one(conn: psycopg.Connection, project: Project, table: str, sizes: dict[str, int]) -> ShadowTable:
    rows = sizes[table]
    columns = read_columns(conn, table)
    stats = project.tables[table].columns
    keys = conn.execute(UNIQUE_KEYS, (quote_table(table),)).fetchall()
    links = read_links(conn, table, sizes)
    parents = {child: sizes[parent] for child, (parent, _) in links.items()}
    numbers = plan_row_numbers(table, max(rows, 1), columns, stats, [key for _, key in keys], parents)

    if rows:
        values = {
            column.name: with_nulls(
                column,
                fake_value(project, table, column, numbers[column.name], links),
                stats.get(column.name, ColumnStats()).null_frac,
            )
            for column in columns
        }
        insert_rows(conn, table, rows, values)

    # Traffic looks rows up by primary key. An overridden key has values we can't recompute from a row
    # number, so those tables fall back to simpler queries.
    primary = {key[0] for is_primary, key in keys if is_primary and len(key) == 1}
    key = next((c for c in columns if c.name in primary), None)
    if key and f"{table}.{key.name}" in project.overrides:
        key = None
    writable = sorted((c for c in columns if not c.always_generated), key=lambda c: c.name in primary)
    return ShadowTable(
        name=table,
        rows=rows,
        columns=[c.name for c in columns],
        key=key.name if key else None,
        key_sql=fake_value(project, table, key, "{i}", links) if key else None,
        write_column=writable[0].name if writable else None,
    )


def run(conn: psycopg.Connection, project: Project, max_rows: int) -> dict[str, ShadowTable]:
    sizes = {name: min(table.rows, max_rows) for name, table in project.tables.items()}
    conn.execute("SET session_replication_role = replica")  # children may load before their parents
    tables = {name: fill_one(conn, project, name, sizes) for name in sizes}
    conn.execute("RESET session_replication_role")
    return tables
