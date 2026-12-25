"""SQLAlchemy keeps each distinct statement that it compiles, with an object for
each of its parameters. A statement whose text grows with its data adds one entry
for each data size, so these reads must give the same cache keys for every size."""

from collections.abc import Callable, Generator
from contextlib import nullcontext
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ClauseElement

from ee.onyx.db.hierarchy import build_hierarchy_access_filter
from onyx.agents.models import RunStatus
from onyx.chat.models import ChatBranch
from onyx.configs.constants import MessageType
from onyx.db import chat_subagents
from onyx.db.document_access import apply_document_access_filter
from onyx.db.models import ChatMessage, ChatSession, Document, HierarchyNode
from onyx.db.postgres_tool import count_documents_for_tool


@pytest.fixture
def conversation(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> Generator[ChatSession, None, None]:
    monkeypatch.setattr(
        chat_subagents,
        "get_session_with_current_tenant",
        lambda: nullcontext(db_session),
    )
    session = ChatSession(id=uuid4(), description="statement cache test")
    db_session.add(session)
    db_session.flush()
    try:
        yield session
    finally:
        db_session.rollback()


def _cache_keys(db_session: Session, read: Callable[[], object]) -> list[Any]:
    keys: list[Any] = []

    def record(_conn: Any, statement: ClauseElement, *_args: Any) -> None:
        cache_key = statement._generate_cache_key()
        assert cache_key is not None
        keys.append(cache_key.key)

    connection = db_session.connection()
    event.listen(connection, "before_execute", record)
    try:
        read()
    finally:
        event.remove(connection, "before_execute", record)
    return keys


def _assert_same_keys_for_each_size(
    db_session: Session, read: Callable[[int], object]
) -> None:
    # The first read also loads rows that the session then holds.
    read(1)
    small = _cache_keys(db_session, lambda: read(2))
    large = _cache_keys(db_session, lambda: read(5))
    assert small
    assert small == large


def test_branch_reads_do_not_compile_per_branch_length(
    db_session: Session, conversation: ChatSession
) -> None:
    def branch(size: int) -> ChatBranch:
        return ChatBranch(
            chat_session_id=conversation.id, message_ids=list(range(size, 0, -1))
        )

    _assert_same_keys_for_each_size(
        db_session,
        lambda size: chat_subagents.load_session_agent_metadata(0, branch=branch(size)),
    )
    _assert_same_keys_for_each_size(
        db_session,
        lambda size: chat_subagents._selected_response_links(
            db_session, branch(size), [conversation.id]
        ),
    )


def test_access_filters_do_not_compile_per_group_count(db_session: Session) -> None:
    def groups(size: int) -> list[str]:
        return [f"group-{index}" for index in range(size)]

    _assert_same_keys_for_each_size(
        db_session,
        lambda size: db_session.scalars(
            apply_document_access_filter(
                db_session,
                select(Document.id).limit(1),
                "member@example.com",
                groups(size),
                prior_emails=groups(size),
            )
        ).all(),
    )
    _assert_same_keys_for_each_size(
        db_session,
        lambda size: db_session.scalars(
            select(HierarchyNode.id)
            .where(
                build_hierarchy_access_filter(
                    db_session, "member@example.com", groups(size)
                )
            )
            .limit(1)
        ).all(),
    )
    _assert_same_keys_for_each_size(
        db_session,
        lambda size: count_documents_for_tool(
            db_session,
            "member@example.com",
            groups(size),
            owned_by=groups(size),
        ),
    )


def test_latest_response_follows_branch_order(
    db_session: Session, conversation: ChatSession
) -> None:
    question = ChatMessage(
        chat_session_id=conversation.id,
        message="Question",
        token_count=1,
        message_type=MessageType.USER,
    )
    db_session.add(question)
    db_session.flush()
    responses = [
        ChatMessage(
            chat_session_id=conversation.id,
            parent_message_id=question.id,
            message="",
            token_count=0,
            message_type=MessageType.ASSISTANT,
            response_status=RunStatus.COMPLETE,
        )
        for _ in range(3)
    ]
    for response in responses:
        db_session.add(response)
        db_session.flush()
    oldest, middle, newest = (response.id for response in responses)

    def latest_run_ids(message_ids: list[int]) -> list[str | None]:
        branch = ChatBranch(chat_session_id=conversation.id, message_ids=message_ids)
        agents = chat_subagents.load_session_agent_metadata(0, branch=branch)
        return [agent.latest_run_id for agent in agents]

    unknown = newest + 1_000_000
    assert latest_run_ids([unknown, middle, newest, oldest]) == [str(middle)]
    assert latest_run_ids([]) == [None]

    links = chat_subagents._selected_response_links(
        db_session,
        ChatBranch(
            chat_session_id=conversation.id,
            message_ids=[unknown, middle, newest, oldest],
        ),
        [conversation.id],
    )
    assert [link.id for link in links[conversation.id]] == [middle, newest, oldest]
