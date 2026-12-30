"""Split a migration into statements and work out which tables it touches."""

from __future__ import annotations

import postgast

from shadowlock.models import Migration, ShadowlockError, Statement

# Most migration tools wrap each file in a transaction, so we do too unless the file says otherwise.
NO_TRANSACTION = "-- shadowlock: no-transaction"

OPAQUE = {"do_stmt", "call_stmt", "select_stmt"}


def full_name(relation) -> str:
    return f"{relation.schemaname or 'public'}.{relation.relname}"


def is_concurrent(node) -> bool:
    kind = node.WhichOneof("node")
    return kind in ("index_stmt", "drop_stmt", "reindex_stmt") and (
        getattr(getattr(node, kind), "concurrent", False)
        or any(p.def_elem.defname == "concurrently" for p in getattr(getattr(node, kind), "params", []))
    )


def tables_in(node) -> set[str]:
    found = {full_name(m) for _, m in postgast.walk(node) if type(m).__name__ == "RangeVar"}
    if node.WhichOneof("node") == "drop_stmt":
        # DROP TABLE and DROP INDEX name their targets as plain string lists.
        for target in node.drop_stmt.objects:
            parts = [item.string.sval for item in target.list.items]
            found.add(".".join(parts if len(parts) == 2 else ["public", *parts]))
    return found


def adds_data_rule(node) -> bool:
    """True if existing rows could break it in a way that table statistics can't reveal."""
    names = [(type(m).__name__, m) for _, m in postgast.walk(node)]
    return any(kind == "Constraint" for kind, _ in names) or any(
        kind == "IndexStmt" and m.unique for kind, m in names
    )


def run(sql: str) -> Migration:
    try:
        tree = postgast.parse(sql)
    except postgast.PgQueryError as error:
        raise ShadowlockError(f"The migration is not valid Postgres SQL: {error}") from error
    if not tree.stmts:
        raise ShadowlockError("The migration has no statements.")

    texts = postgast.split(sql)
    nodes = [raw.stmt for raw in tree.stmts]
    kinds = [node.WhichOneof("node") for node in nodes]

    if "transaction_stmt" in kinds:
        mode = "file"
    elif NO_TRANSACTION in sql or any(is_concurrent(node) for node in nodes):
        mode = "autocommit"
    else:
        mode = "transaction"

    return Migration(
        statements=[Statement(text.strip(), kind) for text, kind in zip(texts, kinds, strict=True)],
        tables=set().union(*(tables_in(node) for node in nodes)),
        mode=mode,
        opaque=bool(OPAQUE & set(kinds)),
        adds_data_rule=any(
            adds_data_rule(node) for node in nodes if node.WhichOneof("node") != "create_stmt"
        ),
    )
