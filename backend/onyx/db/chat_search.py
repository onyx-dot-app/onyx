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
from onyx.db.chat import (
    branch_message_ids,
    not_a_scheduled_run_chat,
    visible_chat_messages_filter,
)
from onyx.db.models import ChatMessage, ChatSession, UserPreferences


def _searchable_sessions(
    user_id: UUID | None,
    include_deleted: bool,
    include_scheduled_runs: bool = False,
    include_incognito: bool = False,
) -> list[ColumnElement[bool]]:
    """The user's own chats: no bot or sub-agent chats, no incognito chats
    unless `include_incognito`, and no scheduled task runs unless
    `include_scheduled_runs`."""
    conditions: list[ColumnElement[bool]] = [
        ChatSession.onyxbot_flow.is_(False),
        ChatSession.spawned_by_message_id.is_(None),
    ]
    if not include_incognito:
        conditions.append(ChatSession.incognito_record_mode.is_(None))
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
# An emphasis, strikethrough or code marker.
_MARKER = re.compile(r"\*{1,3}|_{1,3}|~~|`+")
_FRAGMENT_DELIMITER = " … "


def _without_cut_markers(fragment: str) -> str:
    """The fragment without a marker whose pair the excerpt's cut left out,
    such as the closing `**` of "Sparrow** by Mary Doria Russell". Such a
    marker is the fragment's first marker of its kind, closing a span (text
    before it, a space or punctuation after it), or its last, opening one. A
    model that reads half of a pair repeats it. Other text stays verbatim:
    `2**10`, `__init__`, `a * b`, code and links."""
    matches = list(_MARKER.finditer(fragment))
    cut: list[re.Match[str]] = []
    for marker in {match.group() for match in matches}:
        same = [match for match in matches if match.group() == marker]
        if len(same) % 2 == 0:
            continue
        first, last = same[0], same[-1]
        before = fragment[first.start() - 1 : first.start()]
        after = fragment[first.end() : first.end() + 1]
        if before.strip() and not after.isalnum():
            cut.append(first)
            continue
        before = fragment[last.start() - 1 : last.start()]
        after = fragment[last.end() : last.end() + 1]
        if not before.isalnum() and after.strip():
            cut.append(last)
    for match in sorted(cut, key=lambda match: -match.start()):
        fragment = fragment[: match.start()] + fragment[match.end() :]
    return fragment


# Shorter messages come back whole; longer ones as excerpts around the match.
_WHOLE_MESSAGE_CHARS = 300


class OwnChatMessage(BaseModel):
    """A user or assistant message from one of the user's own chats."""

    message_id: int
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
    include_incognito: bool = False,
) -> Select[tuple[int, UUID, str | None, datetime, MessageType, str]]:
    return (
        select(
            ChatMessage.id.label("message_id"),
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
                include_incognito=include_incognito,
            )
        )
        .where(visible_chat_messages_filter())
        .where(ChatMessage.message_type.in_([MessageType.USER, MessageType.ASSISTANT]))
    )


def search_past_messages(
    user_id: UUID,
    query: str,
    db_session: Session,
    current_chat_session_id: UUID | None,
    limit: int,
    within_chat_session_id: UUID | None = None,
) -> list[OwnChatMessage]:
    """Best-ranked excerpts of the messages in the user's other chats, or in
    only `within_chat_session_id`. The current chat is searched only when
    `within_chat_session_id` names it, and then in any incognito mode. Any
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
            f'FragmentDelimiter="{_FRAGMENT_DELIMITER}", StartSel="", StopSel=""',
        ),
    )
    stmt = (
        # A scheduled task's runs are the user's chats too. Dreams leave them
        # out: a run's user message is the task's prompt, not the user.
        _own_chat_messages(
            user_id,
            excerpt,
            include_scheduled_runs=True,
            include_incognito=within_chat_session_id is not None
            and within_chat_session_id == current_chat_session_id,
        )
        .add_columns(
            (func.length(ChatMessage.message) > _WHOLE_MESSAGE_CHARS).label("cut")
        )
        .where(message_tsv.op("@@")(ts_query))
        .order_by(
            desc(func.ts_rank(message_tsv, ts_query, 1)), desc(ChatMessage.time_sent)
        )
        .limit(limit)
    )
    if within_chat_session_id is not None:
        stmt = stmt.where(ChatSession.id == within_chat_session_id)
    elif current_chat_session_id is not None:
        stmt = stmt.where(ChatSession.id != current_chat_session_id)
    return [
        OwnChatMessage.model_validate(
            {
                **row._mapping,
                "text": _FRAGMENT_DELIMITER.join(
                    _without_cut_markers(fragment)
                    for fragment in row.text.split(_FRAGMENT_DELIMITER)
                )
                if row.cut
                else row.text,
            }
        )
        for row in db_session.execute(stmt)
    ]


class ChatTurns(BaseModel):
    """Consecutive turns of one of the user's own chats. A turn is a question
    and the answers after it."""

    chat_session_id: UUID
    chat_title: str | None
    messages: list[OwnChatMessage]
    # The first message of the turns before and after these.
    previous_message_id: int | None
    next_message_id: int | None


def read_chat_turns(
    user_id: UUID,
    chat_session_id: UUID,
    at_message_id: int | None,
    max_turns: int,
    db_session: Session,
    *,
    max_message_chars: int,
    max_chars: int,
    current_response_id: int | None = None,
) -> ChatTurns | None:
    """Up to `max_turns` turns of one branch of one of the user's own chats,
    from the turn of `at_message_id` (with the question of an answer), else
    from the first turn. The branch goes through `at_message_id`, else through
    `current_response_id`, else follows the latest answers. With
    `current_response_id`, the chat is the current turn's, so it is read in
    any incognito mode, and the response that the turn writes is left out. Each message is cut
    to `max_message_chars`, and the turns end after the one that passes
    `max_chars`. None when the chat is not the user's or `at_message_id` is not
    a question or answer of it."""
    chat = db_session.execute(
        select(ChatSession.description)
        .where(ChatSession.id == chat_session_id)
        .where(
            *_searchable_sessions(
                user_id,
                include_deleted=False,
                include_scheduled_runs=True,
                include_incognito=current_response_id is not None,
            )
        )
    ).one_or_none()
    if chat is None:
        return None
    rows = db_session.execute(
        select(
            ChatMessage.id,
            ChatMessage.parent_message_id,
            ChatMessage.latest_child_message_id,
            ChatMessage.message_type,
        )
        .where(ChatMessage.chat_session_id == chat_session_id)
        .where(visible_chat_messages_filter())
    ).all()
    parent_by_id = {row.id: row.parent_message_id for row in rows}
    type_by_id = {row.id: row.message_type for row in rows}
    branch = branch_message_ids(
        parent_by_id,
        {row.id: row.latest_child_message_id for row in rows},
        at_message_id
        if at_message_id is not None
        else current_response_id
        if current_response_id in parent_by_id
        else None,
    )
    turns: list[list[int]] = []
    for message_id in branch:
        if message_id == current_response_id:
            continue
        message_type = type_by_id[message_id]
        if message_type is MessageType.USER or (
            message_type is MessageType.ASSISTANT and not turns
        ):
            turns.append([message_id])
        elif message_type is MessageType.ASSISTANT:
            turns[-1].append(message_id)
    start = (
        0
        if at_message_id is None
        else next(
            (index for index, turn in enumerate(turns) if at_message_id in turn),
            None,
        )
    )
    if start is None:
        return None
    window = turns[start : start + max_turns]
    texts = {
        row.id: row
        for row in db_session.execute(
            select(
                ChatMessage.id,
                ChatMessage.time_sent,
                func.left(ChatMessage.message, max_message_chars).label("text"),
                func.length(ChatMessage.message).label("length"),
            ).where(ChatMessage.id.in_([i for turn in window for i in turn]))
        )
    }
    messages: list[OwnChatMessage] = []
    chars = 0
    read_turns = 0
    for turn in window:
        if chars > max_chars:
            break
        read_turns += 1
        for message_id in turn:
            row = texts[message_id]
            if not row.text:
                continue
            cut = row.length - len(row.text)
            text = row.text + (f" … [{cut} more characters]" if cut > 0 else "")
            chars += len(text)
            messages.append(
                OwnChatMessage(
                    message_id=message_id,
                    chat_session_id=chat_session_id,
                    chat_title=chat.description,
                    sent_at=row.time_sent,
                    message_type=type_by_id[message_id],
                    text=text,
                )
            )
    after = start + read_turns
    return ChatTurns(
        chat_session_id=chat_session_id,
        chat_title=chat.description,
        messages=messages,
        previous_message_id=turns[max(start - max_turns, 0)][0] if start else None,
        next_message_id=turns[after][0] if after < len(turns) else None,
    )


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
