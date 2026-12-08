"""What the playground creator has done, for the getting-started checklist.
Each check reads the rows that exist now, so deleting the evidence un-ticks
its step."""

from uuid import UUID

from sqlalchemy import ColumnElement, exists, select
from sqlalchemy.orm import Session

from onyx.configs.constants import MessageType
from onyx.db.chat import not_a_scheduled_run_chat
from onyx.db.enums import AccountType
from onyx.db.models import ChatArtifact, ChatMessage, ChatSession, ScheduledTask
from onyx.db.users import get_total_filtered_users_count


def _exists(db_session: Session, *conditions: ColumnElement[bool]) -> bool:
    return bool(db_session.scalar(select(exists().where(*conditions))))


def has_asked_question(db_session: Session, user_id: UUID) -> bool:
    """A message the user sent in one of their own chats that is not deleted.
    Bot conversations and scheduled task runs do not count."""
    return _exists(
        db_session,
        ChatMessage.chat_session_id == ChatSession.id,
        ChatSession.user_id == user_id,
        ChatSession.deleted.is_(False),
        ChatSession.onyxbot_flow.is_(False),
        not_a_scheduled_run_chat(),
        ChatMessage.message_type == MessageType.USER,
    )


def has_published_file(db_session: Session, user_id: UUID) -> bool:
    """A file the model published in one of the user's chats that is not
    deleted. Files from scheduled task runs do not count."""
    return _exists(
        db_session,
        ChatArtifact.chat_session_id == ChatSession.id,
        ChatArtifact.user_id == user_id,
        ChatSession.deleted.is_(False),
        not_a_scheduled_run_chat(),
    )


def has_scheduled_task(db_session: Session, user_id: UUID) -> bool:
    return _exists(
        db_session,
        ScheduledTask.user_id == user_id,
        ScheduledTask.deleted.is_(False),
    )


def has_teammate(db_session: Session) -> bool:
    """More than one active person in the workspace."""
    return (
        get_total_filtered_users_count(
            db_session,
            is_active_filter=True,
            account_type_filter=[AccountType.STANDARD],
        )
        > 1
    )
