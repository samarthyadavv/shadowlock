"""Connections to the shadow server, and the guard that keeps us off real ones."""

from __future__ import annotations

import psycopg
from psycopg import sql

from shadowlock.models import ShadowlockError

PREFIX = "shadowlock_"
SYSTEM_DATABASES = {"postgres", "template0", "template1"}


def connect(dsn: str, **overrides) -> psycopg.Connection:
    # prepare_threshold=None: a prepared plan would hide "column does not exist" errors.
    return psycopg.connect(dsn, autocommit=True, prepare_threshold=None, connect_timeout=10, **overrides)


def refuse_real_server(conn: psycopg.Connection) -> None:
    names = {row[0] for row in conn.execute("SELECT datname FROM pg_database")}
    strangers = {n for n in names - SYSTEM_DATABASES if not n.startswith(PREFIX)}
    if strangers:
        raise ShadowlockError(
            f"This server holds other databases ({', '.join(sorted(strangers))}). "
            "Shadowlock runs untrusted SQL, so give it a throwaway Postgres: `docker compose up -d`."
        )


def drop_database(conn: psycopg.Connection, name: str) -> None:
    conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def quote_table(name: str) -> str:
    schema, table = name.split(".", 1)
    return f'"{schema}"."{table}"'
