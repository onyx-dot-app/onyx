from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.agents.models import RunStatus
from onyx.db.chat import get_selected_branch
from onyx.db.seeding import chat_history_seeding
from onyx.db.seeding.mock_turn import mock_followup, run_mock_turn
from onyx.error_handling.exceptions import OnyxError
from onyx.server.query_and_chat.models import MessageResponseIDInfo, SendMessageRequest
from onyx.server.query_and_chat.streaming_models import (
    AgentResponseDelta,
    OverallStop,
    Packet,
)
from tests.external_dependency_unit.conftest import create_test_user


def test_local_agent_stream_and_history(db_session: Session) -> None:
    db = db_session
    user = create_test_user(db, "demo-turn")
    other = create_test_user(db, "demo-other")
    with (
        patch.object(chat_history_seeding, "LOCAL_SEEDING", True),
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
        db.expire_all()
        first, _ = get_selected_branch(db, session_id)
        assert first and first.message == answer == "The project has shipped."
        assert first.response_status == RunStatus.COMPLETE
        assert first.response_items
        req = SendMessageRequest(chat_session_id=session_id, message="Show me a table")
        with pytest.raises(OnyxError):
            mock_followup(db, other, req)
        parts = mock_followup(db, user, req)
        db.expire_all()
        second, _ = get_selected_branch(db, session_id)
        assert second and second.id != first.id and second.response_items
        assert isinstance(parts[0], MessageResponseIDInfo)
        assert parts[0].reserved_assistant_message_id == second.id
        assert len(parts) > 4
        assert isinstance(parts[-1], Packet) and isinstance(parts[-1].obj, OverallStop)
        assert (
            second.parent_message and second.parent_message.message == "Show me a table"
        )
        assert second.parent_message.parent_message_id == first.id
        deltas = [
            part.obj.content
            for part in parts
            if isinstance(part, Packet) and isinstance(part.obj, AgentResponseDelta)
        ]
        assert len(deltas) > 1
        assert "".join(deltas) == second.message
        assert "| Area | Owner | Open issues |" in second.message
        for bad in [
            req.model_copy(update={"message": "x" * 4097}),
            req.model_copy(update={"deep_research": True}),
            req.model_copy(update={"chat_session_id": uuid4()}),
            req.model_copy(update={"parent_message_id": -2}),
        ]:
            with pytest.raises(OnyxError):
                mock_followup(db, user, bad)
        assert get_selected_branch(db, session_id)[0] == second
        with (
            patch.object(chat_history_seeding, "LOCAL_SEEDING", False),
            pytest.raises(OnyxError),
        ):
            mock_followup(db, user, req)
        second.chat_session.deleted = True
        db.flush()
        with pytest.raises(OnyxError):
            mock_followup(db, user, req)


def test_mock_chat_rejects_api_key_before_streaming(db_session: Session) -> None:
    from contextlib import nullcontext

    from starlette.requests import Request

    from onyx.server.query_and_chat import chat_backend
    from onyx.server.query_and_chat.models import MessageOrigin

    user = create_test_user(db_session, "mock-api-key")
    with patch.object(chat_history_seeding, "LOCAL_SEEDING", True):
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
            chat_backend.handle_send_chat_message(
                send, Request({"type": "http", "headers": []}), user
            )
