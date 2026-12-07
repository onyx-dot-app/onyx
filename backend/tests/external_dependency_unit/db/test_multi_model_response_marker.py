"""chat_message.is_multi_model_response marks the answers of a multi-model turn,
not regenerated versions of one answer."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    delete,
    select,
    text,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema

from onyx.configs.constants import MessageType
from onyx.db.chat import (
    create_chat_session,
    create_new_chat_message,
    get_or_create_root_message,
    reserve_chat_response_ids,
)
from onyx.db.models import ChatMessage, ChatSession


@pytest.mark.parametrize("column_committed", [False, True])
def test_backfill_marks_answers_reserved_together(
    isolated_engine: Engine, column_committed: bool
) -> None:
    """With `column_committed`, an earlier attempt committed the column and then
    failed in the backfill."""
    schema = f"multi_model_marker_{uuid4().hex}"
    sent = datetime(2026, 12, 1, tzinfo=UTC)
    with isolated_engine.connect() as connection:
        try:
            connection.execute(CreateSchema(schema))
            connection.execute(
                text("SELECT set_config('search_path', :schema, false)"),
                {"schema": schema},
            )
            metadata = MetaData()
            messages = Table(
                "chat_message",
                metadata,
                Column("id", Integer, primary_key=True),
                Column("parent_message_id", Integer, ForeignKey("chat_message.id")),
                Column("message_type", String(9), nullable=False),
                Column("time_sent", DateTime(timezone=True), nullable=False),
            )
            if column_committed:
                messages.append_column(
                    Column(
                        "is_multi_model_response",
                        Boolean,
                        nullable=False,
                        server_default=text("false"),
                    )
                )
            metadata.create_all(connection)

            def add(id: int, parent: int | None, type: str, at: datetime) -> None:
                connection.execute(
                    messages.insert().values(
                        id=id, parent_message_id=parent, message_type=type, time_sent=at
                    )
                )

            # A multi-model turn: one send reserved both answers.
            add(1, None, "USER", sent)
            add(2, 1, "ASSISTANT", sent)
            add(3, 1, "ASSISTANT", sent)
            # An answer and its regeneration, reserved by separate sends.
            add(4, None, "USER", sent)
            add(5, 4, "ASSISTANT", sent)
            add(6, 4, "ASSISTANT", sent + timedelta(seconds=5))
            # A single answer.
            add(7, None, "USER", sent)
            add(8, 7, "ASSISTANT", sent)

            scripts = ScriptDirectory(
                str(Path(__file__).resolve().parents[3] / "alembic")
            )
            revision = scripts.get_revision("b7d4e9a1c2f3")
            assert revision is not None
            with Operations.context(MigrationContext.configure(connection)):
                revision.module.upgrade()

            # Chat reads and writes continue during the backfill.
            exclusive_locks = connection.execute(
                text(
                    "SELECT count(*) FROM pg_locks "
                    "WHERE pid = pg_backend_pid() AND mode = 'AccessExclusiveLock' "
                    "AND relation = 'chat_message'::regclass"
                )
            ).scalar_one()
            assert exclusive_locks == 0
            marked = connection.execute(
                text(
                    "SELECT id FROM chat_message "
                    "WHERE is_multi_model_response ORDER BY id"
                )
            ).scalars()
            assert list(marked) == [2, 3]
        finally:
            connection.rollback()
            connection.execute(DropSchema(schema, cascade=True, if_exists=True))
            connection.execute(text("RESET search_path"))
            connection.commit()


def test_only_a_multi_model_reservation_marks_its_answers(
    db_session: Session,
) -> None:
    chat = create_chat_session(
        db_session=db_session,
        description="Multi-model marker",
        user_id=None,
        persona_id=None,
    )
    session_id = chat.id
    try:
        root = get_or_create_root_message(session_id, db_session)
        question = create_new_chat_message(
            chat_session_id=session_id,
            parent_message=root,
            message="Question",
            token_count=1,
            message_type=MessageType.USER,
            db_session=db_session,
        )
        compared = reserve_chat_response_ids(
            db_session, session_id, question.id, ["Model A", "Model B"]
        )
        regenerated = reserve_chat_response_ids(
            db_session, session_id, question.id, [""]
        )

        rows = db_session.execute(
            select(ChatMessage.id, ChatMessage.is_multi_model_response).where(
                ChatMessage.id.in_([*compared, *regenerated])
            )
        ).all()
        flags = {row.id: row.is_multi_model_response for row in rows}
        assert flags == {
            compared[0]: True,
            compared[1]: True,
            regenerated[0]: False,
        }
    finally:
        db_session.rollback()
        db_session.execute(delete(ChatSession).where(ChatSession.id == session_id))
        db_session.commit()
