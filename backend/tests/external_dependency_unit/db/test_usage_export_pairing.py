from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock
from uuid import UUID

from sqlalchemy.orm import Session

from ee.onyx.db.usage_export import (
    get_all_empty_chat_message_entries,
    get_empty_chat_messages_entries__paginated,
)
from ee.onyx.server.reporting.usage_export_generation import (
    generate_chat_messages_report,
)
from onyx.configs.constants import MessageType
from onyx.db.chat import (
    create_chat_session,
    create_new_chat_message,
    get_or_create_root_message,
)
from onyx.db.models import ChatMessage, ChatSession
from onyx.utils.csv_utils import csv_reader
from tests.external_dependency_unit.conftest import create_test_user


def _full_period() -> tuple[datetime, datetime]:
    return (
        datetime.fromtimestamp(0, tz=timezone.utc),
        datetime.now(tz=timezone.utc),
    )


def _make_user_message(
    db_session: Session, chat_session_id: UUID, parent: ChatMessage
) -> ChatMessage:
    return create_new_chat_message(
        chat_session_id=chat_session_id,
        parent_message=parent,
        message="user prompt",
        token_count=0,
        message_type=MessageType.USER,
        db_session=db_session,
    )


def _make_assistant_message(
    db_session: Session,
    chat_session_id: UUID,
    parent: ChatMessage,
    model_display_name: str,
) -> ChatMessage:
    msg = create_new_chat_message(
        chat_session_id=chat_session_id,
        parent_message=parent,
        message="assistant reply",
        token_count=0,
        message_type=MessageType.ASSISTANT,
        db_session=db_session,
    )
    msg.model_display_name = model_display_name
    db_session.commit()
    return msg


def test_multi_model_branch_emits_row_per_assistant_child(
    db_session: Session,
) -> None:
    """A user message answered by multiple models (multi-model branch) must
    produce one report row per assistant child so no model invocation is
    dropped — even non-preferred branches."""
    user = create_test_user(db_session, "usage-export-branch")
    chat_session = create_chat_session(
        db_session=db_session,
        description="multi-model branch",
        user_id=user.id,
        persona_id=None,
    )
    root = get_or_create_root_message(chat_session.id, db_session)

    user_msg = _make_user_message(db_session, chat_session.id, root)
    _make_assistant_message(db_session, chat_session.id, user_msg, "model-a")
    assistant_b = _make_assistant_message(
        db_session, chat_session.id, user_msg, "model-b"
    )

    # Even when one branch is marked preferred, both must still be reported.
    user_msg.preferred_response_id = assistant_b.id
    db_session.commit()

    _, skeletons = get_empty_chat_messages_entries__paginated(
        db_session, _full_period()
    )

    matching = [s for s in skeletons if s.message_id == user_msg.id]
    assert {s.llm_model for s in matching} == {"model-a", "model-b"}
    assert len(matching) == 2


def test_single_assistant_child_emits_single_row(db_session: Session) -> None:
    """The common case (one assistant reply per user message) still produces
    exactly one row with that model. Guards against the per-pair change
    inflating row counts in non-branched conversations."""
    user = create_test_user(db_session, "usage-export-single")
    chat_session = create_chat_session(
        db_session=db_session,
        description="single reply",
        user_id=user.id,
        persona_id=None,
    )
    root = get_or_create_root_message(chat_session.id, db_session)

    user_msg = _make_user_message(db_session, chat_session.id, root)
    _make_assistant_message(db_session, chat_session.id, user_msg, "only-model")

    _, skeletons = get_empty_chat_messages_entries__paginated(
        db_session, _full_period()
    )

    matching = [s for s in skeletons if s.message_id == user_msg.id]
    assert len(matching) == 1
    assert matching[0].llm_model == "only-model"


def test_orphan_user_message_emits_row_with_null_model(db_session: Session) -> None:
    """User message with no assistant reply (still streaming, errored) gets a
    single row with `llm_model=None` rather than being dropped."""
    user = create_test_user(db_session, "usage-export-orphan")
    chat_session = create_chat_session(
        db_session=db_session,
        description="orphan user message",
        user_id=user.id,
        persona_id=None,
    )
    root = get_or_create_root_message(chat_session.id, db_session)

    user_msg = _make_user_message(db_session, chat_session.id, root)

    _, skeletons = get_empty_chat_messages_entries__paginated(
        db_session, _full_period()
    )

    matching = [s for s in skeletons if s.message_id == user_msg.id]
    assert len(matching) == 1
    assert matching[0].llm_model is None


def test_report_continues_after_a_page_of_chats_without_a_question(
    db_session: Session,
) -> None:
    user = create_test_user(db_session, "usage-export-empty-page")
    start = datetime(2001, 1, 1, tzinfo=timezone.utc)
    db_session.add_all(
        ChatSession(user_id=user.id, time_created=start + timedelta(minutes=minute))
        for minute in range(1, 502)
    )
    asked = ChatSession(user_id=user.id, time_created=start + timedelta(days=1))
    db_session.add(asked)
    db_session.commit()
    try:
        root = get_or_create_root_message(asked.id, db_session)
        question = _make_user_message(db_session, asked.id, root)

        pages = get_all_empty_chat_message_entries(
            db_session, (start, start + timedelta(days=2))
        )

        assert [entry.message_id for page in pages for entry in page] == [question.id]
    finally:
        db_session.query(ChatSession).filter(ChatSession.user_id == user.id).delete()
        db_session.commit()


def test_model_name_cannot_be_a_spreadsheet_formula(db_session: Session) -> None:
    user = create_test_user(db_session, "usage-export-formula")
    chat_session = create_chat_session(
        db_session=db_session, description="chat", user_id=user.id, persona_id=None
    )
    root = get_or_create_root_message(chat_session.id, db_session)
    question = _make_user_message(db_session, chat_session.id, root)
    _make_assistant_message(db_session, chat_session.id, question, "=1+1")
    saved: list[str] = []
    file_store = MagicMock()
    file_store.save_file.side_effect = lambda content, **_: saved.extend(content)

    generate_chat_messages_report(db_session, file_store, "report", _full_period())

    rows = [row for row in csv_reader(saved) if row[0] == str(chat_session.id)]
    assert [row[7] for row in rows] == ["'=1+1"]
