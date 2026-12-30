"""Shared fixtures. Tests marked with `server` need a throwaway Postgres in SHADOWLOCK_SERVER."""

import json
import os
from pathlib import Path

import pytest

from shadowlock.models import Project

SHOP = Path(__file__).parent.parent / "examples" / "shop"


@pytest.fixture(scope="session")
def server() -> str:
    dsn = os.environ.get("SHADOWLOCK_SERVER")
    if not dsn:
        pytest.skip("set SHADOWLOCK_SERVER to run tests against Postgres")
    return dsn


@pytest.fixture
def make_project(tmp_path):
    """The example shop, made small enough for quick tests, with any policy changes you pass."""

    def make(invoices: int = 200_000, **policy) -> Project:
        profile = json.loads((SHOP / "profile.json").read_text())
        profile["tables"]["public.invoices"]["rows"] = invoices
        profile["tables"]["public.users"]["rows"] = 20_000
        (tmp_path / "schema.sql").write_text((SHOP / "schema.sql").read_text())
        (tmp_path / "profile.json").write_text(json.dumps(profile))
        (tmp_path / "policy.json").write_text(json.dumps({"busy_seconds": 2, **policy}))
        return Project.load(tmp_path)

    return make
