"""Read table sizes and column shapes from a real database. Never reads a row.

pg_stats also holds most_common_vals and histogram_bounds, which are real customer
values. Those columns are deliberately not selected.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import psycopg

from shadowlock.models import ShadowlockError

SIZES = """
SELECT n.nspname || '.' || c.relname, c.reltuples::bigint
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind = 'r' AND n.nspname NOT IN ('pg_catalog', 'information_schema')
ORDER BY 1
"""

SHAPES = """
SELECT schemaname || '.' || tablename, attname, null_frac, n_distinct, avg_width,
       coalesce(correlation, 0)
FROM pg_stats
WHERE schemaname NOT IN ('pg_catalog', 'information_schema')
"""


def run(dsn: str, folder: Path) -> dict[str, int]:
    with psycopg.connect(dsn, options="-c default_transaction_read_only=on") as conn:
        sizes = dict(conn.execute(SIZES).fetchall())
        shapes = conn.execute(SHAPES).fetchall()

    never_analyzed = [name for name, rows in sizes.items() if rows < 0]
    if never_analyzed:
        raise ShadowlockError(
            f"No size estimate for {', '.join(never_analyzed)}. Run ANALYZE there, then export again."
        )

    tables = {name: {"rows": rows, "columns": {}} for name, rows in sizes.items()}
    for table, column, null_frac, n_distinct, width, correlation in shapes:
        if table in tables:
            tables[table]["columns"][column] = {
                "null_frac": round(null_frac, 4),
                "n_distinct": round(n_distinct, 4),
                "avg_width": width,
                "correlation": round(correlation, 2),
            }

    folder.mkdir(parents=True, exist_ok=True)
    dump = subprocess.run(
        ["pg_dump", "--schema-only", "--no-owner", "--no-privileges", "--dbname", dsn],
        capture_output=True,
        text=True,
    )
    if dump.returncode != 0:
        raise ShadowlockError(f"pg_dump failed: {dump.stderr.strip()}")
    (folder / "schema.sql").write_text(dump.stdout)
    (folder / "profile.json").write_text(json.dumps({"tables": tables, "overrides": {}}, indent=2))
    return sizes
