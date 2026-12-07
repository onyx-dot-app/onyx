"""Slack answer handling: references, access checks, and usage attribution."""

from collections.abc import Callable, Generator
from contextlib import nullcontext
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from slack_sdk.errors import SlackApiError

from onyx.chat.models import ChatFullResponse, ToolCallResponse
from onyx.configs.constants import MessageType
from onyx.context.search.models import Tag
from onyx.onyxbot.slack.constants import SLACK_CHANNEL_REF_PATTERN
from onyx.onyxbot.slack.handlers.handle_regular_answer import (
    SLACK_PERSONA_ACCESS_DENIED_MESSAGE,
    handle_regular_answer,
    resolve_channel_references,
    thread_messages_since_last_answer,
)
from onyx.onyxbot.slack.models import (
    ChannelType,
    SlackContext,
    SlackMessageInfo,
    ThreadMessage,
)
from onyx.tools.models import CapabilityEntry
from shared_configs.contextvars import get_current_user_id

_HANDLE_REGULAR_ANSWER = "onyx.onyxbot.slack.handlers.handle_regular_answer"


@pytest.fixture(autouse=True)
def _no_token_budgets() -> Generator[None, None, None]:
    """Budget enforcement reads the DB; it is covered in
    tests/external_dependency_unit/server/test_llm_entrypoint_budgets.py."""
    with patch(f"{_HANDLE_REGULAR_ANSWER}.check_token_rate_limits"):
        yield


_SESSION_ID = UUID("00000000-0000-0000-0000-00000000abcd")


@pytest.fixture(autouse=True)
def _mock_session_resolution() -> Generator[MagicMock, None, None]:
    with patch(
        f"{_HANDLE_REGULAR_ANSWER}._resolve_chat_session",
        return_value=(_SESSION_ID, True),
    ) as mock_resolve:
        yield mock_resolve


def _mock_client_with_channels(
    channel_map: dict[str, str],
) -> MagicMock:
    """Return a mock WebClient where conversations_info resolves IDs to names."""
    client = MagicMock()

    def _conversations_info(channel: str) -> MagicMock:
        if channel in channel_map:
            resp = MagicMock()
            resp.validate = MagicMock()
            resp.__getitem__ = lambda _self, key: {
                "channel": {
                    "name": channel_map[channel],
                    "is_im": False,
                    "is_mpim": False,
                }
            }[key]
            return resp
        raise SlackApiError("channel_not_found", response=MagicMock())

    client.conversations_info = _conversations_info
    return client


def _mock_logger() -> MagicMock:
    return MagicMock()


def _make_slack_message_info(
    channel_type: ChannelType,
    is_slash_command: bool = False,
    is_bot_dm: bool = False,
    sender_id: str | None = "U123",
) -> SlackMessageInfo:
    message_ts = None if is_slash_command else "111.222"
    return SlackMessageInfo(
        thread_messages=[ThreadMessage(message="answer this?", sender="User")],
        channel_to_respond="C123",
        msg_to_respond=message_ts,
        thread_to_respond=message_ts,
        sender_id=sender_id,
        email="user@test.com",
        bypass_filters=True,
        is_slash_command=is_slash_command,
        is_bot_dm=is_bot_dm,
        slack_context=SlackContext(
            channel_type=channel_type,
            channel_id="C123",
            user_id="U123",
            message_ts=message_ts,
        ),
    )


def _identity_decorator(
    *_args: object, **_kwargs: object
) -> Callable[[Callable[..., object]], Callable[..., object]]:
    def _decorate(func: Callable[..., object]) -> Callable[..., object]:
        return func

    return _decorate


def _make_slack_channel_config(
    is_ephemeral: bool = False,
) -> MagicMock:
    persona = MagicMock()
    persona.id = 123
    persona.name = "Scoped Agent"
    persona.document_sets = []
    persona.tools = []

    slack_channel_config = MagicMock()
    slack_channel_config.persona = persona
    slack_channel_config.persona_id = persona.id
    slack_channel_config.channel_config = {"is_ephemeral": is_ephemeral}
    return slack_channel_config


def _assert_access_denied_response(
    message_info: SlackMessageInfo,
    slack_channel_config: MagicMock,
    expected_receiver_ids: list[str] | None,
    expected_thread_ts: str | None,
    expected_send_as_ephemeral: bool,
    expect_reaction_removal: bool,
) -> None:
    user = MagicMock()
    client = MagicMock()
    db_session = MagicMock()
    logger = _mock_logger()

    with (
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.get_session_with_current_tenant",
            return_value=nullcontext(db_session),
        ),
        patch(f"{_HANDLE_REGULAR_ANSWER}.get_user_by_email", return_value=user),
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.get_persona_by_id",
            side_effect=ValueError("persona access denied"),
        ) as mock_get_persona_by_id,
        patch(f"{_HANDLE_REGULAR_ANSWER}.respond_in_thread_or_channel") as mock_respond,
        patch(f"{_HANDLE_REGULAR_ANSWER}.update_emote_react") as mock_update_react,
        patch(f"{_HANDLE_REGULAR_ANSWER}.run_chat_turn") as mock_run_chat_turn,
    ):
        result = handle_regular_answer(
            message_info=message_info,
            slack_channel_config=slack_channel_config,
            receiver_ids=None,
            client=client,
            channel="C123",
            logger=logger,
            feedback_reminder_id=None,
            should_respond_with_error_msgs=False,
        )

    assert result is False
    mock_get_persona_by_id.assert_called_once_with(
        persona_id=slack_channel_config.persona_id,
        user=user,
        db_session=db_session,
        is_for_edit=False,
    )
    mock_respond.assert_called_once_with(
        client=client,
        channel="C123",
        receiver_ids=expected_receiver_ids,
        text=SLACK_PERSONA_ACCESS_DENIED_MESSAGE,
        thread_ts=expected_thread_ts,
        send_as_ephemeral=expected_send_as_ephemeral,
    )
    if expect_reaction_removal:
        assert mock_update_react.call_args.kwargs["remove"] is True
    else:
        mock_update_react.assert_not_called()
    mock_run_chat_turn.assert_not_called()


class TestSlackChannelRefPattern:
    def test_matches_bare_channel_id(self) -> None:
        matches = SLACK_CHANNEL_REF_PATTERN.findall("<#C097NBWMY8Y>")
        assert matches == [("C097NBWMY8Y", "")]

    def test_matches_channel_id_with_name(self) -> None:
        matches = SLACK_CHANNEL_REF_PATTERN.findall("<#C097NBWMY8Y|eng-infra>")
        assert matches == [("C097NBWMY8Y", "eng-infra")]

    def test_matches_multiple_channels(self) -> None:
        msg = "compare <#C111AAA> and <#C222BBB|general>"
        matches = SLACK_CHANNEL_REF_PATTERN.findall(msg)
        assert len(matches) == 2
        assert ("C111AAA", "") in matches
        assert ("C222BBB", "general") in matches

    def test_no_match_on_plain_text(self) -> None:
        matches = SLACK_CHANNEL_REF_PATTERN.findall("no channels here")
        assert matches == []

    def test_no_match_on_user_mention(self) -> None:
        matches = SLACK_CHANNEL_REF_PATTERN.findall("<@U12345>")
        assert matches == []


class TestResolveChannelReferences:
    def test_resolves_bare_channel_id_via_api(self) -> None:
        client = _mock_client_with_channels({"C097NBWMY8Y": "eng-infra"})
        logger = _mock_logger()

        message, tags = resolve_channel_references(
            message="summary of <#C097NBWMY8Y> this week",
            client=client,
            logger=logger,
        )

        assert message == "summary of #eng-infra this week"
        assert len(tags) == 1
        assert tags[0] == Tag(tag_key="Channel", tag_value="eng-infra")

    def test_uses_name_from_pipe_format_without_api_call(self) -> None:
        client = MagicMock()
        logger = _mock_logger()

        message, tags = resolve_channel_references(
            message="check <#C097NBWMY8Y|eng-infra> for updates",
            client=client,
            logger=logger,
        )

        assert message == "check #eng-infra for updates"
        assert tags == [Tag(tag_key="Channel", tag_value="eng-infra")]
        # Should NOT have called the API since name was in the markup
        client.conversations_info.assert_not_called()

    def test_multiple_channels(self) -> None:
        client = _mock_client_with_channels(
            {
                "C111AAA": "eng-infra",
                "C222BBB": "eng-general",
            }
        )
        logger = _mock_logger()

        message, tags = resolve_channel_references(
            message="compare <#C111AAA> and <#C222BBB>",
            client=client,
            logger=logger,
        )

        assert "#eng-infra" in message
        assert "#eng-general" in message
        assert "<#" not in message
        assert len(tags) == 2
        tag_values = {t.tag_value for t in tags}
        assert tag_values == {"eng-infra", "eng-general"}

    def test_no_channel_references_returns_unchanged(self) -> None:
        client = MagicMock()
        logger = _mock_logger()

        message, tags = resolve_channel_references(
            message="just a normal message with no channels",
            client=client,
            logger=logger,
        )

        assert message == "just a normal message with no channels"
        assert tags == []

    def test_api_failure_skips_channel_gracefully(self) -> None:
        client = _mock_client_with_channels({})
        logger = _mock_logger()

        message, tags = resolve_channel_references(
            message="check <#CBADID123>",
            client=client,
            logger=logger,
        )

        assert "<#CBADID123>" in message
        assert tags == []
        logger.warning.assert_called_once()

    def test_partial_failure_resolves_what_it_can(self) -> None:
        # Only one of two channels resolves
        client = _mock_client_with_channels({"C111AAA": "eng-infra"})
        logger = _mock_logger()

        message, tags = resolve_channel_references(
            message="compare <#C111AAA> and <#CBADID123>",
            client=client,
            logger=logger,
        )

        assert "#eng-infra" in message
        assert "<#CBADID123>" in message  # failed one stays raw
        assert len(tags) == 1
        assert tags[0].tag_value == "eng-infra"

    def test_duplicate_channel_produces_single_tag(self) -> None:
        client = _mock_client_with_channels({"C111AAA": "eng-infra"})
        logger = _mock_logger()

        message, tags = resolve_channel_references(
            message="summarize <#C111AAA> and compare with <#C111AAA>",
            client=client,
            logger=logger,
        )

        assert message == "summarize #eng-infra and compare with #eng-infra"
        assert len(tags) == 1
        assert tags[0].tag_value == "eng-infra"

    def test_mixed_pipe_and_bare_formats(self) -> None:
        client = _mock_client_with_channels({"C222BBB": "random"})
        logger = _mock_logger()

        message, tags = resolve_channel_references(
            message="see <#C111AAA|eng-infra> and <#C222BBB>",
            client=client,
            logger=logger,
        )

        assert "#eng-infra" in message
        assert "#random" in message
        assert len(tags) == 2


@pytest.mark.parametrize(
    (
        "channel_type",
        "is_ephemeral",
        "is_slash_command",
        "is_bot_dm",
        "expected_receiver_ids",
        "expected_thread_ts",
        "expected_send_as_ephemeral",
        "expect_reaction_removal",
    ),
    [
        pytest.param(
            ChannelType.PUBLIC_CHANNEL,
            False,
            False,
            False,
            ["U123"],
            "111.222",
            True,
            True,
            id="public-channel",
        ),
        pytest.param(
            ChannelType.PRIVATE_CHANNEL,
            False,
            False,
            False,
            ["U123"],
            "111.222",
            True,
            True,
            id="private-channel",
        ),
        pytest.param(
            ChannelType.PRIVATE_CHANNEL,
            True,
            False,
            False,
            ["U123"],
            None,
            True,
            True,
            id="configured-ephemeral",
        ),
        pytest.param(
            ChannelType.PUBLIC_CHANNEL,
            False,
            True,
            False,
            ["U123"],
            None,
            True,
            False,
            id="slash-command",
        ),
        pytest.param(
            ChannelType.IM,
            False,
            False,
            True,
            None,
            "111.222",
            False,
            True,
            id="dm",
        ),
    ],
)
def test_persona_access_denied_response(
    channel_type: ChannelType,
    is_ephemeral: bool,
    is_slash_command: bool,
    is_bot_dm: bool,
    expected_receiver_ids: list[str] | None,
    expected_thread_ts: str | None,
    expected_send_as_ephemeral: bool,
    expect_reaction_removal: bool,
) -> None:
    _assert_access_denied_response(
        message_info=_make_slack_message_info(
            channel_type=channel_type,
            is_slash_command=is_slash_command,
            is_bot_dm=is_bot_dm,
        ),
        slack_channel_config=_make_slack_channel_config(is_ephemeral=is_ephemeral),
        expected_receiver_ids=expected_receiver_ids,
        expected_thread_ts=expected_thread_ts,
        expected_send_as_ephemeral=expected_send_as_ephemeral,
        expect_reaction_removal=expect_reaction_removal,
    )


def test_persona_access_denied_without_sender_falls_back_to_channel_message() -> None:
    _assert_access_denied_response(
        message_info=_make_slack_message_info(
            channel_type=ChannelType.PUBLIC_CHANNEL,
            sender_id=None,
        ),
        slack_channel_config=_make_slack_channel_config(),
        expected_receiver_ids=None,
        expected_thread_ts="111.222",
        expected_send_as_ephemeral=False,
        expect_reaction_removal=True,
    )


def test_configured_persona_missing_uses_configured_id_for_denial() -> None:
    slack_channel_config = _make_slack_channel_config()
    slack_channel_config.persona = None
    slack_channel_config.persona_id = 456

    _assert_access_denied_response(
        message_info=_make_slack_message_info(ChannelType.PUBLIC_CHANNEL),
        slack_channel_config=slack_channel_config,
        expected_receiver_ids=["U123"],
        expected_thread_ts="111.222",
        expected_send_as_ephemeral=True,
        expect_reaction_removal=True,
    )


def test_persona_access_denied_cancels_feedback_reminder() -> None:
    client = MagicMock()
    db_session = MagicMock()

    with (
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.get_session_with_current_tenant",
            return_value=nullcontext(db_session),
        ),
        patch(f"{_HANDLE_REGULAR_ANSWER}.get_user_by_email", return_value=MagicMock()),
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.get_persona_by_id",
            side_effect=ValueError("persona access denied"),
        ),
        patch(f"{_HANDLE_REGULAR_ANSWER}.respond_in_thread_or_channel"),
        patch(f"{_HANDLE_REGULAR_ANSWER}.update_emote_react"),
        patch(f"{_HANDLE_REGULAR_ANSWER}.run_chat_turn"),
    ):
        result = handle_regular_answer(
            message_info=_make_slack_message_info(ChannelType.PUBLIC_CHANNEL),
            slack_channel_config=_make_slack_channel_config(),
            receiver_ids=None,
            client=client,
            channel="C123",
            logger=_mock_logger(),
            feedback_reminder_id="scheduled-reminder",
            should_respond_with_error_msgs=False,
        )

    assert result is False
    client.chat_deleteScheduledMessage.assert_called_once_with(
        channel="U123",
        scheduled_message_id="scheduled-reminder",
    )


@pytest.mark.parametrize("has_mapped_user", [True, False])
def test_private_channel_non_ephemeral_attributes_usage(
    has_mapped_user: bool,
) -> None:
    user = MagicMock() if has_mapped_user else None
    if user is not None:
        user.id = uuid4()
    service_user = MagicMock()
    service_user.id = uuid4()
    usage_user = user or service_user
    anonymous_user = MagicMock()
    client = MagicMock()
    db_session = MagicMock()
    logger = _mock_logger()
    observed_user_ids: list[str | None] = []

    def _run_chat_turn(**_kwargs: object) -> ChatFullResponse:
        observed_user_ids.append(get_current_user_id())
        return ChatFullResponse(
            answer="answer",
            answer_citationless="answer",
            top_documents=[],
            error_msg=None,
            message_id=1,
            citation_info=[],
        )

    with (
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.get_session_with_current_tenant",
            return_value=nullcontext(db_session),
        ),
        patch(f"{_HANDLE_REGULAR_ANSWER}.get_user_by_email", return_value=user),
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.get_or_create_slack_service_account",
            return_value=service_user,
        ) as mock_get_service_account,
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.get_anonymous_user", return_value=anonymous_user
        ),
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.get_persona_by_id",
            return_value=_make_slack_channel_config().persona,
        ) as mock_get_persona_by_id,
        patch(f"{_HANDLE_REGULAR_ANSWER}.rate_limits", side_effect=_identity_decorator),
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.retry_builder", side_effect=_identity_decorator
        ),
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.get_channel_name_from_id",
            return_value=("private-channel", False),
        ),
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.build_slack_response_blocks",
            return_value=[],
        ),
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.run_chat_turn", side_effect=_run_chat_turn
        ) as mock_run_chat_turn,
        patch(f"{_HANDLE_REGULAR_ANSWER}.respond_in_thread_or_channel") as mock_respond,
        patch(f"{_HANDLE_REGULAR_ANSWER}.update_emote_react") as mock_update_react,
    ):
        result = handle_regular_answer(
            message_info=_make_slack_message_info(ChannelType.PRIVATE_CHANNEL),
            slack_channel_config=_make_slack_channel_config(),
            receiver_ids=None,
            client=client,
            channel="C123",
            logger=logger,
            feedback_reminder_id=None,
        )

    assert result is False
    mock_get_persona_by_id.assert_called_once_with(
        persona_id=123,
        user=user or anonymous_user,
        db_session=db_session,
        is_for_edit=False,
    )
    if has_mapped_user:
        mock_get_service_account.assert_not_called()
    else:
        mock_get_service_account.assert_called_once_with(db_session)

    stream_call_kwargs = mock_run_chat_turn.call_args.kwargs
    assert stream_call_kwargs["user"] is anonymous_user
    assert stream_call_kwargs["new_msg_req"].chat_session_id == _SESSION_ID
    assert observed_user_ids == [str(usage_user.id)]
    assert get_current_user_id() is None

    mock_respond.assert_called_once()
    assert mock_respond.call_args.kwargs["receiver_ids"] is None
    mock_update_react.assert_called_once()
    assert mock_update_react.call_args.kwargs["remove"] is True


@pytest.mark.parametrize(
    "has_search_tool,search_available,search_enabled,expected_preferred_id",
    [
        (True, True, True, 77),  # persona has SearchTool and it is usable -> preferred
        (
            True,
            False,
            True,
            None,
        ),  # SearchTool attached but unavailable -> not preferred
        (True, True, False, None),  # SearchTool attached but disabled -> not preferred
        (False, True, True, None),  # persona without SearchTool -> not preferred
    ],
)
@pytest.mark.parametrize(
    "called_tool,search_completed",
    [
        (None, False),
        ("internal_search", True),
        ("internal_search", False),
        ("web_search", True),
    ],
)
def test_search_tool_preferred_only_when_usable(
    has_search_tool: bool,
    search_available: bool,
    search_enabled: bool,
    expected_preferred_id: int | None,
    called_tool: str | None,
    search_completed: bool,
) -> None:
    """Slack answers prefer the persona's usable search tool for the request
    (regression for the #7399 refactor dropping guaranteed retrieval), but
    never for personas without a usable search tool."""
    slack_channel_config = _make_slack_channel_config()
    persona = slack_channel_config.persona
    if has_search_tool:
        search_tool = MagicMock()
        search_tool.id = 77
        search_tool.in_code_tool_id = "SearchTool"
        search_tool.enabled = search_enabled
        persona.tools = [search_tool]

    user = MagicMock()
    user.id = uuid4()

    def _run_chat_turn(**_kwargs: object) -> ChatFullResponse:
        return ChatFullResponse(
            answer="answer",
            answer_citationless="answer",
            top_documents=[],
            error_msg=None,
            message_id=1,
            citation_info=[],
            tool_calls=[
                ToolCallResponse(
                    tool_name=called_tool,
                    tool_arguments={},
                    tool_result="No results",
                    search_docs=[] if search_completed else None,
                )
            ]
            if called_tool
            else [],
        )

    with (
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.get_session_with_current_tenant",
            return_value=nullcontext(MagicMock()),
        ),
        patch(f"{_HANDLE_REGULAR_ANSWER}.get_user_by_email", return_value=user),
        patch(f"{_HANDLE_REGULAR_ANSWER}.get_anonymous_user", return_value=MagicMock()),
        patch(f"{_HANDLE_REGULAR_ANSWER}.get_persona_by_id", return_value=persona),
        patch(f"{_HANDLE_REGULAR_ANSWER}.rate_limits", side_effect=_identity_decorator),
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.retry_builder", side_effect=_identity_decorator
        ),
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.get_channel_name_from_id",
            return_value=("channel", False),
        ),
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.build_slack_response_blocks", return_value=[]
        ) as build_blocks,
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.resolve_channel_references",
            return_value=("Question", [Tag(tag_key="Channel", tag_value="eng")]),
        ),
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.run_chat_turn", side_effect=_run_chat_turn
        ) as mock_run_chat_turn,
        patch(f"{_HANDLE_REGULAR_ANSWER}.SearchTool") as mock_search_tool_cls,
        patch(f"{_HANDLE_REGULAR_ANSWER}.respond_in_thread_or_channel"),
        patch(f"{_HANDLE_REGULAR_ANSWER}.update_emote_react"),
    ):
        mock_search_tool_cls.is_available.return_value = search_available
        mock_search_tool_cls.NAME = "internal_search"
        handle_regular_answer(
            message_info=_make_slack_message_info(ChannelType.IM),
            slack_channel_config=slack_channel_config,
            receiver_ids=None,
            client=MagicMock(),
            channel="C123",
            logger=_mock_logger(),
            feedback_reminder_id=None,
        )

    stream_call_kwargs = mock_run_chat_turn.call_args.kwargs
    tool_options = stream_call_kwargs["new_msg_req"].tool_options
    assert tool_options.preferred == (
        CapabilityEntry(tool_id=expected_preferred_id)
        if expected_preferred_id is not None
        else None
    )

    answer = build_blocks.call_args.kwargs["answer"]
    if called_tool == "internal_search" and search_completed:
        assert answer.answer.startswith("No indexed data found for #eng.")
    else:
        assert answer.answer == "answer"


def test_search_availability_error_takes_the_answer_error_path() -> None:
    """A failed availability check replies with the error and clears the reaction,
    so the caller can cancel the feedback reminder."""
    slack_channel_config = _make_slack_channel_config()
    search_tool = MagicMock()
    search_tool.id = 77
    search_tool.in_code_tool_id = "SearchTool"
    search_tool.enabled = True
    slack_channel_config.persona.tools = [search_tool]
    user = MagicMock()
    user.id = uuid4()

    with (
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.get_session_with_current_tenant",
            return_value=nullcontext(MagicMock()),
        ),
        patch(f"{_HANDLE_REGULAR_ANSWER}.get_user_by_email", return_value=user),
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.get_persona_by_id",
            return_value=slack_channel_config.persona,
        ),
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.get_channel_name_from_id",
            return_value=("channel", False),
        ),
        patch(f"{_HANDLE_REGULAR_ANSWER}.SearchTool") as mock_search_tool_cls,
        patch(f"{_HANDLE_REGULAR_ANSWER}.run_chat_turn") as mock_run_chat_turn,
        patch(f"{_HANDLE_REGULAR_ANSWER}.respond_in_thread_or_channel") as mock_respond,
        patch(f"{_HANDLE_REGULAR_ANSWER}.update_emote_react") as mock_update_react,
    ):
        mock_search_tool_cls.is_available.side_effect = RuntimeError("db down")
        result = handle_regular_answer(
            message_info=_make_slack_message_info(ChannelType.IM),
            slack_channel_config=slack_channel_config,
            receiver_ids=None,
            client=MagicMock(),
            channel="C123",
            logger=_mock_logger(),
            feedback_reminder_id=None,
            should_respond_with_error_msgs=True,
        )

    assert result is True
    mock_run_chat_turn.assert_not_called()
    mock_respond.assert_called_once()
    assert "db down" in mock_respond.call_args.kwargs["text"]
    mock_update_react.assert_called_once()
    assert mock_update_react.call_args.kwargs["remove"] is True


def test_thread_messages_since_last_answer() -> None:
    first = ThreadMessage(message="q1", sender="A")
    answer = ThreadMessage(message="a1", role=MessageType.ASSISTANT)
    later = ThreadMessage(message="side note", sender="B")
    assert thread_messages_since_last_answer([first, answer, later]) == [later]
    assert thread_messages_since_last_answer([first, answer]) == []
    assert thread_messages_since_last_answer([first]) == [first]
