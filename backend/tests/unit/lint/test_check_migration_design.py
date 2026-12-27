"""Exercise the migration hook with historical DDL shapes and new revisions."""

import ast
from pathlib import Path
from textwrap import indent

import pytest
from lint import check_migration_design

_CASES = [
    (
        "not-valid",
        'op.create_check_constraint("lowercase", "user", "email = lower(email)")',
        'op.create_check_constraint("lowercase", "user", "email = lower(email)", '
        "postgresql_not_valid=True)",
    ),
    (
        "not-valid",
        'op.create_foreign_key("invocation", "chat_message", "tool_call", ["call"], ["id"])',
        'op.create_foreign_key("invocation", "chat_message", "tool_call", ["call"], ["id"], '
        "postgresql_not_valid=True)",
    ),
    (
        "deferrable",
        'op.create_table("plugin", sa.ForeignKeyConstraint(["id"], ["version.id"], deferrable=True))',
        'op.create_table("plugin", sa.ForeignKeyConstraint(["id"], ["version.id"]))',
    ),
    (
        "not-null",
        'op.add_column("connector_credential_pair", sa.Column("total", sa.Integer(), nullable=False))',
        'op.add_column("connector_credential_pair", sa.Column("total", sa.Integer(), '
        'nullable=False, server_default="0"))',
    ),
    (
        "blocking-index",
        'op.create_index("ix_status", "index_attempt", ["status"], postgresql_concurrently=True)',
        "bind = op.get_bind()\nbind.commit()\n"
        'with bind.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:\n'
        '    conn.exec_driver_sql("CREATE INDEX CONCURRENTLY ix_status ON index_attempt (status)")',
    ),
    (
        "blocking-index",
        'op.create_unique_constraint("uq_status", "index_attempt", ["status"])',
        "bind = op.get_bind()\nbind.commit()\n"
        'with bind.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:\n'
        '    conn.exec_driver_sql("CREATE UNIQUE INDEX CONCURRENTLY uq_status ON index_attempt (status)")\n'
        '    conn.exec_driver_sql("ALTER TABLE index_attempt ADD CONSTRAINT uq_status UNIQUE USING INDEX uq_status")',
    ),
    (
        "blocking-index",
        'op.create_primary_key("pk", "index_attempt", ["id"])',
        'op.execute("ALTER TABLE index_attempt ADD CONSTRAINT pk PRIMARY KEY USING INDEX pk")',
    ),
    (
        "blocking-index",
        'op.create_unique_constraint("uq_status", table_name="index_attempt", columns=["status"])',
        'op.execute("ALTER TABLE index_attempt ADD CONSTRAINT uq_status UNIQUE USING INDEX uq_status")',
    ),
    (
        "blocking-index",
        'op.create_primary_key("pk", table_name="index_attempt", columns=["id"])',
        'op.execute("ALTER TABLE index_attempt ADD CONSTRAINT pk PRIMARY KEY USING INDEX pk")',
    ),
    (
        "blocking-index",
        'op.create_exclude_constraint("ex", "index_attempt", ("id", "="))',
        'op.create_table("index_attempt")\n'
        'op.create_exclude_constraint("ex", "index_attempt", ("id", "="))',
    ),
    *(
        (
            "blocking-index",
            f'op.add_column("index_attempt", sa.Column("key", sa.String(), {option}=True))',
            'op.add_column("index_attempt", sa.Column("key", sa.String()))',
        )
        for option in ("index", "unique")
    ),
    (
        "blocking-index",
        'op.add_column("index_attempt", sa.Column("key", sa.Integer(), primary_key=True), '
        "inline_primary_key=True)",
        'op.add_column("index_attempt", sa.Column("key", sa.Integer(), primary_key=True))',
    ),
    # 2f930589ddab
    (
        "reflect-columns",
        'columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("chat_input")}',
        'columns = column_names(op.get_bind(), "chat_input")',
    ),
    (
        "reflect-columns",
        'chat_input = sa.Table("chat_input", sa.MetaData(), autoload_with=op.get_bind())',
        'chat_input = sa.table("chat_input", sa.column("id"))',
    ),
    # 9b66d3156fc6, 16c37a30adf2, 4a1e4b1c89d2 and 7cc3fcc116c1
    (
        "reflect-constraints",
        'names = {i["name"] for i in sa.inspect(op.get_bind()).get_indexes("chat_session")}',
        'names = index_names(op.get_bind(), "chat_session")',
    ),
    (
        "reflect-constraints",
        'fks = sa.inspect(op.get_bind()).get_foreign_keys("chat_session")',
        'fks = foreign_keys(op.get_bind(), "chat_session")',
    ),
    (
        "reflect-constraints",
        'checks = sa.inspect(op.get_bind()).get_check_constraints("user_file")',
        'checks = check_constraint_definitions(op.get_bind(), "user_file")',
    ),
    (
        "reflect-constraints",
        'uniques = sa.inspect(op.get_bind()).get_unique_constraints("user_file")',
        'uniques = op.get_bind().execute(sa.text("SELECT 1"))',
    ),
    (
        "reflect-constraints",
        'pk = sa.inspect(op.get_bind()).get_pk_constraint("user_file")',
        'pk = op.get_bind().execute(sa.text("SELECT 1"))',
    ),
    # 9b66d3156fc6
    (
        "list-tables",
        'exists = "user_project" in sa.inspect(op.get_bind()).get_table_names()',
        'exists = table_exists(op.get_bind(), "user_project")',
    ),
]
_CATALOG_CASES = [
    case
    for case in _CASES
    if case[0] in ("reflect-columns", "reflect-constraints", "list-tables")
]


def _revision(directory: Path, revision: str, parent: str | None, body: str) -> Path:
    path = directory / f"{revision}.py"
    path.write_text(
        f"revision: str = {revision!r}\ndown_revision = {parent!r}\n"
        "def upgrade() -> None:\n" + indent(body, "    ") + "\n",
        encoding="utf-8",
    )
    return path


@pytest.mark.parametrize(
    "statement",
    [
        'op.drop_column("token_rate_limit", "model_configuration_id")',
        'op.drop_table("events")',
        'op.rename_table("events", "log")',
        'batch_op.alter_column("name", new_column_name="title")',
        'batch_op.drop_column("name")',
        'op.execute("DROP TABLE IF EXISTS events")',
        'op.execute(sa.text("ALTER TABLE t DROP COLUMN IF EXISTS value"))',
        'conn.exec_driver_sql(f"alter table {name} drop old")',
        'op.execute(f"ALTER TABLE {name} RENAME TO log")',
        'op.execute("ALTER TABLE t RENAME COLUMN value TO amount")',
        'op.execute("ALTER TABLE t RENAME value TO amount")',
    ],
)
def test_destructive_upgrade_in_lock_helper(statement: str) -> None:
    tree = ast.parse(f"def upgrade():\n    def change():\n        {statement}")
    assert check_migration_design.destructive_lines(tree) == [3]


def test_safe_upgrade_and_destructive_downgrade() -> None:
    tree = ast.parse(
        '''"""DROP TABLE events"""
def upgrade():
    op.drop_index("ix_old")
    op.alter_column("events", "name", nullable=True)
    op.execute("ALTER INDEX ix_old RENAME TO ix_new")
    op.execute("ALTER TABLE t RENAME CONSTRAINT old TO new")
    op.execute("ALTER TABLE t DROP CONSTRAINT old")
    op.execute("ALTER TABLE t ALTER COLUMN value DROP DEFAULT")
    op.execute("ALTER TABLE t ALTER COLUMN value DROP NOT NULL")
def downgrade():
    op.drop_table("events")
    op.execute("ALTER TABLE t DROP COLUMN value")
'''
    )
    assert check_migration_design.destructive_lines(tree) == []


@pytest.mark.parametrize(("rule", "bad", "clean"), _CASES)
def test_new_revision(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    rule: str,
    bad: str,
    clean: str,
) -> None:
    monkeypatch.setattr(check_migration_design, "_MARKERS", {tmp_path: "marker"})
    old = clean if (rule, bad, clean) in _CATALOG_CASES else bad
    _revision(tmp_path, "base", None, old)
    _revision(tmp_path, "marker", "base", old)
    assert check_migration_design.main() == 0
    path = _revision(tmp_path, "new", "marker", bad)
    assert check_migration_design.main() == 1
    assert f"{path}:4: {rule}:" in capsys.readouterr().out
    _revision(tmp_path, "new", "marker", clean)
    assert check_migration_design.main() == 0
    _revision(tmp_path, "new", "marker", bad + f"  # migration-design: allow {rule} -")
    assert check_migration_design.main() == 1
    _revision(
        tmp_path,
        "new",
        "marker",
        bad + f"  # migration-design: allow {rule} - Intentional test",
    )
    assert check_migration_design.main() == 0


@pytest.mark.parametrize(("rule", "bad", "clean"), _CATALOG_CASES)
def test_catalog_scan_in_old_revision(
    tmp_path: Path, rule: str, bad: str, clean: str
) -> None:
    """A new tenant schema runs every revision, so the marker does not exempt
    catalog scans."""
    path = _revision(tmp_path, "base", None, bad)
    _revision(tmp_path, "marker", "base", clean)
    failures = list(check_migration_design.check_chain(tmp_path, "marker"))
    assert len(failures) == 1
    assert failures[0].startswith(f"{path}:4: {rule}:")
    _revision(tmp_path, "base", None, clean)
    assert list(check_migration_design.check_chain(tmp_path, "marker")) == []


def test_blocking_index_offers_both_build_methods(tmp_path: Path) -> None:
    _revision(tmp_path, "marker", None, "pass")
    _revision(tmp_path, "new", "marker", 'op.create_index("ix", "existing", ["name"])')
    failures = list(check_migration_design.check_chain(tmp_path, "marker"))
    assert len(failures) == 1
    message = failures[0]
    assert "Decide whether to build this index concurrently" in message
    assert "docstring" in message
    assert "CONCURRENTLY on an AUTOCOMMIT connection" in message
    assert "9d8f310ac672" in message
    assert "with_bounded_lock_wait" in message
    assert "USING INDEX" in message
    assert "NOT NULL" in message
    assert "exclusion constraint" in message
    assert (
        "# migration-design: allow blocking-index - "
        "<expected table size and its writers>" in message
    )


def test_not_valid_offers_valid_build_on_small_table(tmp_path: Path) -> None:
    _revision(tmp_path, "marker", None, "pass")
    _revision(
        tmp_path,
        "new",
        "marker",
        'op.create_foreign_key("fk", "existing", "other", ["other_id"], ["id"])',
    )
    failures = list(check_migration_design.check_chain(tmp_path, "marker"))
    assert len(failures) == 1
    message = failures[0]
    assert "postgresql_not_valid=True" in message
    assert "small table" in message
    assert "with_bounded_lock_wait" in message
    assert (
        "# migration-design: allow not-valid - "
        "<expected table size and its writers>" in message
    )


def test_tables_created_in_same_revision(tmp_path: Path) -> None:
    _revision(tmp_path, "marker", None, "pass")
    _revision(
        tmp_path,
        "new",
        "marker",
        'op.create_table("events")\n'
        'op.create_index("ix", "events", ["created_at"])\n'
        'op.create_unique_constraint("uq", "events", ["created_at"])\n'
        'op.create_primary_key("pk", "events", ["id"])\n'
        'op.create_exclude_constraint("ex", "events", ("id", "="))\n'
        'op.add_column("events", sa.Column("key", sa.String(), unique=True))\n'
        'op.add_column("events", sa.Column("name", sa.String(), nullable=False))\n'
        'op.create_check_constraint("ck", "events", "name <> \'\'")',
    )
    assert list(check_migration_design.check_chain(tmp_path, "marker")) == []


def test_second_head_and_merge(tmp_path: Path) -> None:
    _revision(tmp_path, "base", None, "pass")
    _revision(tmp_path, "marker", "base", "pass")
    fork = _revision(
        tmp_path, "fork", "base", 'op.create_index("ix", "existing", ["name"])'
    )
    failures = list(check_migration_design.check_chain(tmp_path, "marker"))
    assert any(f"{fork}:2: single-head:" in error for error in failures)
    assert any(f"{fork}:4: blocking-index:" in error for error in failures)
    (tmp_path / "merge.py").write_text(
        'revision = "merge"\ndown_revision = (\n    "marker",\n    "fork",\n)\n',
        encoding="utf-8",
    )
    assert len(list(check_migration_design.check_chain(tmp_path, "marker"))) == 1
    _revision(tmp_path, "fork", "base", "pass")
    assert list(check_migration_design.check_chain(tmp_path, "marker")) == []


def test_cycle_below_single_head(tmp_path: Path) -> None:
    _revision(tmp_path, "marker", None, "pass")
    _revision(tmp_path, "a", "b", "pass")
    _revision(tmp_path, "b", "a", "pass")
    head = _revision(tmp_path, "head", "a", "pass")
    head.write_text('revision = "head"\ndown_revision = ("a", "marker")\n')
    failures = list(check_migration_design.check_chain(tmp_path, "marker"))
    assert len(failures) == 1
    assert "revision-metadata:" in failures[0]
    assert "cycle" in failures[0]


def test_nested_helper_uses_its_own_table_creations(tmp_path: Path) -> None:
    _revision(tmp_path, "marker", None, "pass")
    _revision(
        tmp_path,
        "new",
        "marker",
        "def helper():\n"
        '    op.create_table("events")\n'
        '    op.create_index("ix", "events", ["created_at"])\n'
        '    op.add_column("events", sa.Column("name", sa.String(), nullable=False))\n'
        '    op.create_check_constraint("ck", "events", "name <> \'\'")\n'
        "helper()",
    )
    assert list(check_migration_design.check_chain(tmp_path, "marker")) == []


@pytest.mark.parametrize(
    "setup",
    [
        'op.create_table("events", if_not_exists=True)',
        'op.create_table("events")\n'
        "if replace_table:\n"
        '    op.drop_table("events")\n'
        '    op.rename_table("existing", "events")',
    ],
)
def test_table_that_may_already_exist_is_not_exempt(tmp_path: Path, setup: str) -> None:
    _revision(tmp_path, "marker", None, "pass")
    _revision(
        tmp_path,
        "new",
        "marker",
        setup + '\nop.create_index("ix", "events", ["created_at"])',
    )
    failures = list(check_migration_design.check_chain(tmp_path, "marker"))
    assert len(failures) == 1
    assert "blocking-index:" in failures[0]


def test_added_column_foreign_key_on_existing_table(tmp_path: Path) -> None:
    _revision(tmp_path, "marker", None, "pass")
    add_column = (
        'op.add_column("index_attempt", sa.Column("targeted_reindex_job_id", '
        'sa.Integer(), sa.ForeignKey("targeted_reindex_job.id", ondelete="SET NULL"), '
        "nullable=False))"
    )
    _revision(tmp_path, "new", "marker", add_column)
    failures = list(check_migration_design.check_chain(tmp_path, "marker"))
    assert sorted(error.split(": ")[1] for error in failures) == [
        "not-null",
        "not-valid",
    ]
    _revision(
        tmp_path, "new", "marker", 'op.create_table("index_attempt")\n' + add_column
    )
    assert list(check_migration_design.check_chain(tmp_path, "marker")) == []
    clean = (
        'op.add_column("index_attempt", sa.Column("targeted_reindex_job_id", sa.Integer()))\n'
        'op.create_foreign_key("fk", "index_attempt", "targeted_reindex_job", '
        '["targeted_reindex_job_id"], ["id"], postgresql_not_valid=True)'
    )
    _revision(tmp_path, "new", "marker", clean)
    assert list(check_migration_design.check_chain(tmp_path, "marker")) == []


@pytest.mark.parametrize(
    ("create_schema", "replace_schema", "blocked"),
    [
        ("", ', schema="public"', True),
        (', schema="public"', "", True),
        (', schema="public"', ', schema="public"', True),
        (', schema="public"', ', schema="other"', False),
    ],
)
def test_table_replacement_respects_schema(
    tmp_path: Path, create_schema: str, replace_schema: str, blocked: bool
) -> None:
    _revision(tmp_path, "marker", None, "pass")
    _revision(
        tmp_path,
        "new",
        "marker",
        f'op.create_table("events"{create_schema})\n'
        f'op.drop_table("events"{replace_schema})\n'
        f'op.rename_table("existing_events", "events"{replace_schema})\n'
        f'op.create_index("ix", "events", ["id"]{create_schema})',
    )
    failures = list(check_migration_design.check_chain(tmp_path, "marker"))
    assert bool(failures) is blocked
    if blocked:
        assert len(failures) == 1
        assert "blocking-index:" in failures[0]


def test_drops_only_in_helpers_reachable_from_upgrade() -> None:
    tree = ast.parse("""
def upgrade():
    with_bounded_lock_wait(bind, change, "cleanup")
def change():
    op.drop_column("items", "old")
def downgrade():
    restore()
def restore():
    op.drop_column("items", "new")
""")
    assert check_migration_design.destructive_lines(tree) == [5]


def test_upgrade_can_remove_its_temporary_table_only() -> None:
    # 4ea2c93919c1
    tree = ast.parse("""
def upgrade():
    op.execute("CREATE TEMPORARY TABLE tmp AS SELECT 1")
    op.execute("DROP TABLE IF EXISTS tmp")
    op.execute("DROP TABLE public.tmp")
    op.execute("DROP TABLE tmp")
""")
    assert check_migration_design.destructive_lines(tree) == [5, 6]


@pytest.mark.parametrize("duplicate", ["base", "cleanup"])
def test_pending_ids_must_be_unique_within_chain(
    tmp_path: Path, duplicate: str
) -> None:
    versions = tmp_path / "versions"
    pending = tmp_path / "pending"
    versions.mkdir()
    pending.mkdir()
    _revision(versions, "base", None, "pass")
    _revision(pending, "cleanup", None, "pass")
    (pending / "other.py").write_text(f"revision = {duplicate!r}\ndown_revision = None")
    failures = list(check_migration_design.check_chain(versions, "base"))
    assert len(failures) == 1
    assert "unique" in failures[0]


def test_pending_parent_must_be_unset(tmp_path: Path) -> None:
    versions = tmp_path / "versions"
    pending = tmp_path / "pending"
    versions.mkdir()
    pending.mkdir()
    _revision(versions, "base", None, "pass")
    _revision(pending, "cleanup", "base", "pass")
    assert "down_revision = None" in next(
        check_migration_design.check_chain(versions, "base")
    )


@pytest.mark.parametrize(
    "boundary",
    [
        "op.get_bind().commit()",
        "if ready: bind.commit()",
        'op.execute("COMMIT")',
        'bind.exec_driver_sql("COMMIT;")',
        "bind.rollback()",
    ],
)
def test_temporary_table_cannot_hide_a_permanent_drop_after_transaction(
    boundary: str,
) -> None:
    tree = ast.parse(f"""
def upgrade():
    op.execute("CREATE TEMP TABLE items (id int) ON COMMIT DROP")
    {boundary}
    op.execute("DROP TABLE IF EXISTS items")
""")
    assert check_migration_design.destructive_lines(tree) == [5]


def test_explicit_temp_cleanup_before_commit_is_safe() -> None:
    tree = ast.parse("""
def upgrade():
    op.execute("CREATE TEMP TABLE items (id int) ON COMMIT DROP")
    op.execute("INSERT INTO items VALUES (1)")
    op.execute("DROP TABLE IF EXISTS items")
    op.get_bind().commit()
""")
    assert check_migration_design.destructive_lines(tree) == []


def test_commit_in_create_batch_ends_temporary_table_lifetime() -> None:
    tree = ast.parse("""
def upgrade():
    op.execute("CREATE TEMP TABLE items (id int) ON COMMIT DROP; COMMIT")
    op.execute("DROP TABLE items")
""")
    assert check_migration_design.destructive_lines(tree) == [4]
