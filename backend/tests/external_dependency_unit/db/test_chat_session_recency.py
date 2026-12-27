"""A chat's `time_updated` is its last activity, by which the sidebar orders
chats: a new user message, sent or queued, moves it, and a rename does not. A
project lists its chats in the same order."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import update
from sqlalchemy.orm import Session

from onyx.agents.models import MessageDelivery, RunStatus
from onyx.configs.constants import MessageType
from onyx.db.chat import (
    create_chat_session,
    create_new_chat_message,
    get_chat_session_by_id,
    get_or_create_root_message,
    update_chat_session,
)
from onyx.db.chat_inputs import submit_human_message__no_commit
from onyx.db.models import ChatSession, UserProject
from onyx.db.projects import create_user_project__no_commit
from tests.external_dependency_unit.conftest import MakeTestUser

# A time well before the test, so a write that moves `time_updated` shows.
_OLD = datetime(2020, 1, 1, tzinfo=UTC)


def _time_updated(
    db_session: Session, chat_session_id: UUID, user_id: UUID
) -> datetime:
    db_session.expire_all()
    return get_chat_session_by_id(
        chat_session_id=chat_session_id, user_id=user_id, db_session=db_session
    ).time_updated


def test_rename_keeps_recency_and_a_user_message_moves_it(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("chat_recency")
    chat = create_chat_session(
        db_session=db_session, description="First", user_id=user.id, persona_id=None
    )
    db_session.execute(
        update(ChatSession).where(ChatSession.id == chat.id).values(time_updated=_OLD)
    )
    db_session.commit()

    update_chat_session(
        db_session=db_session,
        user_id=user.id,
        chat_session_id=chat.id,
        description="Renamed",
    )
    assert _time_updated(db_session, chat.id, user.id) == _OLD

    root = get_or_create_root_message(chat_session_id=chat.id, db_session=db_session)
    create_new_chat_message(
        chat_session_id=chat.id,
        parent_message=root,
        message="A follow-up",
        token_count=2,
        message_type=MessageType.USER,
        db_session=db_session,
    )
    assert _time_updated(db_session, chat.id, user.id) > _OLD


def test_a_project_lists_its_chats_by_last_activity(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("project_chat_order")
    project = create_user_project__no_commit("Ordered", user.id, db_session)
    db_session.commit()
    chats = [
        create_chat_session(
            db_session=db_session,
            description=name,
            user_id=user.id,
            persona_id=None,
            project_id=project.id,
        )
        for name in ("Oldest", "Middle", "Newest")
    ]
    for day, chat in enumerate(chats, start=1):
        db_session.execute(
            update(ChatSession)
            .where(ChatSession.id == chat.id)
            .values(time_updated=datetime(2020, 1, day, tzinfo=UTC))
        )
    db_session.commit()

    root = get_or_create_root_message(
        chat_session_id=chats[0].id, db_session=db_session
    )
    create_new_chat_message(
        chat_session_id=chats[0].id,
        parent_message=root,
        message="Back to the oldest",
        token_count=4,
        message_type=MessageType.USER,
        db_session=db_session,
    )

    db_session.expire_all()
    listed = db_session.get(UserProject, project.id)
    assert listed is not None
    assert [chat.description for chat in listed.chat_sessions] == [
        "Oldest",
        "Newest",
        "Middle",
    ]


def test_a_queued_user_message_moves_recency(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("chat_recency_queued")
    chat = create_chat_session(
        db_session=db_session, description="First", user_id=user.id, persona_id=None
    )
    root = get_or_create_root_message(chat_session_id=chat.id, db_session=db_session)
    question = create_new_chat_message(
        chat_session_id=chat.id,
        parent_message=root,
        message="A question",
        token_count=2,
        message_type=MessageType.USER,
        db_session=db_session,
    )
    response = create_new_chat_message(
        chat_session_id=chat.id,
        parent_message=question,
        message="",
        token_count=0,
        message_type=MessageType.ASSISTANT,
        db_session=db_session,
    )
    response.response_status = RunStatus.RUNNING
    db_session.execute(
        update(ChatSession).where(ChatSession.id == chat.id).values(time_updated=_OLD)
    )
    db_session.commit()

    submit_human_message__no_commit(
        db_session,
        chat.id,
        message="A message while the run works",
        delivery=MessageDelivery.QUEUE,
        target_response_id=None,
        turn_preparing=False,
        mentions=[],
    )
    db_session.commit()
    assert _time_updated(db_session, chat.id, user.id) > _OLD


def test_a_consumed_queued_message_keeps_the_submission_recency(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("chat_recency_consumed")
    chat = create_chat_session(
        db_session=db_session, description="First", user_id=user.id, persona_id=None
    )
    root = get_or_create_root_message(chat_session_id=chat.id, db_session=db_session)
    db_session.execute(
        update(ChatSession).where(ChatSession.id == chat.id).values(time_updated=_OLD)
    )
    db_session.commit()

    create_new_chat_message(
        chat_session_id=chat.id,
        parent_message=root,
        message="A queued message that starts its turn",
        token_count=6,
        message_type=MessageType.USER,
        db_session=db_session,
        update_recency=False,
    )
    assert _time_updated(db_session, chat.id, user.id) == _OLD
