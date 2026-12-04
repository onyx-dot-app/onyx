"""MCPTool continues a call after the user answered an elicitation, also when
the server rejects the sign-in on the way: the answers wait with the connect
request and reach the server once the user connected."""

from typing import Any
from unittest.mock import patch

from mcp.types import ElicitResult

from onyx.agents.tools import (
    HumanToolAnswer,
    InputDecision,
    InputMode,
    NestedInputAnswer,
    NestedInputRequest,
    PendingToolInput,
    ToolInvocation,
)
from onyx.db.enums import (
    IntegrationAuthMethod,
    QuestionAnsweredVia,
    QuestionOutcome,
)
from onyx.integrations.call_credentials import CallCredentials
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import ToolCall, ToolResult
from onyx.server.features.mcp.models import MCPElicitation
from onyx.tools.models import ToolContext
from onyx.tools.tool_implementations.mcp.mcp_tool import MCPTool
from onyx.tools.tool_implementations.question.models import (
    CONNECTED_LABEL,
    NOT_CONNECTED_LABEL,
    ConnectTarget,
    ElicitationTarget,
    QuestionToolDetails,
    ToolQuestion,
    ToolQuestionAnswer,
    ToolQuestionOption,
)

ANSWER = {"party_size": 2}


def _tool() -> MCPTool:
    return MCPTool(
        integration_id=1,
        integration_name="Booking",
        namespace_description=None,
        server_url="https://mcp.example",
        transport=None,
        tool_name="book_table",
        tool_description="Book a table",
        tool_definition={"type": "object", "properties": {}},
        acting_user_id=None,
        credentials=CallCredentials(
            integration_id=1,
            auth_method=IntegrationAuthMethod.API_KEY,
            connection_id=7,
            connection_user_id=None,
            headers={},
        ),
    )


def _invocation() -> ToolInvocation:
    return ToolInvocation(
        call_id="call",
        arguments={},
        cancellation=CancellationSignal(),
        update=lambda _: None,
    )


def _options(*labels: str) -> list[ToolQuestionOption]:
    return [ToolQuestionOption(label=label, description=label) for label in labels]


def _question(question: ToolQuestion, continuation: dict[str, Any]) -> PendingToolInput:
    return PendingToolInput(
        request_id="request",
        prompt=question.question,
        mode=InputMode.RESULT,
        display_arguments={"questions": [question.model_dump(mode="json")]},
        continuation=continuation,
    )


ELICITATION = ToolQuestion(
    id="booking",
    header="Form",
    question="How many?",
    options=_options("Accept", "Decline", "Cancel"),
    elicitation=ElicitationTarget(
        integration_id=1,
        server_name="Booking",
        key="booking",
        request=MCPElicitation(
            mode="form",
            message="How many?",
            requested_schema={
                "type": "object",
                "properties": {"party_size": {"type": "integer"}},
            },
        ),
    ),
)
CONNECT = ToolQuestion(
    id="connect",
    header="Connect",
    question="Connect Booking to continue.",
    options=_options(CONNECTED_LABEL, NOT_CONNECTED_LABEL),
    connect=ConnectTarget(integration_id=1, name="Booking"),
)


def _answered(
    pending: PendingToolInput, question_id: str, label: str, content: Any = None
) -> list[NestedInputAnswer]:
    return [
        NestedInputAnswer(
            request=NestedInputRequest(
                message_id="message",
                step_index=0,
                tool_call=ToolCall(id="call", name="book_table", arguments={}),
                nested_call=None,
                request=pending,
            ),
            answer=HumanToolAnswer(
                request_id=pending.request_id,
                decision=InputDecision.RESULT,
                result=ToolResult(
                    content=label,
                    details=QuestionToolDetails(
                        outcome=QuestionOutcome.ANSWERED,
                        answered_via=QuestionAnsweredVia.CARD,
                        answers=[
                            ToolQuestionAnswer(
                                question_id=question_id,
                                option_labels=[label],
                                content=content,
                            )
                        ],
                    ),
                ),
            ),
        )
    ]


def _wait_for_reconnect(tool: MCPTool) -> PendingToolInput:
    """The user accepts the form, and the server rejects the sign-in."""
    waiting = _question(ELICITATION, {"request_state": "state-1", "rounds": 1})
    connect = _question(CONNECT, {})
    connect = connect.model_copy(update={"continuation": None})
    with patch.object(MCPTool, "_call", return_value=connect):
        outcome = tool._resume_with_input(
            _invocation(),
            ToolContext(),
            _answered(waiting, "booking", "Accept", ANSWER),
        )
    assert isinstance(outcome, PendingToolInput)
    return outcome


def test_the_answers_wait_through_a_reconnect() -> None:
    tool = _tool()
    connect = _wait_for_reconnect(tool)
    assert connect.continuation is not None

    with patch.object(
        MCPTool, "_call", return_value=ToolResult(content="Booked.")
    ) as call:
        outcome = tool._resume_with_input(
            _invocation(), ToolContext(), _answered(connect, "connect", "Connect")
        )
    assert outcome == ToolResult(content="Booked.")
    sent = call.call_args.kwargs
    assert sent["request_state"] == "state-1"
    assert sent["input_responses"] == {
        "booking": ElicitResult(action="accept", content=ANSWER)
    }


def test_not_connecting_ends_the_call_without_the_server() -> None:
    tool = _tool()
    connect = _wait_for_reconnect(tool)
    with patch.object(MCPTool, "_call") as call:
        outcome = tool._resume_with_input(
            _invocation(), ToolContext(), _answered(connect, "connect", "Not now")
        )
    call.assert_not_called()
    assert outcome == ToolResult(
        content="Not now",
        details=QuestionToolDetails(
            outcome=QuestionOutcome.ANSWERED,
            answered_via=QuestionAnsweredVia.CARD,
            answers=[
                ToolQuestionAnswer(question_id="connect", option_labels=["Not now"])
            ],
        ),
    )
