"""Record the rehearsals that the demo page plays back.

    python demo/record.py    # writes demo/recording.json

Tables are rehearsed at their full size here, so nothing on the page is projected. The app has a pool
of 40 connections, because running out of connections is how a lock queue takes a real app down.
"""

from __future__ import annotations

import json
import os
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from shadowlock import pipeline
from shadowlock.cli import DEFAULT_SERVER
from shadowlock.models import Project, Run, Shadow
from shadowlock.steps import build_shadow, parse_migration, rehearse_once
from shadowlock.traffic import Load

DEMO = Path(__file__).parent
SERVER = os.environ.get("SHADOWLOCK_SERVER", DEFAULT_SERVER)
LOAD = Load(connections=40, period_s=0.2)  # 200 queries a second in total
BEFORE_S, AFTER_S = 1.0, 1.5

SCENARIOS = [
    {
        "id": "add-column",
        "table": "public.organizations",
        "sql": "ALTER TABLE organizations\n  ADD COLUMN log_retention_days integer;",
        "busy": True,
    },
    {
        "id": "add-index",
        "table": "public.invoices",
        "sql": "CREATE INDEX invoices_organization_id_idx\n  ON invoices (organization_id);",
        "busy": False,
    },
]


def pack(run: Run, end_s: float) -> dict:
    """Times in whole milliseconds from the start of the migration."""
    start = run.statements[0].start
    return {
        "outcome": run.outcome,
        "migration_ms": run.duration_ms,
        "freeze_ms": run.freeze.ms,
        "statements": [
            {"sql": s.sql, "from": round((s.start - start) * 1000), "to": round((s.end - start) * 1000)}
            for s in run.statements
        ],
        "queries": sorted(
            [round(due * 1000), max(0, round((done - due) * 1000)), int(kind == "write")]
            for kind, due, done in run.queries
            if -BEFORE_S <= due <= end_s
        ),
    }


def record(project: Project, shadow: Shadow, scenario: dict) -> dict:
    report = pipeline.run(SERVER, project, scenario["sql"])
    scripts = {"original": scenario["sql"], "safer": report.safer_sql}

    def rehearse(sql: str, busy: bool, cooldown_s: float) -> Run:
        migration = parse_migration.run(sql)
        return rehearse_once.run(
            SERVER, shadow, migration, [scenario["table"]], project.policy, busy, cooldown_s, LOAD
        )

    alone = rehearse(scenario["sql"], False, AFTER_S)
    runs = {name: rehearse(sql, scenario["busy"], 6.0) for name, sql in scripts.items()}
    end_s = max(run.duration_ms for run in runs.values()) / 1000 + AFTER_S
    return {
        "id": scenario["id"],
        "table": scenario["table"].removeprefix("public."),
        "rows": shadow.tables[scenario["table"]].rows,
        "slow_query_ms": project.policy.busy_seconds * 1000 if scenario["busy"] else 0,
        "alone_ms": alone.duration_ms,
        "end_ms": round(end_s * 1000),
        "report": report.to_dict(),
        "scripts": scripts,
        "runs": {name: pack(run, end_s) for name, run in runs.items()},
    }


def main() -> None:
    project = Project.load(DEMO.parent / "examples" / "shop")
    policy = replace(project.policy, max_rows=max(t.rows for t in project.tables.values()))
    shadow = build_shadow.run(SERVER, project, policy.max_rows)
    recording = {
        "recorded": datetime.now(UTC).date().isoformat(),
        "connections": LOAD.connections,
        "queries_per_second": round(LOAD.connections / LOAD.period_s),
        "scenarios": [record(project, shadow, scenario) for scenario in SCENARIOS],
    }
    (DEMO / "recording.json").write_text(json.dumps(recording, separators=(",", ":")) + "\n")
    for s in recording["scenarios"]:
        for name, run in s["runs"].items():
            print(
                s["id"],
                name,
                run["outcome"],
                f"migration {run['migration_ms']:.0f} ms,",
                f"longest wait {run['freeze_ms']:.0f} ms",
            )


if __name__ == "__main__":
    main()
