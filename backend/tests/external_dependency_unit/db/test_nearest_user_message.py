"""nearest_user_message_id finds the user message whose work a response is,
past the hidden messages of results turns."""

from sqlalchemy import delete
from sqlalchemy.orm import Session

from onyx.configs.constants import MessageType
from onyx.db.chat import (
    create_chat_session,
    create_new_chat_message,
    get_or_create_root_message,
    nearest_user_message_id,
)
from onyx.db.models import ChatMessage, ChatSession


def test_a_results_response_belongs_to_the_question_above_it(
    db_session: Session,
) -> None:
    chat = create_chat_session(
        db_session=db_session,
        description="Nearest user message",
        user_id=None,
        persona_id=None,
    )
    session_id = chat.id
    try:
        parent: ChatMessage = get_or_create_root_message(session_id, db_session)
        conversation: list[ChatMessage] = []
        for message_type in (
            MessageType.USER,
            MessageType.ASSISTANT,
            MessageType.AGENT_RESULTS,
            MessageType.ASSISTANT,
        ):
            parent = create_new_chat_message(
                chat_session_id=session_id,
                parent_message=parent,
                message="",
                token_count=0,
                message_type=message_type,
                db_session=db_session,
            )
            conversation.append(parent)
        question, answer, _, results_answer = conversation

        assert nearest_user_message_id(db_session, results_answer.id) == question.id
        assert nearest_user_message_id(db_session, answer.id) == question.id
        assert nearest_user_message_id(db_session, question.id) == question.id
        root_id = conversation[0].parent_message_id
        assert root_id is not None
        assert nearest_user_message_id(db_session, root_id) is None
    finally:
        db_session.rollback()
        db_session.execute(delete(ChatSession).where(ChatSession.id == session_id))
        db_session.commit()
