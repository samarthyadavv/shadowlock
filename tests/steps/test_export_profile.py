import shutil

import pytest
from psycopg.conninfo import make_conninfo

from shadowlock import db
from shadowlock.models import Project
from shadowlock.steps import export_profile


@pytest.mark.skipif(not shutil.which("pg_dump"), reason="pg_dump is not installed")
def test_export_never_contains_customer_values(server, tmp_path):
    name = "shadowlock_export_test"
    with db.connect(server) as admin:
        db.drop_database(admin, name)
        admin.execute(f"CREATE DATABASE {name}")
        try:
            with db.connect(server, dbname=name) as conn:
                conn.execute("CREATE TABLE people (id int PRIMARY KEY, city text)")
                conn.execute("INSERT INTO people SELECT g, 'Secretville' FROM generate_series(1, 500) g")
                conn.execute("ANALYZE")
                leak = conn.execute(
                    "SELECT most_common_vals::text FROM pg_stats WHERE attname = 'city'"
                ).fetchone()
            assert "Secretville" in leak[0]  # Postgres statistics really do hold the value

            export_profile.run(make_conninfo(server, dbname=name), tmp_path)
        finally:
            db.drop_database(admin, name)

    written = (tmp_path / "profile.json").read_text() + (tmp_path / "schema.sql").read_text()
    assert "Secretville" not in written
    assert Project.load(tmp_path).tables["public.people"].rows == 500
