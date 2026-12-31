"""The ways into the bot besides a plain mention: thread replies, "Generate
Full Answer", the message shortcut and Slack's AI app pane."""

from contextlib import nullcontext
from typing import Any
from unittest.mock import DEFAULT, MagicMock, patch

import pytest
from slack_sdk.errors import SlackApiError

from onyx.db.models import StarterMessage
from onyx.onyxbot.slack.constants import ASK_ONYX_SHORTCUT_CALLBACK_ID
from onyx.onyxbot.slack.handlers.handle_buttons import handle_generate_answer_button
from onyx.onyxbot.slack.handlers.handle_message import handle_message
from onyx.onyxbot.slack.listener import (
    NOT_IN_CONVERSATION_TEXT,
    build_request_details,
    create_process_slack_event,
)
from onyx.onyxbot.slack.models import ChannelType, ThreadMessage
from tests.unit.onyx.onyxbot.slack_turn_fakes import message_info

_HANDLERS = "onyx.onyxbot.slack.handlers"
_LISTENER = "onyx.onyxbot.slack.listener"


def _session() -> Any:
    return nullcontext(MagicMock())


def _handle_message_mocks(allowed_ids: list[str]) -> Any:
    return patch.multiple(
        f"{_HANDLERS}.handle_message",
        get_session_with_current_tenant=_session,
        fetch_slack_user_ids_from_emails=MagicMock(return_value=(allowed_ids, [])),
        fetch_user_ids_from_groups=MagicMock(return_value=([], [])),
        get_user_by_email=DEFAULT,
        add_slack_user_if_not_exists=DEFAULT,
        fetch_ee_implementation_or_noop=MagicMock(
            return_value=lambda *_a, **_kw: MagicMock(available=True)
        ),
        send_msg_ack_to_user=DEFAULT,
        respond_in_thread_or_channel=DEFAULT,
        handle_standard_answers=MagicMock(return_value=False),
        handle_regular_answer=DEFAULT,
    )


@pytest.mark.parametrize(
    ("channel_config", "answered"),
    [
        (
            {"respond_tag_only": True, "answer_filters": ["questionmark_prefilter"]},
            True,
        ),
        ({"require_tag_in_threads": True}, False),
        ({"is_ephemeral": True}, False),
    ],
)
def test_untagged_thread_reply(channel_config: dict[str, Any], answered: bool) -> None:
    info = message_info(
        thread_messages=[ThreadMessage(message="and the second one")],
        bypass_filters=False,
        is_thread_follow_up=True,
    )
    config = MagicMock(persona=None, channel_config=channel_config)
    with _handle_message_mocks([]) as mocks:
        handle_message(info, config, MagicMock())
    assert mocks["handle_regular_answer"].called is answered


def test_slash_command_refusal_stops_the_answer() -> None:
    config = MagicMock(
        persona=None, channel_config={"respond_member_group_list": ["a@test.com"]}
    )
    with _handle_message_mocks(["U123"]) as mocks:
        handle_message(message_info(is_slash_command=True), config, MagicMock())

    mocks["handle_regular_answer"].assert_not_called()
    assert (
        mocks["respond_in_thread_or_channel"].call_args.kwargs["text"]
        == "The OnyxBot slash command is not enabled for this channel"
    )


@pytest.mark.parametrize(("clicker", "answered"), [("U123", True), ("U999", False)])
def test_generate_full_answer_keeps_the_allowlist(clicker: str, answered: bool) -> None:
    req = MagicMock()
    req.payload = {
        "channel": {"id": "C123", "name": "general"},
        "container": {"message_ts": "2.0", "thread_ts": "1.0"},
        "user": {"id": clicker, "team_id": "T1"},
    }
    config = MagicMock(
        persona=None, channel_config={"respond_member_group_list": ["a@test.com"]}
    )
    with (
        patch.multiple(
            f"{_HANDLERS}.handle_buttons",
            read_slack_thread=MagicMock(return_value=[ThreadMessage(message="x?")]),
            expert_info_from_slack_id=MagicMock(return_value=MagicMock(email="a@b.c")),
            get_session_with_current_tenant=_session,
            get_slack_channel_config_for_bot_and_channel=MagicMock(return_value=config),
            get_channel_type_from_id=MagicMock(return_value=ChannelType.PUBLIC_CHANNEL),
        ),
        _handle_message_mocks(["U123"]) as mocks,
    ):
        handle_generate_answer_button(req, MagicMock(slack_bot_id=1))

    answer = mocks["handle_regular_answer"]
    assert answer.called is answered
    if answered:
        assert answer.call_args.kwargs["receiver_ids"] == ["U123"]
        assert answer.call_args.kwargs["message_info"].thread_to_respond == "1.0"


# A selected reply with no text is missing from the thread read.
@pytest.mark.parametrize("selected_is_read", [True, False])
def test_shortcut_message_becomes_the_question(selected_is_read: bool) -> None:
    question = "Why did the deploy fail?"
    req = MagicMock(type="interactive")
    req.payload = {
        "channel": {"id": "C123", "name": "general"},
        "user": {"id": "UCLICKER", "team_id": "T1"},
        "message": {
            "ts": "5.5",
            "thread_ts": "4.4",
            "user": "UAUTHOR",
            "text": question,
            "files": [{"id": "F1"}],
        },
    }
    thread = [ThreadMessage(message="Deploy is red", ts="4.4")]
    if selected_is_read:
        thread.append(ThreadMessage(message=question, ts="5.5"))
    with patch.multiple(
        _LISTENER,
        get_current_tenant_id=MagicMock(return_value="public"),
        expert_info_from_slack_id=MagicMock(return_value=MagicMock(email="c@test.com")),
        remove_onyx_bot_tag=lambda _tenant, _bot, text, **_kwargs: text,
        fetch_user_semantic_id_from_id=MagicMock(return_value="Ann"),
        read_slack_thread=MagicMock(return_value=thread),
        get_channel_type_from_id=MagicMock(return_value=ChannelType.PUBLIC_CHANNEL),
    ):
        info = build_request_details(req, MagicMock(slack_bot_id=1))

    assert [m.message for m in info.thread_messages] == ["Deploy is red", question]
    assert info.thread_messages[-1].sender == "Ann"
    assert (info.sender_id, info.email) == ("UCLICKER", "c@test.com")
    assert (info.msg_to_respond, info.thread_to_respond) == ("5.5", "4.4")
    assert info.bypass_filters
    assert [file.id for file in info.files] == ["F1"]


@pytest.mark.parametrize(
    ("channel", "answered"),
    [
        ({"is_member": True}, True),
        ({"is_im": True}, True),
        ({"is_member": False}, False),
        (SlackApiError("no", response={"error": "channel_not_found"}), False),
    ],
    ids=["member", "dm-with-the-bot", "public-not-joined", "private-not-joined"],
)
def test_shortcut_where_the_bot_is_not_says_so(
    channel: dict[str, bool] | SlackApiError, answered: bool
) -> None:
    req = MagicMock(type="interactive")
    req.payload = {
        "type": "message_action",
        "callback_id": ASK_ONYX_SHORTCUT_CALLBACK_ID,
        "channel": {"id": "C123"},
        "response_url": "https://hooks.slack.test/app/1",
    }
    with patch.multiple(
        _LISTENER,
        acknowledge_message=DEFAULT,
        _check_tenant_gated=MagicMock(return_value=False),
        get_channel_from_id=MagicMock(side_effect=[channel]),
        process_message=DEFAULT,
        WebhookClient=DEFAULT,
    ) as mocks:
        create_process_slack_event()(MagicMock(), req)

    assert mocks["process_message"].called is answered
    reply = mocks["WebhookClient"].return_value.send
    assert reply.called is not answered
    if not answered:
        reply.assert_called_once_with(
            text=NOT_IN_CONVERSATION_TEXT, response_type="ephemeral"
        )


_NEW_THREAD = {
    "type": "assistant_thread_started",
    "assistant_thread": {"user_id": "U1", "channel_id": "D1", "thread_ts": "9.9"},
}
_MESSAGES_TAB = {
    "type": "app_home_opened",
    "tab": "messages",
    "user": "U1",
    "channel": "D1",
}


@pytest.mark.parametrize(
    ("event", "disabled", "expected"),
    [
        (_NEW_THREAD, False, {"channel_id": "D1", "thread_ts": "9.9"}),
        (_MESSAGES_TAB, False, {"channel_id": "D1", "thread_ts": None}),
        (_NEW_THREAD, True, None),
    ],
    ids=["new-thread", "messages-tab", "bot-off"],
)
def test_ai_app_pane_suggests_four_starter_messages(
    event: dict[str, Any], disabled: bool, expected: dict[str, Any] | None
) -> None:
    client = MagicMock(slack_bot_id=1)
    config = MagicMock(persona_id=5, channel_config={"disabled": disabled})
    persona = MagicMock(
        starter_messages=[
            StarterMessage(name=f"Prompt {i}", message=f"Ask {i}") for i in range(6)
        ]
    )
    with (
        patch.multiple(
            _LISTENER,
            acknowledge_message=DEFAULT,
            _check_tenant_gated=MagicMock(return_value=False),
        ),
        patch.multiple(
            f"{_HANDLERS}.handle_assistant",
            get_channel_name_from_id=MagicMock(return_value=(None, True)),
            expert_info_from_slack_id=MagicMock(return_value=None),
            get_session_with_current_tenant=_session,
            get_slack_channel_config_for_bot_and_channel=MagicMock(return_value=config),
            get_persona_by_id=MagicMock(return_value=persona),
        ),
    ):
        create_process_slack_event()(
            client, MagicMock(type="events_api", payload={"event": event})
        )

    suggest = client.web_client.assistant_threads_setSuggestedPrompts
    assert suggest.called is (expected is not None)
    if expected is not None:
        prompts = [{"title": f"Prompt {i}", "message": f"Ask {i}"} for i in range(4)]
        suggest.assert_called_once_with(prompts=prompts, **expected)
