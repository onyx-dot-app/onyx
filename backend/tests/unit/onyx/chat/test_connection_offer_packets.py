"""How a connector offer's connect requests and a connected app show in the
transcript: the requests on the call that opened them, live and on replay,
and a line for each app that the user connected, before the step that read
it."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from onyx.agents.models import (
    ExecutionStatus,
    InputMessageMetadata,
    InputSource,
    RunStatus,
    StepRecord,
    ToolExecutionRecord,
)
from onyx.chat.models import ResponseRecord, SavedToolQuestion
from onyx.chat.presentation import replay_response
from onyx.chat.renderer import CodeModeRenderer, ToolRenderer
from onyx.db.enums import QuestionAnsweredVia, QuestionOutcome
from onyx.llm.models import (
    AssistantMessage,
    TextContent,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.streaming_models import (
    CodeModeStart,
    IntegrationConnected,
    ToolQuestionRequest,
    ToolQuestionResolved,
)
from onyx.tools.models import CONNECTION_OFFER_RESPONSE_TYPE, CustomToolCallSummary
from onyx.tools.tool_implementations.code_mode.models import (
    CodeModeCall,
    CodeModeCallProgress,
    CodeModeCallStarted,
    CodeModeExecutionResult,
    nested_call_id,
)
from onyx.tools.tool_implementations.connectors.models import (
    ConnectionOffer,
    OpenedConnectRequests,
)
from onyx.tools.tool_implementations.question.models import (
    CONNECT_QUESTION_ID,
    CONNECTED_LABEL,
    NOT_CONNECTED_LABEL,
    ConnectTarget,
    ToolQuestion,
    ToolQuestionAnswer,
    ToolQuestionOption,
)

CONNECT = ToolQuestion(
    id=CONNECT_QUESTION_ID,
    header="Connect",
    question="Connect Linear?",
    options=[
        ToolQuestionOption(label=CONNECTED_LABEL, description=""),
        ToolQuestionOption(label=NOT_CONNECTED_LABEL, description=""),
    ],
    connect=ConnectTarget(integration_id=3, name="Linear"),
)
PLACEMENT = Placement(turn_index=1, tab_index=0)


def test_an_offers_requests_show_on_its_call_while_the_turn_goes_on() -> None:
    request_id = str(uuid4())
    opened = OpenedConnectRequests(tool_call_id="call", requests={request_id: CONNECT})

    direct = ToolRenderer(
        ToolCall(id="call", name="suggest_plugins", arguments={}), PLACEMENT
    )
    [packet] = direct.update(opened)
    assert packet.placement == PLACEMENT
    assert packet.obj == ToolQuestionRequest(
        question_request_id=request_id, tool_call_id="call", questions=[CONNECT]
    )

    program = CodeModeRenderer(
        ToolCall(id="program", name="execute_code", arguments={"code": "x"}),
        PLACEMENT,
    )
    offer = CodeModeCall(
        index=2,
        id=nested_call_id("program", 2),
        tool_name="SuggestConnectors",
        function_name="SuggestConnectors",
        arguments={},
        state="running",
    )
    program.update(CodeModeCallStarted(call=offer))
    [nested] = [
        packet
        for packet in program.update(
            CodeModeCallProgress(
                index=2,
                details=OpenedConnectRequests(
                    tool_call_id="program", requests={request_id: CONNECT}
                ),
            )
        )
        if isinstance(packet.obj, ToolQuestionRequest)
    ]
    assert nested.placement == PLACEMENT.model_copy(update={"sub_turn_index": 2})
    assert isinstance(nested.obj, ToolQuestionRequest)
    assert nested.obj.tool_call_id == "program"


def test_a_new_card_ends_the_card_that_it_supersedes_while_the_turn_goes_on() -> None:
    """The chat keeps one open card per app: a new offer's card shows, and
    the client hears that the older card of the app ended."""
    older, newer = str(uuid4()), str(uuid4())
    renderer = ToolRenderer(
        ToolCall(id="call", name="suggest_plugins", arguments={}), PLACEMENT
    )
    ended, shown = renderer.update(
        OpenedConnectRequests(
            tool_call_id="call", requests={newer: CONNECT}, superseded=[older]
        )
    )
    assert ended.obj == ToolQuestionResolved(
        question_request_id=older, outcome="cancelled"
    )
    assert isinstance(shown.obj, ToolQuestionRequest)
    assert shown.obj.question_request_id == newer


@pytest.mark.parametrize("bounded", [False, True])
def test_the_saved_requests_of_a_program_offer_show_on_that_call(
    bounded: bool,
) -> None:
    """A program's offer call keeps no question IDs of its own: its result's
    offer names its requests, which the reload shows on the call, with the
    card's answer. A call that kept its offer only as bounded text shows
    them on the program's step."""
    program = ToolCall(id="program", name="execute_code", arguments={"code": "x"})
    request_id = uuid4()
    offered = CodeModeCall(
        index=1,
        id=nested_call_id(program.id, 1),
        tool_name="SuggestConnectors",
        function_name="SuggestConnectors",
        arguments={},
        content="{}",
        state="ok",
        details=CustomToolCallSummary(
            tool_name="SuggestConnectors",
            response_type=CONNECTION_OFFER_RESPONSE_TYPE,
            tool_result=(
                f'{{"apps": [... {request_id}'
                if bounded
                else ConnectionOffer(
                    apps=[], question_request_ids=[str(request_id)]
                ).model_dump(mode="json")
            ),
        ),
    )
    response = ResponseRecord(
        run_id="1",
        status=RunStatus.COMPLETE,
        steps=[
            StepRecord(
                message=AssistantMessage(id="message", content=[program]),
                generation_status=ExecutionStatus.COMPLETE,
                tools={
                    program.id: ToolExecutionRecord(
                        status=ExecutionStatus.COMPLETE,
                        result=ToolResultMessage(
                            tool_call_id=program.id,
                            tool_name=program.name,
                            content="done",
                            details=CodeModeExecutionResult(
                                cell_id=1,
                                observation=0,
                                code="x",
                                status="completed",
                                calls=[offered],
                                tool_call_count=1,
                            ),
                        ),
                    )
                },
            )
        ],
    )
    created_at = datetime(2026, 12, 15, tzinfo=UTC)
    dismissed = [
        ToolQuestionAnswer(
            question_id=CONNECT_QUESTION_ID, option_labels=[NOT_CONNECTED_LABEL]
        )
    ]
    question = SavedToolQuestion(
        id=request_id,
        chat_message_id=1,
        tool_call_id=program.id,
        questions=[CONNECT],
        answers=dismissed,
        message=None,
        outcome=QuestionOutcome.ANSWERED,
        answered_via=QuestionAnsweredVia.CARD,
        created_at=created_at,
        resolved_at=created_at,
    )

    packets = replay_response(
        response, {}, {}, {}, questions={("1", program.id): [question]}
    )

    [start] = [packet for packet in packets if isinstance(packet.obj, CodeModeStart)]
    on_call = (
        start.placement
        if bounded
        else start.placement.model_copy(update={"sub_turn_index": 1})
    )
    shown = [
        packet
        for packet in packets
        if isinstance(packet.obj, (ToolQuestionRequest, ToolQuestionResolved))
    ]
    assert [(packet.placement, type(packet.obj)) for packet in shown] == [
        (on_call, ToolQuestionRequest),
        (on_call, ToolQuestionResolved),
    ]
    resolved = shown[1].obj
    assert isinstance(resolved, ToolQuestionResolved)
    assert resolved.answers == dismissed


def _step(text: str, inputs: list[UserMessage]) -> StepRecord:
    return StepRecord(
        message=AssistantMessage(
            id=f"message-{text}", content=[TextContent(text=text)]
        ),
        generation_status=ExecutionStatus.COMPLETE,
        input_messages=inputs,
    )


def test_a_connected_app_shows_before_the_step_that_read_it() -> None:
    """Mid-turn the line follows the step that ran when the user connected;
    in a follow-up turn it comes before the turn's first step."""
    connection = UserMessage(
        id="connection:7b5c0ad4-6c7e-4d38-9a51-58d24e1a0c11",
        content="Linear is connected.",
        metadata=InputMessageMetadata(source=InputSource.CONNECTION),
    )
    line = IntegrationConnected(
        id="connection:7b5c0ad4-6c7e-4d38-9a51-58d24e1a0c11", name="Linear"
    )

    mid_turn = replay_response(
        ResponseRecord(
            run_id="1",
            status=RunStatus.COMPLETE,
            steps=[_step("Looking.", []), _step("Found it.", [connection])],
        ),
        {},
        {},
        {},
    )
    kinds = [type(packet.obj).__name__ for packet in mid_turn]
    connected_at = kinds.index("IntegrationConnected")
    assert mid_turn[connected_at].obj == line
    before = [packet.placement.turn_index for packet in mid_turn[:connected_at]]
    after = [packet.placement.turn_index for packet in mid_turn[connected_at + 1 :]]
    assert max(before) < mid_turn[connected_at].placement.turn_index
    assert mid_turn[connected_at].placement.turn_index < min(
        index for index in after if index > 0
    )

    follow_up = replay_response(
        ResponseRecord(
            run_id="2",
            status=RunStatus.COMPLETE,
            steps=[_step("Here are your issues.", [connection])],
        ),
        {},
        {},
        {},
    )
    assert follow_up[0].obj == line
