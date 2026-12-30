import pytest

from shadowlock.models import ShadowlockError
from shadowlock.steps import parse_migration


def test_finds_both_sides_of_a_foreign_key():
    migration = parse_migration.run("ALTER TABLE a ADD CONSTRAINT f FOREIGN KEY (b_id) REFERENCES s.b (id)")
    assert migration.tables == {"public.a", "s.b"}
    assert migration.adds_data_rule


def test_finds_dropped_tables():
    assert parse_migration.run("DROP TABLE a, s.b").tables == {"public.a", "s.b"}


@pytest.mark.parametrize(
    ("sql", "mode"),
    [
        ("ALTER TABLE a ADD COLUMN b int", "transaction"),
        ("CREATE INDEX CONCURRENTLY i ON a (b)", "autocommit"),
        ("DROP INDEX CONCURRENTLY i", "autocommit"),
        ("REINDEX INDEX CONCURRENTLY i", "autocommit"),
        ("-- shadowlock: no-transaction\nALTER TABLE a ADD COLUMN b int", "autocommit"),
        ("BEGIN; ALTER TABLE a ADD COLUMN b int; COMMIT;", "file"),
    ],
)
def test_transaction_mode(sql, mode):
    assert parse_migration.run(sql).mode == mode


def test_do_blocks_are_flagged_because_we_cannot_see_inside():
    assert parse_migration.run("DO $$ BEGIN PERFORM 1; END $$").opaque


@pytest.mark.parametrize("sql", ["ALTER TABEL a", "", "-- nothing here"])
def test_rejects_sql_it_cannot_rehearse(sql):
    with pytest.raises(ShadowlockError):
        parse_migration.run(sql)
