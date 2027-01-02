"""A user's chat list holds their own chats, without the failed ones: chats
older than five minutes with only a system message."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import update
from sqlalchemy.orm import Session

from onyx.configs.constants import MessageType
from onyx.db.chat import (
    create_chat_session,
    create_new_chat_message,
    get_chat_sessions_by_user,
    get_or_create_root_message,
)
from onyx.db.models import ChatSession, User
from tests.external_dependency_unit.conftest import MakeTestUser

_OLD = timedelta(hours=1)
_RECENT = timedelta(minutes=2)
_MakeChat = Callable[..., UUID]


@pytest.fixture
def make_chat(db_session: Session) -> _MakeChat:
    def make(user: User, age: timedelta, *, answered: bool) -> UUID:
        chat = create_chat_session(db_session, "Chat", user.id, persona_id=None)
        root = get_or_create_root_message(chat.id, db_session)
        if answered:
            create_new_chat_message(
                chat.id, root, "Hello", 1, MessageType.USER, db_session
            )
        created = datetime.now(UTC) - age
        db_session.execute(
            update(ChatSession)
            .where(ChatSession.id == chat.id)
            .values(time_created=created, time_updated=created)
        )
        db_session.commit()
        return chat.id

    return make


def _listed(db_session: Session, user: User, **options: bool | int) -> list[UUID]:
    options = {"deleted": False, **options}
    return [
        chat.id
        for chat in get_chat_sessions_by_user(
            user_id=user.id,
            db_session=db_session,
            **options,  # ty: ignore[invalid-argument-type]
        )
    ]


@pytest.mark.parametrize("include_failed_chats", [False, True])
def test_a_user_lists_only_their_own_chats(
    db_session: Session,
    make_test_user: MakeTestUser,
    make_chat: _MakeChat,
    include_failed_chats: bool,
) -> None:
    owner, other, newcomer = (make_test_user(f"chat-list-{i}") for i in range(3))
    owned = make_chat(owner, _OLD, answered=True)
    others = make_chat(other, _OLD, answered=True)

    def listed(user: User) -> list[UUID]:
        return _listed(db_session, user, include_failed_chats=include_failed_chats)

    assert listed(owner) == [owned]
    assert listed(other) == [others]
    assert listed(newcomer) == []


def test_failed_chats_are_left_out(
    db_session: Session, make_test_user: MakeTestUser, make_chat: _MakeChat
) -> None:
    user = make_test_user("chat-list")
    starting = make_chat(user, _RECENT, answered=False)
    failed = make_chat(user, _OLD, answered=False)
    answered = make_chat(user, 2 * _OLD, answered=True)

    assert _listed(db_session, user) == [starting, answered]
    assert _listed(db_session, user, limit=0) == [starting, answered]
    assert _listed(db_session, user, include_failed_chats=True) == [
        starting,
        failed,
        answered,
    ]


def test_the_limit_counts_only_the_chats_that_remain(
    db_session: Session, make_test_user: MakeTestUser, make_chat: _MakeChat
) -> None:
    user = make_test_user("chat-list")
    for hours in range(1, 4):
        make_chat(user, timedelta(hours=hours), answered=False)
    answered = [
        make_chat(user, timedelta(hours=hours), answered=True) for hours in range(4, 7)
    ]

    assert _listed(db_session, user, limit=2) == answered[:2]
