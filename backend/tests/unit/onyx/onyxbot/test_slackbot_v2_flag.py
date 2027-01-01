"""SLACKBOT_V2_ENABLED picks the agent bot. The other tests of the old answer
path run with the flag off, its default."""

from contextlib import nullcontext
from typing import Any
from unittest.mock import DEFAULT, MagicMock, patch

import pytest

from onyx.onyxbot.slack.handlers.handle_message import handle_message
from onyx.onyxbot.slack.listener import prefilter_requests

_HANDLE_MSG = "onyx.onyxbot.slack.handlers.handle_message"
_LISTENER = "onyx.onyxbot.slack.listener"
_MESSAGE = {
    "type": "message",
    "channel": "C1",
    "channel_type": "channel",
    "user": "U1",
    "ts": "2.0",
}


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize(
    "event",
    [
        {"text": "and the second one?", "thread_ts": "1.0"},
        {"text": "", "subtype": "file_share", "files": [{"id": "F1"}]},
    ],
    ids=["untagged-reply", "file-only"],
)
def test_only_the_agent_bot_takes_untagged_replies_and_files(
    event: dict[str, Any], enabled: bool
) -> None:
    req = MagicMock(type="events_api", payload={"event": {**_MESSAGE, **event}})
    with patch.multiple(
        _LISTENER,
        SLACKBOT_V2_ENABLED=enabled,
        get_current_tenant_id=MagicMock(return_value="public"),
        get_onyx_bot_auth_ids=MagicMock(return_value=("UBOT", "BBOT")),
        get_session_with_current_tenant=lambda: nullcontext(MagicMock()),
        fetch_slack_bot_or_none=DEFAULT,
        remove_onyx_bot_tag=lambda _tenant, _bot, text, **_kwargs: text,
        bot_is_in_thread=MagicMock(return_value=True),
        check_message_limit=MagicMock(return_value=True),
    ):
        assert prefilter_requests(req, MagicMock(slack_bot_id=3)) is enabled


@pytest.mark.parametrize("enabled", [True, False])
def test_flag_picks_the_answer_path(enabled: bool) -> None:
    info = MagicMock(is_thread_follow_up=False, is_slash_command=False, email=None)
    config = MagicMock(persona=None, channel_config={"channel_name": "general"})
    with patch.multiple(
        _HANDLE_MSG,
        SLACKBOT_V2_ENABLED=enabled,
        get_session_with_current_tenant=lambda: nullcontext(MagicMock()),
        update_emote_react=DEFAULT,
        handle_standard_answers=MagicMock(return_value=False),
        handle_regular_answer=DEFAULT,
        handle_agent_answer=DEFAULT,
    ) as mocks:
        handle_message(info, config, MagicMock(), feedback_reminder_id="reminder-1")

    assert mocks["handle_agent_answer"].called is enabled
    assert mocks["update_emote_react"].called is not enabled
    regular = mocks["handle_regular_answer"]
    assert regular.called is not enabled
    if not enabled:
        assert regular.call_args.kwargs["feedback_reminder_id"] == "reminder-1"
