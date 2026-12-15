"""chat_message.is_multi_model_response marks the answers of a multi-model turn,
not regenerated versions of one answer."""

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.configs.constants import MessageType
from onyx.db.chat import (
    create_chat_session,
    create_new_chat_message,
    get_or_create_root_message,
    reserve_chat_response_ids,
)
from onyx.db.models import ChatMessage, ChatSession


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
