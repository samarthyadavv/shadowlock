import pytest

from shadowlock import db
from shadowlock.models import ColumnStats, Policy, Project, ShadowlockError, TableProfile
from shadowlock.steps import build_shadow

SCHEMA = """
CREATE TYPE mood AS ENUM ('ok', 'bad');
CREATE TABLE parent (id uuid PRIMARY KEY, email varchar(12) UNIQUE);
CREATE TABLE child (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    parent_id uuid NOT NULL REFERENCES parent (id),
    mood mood NOT NULL, tags text[] NOT NULL, extra jsonb, price numeric(4, 2),
    phone_extension text,
    doubled bigint GENERATED ALWAYS AS (id * 2) STORED
);
CREATE TABLE member (
    parent_id uuid REFERENCES parent (id), child_id bigint REFERENCES child (id),
    PRIMARY KEY (parent_id, child_id)
);
"""


def project(schema: str, tables: dict, overrides: dict | None = None) -> Project:
    return Project(schema, tables, overrides or {}, Policy())


def test_fake_rows_obey_the_schema_and_the_statistics(server):
    shape = {"extra": ColumnStats(null_frac=0.25), "parent_id": ColumnStats(n_distinct=50, correlation=0.0)}
    shadow = build_shadow.run(
        server,
        project(
            SCHEMA,
            {
                "public.parent": TableProfile(200),
                "public.child": TableProfile(5000, shape),
                "public.member": TableProfile(3000),
            },
        ),
        10_000,
    )
    with db.connect(server, dbname=shadow.template) as conn:

        def one(query):
            return conn.execute(query).fetchone()[0]

        assert one("SELECT count(*) FROM child") == 5000
        assert (
            one("SELECT count(*) FROM child LEFT JOIN parent p ON p.id = parent_id WHERE p.id IS NULL") == 0
        )
        assert one("SELECT count(*) FROM member LEFT JOIN child c ON c.id = child_id WHERE c.id IS NULL") == 0
        assert one("SELECT avg((extra IS NULL)::int) FROM child") == pytest.approx(0.25, abs=0.01)
        # Every table must belong to the unprivileged role that runs the migration.
        assert one("SELECT count(DISTINCT tableowner) FROM pg_tables WHERE schemaname = 'public'") == 1
        assert one("SELECT tableowner FROM pg_tables WHERE tablename = 'child'") == shadow.role


def test_unknown_types_ask_for_an_override(server):
    tables = {"public.p": TableProfile(10)}
    schema = "CREATE TABLE p (id int PRIMARY KEY, spot point)"
    with pytest.raises(ShadowlockError, match="public.p.spot"):
        build_shadow.run(server, project(schema, tables), 100)
    build_shadow.run(server, project(schema, tables, {"public.p.spot": "point(g, g)"}), 100)
