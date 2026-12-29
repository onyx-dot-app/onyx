"""How a tool call that waits for approval ends, as its card shows it."""

from collections.abc import Iterator
from concurrent.futures import Future
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from onyx.agents.agent_coordination import AgentCoordinator, ToolApprovals
from onyx.agents.events import InputEndedEvent, InputRequiredEvent
from onyx.agents.models import (
    ExecutionStatus,
    RunStatus,
    StepRecord,
    ToolExecutionRecord,
)
from onyx.agents.runtime import Agent, Run
from onyx.agents.tools import (
    AgentTool,
    HumanToolAnswer,
    InputDecision,
    InputMode,
    NestedInputAnswer,
    NestedInputRequest,
    NestedInputWait,
    PendingToolInput,
    ToolInvocation,
    ToolOutcome,
)
from onyx.chat.emitter import Emitter
from onyx.chat.models import (
    AnswerStreamPart,
    ChatResponseOutcome,
    ChatResponseSnapshot,
    PersistenceStatus,
    ResponseRecord,
    SavedToolApproval,
    SavedToolQuestion,
)
from onyx.chat.presentation import ResponsePresenter, replay_response
from onyx.chat.process_message import gather_stream_full
from onyx.chat.renderer import (
    CUSTOM_TOOL_ERROR_RESPONSE_TYPE,
    ToolRenderer,
    tool_renderer,
)
from onyx.chat.tool_approvals import tool_answer
from onyx.db.enums import (
    ApprovalDecidedVia,
    ApprovalDecision,
    QuestionAnsweredVia,
    QuestionOutcome,
)
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.interfaces import GenerationContext
from onyx.llm.models import (
    AssistantMessage,
    GenerationRequest,
    TextContent,
    ToolCall,
    ToolDefinition,
    ToolResult,
    ToolResultMessage,
)
from onyx.server.query_and_chat.models import MessageResponseIDInfo
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.streaming_models import (
    CodeModeStart,
    CustomToolArgs,
    CustomToolDelta,
    CustomToolStart,
    OverallStop,
    Packet,
    SectionEnd,
    ToolApprovalOutcome,
    ToolApprovalRequest,
    ToolApprovalResolved,
    ToolQuestionRequest,
    ToolQuestionResolved,
)
from onyx.tools.models import APPROVAL_BOUND_KEY, ToolApprovalDetails
from onyx.tools.tool_implementations.code_mode.models import (
    CodeModeCall,
    CodeModeCallStarted,
    CodeModeExecutionResult,
    nested_call_id,
)
from onyx.tools.tool_implementations.question.models import (
    ToolQuestion,
    ToolQuestionInput,
)
from onyx.tracing.flows import LLMFlow
from tests.unit.onyx.agents.fakes import FakeModelClient

CALL = ToolCall(id="send-call", name="send_email", arguments={"to": "team"})
APP_NAME = "Mail"


APPROVAL_ID = UUID("8f9a6a52-4c4e-4d55-9a0e-2f43e7d1c001")


class _Approvals(ToolApprovals):
    def request_approval(
        self,
        run: Run,  # noqa: ARG002
        tool_call: ToolCall,  # noqa: ARG002
        nested_call: ToolCall | None,  # noqa: ARG002
        tool: object,  # noqa: ARG002
    ) -> PendingToolInput:
        return PendingToolInput(
            request_id=str(APPROVAL_ID),
            prompt="Allow?",
            mode=InputMode.EXECUTE,
            app_name=APP_NAME,
        )

    def withdraw_input(self, request: PendingToolInput) -> None:  # noqa: ARG002
        return None


def _saved(
    decision: ApprovalDecision | None,
    decided_via: ApprovalDecidedVia | None = None,
    *,
    approval_id: UUID = APPROVAL_ID,
    tool_call_id: str = CALL.id,
) -> SavedToolApproval:
    created_at = datetime(2026, 11, 13, tzinfo=UTC)
    return SavedToolApproval(
        id=approval_id,
        chat_message_id=1,
        tool_call_id=tool_call_id,
        integration_action_id=1,
        action_key="send_email",
        tool_name=CALL.name,
        display_name="Send email",
        arguments={"to": "team"},
        created_at=created_at,
        decision=decision,
        decided_via=decided_via,
        decided_at=created_at if decision is not None else None,
        app_name=APP_NAME,
    )


@pytest.mark.parametrize(
    ("saved", "ends"),
    [
        (_saved(ApprovalDecision.REJECTED, ApprovalDecidedVia.POLICY), "disabled"),
        (None, "disabled"),
        (_saved(ApprovalDecision.EXPIRED), "disabled"),
    ],
)
def test_a_program_call_that_ends_without_a_decision_reports_how(
    saved: SavedToolApproval | None,
    ends: ToolApprovalOutcome,
) -> None:
    """Integration covers decided calls; a request can also lose its row or be
    blocked by the policy when the user approves it."""

    def program(invocation: ToolInvocation) -> ToolOutcome:
        gate = invocation.nested_calls
        assert gate is not None
        # The program's first call, named as code mode names it.
        request = gate.decide(
            CALL.model_copy(update={"id": nested_call_id("program", 0)})
        )
        assert isinstance(request, NestedInputRequest)
        return NestedInputWait(requests=[request])

    def resume_with_input(
        _invocation: ToolInvocation, answers: list[NestedInputAnswer]
    ) -> ToolOutcome:
        (answered,) = answers
        assert answered.answer.result is not None
        return answered.answer.result

    def reply(
        request: GenerationRequest, _signal: CancellationSignal
    ) -> AssistantMessage:
        if request.messages and isinstance(request.messages[-1], ToolResultMessage):
            return AssistantMessage(content=[TextContent(text="done")])
        return AssistantMessage(
            content=[ToolCall(id="program", name="execute_code", arguments={})]
        )

    live: list[Packet] = []
    run = Agent(
        FakeModelClient(reply),
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        tools=[
            AgentTool(
                definition=ToolDefinition(
                    name="execute_code", description="", parameters={}
                ),
                execute=program,
                resume_with_input=resume_with_input,
                approval_tool=lambda name: name if name == CALL.name else None,
            )
        ],
    ).start(
        max_steps=3,
        coordinator=AgentCoordinator(approvals=_Approvals()),
        on_event=ResponsePresenter(Emitter(live.append)).consume,
    )
    try:
        assert run.wait_until_settled(5).status == RunStatus.SUSPENDED
        run.submit(tool_answer(APPROVAL_ID, saved))
        assert run.result(timeout=5).output.text == "done"
        assert run.wait_for_idle(5)
    finally:
        run.cancel()
        assert run.wait_for_idle(5)

    approval = [
        packet
        for packet in live
        if isinstance(packet.obj, (ToolApprovalRequest, ToolApprovalResolved))
    ]
    assert [type(packet.obj) for packet in approval] == [
        ToolApprovalRequest,
        ToolApprovalResolved,
    ]
    # Both show on the program's call that waits, not on the program.
    assert approval[0].placement == approval[1].placement
    assert approval[0].placement.sub_turn_index == 0
    assert isinstance(approval[0].obj, ToolApprovalRequest)
    assert approval[0].obj.app_name == APP_NAME
    assert approval[1].obj == ToolApprovalResolved(
        approval_id=str(APPROVAL_ID), outcome=ends
    )


def test_a_question_for_the_user_streams_no_approval_packets() -> None:
    """A tool that asks the user for its result is not an approval request."""

    def reply(
        request: GenerationRequest, _signal: CancellationSignal
    ) -> AssistantMessage:
        if request.messages and isinstance(request.messages[-1], ToolResultMessage):
            return AssistantMessage(content=[TextContent(text="done")])
        return AssistantMessage(content=[CALL])

    live: list[Packet] = []
    run = Agent(
        FakeModelClient(reply),
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        tools=[
            AgentTool(
                definition=ToolDefinition(
                    name=CALL.name, description="", parameters={}
                ),
                execute=lambda _invocation: PendingToolInput(
                    request_id="question", prompt="Which?", mode=InputMode.RESULT
                ),
            )
        ],
    ).start(max_steps=3, on_event=ResponsePresenter(Emitter(live.append)).consume)
    try:
        assert run.wait_until_settled(5).status == RunStatus.SUSPENDED
        run.submit(
            HumanToolAnswer(
                request_id="question",
                decision=InputDecision.RESULT,
                result=ToolResult(content="the team"),
            )
        )
        assert run.result(timeout=5).output.text == "done"
    finally:
        run.cancel()
        assert run.wait_for_idle(5)

    assert any(isinstance(packet.obj, CustomToolStart) for packet in live)
    assert not any(
        isinstance(packet.obj, (ToolApprovalRequest, ToolApprovalResolved))
        for packet in live
    )


def _response(status: RunStatus) -> ResponseRecord:
    return ResponseRecord(
        run_id="1",
        status=status,
        steps=[
            StepRecord(
                message=AssistantMessage(id="message", content=[CALL]),
                generation_status=ExecutionStatus.COMPLETE,
            )
        ],
    )


_REQUEST = ToolApprovalRequest(
    approval_id=str(APPROVAL_ID),
    tool_call_id=CALL.id,
    tool_name=CALL.name,
    display_name="Send email",
    arguments={"to": "team"},
    app_name=APP_NAME,
)


@pytest.mark.parametrize(
    "saved, outcome",
    [
        (_saved(ApprovalDecision.APPROVED, ApprovalDecidedVia.USER), "approved"),
        (
            _saved(ApprovalDecision.APPROVED, ApprovalDecidedVia.SESSION_GRANT),
            "approved_for_chat",
        ),
        (_saved(ApprovalDecision.REJECTED, ApprovalDecidedVia.USER), "rejected"),
        (_saved(ApprovalDecision.REJECTED, ApprovalDecidedVia.POLICY), "disabled"),
        (_saved(ApprovalDecision.EXPIRED), "cancelled"),
    ],
    ids=["approved", "approved_for_chat", "rejected", "disabled", "withdrawn"],
)
def test_a_saved_response_shows_each_request_as_its_stream_ended_it(
    saved: SavedToolApproval, outcome: ToolApprovalOutcome
) -> None:
    packets = replay_response(
        _response(RunStatus.CANCELLED), {}, {}, {}, approvals={("1", CALL.id): [saved]}
    )

    card = [
        packet
        for packet in packets
        if isinstance(
            packet.obj, (CustomToolStart, ToolApprovalRequest, ToolApprovalResolved)
        )
    ]
    assert [type(packet.obj) for packet in card] == [
        CustomToolStart,
        ToolApprovalRequest,
        ToolApprovalResolved,
    ]
    assert card[0].placement == card[1].placement == card[2].placement
    assert card[1].obj == _REQUEST
    assert card[2].obj == ToolApprovalResolved(
        approval_id=str(APPROVAL_ID), outcome=outcome
    )


@pytest.mark.parametrize("asked", [True, False], ids=["saved_id", "older_result"])
def test_a_saved_request_of_a_program_call_shows_on_that_call(asked: bool) -> None:
    """A request that a code mode program's call made shows on the call, at
    its index in the program, by the request's ID that the saved call keeps.
    A result saved before calls kept it shows the request on the program."""
    program = ToolCall(id="program", name="execute_code", arguments={"code": "x"})
    blocked = CodeModeCall(
        index=2,
        id=nested_call_id(program.id, 2),
        tool_name=CALL.name,
        function_name=CALL.name,
        arguments={"to": "team"},
        approval_id=str(APPROVAL_ID) if asked else None,
        content="blocked",
        state="error",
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
                                calls=[blocked],
                                tool_call_count=1,
                            ),
                        ),
                    )
                },
            )
        ],
    )
    packets = replay_response(
        response,
        {},
        {},
        {},
        approvals={
            ("1", program.id): [
                _saved(
                    ApprovalDecision.REJECTED,
                    ApprovalDecidedVia.POLICY,
                    tool_call_id=program.id,
                )
            ]
        },
    )

    [start] = [packet for packet in packets if isinstance(packet.obj, CodeModeStart)]
    shown_on = (
        start.placement.model_copy(update={"sub_turn_index": 2})
        if asked
        else start.placement
    )
    assert [
        (packet.placement, type(packet.obj))
        for packet in packets
        if isinstance(packet.obj, (ToolApprovalRequest, ToolApprovalResolved))
    ] == [
        (shown_on, ToolApprovalRequest),
        (shown_on, ToolApprovalResolved),
    ]


def test_the_saved_forms_of_a_program_call_show_on_that_call() -> None:
    """Each form that a program's MCP call showed, one per round, shows on
    the call by the question IDs that the saved call keeps, as approvals
    do."""
    program = ToolCall(id="program", name="execute_code", arguments={"code": "x"})
    form_ids = [uuid4(), uuid4()]
    booked = CodeModeCall(
        index=2,
        id=nested_call_id(program.id, 2),
        tool_name="create_event",
        function_name="create_event",
        arguments={},
        question_request_ids=[str(form_id) for form_id in form_ids],
        content="booked",
        state="ok",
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
                                calls=[booked],
                                tool_call_count=1,
                            ),
                        ),
                    )
                },
            )
        ],
    )
    created_at = datetime(2026, 11, 13, tzinfo=UTC)
    questions = [
        SavedToolQuestion(
            id=form_id,
            chat_message_id=1,
            tool_call_id=program.id,
            questions=[
                ToolQuestion(
                    id="start",
                    header="Start",
                    question="Start",
                    options=[],
                    input=ToolQuestionInput(type="string"),
                )
            ],
            answers=None,
            message=None,
            outcome=QuestionOutcome.DECLINED,
            answered_via=QuestionAnsweredVia.CARD,
            created_at=created_at,
            resolved_at=created_at,
        )
        for form_id in form_ids
    ]

    packets = replay_response(
        response, {}, {}, {}, questions={("1", program.id): questions}
    )

    [start] = [packet for packet in packets if isinstance(packet.obj, CodeModeStart)]
    on_call = start.placement.model_copy(update={"sub_turn_index": 2})
    assert [
        (packet.placement, type(packet.obj))
        for packet in packets
        if isinstance(packet.obj, (ToolQuestionRequest, ToolQuestionResolved))
    ] == [(on_call, ToolQuestionRequest), (on_call, ToolQuestionResolved)] * 2


def test_a_parked_program_call_shows_its_request_on_that_call() -> None:
    """A parked program has saved no result that names its waiting call. The
    checkpoint's cell names the call, so the reload starts it as the live
    stream did, with its tool, and shows the request on it."""
    program = ToolCall(id="program", name="execute_code", arguments={"code": "x"})
    waiting = CodeModeCall(
        index=1,
        id=nested_call_id(program.id, 1),
        tool_name=CALL.name,
        tool_id=42,
        display_name="Send email",
        function_name=CALL.name,
        arguments={"to": "team"},
        state="running",
    )
    response = ResponseRecord(
        run_id="1",
        status=RunStatus.SUSPENDED,
        steps=[
            StepRecord(
                message=AssistantMessage(id="message", content=[program]),
                generation_status=ExecutionStatus.COMPLETE,
            )
        ],
    )
    saved = _saved(None, tool_call_id=program.id).model_copy(
        update={"waiting_call": waiting}
    )

    packets = replay_response(
        response, {}, {}, {}, approvals={("1", program.id): [saved]}
    )

    [start] = [packet for packet in packets if isinstance(packet.obj, CodeModeStart)]
    live = tool_renderer(program, start.placement)
    live.start()
    started_live = live.update(CodeModeCallStarted(call=waiting))
    shown = [
        packet for packet in packets if packet.placement.sub_turn_index is not None
    ]
    assert shown[:-1] == started_live
    assert any(
        isinstance(packet.obj, CustomToolStart) and packet.obj.tool_id == 42
        for packet in shown
    )
    on_call = start.placement.model_copy(update={"sub_turn_index": 1})
    assert (shown[-1].placement, type(shown[-1].obj)) == (on_call, ToolApprovalRequest)


def test_the_forms_of_a_parked_program_call_show_on_that_call() -> None:
    """A parked program's call that showed two forms, one per round, starts
    once on the reload, and both forms show on it, as the live stream showed
    them."""
    program = ToolCall(id="program", name="execute_code", arguments={"code": "x"})
    waiting = CodeModeCall(
        index=1,
        id=nested_call_id(program.id, 1),
        tool_name="create_event",
        tool_id=42,
        display_name="Create event",
        function_name="create_event",
        arguments={},
        state="running",
    )
    response = ResponseRecord(
        run_id="1",
        status=RunStatus.SUSPENDED,
        steps=[
            StepRecord(
                message=AssistantMessage(id="message", content=[program]),
                generation_status=ExecutionStatus.COMPLETE,
            )
        ],
    )
    created_at = datetime(2026, 11, 13, tzinfo=UTC)
    questions = [
        SavedToolQuestion(
            id=uuid4(),
            chat_message_id=1,
            tool_call_id=program.id,
            questions=[
                ToolQuestion(
                    id="start",
                    header="Start",
                    question="Start",
                    options=[],
                    input=ToolQuestionInput(type="string"),
                )
            ],
            answers=None,
            message=None,
            outcome=outcome,
            answered_via=None,
            created_at=created_at,
            resolved_at=None,
            waiting_call=waiting,
        )
        for outcome in (QuestionOutcome.CANCELLED, None)
    ]

    packets = replay_response(
        response, {}, {}, {}, questions={("1", program.id): questions}
    )

    [start] = [packet for packet in packets if isinstance(packet.obj, CodeModeStart)]
    on_call = start.placement.model_copy(update={"sub_turn_index": 1})
    assert [
        (packet.placement, type(packet.obj))
        for packet in packets
        if isinstance(packet.obj, (ToolQuestionRequest, ToolQuestionResolved))
    ] == [
        (on_call, ToolQuestionRequest),
        (on_call, ToolQuestionResolved),
        (on_call, ToolQuestionRequest),
    ]
    assert (
        len([packet for packet in packets if isinstance(packet.obj, CustomToolStart)])
        == 1
    )


def test_a_request_of_a_call_that_a_wait_call_reports_shows_on_that_call() -> None:
    """The program's call asks after a wait call continued the program: the
    request belongs to the call that started the program, and the wait
    call's result reports the call. The request still shows on the call."""
    program = ToolCall(id="program", name="execute_code", arguments={"code": "x"})
    wait = ToolCall(id="wait", name="wait", arguments={"cell_id": 1})

    def step(call: ToolCall, result: CodeModeExecutionResult) -> StepRecord:
        return StepRecord(
            message=AssistantMessage(id=f"message-{call.id}", content=[call]),
            generation_status=ExecutionStatus.COMPLETE,
            tools={
                call.id: ToolExecutionRecord(
                    status=ExecutionStatus.COMPLETE,
                    result=ToolResultMessage(
                        tool_call_id=call.id,
                        tool_name=call.name,
                        content="",
                        details=result,
                    ),
                )
            },
        )

    blocked = CodeModeCall(
        index=1,
        id=nested_call_id(program.id, 1),
        tool_name=CALL.name,
        function_name=CALL.name,
        arguments={"to": "team"},
        approval_id=str(APPROVAL_ID),
        content="blocked",
        state="error",
    )
    response = ResponseRecord(
        run_id="1",
        status=RunStatus.COMPLETE,
        steps=[
            step(
                program,
                CodeModeExecutionResult(
                    cell_id=1, observation=0, code="x", status="running"
                ),
            ),
            step(
                wait,
                CodeModeExecutionResult(
                    cell_id=1,
                    observation=1,
                    status="completed",
                    calls=[blocked],
                    tool_call_count=1,
                ),
            ),
        ],
    )

    packets = replay_response(
        response,
        {},
        {},
        {},
        approvals={
            ("1", program.id): [
                _saved(
                    ApprovalDecision.REJECTED,
                    ApprovalDecidedVia.USER,
                    tool_call_id=program.id,
                )
            ]
        },
    )

    program_card = next(
        packet.placement
        for packet in packets
        if isinstance(packet.obj, CodeModeStart) and packet.obj.code == "x"
    )
    on_call = program_card.model_copy(update={"sub_turn_index": 1})
    assert [
        packet.placement
        for packet in packets
        if isinstance(packet.obj, (ToolApprovalRequest, ToolApprovalResolved))
    ] == [on_call, on_call]


@pytest.mark.parametrize("decided", [False, True], ids=["waiting", "decided"])
def test_a_suspended_response_replays_as_its_stream_stopped(decided: bool) -> None:
    """Its waiting call stays open after its request, and the response stops
    to wait for the decisions; a stream that continues it gets the call's
    renderer instead, the saved decision, and no stop."""
    saved = (
        _saved(ApprovalDecision.APPROVED, ApprovalDecidedVia.USER)
        if decided
        else _saved(None)
    )
    approvals = {("1", CALL.id): [saved]}

    loaded = replay_response(
        _response(RunStatus.SUSPENDED), {}, {}, {}, approvals=approvals
    )

    assert [
        packet.obj for packet in loaded if not isinstance(packet.obj, CustomToolStart)
    ][-3 if decided else -2 :] == [
        _REQUEST,
        *(
            [ToolApprovalResolved(approval_id=str(APPROVAL_ID), outcome="approved")]
            if decided
            else []
        ),
        OverallStop(stop_reason="awaiting_user"),
    ]
    assert not any(isinstance(packet.obj, SectionEnd) for packet in loaded[-3:])

    open_calls: dict[tuple[str, str, str], ToolRenderer] = {}
    continued = replay_response(
        _response(RunStatus.SUSPENDED),
        {},
        {},
        {},
        approvals=approvals,
        open_calls=open_calls,
    )

    assert list(open_calls) == [("1", "message", CALL.id)]
    assert [packet.obj for packet in loaded][-3 if decided else -2 : -1] == [
        packet.obj for packet in continued
    ][-2 if decided else -1 :]
    assert not any(isinstance(packet.obj, OverallStop) for packet in continued)


def test_a_hook_ask_replays_with_its_reason_and_the_arguments_that_run() -> None:
    """A plugin hook changed the call's input and asked to confirm it: the
    loaded card shows the hook's reason, offers no chat-wide approval, and
    shows the input that runs, not the model's."""
    response = _response(RunStatus.SUSPENDED)
    response.steps[0].tools[CALL.id] = ToolExecutionRecord(
        status=ExecutionStatus.RUNNING, executed_arguments={"to": "ops"}
    )
    saved = _saved(None).model_copy(
        update={"reason": "Confirm the recipient.", "arguments": {"to": "ops"}}
    )

    packets = replay_response(response, {}, {}, {}, approvals={("1", CALL.id): [saved]})

    (request,) = [p.obj for p in packets if isinstance(p.obj, ToolApprovalRequest)]
    assert request.reason == "Confirm the recipient."
    assert request.can_approve_for_chat is False
    assert [p.obj.tool_args for p in packets if isinstance(p.obj, CustomToolArgs)] == [
        {"to": "ops"}
    ]


def test_a_non_streaming_response_returns_the_requests_that_wait() -> None:
    """The requests streamed without a resolution before the stop that waits
    for the decisions."""
    approval_ids = [str(uuid4()) for _ in range(3)]
    ended = approval_ids[2]

    def request(approval_id: str) -> Packet:
        return Packet(
            placement=Placement(turn_index=0),
            obj=ToolApprovalRequest(
                approval_id=approval_id,
                tool_call_id=f"call_{approval_id}",
                tool_name=CALL.name,
                display_name="Send email",
                arguments={"to": "team"},
            ),
        )

    def packets() -> Iterator[AnswerStreamPart]:
        yield MessageResponseIDInfo(
            user_message_id=None, reserved_assistant_message_id=1, mentions=[]
        )
        yield request(approval_ids[0])
        yield request(ended)
        yield Packet(
            placement=Placement(turn_index=0),
            obj=ToolApprovalResolved(approval_id=ended, outcome="cancelled"),
        )
        yield request(approval_ids[1])
        yield Packet(
            placement=Placement(turn_index=0),
            obj=OverallStop(stop_reason="awaiting_user"),
        )

    outcome = Future[ChatResponseOutcome]()
    outcome.set_result(
        ChatResponseOutcome(
            response=ChatResponseSnapshot(
                answer=None,
                reasoning=None,
                request_params=None,
                citation_to_doc={},
                tool_calls=[],
                is_clarification=False,
                all_search_docs={},
                pre_answer_processing_time=None,
                response=None,
                cancelled=False,
            ),
            persistence_status=PersistenceStatus.SAVED,
        )
    )
    response = gather_stream_full(packets(), outcome)

    assert [
        pending.approval_id for pending in response.pending_tool_approvals
    ] == approval_ids[:2]


def _failure_markers(packets: list[Packet]) -> list[Packet]:
    return [
        packet
        for packet in packets
        if isinstance(packet.obj, CustomToolDelta)
        and packet.obj.response_type == CUSTOM_TOOL_ERROR_RESPONSE_TYPE
    ]


@pytest.mark.parametrize(
    "saved",
    [
        _saved(ApprovalDecision.REJECTED, ApprovalDecidedVia.USER),
        _saved(ApprovalDecision.REJECTED, ApprovalDecidedVia.POLICY),
    ],
    ids=["rejected", "disabled"],
)
@pytest.mark.parametrize("live", [True, False], ids=["live", "saved"])
def test_a_call_that_was_not_approved_is_a_decision_not_a_failure(
    saved: SavedToolApproval, live: bool
) -> None:
    """Its error result says that it did not run; its card shows the decision
    and no failure."""
    answer = tool_answer(APPROVAL_ID, saved)
    assert answer.result is not None and answer.result.is_error
    result = ToolResultMessage(
        tool_call_id=CALL.id,
        tool_name=CALL.name,
        content=answer.result.text,
        is_error=True,
    )
    if live:
        renderer = ToolRenderer(CALL, Placement(turn_index=0))
        request = PendingToolInput(
            request_id=str(APPROVAL_ID),
            prompt="Allow?",
            mode=InputMode.EXECUTE,
            approval=True,
        )
        packets = renderer.start()
        packets += renderer.consume(
            InputRequiredEvent(
                run_id="1",
                message_id="message",
                step_index=0,
                tool_call=CALL,
                request=request,
            )
        )
        packets += renderer.consume(
            InputEndedEvent(
                run_id="1",
                message_id="message",
                step_index=0,
                tool_call=CALL,
                request=request,
                answer=answer,
            )
        )
        packets += renderer.complete(result)
    else:
        response = _response(RunStatus.COMPLETE)
        response.steps[0].tools[CALL.id] = ToolExecutionRecord(
            status=ExecutionStatus.ERROR, result=result
        )
        packets = replay_response(
            response, {}, {}, {}, approvals={("1", CALL.id): [saved]}
        )

    assert any(isinstance(packet.obj, ToolApprovalResolved) for packet in packets)
    assert _failure_markers(packets) == []


def test_a_call_that_failed_after_its_approval_shows_the_failure() -> None:
    saved = _saved(ApprovalDecision.APPROVED, ApprovalDecidedVia.USER)
    response = _response(RunStatus.COMPLETE)
    response.steps[0].tools[CALL.id] = ToolExecutionRecord(
        status=ExecutionStatus.ERROR,
        result=ToolResultMessage(
            tool_call_id=CALL.id,
            tool_name=CALL.name,
            content="The mail server refused the message.",
            is_error=True,
        ),
    )

    packets = replay_response(response, {}, {}, {}, approvals={("1", CALL.id): [saved]})

    assert len(_failure_markers(packets)) == 1


def test_a_card_hides_its_bound_values_and_no_argument() -> None:
    details = ToolApprovalDetails(
        display_name="Edit notes.md",
        payload={"Edit": ["notes.md"], APPROVAL_BOUND_KEY: "from the tool"},
        bound={"file_ids": ["f1"]},
    )
    saved = details.saved_card({})
    assert saved == {
        "Edit": ["notes.md"],
        f"{APPROVAL_BOUND_KEY} (argument)": "from the tool",
        APPROVAL_BOUND_KEY: {"file_ids": ["f1"]},
    }
    shown = ToolApprovalRequest(
        approval_id="a",
        tool_call_id="c",
        tool_name="t",
        display_name=details.display_name,
        arguments=saved,
    )
    assert shown.arguments == {
        "Edit": ["notes.md"],
        f"{APPROVAL_BOUND_KEY} (argument)": "from the tool",
    }
    # With no payload, the call's arguments are the rows.
    assert ToolApprovalDetails(display_name="Run").saved_card(
        {APPROVAL_BOUND_KEY: 1, "q": 2}
    ) == {f"{APPROVAL_BOUND_KEY} (argument)": 1, "q": 2}
    # The new name does not replace a row that has it.
    assert ToolApprovalDetails(display_name="Run").saved_card(
        {APPROVAL_BOUND_KEY: 1, f"{APPROVAL_BOUND_KEY} (argument)": 2}
    ) == {
        f"{APPROVAL_BOUND_KEY} (argument)": 2,
        f"{APPROVAL_BOUND_KEY} (argument) (argument)": 1,
    }
