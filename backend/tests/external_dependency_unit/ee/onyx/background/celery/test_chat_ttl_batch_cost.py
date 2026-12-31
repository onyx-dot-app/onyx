"""A retention batch reads the orphan search docs once, not once per chat, and
its selection reads only the chats that are old enough to expire."""

import json
from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from ee.onyx.background.celery.tasks.ttl_management import tasks as ttl_tasks
from onyx.configs.constants import DocumentSource, MessageType
from onyx.db.chat import (
    create_chat_session,
    delete_chat_session,
    delete_orphaned_search_docs,
    get_chat_sessions_older_than,
)
from onyx.db.engine.sql_engine import SqlEngine
from onyx.db.models import (
    ChatMessage,
    ChatMessage__SearchDoc,
    ChatSession,
    SearchDoc,
)
from onyx.server.settings.models import Settings
from shared_configs.contextvars import get_current_tenant_id

_TASKS = "ee.onyx.background.celery.tasks.ttl_management.tasks"
_RETENTION_DAYS = 30


@contextmanager
def _statements() -> Generator[list[tuple[str, Any]], None, None]:
    sent: list[tuple[str, Any]] = []

    def record(*args: Any) -> None:
        sent.append((args[2], args[3]))

    engine = SqlEngine.get_engine()
    event.listen(engine, "before_cursor_execute", record)
    try:
        yield sent
    finally:
        event.remove(engine, "before_cursor_execute", record)


def _add_search_doc(db_session: Session, chat_id: UUID | None) -> int:
    """A search doc that a new message of the chat links, or no message."""
    doc = SearchDoc(
        document_id=f"ttl-{uuid4()}",
        chunk_ind=0,
        semantic_id="Doc",
        blurb="Text",
        boost=0,
        source_type=DocumentSource.WEB,
        hidden=False,
        doc_metadata={},
        score=1.0,
        match_highlights=[],
    )
    db_session.add(doc)
    db_session.flush()
    if chat_id is not None:
        message = ChatMessage(
            chat_session_id=chat_id,
            message="Answer",
            token_count=1,
            message_type=MessageType.ASSISTANT,
        )
        db_session.add(message)
        db_session.flush()
        db_session.add(
            ChatMessage__SearchDoc(chat_message_id=message.id, search_doc_id=doc.id)
        )
    db_session.commit()
    return doc.id


def _run_batch(chat_ids: list[UUID]) -> int:
    """Runs one retention batch and returns the number of search doc sweeps."""
    lease = MagicMock()
    lease.eval.return_value = 1
    with (
        patch(f"{_TASKS}.get_redis_client", return_value=lease),
        patch(
            f"{_TASKS}.load_settings",
            return_value=Settings(maximum_chat_retention_days=_RETENTION_DAYS),
        ),
        patch(
            f"{_TASKS}.get_chat_sessions_older_than",
            return_value=[(None, chat_id) for chat_id in chat_ids],
        ),
        patch(f"{_TASKS}._send_harness_retention_purge"),
        _statements() as sent,
    ):
        run_batch = ttl_tasks.perform_ttl_management_task.run
        run_batch(_RETENTION_DAYS, "token", tenant_id=get_current_tenant_id())  # ty: ignore[invalid-argument-type]
    return sum("DELETE FROM search_doc" in statement for statement, _ in sent)


def _left(db_session: Session, doc_ids: list[int]) -> list[int]:
    return list(
        db_session.scalars(select(SearchDoc.id).where(SearchDoc.id.in_(doc_ids)))
    )


@pytest.mark.usefixtures("tenant_context")
def test_a_batch_sweeps_search_docs_once(db_session: Session) -> None:
    expired = [create_chat_session(db_session, None, None, None).id for _ in range(3)]
    kept_chat = create_chat_session(db_session, None, None, None).id
    expired_docs = [_add_search_doc(db_session, chat_id) for chat_id in expired]
    kept_doc = _add_search_doc(db_session, kept_chat)
    try:
        assert _run_batch(expired) == 1
        assert _left(db_session, [*expired_docs, kept_doc]) == [kept_doc]
    finally:
        delete_chat_session(None, kept_chat, db_session, hard_delete=True)


@pytest.mark.usefixtures("tenant_context")
def test_an_empty_batch_deletes_what_a_stopped_batch_left(db_session: Session) -> None:
    delete_orphaned_search_docs(db_session)
    chat_id = create_chat_session(db_session, None, None, None).id
    doc_id = _add_search_doc(db_session, chat_id)
    delete_chat_session(
        None, chat_id, db_session, hard_delete=True, sweep_search_docs=False
    )
    assert _left(db_session, [doc_id]) == [doc_id]

    assert _run_batch([]) == 1

    assert _left(db_session, [doc_id]) == []


def _nodes(plan: dict[str, Any]) -> Generator[dict[str, Any], None, None]:
    yield plan
    for child in plan.get("Plans", []):
        yield from _nodes(child)


def test_selection_reads_only_chats_created_before_the_cutoff(
    db_session: Session,
) -> None:
    # No other chat in the database is this old.
    cutoff_days = 20 * 365
    old = datetime.now(timezone.utc) - timedelta(days=cutoff_days + 1)
    chats = [
        ChatSession(id=uuid4(), time_created=old),
        ChatSession(id=uuid4()),
        ChatSession(id=uuid4()),
    ]
    db_session.add_all(chats)
    db_session.commit()
    chat_ids = [chat.id for chat in chats]
    try:
        with _statements() as sent:
            expired = get_chat_sessions_older_than(cutoff_days, db_session, limit=100)
        assert expired == [(None, chat_ids[0])]

        statement, parameters = next(s for s in sent if "session_descendants" in s[0])
        explained = (
            db_session.connection()
            .exec_driver_sql(f"EXPLAIN (ANALYZE, FORMAT JSON) {statement}", parameters)
            .scalar_one()
        )
        plan = (json.loads(explained) if isinstance(explained, str) else explained)[0]
        [descendants] = [
            node
            for node in _nodes(plan["Plan"])
            if node["Node Type"] == "Recursive Union"
        ]
        assert descendants["Actual Rows"] == 1
    finally:
        db_session.rollback()
        for chat_id in chat_ids:
            delete_chat_session(None, chat_id, db_session, hard_delete=True)
