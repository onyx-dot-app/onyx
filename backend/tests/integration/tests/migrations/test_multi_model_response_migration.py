"""Migration b7d4e9a1c2f3 marks the saved answers of a multi-model turn. One
upgrade to head runs it with the later revisions, in the deploy's transaction."""

from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, text

from onyx.configs.app_configs import (
    POSTGRES_DB,
    POSTGRES_HOST,
    POSTGRES_PASSWORD,
    POSTGRES_PORT,
    POSTGRES_USER,
)
from onyx.db.engine.sql_engine import SYNC_DB_API, build_connection_string
from tests.integration.common_utils.reset import downgrade_postgres, upgrade_postgres

PREVIOUS_REVISION = "c4a1e7d92b3f"
BACKEND_DIR = Path(__file__).resolve().parents[4]


@pytest.fixture
def engine() -> Generator[Engine, None, None]:
    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
    downgrade_postgres(
        database=POSTGRES_DB, config_name="alembic", revision=PREVIOUS_REVISION
    )
    engine = create_engine(
        build_connection_string(
            db=POSTGRES_DB,
            user=POSTGRES_USER,
            password=POSTGRES_PASSWORD,
            host=POSTGRES_HOST,
            port=POSTGRES_PORT,
            db_api=SYNC_DB_API,
        )
    )
    try:
        yield engine
    finally:
        upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
        engine.dispose()


def test_upgrade_to_head_marks_answers_reserved_together(engine: Engine) -> None:
    session_id = uuid4()
    sent = datetime(2026, 12, 1, tzinfo=UTC)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO chat_session (id, deleted, shared_status, onyxbot_flow) "
                "VALUES (:id, false, 'PRIVATE', false)"
            ),
            {"id": session_id},
        )

        def add(parent: int | None, message_type: str, at: datetime) -> int:
            return conn.execute(
                text(
                    "INSERT INTO chat_message (chat_session_id, parent_message_id, "
                    "message, message_type, token_count, time_sent) VALUES "
                    "(:session_id, :parent, '', :message_type, 0, :at) RETURNING id"
                ),
                {
                    "session_id": session_id,
                    "parent": parent,
                    "message_type": message_type,
                    "at": at,
                },
            ).scalar_one()

        # A multi-model turn: one send reserved both answers.
        compared_question = add(None, "USER", sent)
        compared = [add(compared_question, "ASSISTANT", sent) for _ in range(2)]
        # An answer and its regeneration, reserved by separate sends.
        regenerated_question = add(None, "USER", sent)
        add(regenerated_question, "ASSISTANT", sent)
        add(regenerated_question, "ASSISTANT", sent + timedelta(seconds=5))
    try:
        upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
        with engine.connect() as conn:
            marked = set(
                conn.execute(
                    text(
                        "SELECT id FROM chat_message WHERE chat_session_id = :id "
                        "AND is_multi_model_response"
                    ),
                    {"id": session_id},
                ).scalars()
            )
            version = conn.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
        assert marked == set(compared)
        assert (
            version == ScriptDirectory(str(BACKEND_DIR / "alembic")).get_current_head()
        )
    finally:
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM chat_session WHERE id = :id"), {"id": session_id}
            )
