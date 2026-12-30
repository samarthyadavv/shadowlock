from shadowlock.steps import parse_migration, rewrite_safely


def rewrite(sql: str, must_change: bool = True) -> str | None:
    return rewrite_safely.run(parse_migration.run(sql), {"public.a", "public.b"}, 500, must_change)


def test_index_becomes_concurrent_without_a_lock_timeout():
    script = rewrite("CREATE INDEX i ON a (x)")
    assert "CREATE INDEX CONCURRENTLY i ON a" in script
    assert "lock_timeout" not in script


def test_timeout_is_lifted_around_a_concurrent_index():
    script = rewrite(
        "ALTER TABLE a ADD COLUMN y int; CREATE INDEX i ON a (x); ALTER TABLE a ADD COLUMN z int"
    )
    settings = [line for line in script.splitlines() if line.startswith("SET")]
    assert settings == [
        "SET lock_timeout = '500ms';",
        "SET lock_timeout = '0';",
        "SET lock_timeout = '500ms';",
    ]


def test_index_on_a_new_table_is_left_alone():
    assert rewrite("CREATE TABLE c (x int); CREATE INDEX i ON c (x)") is None


def test_combined_alter_is_split_into_validated_steps():
    script = rewrite("ALTER TABLE a ALTER COLUMN x SET NOT NULL, ADD FOREIGN KEY (b_id) REFERENCES b (id)")
    assert script.startswith("-- shadowlock: no-transaction")
    assert "CHECK (x IS NOT NULL) NOT VALID" in script
    assert "ADD CONSTRAINT a_b_id_fkey FOREIGN KEY (b_id) REFERENCES b (id) NOT VALID" in script
    assert "VALIDATE CONSTRAINT a_b_id_fkey" in script


def test_unique_constraint_is_built_from_a_concurrent_index():
    script = rewrite("ALTER TABLE a ADD CONSTRAINT a_x_key UNIQUE (x)")
    assert "CREATE UNIQUE INDEX CONCURRENTLY a_x_key ON a (x)" in script
    assert "ADD CONSTRAINT a_x_key UNIQUE USING INDEX a_x_key" in script


def test_type_change_has_no_automatic_fix():
    assert rewrite("ALTER TABLE a ALTER COLUMN x TYPE bigint") is None


def test_quick_change_only_gets_a_timeout():
    assert rewrite("ALTER TABLE a ADD COLUMN y int", must_change=False).startswith(
        "SET lock_timeout = '500ms'"
    )


def test_output_is_valid_sql():
    parse_migration.run(rewrite('ALTER TABLE a ALTER COLUMN "Weird Name" SET NOT NULL'))
