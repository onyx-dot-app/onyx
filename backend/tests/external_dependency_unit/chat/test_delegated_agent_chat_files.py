"""The files of an agent that Onyx called are files of the chat, so the called
agent can pass them to an action by file ID (`chat_file_record`). They stop
counting when Onyx can no longer call the agent."""

from uuid import uuid4

from sqlalchemy import delete, update
from sqlalchemy.orm import Session

from onyx.chat.files import chat_session_stored_file_ids
from onyx.configs.constants import DEFAULT_PERSONA_ID, MessageType
from onyx.db.chat import create_chat_session
from onyx.db.enums import UserFileStatus
from onyx.db.models import (
    ChatMessage,
    ChatSession,
    Persona,
    Persona__UserFile,
    UserFile,
)
from onyx.db.persona import upsert_persona
from onyx.db.persona_access import write_persona_preferences__no_commit
from onyx.skills.naming import DELEGATED_AGENT_PREFIX
from tests.external_dependency_unit.conftest import MakeTestUser


def test_a_called_agents_files_are_files_of_the_chat(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("delegated_files")
    handbook = UserFile(
        id=uuid4(),
        user_id=user.id,
        file_id=f"handbook-{uuid4().hex}",
        name="handbook.txt",
        file_type="text/plain",
        status=UserFileStatus.COMPLETED,
        token_count=1,
    )
    db_session.add(handbook)
    db_session.commit()
    persona = upsert_persona(
        user=user,
        name=f"handbook {uuid4().hex[:8]}",
        description="Answers from the handbook.",
        starter_messages=None,
        system_prompt=None,
        task_prompt=None,
        datetime_aware=None,
        is_public=False,
        tool_ids=[],
        user_file_ids=[handbook.id],
        allow_delegation=True,
        db_session=db_session,
    )
    write_persona_preferences__no_commit(user.id, [persona.id], True, db_session)
    db_session.commit()
    try:
        chat = create_chat_session(
            db_session, "delegated files", user.id, persona_id=DEFAULT_PERSONA_ID
        )
        assert handbook.file_id not in chat_session_stored_file_ids(
            chat, db_session, attachments_only=False
        )

        response = ChatMessage(
            chat_session_id=chat.id,
            message="",
            token_count=0,
            message_type=MessageType.ASSISTANT,
        )
        db_session.add(response)
        db_session.flush()
        db_session.add(
            ChatSession(
                id=uuid4(),
                user_id=user.id,
                persona_id=persona.id,
                spawned_by_message_id=response.id,
                agent_type=f"{DELEGATED_AGENT_PREFIX}{persona.id}",
            )
        )
        db_session.commit()
        assert handbook.file_id in chat_session_stored_file_ids(
            chat, db_session, attachments_only=False
        )
        assert handbook.file_id not in chat_session_stored_file_ids(
            chat, db_session, attachments_only=True
        )

        db_session.execute(
            update(Persona)
            .where(Persona.id == persona.id)
            .values(allow_delegation=False)
        )
        db_session.commit()
        assert handbook.file_id not in chat_session_stored_file_ids(
            chat, db_session, attachments_only=False
        )
    finally:
        db_session.rollback()
        db_session.execute(
            delete(Persona__UserFile).where(Persona__UserFile.persona_id == persona.id)
        )
        db_session.commit()
