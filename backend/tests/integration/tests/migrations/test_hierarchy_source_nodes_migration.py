"""Migration 81c22b1e2e78 seeds one SOURCE hierarchy node for each source it
lists, whatever members DocumentSource has in the code that runs it."""

from pathlib import Path

import pytest
from alembic.script import ScriptDirectory
from pytest_alembic.runner import MigrationContext
from sqlalchemy import Engine, text

REVISION = "81c22b1e2e78"


@pytest.mark.alembic
def test_seeded_source_nodes_are_the_revision_list(
    alembic_runner: MigrationContext, alembic_engine: Engine
) -> None:
    alembic_runner.migrate_up_to(REVISION, return_current=False)
    with alembic_engine.connect() as conn:
        seeded = set(
            conn.execute(
                text(
                    "SELECT source, raw_node_id, display_name FROM hierarchy_node "
                    "WHERE node_type = 'SOURCE' AND parent_id IS NULL AND is_public"
                )
            )
            .tuples()
            .all()
        )

    # Sources added to DocumentSource after the revision get no seeded node.
    assert len(seeded) == 54
    scripts = ScriptDirectory(str(Path(__file__).resolve().parents[4] / "alembic"))
    revision = scripts.get_revision(REVISION)
    assert revision is not None
    assert seeded == set(revision.module.SOURCE_NODES)
