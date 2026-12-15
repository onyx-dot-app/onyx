"""chat_message.trace_id keeps the trace of the user message whose work a
response is, so a turn on another pod continues that trace."""

from sqlalchemy import delete
from sqlalchemy.orm import Session

from onyx.configs.constants import MessageType
from onyx.db.chat import (
    create_chat_session,
    create_new_chat_message,
    get_or_create_root_message,
    reserve_chat_response_ids,
    response_trace_id,
)
from onyx.db.models import ChatSession


def test_each_answer_of_a_multi_model_turn_keeps_the_message_trace(
    db_session: Session,
) -> None:
    """A resume of any answer, not only the first, continues the trace."""
    chat = create_chat_session(
        db_session=db_session,
        description="Response trace IDs",
        user_id=None,
        persona_id=None,
    )
    session_id = chat.id
    try:
        question = create_new_chat_message(
            chat_session_id=session_id,
            parent_message=get_or_create_root_message(session_id, db_session),
            message="Question",
            token_count=1,
            message_type=MessageType.USER,
            db_session=db_session,
        )
        answers = reserve_chat_response_ids(
            db_session,
            session_id,
            question.id,
            ["Model A", "Model B"],
            trace_id="trace_message",
        )
        assert [response_trace_id(db_session, answer) for answer in answers] == [
            "trace_message",
            "trace_message",
        ]
    finally:
        db_session.rollback()
        db_session.execute(delete(ChatSession).where(ChatSession.id == session_id))
        db_session.commit()
