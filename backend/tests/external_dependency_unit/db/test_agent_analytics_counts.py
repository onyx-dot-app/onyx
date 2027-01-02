"""An agent's analytics count the answers that the agent wrote, also the ones
that it wrote in a chat of another agent after an `@` pick, and never the
answers of another agent in its own chat."""

import datetime
from uuid import UUID

import pytest
from sqlalchemy.orm import Session

from ee.onyx.db.analytics import (
    fetch_assistant_message_analytics,
    fetch_assistant_unique_users,
    fetch_assistant_unique_users_total,
    fetch_persona_message_analytics,
    fetch_persona_unique_users,
)
from onyx.configs.constants import MessageType
from onyx.db.chat import create_chat_session
from onyx.db.models import ChatMessage, ChatSession, Persona, User
from tests.external_dependency_unit.conftest import create_test_user
from tests.external_dependency_unit.db.agent_sharing_helpers import create_test_persona

pytestmark = pytest.mark.usefixtures("enable_ee")


def _answer(db_session: Session, chat_session_id: UUID) -> None:
    db_session.add(
        ChatMessage(
            chat_session_id=chat_session_id,
            message="answer",
            token_count=0,
            message_type=MessageType.ASSISTANT,
        )
    )
    db_session.flush()


def _counts(db_session: Session, persona: Persona) -> tuple[int, int, int]:
    """Messages (both queries agree), daily users, total users."""
    now = datetime.datetime.now(tz=datetime.timezone.utc)
    start = now - datetime.timedelta(days=1)
    end = now + datetime.timedelta(minutes=1)
    messages = {
        sum(count for count, _ in fetch(db_session, persona.id, start, end))
        for fetch in (
            fetch_assistant_message_analytics,
            fetch_persona_message_analytics,
        )
    }
    users = {
        sum(count for count, _ in fetch(db_session, persona.id, start, end))
        for fetch in (fetch_assistant_unique_users, fetch_persona_unique_users)
    }
    assert len(messages) == 1 and len(users) == 1
    total = fetch_assistant_unique_users_total(db_session, persona.id, start, end)
    return messages.pop(), users.pop(), total


def _asker(db_session: Session, name: str) -> User:
    return create_test_user(db_session, f"analytics_counts_{name}")


def test_a_start_with_no_offset_reads_as_utc(db_session: Session) -> None:
    """The analytics routes take `start` with no offset; it reads as UTC."""
    owner = create_test_user(db_session, "analytics_counts_owner")
    asker = _asker(db_session, "naive_asker")
    agent = create_test_persona(db_session, owner)
    chat = create_chat_session(db_session, "chat", asker.id, agent.id)
    _answer(db_session, chat.id)
    db_session.commit()

    now = datetime.datetime.now(tz=datetime.timezone.utc).replace(tzinfo=None)
    naive_start = now - datetime.timedelta(days=1)
    naive_end = now + datetime.timedelta(minutes=1)
    assert fetch_assistant_message_analytics(
        db_session, agent.id, naive_start, naive_end
    ) == [(1, now.date())]


def _child(
    db_session: Session,
    parent: UUID,
    persona_id: int,
    agent_type: str | None,
) -> UUID:
    """A subagent chat that the parent chat's first answer started."""
    spawner = db_session.query(ChatMessage).filter_by(chat_session_id=parent).first()
    assert spawner is not None
    parent_session = db_session.get(ChatSession, parent)
    assert parent_session is not None
    child = ChatSession(
        spawned_by_message_id=spawner.id,
        user_id=parent_session.user_id,
        persona_id=persona_id,
        agent_type=agent_type,
    )
    db_session.add(child)
    db_session.flush()
    return child.id


@pytest.mark.parametrize("prefix", ["agent:", "mention:"])
def test_a_delegated_run_counts_for_its_agent_and_a_subagent_chat_does_not(
    db_session: Session, prefix: str
) -> None:
    """A called (`agent:`) or named (`mention:`) agent's run counts for it."""
    owner = create_test_user(db_session, "analytics_counts_owner")
    asker = _asker(db_session, "delegating_asker")
    chat_agent = create_test_persona(db_session, owner)
    delegated_agent = create_test_persona(db_session, owner)
    chat = create_chat_session(db_session, "chat", asker.id, chat_agent.id)
    _answer(db_session, chat.id)
    delegated = _child(
        db_session, chat.id, delegated_agent.id, f"{prefix}{delegated_agent.id}"
    )
    _answer(db_session, delegated)
    # A plain subagent of the chat's agent works for the chat's answer; it
    # does not answer on its own.
    helper = _child(db_session, chat.id, chat_agent.id, None)
    _answer(db_session, helper)
    db_session.commit()

    assert _counts(db_session, chat_agent) == (1, 1, 1)
    assert _counts(db_session, delegated_agent) == (1, 1, 1)
