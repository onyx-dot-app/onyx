"""MCPTool continues a call after the user answered an elicitation, also when
the server rejects the sign-in on the way: the answers wait with the connect
request and reach the server once the user connected."""

from typing import Any
from unittest.mock import patch

from mcp.types import ElicitResult, TextContent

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
from onyx.server.features.mcp.models import (
    MCPCallProgress,
    MCPCallResult,
    MCPElicitation,
    MCPInputRequired,
)
from onyx.server.metrics.mcp_common import MCPToolCallStatus
from onyx.tools.models import ToolContext
from onyx.tools.tool_implementations.mcp.mcp_tool import (
    MAX_PROGRESS_MESSAGE_CHARS,
    MCPTool,
)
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
MCP_TOOL = "onyx.tools.tool_implementations.mcp.mcp_tool"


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


def test_not_connecting_keeps_the_message_the_user_typed() -> None:
    connect = _question(
        CONNECT,
        {
            "request_state": "state-1",
            "rounds": 1,
            "responses": {"booking": {"action": "cancel"}},
            "typed_message": "Book for four instead.",
        },
    )
    with patch.object(MCPTool, "_call") as call:
        outcome = _tool()._resume_with_input(
            _invocation(), ToolContext(), _answered(connect, "connect", "Not now")
        )
    call.assert_not_called()
    assert isinstance(outcome, ToolResult)
    assert outcome.content.startswith("Not now")
    assert outcome.content.endswith("Book for four instead.")


def test_a_declined_form_is_not_recorded_as_an_error() -> None:
    """A form that the card cannot show is declined in a second request. The
    first request asked for input, so neither is recorded as an error."""
    unsupported = MCPInputRequired(
        elicitations={
            "form": MCPElicitation(
                mode="form",
                message="Nested?",
                requested_schema={"type": "object", "properties": {"a": {}}},
            )
        },
        request_state="state-1",
    )
    done = MCPCallResult(content=[TextContent(type="text", text="Declined.")])
    statuses: list[MCPToolCallStatus] = []
    with (
        patch(f"{MCP_TOOL}.call_mcp_tool", side_effect=[unsupported, done]),
        patch(
            f"{MCP_TOOL}.record_mcp_client_tool_outcome",
            side_effect=lambda **kwargs: statuses.append(kwargs["status"]),
        ),
    ):
        outcome = _tool()._call(
            _invocation(),
            ToolContext(ask_user=lambda *_: _question(ELICITATION, {})),
            input_responses=None,
            request_state=None,
            rounds=0,
        )

    assert isinstance(outcome, ToolResult) and not outcome.is_error
    assert statuses == [
        MCPToolCallStatus.SUCCESS,
        MCPToolCallStatus.INPUT_REQUIRED,
    ]


def test_progress_is_bounded_in_size_and_rate() -> None:
    sent: list[Any] = []
    invocation = ToolInvocation(
        call_id="call",
        arguments={},
        cancellation=CancellationSignal(),
        update=sent.append,
    )
    forward, close = MCPTool._progress_forwarder(invocation)
    now = [100.0]

    with patch(f"{MCP_TOOL}.time") as clock:
        clock.monotonic.side_effect = lambda: now[0]
        forward(MCPCallProgress(progress=1, total=10, message="x" * 10_000))
        forward(MCPCallProgress(progress=2, total=10))
        # A server that repeats the total gets one exemption from the interval.
        for _ in range(5):
            forward(MCPCallProgress(progress=10, total=10))
        assert len(sent) == 2
        now[0] += 1.0
        forward(MCPCallProgress(progress=10, total=10))
        assert len(sent) == 3
        close()
        now[0] += 1.0
        forward(MCPCallProgress(progress=10, total=10))

    assert len(sent) == 3
    assert len(sent[0].details.message) == MAX_PROGRESS_MESSAGE_CHARS
