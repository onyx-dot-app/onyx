"""Slack answer handling: references, access checks, and usage attribution."""

import threading
from collections.abc import Callable, Generator, Iterator
from contextlib import nullcontext
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from slack_sdk.errors import SlackApiError

from onyx.chat.models import AnswerStreamPart
from onyx.configs.constants import MessageType
from onyx.context.search.models import Tag
from onyx.onyxbot.slack.constants import SLACK_CHANNEL_REF_PATTERN
from onyx.onyxbot.slack.handlers.handle_regular_answer import (
    SLACK_PERSONA_ACCESS_DENIED_MESSAGE,
    _earlier_messages,
    _remember_once_saved,
    build_turn_message,
    handle_regular_answer,
    resolve_channel_references,
)
from onyx.onyxbot.slack.models import (
    ChannelType,
    SlackContext,
    SlackFile,
    SlackMessageInfo,
    ThreadMessage,
)
from onyx.onyxbot.slack.thread_turn import one_turn_per_thread
from onyx.prompts.slack_bot import (
    FILES_WITHOUT_TEXT,
    NO_REPLY,
    UNTAGGED_MESSAGE_INSTRUCTION,
)
from onyx.server.query_and_chat.streaming_models import (
    SearchToolFilterDelta,
    SearchToolStart,
    SectionEnd,
    StreamingError,
)
from onyx.tools.models import CapabilityEntry
from shared_configs.contextvars import get_current_user_id
from tests.unit.onyx.onyxbot.slack_turn_fakes import chat_outcome, packet, turn_parts

_HANDLE_REGULAR_ANSWER = "onyx.onyxbot.slack.handlers.handle_regular_answer"
_CHAT_TURN = "onyx.onyxbot.slack.thread_turn.handle_stream_message_objects"


@pytest.fixture(autouse=True)
def _no_token_budgets() -> Generator[None, None, None]:
    """Budget enforcement reads the DB; it is covered in
    tests/external_dependency_unit/server/test_llm_entrypoint_budgets.py."""
    with patch(f"{_HANDLE_REGULAR_ANSWER}.check_token_rate_limits"):
        yield


_SESSION_ID = UUID("00000000-0000-0000-0000-00000000abcd")


@pytest.fixture(autouse=True)
def _mock_session_resolution() -> Generator[MagicMock, None, None]:
    with (
        patch(
            f"{_HANDLE_REGULAR_ANSWER}._resolve_chat_session",
            return_value=(_SESSION_ID, True),
        ) as mock_resolve,
        patch(f"{_HANDLE_REGULAR_ANSWER}.wait_until_session_idle"),
        patch(f"{_HANDLE_REGULAR_ANSWER}.remember_bot_thread"),
        patch(f"{_HANDLE_REGULAR_ANSWER}.remember_seen_message"),
        patch(f"{_HANDLE_REGULAR_ANSWER}.seen_message_ts", return_value=None),
    ):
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


def _fake_chat_turn(
    answer: str = "answer",
    before: list[AnswerStreamPart] | None = None,
    on_start: Callable[[dict[str, Any]], None] | None = None,
) -> Callable[..., Iterator[AnswerStreamPart]]:

    def _turn(**kwargs: Any) -> Iterator[AnswerStreamPart]:
        if on_start is not None:
            on_start(kwargs)
        kwargs["response_future"].set_result(chat_outcome(answer))
        yield from turn_parts(answer, before=before)

    return _turn


def _posted_text(client: MagicMock) -> str:
    return str(
        [
            block.to_dict()
            for call in client.chat_postMessage.call_args_list
            for block in call.kwargs.get("blocks") or []
        ]
    )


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
    slack_channel_config.channel_config = {
        "channel_name": "general",
        "is_ephemeral": is_ephemeral,
    }
    return slack_channel_config


def _assert_access_denied_response(
    message_info: SlackMessageInfo,
    slack_channel_config: MagicMock,
    expected_receiver_ids: list[str] | None,
    expected_thread_ts: str | None,
    expected_send_as_ephemeral: bool,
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
        patch(_CHAT_TURN) as mock_chat_turn,
    ):
        result = handle_regular_answer(
            message_info=message_info,
            slack_channel_config=slack_channel_config,
            receiver_ids=None,
            client=client,
            channel="C123",
            logger=logger,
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
    mock_chat_turn.assert_not_called()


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
    turn_calls: list[dict[str, Any]] = []
    observed_user_ids: list[str | None] = []

    def _on_start(kwargs: dict[str, Any]) -> None:
        turn_calls.append(kwargs)
        observed_user_ids.append(get_current_user_id())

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
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.get_channel_name_from_id",
            return_value=("private-channel", False),
        ),
        patch(_CHAT_TURN, side_effect=_fake_chat_turn(on_start=_on_start)),
    ):
        result = handle_regular_answer(
            message_info=_make_slack_message_info(ChannelType.PRIVATE_CHANNEL),
            slack_channel_config=_make_slack_channel_config(),
            receiver_ids=None,
            client=client,
            channel="C123",
            logger=_mock_logger(),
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

    assert turn_calls[0]["user"] is anonymous_user
    assert turn_calls[0]["new_msg_req"].chat_session_id == _SESSION_ID
    assert observed_user_ids == [str(usage_user.id)]
    assert get_current_user_id() is None

    client.chat_postMessage.assert_called_once()
    client.chat_postEphemeral.assert_not_called()
    assert "answer" in _posted_text(client)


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
    turn_calls: list[dict[str, Any]] = []
    search_packets = (
        [
            packet(
                SearchToolStart(is_internet_search=called_tool == "web_search"), turn=1
            ),
            *([packet(SearchToolFilterDelta(), turn=1)] if search_completed else []),
            packet(SectionEnd(), turn=1),
        ]
        if called_tool
        else []
    )
    client = MagicMock()

    with (
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.get_session_with_current_tenant",
            return_value=nullcontext(MagicMock()),
        ),
        patch(f"{_HANDLE_REGULAR_ANSWER}.get_user_by_email", return_value=user),
        patch(f"{_HANDLE_REGULAR_ANSWER}.get_anonymous_user", return_value=MagicMock()),
        patch(f"{_HANDLE_REGULAR_ANSWER}.get_persona_by_id", return_value=persona),
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.get_channel_name_from_id",
            return_value=("channel", False),
        ),
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.resolve_channel_references",
            return_value=("Question", [Tag(tag_key="Channel", tag_value="eng")]),
        ),
        patch(
            _CHAT_TURN,
            side_effect=_fake_chat_turn(
                before=search_packets, on_start=turn_calls.append
            ),
        ),
        patch(f"{_HANDLE_REGULAR_ANSWER}.SearchTool") as mock_search_tool_cls,
    ):
        mock_search_tool_cls.is_available.return_value = search_available
        handle_regular_answer(
            message_info=_make_slack_message_info(ChannelType.IM),
            slack_channel_config=slack_channel_config,
            receiver_ids=None,
            client=client,
            channel="C123",
            logger=_mock_logger(),
        )

    tool_options = turn_calls[0]["new_msg_req"].tool_options
    assert tool_options.preferred == (
        CapabilityEntry(tool_id=expected_preferred_id)
        if expected_preferred_id is not None
        else None
    )

    posted = _posted_text(client)
    if called_tool == "internal_search" and search_completed:
        assert "No indexed data found for #eng." in posted
    else:
        assert "No indexed data found" not in posted
        assert "answer" in posted


def test_search_availability_error_takes_the_answer_error_path() -> None:
    """A failed availability check replies with the error, so the caller can
    report the failure."""
    slack_channel_config = _make_slack_channel_config()
    search_tool = MagicMock()
    search_tool.id = 77
    search_tool.in_code_tool_id = "SearchTool"
    search_tool.enabled = True
    slack_channel_config.persona.tools = [search_tool]
    user = MagicMock()
    user.id = uuid4()
    client = MagicMock()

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
        patch(_CHAT_TURN) as mock_chat_turn,
    ):
        mock_search_tool_cls.is_available.side_effect = RuntimeError("db down")
        result = handle_regular_answer(
            message_info=_make_slack_message_info(ChannelType.IM),
            slack_channel_config=slack_channel_config,
            receiver_ids=None,
            client=client,
            channel="C123",
            logger=_mock_logger(),
            should_respond_with_error_msgs=True,
        )

    assert result is True
    mock_chat_turn.assert_not_called()
    client.chat_postMessage.assert_called_once()
    assert "db down" in client.chat_postMessage.call_args.kwargs["text"]


def test_each_thread_message_is_its_own_named_user_message() -> None:
    message = ThreadMessage(message="started after the deploy", sender="Bob")
    assert (
        build_turn_message(message, [], "ops", name_sender=True)
        == "Bob: started after the deploy"
    )
    assert (
        build_turn_message(message, [], None, name_sender=False)
        == "started after the deploy"
    )


def test_first_turn_carries_the_earlier_thread() -> None:
    earlier = [
        ThreadMessage(message="checkout 502s", sender="Alice"),
        ThreadMessage(message="an older answer", role=MessageType.ASSISTANT),
    ]
    message = ThreadMessage(message="what changed?", sender="Bob")

    assert build_turn_message(message, earlier, "ops", name_sender=True) == (
        "Earlier messages in this Slack thread in #ops:\n"
        "Alice: checkout 502s\n"
        "AI: an older answer\n\n"
        "Bob: what changed?"
    )


def _answer_in_channel(
    message_info: SlackMessageInfo, answer: str = "answer"
) -> tuple[dict[str, Any], MagicMock]:
    """Run one public-channel answer. Returns the chat turn's arguments and
    the Slack client."""
    turn_calls: list[dict[str, Any]] = []
    client = MagicMock()
    with (
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.get_session_with_current_tenant",
            return_value=nullcontext(MagicMock()),
        ),
        patch(f"{_HANDLE_REGULAR_ANSWER}.get_user_by_email", return_value=None),
        patch(f"{_HANDLE_REGULAR_ANSWER}.get_anonymous_user", return_value=MagicMock()),
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.get_persona_by_id",
            return_value=_make_slack_channel_config().persona,
        ),
        patch(f"{_HANDLE_REGULAR_ANSWER}.get_or_create_slack_service_account"),
        patch(
            f"{_HANDLE_REGULAR_ANSWER}.get_channel_name_from_id",
            return_value=("general", False),
        ),
        patch(f"{_HANDLE_REGULAR_ANSWER}.store_message_files", return_value=([], [])),
        patch(
            _CHAT_TURN,
            side_effect=_fake_chat_turn(answer=answer, on_start=turn_calls.append),
        ),
    ):
        handle_regular_answer(
            message_info=message_info,
            slack_channel_config=_make_slack_channel_config(),
            receiver_ids=None,
            client=client,
            channel="C123",
            logger=_mock_logger(),
        )
    return turn_calls[0], client


@pytest.mark.parametrize(
    ("is_thread_follow_up", "answer", "posts"),
    [
        pytest.param(True, NO_REPLY, False, id="untagged-not-for-the-bot"),
        pytest.param(True, "answer", True, id="untagged-for-the-bot"),
        pytest.param(False, "answer", True, id="tagged"),
    ],
)
def test_untagged_thread_message_may_get_no_reply(
    is_thread_follow_up: bool, answer: str, posts: bool
) -> None:
    message_info = _make_slack_message_info(ChannelType.PUBLIC_CHANNEL)
    message_info.is_thread_follow_up = is_thread_follow_up

    turn, client = _answer_in_channel(message_info, answer)

    assert turn["new_msg_req"].message == "User: answer this?"
    assert (turn["additional_context"] == UNTAGGED_MESSAGE_INSTRUCTION) is (
        is_thread_follow_up
    )
    assert client.chat_postMessage.called is posts


def test_files_without_text_are_the_question() -> None:
    message_info = _make_slack_message_info(ChannelType.PUBLIC_CHANNEL)
    message_info.thread_messages = [ThreadMessage(message="", sender="User")]
    message_info.files = [SlackFile(id="F1", name="screenshot.png")]

    turn, _ = _answer_in_channel(message_info)

    assert turn["new_msg_req"].message == f"User: {FILES_WITHOUT_TEXT}"


def test_messages_in_one_thread_take_turns_in_order() -> None:
    entered = threading.Event()
    release = threading.Event()
    order: list[str] = []

    def first() -> None:
        with one_turn_per_thread("C1", "1.0"):
            order.append("first starts")
            entered.set()
            release.wait(timeout=5)
            order.append("first ends")

    def second() -> None:
        with one_turn_per_thread("C1", "1.0"):
            order.append("second starts")

    first_thread = threading.Thread(target=first)
    first_thread.start()
    assert entered.wait(timeout=5)
    second_thread = threading.Thread(target=second)
    second_thread.start()
    with one_turn_per_thread("C1", "2.0"):
        order.append("other thread runs")
    release.set()
    first_thread.join(timeout=5)
    second_thread.join(timeout=5)

    assert order == [
        "first starts",
        "other thread runs",
        "first ends",
        "second starts",
    ]


def test_a_continued_session_gets_only_the_messages_it_has_not_seen() -> None:
    question = ThreadMessage(message="what failed?", sender="Ann", ts="1.000100")
    answer = ThreadMessage(
        message="the deploy", role=MessageType.ASSISTANT, ts="2.000100"
    )
    side_note = ThreadMessage(message="it was the 2pm one", sender="Bob", ts="3.5")
    history = [question, answer, side_note]

    assert _earlier_messages(history, True, None) == history
    # A first turn that failed before saving, or an expired mark: the whole
    # thread goes again rather than lose a message.
    assert _earlier_messages(history, False, None) == history
    # The bot's answer is already in the session.
    assert _earlier_messages(history, False, "1.000100") == [side_note]
    assert _earlier_messages(history, False, "3.5") == []


def test_a_message_counts_as_seen_only_once_the_chat_saved_it() -> None:
    session_id = UUID("00000000-0000-0000-0000-0000000000aa")
    refused = [
        StreamingError(
            error="Answer the pending requests", error_code="APPROVAL_PENDING"
        )
    ]
    with patch(f"{_HANDLE_REGULAR_ANSWER}.remember_seen_message") as remember:
        list(_remember_once_saved(iter(refused), session_id, "5.5"))
        remember.assert_not_called()

        list(_remember_once_saved(iter(turn_parts("ok")), session_id, "5.5"))
        remember.assert_called_once_with(session_id, "5.5")


def test_the_seen_mark_is_the_message_the_turn_took_in() -> None:
    """ "Generate Full Answer" answers a standard answer's message but takes the
    newest question of the thread: that question's ts is the one seen."""
    message_info = _make_slack_message_info(ChannelType.PUBLIC_CHANNEL)
    message_info.thread_messages = [
        ThreadMessage(message="a newer question?", sender="User", ts="333.444")
    ]
    with patch(f"{_HANDLE_REGULAR_ANSWER}.remember_seen_message") as remember:
        _answer_in_channel(message_info)

    remember.assert_called_once_with(_SESSION_ID, "333.444")
