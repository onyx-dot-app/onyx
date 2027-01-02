"""One turn's stream becomes a Slack status, cards and one posted answer."""

from typing import Any
from unittest.mock import MagicMock

import pytest
from pydantic import TypeAdapter
from slack_sdk.errors import SlackApiError
from slack_sdk.models.blocks import ActionsBlock, Block

from onyx.chat.models import AnswerStreamPart, ChatBasicResponse
from onyx.onyxbot.slack.answer_view import apply_part
from onyx.onyxbot.slack.blocks import (
    REPLY_TO_ANSWER_TEXT,
    TAGGED_REPLY_TO_ANSWER_TEXT,
    build_tool_approval_blocks,
    build_tool_question_blocks,
)
from onyx.onyxbot.slack.delivery import AnswerDelivery
from onyx.onyxbot.slack.models import SlackAnswerView, ThreadTurnContext, TurnOutcome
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
    THREAD_TS,
    message_info,
    packet,
    posted_text,
    slack_client,
    turn_parts,
)

_SEARCH: list[AnswerStreamPart] = [
    packet(SearchToolStart(), turn=1),
    packet(SearchToolFilterDelta(), turn=1),
    packet(SectionEnd(), turn=1),
]
_TOOL_ERROR = packet(PacketException(exception=RuntimeError("boom")), turn=1, tab=1)


def _approval(
    approval_id: str = "a1", can_approve_for_chat: bool = True, body: str = "Hi"
) -> ToolApprovalRequest:
    return ToolApprovalRequest(
        approval_id=approval_id,
        tool_call_id="call-1",
        tool_name="send_email",
        display_name="Send Email",
        arguments={"body": body},
        can_approve_for_chat=can_approve_for_chat,
    )


def _question(
    request_id: str = "q1",
    multi_select: bool = False,
    count: int = 1,
    text: str = "Who should get the email?",
    connect: ConnectTarget | None = None,
) -> ToolQuestionRequest:
    return ToolQuestionRequest(
        question_request_id=request_id,
        tool_call_id="call-1",
        questions=[
            ToolQuestion(
                id=f"scope{index}",
                header="Scope",
                question=text,
                multi_select=multi_select,
                connect=connect,
                options=[
                    ToolQuestionOption(label="Team", description="Only the team."),
                    ToolQuestionOption(label="Company", description="Everyone."),
                ],
            )
            for index in range(count)
        ],
    )


def _view(parts: list[AnswerStreamPart]) -> SlackAnswerView:
    view = SlackAnswerView()
    for part in parts:
        apply_part(view, part)
    return view


def _button_values(blocks: list[Block]) -> list[str]:
    return [
        element["value"]
        for block in blocks
        if isinstance(block, ActionsBlock)
        for element in block.to_dict()["elements"]
    ]


def _run(
    client: MagicMock,
    parts: list[AnswerStreamPart],
    final_text: str = "The answer.",
    receiver_ids: list[str] | None = None,
    **context: Any,
) -> TurnOutcome:
    info = message_info()
    return run_thread_turn(
        iter(parts),
        lambda message_id: ChatBasicResponse(
            answer=final_text,
            answer_citationless=final_text,
            top_documents=[],
            citation_info=[],
            message_id=message_id,
            error_msg=None,
        ),
        AnswerDelivery(client, info, thread_ts=THREAD_TS, receiver_ids=receiver_ids),
        ThreadTurnContext.model_validate(
            {
                "message_info": info,
                "channel_conf": None,
                "drop_docs_only_answer": False,
                "show_errors": False,
                **context,
            }
        ),
    )


def _statuses(method: MagicMock) -> list[str]:
    return [call.kwargs["status"] for call in method.call_args_list]


def test_view_collects_the_answer_and_its_files() -> None:
    image = GeneratedImage(file_id="img-1", url="u", revised_prompt="p")
    view = _view(
        turn_parts(
            "Hello ",
            "world",
            before=[
                *_SEARCH,
                packet(AgentResponseDelta(content="a subagent's text"), turn=1, sub=0),
                packet(ImageGenerationFinal(images=[image]), turn=2),
                packet(
                    CustomToolDelta(
                        tool_name="report", response_type="csv", file_ids=["f-csv"]
                    ),
                    turn=3,
                ),
            ],
        )
    )

    assert (view.text, view.message_id) == ("Hello world", MESSAGE_ID)
    assert view.outcome is TurnOutcome.FINISHED
    assert view.internal_search_returned
    assert view.generated_file_ids == ["img-1", "f-csv"]


def test_status_is_the_latest_running_step() -> None:
    view = SlackAnswerView()
    # The stream buffer stores a tool error without its exception.
    stored_error = TypeAdapter(AnswerStreamPart).validate_json(
        _TOOL_ERROR.model_dump_json()
    )
    steps = [
        packet(SearchToolStart(), turn=1),
        packet(SearchToolStart(is_internet_search=True), turn=1, tab=1),
        packet(SectionEnd(), turn=1),
        stored_error,
        packet(CustomToolStart(tool_name="gmail__send", display_name="Gmail")),
        packet(SectionEnd(), turn=4),
    ]

    assert [view.status for part in steps if apply_part(view, part)] == [
        "is searching…",
        "is searching the web…",
        "is searching the web…",
        "is thinking…",
        "is using Gmail…",
    ]


def test_only_open_requests_wait_and_app_offers_are_skipped() -> None:
    offer = _question("offer", connect=ConnectTarget(integration_id=1, name="Gmail"))
    view = _view(
        turn_parts(
            before=[
                packet(_approval()),
                packet(_approval("a2")),
                packet(ToolApprovalResolved(approval_id="a2", outcome="approved")),
                packet(_question()),
                packet(_question("q2")),
                packet(
                    ToolQuestionResolved(question_request_id="q2", outcome="answered")
                ),
                packet(offer),
            ],
            stop_reason=AWAITING_USER,
        )
    )

    assert view.outcome is TurnOutcome.AWAITING_USER
    assert view.pending_approvals == [_approval()]
    assert view.pending_questions == [_question()]


def test_approval_card() -> None:
    card = build_tool_approval_blocks(_approval("a-9", body="x" * 5000))
    assert _button_values(card) == ["a-9"] * 3
    assert "Send Email" in str(card[0].to_dict())
    assert len(card[1].to_dict()["text"]["text"]) < 2000

    once_only = build_tool_approval_blocks(_approval(can_approve_for_chat=False))
    assert "Approve for this chat" not in str([b.to_dict() for b in once_only])

    decided = build_tool_approval_blocks(_approval(), decided="Approved by <@U1>")
    assert _button_values(decided) == []
    assert "Approved by <@U1>" in str(decided[-1].to_dict())


@pytest.mark.parametrize(
    ("request_", "buttons"),
    [
        (_question("q-9"), ["q-9:0", "q-9:1"]),
        (_question(multi_select=True), []),
        (_question(count=2), []),
    ],
    ids=["single-choice", "multi-select", "two-questions"],
)
def test_question_card(request_: ToolQuestionRequest, buttons: list[str]) -> None:
    card = build_tool_question_blocks(request_)
    assert _button_values(card) == buttons
    assert "Company" in str(card[0].to_dict())
    assert REPLY_TO_ANSWER_TEXT in str(card[-1].to_dict())

    answered = build_tool_question_blocks(request_, answered="<@U1> answered: Team")
    assert _button_values(answered) == []
    assert "<@U1> answered: Team" in str(answered[-1].to_dict())


def test_long_question_splits_into_slack_sized_sections() -> None:
    card = [b.to_dict() for b in build_tool_question_blocks(_question(text="q" * 4000))]
    lengths = [len(b["text"]["text"]) for b in card if b["type"] == "section"]
    assert len(lengths) == 2
    assert max(lengths) <= 3000


@pytest.mark.parametrize("receiver_ids", [None, ["U123"]], ids=["public", "private"])
def test_answer_is_one_post_after_the_status_ends(
    receiver_ids: list[str] | None,
) -> None:
    client = slack_client()

    outcome = _run(
        client, turn_parts("The ", before=_SEARCH), receiver_ids=receiver_ids
    )

    assert outcome is TurnOutcome.FINISHED
    post = client.chat_postEphemeral if receiver_ids else client.chat_postMessage
    post.assert_called_once()
    assert post.call_args.kwargs["thread_ts"] == THREAD_TS
    assert "The answer." in posted_text(client)
    assert "'expand': True" in posted_text(client)
    assert _statuses(client.assistant_threads_setStatus) == [
        "is thinking…",
        "is searching…",
        "is thinking…",
        "",
    ]
    # A session in "processing" is what shows Slack's Stop button.
    sessions = client.agents_sessions_setStatus
    assert _statuses(sessions) == ["processing", "active"]
    assert sessions.call_args_list[0].kwargs["initiator_user_id"] == "U123"
    assert [name for name, *_ in client.method_calls][-2] == "agents_sessions_setStatus"


@pytest.mark.parametrize(
    "error",
    [
        TimeoutError("timed out"),
        SlackApiError("missing scope", response={"error": "missing_scope"}),
    ],
)
def test_a_failed_status_call_is_not_repeated(error: Exception) -> None:
    client = slack_client()
    client.assistant_threads_setStatus.side_effect = error
    client.agents_sessions_setStatus.side_effect = error

    assert _run(client, turn_parts("x", before=_SEARCH)) is TurnOutcome.FINISHED
    assert client.assistant_threads_setStatus.call_count == 1
    assert client.agents_sessions_setStatus.call_count == 1
    client.chat_postMessage.assert_called_once()


def test_slack_without_step_text_still_ends_the_session() -> None:
    client = slack_client()
    client.assistant_threads_setStatus.side_effect = TimeoutError("timed out")

    _run(client, turn_parts("x", before=_SEARCH))

    assert _statuses(client.agents_sessions_setStatus) == ["processing", "active"]


@pytest.mark.parametrize("receiver_ids", [None, ["U123"]], ids=["public", "private"])
def test_a_wait_posts_the_text_and_a_card_for_each_request(
    receiver_ids: list[str] | None,
) -> None:
    client = slack_client()
    parts = turn_parts(
        "I will send it.",
        before=[packet(_approval("a-1")), packet(_question("q-1"))],
        stop_reason=AWAITING_USER,
    )

    outcome = _run(
        client,
        parts,
        receiver_ids=receiver_ids,
        rejected_files=["broken.pdf"],
        channel_conf={"require_tag_in_threads": True},
    )

    assert outcome is TurnOutcome.AWAITING_USER
    post = client.chat_postEphemeral if receiver_ids else client.chat_postMessage
    text, approval, question, files = (
        call.kwargs["blocks"] for call in post.call_args_list
    )
    assert "I will send it." in str(text[0].to_dict())
    assert "Waiting for your approval" in str(text[-1].to_dict())
    assert set(_button_values(approval)) == {"a-1"}
    assert _button_values(question) == ["q-1:0", "q-1:1"]
    assert TAGGED_REPLY_TO_ANSWER_TEXT in str(question[-1].to_dict())
    assert "broken.pdf" in str(files[0].to_dict())


@pytest.mark.parametrize(
    ("parts", "outcome", "posted"),
    [
        (turn_parts("x", stop_reason="user_cancelled"), TurnOutcome.STOPPED, None),
        (turn_parts("x", stop_reason="timed_out"), TurnOutcome.FAILED, None),
        (
            [StreamingError(error="down", error_code="LLM_ERROR")],
            TurnOutcome.FAILED,
            None,
        ),
        (
            [StreamingError(error="Answer first", error_code="APPROVAL_PENDING")],
            TurnOutcome.AWAITING_USER,
            "Answer first",
        ),
    ],
    ids=["stopped", "timed-out", "failed", "still-waiting"],
)
def test_turn_without_an_answer(
    parts: list[AnswerStreamPart], outcome: TurnOutcome, posted: str | None
) -> None:
    client = slack_client()

    assert _run(client, parts) is outcome
    texts = [call.kwargs["text"] for call in client.chat_postMessage.call_args_list]
    assert texts == ([posted] if posted else [])
    assert _statuses(client.assistant_threads_setStatus)[-1] == ""


def test_rejected_file_notice_survives_the_block_limit() -> None:
    client = slack_client()
    long_text = "\n\n".join("p" * 2900 for _ in range(60))

    _run(client, turn_parts("x"), long_text, rejected_files=["broken.pdf"])

    blocks = client.chat_postMessage.call_args.kwargs["blocks"]
    assert len(blocks) == 50
    assert "broken.pdf" in str(blocks[-1].to_dict())
