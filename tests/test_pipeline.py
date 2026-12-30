"""End-to-end rehearsals against a real Postgres."""

import pytest

from shadowlock import db, pipeline


def codes(report) -> set[str]:
    return {reason.code for reason in report.reasons}


def test_replays_the_add_column_outage_and_its_fix(server, make_project):
    """The shape of LLM Gateway's 19 October 2026 outage: ADD COLUMN stuck behind a slow query."""
    report = pipeline.run(server, make_project(), "ALTER TABLE organizations ADD COLUMN note text")
    assert codes(report) == {"lock_queue"}
    assert report.freeze_ms < 500  # harmless on its own, which is why tests miss it
    assert report.busy_freeze_ms > 1500
    assert "lock_timeout" in report.safer_sql


def test_one_transaction_holds_the_first_lock_to_the_end(server, make_project):
    """Why NOT VALID then VALIDATE must commit separately. The sleep stands in for a long VALIDATE, so
    the result doesn't depend on how fast this machine is."""
    project = make_project(max_freeze_ms=250)
    steps = (
        "SET lock_timeout = '100ms'; "
        "ALTER TABLE invoices ADD CONSTRAINT c CHECK (total_cents >= 0) NOT VALID; "
        "SELECT pg_sleep(1); "
        "ALTER TABLE invoices VALIDATE CONSTRAINT c;"
    )
    assert "table_freeze" in codes(pipeline.run(server, project, steps))
    assert pipeline.run(server, project, "-- shadowlock: no-transaction\n" + steps).verdict == "safe"


def test_missing_data_fails_not_null(server, make_project):
    report = pipeline.run(server, make_project(), "ALTER TABLE users ALTER COLUMN phone SET NOT NULL")
    assert codes(report) == {"migration_failed"}
    assert "null values" in report.summary


def test_dropping_a_column_the_app_reads(server, make_project):
    sql = "SET lock_timeout = '300ms'; ALTER TABLE users DROP COLUMN phone"
    assert codes(pipeline.run(server, make_project(), sql)) == {"breaks_running_app"}
    assert pipeline.run(server, make_project(allow_breaking=True), sql).verdict == "safe"


def test_new_table_is_safe(server, make_project):
    assert pipeline.run(server, make_project(), "CREATE TABLE coupons (id int PRIMARY KEY)").verdict == "safe"


def test_runaway_migration_is_stopped(server, make_project):
    report = pipeline.run(server, make_project(max_run_seconds=2), "SELECT pg_sleep(60)")
    assert codes(report) == {"migration_failed"}
    assert "max_run_seconds" in report.reasons[0].message


@pytest.mark.parametrize(
    "sql",
    [
        "COPY organizations TO PROGRAM 'cat > /tmp/shadowlock_escape'",
        "ALTER SYSTEM SET work_mem = '1GB'",
        "ALTER ROLE CURRENT_USER SUPERUSER",
    ],
)
def test_hostile_sql_has_no_power_over_the_server(server, make_project, sql):
    report = pipeline.run(server, make_project(), "-- shadowlock: no-transaction\n" + sql)
    assert codes(report) == {"migration_failed"}
    assert "42501" in report.reasons[0].message  # insufficient_privilege


def test_one_migration_cannot_rig_the_next(server, make_project):
    project = make_project()
    pipeline.run(server, project, "ALTER ROLE CURRENT_USER SET lock_timeout = '1ms'")
    report = pipeline.run(server, project, "ALTER TABLE organizations ADD COLUMN note text")
    assert codes(report) == {"lock_queue"}


def test_copies_are_removed(server, make_project):
    pipeline.run(server, make_project(), "CREATE TABLE coupons (id int)")
    with db.connect(server) as conn:
        left = conn.execute(
            "SELECT count(*) FROM pg_database WHERE datname LIKE 'shadowlock\\_run\\_%'"
        ).fetchone()
    assert left[0] == 0
