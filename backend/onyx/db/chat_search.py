import re
from datetime import datetime
from typing import List, Optional, Tuple
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import (
    ColumnElement,
    Select,
    Text,
    case,
    cast,
    column,
    desc,
    func,
    or_,
    select,
)
from sqlalchemy.dialects.postgresql import TSQUERY
from sqlalchemy.orm import InstrumentedAttribute, Session, joinedload
from sqlalchemy.sql.expression import ColumnClause

from onyx.configs.constants import ANONYMOUS_USER_UUID, MessageType
from onyx.db.chat import not_a_scheduled_run_chat, visible_chat_messages_filter
from onyx.db.models import ChatMessage, ChatSession, UserPreferences


def _searchable_sessions(
    user_id: UUID | None,
    include_deleted: bool,
    include_scheduled_runs: bool = False,
) -> list[ColumnElement[bool]]:
    """The user's own chats: no bot, sub-agent or incognito chats, and no
    scheduled task runs unless `include_scheduled_runs`."""
    conditions: list[ColumnElement[bool]] = [
        ChatSession.onyxbot_flow.is_(False),
        ChatSession.spawned_by_message_id.is_(None),
        ChatSession.incognito_record_mode.is_(None),
    ]
    if not include_scheduled_runs:
        conditions.append(not_a_scheduled_run_chat())
    if user_id is not None:
        conditions.append(ChatSession.user_id == user_id)
    if not include_deleted:
        conditions.append(ChatSession.deleted.is_(False))
    return conditions


def search_chat_sessions(
    user_id: UUID | None,
    db_session: Session,
    query: Optional[str] = None,
    page: int = 1,
    page_size: int = 10,
    include_deleted: bool = False,
) -> Tuple[List[ChatSession], bool]:
    """
    Fast full-text search on ChatSession + ChatMessage using tsvectors.

    If no query is provided, returns the most recent chat sessions.
    Otherwise, searches both chat messages and session descriptions.

    Returns a tuple of (sessions, has_more) where has_more indicates if
    there are additional results beyond the requested page.
    """
    offset_val = (page - 1) * page_size

    # If no query, just return the most recent sessions
    if not query or not query.strip():
        stmt = (
            select(ChatSession)
            .where(*_searchable_sessions(user_id, include_deleted))
            .order_by(desc(ChatSession.time_created))
            .offset(offset_val)
            .limit(page_size + 1)
        )

        result = db_session.execute(stmt.options(joinedload(ChatSession.persona)))
        sessions = result.scalars().all()

        has_more = len(sessions) > page_size
        if has_more:
            sessions = sessions[:page_size]

        return list(sessions), has_more

    # Otherwise, proceed with full-text search
    query = query.strip()

    # Applied to both arms of the union, so an incognito session cannot surface
    # through a message body when its description does not match.
    base_conditions = _searchable_sessions(user_id, include_deleted)

    message_tsv: ColumnClause = column("message_tsv")
    description_tsv: ColumnClause = column("description_tsv")

    ts_query = func.plainto_tsquery("english", query)

    description_session_ids = (
        select(ChatSession.id)
        .where(*base_conditions)
        .where(description_tsv.op("@@")(ts_query))
    )

    message_session_ids = (
        select(ChatMessage.chat_session_id)
        .join(ChatSession, ChatMessage.chat_session_id == ChatSession.id)
        .where(*base_conditions)
        .where(visible_chat_messages_filter())
        .where(message_tsv.op("@@")(ts_query))
    )

    combined_ids = description_session_ids.union(message_session_ids).alias(
        "combined_ids"
    )

    final_stmt = (
        select(ChatSession)
        .join(combined_ids, ChatSession.id == combined_ids.c.id)
        .order_by(desc(ChatSession.time_created))
        .distinct()
        .offset(offset_val)
        .limit(page_size + 1)
        .options(joinedload(ChatSession.persona))
    )

    session_objs = db_session.execute(final_stmt).scalars().all()

    has_more = len(session_objs) > page_size
    if has_more:
        session_objs = session_objs[:page_size]

    return list(session_objs), has_more


_NEGATED_WORD = re.compile(r"(?:^|\s)-\S*")
# Shorter messages come back whole; longer ones as excerpts around the match.
_WHOLE_MESSAGE_CHARS = 300


class OwnChatMessage(BaseModel):
    """A user or assistant message from one of the user's own chats."""

    chat_session_id: UUID
    chat_title: str | None
    sent_at: datetime
    message_type: MessageType
    # The whole message, or excerpts around a search match.
    text: str


def _own_chat_messages(
    user_id: UUID,
    text: ColumnElement[str] | InstrumentedAttribute[str],
    include_scheduled_runs: bool = False,
) -> Select[tuple[UUID, str | None, datetime, MessageType, str]]:
    return (
        select(
            ChatMessage.chat_session_id,
            ChatSession.description.label("chat_title"),
            ChatMessage.time_sent.label("sent_at"),
            ChatMessage.message_type,
            text.label("text"),
        )
        .join(ChatSession, ChatMessage.chat_session_id == ChatSession.id)
        .where(
            *_searchable_sessions(
                user_id,
                include_deleted=False,
                include_scheduled_runs=include_scheduled_runs,
            )
        )
        .where(visible_chat_messages_filter())
        .where(ChatMessage.message_type.in_([MessageType.USER, MessageType.ASSISTANT]))
    )


def search_past_messages(
    user_id: UUID,
    query: str,
    db_session: Session,
    exclude_chat_session_id: UUID | None,
    limit: int,
) -> list[OwnChatMessage]:
    """Best-ranked excerpts of the messages in the user's other chats. Any
    query word can match; a quoted phrase must match whole."""
    # With any word matching, `-word` would match every message without the
    # word, so leave such words out.
    query = _NEGATED_WORD.sub(" ", query)
    message_tsv: ColumnClause = column("message_tsv")
    # websearch_to_tsquery joins words with AND; OR finds more, and ranking
    # puts messages that match more words first.
    ts_query = cast(
        func.replace(
            cast(func.websearch_to_tsquery("english", query), Text), " & ", " | "
        ),
        TSQUERY,
    )
    # Smaller excerpts often cut off the answer in a long message: on LoCoMo,
    # 2 fragments of 40 words scored about 8 points lower than 4 of 80.
    excerpt = case(
        (func.length(ChatMessage.message) <= _WHOLE_MESSAGE_CHARS, ChatMessage.message),
        else_=func.ts_headline(
            "english",
            ChatMessage.message,
            ts_query,
            "MaxFragments=4, MinWords=20, MaxWords=80, "
            'FragmentDelimiter=" … ", StartSel="", StopSel=""',
        ),
    )
    stmt = (
        # A scheduled task's runs are the user's chats too. Dreams leave them
        # out: a run's user message is the task's prompt, not the user.
        _own_chat_messages(user_id, excerpt, include_scheduled_runs=True)
        .where(message_tsv.op("@@")(ts_query))
        .order_by(
            desc(func.ts_rank(message_tsv, ts_query, 1)), desc(ChatMessage.time_sent)
        )
        .limit(limit)
    )
    if exclude_chat_session_id is not None:
        stmt = stmt.where(ChatSession.id != exclude_chat_session_id)
    return [
        OwnChatMessage.model_validate(row._mapping) for row in db_session.execute(stmt)
    ]


def recent_chat_messages(
    user_id: UUID,
    since: datetime,
    until: datetime,
    limit: int,
    max_chars: int,
    db_session: Session,
) -> list[OwnChatMessage]:
    """The newest `limit` messages in the user's own chats from `since` to
    `until`, each cut to `max_chars`, oldest first."""
    stmt = (
        _own_chat_messages(user_id, func.left(ChatMessage.message, max_chars))
        .where(ChatMessage.time_sent >= since)
        .where(ChatMessage.time_sent <= until)
        .order_by(desc(ChatMessage.time_sent))
        .limit(limit)
    )
    return [
        OwnChatMessage.model_validate(row._mapping)
        for row in reversed(db_session.execute(stmt).all())
    ]


def users_with_recent_chats(since: datetime, db_session: Session) -> list[UUID]:
    """Signed-in users who sent a message in one of their own chats since
    `since` and let the memory tool write memory."""
    stmt = (
        select(ChatSession.user_id)
        .join(ChatMessage, ChatMessage.chat_session_id == ChatSession.id)
        .outerjoin(UserPreferences, UserPreferences.user_id == ChatSession.user_id)
        .where(*_searchable_sessions(None, include_deleted=False))
        .where(ChatSession.user_id.is_not(None))
        .where(ChatSession.user_id != UUID(ANONYMOUS_USER_UUID))
        .where(ChatMessage.message_type == MessageType.USER)
        .where(ChatMessage.time_sent >= since)
        # A user with no preferences row has the default: the tool is on.
        .where(
            or_(
                UserPreferences.user_id.is_(None),
                UserPreferences.enable_memory_tool.is_(True),
            )
        )
        .distinct()
    )
    return [user_id for user_id in db_session.scalars(stmt) if user_id is not None]
