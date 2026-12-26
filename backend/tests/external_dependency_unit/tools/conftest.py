from uuid import UUID

import pytest
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID, MessageType
from onyx.db.chat import (
    create_chat_session,
    create_new_chat_message,
    get_or_create_root_message,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import IncognitoRecordMode
from onyx.db.memory import get_memory_file, memory_version
from onyx.db.models import User
from onyx.tools.tool_implementations.memory.memory_tool import (
    MemoryToolError,
    normalize_memory_path,
)
from tests.external_dependency_unit.conftest import MakeTestUser


@pytest.fixture()
def user(make_test_user: MakeTestUser) -> User:
    return make_test_user("memory")


def memory_content(user_id: UUID, path: str, db_session: Session) -> str | None:
    """The saved text of a memory file, read past the session cache."""
    db_session.expire_all()
    memory = get_memory_file(user_id, path, db_session)
    return memory.memory_text if memory else None


def current_memory_version(user_id: UUID, path: str | None) -> str | None:
    """The version of a memory file's current text, for a test change made
    against it; None for a missing file or an invalid path."""
    try:
        normalized = normalize_memory_path(path)
    except MemoryToolError:
        return None
    with get_session_with_current_tenant() as db_session:
        memory = get_memory_file(user_id, normalized, db_session)
        return memory_version(memory.memory_text) if memory else None


def create_chat(
    db_session: Session,
    user_id: UUID,
    *messages: str | tuple[MessageType, str],
    title: str = "Chat",
    incognito: IncognitoRecordMode | None = None,
) -> UUID:
    """A chat of the given messages; a plain string is a user message."""
    session = create_chat_session(
        db_session, title, user_id, DEFAULT_PERSONA_ID, incognito_record_mode=incognito
    )
    parent = get_or_create_root_message(session.id, db_session)
    for message in messages:
        kind, text = (
            message if isinstance(message, tuple) else (MessageType.USER, message)
        )
        parent = create_new_chat_message(session.id, parent, text, 0, kind, db_session)
    return session.id
