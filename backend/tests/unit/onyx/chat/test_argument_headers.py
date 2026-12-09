from unittest.mock import MagicMock

import pytest

from onyx.chat import argument_headers
from onyx.chat.argument_headers import turn_argument_headers__no_commit
from onyx.db.models import ChatSession


@pytest.fixture
def chat_session(monkeypatch: pytest.MonkeyPatch) -> ChatSession:
    monkeypatch.setattr(
        argument_headers,
        "_override_header_names",
        lambda *_args: {"x-visitor", "x-tenant"},
    )
    return ChatSession(tool_argument_headers={"x-visitor": "old", "x-tenant": "t1"})


def test_a_request_fills_its_missing_headers_from_the_saved_values(
    chat_session: ChatSession,
) -> None:
    values = turn_argument_headers__no_commit(
        MagicMock(), chat_session, {"X-Visitor": "new"}, save=True
    )
    assert values == {"x-visitor": "new", "x-tenant": "t1"}
    assert chat_session.tool_argument_headers == values


@pytest.mark.parametrize(
    "snapshot, expected", [({"x-visitor": "new"}, {"x-visitor": "new"}), ({}, {})]
)
def test_a_queued_snapshot_is_the_whole_set(
    chat_session: ChatSession, snapshot: dict[str, str], expected: dict[str, str]
) -> None:
    values = turn_argument_headers__no_commit(
        MagicMock(), chat_session, snapshot, save=True, complete=True
    )
    assert values == expected
    assert chat_session.tool_argument_headers == (expected or None)
