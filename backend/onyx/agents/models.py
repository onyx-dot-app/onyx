from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from enum import Enum
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    SerializeAsAny,
    field_serializer,
)

from onyx.agents.execution_records import messages_for_model
from onyx.agents.tools import (
    AgentTool,
    ChildRunWait,
    HumanToolAnswer,
    NestedInputRequest,
    NestedInputWait,
    PendingToolInput,
)
from onyx.llm.cancellation import CancelReason
from onyx.llm.interfaces import LLM, GenerationContext
from onyx.llm.models import (
    AssistantMessage,
    GenerationOptions,
    GenerationRequest,
    GenerationRequestParams,
    LLMErrorInfo,
    Message,
    ToolCall,
    ToolDefinition,
    ToolResult,
    ToolResultMessage,
    UserMessage,
)

AGENT_RESULT_MESSAGE_PREFIX = "agent-result:"


def agent_result_message_id(run_id: str) -> str:
    """The inbox identity of a finished run's result for its spawner."""
    return f"{AGENT_RESULT_MESSAGE_PREFIX}{run_id}"


class RunStatus(str, Enum):
    RUNNING = "running"
    SUSPENDED = "suspended"
    COMPLETE = "complete"
    LIMIT = "limit"
    CANCELLED = "cancelled"
    ERROR = "error"

    @property
    def is_terminal(self) -> bool:
        return self not in (RunStatus.RUNNING, RunStatus.SUSPENDED)


RunOutcome = Literal[
    RunStatus.COMPLETE, RunStatus.LIMIT, RunStatus.CANCELLED, RunStatus.ERROR
]


class ExecutionStatus(str, Enum):
    """State of one generation or tool invocation; running means no terminal outcome yet."""

    RUNNING = "running"
    COMPLETE = "complete"
    CANCELLED = "cancelled"
    ERROR = "error"


class RunFailureKind(str, Enum):
    LLM = "llm"
    LLM_TIMEOUT = "llm_timeout"
    LLM_RATE_LIMIT = "llm_rate_limit"
    EXECUTION = "execution"
    DEADLINE = "deadline"
    STOPPED_BY_USER = "stopped_by_user"
    APPROVAL_EXPIRED = "approval_expired"


class RunFailure(BaseModel):
    kind: RunFailureKind
    message: str
    llm_error: LLMErrorInfo | None = None


def cancellation_failure(reason: CancelReason) -> RunFailure | None:
    """The failure a cancelled run records for its reason; a plain request records none."""
    if reason == "deadline":
        return RunFailure(
            kind=RunFailureKind.DEADLINE,
            message="The run was stopped at its deadline.",
        )
    if reason == "user":
        return RunFailure(
            kind=RunFailureKind.STOPPED_BY_USER, message="The user stopped this agent."
        )
    return None


class AgentCompletion(BaseModel):
    """A background agent's saved terminal result, ready for its parent to receive."""

    agent_path: str
    run_id: str
    status: RunStatus
    output: AssistantMessage | None = None
    failure: RunFailure | None = None

    @property
    def message_id(self) -> str:
        return agent_result_message_id(self.run_id)


class InputSource(str, Enum):
    HUMAN = "human"
    AGENT = "agent"
    AGENT_RESULT = "agent_result"
    # The chat's agent tells its model that the user connected an
    # integration from a connect card; only a step's inputs carry it.
    CONNECTION = "connection"


class InputMessageMetadata(BaseModel):
    """Input provenance survives flattened conversation history and compaction.

    Content metadata reaches step preparation only; accepted history omits it.
    """

    type: Literal["agent_input"] = "agent_input"
    source: InputSource
    source_run_id: str | None = None
    content_metadata: SerializeAsAny[BaseModel] | None = None


class MessageDelivery(str, Enum):
    SEND = "send"
    QUEUE = "queue"
    INTERRUPT = "interrupt"


class AgentMessageReceipt(BaseModel):
    """A stored instruction and the run it targets; None starts a new run."""

    id: str
    run_id: str | None = None


class AgentMessageRequest(BaseModel):
    agent_id: str
    parent_id: str
    message: UserMessage
    delivery: Literal[MessageDelivery.SEND, MessageDelivery.QUEUE]
    max_steps: int = Field(gt=0)
    total_timeout_s: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    parent_run_id: str
    parent_message_id: str
    parent_tool_call_id: str


class ContextBudget(BaseModel):
    input_limit: int = Field(gt=0)
    trigger: int = Field(gt=0)
    recent: int = Field(gt=0)
    summary: int = Field(gt=0)


class CompactionCheckpoint(BaseModel):
    summary: str
    covered_through_message_id: str = Field(min_length=1)


class AgentInfo(BaseModel):
    """Visible identity and latest run status, without conversation content."""

    model_config = ConfigDict(frozen=True)
    id: str
    path: str
    parent_id: str | None
    description: str
    restoration_config: SerializeAsAny[BaseModel] | None
    # The name of the agent definition that a subagent was started with.
    agent_type: str | None = None
    latest_run_id: str | None = None
    latest_run_started_at: datetime | None = None
    status: RunStatus | None = None
    # Why the latest run failed or was stopped, when it records a reason.
    failure_kind: RunFailureKind | None = None
    # Whether the latest run started in the application's current user turn;
    # chat computes it from the branch when it loads agent metadata.
    current_turn: bool = False

    @property
    def depth(self) -> int:
        """Levels below the root, which is at depth 0."""
        return self.path.count("/") - 1


class AgentStep(BaseModel):
    model_config = ConfigDict(frozen=True)
    index: int = Field(ge=0)
    limit: int = Field(gt=0)

    @property
    def is_last(self) -> bool:
        return self.index + 1 == self.limit


class AgentState(BaseModel):
    model_config = ConfigDict(extra="forbid")
    messages: list[Message] = Field(default_factory=list)
    checkpoint: CompactionCheckpoint | None = None

    def snapshot(self) -> "AgentState":
        return self.model_copy(deep=True)


class CompactionMetadata(BaseModel):
    """Summary input text, whether a message can anchor a saved summary, and
    whether it is context of the user message before it."""

    compaction_text: str | None = None
    allow_compaction_cutoff: bool = True
    # Context of the user message before it, such as a skill that the message
    # picked. It belongs to that message: it is never the task or a turn of its
    # own, a cut never separates it from that message, and compacted history
    # keeps only the message.
    is_input_context: bool = False
    # A label of the message after it, such as the name of the agent that
    # wrote that answer: a cut never separates it from that message.
    labels_next: bool = False


class PreparedStep(BaseModel):
    """Incoming messages and generation settings; permissions preserve tool schemas."""

    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True, frozen=True)
    system_prompt: str = ""
    input_messages: list[UserMessage] | None = None
    allowed_tool_names: frozenset[str] | None = None
    tool_phase: str | None = None
    options: GenerationOptions = Field(default_factory=GenerationOptions)
    stall_timeout_s: int | None = Field(default=None, gt=0)
    output_metadata: SerializeAsAny[BaseModel] | None = None
    assemble_messages: Callable[[Sequence[Message]], list[Message]] | None = None
    # A step that the application writes: these calls run as the step's
    # message, with no model request. Each names a tool of the step.
    scripted_tool_calls: list[ToolCall] | None = None

    def generation_request(
        self, messages: Sequence[Message], *, tools: Sequence[ToolDefinition] = ()
    ) -> GenerationRequest:
        """Build a request that shares the history's messages, the tool
        definitions and the options; neither assembly nor the model may change
        them."""
        history = messages
        if self.assemble_messages is not None:
            history = self.assemble_messages(tuple(messages))
        return GenerationRequest(
            messages=messages_for_model(history),
            system_prompt=self.system_prompt,
            tools=list(tools),
            allowed_tool_names=self.allowed_tool_names,
            options=self.options,
        )


class ToolResultAmendment(BaseModel):
    """A replacement for the recorded result of one tool call of the releasing run."""

    call_id: str
    result: ToolResult


class ReleaseFailed(Exception):
    """Raised by a run's finish or suspend hook: the run applies `amendments`,
    then fails with `error`."""

    def __init__(
        self, error: Exception, amendments: Sequence[ToolResultAmendment]
    ) -> None:
        super().__init__(str(error))
        self.error = error
        self.amendments = list(amendments)


class ToolCallContext(BaseModel):
    """Read-only hook input; `messages` are the run's own message objects."""

    model_config = ConfigDict(frozen=True)
    step: AgentStep
    call: ToolCall
    options: GenerationOptions
    messages: tuple[Message, ...]


class ToolResultContext(BaseModel):
    """A result that the run has not recorded yet; see
    `RunHooks.prepare_tool_result`. The fields reference the run's objects, not
    copies, because results can be large: read them, and return a new result
    to replace `result`."""

    message_id: str
    calls: tuple[ToolCall, ...]
    result: ToolResult
    # The other results of this step that the run recorded. Empty for an
    # amendment: amendments do not count toward a step budget.
    step_results: tuple[ToolResultMessage, ...]
    # A release hook's amendment (see `on_finish`), which replaces a result
    # that this hook may already have prepared.
    amended: bool = False


class StepResult(BaseModel):
    """Read-only hook input that holds the run's recorded objects."""

    model_config = ConfigDict(frozen=True)
    step: AgentStep
    message: AssistantMessage
    tool_results: tuple[ToolResultMessage, ...]
    options: GenerationOptions


class StepInput(BaseModel):
    """Read-only hook input that holds the run's recorded messages, not copies;
    previous references its matching entries in messages."""

    model_config = ConfigDict(frozen=True)
    history: tuple[Message, ...]
    input_messages: tuple[Message, ...]
    messages: tuple[Message, ...]
    step: AgentStep
    previous: StepResult | None = None
    received_inputs: tuple[UserMessage, ...] = ()
    # The compaction checkpoint that the run's history has before this step.
    checkpoint: CompactionCheckpoint | None = None


class RunResult(BaseModel):
    """Completed output for one run; conversation history remains on Agent.state."""

    run_id: str
    steps: int
    stop_reason: Literal[RunStatus.COMPLETE, RunStatus.LIMIT]
    output: AssistantMessage


class ExecutionRequest(str, Enum):
    """Local scheduling intent; suspension persists until explicit input or resume."""

    NONE = "none"
    WAKE = "wake"
    SUSPEND = "suspend"


class RunAction(str, Enum):
    PREPARE = "prepare"
    TOOLS = "tools"
    AFTER_STEP = "after_step"
    WAIT_CHILDREN = "wait_children"
    FINISH = "finish"


class ToolExecutionRecord(BaseModel):
    """A tool invocation and its optional result; RunProgress tracks waits and finalizers."""

    model_config = ConfigDict(extra="forbid")

    status: ExecutionStatus
    result: ToolResultMessage | None = None
    # The called tool's display name; None for a tool without one.
    display_name: str | None = None
    # The arguments that the call runs with, when the tool's
    # `prepare_arguments` gave them; None runs the call's own arguments. A
    # call that waits for approval runs with them once approved. The model
    # never reads them: its history keeps the call's own arguments.
    executed_arguments: dict[str, JsonValue] | None = None


class StepRecord(BaseModel):
    """Inputs accepted before one generation, its message, and its tool executions."""

    model_config = ConfigDict(extra="forbid")

    input_messages: list[UserMessage] = Field(default_factory=list)
    message: AssistantMessage
    generation_status: ExecutionStatus
    tools: dict[str, ToolExecutionRecord] = Field(default_factory=dict)


def messages_from_steps(steps: list[StepRecord]) -> list[Message]:
    """Return message references in model order, regardless of tool completion order."""
    messages: list[Message] = []
    for step in steps:
        messages.extend(step.input_messages)
        messages.append(step.message)
        for call in step.message.tool_calls:
            execution = step.tools.get(call.id)
            if execution is not None and execution.result is not None:
                messages.append(execution.result)
    return messages


class RunProgress(BaseModel):
    """Saved execution position and unfinished work within the current step."""

    model_config = ConfigDict(extra="forbid")

    step_index: int = 0
    # Can be raised or lowered so that one extra step is the run's last step;
    # see "Preparing and completing steps" in the agents README.
    step_limit: int = Field(gt=0)
    deadline_at: datetime | None = None
    action: RunAction = RunAction.PREPARE
    options: GenerationOptions | None = None
    tools: list[ToolDefinition] = Field(default_factory=list)
    # The binding (AgentTool.binding) of each declared tool that has one, by
    # tool name.
    tool_bindings: dict[str, str] = Field(default_factory=dict)
    allowed_tool_names: frozenset[str] | None = None
    previous_options: GenerationOptions | None = None
    finalized_tool_call_ids: set[str] = Field(default_factory=set)
    feature_state: dict[str, JsonValue] | None = None
    pending_tool_calls: dict[str, PendingToolInput | ChildRunWait | NestedInputWait] = (
        Field(default_factory=dict)
    )
    # Requests that tools opened for the calls they make for the model, by
    # request ID, while no NestedInputWait holds them; see NestedCallGate.
    open_inputs: dict[str, NestedInputRequest] = Field(default_factory=dict)
    human_tool_answers: dict[str, HumanToolAnswer] = Field(default_factory=dict)
    child_run_ids: list[str] = Field(default_factory=list)
    observed_child_run_ids: list[str] = Field(default_factory=list)
    outcome: RunStatus | None = None

    @property
    def input_requests(self) -> list[PendingToolInput]:
        """The saved input requests: of direct calls, and of calls that tools
        made for the model, open or held in a NestedInputWait."""
        return [
            *(
                request
                for pending in self.pending_tool_calls.values()
                for request in (
                    [pending]
                    if isinstance(pending, PendingToolInput)
                    else [nested.request for nested in pending.requests]
                    if isinstance(pending, NestedInputWait)
                    else []
                )
            ),
            *(nested.request for nested in self.open_inputs.values()),
        ]

    @field_serializer("allowed_tool_names", when_used="json")
    def serialize_allowed_tool_names(
        self, value: frozenset[str] | None
    ) -> list[str] | None:
        return sorted(value) if value is not None else None

    @field_serializer("finalized_tool_call_ids", when_used="json")
    def serialize_finalized_tool_call_ids(self, value: set[str]) -> list[str]:
        return sorted(value)


class RunState(BaseModel):
    """One run's input, recorded steps, and resumable progress."""

    model_config = ConfigDict(extra="forbid")

    revision: int = 0
    progress: RunProgress | None = None
    input_messages: list[Message] = Field(default_factory=list)
    run_id: str
    agent_id: str | None = None
    previous_run_id: str | None = None
    parent_run_id: str | None = None
    parent_tool_call_id: str | None = None
    parent_message_id: str | None = None
    status: RunStatus
    steps: list[StepRecord] = Field(default_factory=list)
    answer_step_index: int | None = None
    child_runs: list["RunState"] = Field(default_factory=list)
    request_params: GenerationRequestParams | None = None
    failure: RunFailure | None = None
    checkpoint: CompactionCheckpoint | None = None

    @property
    def messages(self) -> list[Message]:
        """Derive model order from steps; the returned messages belong to this state."""
        return messages_from_steps(self.steps)


class ExecutionCheckpoint(BaseModel):
    """Run progress and the conversation history preceding its input."""

    model_config = ConfigDict(extra="forbid")
    agent_state: AgentState
    run_state: RunState


# Called with the run's recorded tool results; returns final results of its calls,
# or raises ReleaseFailed to fail the run after it applies them.
ReleaseHook = Callable[[list[ToolResultMessage]], list[ToolResultAmendment]]


class RunHooks(BaseModel):
    """What a feature gives one run: its tools and the hooks that decide its
    steps. An absent hook (None) differs from one that changes nothing: the
    run then uses its default behavior. `bind` returns the hooks themselves,
    so an agent without feature state passes `feature=RunHooks(...)`."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    # The feature's tools for this run, bound to its live state; the agent's
    # own tools come first.
    tools: tuple[AgentTool, ...] = ()
    # Lowers `max_steps` when a run starts. As with `max_steps`, a run can
    # take one extra answer step, and a resumed run keeps its saved limit.
    step_limit: int | None = Field(default=None, ge=1)
    prepare_step: Callable[[StepInput], PreparedStep] | None = None
    after_step: Callable[[StepResult], bool] | None = None
    # Whether a step with no text and no call is a full answer, also on a
    # step that lets no tool run; None: it never is.
    accepts_empty_answer: Callable[[AssistantMessage], bool] | None = None
    before_tool_call: (
        Callable[[ToolCallContext], ToolResult | PendingToolInput | None] | None
    ) = None
    after_tool_call: Callable[[ToolCallContext, ToolResult], ToolResult] | None = None
    # Replaces a completed result before the run records and streams it, so
    # the live events, the saved history and the model see the same result.
    # Results arrive one at a time, in the order calls complete.
    prepare_tool_result: Callable[[ToolResultContext], ToolResult] | None = None
    # The result of a call of a tool that the agent does not have, when it
    # says what to call instead; None: the default result.
    unknown_tool_hint: Callable[[str], str | None] | None = None
    on_finish: ReleaseHook | None = None
    # Called when the run suspends, before its state is captured.
    on_suspend: ReleaseHook | None = None
    # The feature state to save when the run suspends, for immediate
    # serialization; nested values may be borrowed.
    capture_state: Callable[[], BaseModel] | None = None

    def bind(self) -> "RunHooks":
        return self

    def restore_state(self, state: Mapping[str, JsonValue]) -> None:  # noqa: ARG002
        raise ValueError("These hooks save no feature state")


class RunConfig(BaseModel):
    """What one execution of a run uses: set when its agent starts it, and
    released when its work drains or it hands off."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    llm: LLM
    # The step without a prepare_step hook: the agent's instructions and options.
    defaults: PreparedStep
    tools: tuple[AgentTool, ...]
    tool_phases: Mapping[str, frozenset[str]]
    # The approval lookups of the tools that have one; see
    # AgentTool.approval_tool.
    approval_tools: tuple[Callable[[str], object | None], ...]
    # The agent's context, with the run's own cancellation signal.
    generation_context: GenerationContext
    hooks: RunHooks
    # Called after each finish or suspension, once the run's work (its tool
    # threads and the work of its foreground children) has drained, on the
    # thread that ended that work, so it must be short. Errors, including
    # AgentCancelled, are logged and do not stop the run's cleanup.
    on_drained: Callable[[], None] | None

    def approval_tool(self, name: str) -> object | None:
        """What the run's ToolApprovals asks the user's approval of a call
        of `name` with; None for a call that runs without approval."""
        for approval_tool in self.approval_tools:
            gated = approval_tool(name)
            if gated is not None:
                return gated
        return None
