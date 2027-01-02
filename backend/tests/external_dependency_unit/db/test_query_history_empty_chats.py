"""The query history export works when a period has chats without a message."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import Session

from ee.onyx.server.query_history.api import fetch_and_process_chat_session_history
from onyx.configs.constants import MessageType
from onyx.db.chat import (
    create_chat_session,
    create_new_chat_message,
    get_or_create_root_message,
)
from onyx.db.models import ChatMessage, ChatSession, User
from tests.external_dependency_unit.conftest import create_test_user, delete_test_user


@pytest.fixture
def owner(db_session: Session) -> Generator[User, None, None]:
    user = create_test_user(db_session, "history-empty-chats")
    yield user

    db_session.rollback()
    db_session.query(ChatSession).filter(ChatSession.user_id == user.id).delete()
    delete_test_user(db_session, user)
    db_session.commit()


def _make_chat(db_session: Session, owner: User) -> ChatSession:
    return create_chat_session(
        db_session=db_session, description="chat", user_id=owner.id, persona_id=None
    )


def test_export_reads_a_period_with_chats_without_a_message(
    db_session: Session, owner: User
) -> None:
    start = datetime.now(timezone.utc) - timedelta(seconds=5)
    empty_ids = [_make_chat(db_session, owner).id for _ in range(30)]
    asked = _make_chat(db_session, owner)
    create_new_chat_message(
        chat_session_id=asked.id,
        parent_message=get_or_create_root_message(asked.id, db_session),
        message="question",
        token_count=1,
        message_type=MessageType.USER,
        db_session=db_session,
    )
    empty_ids += [_make_chat(db_session, owner).id for _ in range(30)]
    asked_id = asked.id
    db_session.commit()

    snapshots = list(
        fetch_and_process_chat_session_history(
            db_session, start=start, end=datetime.now(timezone.utc)
        )
    )

    exported = {snapshot.id: snapshot for snapshot in snapshots}
    assert [message.message for message in exported[asked_id].messages] == ["question"]
    # An export only reads.
    assert (
        db_session.query(ChatMessage)
        .filter(ChatMessage.chat_session_id.in_(empty_ids))
        .count()
        == 0
    )
