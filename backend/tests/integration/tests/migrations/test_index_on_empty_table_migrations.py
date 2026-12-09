"""Migrations e0ea2ae62e51, f57f35403f6c, 90dceb6cd426 and 9d8f310ac672 build
their indexes CONCURRENTLY after a commit. When the indexed tables are empty, as
in a new tenant schema, they build the indexes in the migration transaction and
do not commit. A rollback then removes the indexes."""

from types import SimpleNamespace

import pytest
from alembic import command
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, Engine, text

from onyx.db.engine.shard_registry import ALEMBIC_TARGET_URL_ATTRIBUTE
from onyx.db.engine.sql_engine import ASYNC_DB_API
from tests.integration.common_utils.reset import alembic_config

CASES = [
    pytest.param(
        "c2cc933f0a40",
        "e0ea2ae62e51",
        ["ix_chat_session_user_id_onyxbot_flow_time_updated"],
        id="chat_session_user_id",
    ),
    pytest.param(
        "e0ea2ae62e51",
        "f57f35403f6c",
        ["ix_chat_message_chat_session_id"],
        id="chat_message_chat_session_id",
    ),
    pytest.param(
        "bcf79eb7d0a8",
        "90dceb6cd426",
        ["ix_file_record_staged_connector_files"],
        id="file_record_staged",
    ),
    pytest.param(
        "6b4e821c0a93",
        "9d8f310ac672",
        [
            "ix_chat_session_spawned_by_message_id",
            "ix_chat_message_invoking_tool_call_id",
        ],
        id="execution_metadata",
    ),
]


def _valid_indexes(connection: Connection, indexes: list[str]) -> list[str]:
    return [
        index
        for index in indexes
        if connection.execute(
            text(
                "SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(:index)"
            ),
            {"index": index},
        ).scalar()
    ]


@pytest.mark.alembic
@pytest.mark.parametrize(("previous", "revision", "indexes"), CASES)
def test_empty_table_index_is_built_in_the_migration_transaction(
    alembic_engine: Engine, previous: str, revision: str, indexes: list[str]
) -> None:
    cfg = alembic_config()
    cfg.attributes["configure_logger"] = False
    # env.py migrates on the async driver; the fixture engine is psycopg2.
    cfg.attributes[ALEMBIC_TARGET_URL_ATTRIBUTE] = alembic_engine.url.set(
        drivername=f"postgresql+{ASYNC_DB_API}"
    ).render_as_string(hide_password=False)
    cfg.cmd_opts = SimpleNamespace()  # ty: ignore[invalid-assignment]
    cfg.cmd_opts.x = ["schemas=public"]  # ty: ignore[invalid-assignment]
    command.upgrade(cfg, previous)

    script = ScriptDirectory.from_config(cfg).get_revision(revision)
    assert script is not None
    with alembic_engine.connect() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            script.module.upgrade()
        assert _valid_indexes(connection, indexes) == indexes
        connection.rollback()
        assert _valid_indexes(connection, indexes) == []
