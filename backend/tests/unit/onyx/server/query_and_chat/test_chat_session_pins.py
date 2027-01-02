"""A pin of a chat: only its owner pins a chat that is not deleted, the first
page of the history list carries every pinned chat, and a deleted chat loses
its pin."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.elements import ClauseElement

from onyx.db.chat import (
    delete_all_chat_sessions_for_user,
    delete_chat_session,
    get_pinned_chat_sessions,
    set_chat_session_pinned,
)
from onyx.db.enums import ChatSessionSharedStatus
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.query_and_chat.chat_backend import (
    get_user_chat_sessions,
    pin_chat_session,
    unpin_chat_session,
)

_BACKEND = "onyx.server.query_and_chat.chat_backend"
_DB = "onyx.db.chat"
_CHAT_ID = uuid4()
_USER = MagicMock(id=uuid4())
_PINNED_AT = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)


def _sql(statement: ClauseElement) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))


def _chat(pinned_at: datetime | None) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        description="Plans",
        persona_id=0,
        time_created=_PINNED_AT,
        time_updated=_PINNED_AT,
        shared_status=ChatSessionSharedStatus.PRIVATE,
        current_alternate_model=None,
        temperature_override=None,
        reasoning_effort_override=None,
        pinned_at=pinned_at,
    )


def test_a_pin_is_for_the_owners_live_root_chat_and_keeps_the_first_time() -> None:
    db_session = MagicMock()

    set_chat_session_pinned(db_session, _CHAT_ID, _USER.id, pinned=True)

    sql = _sql(db_session.scalar.call_args.args[0])
    assert sql.startswith(
        "UPDATE chat_session SET pinned_at=coalesce(chat_session.pinned_at, now())"
    )
    assert "chat_session.id = " in sql
    assert "chat_session.user_id = " in sql
    assert "chat_session.deleted IS false" in sql
    assert "chat_session.spawned_by_message_id IS NULL" in sql
    db_session.commit.assert_called_once()


@pytest.mark.parametrize("pinned", [True, False])
@pytest.mark.parametrize(
    "kept_out",
    [
        "chat_session.deleted IS false",
        "chat_session.spawned_by_message_id IS NULL",
        "chat_session.incognito_record_mode IS NULL",
        "chat_session.onyxbot_flow IS false",
        "WHERE scheduled_task_run.chat_session_id = chat_session.id))",
    ],
    ids=["deleted", "child", "incognito", "onyxbot", "scheduled_run"],
)
def test_a_pin_reaches_only_a_chat_that_the_pinned_list_shows(
    kept_out: str, pinned: bool
) -> None:
    db_session = MagicMock()

    set_chat_session_pinned(db_session, _CHAT_ID, _USER.id, pinned=pinned)
    get_pinned_chat_sessions(db_session, _USER.id)

    assert kept_out in _sql(db_session.scalar.call_args.args[0])
    assert kept_out in _sql(db_session.scalars.call_args.args[0])


def test_an_unpin_clears_the_time() -> None:
    db_session = MagicMock()

    set_chat_session_pinned(db_session, _CHAT_ID, _USER.id, pinned=False)

    statement = db_session.scalar.call_args.args[0]
    compiled = statement.compile(dialect=postgresql.dialect())
    assert str(compiled).startswith("UPDATE chat_session SET pinned_at=%(pinned_at)s")
    assert compiled.params["pinned_at"] is None
    assert "chat_session.user_id = " in str(compiled)
    db_session.commit.assert_called_once()


@pytest.mark.parametrize("pinned", [True, False])
def test_a_chat_that_cannot_be_pinned_or_is_not_the_users_is_not_found(
    pinned: bool,
) -> None:
    db_session = MagicMock()
    db_session.scalar.return_value = None

    with pytest.raises(OnyxError) as raised:
        set_chat_session_pinned(db_session, _CHAT_ID, _USER.id, pinned=pinned)

    assert raised.value.error_code is OnyxErrorCode.SESSION_NOT_FOUND
    assert raised.value.status_code == 404
    db_session.commit.assert_not_called()


def test_the_pinned_list_is_the_users_visible_chats_newest_pin_first() -> None:
    db_session = MagicMock()

    get_pinned_chat_sessions(db_session, _USER.id)

    sql = _sql(db_session.scalars.call_args.args[0])
    assert "chat_session.user_id = " in sql
    assert "chat_session.pinned_at IS NOT NULL" in sql
    assert "chat_session.deleted IS false" in sql
    assert "chat_session.incognito_record_mode IS NULL" in sql
    assert "chat_session.onyxbot_flow IS false" in sql
    assert "scheduled_task_run" in sql
    # A pinned chat in a project is in the list too.
    assert "project_id IS NULL" not in sql
    assert sql.endswith("ORDER BY chat_session.pinned_at DESC, chat_session.id DESC")


def test_a_soft_delete_removes_the_pin() -> None:
    chat = SimpleNamespace(deleted=False, pinned_at=_PINNED_AT)
    with (
        patch(f"{_DB}.get_chat_session_by_id", return_value=chat),
        patch(f"{_DB}.stop_indexing_chat_artifacts__no_commit", return_value=[]),
    ):
        delete_chat_session(_USER.id, _CHAT_ID, MagicMock(), hard_delete=False)

    assert chat.deleted is True
    assert chat.pinned_at is None


def test_a_soft_delete_of_every_chat_removes_the_pins() -> None:
    db_session = MagicMock()
    db_session.query.return_value.filter.return_value.all.return_value = []

    with patch(f"{_DB}.stop_indexing_chat_artifacts__no_commit", return_value=[]):
        delete_all_chat_sessions_for_user(_USER, db_session, hard_delete=False)

    sql = _sql(db_session.execute.call_args.args[0])
    assert sql.startswith("UPDATE chat_session SET ")
    assert "deleted=" in sql
    assert "pinned_at=" in sql


@patch(f"{_BACKEND}.set_chat_session_pinned")
def test_the_routes_pin_and_unpin_for_the_caller(mock_set: MagicMock) -> None:
    db_session = MagicMock()

    pin_chat_session(_CHAT_ID, user=_USER, db_session=db_session)
    mock_set.assert_called_once_with(db_session, _CHAT_ID, _USER.id, pinned=True)

    mock_set.reset_mock()
    unpin_chat_session(_CHAT_ID, user=_USER, db_session=db_session)
    mock_set.assert_called_once_with(db_session, _CHAT_ID, _USER.id, pinned=False)


@patch(f"{_BACKEND}.require_api_key_chat_history")
@patch(f"{_BACKEND}.get_pinned_chat_sessions")
@patch(f"{_BACKEND}.get_chat_sessions_by_user")
def test_the_first_page_of_the_history_has_every_pinned_chat(
    mock_list: MagicMock, mock_pinned: MagicMock, _mock_history: MagicMock
) -> None:
    recent = _chat(None)
    pinned = _chat(_PINNED_AT)
    mock_list.return_value = [pinned, recent]
    mock_pinned.return_value = [pinned]
    db_session = MagicMock()

    response = get_user_chat_sessions(
        user=_USER, db_session=db_session, page_size=50, before=None
    )

    # The page holds a pinned chat too, with its pin time.
    assert [chat.id for chat in response.sessions] == [pinned.id, recent.id]
    assert [chat.pinned_at for chat in response.sessions] == [
        _PINNED_AT.isoformat(),
        None,
    ]
    assert [chat.id for chat in response.pinned_sessions] == [pinned.id]
    assert response.pinned_sessions[0].pinned_at == _PINNED_AT.isoformat()
    mock_pinned.assert_called_once_with(db_session, _USER.id)


@patch(f"{_BACKEND}.require_api_key_chat_history")
@patch(f"{_BACKEND}.get_pinned_chat_sessions")
@patch(f"{_BACKEND}.get_chat_sessions_by_user", return_value=[])
def test_a_later_page_of_the_history_reads_no_pinned_chats(
    _mock_list: MagicMock, mock_pinned: MagicMock, _mock_history: MagicMock
) -> None:
    response = get_user_chat_sessions(
        user=_USER,
        db_session=MagicMock(),
        page_size=50,
        before=_PINNED_AT.isoformat(),
    )

    assert response.pinned_sessions == []
    mock_pinned.assert_not_called()


@patch(f"{_BACKEND}.require_api_key_chat_history")
@patch(f"{_BACKEND}.get_pinned_chat_sessions")
@patch(f"{_BACKEND}.get_chat_sessions_by_user", return_value=[])
def test_the_list_of_a_project_reads_no_pinned_chats(
    _mock_list: MagicMock, mock_pinned: MagicMock, _mock_history: MagicMock
) -> None:
    response = get_user_chat_sessions(
        user=_USER, db_session=MagicMock(), project_id=7, page_size=50, before=None
    )

    assert response.pinned_sessions == []
    mock_pinned.assert_not_called()
