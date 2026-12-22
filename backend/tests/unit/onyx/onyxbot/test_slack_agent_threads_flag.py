"""With ONYX_BOT_AGENT_THREADS off, the bot answers as it did before the
agent experience."""

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from slack_sdk.models.blocks import ActionsBlock, ButtonElement

from onyx.onyxbot.slack.blocks import build_slack_response_blocks
from onyx.onyxbot.slack.constants import LIKE_BLOCK_ACTION_ID
from onyx.onyxbot.slack.listener import prefilter_requests
from tests.unit.onyx.onyxbot.conftest import set_agent_threads

_HANDLE_MSG = "onyx.onyxbot.slack.handlers.handle_message"
_LISTENER = "onyx.onyxbot.slack.listener"


@contextmanager
def _fake_session() -> Iterator[MagicMock]:
    yield MagicMock()


def _prefilter(event: dict[str, Any], enabled: bool) -> bool:
    client = MagicMock()
    client.slack_bot_id = 3
    req = MagicMock()
    req.type = "events_api"
    req.payload = {"event": event}
    with ExitStack() as stack:
        set_agent_threads(stack, enabled)
        stack.enter_context(
            patch(f"{_LISTENER}.get_current_tenant_id", return_value="public")
        )
        stack.enter_context(
            patch(f"{_LISTENER}.get_onyx_bot_auth_ids", return_value=("UBOT", "BBOT"))
        )
        stack.enter_context(
            patch(f"{_LISTENER}.get_session_with_current_tenant", _fake_session)
        )
        stack.enter_context(patch(f"{_LISTENER}.fetch_slack_bot_or_none"))
        stack.enter_context(
            patch(f"{_LISTENER}.remove_onyx_bot_tag", side_effect=lambda *a, **_k: a[2])
        )
        stack.enter_context(patch(f"{_LISTENER}.bot_is_in_thread", return_value=True))
        stack.enter_context(
            patch(f"{_LISTENER}.check_message_limit", return_value=True)
        )
        return prefilter_requests(req, client)


_THREAD_REPLY = {
    "type": "message",
    "channel": "C1",
    "channel_type": "channel",
    "user": "U1",
    "text": "and the second one?",
    "ts": "2.0",
    "thread_ts": "1.0",
}
_FILE_ONLY = {
    "type": "message",
    "channel": "C1",
    "channel_type": "channel",
    "user": "U1",
    "text": "",
    "ts": "1.0",
    "subtype": "file_share",
    "files": [{"id": "F1"}],
}


@pytest.mark.parametrize("event", [_THREAD_REPLY, _FILE_ONLY])
def test_flag_off_skips_untagged_replies_and_file_only_messages(
    event: dict[str, Any],
) -> None:
    assert _prefilter(event, enabled=True) is True
    assert _prefilter(event, enabled=False) is False


def test_flag_off_answers_with_the_legacy_flow() -> None:
    from onyx.onyxbot.slack.handlers.handle_message import handle_message

    message_info = MagicMock()
    message_info.is_thread_follow_up = False
    message_info.is_slash_command = False
    message_info.bypass_filters = True
    message_info.email = None
    config = MagicMock()
    config.persona = None
    config.channel_config = {"channel_name": "general"}
    with ExitStack() as stack:
        set_agent_threads(stack, False)
        stack.enter_context(
            patch(f"{_HANDLE_MSG}.get_session_with_current_tenant", _fake_session)
        )
        stack.enter_context(patch(f"{_HANDLE_MSG}.add_slack_user_if_not_exists"))
        stack.enter_context(patch(f"{_HANDLE_MSG}.get_user_by_email"))
        stack.enter_context(
            patch(
                f"{_HANDLE_MSG}.fetch_ee_implementation_or_noop",
                return_value=lambda **_kw: MagicMock(available=True),
            )
        )
        react = stack.enter_context(patch(f"{_HANDLE_MSG}.update_emote_react"))
        stack.enter_context(
            patch(f"{_HANDLE_MSG}.handle_standard_answers", return_value=False)
        )
        legacy = stack.enter_context(
            patch(f"{_HANDLE_MSG}.handle_legacy_answer", return_value=False)
        )
        agent = stack.enter_context(patch(f"{_HANDLE_MSG}.handle_regular_answer"))
        handle_message(
            message_info=message_info,
            slack_channel_config=config,
            client=MagicMock(),
            feedback_reminder_id="reminder-1",
        )

    react.assert_called_once()
    agent.assert_not_called()
    assert legacy.call_args.kwargs["feedback_reminder_id"] == "reminder-1"


def test_legacy_answer_blocks_keep_the_feedback_buttons() -> None:
    answer = MagicMock(answer="Hi", message_id=7, top_documents=[], citation_info=[])

    def action_ids(skip_ai_feedback: bool) -> list[str | None]:
        blocks = build_slack_response_blocks(
            answer=answer,
            message_info=MagicMock(),
            channel_conf=None,
            skip_ai_feedback=skip_ai_feedback,
            skip_restated_question=True,
        )
        return [
            element.action_id
            for block in blocks
            if isinstance(block, ActionsBlock)
            for element in block.elements
            if isinstance(element, ButtonElement)
        ]

    assert LIKE_BLOCK_ACTION_ID in action_ids(skip_ai_feedback=False)
    assert LIKE_BLOCK_ACTION_ID not in action_ids(skip_ai_feedback=True)
