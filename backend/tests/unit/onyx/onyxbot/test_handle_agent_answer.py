"""The agent bot's answer to one Slack message, with a mocked chat turn."""

import threading
from collections.abc import Iterator
from contextlib import nullcontext
from typing import Any
from unittest.mock import DEFAULT, MagicMock, patch
from uuid import UUID

import pytest

from onyx.chat.models import AnswerStreamPart
from onyx.configs.constants import MessageType
from onyx.context.search.models import Tag
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.onyxbot.slack.handlers.handle_agent_answer import (
    SLACK_PERSONA_ACCESS_DENIED_MESSAGE,
    _earlier_messages,
    _remember_once_saved,
    build_turn_message,
    handle_agent_answer,
)
from onyx.onyxbot.slack.models import SlackFile, SlackMessageInfo, ThreadMessage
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
from onyx.utils.threadpool_concurrency import start_thread_with_context
from shared_configs.contextvars import get_current_user_id
from tests.unit.onyx.onyxbot.slack_turn_fakes import (
    chat_outcome,
    message_info,
    packet,
    posted_text,
    turn_parts,
)

_HANDLER = "onyx.onyxbot.slack.handlers.handle_agent_answer"
_SETUP = "onyx.onyxbot.slack.handlers.handle_regular_answer"
_CHAT_TURN = "onyx.onyxbot.slack.thread_turn.handle_stream_message_objects"
_SESSION_ID = UUID("00000000-0000-0000-0000-00000000abcd")
_ANONYMOUS = MagicMock(id="anonymous")
_SERVICE_ACCOUNT = MagicMock(id="service-account")


class _Answer:
    """One answer of the bot: what it asked the chat, and what it posted."""

    def __init__(
        self,
        info: SlackMessageInfo,
        answer: str = "answer",
        before: list[AnswerStreamPart] | None = None,
        user: MagicMock | None = None,
        tools: list[MagicMock] | None = None,
        tags: list[Tag] | None = None,
        get_persona_by_id: MagicMock | None = None,
        search_available: bool = True,
        **handler_mocks: Any,
    ) -> None:
        self.turns: list[dict[str, Any]] = []
        self.usage_user_ids: list[str | None] = []
        self.client = MagicMock()
        persona = MagicMock(id=123, document_sets=[], tools=tools or [])
        config = MagicMock(persona_id=123, channel_config={"channel_name": "general"})

        def turn(**kwargs: Any) -> Iterator[AnswerStreamPart]:
            self.turns.append(kwargs)
            self.usage_user_ids.append(get_current_user_id())
            kwargs["response_future"].set_result(chat_outcome(answer))
            yield from turn_parts(answer, before=before)

        mocks: dict[str, Any] = {
            "get_session_with_current_tenant": lambda: nullcontext(MagicMock()),
            "get_anonymous_user": MagicMock(return_value=_ANONYMOUS),
            "get_channel_name_from_id": MagicMock(return_value=("general", False)),
            "check_token_rate_limits": DEFAULT,
            "store_message_files": MagicMock(return_value=([], [])),
            "_resolve_chat_session": MagicMock(return_value=(_SESSION_ID, True)),
            "wait_until_session_idle": DEFAULT,
            "remember_bot_thread": DEFAULT,
            "remember_seen_message": DEFAULT,
            **handler_mocks,
        }
        setup_mocks: dict[str, Any] = {
            "get_session_with_current_tenant": lambda: nullcontext(MagicMock()),
            "get_user_by_email": MagicMock(return_value=user),
            "get_anonymous_user": MagicMock(return_value=_ANONYMOUS),
            "get_or_create_slack_service_account": MagicMock(
                return_value=_SERVICE_ACCOUNT
            ),
            "get_persona_by_id": get_persona_by_id or MagicMock(return_value=persona),
            "SearchTool": MagicMock(
                is_available=MagicMock(return_value=search_available)
            ),
        }
        if tags:
            mocks["resolve_channel_references"] = MagicMock(
                return_value=("Question", tags)
            )
        with (
            patch.multiple(_HANDLER, **mocks) as patched,
            patch.multiple(_SETUP, **setup_mocks),
            patch(_CHAT_TURN, side_effect=turn),
        ):
            self.failed = handle_agent_answer(
                message_info=info,
                slack_channel_config=config,
                receiver_ids=None,
                client=self.client,
                channel="C123",
                logger=MagicMock(),
                should_respond_with_error_msgs=True,
            )
        self.patched = patched

    @property
    def message(self) -> str:
        return self.turns[0]["new_msg_req"].message


@pytest.mark.parametrize(
    ("overrides", "private"),
    [
        pytest.param({}, True, id="channel"),
        pytest.param({"sender_id": None}, False, id="unknown-sender"),
        pytest.param({"is_bot_dm": True}, False, id="dm"),
    ],
)
def test_no_access_to_the_agent(overrides: dict[str, Any], private: bool) -> None:
    result = _Answer(
        message_info(**overrides),
        get_persona_by_id=MagicMock(side_effect=ValueError("no access")),
    )

    assert not result.failed
    assert result.turns == []
    post = (
        result.client.chat_postEphemeral if private else result.client.chat_postMessage
    )
    assert post.call_args.kwargs["text"] == SLACK_PERSONA_ACCESS_DENIED_MESSAGE


def test_over_budget_reply_replaces_the_answer() -> None:
    error = OnyxError(OnyxErrorCode.RATE_LIMITED, "Budget reached")
    result = _Answer(
        message_info(), check_token_rate_limits=MagicMock(side_effect=error)
    )

    assert not result.failed
    assert result.turns == []
    assert result.client.chat_postMessage.call_args.kwargs["text"] == "Budget reached"


@pytest.mark.parametrize("user", [MagicMock(id="asker"), None])
def test_channel_answer_is_anonymous_but_charged_to_the_asker(
    user: MagicMock | None,
) -> None:
    result = _Answer(message_info(), user=user)

    assert result.turns[0]["user"] is _ANONYMOUS
    assert result.turns[0]["new_msg_req"].chat_session_id == _SESSION_ID
    assert result.usage_user_ids == [(user or _SERVICE_ACCOUNT).id]
    assert get_current_user_id() is None
    result.client.chat_postEphemeral.assert_not_called()
    assert "answer" in posted_text(result.client)


@pytest.mark.parametrize(
    ("enabled", "available", "preferred"),
    [(True, True, 77), (True, False, None), (False, True, None)],
)
def test_usable_search_tool_is_preferred(
    enabled: bool, available: bool, preferred: int | None
) -> None:
    tool = MagicMock(id=77, in_code_tool_id="SearchTool", enabled=enabled)
    result = _Answer(message_info(), tools=[tool], search_available=available)

    chosen = result.turns[0]["new_msg_req"].tool_options.preferred
    assert (chosen.tool_id if chosen else None) == preferred


@pytest.mark.parametrize(
    ("web", "completed", "replaced"),
    [(False, True, True), (False, False, False), (True, True, False)],
)
def test_empty_search_of_a_named_channel_replaces_the_answer(
    web: bool, completed: bool, replaced: bool
) -> None:
    steps: list[AnswerStreamPart] = [
        packet(SearchToolStart(is_internet_search=web), turn=1),
        *([packet(SearchToolFilterDelta(), turn=1)] if completed else []),
        packet(SectionEnd(), turn=1),
    ]
    result = _Answer(
        message_info(), before=steps, tags=[Tag(tag_key="Channel", tag_value="eng")]
    )

    posted = posted_text(result.client)
    assert ("No indexed data found for #eng." in posted) is replaced


def test_error_before_the_turn_is_posted_as_a_failure() -> None:
    result = _Answer(
        message_info(),
        store_message_files=MagicMock(side_effect=RuntimeError("db down")),
    )

    assert result.failed
    assert result.turns == []
    assert "db down" in result.client.chat_postMessage.call_args.kwargs["text"]


@pytest.mark.parametrize(
    ("untagged", "answer", "posts"),
    [(True, NO_REPLY, False), (True, "answer", True), (False, "answer", True)],
)
def test_untagged_thread_message_may_get_no_reply(
    untagged: bool, answer: str, posts: bool
) -> None:
    result = _Answer(message_info(is_thread_follow_up=untagged), answer)

    instruction = result.turns[0]["additional_context"]
    assert (instruction == UNTAGGED_MESSAGE_INSTRUCTION) is untagged
    assert result.client.chat_postMessage.called is posts


def test_files_without_text_are_the_question() -> None:
    info = message_info(
        thread_messages=[ThreadMessage(message="", sender="User")],
        files=[SlackFile(id="F1")],
    )
    assert _Answer(info).message == f"User: {FILES_WITHOUT_TEXT}"


def test_the_seen_mark_is_the_message_the_turn_took_in() -> None:
    """ "Generate Full Answer" answers a standard answer's message but takes the
    newest question of the thread."""
    question = ThreadMessage(message="a newer question?", ts="333.444")
    result = _Answer(message_info(thread_messages=[question]))

    result.patched["remember_seen_message"].assert_called_once_with(
        _SESSION_ID, "333.444"
    )


def test_a_refused_message_is_not_seen() -> None:
    refused = StreamingError(error="Answer first", error_code="APPROVAL_PENDING")
    with patch(f"{_HANDLER}.remember_seen_message") as remember:
        list(_remember_once_saved(iter([refused]), _SESSION_ID, "5.5"))
    remember.assert_not_called()


def test_turn_message_names_the_sender_and_carries_the_earlier_thread() -> None:
    earlier = [
        ThreadMessage(message="checkout 502s", sender="Alice"),
        ThreadMessage(message="an older answer", role=MessageType.ASSISTANT),
    ]
    message = ThreadMessage(message="what changed?", sender="Bob")

    assert build_turn_message(message, [], None, name_sender=False) == "what changed?"
    assert build_turn_message(message, earlier, "ops", name_sender=True) == (
        "Earlier messages in this Slack thread in #ops:\n"
        "Alice: checkout 502s\n"
        "AI: an older answer\n\n"
        "Bob: what changed?"
    )


def test_a_continued_session_gets_only_the_messages_it_has_not_seen() -> None:
    question = ThreadMessage(message="what failed?", ts="1.000100")
    answer = ThreadMessage(message="it", role=MessageType.ASSISTANT, ts="2.000100")
    side_note = ThreadMessage(message="the 2pm one", ts="3.5")
    history = [question, answer, side_note]

    assert _earlier_messages(history, True, None) == history
    # No mark: the whole thread goes again rather than lose a message.
    assert _earlier_messages(history, False, None) == history
    assert _earlier_messages(history, False, "1.000100") == [side_note]
    assert _earlier_messages(history, False, "3.5") == []


def test_messages_in_one_thread_take_turns() -> None:
    second_ran = threading.Event()

    def second() -> None:
        with one_turn_per_thread("C1", "1.0"):
            second_ran.set()

    with one_turn_per_thread("C1", "1.0"):
        # The lock is per tenant, so the thread keeps this one's tenant.
        waiter = start_thread_with_context(second)
        with one_turn_per_thread("C1", "2.0"):
            assert not second_ran.wait(timeout=0.2)
    waiter.join(timeout=5)
    assert second_ran.is_set()
