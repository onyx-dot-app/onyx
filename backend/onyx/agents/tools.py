"""Executable tools and their invocation-scoped services."""

from collections.abc import Callable, Collection, Mapping, Sequence
from enum import Enum
from typing import TYPE_CHECKING, Literal, Protocol

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    SerializeAsAny,
    model_validator,
)

from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import (
    Message,
    ToolCall,
    ToolDefinition,
    ToolResult,
    ToolResultMessage,
)

if TYPE_CHECKING:
    from onyx.agents.concurrency import ExecutionWork
    from onyx.agents.models import (
        AgentInfo,
        AgentMessageReceipt,
        MessageDelivery,
        RunState,
    )
    from onyx.agents.runtime import Agent


class AgentLifetime(str, Enum):
    """Foreground children share parent cancellation and completion ownership."""

    FOREGROUND = "foreground"
    BACKGROUND = "background"


class InputMode(str, Enum):
    EXECUTE = "execute"
    RESULT = "result"


class InputKind(str, Enum):
    """What answers a `RESULT` request and what the answer does."""

    # The answer's result is the call's result: a question of the model.
    QUESTION = "question"
    # A form that a call opened while it ran (`InputRequests.ask`); the
    # answer continues the call with its tool's `resume_with_input`.
    FORM = "form"


class InputDecision(str, Enum):
    APPROVE = "approve"
    DENY = "deny"
    RESULT = "result"


class PendingToolInput(BaseModel):
    """Release the tool worker until an identified answer permits execution or supplies output."""

    kind: Literal["input"] = "input"
    request_id: str
    prompt: str
    mode: InputMode
    # The run's ToolApprovals opened the request; only that owner answers or
    # withdraws it. The runtime sets it.
    approval: bool = False
    display_name: str | None = None
    # What the requester shows of the call; None shows the call's arguments.
    display_arguments: dict[str, JsonValue] | None = None
    app_name: str | None = None
    can_approve_for_chat: bool = True
    # A sandbox browser site: "always allow" adds it to the user's list, or
    # to the automation's list in a run's chat.
    can_approve_always: bool = False
    # Why the requester asks, for display: a plugin hook's reason.
    reason: str | None = None
    # For the request of a call that a tool makes for the model
    # (`NestedInputRequest.nested_call`): the call's arguments are the result
    # of its tool's `prepare_arguments`, so an approved call runs with them
    # as they are. The runtime sets it.
    arguments_prepared: bool = False
    input_kind: InputKind = InputKind.QUESTION


class HumanToolAnswer(BaseModel):
    """A human approval, denial, or supplied result for a pending tool input request.

    A denial can carry the result the model sees in place of the default one.
    """

    request_id: str
    decision: InputDecision
    result: ToolResult | None = None
    # A standing approval also approves later calls of the same action; the
    # application that answers applies it to those calls.
    standing: bool = False

    @model_validator(mode="after")
    def validate_result(self) -> "HumanToolAnswer":
        if self.decision == InputDecision.RESULT and self.result is None:
            raise ValueError("A result answer requires a tool result")
        if self.decision == InputDecision.APPROVE and self.result is not None:
            raise ValueError("An approval cannot supply a tool result")
        if self.standing and self.decision != InputDecision.APPROVE:
            raise ValueError("Only an approval can be standing")
        return self


class ChildRunWait(BaseModel):
    """Complete a delegation call when these child runs reach terminal output."""

    kind: Literal["children"] = "children"
    run_ids: list[str]


class NestedInputRequest(BaseModel):
    """An input request that a call of the run waits for, with the place of
    the call that shows it.

    `nested_call` is the call that a tool makes for the model, such as a
    program's; `tool_call` is then the call whose tool made it, or an earlier
    call of the same tool. It is None when `tool_call` itself waits.
    """

    message_id: str
    step_index: int
    tool_call: ToolCall
    nested_call: ToolCall | None
    request: PendingToolInput


class NestedInputWait(BaseModel):
    """Continue a call once every request of the calls that its tool made for
    the model has an answer; `AgentTool.resume_with_input` continues it."""

    kind: Literal["nested_input"] = "nested_input"
    requests: list[NestedInputRequest] = Field(min_length=1)


class NestedInputAnswer(BaseModel):
    request: NestedInputRequest
    answer: HumanToolAnswer


ToolOutcome = ToolResult | PendingToolInput | ChildRunWait | NestedInputWait


class SpawnResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    agent_id: str
    agent_path: str
    run_id: str


class AgentControl(Protocol):
    """Start and observe authorized agent executions."""

    def spawn_agent(
        self,
        agent: "Agent",
        *,
        name: str,
        description: str,
        max_steps: int,
        messages: Sequence[Message],
        restoration_config: BaseModel | None = None,
        total_timeout_s: float | None = None,
        lifetime: AgentLifetime = AgentLifetime.FOREGROUND,
    ) -> SpawnResult: ...

    def send_message(
        self,
        agent_id: str,
        *,
        message: str,
        delivery: "Literal[MessageDelivery.SEND, MessageDelivery.QUEUE]" = ...,
        max_steps: int,
        total_timeout_s: float | None = None,
    ) -> "AgentMessageReceipt": ...

    @property
    def agent_id(self) -> str:
        """The calling agent."""
        ...

    def discover_agents(self) -> list["AgentInfo"]:
        """The visible agent tree, including the root and the caller."""
        ...

    def interrupt_agent(self, agent_id: str) -> "AgentInfo | None":
        """Cancel one agent's active run; the run reports no result.

        Returns None for the caller, the root, or an agent that is not visible.
        """
        ...


class ToolProgress(BaseModel):
    """Tool progress with typed details that define snapshot or delta semantics."""

    content: str = ""
    details: SerializeAsAny[BaseModel] | None = None


ToolUpdate = Callable[[ToolProgress], None]


class BeforeToolCallFailed(BaseException):
    """The run's before_tool_call hook raised for a call that a tool made for the
    model, such as a program's tool call.

    A BaseException, so that neither the tool's own error handling nor a program
    can catch it and go on. The tool lets it leave `execute`, and the run fails
    with `error`, as it does when the hook raises for a direct call.
    """

    def __init__(self, error: Exception) -> None:
        super().__init__(str(error))
        self.error = error


class NestedCallGate(Protocol):
    """Decides the calls that a tool makes for the model, such as a program's
    tool calls, as the run decides its direct calls: the before_tool_call hook,
    then the user's approval.

    A request that the gate returns is open: the run shows it at once and saves
    it with its progress. The call does not block on it. The tool returns it in
    a `NestedInputWait`, which the run saves and answers, or withdraws it. A
    request that neither holds stays open while the run suspends; its answer
    goes to `AgentTool.continue_open_input`. Open requests end with the run.
    An approved request runs its call. Raises BeforeToolCallFailed when the
    hook or the approval gate raises.
    """

    @property
    def run_id(self) -> str:
        """The run whose calls the gate decides."""
        ...

    def decide(
        self, call: ToolCall, *, arguments_prepared: bool = False
    ) -> ToolResult | NestedInputRequest | None:
        """A result that replaces the call, a request that the call waits for,
        or None to run it. `arguments_prepared`: the call's arguments are the
        result of its tool's `prepare_arguments`; the request keeps this."""
        ...

    def withdraw(self, request: NestedInputRequest) -> None:
        """End an open request whose call stopped waiting without an answer,
        for example because its program ended."""
        ...


class InputRequests(Protocol):
    """Opens the requests that a call makes while it runs, such as an MCP
    server's form, through the run's `ToolApprovals`. A request is open at
    once; the call returns it in a `NestedInputWait`, and the answer
    continues the call with its tool's `resume_with_input`."""

    def ask(
        self,
        request: BaseModel,
        *,
        nested_call: ToolCall | None = None,
        arguments_prepared: bool = False,
    ) -> NestedInputRequest | ToolResult:
        """The open request, or the result of a call that cannot wait.
        `nested_call` is the call that asks when a tool made it for the
        model, such as a program's call."""
        ...

    def withdraw(self, request: NestedInputRequest) -> None:
        """End an open request whose call stopped waiting without an
        answer."""
        ...


class ToolInvocation:
    """Tool inputs and runtime services.

    The update callback publishes the progress object itself: the tool must not
    change it, or an object inside it, afterwards; it sends a new value instead.
    """

    def __init__(
        self,
        *,
        call_id: str,
        arguments: dict[str, JsonValue],
        call_index: int = 0,
        cancellation: CancellationSignal,
        update: ToolUpdate,
        messages: Sequence[Message] = (),
        recorded_results: Sequence[ToolResultMessage] = (),
        agents: AgentControl | None = None,
        trace_metadata: Mapping[str, JsonValue] | None = None,
        nested_calls: NestedCallGate | None = None,
        run_work: "ExecutionWork | None" = None,
        arguments_prepared: bool = False,
        in_program: bool = False,
        input_requests: InputRequests | None = None,
        run_id: str | None = None,
        approval_id: str | None = None,
    ) -> None:
        self.call_id = call_id
        # The run that made the call, a program's call included; None outside
        # a run.
        self.run_id = run_id
        self.call_index = call_index
        # A copy of the recorded call's arguments, or a merge of several
        # calls'; the tool owns it.
        self.arguments = arguments
        # `arguments` are the result of the tool's `prepare_arguments`, so the
        # tool does not prepare them again.
        self.arguments_prepared = arguments_prepared
        # A code mode program made the call and reads its result as a value.
        self.in_program = in_program
        # The request that the user approved for this call; None when the
        # call waited for no approval. A tool reads the approved card by it.
        self.approval_id = approval_id
        self.cancellation = cancellation
        self.update = update
        # The model's view of the conversation, after compaction: the run's
        # message objects, tool results with their details. Read only.
        self.messages = messages
        # Every recorded tool result of the conversation before this call, with
        # details and without compaction, oldest first: earlier steps, then this
        # step's completed results in call order. For state derived from the
        # whole conversation. Read only.
        self.recorded_results = recorded_results
        # Attributes of the call's tracing span.
        self.trace_metadata = trace_metadata
        # Decides the calls that the tool makes for the model, such as a
        # program's tool calls; None when no hook or approval decides calls.
        self.nested_calls = nested_calls
        # Opens the requests that the call makes while it runs; None outside a
        # run's tool batch.
        self.input_requests = input_requests
        # The run's work, which work that outlives this call joins; see
        # "Suspend and accept input" in agents/README.md for how it holds the run.
        self.run_work = run_work
        self._agents = agents

    @property
    def agents(self) -> AgentControl:
        if self._agents is None:
            raise RuntimeError("Agent coordination was not supplied for this run")
        return self._agents


class ToolExecutionMode(str, Enum):
    """SEQUENTIAL orders calls to the same tool name, or the same
    sequence_group, within a model step."""

    PARALLEL = "parallel"
    SEQUENTIAL = "sequential"


class AgentTool:
    """An executable SDK tool with application dependencies bound into its callbacks.

    Optional merge_arguments combines compatible calls into one execution. Such tools
    must return ToolResult; each original call receives the pooled result.

    A call that a lost execution owner left running runs again on restore, unless
    interrupted_result is set; then that result is saved as the call's result
    instead, with status error when it is an error.
    """

    def __init__(
        self,
        *,
        definition: ToolDefinition,
        execute: Callable[[ToolInvocation], ToolOutcome],
        result_from_children: Callable[[ToolInvocation, list["RunState"]], ToolResult]
        | None = None,
        resume_with_input: Callable[
            [ToolInvocation, list[NestedInputAnswer]], ToolOutcome
        ]
        | None = None,
        continue_open_input: Callable[
            [ToolInvocation, list[NestedInputAnswer]], Collection[str]
        ]
        | None = None,
        execution_mode: ToolExecutionMode = ToolExecutionMode.PARALLEL,
        sequence_group: str | None = None,
        merge_arguments: Callable[
            [dict[str, JsonValue], dict[str, JsonValue]], dict[str, JsonValue] | None
        ]
        | None = None,
        interrupted_result: ToolResult | None = None,
        display_name: str | None = None,
        approval_tool: Callable[[str], object | None] | None = None,
        # Takes the run's ID, the call's ID, its arguments and the run's
        # cancellation.
        prepare_arguments: Callable[
            [str, str, dict[str, JsonValue], CancellationSignal],
            dict[str, JsonValue] | ToolResult,
        ]
        | None = None,
        binding: str | None = None,
    ) -> None:
        self.definition = definition
        self.execute = execute
        # The identity of what the tool runs that outlives the turn, such as
        # `integration_action:<id>`; None for a tool that its name names. A
        # restored step runs a saved call only on a tool with the same
        # binding, so a name that a later turn gives another action does not
        # run that action.
        self.binding = binding
        # Gives the arguments that a call runs with for the model's
        # arguments, or the result that replaces the call. The run calls it
        # before the before_tool_call hook and the user's approval, which
        # both get its arguments, and saves them, so an approved call runs
        # with the arguments that the user saw. The model's history keeps
        # the model's arguments.
        self.prepare_arguments = prepare_arguments
        self.result_from_children = result_from_children
        # Continues a call that returned NestedInputWait, with the answers to
        # its requests in their order; it does not repeat `execute`.
        self.resume_with_input = resume_with_input
        # Continues the calls that the tool made for the model whose open
        # requests have answers, such as a background program's, with the
        # answers of the requests that `invocation`'s call opened. Returns
        # the IDs of the requests it took; the run ends those. The others
        # stay open, and the run offers them again later.
        self.continue_open_input = continue_open_input
        self.execution_mode = execution_mode
        self.sequence_group = sequence_group
        self.merge_arguments = merge_arguments
        self.interrupted_result = interrupted_result
        self.display_name = display_name
        # For a call's name, this tool's own call or one that it makes for the
        # model: what the run's ToolApprovals asks the user's approval with,
        # or None for a call that runs without approval. It reads the tool's
        # current functions, so a function that joins the run is gated too.
        self.approval_tool = approval_tool

    def snapshot(self) -> "AgentTool":
        definition = self.definition.model_copy(deep=True)
        return AgentTool(
            definition=definition,
            execute=self.execute,
            result_from_children=self.result_from_children,
            resume_with_input=self.resume_with_input,
            continue_open_input=self.continue_open_input,
            execution_mode=self.execution_mode,
            sequence_group=self.sequence_group,
            merge_arguments=self.merge_arguments,
            interrupted_result=self.interrupted_result,
            display_name=self.display_name,
            approval_tool=self.approval_tool,
            prepare_arguments=self.prepare_arguments,
            binding=self.binding,
        )

    @property
    def name(self) -> str:
        return self.definition.name
