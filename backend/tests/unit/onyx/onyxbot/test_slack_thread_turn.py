from collections.abc import Callable
from unittest.mock import MagicMock

import pytest
from pydantic import TypeAdapter
from slack_sdk.errors import SlackApiError
from slack_sdk.models.blocks import ActionsBlock, ButtonElement

from onyx.chat.models import AnswerStreamPart, ChatBasicResponse
from onyx.onyxbot.slack.answer_view import apply_part
from onyx.onyxbot.slack.blocks import (
    REPLY_TO_ANSWER_TEXT,
    TAGGED_REPLY_TO_ANSWER_TEXT,
    build_tool_approval_blocks,
    build_tool_question_blocks,
)
from onyx.onyxbot.slack.constants import (
    TOOL_APPROVE_FOR_CHAT_ACTION_ID,
    TOOL_APPROVE_ONCE_ACTION_ID,
    TOOL_DENY_ACTION_ID,
    TOOL_QUESTION_OPTION_ACTION_ID,
)
from onyx.onyxbot.slack.delivery import AnswerDelivery
from onyx.onyxbot.slack.models import (
    SlackAnswerView,
    SlackMessageInfo,
    ThreadMessage,
    ThreadTurnContext,
    TurnOutcome,
)
from onyx.onyxbot.slack.thread_turn import run_thread_turn
from onyx.server.query_and_chat.streaming_models import (
    AWAITING_USER,
    AgentResponseDelta,
    CustomToolDelta,
    CustomToolStart,
    ImageGenerationFinal,
    PacketException,
    SearchToolFilterDelta,
    SearchToolStart,
    SectionEnd,
    StreamingError,
    ToolApprovalRequest,
    ToolApprovalResolved,
    ToolQuestionRequest,
    ToolQuestionResolved,
)
from onyx.tools.models import GeneratedImage
from onyx.tools.tool_implementations.question.models import (
    ConnectTarget,
    ToolQuestion,
    ToolQuestionOption,
)
from tests.unit.onyx.onyxbot.slack_turn_fakes import (
    MESSAGE_ID,
    api_calls,
    packet,
    slack_client,
    turn_parts,
)

_THREAD_TS = "1700000000.000100"


def _message_info(**overrides: object) -> SlackMessageInfo:
    fields: dict[str, object] = {
        "thread_messages": [ThreadMessage(message="question?")],
        "channel_to_respond": "C123",
        "msg_to_respond": _THREAD_TS,
        "thread_to_respond": _THREAD_TS,
        "sender_id": "U123",
        "email": "user@test.com",
        "bypass_filters": True,
        "is_slash_command": False,
        "is_bot_dm": False,
    }
    return SlackMessageInfo.model_validate({**fields, **overrides})


def _approval(
    approval_id: str = "a1", can_approve_for_chat: bool = True
) -> ToolApprovalRequest:
    return ToolApprovalRequest(
        approval_id=approval_id,
        tool_call_id="call-1",
        tool_name="send_email",
        display_name="Send Email",
        arguments={"to": "team@example.com"},
        can_approve_for_chat=can_approve_for_chat,
    )


def _question(
    request_id: str = "q1", multi_select: bool = False, count: int = 1
) -> ToolQuestionRequest:
    return ToolQuestionRequest(
        question_request_id=request_id,
        tool_call_id="call-1",
        questions=[
            ToolQuestion(
                id=f"scope{index}",
                header="Scope",
                question="Who should get the email?",
                multi_select=multi_select,
                options=[
                    ToolQuestionOption(label="Team", description="Only the team."),
                    ToolQuestionOption(label="Company", description="Everyone."),
                ],
            )
            for index in range(count)
        ],
    )


def _apply_all(parts: list) -> tuple[SlackAnswerView, list[str]]:
    """The view after `parts`, and each status it showed on the way."""
    view = SlackAnswerView()
    statuses = [view.status for part in parts if apply_part(view, part)]
    return view, statuses


def test_answer_text_and_message_id() -> None:
    view, _ = _apply_all(
        [
            *turn_parts("Hello ", "world"),
            packet(AgentResponseDelta(content="inner"), turn=1, sub=0),
        ]
    )

    assert view.text == "Hello world"
    assert view.message_id == MESSAGE_ID
    assert view.outcome is TurnOutcome.FINISHED


def test_status_shows_the_latest_running_step() -> None:
    _, statuses = _apply_all(
        [
            packet(SearchToolStart(), turn=1),
            packet(SearchToolStart(is_internet_search=True), turn=1, tab=1),
            packet(SectionEnd(), turn=1),
            packet(PacketException(exception=RuntimeError("boom")), turn=1, tab=1),
            packet(CustomToolStart(tool_name="gmail__send", display_name="Gmail")),
            packet(SectionEnd(), turn=4),
        ]
    )

    assert statuses == [
        "is searching…",
        "is searching the web…",
        "is searching the web…",
        "is thinking…",
        "is using Gmail…",
    ]


def test_pending_approvals_leave_when_resolved() -> None:
    view, _ = _apply_all(
        turn_parts(
            before=[
                packet(_approval(), turn=1),
                packet(_approval("a2"), turn=1),
                packet(ToolApprovalResolved(approval_id="a2", outcome="approved")),
            ],
            stop_reason=AWAITING_USER,
        )
    )

    assert view.outcome is TurnOutcome.AWAITING_USER
    assert view.pending_approvals == [_approval()]


def test_turn_files_and_internal_search_results() -> None:
    view, _ = _apply_all(
        [
            packet(SearchToolStart(is_internet_search=True), turn=1),
            packet(SearchToolFilterDelta(), turn=1),
        ]
    )
    assert not view.internal_search_returned

    view, _ = _apply_all(
        [
            packet(SearchToolStart(), turn=1),
            packet(SearchToolFilterDelta(), turn=1),
            packet(
                ImageGenerationFinal(
                    images=[
                        GeneratedImage(file_id="img-1", url="u", revised_prompt="p")
                    ]
                ),
                turn=2,
            ),
        ]
    )
    assert view.internal_search_returned
    assert view.generated_file_ids == ["img-1"]


def test_buffered_tool_error_reads_back() -> None:
    error = packet(PacketException(exception=RuntimeError("boom")), turn=1)

    read_back = TypeAdapter(AnswerStreamPart).validate_json(error.model_dump_json())

    view = SlackAnswerView(open_steps={"1.0.None": "Searching"})
    assert apply_part(view, read_back)
    assert view.open_steps == {}


@pytest.mark.parametrize(
    ("parts", "outcome"),
    [
        ([StreamingError(error="down", error_code="LLM_ERROR")], TurnOutcome.FAILED),
        (turn_parts("partial", stop_reason="timed_out"), TurnOutcome.FAILED),
        (turn_parts("partial", stop_reason="user_cancelled"), TurnOutcome.STOPPED),
    ],
)
def test_turn_outcome(parts: list, outcome: TurnOutcome) -> None:
    view, _ = _apply_all(parts)
    assert view.outcome is outcome


def _buttons(blocks: list) -> list[ButtonElement]:
    return [
        element
        for block in blocks
        if isinstance(block, ActionsBlock)
        for element in block.elements
        if isinstance(element, ButtonElement)
    ]


def test_approval_card_buttons_carry_the_approval_id() -> None:
    buttons = _buttons(build_tool_approval_blocks(_approval("a-123")))

    assert [button.action_id for button in buttons] == [
        TOOL_APPROVE_ONCE_ACTION_ID,
        TOOL_APPROVE_FOR_CHAT_ACTION_ID,
        TOOL_DENY_ACTION_ID,
    ]
    assert {button.value for button in buttons} == {"a-123"}


def test_approval_card_without_chat_approval() -> None:
    buttons = _buttons(
        build_tool_approval_blocks(_approval(can_approve_for_chat=False))
    )
    assert TOOL_APPROVE_FOR_CHAT_ACTION_ID not in [b.action_id for b in buttons]


def test_approval_card_shows_tool_and_arguments() -> None:
    text = str([block.to_dict() for block in build_tool_approval_blocks(_approval())])
    assert "Send Email" in text
    assert "team@example.com" in text


def test_decided_card_has_no_buttons() -> None:
    blocks = build_tool_approval_blocks(_approval(), decided="Approved by <@U123>")

    assert _buttons(blocks) == []
    assert "Approved by <@U123>" in str([block.to_dict() for block in blocks])


def test_long_arguments_are_cut() -> None:
    request = _approval().model_copy(update={"arguments": {"body": "x" * 5000}})
    section = build_tool_approval_blocks(request)[1].to_dict()
    assert len(section["text"]["text"]) < 2000


def _final_answer(text: str) -> Callable[[int], ChatBasicResponse]:
    def answer(message_id: int) -> ChatBasicResponse:
        return ChatBasicResponse(
            answer=text,
            answer_citationless=text,
            top_documents=[],
            citation_info=[],
            message_id=message_id,
            error_msg=None,
        )

    return answer


def _run(
    client: MagicMock,
    parts: list,
    *,
    receiver_ids: list[str] | None = None,
    final_text: str = "The answer.",
    message_info: SlackMessageInfo | None = None,
    channel_conf: dict | None = None,
    rejected_files: list[str] | None = None,
) -> TurnOutcome:
    info = message_info or _message_info()
    context = ThreadTurnContext(
        message_info=info,
        channel_conf=channel_conf,
        drop_docs_only_answer=False,
        show_errors=False,
        rejected_files=rejected_files or [],
    )
    return run_thread_turn(
        iter(parts),
        _final_answer(final_text),
        AnswerDelivery(client, info, thread_ts=_THREAD_TS, receiver_ids=receiver_ids),
        context,
    )


def _search_then_answer() -> list:
    return turn_parts(
        "The ",
        "answer.",
        before=[packet(SearchToolStart(), turn=1), packet(SectionEnd(), turn=1)],
    )


def _without_status(calls: list[str]) -> list[str]:
    return [
        call
        for call in calls
        if call not in ("assistant_threads_setStatus", "agents_sessions_setStatus")
    ]


def test_answer_is_posted_once_at_the_end() -> None:
    client = slack_client()

    outcome = _run(client, _search_then_answer())

    assert outcome is TurnOutcome.FINISHED
    assert _without_status(api_calls(client)) == ["chat_postMessage"]
    posted = client.chat_postMessage.call_args.kwargs
    assert posted["thread_ts"] == _THREAD_TS
    blocks = [block.to_dict() for block in posted["blocks"]]
    answer_block = next(block for block in blocks if "The answer." in str(block))
    assert answer_block["expand"] is True


def test_posted_answer() -> None:
    client = slack_client()

    outcome = _run(client, _search_then_answer(), receiver_ids=["U123"])

    assert outcome is TurnOutcome.FINISHED
    client.chat_postEphemeral.assert_called_once()
    posted = client.chat_postEphemeral.call_args.kwargs
    assert posted["user"] == "U123"
    assert "The answer." in str([block.to_dict() for block in posted["blocks"]])


def test_turn_that_waits_for_approval_posts_its_cards() -> None:
    client = slack_client()
    parts = turn_parts(
        "I will send it.",
        before=[
            packet(CustomToolStart(tool_name="send", display_name="Email"), turn=1),
            packet(_approval("a-1"), turn=1),
        ],
        stop_reason=AWAITING_USER,
    )

    outcome = _run(client, parts)

    assert outcome is TurnOutcome.AWAITING_USER
    posts = [call.kwargs for call in client.chat_postMessage.call_args_list]
    assert [post["thread_ts"] for post in posts] == [_THREAD_TS, _THREAD_TS]
    assert "I will send it." in str([block.to_dict() for block in posts[0]["blocks"]])
    assert {b.value for b in _buttons(posts[1]["blocks"])} == {"a-1"}


def test_posted_turn_that_waits_for_approval() -> None:
    client = slack_client()
    parts = turn_parts(
        before=[packet(_approval("a-1"), turn=1)], stop_reason=AWAITING_USER
    )

    outcome = _run(client, parts, receiver_ids=["U123"])

    assert outcome is TurnOutcome.AWAITING_USER
    posts = [call.kwargs for call in client.chat_postEphemeral.call_args_list]
    assert len(posts) == 2
    assert {b.value for b in _buttons(posts[1]["blocks"])} == {"a-1"}


def test_hidden_failure_posts_nothing() -> None:
    client = slack_client()

    outcome = _run(client, [StreamingError(error="model down", error_code="LLM_ERROR")])

    assert outcome is TurnOutcome.FAILED
    client.chat_postMessage.assert_not_called()


def test_follow_up_to_a_waiting_thread_is_told_to_answer_first() -> None:
    client = slack_client()

    outcome = _run(
        client,
        [
            StreamingError(
                error="Answer the pending requests or questions before you send a message",
                error_code="APPROVAL_PENDING",
            )
        ],
    )

    assert outcome is TurnOutcome.AWAITING_USER
    assert (
        "Answer the pending requests"
        in client.chat_postMessage.call_args.kwargs["text"]
    )


def test_dm_shows_status_while_it_works() -> None:
    client = slack_client()

    _run(client, _search_then_answer(), message_info=_message_info(is_bot_dm=True))

    statuses = [
        call.kwargs["status"]
        for call in client.assistant_threads_setStatus.call_args_list
    ]
    assert statuses == ["is thinking…", "is searching…", "is thinking…", ""]


def test_turn_holds_a_session_that_slack_can_stop_until_it_ends() -> None:
    client = slack_client()

    _run(client, _search_then_answer())

    sessions = [
        call.kwargs["status"]
        for call in client.agents_sessions_setStatus.call_args_list
    ]
    assert sessions == ["processing", "active"]
    assert (
        client.agents_sessions_setStatus.call_args_list[0].kwargs["initiator_user_id"]
        == "U123"
    )
    assert api_calls(client)[-2:] == ["agents_sessions_setStatus", "chat_postMessage"]


def test_unreachable_slack_status_still_posts_the_answer() -> None:
    client = slack_client()
    client.agents_sessions_setStatus.side_effect = TimeoutError("timed out")
    client.assistant_threads_setStatus.side_effect = TimeoutError("timed out")

    outcome = _run(client, _search_then_answer())

    assert outcome is TurnOutcome.FINISHED
    client.chat_postMessage.assert_called_once()
    # A failed session call is not retried for each step.
    assert client.agents_sessions_setStatus.call_count == 1


def test_status_errors_turn_status_off() -> None:
    client = slack_client()
    client.assistant_threads_setStatus.side_effect = SlackApiError(
        "missing scope", response={"ok": False, "error": "missing_scope"}
    )

    outcome = _run(
        client, _search_then_answer(), message_info=_message_info(is_bot_dm=True)
    )

    assert outcome is TurnOutcome.FINISHED
    assert client.assistant_threads_setStatus.call_count == 1
    sessions = [
        call.kwargs["status"]
        for call in client.agents_sessions_setStatus.call_args_list
    ]
    assert sessions == ["processing", "active"]


def test_stopped_turn_posts_nothing() -> None:
    client = slack_client()

    outcome = _run(client, turn_parts("partial", stop_reason="user_cancelled"))

    assert outcome is TurnOutcome.STOPPED
    client.chat_postMessage.assert_not_called()
    assert client.assistant_threads_setStatus.call_args.kwargs["status"] == ""


def test_pending_questions_skip_app_offers_and_leave_when_resolved() -> None:
    offer = _question("offer")
    offer.questions[0].connect = ConnectTarget(integration_id=1, name="Gmail")
    view, _ = _apply_all(
        turn_parts(
            before=[
                packet(_question(), turn=1),
                packet(_question("q2"), turn=1),
                packet(offer, turn=1),
                packet(
                    ToolQuestionResolved(question_request_id="q2", outcome="answered")
                ),
            ],
            stop_reason=AWAITING_USER,
        )
    )

    assert view.outcome is TurnOutcome.AWAITING_USER
    assert view.pending_questions == [_question()]


def test_single_choice_question_gets_a_button_per_option() -> None:
    buttons = _buttons(build_tool_question_blocks(_question("q-9")))

    assert [b.action_id for b in buttons] == [
        f"{TOOL_QUESTION_OPTION_ACTION_ID}:0",
        f"{TOOL_QUESTION_OPTION_ACTION_ID}:1",
    ]
    assert [b.value for b in buttons] == ["q-9:0", "q-9:1"]


@pytest.mark.parametrize(
    "request_",
    [_question(multi_select=True), _question(count=2)],
    ids=["multi-select", "two-questions"],
)
def test_other_questions_are_answered_by_a_reply(
    request_: ToolQuestionRequest,
) -> None:
    blocks = build_tool_question_blocks(request_)

    assert _buttons(blocks) == []
    text = str([block.to_dict() for block in blocks])
    assert REPLY_TO_ANSWER_TEXT in text
    assert "Company" in text


def test_answered_question_card_has_no_buttons() -> None:
    blocks = build_tool_question_blocks(_question(), answered="<@U1> answered: Team")

    assert _buttons(blocks) == []
    assert "<@U1> answered: Team" in str([block.to_dict() for block in blocks])


def test_turn_that_asks_posts_its_question_card() -> None:
    client = slack_client()
    parts = turn_parts(
        before=[packet(_question("q-1"), turn=1)], stop_reason=AWAITING_USER
    )

    outcome = _run(client, parts)

    assert outcome is TurnOutcome.AWAITING_USER
    posts = [call.kwargs for call in client.chat_postMessage.call_args_list]
    assert "Waiting for your answer" in posts[0]["text"]
    assert [b.value for b in _buttons(posts[1]["blocks"])] == ["q-1:0", "q-1:1"]


def test_custom_action_files_are_uploaded() -> None:
    view, _ = _apply_all(
        turn_parts(
            before=[
                packet(
                    CustomToolDelta(
                        tool_name="report", response_type="csv", file_ids=["f-csv"]
                    ),
                    turn=1,
                )
            ]
        )
    )

    assert view.generated_file_ids == ["f-csv"]


def test_rejected_file_notice_survives_the_block_limit() -> None:
    client = slack_client()

    _run(
        client,
        turn_parts("x"),
        final_text="\n\n".join("p" * 2900 for _ in range(60)),
        rejected_files=["broken.pdf"],
    )

    blocks = client.chat_postMessage.call_args.kwargs["blocks"]
    assert len(blocks) == 50
    assert "broken.pdf" in str(blocks[-1].to_dict())


def test_rejected_file_notice_goes_with_the_cards_of_a_wait() -> None:
    client = slack_client()

    _run(
        client,
        turn_parts(before=[packet(_question(), turn=1)], stop_reason=AWAITING_USER),
        rejected_files=["broken.pdf"],
    )

    assert "broken.pdf" in str(
        [
            [block.to_dict() for block in call.kwargs["blocks"]]
            for call in client.chat_postMessage.call_args_list
        ]
    )


def test_question_card_says_to_tag_where_replies_need_a_tag() -> None:
    client = slack_client()

    _run(
        client,
        turn_parts(before=[packet(_question(), turn=1)], stop_reason=AWAITING_USER),
        channel_conf={"require_tag_in_threads": True},
    )

    card = client.chat_postMessage.call_args_list[-1].kwargs["blocks"]
    assert TAGGED_REPLY_TO_ANSWER_TEXT in str([block.to_dict() for block in card])


def test_long_question_splits_into_slack_sized_sections() -> None:
    request = _question()
    request.questions[0].question = "q" * 4000

    sections = [
        block.to_dict()
        for block in build_tool_question_blocks(request)
        if block.to_dict()["type"] == "section"
    ]

    assert len(sections) == 2
    assert all(len(section["text"]["text"]) <= 3000 for section in sections)
