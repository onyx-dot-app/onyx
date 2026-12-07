"""Typed details for code mode: one model-written program that calls other tools."""

import json
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import Future
from functools import cached_property
from typing import Annotated, Literal, Self, get_args

from pydantic import BaseModel, ConfigDict, Field, JsonValue, SerializeAsAny
from pydantic_monty import FunctionSnapshot, FutureSnapshot

from onyx.agents.tools import NestedInputRequest, ToolInvocation
from onyx.context.search.models import SearchDocsResponse
from onyx.llm.models import Message, ToolResultMessage
from onyx.tools.file_snapshot import SavedChatFile
from onyx.tools.models import (
    CustomToolCallSummary,
    FileReadResult,
    LlmPythonExecutionResult,
    MemoryUpdated,
    ToolExecutionError,
)
from onyx.tools.tool_implementations.images.models import FinalImageGenerationResponse
from onyx.tools.tool_implementations.sandbox.models import (
    ApplyPatchResult,
    PublishedFiles,
    SandboxExecResult,
    SpilledOutput,
)
from onyx.tools.tool_implementations.search.models import SearchPlanningResult
from onyx.utils.pydantic_util import OMITTED_WHEN_NONE

CodeModeCallDetails = Annotated[
    SearchDocsResponse
    | CustomToolCallSummary
    | FinalImageGenerationResponse
    | FileReadResult
    | LlmPythonExecutionResult
    | MemoryUpdated
    | ToolExecutionError
    | SandboxExecResult
    | ApplyPatchResult
    | PublishedFiles,
    Field(discriminator="type"),
]
CODE_MODE_CALL_DETAIL_TYPES: tuple[type[BaseModel], ...] = get_args(
    get_args(CodeModeCallDetails)[0]
)


SandboxStatus = Literal["completed", "failed", "timed_out", "cancelled"]
ClosedStatus = Literal[SandboxStatus, "terminated"]
CodeModeStatus = Literal[ClosedStatus, "running"]
CodeModeCallState = Literal["running", "ok", "error", "unfinished"]
UNFINISHED_CALL_MESSAGE = "The call did not finish before the program ended."


class CodeModeCall(BaseModel):
    """One tool call made by the program, with the result the program received."""

    index: int
    id: str
    tool_name: str
    tool_id: int | None = None
    display_name: str | None = None
    function_name: str
    arguments: dict[str, JsonValue]
    content: str = ""
    state: CodeModeCallState
    details: CodeModeCallDetails | None = None
    metadata: SearchPlanningResult | None = None
    displayed_document_ids: list[str] | None = None

    @property
    def is_error(self) -> bool:
        return self.state in ("error", "unfinished")

    def failed(self, message: str) -> "CodeModeCall":
        """This call, ended with an error; the error details make clients show it
        as failed."""
        return self.model_copy(
            update={
                "state": "error",
                "content": message,
                "details": ToolExecutionError(message=message),
            }
        )

    def unfinished(self) -> "CodeModeCall":
        """This call, recorded as still running when its program ended."""
        return self.failed(UNFINISHED_CALL_MESSAGE).model_copy(
            update={"state": "unfinished"}
        )

    def as_result(self) -> ToolResultMessage:
        """This call as the result of an ordinary tool call."""
        return ToolResultMessage(
            tool_call_id=self.id,
            tool_name=self.tool_name,
            content=self.content,
            details=self.details,
            is_error=self.is_error,
            metadata=self.metadata,
        )


def json_text(value: JsonValue) -> str:
    """Compact JSON of a stored value; the store measures and compares this."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def entry_bytes(key: str, value: JsonValue) -> int:
    """Bytes of a key and its JSON value; a deletion (None) counts its key only."""
    return len(key.encode("utf-8")) + (
        0 if value is None else len(json_text(value).encode("utf-8"))
    )


class StoreCommit(BaseModel):
    """The store() writes of one cell that ended by itself (completed, or stopped
    at an uncaught exception), None deleting the key, and the commit's place in
    the completion order of the conversation branch."""

    model_config = ConfigDict(frozen=True)

    ordinal: int
    follows: int
    writes: Mapping[str, JsonValue]

    @cached_property
    def size_bytes(self) -> int:
        """Bytes of the values that the commit stores, which count toward the
        chat's limit on saved writes; measured once. Deleted keys do not count."""
        return sum(
            entry_bytes(key, value)
            for key, value in self.writes.items()
            if value is not None
        )


class LostStoreWrites(BaseModel):
    """Commits that the store dropped because the commit each one follows was
    never saved, as the first program after the drop reports them."""

    model_config = ConfigDict(frozen=True)

    through: int
    keys: tuple[str, ...]
    more_keys: int = 0

    @property
    def note(self) -> str:
        keys = ", ".join(self.keys)
        more = f", and {self.more_keys} more" if self.more_keys else ""
        return (
            "Store writes of an earlier program were discarded because the "
            f"program before it did not finish saving its own: {keys}{more}. "
            "load() returns the values from before those writes."
        )


STOPPED_BEFORE_END = "the program was stopped before it ended"


class DiscardedWrites(BaseModel):
    """Keys of store() writes that did not commit, and why."""

    model_config = ConfigDict(frozen=True)

    keys: tuple[str, ...]
    reason: str

    @property
    def note(self) -> str | None:
        if not self.keys:
            return None
        return f"Store writes discarded because {self.reason}: {', '.join(self.keys)}."


class CellWindow(BaseModel):
    """What a cell did in one time window."""

    stdout: str = ""
    calls: list[CodeModeCall] = Field(default_factory=list)
    commit: StoreCommit | None = None
    tool_call_count: int = 0
    result: str | None = None
    error: str | None = None


CellClosingReason = Literal["response_ended", "suspended", "interrupted"]


class CellClosing(CellWindow):
    """What a cell did after its last observation, recorded when the response
    ended or the run paused."""

    reason: CellClosingReason
    status: ClosedStatus


class CodeModeExecutionResult(CellWindow):
    """Saved result of one observation of a cell (a run or wait
    call); replay renders everything from it.

    Its window covers this observation; `closing` covers the cell after it.
    """

    type: Literal["code_mode_execution"] = "code_mode_execution"
    cell_id: int
    observation: int = 0
    code: str = ""
    status: CodeModeStatus
    duration_seconds: float = 0.0
    closing: CellClosing | None = None
    lost_store_writes: LostStoreWrites | None = None
    spilled: Annotated[SpilledOutput | None, OMITTED_WHEN_NONE] = None

    def windows(self) -> list[CellWindow]:
        """The observation's window, then its closing record's."""
        return [self] if self.closing is None else [self, self.closing]

    def all_calls(self) -> list[CodeModeCall]:
        """The calls of every window, in window order."""
        return [call for window in self.windows() for call in window.calls]

    def map_calls(self, transform: Callable[[CodeModeCall], CodeModeCall]) -> Self:
        """A copy with `transform` applied to the calls of every window."""
        closing = self.closing
        return self.model_copy(
            update={
                "calls": [transform(call) for call in self.calls],
                "closing": None
                if closing is None
                else closing.model_copy(
                    update={"calls": [transform(call) for call in closing.calls]}
                ),
            }
        )


def code_mode_results(
    messages: Iterable[Message],
) -> list[tuple[ToolResultMessage, CodeModeExecutionResult]]:
    """The saved code mode observations among `messages`, with their details."""
    return [
        (message, message.details)
        for message in messages
        if isinstance(message, ToolResultMessage)
        and isinstance(message.details, CodeModeExecutionResult)
    ]


class CodeModeCallStarted(BaseModel):
    """A call the program started; it has no result yet."""

    type: Literal["code_mode_call_started"] = "code_mode_call_started"
    call: CodeModeCall


class CodeModeCallProgress(BaseModel):
    """Progress details of an inner tool, forwarded unchanged."""

    type: Literal["code_mode_call_progress"] = "code_mode_call_progress"
    index: int
    content: str = ""
    details: SerializeAsAny[BaseModel] | None = None


class CodeModeCallFinished(BaseModel):
    type: Literal["code_mode_call_finished"] = "code_mode_call_finished"
    call: CodeModeCall


class CodeModeStdout(BaseModel):
    """New text the program printed."""

    type: Literal["code_mode_stdout"] = "code_mode_stdout"
    text: str


CellEvent = (
    CodeModeCallStarted | CodeModeCallProgress | CodeModeCallFinished | CodeModeStdout
)


MAX_CPU_SECONDS = 30.0


class SandboxLimits(BaseModel):
    model_config = ConfigDict(frozen=True)

    lifetime_seconds: float = Field(default=900.0, gt=0)
    max_tool_calls: int = Field(default=100, gt=0)
    max_output_chars: int = Field(default=640_000, gt=0)
    # Bytes of compact JSON in the host copy of the last expression's value;
    # bounds host memory before the copy's repr() is cut to max_output_chars.
    # UTF-8 uses at most 4 bytes per character.
    max_result_bytes: int = Field(default=4 * 640_000, gt=0)
    max_memory_bytes: int = Field(default=128 * 1024 * 1024, gt=0)
    max_cpu_seconds: float = Field(default=MAX_CPU_SECONDS, gt=0, le=MAX_CPU_SECONDS)


class ExternalCall(BaseModel):
    """A tool function call made by the program."""

    model_config = ConfigDict(frozen=True)

    index: int
    function_name: str
    kwargs: dict[str, object]


class SandboxResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    status: SandboxStatus
    result: str | None = None
    error: str | None = None
    duration_seconds: float = 0.0
    type_check_notes: str | None = None
    commits_store: bool = False
    unawaited_calls: tuple[ExternalCall, ...] = ()
    unstarted_calls: tuple[ExternalCall, ...] = ()


class TypeDiagnostic(BaseModel):
    """One diagnostic line from the type checker."""

    model_config = ConfigDict(frozen=True)

    code: str
    message: str
    line: str


class PendingCall(BaseModel):
    """A tool call of the program that has not returned its result to it."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    external: ExternalCall
    future: Future[object] | None = None
    awaits_input: bool = False


class ProgramWaiting(BaseModel):
    """A program waiting on tool calls or sleeps, on its worker."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    state: FutureSnapshot | FunctionSnapshot

    @property
    def call_ids(self) -> list[int]:
        state = self.state
        if isinstance(state, FunctionSnapshot):
            return [state.call_id]
        return list(state.pending_call_ids)


class ProgramSuspended(BaseModel):
    """A waiting program dumped so that its worker could be returned; its bytes
    count against MAX_SUSPENDED_BYTES until it is loaded."""

    model_config = ConfigDict(frozen=True)

    snapshot: bytes
    call_ids: list[int]


class ProgramState(BaseModel):
    """What a parked program needs besides its dump to continue."""

    model_config = ConfigDict(frozen=True)

    waiting: dict[int, ExternalCall]
    tool_calls: int
    elapsed_seconds: float
    type_check_notes: str | None = None


class ParkedProgram(BaseModel):
    """A program dumped while it waits only for calls that wait for the user's
    input, so it can continue in any process (`sandbox.execute_program`)."""

    model_config = ConfigDict(frozen=True)

    state: ProgramState
    snapshot: bytes


class SavedProgram(BaseModel):
    """A parked program as its cell keeps it. The dump stays in memory until
    the run's checkpoint saves it in the file store (`persist_checkpoint_files`)."""

    state: ProgramState
    dump: SavedChatFile
    # The Monty version that made the dump; another version cannot load it.
    monty_version: str
    parameters: dict[str, dict[str, JsonValue]]


class ProgramCompleted(BaseModel):
    model_config = ConfigDict(frozen=True)

    output: object


class ProgramStopped(BaseModel):
    model_config = ConfigDict(frozen=True)

    status: SandboxStatus
    error: str
    raised: bool = False


class StoreSnapshot(BaseModel):
    """The store after a set of commits."""

    model_config = ConfigDict(frozen=True)

    values: Mapping[str, JsonValue]
    committed_bytes: int = 0
    last_ordinal: int = 0
    last_applied: int = 0
    dropped: tuple[StoreCommit, ...] = ()


class StubParameter(BaseModel):
    """One argument of a tool function stub."""

    model_config = ConfigDict(frozen=True)

    python_name: str
    annotation: str
    required: bool
    nullable: bool
    description: str

    @property
    def has_default(self) -> bool:
        return not self.required or self.nullable


class StubResultType(BaseModel):
    """The return annotation of a tool function stub and the declarations of
    the types it names."""

    model_config = ConfigDict(frozen=True)

    annotation: str
    declarations: tuple[str, ...]


class SchemaRefBudget(BaseModel):
    """`$ref` resolutions spent while one stub types a JSON Schema."""

    total: int = 0


class SchemaType(BaseModel):
    """A JSON Schema as a Python type annotation, and whether it accepts null.

    One walk decides both, so a stub's type and how a call sends None agree.
    An annotation of Any can still accept null.
    """

    model_config = ConfigDict(frozen=True)

    annotation: str
    nullable: bool


class SearchableFunction(BaseModel):
    """A deferred function as the program search matches and returns it."""

    model_config = ConfigDict(frozen=True)

    name: str
    description: str
    stub: str
    text: str
    parameter_text: str


class CellCallRecord(BaseModel):
    """A nested call of a cell."""

    call: CodeModeCall
    # The windows in which the call started and ended; None while it runs.
    started_in: int
    ended_in: int | None = None
    thread_alive: bool = True

    def in_window(self, window: int) -> bool:
        """Whether the window reports the call: it ended in it, or still runs."""
        return self.ended_in is None or self.ended_in == window


class CellObserver(BaseModel):
    """The tool call that observes a cell."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    invocation: ToolInvocation
    number: int
    max_chars: int


class ObservationCut(BaseModel):
    """An ended observation, taken under the cell lock and formatted after it, so
    cutting large output does not hold up the cell."""

    model_config = ConfigDict(frozen=True)

    call_id: str
    details: CodeModeExecutionResult
    saved: CodeModeExecutionResult
    max_chars: int
    cell_calls: list[CodeModeCall]
    end: SandboxResult | None
    discarded: DiscardedWrites | None
    elided_chars: int


class SavedObserver(BaseModel):
    """The observation of a saved cell that waits for the user's input: its
    call, number and output budget."""

    call_id: str
    number: int
    max_chars: int


class SavedCodeCell(BaseModel):
    """A cell whose program parked for the user's input, saved with the
    suspended run (`CodeCells.saved`)."""

    cell_id: int
    call_id: str
    code: str
    limits: SandboxLimits
    observations: int
    window: int
    observer: SavedObserver | None
    calls: list[CellCallRecord]
    requests: dict[int, NestedInputRequest]
    saved_chars: int
    stdout: str
    lost_store_writes: LostStoreWrites | None
    store: StoreSnapshot
    store_writes: dict[str, JsonValue]
    citations: dict[int, str]
    staged_files: list[SavedChatFile]
    program: SavedProgram
