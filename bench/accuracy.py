"""Compare the estimate from small rehearsals with a real run at full size.

    python bench/accuracy.py            # writes bench/RESULTS.md

Each case runs three times. The estimate only sees 250,000 and 1,000,000 rows. The real run uses all
8,000,000, on the same machine, so this checks the projection and not the difference between
this machine and your production server.
"""

from __future__ import annotations

import os
import platform
from dataclasses import replace
from pathlib import Path

from shadowlock.cli import DEFAULT_SERVER
from shadowlock.models import Project, TableProfile
from shadowlock.steps import build_shadow, estimate_freeze, parse_migration, rehearse_once

SERVER = os.environ.get("SHADOWLOCK_SERVER", DEFAULT_SERVER)
FULL_ROWS = 8_000_000
CAP = 1_000_000
REPEATS = 3
CASES = {
    "Change column type": "ALTER TABLE invoices ALTER COLUMN tax_rate TYPE numeric(6, 4)",
    "Plain CREATE INDEX": "CREATE INDEX i ON invoices (organization_id)",
    "SET NOT NULL": "ALTER TABLE invoices ALTER COLUMN status SET NOT NULL",
    "Add foreign key": (
        "ALTER TABLE invoices ADD CONSTRAINT f FOREIGN KEY (organization_id) REFERENCES organizations (id)"
    ),
}


def main() -> None:
    project = Project.load(Path("examples/shop"))
    invoices = project.tables["public.invoices"]
    project = replace(
        project, tables={**project.tables, "public.invoices": TableProfile(FULL_ROWS, invoices.columns)}
    )
    shadows = {rows: build_shadow.run(SERVER, project, rows) for rows in (CAP // 4, CAP, FULL_ROWS)}

    lines = ["| Migration | Run | Estimated freeze | Real freeze | Error |", "|---|---|---|---|---|"]
    for title, sql in CASES.items():
        migration = parse_migration.run(sql)
        tables = [t for t in shadows[CAP].tables if t in migration.tables]
        for repeat in range(1, REPEATS + 1):
            small, large, real = (
                rehearse_once.run(SERVER, shadows[rows], migration, tables, project.policy, busy=False)
                for rows in (CAP // 4, CAP, FULL_ROWS)
            )
            guess = estimate_freeze.run(small, large, FULL_ROWS)
            error = (guess - real.freeze.ms) / real.freeze.ms
            lines.append(
                f"| {title} | {repeat} | {guess / 1000:.2f} s | {real.freeze.ms / 1000:.2f} s | {error:+.0%} |"
            )
            print(lines[-1], flush=True)

    Path("bench/RESULTS.md").write_text(
        f"# Estimate vs real run\n\n{FULL_ROWS:,} rows, estimated from {CAP // 4:,} and {CAP:,}. "
        f"{os.cpu_count()} CPUs, {platform.system()}, Postgres 16.\n\n" + "\n".join(lines) + "\n"
    )


if __name__ == "__main__":
    main()
