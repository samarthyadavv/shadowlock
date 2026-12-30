"""Build (or reuse) a template database with the real schema and fake rows.

Filling a million rows takes a while, and an agent rehearses many drafts in a row, so
the filled database is kept and each rehearsal gets a cheap file-level copy of it.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict

import postgast
import psycopg
from psycopg import sql

from shadowlock import db
from shadowlock.models import Project, Shadow, ShadowlockError, ShadowTable
from shadowlock.steps import fill_tables

INDEX_OWNERS = """
SELECT n.nspname || '.' || i.relname, tn.nspname || '.' || t.relname
FROM pg_index x
JOIN pg_class i ON i.oid = x.indexrelid JOIN pg_namespace n ON n.oid = i.relnamespace
JOIN pg_class t ON t.oid = x.indrelid JOIN pg_namespace tn ON tn.oid = t.relnamespace
WHERE n.nspname NOT IN ('pg_catalog', 'pg_toast', 'information_schema')
"""

BUILD_VERSION = 2  # bump when fill_tables changes, so old templates are not reused


def template_name(project: Project, max_rows: int) -> str:
    content = json.dumps(
        [
            BUILD_VERSION,
            project.schema_sql,
            project.overrides,
            max_rows,
            {name: asdict(table) for name, table in project.tables.items()},
        ],
        sort_keys=True,
    )
    return f"{db.PREFIX}t_{hashlib.sha256(content.encode()).hexdigest()[:16]}"


def needs_superuser(statement: str) -> bool:
    node = postgast.parse(statement).stmts[0].stmt
    return node.WhichOneof("node") == "create_extension_stmt" or (
        node.WhichOneof("node") == "comment_stmt"
        and node.comment_stmt.objtype == postgast.pg_query_pb2.OBJECT_EXTENSION
    )


def apply_schema(conn: psycopg.Connection, schema_sql: str, role: str) -> None:
    # Newer pg_dump versions add psql-only lines (\restrict) that a server can't run.
    text = "\n".join(line for line in schema_sql.splitlines() if not line.startswith("\\"))
    for statement in postgast.split(text):
        as_app = sql.SQL("SET ROLE {}").format(sql.Identifier(role))
        conn.execute("RESET ROLE" if needs_superuser(statement) else as_app)
        try:
            conn.execute(statement)
        except psycopg.Error as error:
            raise ShadowlockError(f"schema.sql failed: {error}\nStatement: {statement[:200]}") from error
    conn.execute("RESET ALL")  # pg_dump empties search_path
    conn.execute("RESET ROLE")


def run(server_dsn: str, project: Project, max_rows: int) -> Shadow:
    template = template_name(project, max_rows)
    role = f"{template}_app"

    with db.connect(server_dsn) as server:
        db.refuse_real_server(server)
        saved = server.execute(
            "SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = %s",
            (template,),
        ).fetchone()
        if saved and saved[0]:
            state = json.loads(saved[0])
            return Shadow(
                template,
                role,
                {name: ShadowTable(**table) for name, table in state["tables"].items()},
                state["index_owner"],
            )

        db.drop_database(server, template)  # left over from an interrupted build
        if not server.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
            server.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(role)))
        server.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(template)))
        # The role gets the schema but not the database, so a migration can't touch the template.
        server.execute(
            sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(
                sql.Identifier(template), sql.Identifier(role)
            )
        )
        with db.connect(server_dsn, dbname=template) as conn:
            conn.execute(sql.SQL("ALTER SCHEMA public OWNER TO {}").format(sql.Identifier(role)))
            apply_schema(conn, project.schema_sql, role)
            tables = fill_tables.run(conn, project, max_rows)
            index_owner = dict(conn.execute(INDEX_OWNERS).fetchall())
            conn.execute("VACUUM (ANALYZE)")

        # The comment is written last, so a template without one is known to be half-built.
        state = {"tables": {n: asdict(t) for n, t in tables.items()}, "index_owner": index_owner}
        server.execute(
            sql.SQL("COMMENT ON DATABASE {} IS {}").format(
                sql.Identifier(template), sql.Literal(json.dumps(state))
            )
        )
    return Shadow(template, role, tables, index_owner)
