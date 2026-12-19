import os
from pathlib import Path

import pytest
from lint.migration_drops import changed_paths, check_drop
from pytest_alembic.runner import MigrationContext
from sqlalchemy import Engine, text


def _columns(engine: Engine) -> set[tuple[str, str, str]]:
    with engine.connect() as conn:
        return {
            (schema, table, column)
            for schema, table, column in conn.execute(
                text("""
                SELECT n.nspname, c.relname, coalesce(a.attname, '')
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                LEFT JOIN pg_attribute a ON a.attrelid = c.oid
                    AND a.attnum > 0 AND NOT a.attisdropped
                WHERE c.relkind IN ('r', 'p')
                  AND n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
            """)
            )
        }


@pytest.mark.alembic
def test_each_revision_round_trip(
    alembic_runner: MigrationContext, alembic_engine: Engine
) -> None:
    base = os.environ.get("MIGRATION_DROP_BASE")
    changed = changed_paths(base) if base else set()
    previous = "base"
    minimum = alembic_runner.config.minimum_downgrade_revision
    check_downgrade = minimum is None
    for revision in alembic_runner.history.revisions[1:-1]:
        script = alembic_runner.command_executor.script.get_revision(revision)
        assert script is not None
        path = Path(script.path).resolve()
        before = _columns(alembic_engine) if path in changed else set()
        alembic_runner.migrate_up_to(revision, current=previous, return_current=False)
        if base and before and (removed := before - _columns(alembic_engine)):
            if error := check_drop(base, path, require_live=True):
                pytest.fail(f"{error} Removed: {sorted(removed)}")
        if check_downgrade:
            try:
                alembic_runner.migrate_down_to(
                    previous, current=revision, return_current=False
                )
                alembic_runner.migrate_up_to(
                    revision, current=previous, return_current=False
                )
            except Exception as error:
                pytest.fail(
                    f"Revision {revision} cannot downgrade and upgrade: {error}"
                )
        check_downgrade = check_downgrade or revision == minimum
        previous = revision
