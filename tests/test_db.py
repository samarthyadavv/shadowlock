import pytest

from shadowlock import db
from shadowlock.models import ShadowlockError


def test_refuses_a_server_that_holds_real_databases(server):
    with db.connect(server) as conn:
        conn.execute("DROP DATABASE IF EXISTS customers_prod")
        conn.execute("CREATE DATABASE customers_prod")
        try:
            with pytest.raises(ShadowlockError, match="customers_prod"):
                db.refuse_real_server(conn)
        finally:
            conn.execute("DROP DATABASE customers_prod")
