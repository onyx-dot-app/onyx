from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest

from onyx.chat import argument_headers
from onyx.chat.argument_headers import turn_argument_headers__no_commit
from onyx.db.models import ChatSession
from onyx.skills.models import ActivePluginHook, PluginHook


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
        MagicMock(), chat_session, {"X-Visitor": "new"}, user_id=None, save=True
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
        MagicMock(),
        chat_session,
        snapshot,
        user_id=None,
        save=True,
        complete=True,
    )
    assert values == expected
    assert chat_session.tool_argument_headers == (expected or None)


def test_a_chat_without_an_owner_reads_the_senders_presets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sender = uuid4()

    def presets(user_id: UUID, _db_session: object) -> list[ActivePluginHook]:
        assert user_id == sender
        return [
            ActivePluginHook(
                plugin_id=uuid4(),
                plugin_name="widget",
                version_id=uuid4(),
                bundle_file_id="bundle",
                hook=PluginHook(
                    event="PreToolUse",
                    matcher="get_visitor",
                    type="preset",
                    arguments={"visitorId": "{{header.X-Visitor}}"},
                ),
            )
        ]

    monkeypatch.setattr(argument_headers, "active_plugin_hooks", presets)
    monkeypatch.setattr(argument_headers, "list_chat_task_links", lambda *_args: None)
    values = turn_argument_headers__no_commit(
        MagicMock(),
        ChatSession(id=uuid4(), user_id=None, persona_id=None),
        {"X-Visitor": "v-1"},
        user_id=sender,
        save=False,
    )
    assert values == {"x-visitor": "v-1"}
