from datetime import datetime
from enum import Enum
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, Field, JsonValue, PrivateAttr

from onyx.chat.mention_models import RecordedMention
from onyx.context.search.models import RecheckNotice, SearchDoc
from onyx.db.enums import IntegrationKind
from onyx.server.features.sandbox.models import ExecCompletionName
from onyx.server.query_and_chat.placement import Placement
from onyx.tools.models import (
    CustomToolErrorInfo,
    GeneratedImage,
    LegacyMemoryResult,
    MemoryResult,
    MemoryStepCommand,
    ToolResultFile,
)
from onyx.tools.tool_implementations.code_mode.models import CodeModeStatus
from onyx.tools.tool_implementations.question.models import (
    ElicitationPrompt,
    ToolQuestion,
    ToolQuestionAnswer,
)
from onyx.tools.tool_implementations.sandbox.models import (
    ApplyPatchFileChange,
    ChangedSkill,
    FileToolName,
    PublishedFileView,
    PublishedPageVersion,
    PublishFileArgument,
)


class StreamingError(BaseModel):
    error: str
    stack_trace: str | None = None
    error_code: str | None = None
    is_retryable: bool = True
    details: dict | None = None
    _from_llm: bool = PrivateAttr(default=False)


class StreamCursor(BaseModel):
    """A complete cache prefix that the client can retain with its rendered content."""

    stream_id: int
    next_cursor: int
    replay_complete: bool


class StreamingType(Enum):
    """Enum defining all streaming packet types. This is the single source of truth for type strings."""

    SECTION_END = "section_end"
    QUIET_END = "quiet_end"
    STOP = "stop"
    CONTEXT_COMPACTION = "context_compaction"
    ERROR = "error"
    CHAT_HEARTBEAT = "chat_heartbeat"

    MESSAGE_START = "message_start"
    MESSAGE_DELTA = "message_delta"
    USER_MESSAGE = "user_message"
    INTEGRATION_CONNECTED = "integration_connected"
    SEARCH_TOOL_START = "search_tool_start"
    SEARCH_TOOL_QUERIES_DELTA = "search_tool_queries_delta"
    SEARCH_TOOL_FILTER_DELTA = "search_tool_filter_delta"
    SEARCH_TOOL_DOCUMENTS_DELTA = "search_tool_documents_delta"
    OPEN_URL_START = "open_url_start"
    OPEN_URL_URLS = "open_url_urls"
    OPEN_URL_DOCUMENTS = "open_url_documents"
    IMAGE_GENERATION_START = "image_generation_start"
    IMAGE_GENERATION_HEARTBEAT = "image_generation_heartbeat"
    IMAGE_GENERATION_FINAL = "image_generation_final"
    WIDGET_GUIDE_START = "widget_guide_start"
    SHOW_WIDGET_START = "show_widget_start"
    PYTHON_TOOL_START = "python_tool_start"
    PYTHON_TOOL_DELTA = "python_tool_delta"
    CUSTOM_TOOL_START = "custom_tool_start"
    CUSTOM_TOOL_ARGS = "custom_tool_args"
    CUSTOM_TOOL_DELTA = "custom_tool_delta"
    TOOL_APPROVAL_REQUEST = "tool_approval_request"
    TOOL_APPROVAL_RESOLVED = "tool_approval_resolved"
    TOOL_QUESTION_REQUEST = "tool_question_request"
    TOOL_QUESTION_RESOLVED = "tool_question_resolved"
    REPLAY_END = "replay_end"
    FILE_READER_START = "file_reader_start"
    FILE_READER_RESULT = "file_reader_result"
    REASONING_START = "reasoning_start"
    REASONING_DELTA = "reasoning_delta"
    REASONING_DONE = "reasoning_done"
    CITATION_INFO = "citation_info"
    TOOL_CALL_DEBUG = "tool_call_debug"
    TOOL_CALL_ARGUMENT_DELTA = "tool_call_argument_delta"

    MEMORY_TOOL_START = "memory_tool_start"
    MEMORY_TOOL_DELTA = "memory_tool_delta"
    MEMORY_TOOL_NO_ACCESS = "memory_tool_no_access"

    POSTGRES_TOOL_START = "postgres_tool_start"
    POSTGRES_TOOL_DOCUMENTS = "postgres_tool_documents"

    DEEP_RESEARCH_PLAN_START = "deep_research_plan_start"
    DEEP_RESEARCH_PLAN_DELTA = "deep_research_plan_delta"
    RESEARCH_AGENT_START = "research_agent_start"
    INTERMEDIATE_REPORT_START = "intermediate_report_start"
    INTERMEDIATE_REPORT_DELTA = "intermediate_report_delta"
    INTERMEDIATE_REPORT_CITED_DOCS = "intermediate_report_cited_docs"

    CODE_MODE_START = "code_mode_start"
    CODE_MODE_DELTA = "code_mode_delta"

    EXEC_COMMAND_START = "exec_command_start"
    WRITE_STDIN_START = "write_stdin_start"
    EXEC_OUTPUT_DELTA = "exec_output_delta"
    EXEC_END = "exec_end"
    FILE_TOOL_PROGRESS = "file_tool_progress"
    APPLY_PATCH_START = "apply_patch_start"
    APPLY_PATCH_END = "apply_patch_end"
    PUBLISH_FILES_START = "publish_files_start"
    PUBLISH_FILES_END = "publish_files_end"


class BaseObj(BaseModel):
    type: str = ""


class SectionEnd(BaseObj):
    type: Literal["section_end"] = StreamingType.SECTION_END.value


# The response's own agent ended its turn with no answer after the answers of
# the agents that its question named, and its steps only read: the chat shows
# nothing of it.
class QuietEnd(BaseObj):
    type: Literal["quiet_end"] = StreamingType.QUIET_END.value


# The stop reason of a response whose run waits for the user: approval
# decisions or answers to its questions. It continues in a new stream after them.
AWAITING_USER = "awaiting_user"
APPROVAL_EXPIRED = "approval_expired"
# A user's Stop ended the response.
USER_CANCELLED = "user_cancelled"


class OverallStop(BaseObj):
    type: Literal["stop"] = StreamingType.STOP.value
    stop_reason: str | None = None


# The response summarized or cut older history to fit the model's input.
class ContextCompaction(BaseObj):
    type: Literal["context_compaction"] = StreamingType.CONTEXT_COMPACTION.value


# Ends the replayed prefix of a stream that continues a suspended response:
# the packets before it repeat the saved output, the packets after it are live.
class ReplayEnd(BaseObj):
    type: Literal["replay_end"] = StreamingType.REPLAY_END.value


class PacketException(BaseObj):
    type: Literal["error"] = StreamingType.ERROR.value

    # The stream buffer stores packets without the exception, so a reader of
    # the buffer (a resumed Slack answer) gets this placeholder.
    exception: Exception = Field(
        default_factory=lambda: Exception("The tool failed"), exclude=True
    )
    model_config = {"arbitrary_types_allowed": True}


# Payload-less keepalive so idle proxies don't kill an otherwise-silent stream
class ChatHeartbeat(BaseObj):
    type: Literal["chat_heartbeat"] = StreamingType.CHAT_HEARTBEAT.value


class UserMessagePacket(BaseObj):
    type: Literal["user_message"] = StreamingType.USER_MESSAGE.value
    id: str
    message: str
    mentions: list[RecordedMention]


# The user connected an app from a connect card, and the step after this
# packet is the first that knows of it.
class IntegrationConnected(BaseObj):
    type: Literal["integration_connected"] = StreamingType.INTEGRATION_CONNECTED.value
    # The ID of the step input that told the model.
    id: str
    name: str


class ReasoningStart(BaseObj):
    type: Literal["reasoning_start"] = StreamingType.REASONING_START.value


class ReasoningDelta(BaseObj):
    type: Literal["reasoning_delta"] = StreamingType.REASONING_DELTA.value

    reasoning: str


class ReasoningDone(BaseObj):
    type: Literal["reasoning_done"] = StreamingType.REASONING_DONE.value


class AgentResponseStart(BaseObj):
    type: Literal["message_start"] = StreamingType.MESSAGE_START.value

    final_documents: list[SearchDoc] | None = None
    pre_answer_processing_seconds: float | None = None


class AgentResponseDelta(BaseObj):
    type: Literal["message_delta"] = StreamingType.MESSAGE_DELTA.value

    content: str


class CitationInfo(BaseObj):
    type: Literal["citation_info"] = StreamingType.CITATION_INFO.value

    citation_number: int
    # The document id of the SearchDoc (same as the field stored in the DB)
    # This is the actual document id from the connector, not the int id
    document_id: str


class ToolCallDebug(BaseObj):
    type: Literal["tool_call_debug"] = StreamingType.TOOL_CALL_DEBUG.value

    tool_call_id: str
    tool_name: str
    tool_args: dict[str, Any]


class SearchToolStart(BaseObj):
    type: Literal["search_tool_start"] = StreamingType.SEARCH_TOOL_START.value

    is_internet_search: bool = False


class SearchToolQueriesDelta(BaseObj):
    type: Literal["search_tool_queries_delta"] = (
        StreamingType.SEARCH_TOOL_QUERIES_DELTA.value
    )

    queries: list[str]


# Filters applied to this internal search. Empty `sources` == scope not narrowed
# (searched everything); either time bound may be absent (open-ended).
class SearchToolFilterDelta(BaseObj):
    type: Literal["search_tool_filter_delta"] = (
        StreamingType.SEARCH_TOOL_FILTER_DELTA.value
    )

    sources: list[str] = []
    time_filter_start: datetime | None = None
    time_filter_end: datetime | None = None
    # Personal index: results of a connector that the re-check left out, and
    # why. The card shows them under the search step; CREDENTIAL_ERROR shows
    # Reconnect. Each packet holds all notices so far, as `sources` does.
    recheck_notices: list[RecheckNotice] = []


class SearchToolDocumentsDelta(BaseObj):
    type: Literal["search_tool_documents_delta"] = (
        StreamingType.SEARCH_TOOL_DOCUMENTS_DELTA.value
    )

    # This cannot be the SavedSearchDoc as this is yielded by the SearchTool directly
    # which does not save documents to the DB.
    documents: list[SearchDoc]


class OpenUrlStart(BaseObj):
    """Signal that OpenURL tool has started."""

    type: Literal["open_url_start"] = StreamingType.OPEN_URL_START.value


class OpenUrlUrls(BaseObj):
    """URLs to be fetched (sent before crawling begins)."""

    type: Literal["open_url_urls"] = StreamingType.OPEN_URL_URLS.value

    urls: list[str]


class OpenUrlDocuments(BaseObj):
    """Final documents after crawling completes."""

    type: Literal["open_url_documents"] = StreamingType.OPEN_URL_DOCUMENTS.value

    documents: list[SearchDoc]
    urls: list[str] = Field(default_factory=list)


# Image generation starting, needs to allocate a placeholder block for it on the UI
class ImageGenerationToolStart(BaseObj):
    type: Literal["image_generation_start"] = StreamingType.IMAGE_GENERATION_START.value


# Since image generation can take a while
# we send a heartbeat to the frontend to keep the UI/connection alive
class ImageGenerationToolHeartbeat(BaseObj):
    type: Literal["image_generation_heartbeat"] = (
        StreamingType.IMAGE_GENERATION_HEARTBEAT.value
    )


class ImageGenerationFinal(BaseObj):
    type: Literal["image_generation_final"] = StreamingType.IMAGE_GENERATION_FINAL.value

    images: list[GeneratedImage]


class WidgetGuideStart(BaseObj):
    """A call of the widget guide, whatever name its model family calls it."""

    type: Literal["widget_guide_start"] = StreamingType.WIDGET_GUIDE_START.value

    modules: list[str]


class ShowWidgetStart(BaseObj):
    """A visual that the model drew. The saved call arguments hold it, so a
    reload builds the same packet. `complete` is false for a call that
    stopped while the model wrote it; the code is then partial."""

    type: Literal["show_widget_start"] = StreamingType.SHOW_WIDGET_START.value

    title: str
    widget_code: str
    complete: bool


class PythonToolStart(BaseObj):
    type: Literal["python_tool_start"] = StreamingType.PYTHON_TOOL_START.value
    code: str


class PythonToolDelta(BaseObj):
    type: Literal["python_tool_delta"] = StreamingType.PYTHON_TOOL_DELTA.value

    stdout: str = ""
    stderr: str = ""
    file_ids: list[str] = []
    exit_code: int | None = None


# Custom tool being called, first allocate a placeholder block for it on the UI
class CustomToolStart(BaseObj):
    type: Literal["custom_tool_start"] = StreamingType.CUSTOM_TOOL_START.value

    # The name the model calls; custom and MCP tools use a qualified name.
    tool_name: str
    display_name: str
    tool_id: int | None = None


class CustomToolArgs(BaseObj):
    type: Literal["custom_tool_args"] = StreamingType.CUSTOM_TOOL_ARGS.value

    tool_name: str
    tool_args: dict[str, Any]


class CustomToolDelta(BaseObj):
    type: Literal["custom_tool_delta"] = StreamingType.CUSTOM_TOOL_DELTA.value

    tool_name: str
    tool_id: int | None = None
    integration_id: int | None = None
    # "mcp" for an MCP tool, whose payload the chat shows without its wrapper.
    integration_kind: IntegrationKind | None = None
    response_type: str
    data: dict | list | str | int | float | bool | None = None
    file_ids: list[str] | None = None
    # The names and types of `file_ids`, when the tool knows them.
    files: list[ToolResultFile] | None = None
    error: CustomToolErrorInfo | None = None


class ToolCallArgumentDelta(BaseObj):
    type: Literal["tool_call_argument_delta"] = (
        StreamingType.TOOL_CALL_ARGUMENT_DELTA.value
    )

    tool_type: str
    argument_deltas: dict[str, Any]


class FileToolProgress(BaseObj):
    """The files a file tool call's arguments name while the model streams
    them; the call's start packet follows. A call sends one only when the
    files change. A `write` or `edit` card names its file; an `apply_patch`
    card shows the count and list of files.
    """

    type: Literal["file_tool_progress"] = StreamingType.FILE_TOOL_PROGRESS.value
    tool_name: FileToolName
    # The files the arguments name so far, in order.
    paths: list[str]


class FileReaderStart(BaseObj):
    type: Literal["file_reader_start"] = StreamingType.FILE_READER_START.value


class FileReaderResult(BaseObj):
    type: Literal["file_reader_result"] = StreamingType.FILE_READER_RESULT.value

    file_name: str
    file_id: str
    start_char: int
    end_char: int
    total_chars: int
    preview_start: str = ""
    preview_end: str = ""


class MemoryToolStart(BaseObj):
    type: Literal["memory_tool_start"] = StreamingType.MEMORY_TOOL_START.value

    command: MemoryStepCommand | None = None
    path: str | None = None
    query: str | None = None


class MemoryToolDelta(BaseObj):
    type: Literal["memory_tool_delta"] = StreamingType.MEMORY_TOOL_DELTA.value

    command: MemoryStepCommand
    path: str | None = None
    query: str | None = None
    # Whether the call changed memory; None for a saved call that did not
    # report it.
    changed: bool | None = None

    @classmethod
    def from_details(
        cls, details: MemoryResult | LegacyMemoryResult
    ) -> "MemoryToolDelta":
        """The step's change from a memory call's result; the earlier
        single-entry tool only added to MEMORY.md."""
        if isinstance(details, MemoryResult):
            return cls(
                command=details.command,
                path=details.path,
                query=details.query,
                changed=details.changed,
            )
        return cls(command="append", path="MEMORY.md", changed=True)


class MemoryToolNoAccess(BaseObj):
    type: Literal["memory_tool_no_access"] = StreamingType.MEMORY_TOOL_NO_ACCESS.value


class PostgresToolStart(BaseObj):
    type: Literal["postgres_tool_start"] = StreamingType.POSTGRES_TOOL_START.value

    query: dict[str, JsonValue] = Field(default_factory=dict)


class PostgresToolDocuments(BaseObj):
    type: Literal["postgres_tool_documents"] = (
        StreamingType.POSTGRES_TOOL_DOCUMENTS.value
    )
    documents: list[SearchDoc]
    # Set for a failed query, which has no documents: the tool's rejection
    # text, or empty for a failure whose text is a raw exception.
    error: str | None = None


class DeepResearchPlanStart(BaseObj):
    type: Literal["deep_research_plan_start"] = (
        StreamingType.DEEP_RESEARCH_PLAN_START.value
    )


class DeepResearchPlanDelta(BaseObj):
    type: Literal["deep_research_plan_delta"] = (
        StreamingType.DEEP_RESEARCH_PLAN_DELTA.value
    )

    content: str


class ResearchAgentStart(BaseObj):
    type: Literal["research_agent_start"] = StreamingType.RESEARCH_AGENT_START.value
    research_task: str


class IntermediateReportStart(BaseObj):
    type: Literal["intermediate_report_start"] = (
        StreamingType.INTERMEDIATE_REPORT_START.value
    )


class IntermediateReportDelta(BaseObj):
    type: Literal["intermediate_report_delta"] = (
        StreamingType.INTERMEDIATE_REPORT_DELTA.value
    )
    content: str


class IntermediateReportCitedDocs(BaseObj):
    type: Literal["intermediate_report_cited_docs"] = (
        StreamingType.INTERMEDIATE_REPORT_CITED_DOCS.value
    )
    cited_docs: list[SearchDoc] | None = None


class CodeModeStart(BaseObj):
    """Starts one observation of a cell: a run or a wait call."""

    type: Literal["code_mode_start"] = StreamingType.CODE_MODE_START.value
    # Empty for a wait call.
    code: str
    cell_id: int | None = None
    # 0 starts a cell (a run call); 1 continues one (a wait call). The final delta
    # carries the exact observation number.
    observation: int = 0


class CodeModeDelta(BaseObj):
    type: Literal["code_mode_delta"] = StreamingType.CODE_MODE_DELTA.value
    # Appended to the stdout shown so far, or replaces it when `replace_stdout` is set.
    stdout: str = ""
    replace_stdout: bool = False
    result: str | None = None
    error: str | None = None
    # Set only on the final delta.
    status: CodeModeStatus | None = None
    duration_seconds: float | None = None
    tool_call_count: int | None = None
    # Keys the program saved with store(); set only on the final delta.
    stored_keys: list[str] | None = None
    # The cell and the observation number; set only on the final delta.
    cell_id: int | None = None
    observation: int | None = None
    response_ended: bool = False


class ExecCommandStart(BaseObj):
    type: Literal["exec_command_start"] = StreamingType.EXEC_COMMAND_START.value
    cmd: str
    workdir: str | None = None


class WriteStdinStart(BaseObj):
    type: Literal["write_stdin_start"] = StreamingType.WRITE_STDIN_START.value
    session_id: str
    chars: str


# Live output of the shell tools (stdout and stderr in arrival
# order): a preview that exec_end's output replaces.
class ExecOutputDelta(BaseObj):
    type: Literal["exec_output_delta"] = StreamingType.EXEC_OUTPUT_DELTA.value
    text: str


class ExecEnd(BaseObj):
    type: Literal["exec_end"] = StreamingType.EXEC_END.value
    # The output that the model got (cut to its character budget, head and
    # tail), or, when it went to the sandbox VM, its head and tail with a
    # plain note. None only with an error.
    output: str | None = None
    exit_code: int | None = None
    completion: ExecCompletionName | None = None
    session_id: str | None = None
    wall_time_seconds: float | None = None
    truncated: bool = False
    error: str | None = None


class ApplyPatchStart(BaseObj):
    type: Literal["apply_patch_start"] = StreamingType.APPLY_PATCH_START.value
    patch: str
    # The file tool that made the change; it names the card.
    tool_name: FileToolName


class ApplyPatchEnd(BaseObj):
    type: Literal["apply_patch_end"] = StreamingType.APPLY_PATCH_END.value
    files: list[ApplyPatchFileChange] = []
    # Set when the patch failed; no file changed then, unless a write failed.
    error: str | None = None
    # The skills that a skill file tool call created or saved; None for the
    # sandbox file tools.
    skills: list[ChangedSkill] | None = None


class PublishFilesStart(BaseObj):
    type: Literal["publish_files_start"] = StreamingType.PUBLISH_FILES_START.value
    # Empty when the arguments are not valid, for example cut off.
    files: list[PublishFileArgument] = []
    description: str | None = None


class PublishFilesEnd(BaseObj):
    type: Literal["publish_files_end"] = StreamingType.PUBLISH_FILES_END.value
    # In the order of the start's files; each downloads from /chat/file/{file_id}.
    files: list[PublishedFileView] = []
    # Set by a publish to a hosted page. An editor's publish has no files.
    page: PublishedPageVersion | None = None
    # Set when the call failed; it published no file then.
    error: str | None = None


# A tool call waits for the user's decision; placed with the call's tool packets.
class ToolApprovalRequest(BaseObj):
    type: Literal["tool_approval_request"] = StreamingType.TOOL_APPROVAL_REQUEST.value

    approval_id: str
    tool_call_id: str
    tool_name: str
    display_name: str
    arguments: dict[str, JsonValue]
    can_approve_for_chat: bool = True
    # The background agent that asks; its request shows in the reply's call
    # that started the agent and waits whether or not the reply ended. None for
    # the reply's own runs.
    agent_name: str | None = None
    # An app request of the command that an exec_command or write_stdin call
    # waits on: the card offers "approve for this command" in place of "approve
    # for this chat", which it never offers.
    can_approve_for_command: bool = False
    app_name: str | None = None
    expires_at: datetime | None = None
    # Why a plugin hook asked to confirm the call. None when no hook asked.
    reason: str | None = None


# How a tool approval request ended: the user's decision, an approval of the
# action for the rest of the chat session (approved_for_chat: this request's or
# an earlier request's) or of a command (approved_for_command), an approval
# that the action policy blocked or a request deleted with its tool's server
# (disabled), or the call stopped waiting because its run or program stopped.
ToolApprovalOutcome = Literal[
    "approved",
    "approved_for_chat",
    "approved_for_command",
    "rejected",
    "disabled",
    "cancelled",
]


class ToolApprovalResolved(BaseObj):
    type: Literal["tool_approval_resolved"] = StreamingType.TOOL_APPROVAL_RESOLVED.value

    approval_id: str
    outcome: ToolApprovalOutcome
    # The Auto Approve Model approved the call ("approved"), so a client that
    # does not know the flag shows a usual approval.
    auto_approved: bool = False
    # The model's reason for an auto approval.
    reason: str | None = None


# A question call waits for the user's answers; placed at the call.
class ToolQuestionRequest(BaseObj):
    type: Literal["tool_question_request"] = StreamingType.TOOL_QUESTION_REQUEST.value

    question_request_id: str
    tool_call_id: str
    questions: list[ToolQuestion]
    # The background agent that asks; its questions show in the reply's call
    # that started the agent and wait whether or not the reply ended. None for
    # the reply's own runs.
    agent_name: str | None = None
    # The MCP server that asks with its form, and the form's Markdown
    # message; None for the other questions.
    elicitation: ElicitationPrompt | None = None


# How a question call ended: answered on its card (`answers`) or by a message
# that the user typed in the chat (`message`), or cancelled because its run
# stopped first.
class ToolQuestionResolved(BaseObj):
    type: Literal["tool_question_resolved"] = StreamingType.TOOL_QUESTION_RESOLVED.value

    question_request_id: str
    outcome: Literal["answered", "declined", "cancelled"]
    answered_via: Literal["card", "message"] | None = None
    answers: list[ToolQuestionAnswer] | None = None
    message: str | None = None


PacketObj = Union[
    UserMessagePacket,
    IntegrationConnected,
    OverallStop,
    ContextCompaction,
    SectionEnd,
    QuietEnd,
    PacketException,
    ChatHeartbeat,
    AgentResponseStart,
    AgentResponseDelta,
    SearchToolStart,
    SearchToolQueriesDelta,
    SearchToolFilterDelta,
    SearchToolDocumentsDelta,
    ImageGenerationToolStart,
    ImageGenerationToolHeartbeat,
    ImageGenerationFinal,
    WidgetGuideStart,
    ShowWidgetStart,
    OpenUrlStart,
    OpenUrlUrls,
    OpenUrlDocuments,
    PythonToolStart,
    PythonToolDelta,
    CustomToolStart,
    CustomToolArgs,
    CustomToolDelta,
    ToolApprovalRequest,
    ToolApprovalResolved,
    ToolQuestionRequest,
    ToolQuestionResolved,
    ReplayEnd,
    FileReaderStart,
    FileReaderResult,
    MemoryToolStart,
    MemoryToolDelta,
    MemoryToolNoAccess,
    PostgresToolStart,
    PostgresToolDocuments,
    ReasoningStart,
    ReasoningDelta,
    ReasoningDone,
    CitationInfo,
    ToolCallDebug,
    ToolCallArgumentDelta,
    DeepResearchPlanStart,
    DeepResearchPlanDelta,
    ResearchAgentStart,
    IntermediateReportStart,
    IntermediateReportDelta,
    IntermediateReportCitedDocs,
    CodeModeStart,
    CodeModeDelta,
    ExecCommandStart,
    WriteStdinStart,
    ExecOutputDelta,
    ExecEnd,
    FileToolProgress,
    ApplyPatchStart,
    ApplyPatchEnd,
    PublishFilesStart,
    PublishFilesEnd,
]


class Packet(BaseModel):
    placement: Placement

    obj: Annotated[PacketObj, Field(discriminator="type")]


def heartbeat_packet() -> Packet:
    """Keepalive for silent stretches; carries no run state."""
    return Packet(placement=Placement(turn_index=0), obj=ChatHeartbeat())
