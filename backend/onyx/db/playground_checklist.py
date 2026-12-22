"""What the playground creator has done, for the getting-started checklist.
Each check reads the rows that exist now, so deleting the evidence un-ticks
its step."""

from uuid import UUID

from sqlalchemy import ColumnElement, exists, func, select
from sqlalchemy.orm import Session

from onyx.configs.constants import MessageType
from onyx.db.chat import not_a_scheduled_run_chat
from onyx.db.enums import AccountType
from onyx.db.models import (
    ChatArtifact,
    ChatMessage,
    ChatMessage__SearchDoc,
    ChatSession,
    ScheduledTask,
    SearchDoc,
)
from onyx.db.users import get_total_filtered_users_count
from onyx.tools.tool_implementations.web_search.models import WEB_SEARCH_PREFIX


def _exists(db_session: Session, *conditions: ColumnElement[bool]) -> bool:
    return bool(db_session.scalar(select(exists().where(*conditions))))


def _in_own_chat(user_id: UUID) -> tuple[ColumnElement[bool], ...]:
    """A message in one of the user's chats that is not deleted, not a bot
    conversation and not a scheduled task run."""
    return (
        ChatMessage.chat_session_id == ChatSession.id,
        ChatSession.user_id == user_id,
        ChatSession.deleted.is_(False),
        ChatSession.onyxbot_flow.is_(False),
        not_a_scheduled_run_chat(),
    )


def has_asked_question(db_session: Session, user_id: UUID) -> bool:
    """A message the user sent in one of their own chats."""
    return _exists(
        db_session,
        *_in_own_chat(user_id),
        ChatMessage.message_type == MessageType.USER,
    )


def has_cited_own_document(db_session: Session, user_id: UUID) -> bool:
    """An answer in one of the user's own chats that cites a document from
    the workspace's sources, not from the web."""
    return _exists(
        db_session,
        *_in_own_chat(user_id),
        ChatMessage.message_type == MessageType.ASSISTANT,
        ChatMessage__SearchDoc.chat_message_id == ChatMessage.id,
        ChatMessage__SearchDoc.search_doc_id == SearchDoc.id,
        SearchDoc.is_internet.is_not(True),
        # A page opened from the web by its URL is not marked as internet.
        ~SearchDoc.document_id.startswith(WEB_SEARCH_PREFIX, autoescape=True),
        # The citations map each citation number to a document id. A message
        # with none stores JSON null, where the path finds nothing.
        func.jsonb_path_exists(
            ChatMessage.citations,
            "$.* ? (@ == $id)",
            func.jsonb_build_object("id", SearchDoc.id),
        ),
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
