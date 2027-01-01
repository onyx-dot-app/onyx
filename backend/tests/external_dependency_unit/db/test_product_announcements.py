"""Guards who sees a "what's new" modal: the decision is made one time, on the
user's first visit, and the modal stays out of the bell."""

import pytest
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID, MessageType, NotificationType
from onyx.db.models import ChatMessage, ChatSession, Persona, User, User__PinnedPersona
from onyx.db.notification import (
    count_notifications,
    dismiss_user_notifications,
    get_notifications,
)
from onyx.server.features.notifications.api import get_notifications_api
from onyx.server.features.notifications.models import NotificationResponse
from onyx.skills.naming import DELEGATED_AGENT_PREFIX, MENTIONED_AGENT_PREFIX
from tests.external_dependency_unit.conftest import MakeTestUser

pytestmark = pytest.mark.usefixtures("tenant_context")


def _visit(user: User, db_session: Session) -> NotificationResponse:
    [row] = get_notifications_api(
        page_num=0,
        page_size=10,
        notif_type=NotificationType.PRODUCT_ANNOUNCEMENT,
        min_severity=None,
        user=user,
        db_session=db_session,
    ).notifications
    return row


def _agent(owner: User, db_session: Session) -> Persona:
    agent = Persona(
        name="Sales",
        user_id=owner.id,
        description="",
        system_prompt="",
        task_prompt="",
        datetime_aware=True,
        starter_messages=None,
    )
    db_session.add(agent)
    db_session.flush()
    return agent


def _chat(user: User, persona_id: int, db_session: Session) -> None:
    db_session.add(ChatSession(user_id=user.id, persona_id=persona_id))
    db_session.commit()


def test_a_user_of_an_agent_sees_it_until_they_dismiss_it(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("announce_used")
    _chat(user, _agent(user, db_session).id, db_session)
    row = _visit(user, db_session)
    assert row.additional_data == {"feature": "agents_in_customize_v1"}
    assert not row.dismissed

    dismiss_user_notifications(user, db_session, NotificationType.PRODUCT_ANNOUNCEMENT)
    assert _visit(user, db_session).dismissed


def test_a_user_with_a_pinned_agent_sees_it(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("announce_pinned")
    agent = _agent(user, db_session)
    db_session.add(
        User__PinnedPersona(user_id=user.id, persona_id=agent.id, display_order=0)
    )
    db_session.commit()
    assert not _visit(user, db_session).dismissed


def test_a_later_first_use_does_not_bring_it(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("announce_new")
    _chat(user, DEFAULT_PERSONA_ID, db_session)
    assert _visit(user, db_session).dismissed
    _chat(user, _agent(user, db_session).id, db_session)
    assert _visit(user, db_session).dismissed


@pytest.mark.parametrize(
    ("prefix", "sees_it"),
    [(MENTIONED_AGENT_PREFIX, True), (DELEGATED_AGENT_PREFIX, False)],
)
def test_a_called_agent_counts_only_when_the_user_named_it(
    db_session: Session, make_test_user: MakeTestUser, prefix: str, sees_it: bool
) -> None:
    user = make_test_user("announce_called")
    chat = ChatSession(user_id=user.id, persona_id=DEFAULT_PERSONA_ID)
    db_session.add(chat)
    db_session.flush()
    answer = ChatMessage(
        chat_session_id=chat.id,
        message="",
        token_count=0,
        message_type=MessageType.ASSISTANT,
    )
    db_session.add(answer)
    db_session.flush()
    agent = _agent(user, db_session)
    db_session.add(
        ChatSession(
            user_id=user.id,
            persona_id=agent.id,
            agent_type=f"{prefix}{agent.id}",
            spawned_by_message_id=answer.id,
        )
    )
    db_session.commit()
    assert _visit(user, db_session).dismissed is not sees_it


def test_the_bell_neither_shows_nor_dismisses_it(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("announce_bell")
    _chat(user, _agent(user, db_session).id, db_session)
    assert not _visit(user, db_session).dismissed

    assert get_notifications(user, db_session) == []
    assert count_notifications(user, db_session) == (0, 0)
    dismiss_user_notifications(user, db_session)
    assert not _visit(user, db_session).dismissed
