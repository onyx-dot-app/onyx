import asyncio
from unittest.mock import patch

import pytest
from sqlalchemy.orm import Session

from onyx.agents.models import RunStatus
from onyx.db.chat import get_selected_branch
from onyx.db.seeding import chat_history_seeding, environment
from onyx.db.seeding.mock_turn import run_mock_turn
from onyx.error_handling.exceptions import OnyxError
from onyx.llm import model_catalog
from onyx.server.query_and_chat.models import SendMessageRequest
from tests.external_dependency_unit.conftest import create_test_user


def test_local_agent_stream_and_history(db_session: Session) -> None:
    model_catalog.reset_remote_cache()
    db = db_session
    user = create_test_user(db, "demo-turn")
    with (
        patch.object(environment, "LOCAL_SEEDING", True),
        patch.object(model_catalog, "_fetch_provider_file") as fetch_provider,
        patch("socket.socket.connect", side_effect=AssertionError("network")),
        patch("celery.Celery.send_task", side_effect=AssertionError("worker")),
        patch("litellm.completion", side_effect=AssertionError("provider")),
        patch("tiktoken.get_encoding", side_effect=AssertionError("loaded tokenizer")),
    ):
        session_id, answer = run_mock_turn(
            db,
            user,
            title="Weekly review",
            prompt="Summarize",
            answer="The project has shipped.",
        )
        fetch_provider.assert_not_called()
        db.expire_all()
        first, _ = get_selected_branch(db, session_id)
        assert first and first.message == answer == "The project has shipped."
        assert first.response_status == RunStatus.COMPLETE
        assert first.response_items


def test_mock_chat_rejects_api_key_before_streaming(db_session: Session) -> None:
    from contextlib import nullcontext

    from starlette.requests import Request

    from onyx.server.query_and_chat import chat_backend
    from onyx.server.query_and_chat.models import MessageOrigin

    user = create_test_user(db_session, "mock-api-key")
    with patch.object(environment, "LOCAL_SEEDING", True):
        chat_id, _ = run_mock_turn(
            db_session, user, title="Local", prompt="Hello", answer="Hi"
        )
        send = SendMessageRequest(
            chat_session_id=chat_id, message="More", origin=MessageOrigin.WEBAPP
        )
        with (
            patch.object(
                chat_backend,
                "get_session_with_current_tenant",
                return_value=nullcontext(db_session),
            ),
            patch.object(chat_backend, "get_api_key_from_request", return_value="key"),
            pytest.raises(OnyxError, match="local chat interface"),
        ):
            asyncio.run(
                chat_backend.handle_send_chat_message(
                    send, Request({"type": "http", "headers": []}), user
                )
            )


def test_local_reports_stay_out_of_memory_and_model_search(db_session: Session) -> None:
    from datetime import datetime, timedelta, timezone
    from uuid import UUID

    from onyx.configs.constants import DEFAULT_PERSONA_ID
    from onyx.db.chat import create_chat_session__no_commit
    from onyx.db.chat_search import (
        recent_chat_messages,
        search_chat_sessions,
        search_past_messages,
        users_with_recent_chats,
    )
    from onyx.db.seeding.mock_ids import is_mock_chat_id
    from onyx.db.seeding.models import Example

    now = datetime.now(timezone.utc)
    since = now - timedelta(hours=1)
    user = create_test_user(db_session, "mock-memory")
    with patch.object(environment, "LOCAL_SEEDING", True):
        chat_id, _ = run_mock_turn(
            db_session, user, title="Local", prompt="overnight", answer="sample"
        )
    db_session.flush()
    assert user.id not in users_with_recent_chats(since, db_session)
    sessions, _ = search_chat_sessions(user.id, db_session, "overnight")
    assert [session.id for session in sessions] == [chat_id]
    # Even a matching prefix and version nibble need the RFC UUID variant.
    ordinary_id = UUID(int=chat_id.int & ~(3 << 62))
    assert not is_mock_chat_id(ordinary_id)
    other = create_chat_session__no_commit(
        db_session, "Live", user.id, DEFAULT_PERSONA_ID, session_id=ordinary_id
    )
    chat_history_seeding._write_chat(
        db_session,
        other,
        Example(name="Live", question="overnight", answer="real"),
        now - timedelta(minutes=1),
    )
    db_session.flush()
    assert user.id in users_with_recent_chats(since, db_session)
    messages = recent_chat_messages(
        user.id, since, now + timedelta(minutes=1), 10, 100, db_session
    )
    assert {message.chat_session_id for message in messages} == {other.id}
    results = search_past_messages(user.id, "overnight", db_session, None, 10)
    assert {message.chat_session_id for message in results} == {other.id}


def test_model_binding_is_independent_of_dev_workspace() -> None:
    from onyx.chat.session_model import session_model
    from onyx.db.models import ChatSession
    from onyx.db.seeding.mock_ids import new_mock_chat_id
    from onyx.db.seeding.mock_llm import DemoLLM
    from onyx.llm.override_models import LLMOverride
    from onyx.server.query_and_chat.models import MessageOrigin

    chat = ChatSession(id=new_mock_chat_id())
    request = SendMessageRequest(
        chat_session_id=chat.id, message="Test", origin=MessageOrigin.WEBAPP
    )
    with patch.object(environment, "LOCAL_SEEDING", True):
        assert isinstance(session_model(chat, request), DemoLLM)
        for bad in [
            request.model_copy(update={"message": "x" * 4097}),
            request.model_copy(update={"deep_research": True}),
            request.model_copy(update={"stream": False}),
            request.model_copy(
                update={"llm_override": LLMOverride(model_version="other")}
            ),
            request.model_copy(
                update={"llm_overrides": [LLMOverride(), LLMOverride()]}
            ),
        ]:
            with pytest.raises(OnyxError):
                session_model(chat, bad)
    with (
        patch.object(environment, "LOCAL_SEEDING", False),
        pytest.raises(OnyxError),
    ):
        session_model(chat, request)
