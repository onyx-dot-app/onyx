"""Current chat writers work with the execution metadata schema."""

from sqlalchemy import (
    Column,
    Integer,
    MetaData,
    Table,
    delete,
    func,
    literal_column,
    select,
)
from sqlalchemy.orm import Session

from onyx.configs.constants import MessageType
from onyx.db.chat import (
    create_chat_session,
    create_new_chat_message,
    get_or_create_root_message,
    reserve_chat_response_ids,
)
from onyx.db.chat_response import save_chat_turn
from onyx.db.models import ChatMessage, ChatSession, ToolCall


def test_current_chat_writers_accept_execution_metadata_schema(
    db_session: Session,
) -> None:
    """Schema preparation must not require the SDK ORM or its writers."""
    chat = create_chat_session(
        db_session=db_session,
        description="Response schema compatibility",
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
        answer_id = reserve_chat_response_ids(
            db_session, session_id, question.id, ["test-model"]
        )[0]
        answer = db_session.get(ChatMessage, answer_id)
        assert answer is not None
        save_chat_turn(
            message_text="Answer",
            reasoning_tokens="Reasoning",
            tool_calls=[],
            citation_to_doc={},
            all_search_docs={},
            db_session=db_session,
            assistant_message=answer,
        )
        call = ToolCall(
            chat_session_id=session_id,
            parent_chat_message_id=answer.id,
            turn_number=0,
            tool_id=1,
            tool_call_id="existing-writer-call",
            tool_call_arguments={"query": "Question"},
            tool_call_response="Existing result",
            tool_call_tokens=1,
        )
        db_session.add(call)
        db_session.commit()
        answer_id, call_id = answer.id, call.id
        db_session.expire_all()
        saved = db_session.get(ChatMessage, answer_id)
        assert saved is not None
        assert (saved.message, saved.reasoning_tokens) == ("Answer", "Reasoning")
        saved_call = db_session.get(ToolCall, call_id)
        assert saved_call is not None
        assert saved_call.tool_call_response == "Existing result"
        assert db_session.execute(
            select(
                literal_column("response_status"),
                literal_column("invoking_tool_call_id"),
            )
            .select_from(ChatMessage)
            .where(ChatMessage.id == answer_id)
        ).one() == (None, None)
        assert db_session.execute(
            select(literal_column("operation_status"), literal_column("result"))
            .select_from(ToolCall)
            .where(ToolCall.id == call_id)
        ).one() == (None, None)
        response_items = Table(
            "chat_response_item", MetaData(), Column("chat_message_id", Integer)
        )
        assert (
            db_session.scalar(
                select(func.count())
                .select_from(response_items)
                .where(response_items.c.chat_message_id == answer_id)
            )
            == 0
        )
    finally:
        db_session.rollback()
        db_session.execute(delete(ChatSession).where(ChatSession.id == session_id))
        db_session.commit()
