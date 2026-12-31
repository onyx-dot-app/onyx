"""A usage report must not hold the data of a whole workspace in memory."""

import weakref
from collections.abc import Generator, Iterator
from datetime import datetime, timedelta, timezone
from io import BytesIO
from unittest.mock import patch
from zipfile import ZipFile

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from ee.onyx.db.usage_export import delete_usage_report
from ee.onyx.server.reporting.usage_export_generation import create_new_usage_report
from onyx.configs.constants import MessageType
from onyx.db.chat import (
    create_chat_session,
    create_new_chat_message,
    get_or_create_root_message,
)
from onyx.db.models import ChatMessage, ChatSession, User, UserUsage
from onyx.db.user_usage import UsageExportRow, iter_usage_export
from onyx.file_store.file_store import get_default_file_store
from tests.external_dependency_unit.conftest import create_test_user, delete_test_user

USAGE_ROWS = 50


@pytest.fixture
def owner(db_session: Session) -> Generator[User, None, None]:
    user = create_test_user(db_session, "usage-report-memory")
    yield user

    db_session.rollback()
    db_session.query(ChatSession).filter(ChatSession.user_id == user.id).delete()
    db_session.query(UserUsage).filter(UserUsage.user_id == user.id).delete()
    delete_test_user(db_session, user)
    db_session.commit()


def test_report_loads_no_chat_message_and_holds_one_usage_row(
    db_session: Session, owner: User
) -> None:
    now = datetime.now(timezone.utc)
    chat_session = create_chat_session(
        db_session=db_session,
        description="chat",
        user_id=owner.id,
        persona_id=None,
    )
    create_new_chat_message(
        chat_session_id=chat_session.id,
        parent_message=get_or_create_root_message(chat_session.id, db_session),
        message="question",
        token_count=7,
        message_type=MessageType.USER,
        db_session=db_session,
    )
    db_session.add_all(
        UserUsage(
            user_id=owner.id,
            window_start=now,
            model=f"model-{index}",
            flow="chat_response",
            provider="openai",
            input_tokens=1,
            output_tokens=1,
            cost_cents=1,
        )
        for index in range(USAGE_ROWS)
    )
    db_session.commit()

    loaded_messages: list[ChatMessage] = []

    def record_load(message: ChatMessage, _context: object) -> None:
        loaded_messages.append(message)

    rows_held = 0
    most_rows_held = 0

    def release() -> None:
        nonlocal rows_held
        rows_held -= 1

    def count_rows_held(
        session: Session, start: datetime, end: datetime
    ) -> Iterator[UsageExportRow]:
        nonlocal rows_held, most_rows_held
        for row in iter_usage_export(session, start, end):
            rows_held += 1
            most_rows_held = max(most_rows_held, rows_held)
            weakref.finalize(row, release)
            yield row

    event.listen(ChatMessage, "load", record_load)
    try:
        with patch(
            "ee.onyx.server.reporting.usage_export_generation.iter_usage_export",
            count_rows_held,
        ):
            report = create_new_usage_report(
                db_session,
                user_id=None,
                period=(now - timedelta(minutes=5), now),
            )
    finally:
        event.remove(ChatMessage, "load", record_load)

    try:
        content = get_default_file_store().read_file(report.report_name, mode="b")
        with ZipFile(BytesIO(content.read())) as report_zip:
            chats = report_zip.read("chat_messages.csv").decode()
            usage = report_zip.read("usage_by_user.csv").decode()
    finally:
        delete_usage_report(db_session, report.report_name)

    assert chats.count(str(chat_session.id)) == 1
    assert usage.count(owner.email) == USAGE_ROWS
    assert loaded_messages == []
    # The loop variables of the reader and the writer can overlap by one row.
    assert most_rows_held <= 2
