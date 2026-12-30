"""Turn measurements into reasons an agent can act on."""

from __future__ import annotations

from shadowlock.models import Policy, Reason, Run

FIXES = {
    "table_freeze": (
        "Split it so no step holds a strong lock while it scans or rewrites the table: build indexes "
        "CONCURRENTLY, add constraints NOT VALID then VALIDATE, and change a column's type by adding a "
        "new column, backfilling in batches, then switching over."
    ),
    "lock_queue": (
        "Run SET lock_timeout = '500ms' first and retry if it times out. The migration then gives up "
        "its place in the queue instead of blocking everyone behind it."
    ),
    "breaks_running_app": (
        "Deploy code that no longer uses this column or table first. Ship this migration in a later release."
    ),
}


# Repeated runs of bench/accuracy.py came out up to 18% too low, so an estimate must clear the limit by more.
ESTIMATE_MARGIN = 1.25

# Foreign key, unique and check violations. Unlike NOT NULL, whose null rate is in the statistics,
# these depend on real values that Shadowlock never sees.
UNKNOWABLE = ("23503", "23505", "23514")


def shorten(sql: str | None, limit: int = 160) -> str | None:
    text = " ".join(sql.split()) if sql else sql
    return text if not text or len(text) <= limit else text[: limit - 1] + "…"


def seconds(ms: float) -> str:
    if ms < 20:  # each traffic worker only sends a query every 20 ms
        return "under 20 ms"
    return f"{ms:.0f} ms" if ms < 1000 else f"{ms / 1000:.1f} s"


def run(quiet: Run, busy: Run | None, freeze_ms: float, estimated: bool, policy: Policy) -> list[Reason]:
    if quiet.outcome in ("error", "timeout", "lock_timeout"):
        failed = quiet.statements[-1].sql
        if quiet.error.startswith(UNKNOWABLE):
            return [
                Reason(
                    "cannot_test_rule",
                    f"The fake rows break this rule ({quiet.error}). Statistics can't show whether your "
                    "real rows do.",
                    "Ask the user to run a read-only query on production that counts rows breaking the rule. "
                    'If there are none, add an "overrides" entry in profile.json so the fake rows obey it.',
                    statement=shorten(failed),
                )
            ]
        fix = "Fix the statement. If existing rows break the new rule, backfill or clean them first."
        if quiet.outcome == "timeout":
            fix = "Split the work into batches, or have a human raise max_run_seconds in policy.json."
        return [Reason("migration_failed", quiet.error, fix, statement=shorten(failed))]

    reasons = []
    if freeze_ms * (ESTIMATE_MARGIN if estimated else 1) > policy.max_freeze_ms:
        worst = quiet.freeze
        how = (
            f" (estimated at production size, judged with a {ESTIMATE_MARGIN - 1:.0%} margin)"
            if estimated
            else ""
        )
        reasons.append(
            Reason(
                "table_freeze",
                f"App {worst.kind}s on {worst.table} would wait {seconds(freeze_ms)}{how}. "
                f"The limit is {seconds(policy.max_freeze_ms)}.",
                FIXES["table_freeze"],
                worst.table,
                shorten(worst.statement),
                freeze_ms,
            )
        )

    if busy and busy.freeze.ms - quiet.freeze.ms > policy.max_freeze_ms:
        reasons.append(
            Reason(
                "lock_queue",
                f"If one slow query is already reading {busy.freeze.table}, this migration queues behind it "
                f"and all app traffic on the table queues behind the migration. With a "
                f"{policy.busy_seconds:g} s query the app froze for {seconds(busy.freeze.ms)}. A longer query "
                f"means a longer freeze.",
                FIXES["lock_queue"],
                busy.freeze.table,
                shorten(busy.freeze.statement),
                busy.freeze.ms,
            )
        )

    if not policy.allow_breaking:
        for table, error in quiet.broken_queries.items():
            reasons.append(
                Reason(
                    "breaks_running_app",
                    f"App code that is still running fails on {table} after this migration ({error}).",
                    FIXES["breaks_running_app"],
                    table,
                )
            )
    return reasons
