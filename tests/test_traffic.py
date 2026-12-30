import time

import pytest

from shadowlock import db
from shadowlock.models import Policy, Project, TableProfile
from shadowlock.steps import build_shadow
from shadowlock.traffic import Traffic


@pytest.mark.parametrize(
    "columns",
    [
        "id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, name text",
        "id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY",
        "id uuid PRIMARY KEY",
        "a int, b int, PRIMARY KEY (a, b)",
        "name text",
    ],
)
def test_reads_and_writes_work_on_any_table_shape(server, columns):
    project = Project(f"CREATE TABLE t ({columns})", {"public.t": TableProfile(100)}, {}, Policy())
    shadow = build_shadow.run(server, project, 100)
    traffic = Traffic(lambda: db.connect(server, dbname=shadow.template), [shadow.tables["public.t"]])
    traffic.start()
    time.sleep(0.3)
    samples = traffic.stop()
    assert {s.kind for s in samples} == {"read", "write"}
    assert [s.error for s in samples if s.error] == []
