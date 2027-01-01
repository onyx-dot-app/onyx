"""Guards who sees a "what's new" modal: the decision is made one time, on the
user's first visit, and the modal stays out of the bell."""

import pytest
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID, NotificationType
from onyx.db.models import ChatSession, Persona, User, User__PinnedPersona
from onyx.db.notification import (
    count_notifications,
    dismiss_user_notifications,
    get_notifications,
)
from onyx.server.features.notifications.api import get_notifications_api
from onyx.server.features.notifications.models import NotificationResponse
from tests.external_dependency_unit.conftest import create_test_user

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


def _agent(db_session: Session) -> Persona:
    agent = Persona(
        name="Sales",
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


def test_a_user_of_an_agent_sees_it_until_they_dismiss_it(db_session: Session) -> None:
    user = create_test_user(db_session, "announce_used")
    _chat(user, _agent(db_session).id, db_session)
    row = _visit(user, db_session)
    assert row.additional_data == {"feature": "agents_in_customize_v1"}
    assert not row.dismissed

    dismiss_user_notifications(user, db_session, NotificationType.PRODUCT_ANNOUNCEMENT)
    assert _visit(user, db_session).dismissed


def test_a_user_with_a_pinned_agent_sees_it(db_session: Session) -> None:
    user = create_test_user(db_session, "announce_pinned")
    agent = _agent(db_session)
    db_session.add(
        User__PinnedPersona(user_id=user.id, persona_id=agent.id, display_order=0)
    )
    db_session.commit()
    assert not _visit(user, db_session).dismissed


def test_a_later_first_use_does_not_bring_it(db_session: Session) -> None:
    user = create_test_user(db_session, "announce_new")
    _chat(user, DEFAULT_PERSONA_ID, db_session)
    assert _visit(user, db_session).dismissed
    _chat(user, _agent(db_session).id, db_session)
    assert _visit(user, db_session).dismissed


def test_the_bell_neither_shows_nor_dismisses_it(db_session: Session) -> None:
    user = create_test_user(db_session, "announce_bell")
    _chat(user, _agent(db_session).id, db_session)
    assert not _visit(user, db_session).dismissed

    assert get_notifications(user, db_session) == []
    assert count_notifications(user, db_session) == (0, 0)
    dismiss_user_notifications(user, db_session)
    assert not _visit(user, db_session).dismissed
