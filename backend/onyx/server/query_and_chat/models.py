from datetime import datetime
from enum import Enum
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    field_validator,
    model_validator,
)

from onyx.agents.models import MessageDelivery, RunStatus
from onyx.browser_extension.models import (
    CommandResult,
    GrantReport,
    GrantTab,
    Installation,
)
from onyx.chat.mention_models import Mentions, RecordedMention
from onyx.configs.constants import DocumentSource, MessageType, QAFeedbackType
from onyx.context.search.models import BaseFilters, SavedSearchDoc, SearchDoc, Tag
from onyx.db.enums import (
    ApprovalDecidedVia,
    ApprovalDecision,
    ChatSessionSharedStatus,
    HostedPageRole,
    HostedPageShareRole,
)
from onyx.db.models import ChatSession
from onyx.file_store.models import FileDescriptor
from onyx.llm.models import GenerationRequestParams
from onyx.llm.override_models import LLMOverride
from onyx.server.features.action_policies.models import DecisionBody
from onyx.server.query_and_chat.streaming_models import Packet, StreamingError
from onyx.tools.models import ToolOptions
from onyx.tools.tool_implementations.question.models import ToolQuestionAnswer
from onyx.tools.tool_implementations.sandbox.models import (
    PUBLISH_FILES_MAX_TITLE_CHARS,
    BrowserTarget,
    PublishedFileView,
)
from onyx.utils.datetime import is_known_timezone
from onyx.utils.logger import setup_logger
from onyx.utils.postgres_sanitization import sanitize_string

logger = setup_logger()

AUTO_PLACE_AFTER_LATEST_MESSAGE = -1


class MessageOrigin(str, Enum):
    """Origin of a chat message, for telemetry. The Slack and Discord bot
    origins also keep the sandbox tools out of the turn, and
    OTHER_SURFACE_ORIGINS keeps rich answers out of it."""

    WEBAPP = "webapp"
    CHROME_EXTENSION = "chrome_extension"
    API = "api"
    SLACKBOT = "slackbot"
    WIDGET = "widget"
    DISCORDBOT = "discordbot"
    MOBILE = "mobile"
    DESKTOP = "desktop"
    UNKNOWN = "unknown"
    UNSET = "unset"


# Turns of a chat that another surface shows: the website widget, the Slack and
# Discord bots, the desktop launcher's quick answers and API callers. They get
# no rich answers (Mermaid diagrams and visuals). Every other turn belongs to
# an Onyx chat session, which the web app, the extension and the desktop app
# render, so a user who moves between phone and web gets the same answers.
OTHER_SURFACE_ORIGINS = frozenset(
    {
        MessageOrigin.WIDGET,
        MessageOrigin.SLACKBOT,
        MessageOrigin.DISCORDBOT,
        MessageOrigin.DESKTOP,
        MessageOrigin.API,
    }
)


class MessageResponseIDInfo(BaseModel):
    user_message_id: int | None
    reserved_assistant_message_id: int
    mentions: list[RecordedMention]


class ModelResponseSlot(BaseModel):
    """Pairs a reserved assistant message ID with its model display name."""

    message_id: int
    model_name: str


class MultiModelMessageResponseIDInfo(BaseModel):
    """Sent at the start of a multi-model streaming response.
    Contains the user message ID and one slot per model being run in parallel."""

    user_message_id: int | None
    responses: list[ModelResponseSlot]
    mentions: list[RecordedMention]


def response_id_info(
    user_message_id: int | None,
    responses: list[ModelResponseSlot],
    mentions: list[RecordedMention],
) -> "MessageResponseIDInfo | MultiModelMessageResponseIDInfo":
    """The packet that names a turn's saved question and reserved responses."""
    if len(responses) > 1:
        return MultiModelMessageResponseIDInfo(
            user_message_id=user_message_id,
            responses=responses,
            mentions=mentions,
        )
    return MessageResponseIDInfo(
        user_message_id=user_message_id,
        reserved_assistant_message_id=responses[0].message_id,
        mentions=mentions,
    )


class SourceTag(Tag):
    source: DocumentSource


class TagResponse(BaseModel):
    tags: list[SourceTag]


class UpdateChatSessionThreadRequest(BaseModel):
    chat_session_id: UUID
    new_alternate_model: str


class UpdateChatSessionTemperatureRequest(BaseModel):
    chat_session_id: UUID
    temperature_override: float


class UpdateChatSessionReasoningRequest(BaseModel):
    chat_session_id: UUID
    reasoning_effort_override: str | None = None


class ChatSessionCreationRequest(BaseModel):
    persona_id: int = 0
    description: str | None = None
    project_id: int | None = None
    # Start the session incognito. Refused with an error when incognito is
    # unavailable, never silently downgraded to an ordinary chat.
    incognito: bool = False
    # The id the client already used when uploading, so this session owns those
    # files. Ignored unless incognito.
    incognito_session_id: UUID | None = None


class ChatFeedbackRequest(BaseModel):
    chat_message_id: int
    is_positive: bool | None = None
    feedback_text: str | None = None
    predefined_feedback: str | None = None

    @model_validator(mode="after")
    def check_is_positive_or_feedback_text(self) -> "ChatFeedbackRequest":
        if self.is_positive is None and self.feedback_text is None:
            raise ValueError("Empty feedback received.")
        return self


# NOTE: This model is used for the core flow of the Onyx application, any changes to it should be reviewed and approved by an
# experienced team member. It is very important to 1. avoid bloat and 2. that this remains backwards compatible across versions.
class ChromeContext(BaseModel):
    """Where the Onyx extension's side panel sends a message from: its
    installation, window and active tab."""

    installation_id: UUID
    window_id: int
    tab_id: int


class SendMessageRequest(BaseModel):
    message: str

    llm_override: LLMOverride | None = None
    llm_overrides: list[LLMOverride] | None = None

    # The tools, plugins and search filters for this turn; None uses each
    # tool and plugin of the agent.
    tool_options: ToolOptions | None = None

    file_descriptors: list[FileDescriptor] = []

    mentions: Mentions = Field(
        default_factory=list,
        description=(
            "What the user tagged in this message with `/`. A `skill` mention "
            "names a chat skill; its SKILL.md, as it is when the question is "
            "accepted, goes to the model after the question in this turn and "
            "later ones. Skills the user cannot use are ignored, and the "
            "message text never tags anything. An `agent` mention names an agent "
            "that answers this message as a subagent, also in a new chat's "
            "first message; the chat's agent stays the one that answers the "
            "chat, and adds only what the agents' answers leave out."
        ),
    )

    deep_research: bool = False

    mcp_headers: dict[str, str] | None = None

    origin: MessageOrigin = MessageOrigin.UNSET

    # Set only by the extension's side panel (origin `chrome_extension`); the
    # turn binds the chat to that window of the user's Chrome.
    chrome_context: ChromeContext | None = None
    # The chat's "Your Chrome" switch: `chrome` uses the user's Chrome,
    # `sandbox` ends the chat's Chrome access. None keeps the chat's access,
    # and the user's default browser decides for a new chat.
    browser: BrowserTarget | None = None

    accepts_follow_ups: bool = Field(
        default=False,
        description=(
            "Set to true if the client can receive automatic follow-up answers "
            "after the stream ends. This enables background agents for the "
            "turn. Clients that only read the streamed answer leave it false."
        ),
    )

    accepts_chat_session_name: bool = Field(
        default=False,
        description=(
            "Set to true to receive a `chat_session_name` line when the server "
            "names a new chat. The server names a new chat from its first "
            "question while it answers, whether or not this is set."
        ),
    )

    # Placement information for the message in the conversation tree:
    # - -1: auto-place after latest message in chain
    # - null: regeneration from root (first message)
    # - positive int: place after that specific parent message
    # NOTE: for regeneration, this is the only case currently where there is branching on the user message.
    # If the message of parent_message_id is a user message, the message will be ignored and it will use the
    # original user message for regeneration.
    parent_message_id: int | None = AUTO_PLACE_AFTER_LATEST_MESSAGE
    chat_session_id: UUID | None = None
    chat_session_info: ChatSessionCreationRequest | None = None

    stream: bool = True

    # The streamed wire format. 1 (default): chat's packets. 2: ACP updates
    # (see acp_stream.py). Single-model streams only; others stay on 1.
    protocol_version: Literal[1, 2] = 1

    include_citations: bool = True

    # Additional context injected into the LLM call but NOT stored in the DB
    # (not shown in chat history). Used e.g. by the Chrome extension to pass
    # the current tab URL when "Read this tab" is enabled.
    additional_context: str | None = None

    timezone: str = Field(
        default="UTC",
        description=(
            "The user's IANA time zone, such as America/Los_Angeles. The date "
            "in the model's instructions and the schedules of the tasks that "
            "the chat creates use it. No time zone, or a name that the server "
            "does not know, uses UTC."
        ),
    )

    @field_validator("timezone", mode="before")
    @classmethod
    def known_timezone(cls, value: object) -> str:
        if isinstance(value, str) and is_known_timezone(value):
            return value
        if value is not None:
            logger.warning("Unknown chat time zone %r; the chat uses UTC", value)
        return "UTC"

    @model_validator(mode="before")
    @classmethod
    def reject_removed_tool_fields(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        if data.get("forced_tool_id") is not None:
            raise ValueError(
                "forced_tool_id is no longer supported. Use tool_options.preferred "
                "for an optional Action preference; invocation is not guaranteed."
            )
        for field in ("allowed_tool_ids", "preferred_tool_id"):
            if data.get(field) is not None:
                raise ValueError(
                    f"{field} is no longer supported. Use tool_options: "
                    "tool_options.allowed narrows the Actions and "
                    "tool_options.preferred sets an optional preference."
                )
        # The filters were a field of their own before tool_options.
        if "internal_search_filters" not in data:
            return data
        data = dict(data)
        filters = data.pop("internal_search_filters")
        if filters is None:
            return data
        options = data.get("tool_options") or {}
        if isinstance(options, ToolOptions):
            options = options.model_dump()
        if not isinstance(options, dict):
            raise ValueError("tool_options must be an object")
        if options.get("internal_search_filters") is not None:
            raise ValueError(
                "Send internal_search_filters in tool_options or at the top "
                "level, not in both"
            )
        data["tool_options"] = {**options, "internal_search_filters": filters}
        return data

    @property
    def internal_search_filters(self) -> BaseFilters | None:
        return self.tool_options.internal_search_filters if self.tool_options else None

    @model_validator(mode="after")
    def check_preference_supported(self) -> "SendMessageRequest":
        if (
            self.deep_research
            and self.tool_options is not None
            and self.tool_options.preferred is not None
        ):
            raise ValueError(
                "tool_options.preferred is not supported with deep_research"
            )
        return self

    @model_validator(mode="after")
    def check_chat_session_id_or_info(self) -> "SendMessageRequest":
        if self.chat_session_id is None and self.chat_session_info is None:
            return self.model_copy(
                update={"chat_session_info": ChatSessionCreationRequest()}
            )
        if self.chat_session_id is not None and self.chat_session_info is not None:
            raise ValueError(
                "Only one of chat_session_id or chat_session_info should be provided, not both."
            )
        return self


class ChatMessageIdentifier(BaseModel):
    message_id: int


class PendingChatMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str
    delivery: MessageDelivery = Field(
        description=(
            "send adds input at the next step; queue waits for normal completion; "
            "interrupt stops current work and starts a new turn."
        )
    )
    target_response_id: int | None = Field(
        default=None,
        gt=0,
        description=(
            "The response that receives a send. Omit to use the current response."
        ),
    )
    deep_research: bool = Field(
        default=False,
        description=(
            "Start the message's turn as Deep Research when it is queued or "
            "interrupts. A send into a running response ignores it."
        ),
    )
    llm_override: LLMOverride | None = Field(
        default=None,
        description=(
            "The model that a queued or interrupting message's turn uses. Omit it "
            "to use the chat's saved model. A send into a running response "
            "ignores it."
        ),
    )
    mentions: Mentions = Field(
        default_factory=list,
        description=(
            "What the user tagged in this message with `/`. A `skill` mention "
            "names a chat skill; its SKILL.md, as it is when the message is "
            "accepted, goes to the model after the message, both when a turn "
            "starts with it and when a running response accepts a send. Skills "
            "the user cannot use are ignored."
        ),
    )

    @field_validator("message")
    @classmethod
    def require_message_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("A pending message must contain text")
        return value


class ChatRenameRequest(BaseModel):
    chat_session_id: UUID
    name: str | None = None
    # With no name: replace a saved name too, instead of returning it.
    regenerate: bool = False


class ChatSessionUpdateRequest(BaseModel):
    sharing_status: ChatSessionSharedStatus


class RenameChatSessionResponse(BaseModel):
    new_name: str  # This is only really useful if the name is generated


class StopChatResponse(BaseModel):
    message: str


class ChatApprovalDecisionRequest(DecisionBody):
    # Headers for the MCP servers that the response's continuation calls;
    # they are not saved.
    mcp_headers: dict[str, str] | None = None


class CurrentStreamInfo(BaseModel):
    """Unfinished response available for stream reconnection."""

    stream_id: int
    # The responses that the stream writes. A stream that continues a response
    # after its approvals has an ID that no message has.
    response_ids: list[int] = Field(default_factory=list)


class ApprovalDecisionResponse(BaseModel):
    approval_id: UUID
    decision: Literal[ApprovalDecision.APPROVED, ApprovalDecision.REJECTED]
    decided_via: ApprovalDecidedVia
    # The stream that continues the request's response, when the decision
    # started it or found it running; None while the response still waits, or
    # for a background agent's request, which continues without a stream.
    continuation: CurrentStreamInfo | None = None


class ChatQuestionAnswersRequest(BaseModel):
    """The user's answers to a question request's questions, from its card, or
    a message that the user typed in the chat instead, which answers the
    questions that `QuestionAnswersResponse.answered_question_request_ids`
    names. `decline` declines the form of an
    MCP server from its card."""

    model_config = ConfigDict(extra="forbid")

    answers: list[ToolQuestionAnswer] | None = None
    message: str | None = None
    decline: Literal[True] | None = None
    # Headers for the MCP servers that the response's continuation calls;
    # they are not saved.
    mcp_headers: dict[str, str] | None = None

    @model_validator(mode="after")
    def require_one_answer(self) -> "ChatQuestionAnswersRequest":
        if [self.answers, self.message, self.decline].count(None) != 2:
            raise ValueError("Give either answers, a message or a decline")
        if self.message is not None and not sanitize_string(self.message).strip():
            raise ValueError("A message must contain text")
        return self


class QuestionAnswersResponse(BaseModel):
    question_request_id: UUID
    # The questions that the answer answered: the request's own for answers
    # from its card, or every question that a typed message answered.
    answered_question_request_ids: list[UUID]
    # The stream that continues the question's response, when the answer
    # started it or found it running; None while the response still waits.
    continuation: CurrentStreamInfo | None = None


class StopSubagentsRequest(BaseModel):
    # Stops this agent and the agents below it; None stops every agent.
    agent_id: UUID | None = None


class StopSubagentsResponse(BaseModel):
    stopped_count: int


class ChatSessionDetails(BaseModel):
    id: UUID
    name: str | None
    persona_id: int | None = None
    time_created: str
    time_updated: str
    shared_status: ChatSessionSharedStatus
    current_alternate_model: str | None = None
    current_temperature_override: float | None = None
    current_reasoning_effort_override: str | None = None
    # When the owner pinned the chat to their sidebar. None is not pinned.
    pinned_at: str | None = None

    @classmethod
    def from_model(cls, model: ChatSession) -> "ChatSessionDetails":
        return cls(
            id=model.id,
            name=model.description,
            persona_id=model.persona_id,
            time_created=model.time_created.isoformat(),
            time_updated=model.time_updated.isoformat(),
            shared_status=model.shared_status,
            current_alternate_model=model.current_alternate_model,
            current_temperature_override=model.temperature_override,
            current_reasoning_effort_override=model.reasoning_effort_override,
            pinned_at=model.pinned_at.isoformat() if model.pinned_at else None,
        )


class ChatSessionsResponse(BaseModel):
    sessions: list[ChatSessionDetails]
    has_more: bool = False
    # Every chat that the user pinned, newest pin first, also one in a project
    # or on a later page. Only the first page (no `before`) of the list
    # without a `project_id` has them.
    pinned_sessions: list[ChatSessionDetails] = []


class ChatMessageDetail(BaseModel):
    chat_session_id: UUID | None = None
    message_id: int
    parent_message: int | None = None
    latest_child_message: int | None = None
    message: str
    reasoning_tokens: str | None = None
    message_type: MessageType
    context_docs: list[SavedSearchDoc] | None = None
    citations: dict[int, str] | None = None
    time_sent: datetime
    files: list[FileDescriptor]
    mentions: list[RecordedMention]
    error: str | None = None
    error_info: StreamingError | None = None
    response_status: RunStatus | None = None
    current_feedback: str | None = None  # "like" | "dislike" | null
    processing_duration_seconds: float | None = None
    preferred_response_id: int | None = None
    model_display_name: str | None = None
    # The agent that answered an assistant message, kept after a delete.
    persona_id: int | None = None
    persona_name: str | None = None
    persona_icon_name: str | None = None
    persona_uploaded_image_id: str | None = None
    is_multi_model_response: bool = False
    # A context summary is saved under this response: the next message
    # continues from the summary, not the full history.
    context_compacted: bool = False
    # Absent on messages written before this was captured.
    request_params: GenerationRequestParams | None = None

    def model_dump(  # ty: ignore[invalid-method-override]
        self, *args: list, **kwargs: dict[str, Any]
    ) -> dict[str, Any]:
        initial_dict = super().model_dump(
            *args,
            mode="json",
            **kwargs,  # ty: ignore[invalid-argument-type]
        )
        initial_dict["time_sent"] = self.time_sent.isoformat()
        return initial_dict


class SetPreferredResponseRequest(BaseModel):
    user_message_id: int
    preferred_response_id: int


class ChatSessionProcessingStatus(BaseModel):
    is_processing: bool
    has_active_subagents: bool = False
    # Queued input or unread root results can start a turn now; a paused queue cannot.
    has_startable_input: bool = False
    latest_response_id: int | None = None
    # A continuation changes the status of the same response.
    latest_response_status: RunStatus | None = None
    current_stream: CurrentStreamInfo | None = None
    # Changes when an approval request of the chat opens, is decided or is
    # removed; reload the session to show the requests. Opaque, and empty
    # while the chat has no request: a client that loaded nothing compares
    # against the empty version.
    approvals_version: str = ""


class SharedChatStatus(BaseModel):
    """What a reader of a shared chat may know between loads: whether a
    response runs and when the chat last got a message. The owner's status
    (``ChatSessionProcessingStatus``) says more than a reader may see."""

    is_processing: bool
    time_updated: datetime
    # Rises with each question, answer and regeneration. A regeneration
    # leaves ``time_updated`` as it is.
    latest_message_id: int | None = None


class ChatSubagent(BaseModel):
    """A background agent that the chat's selected branch started."""

    id: UUID
    path: str
    # None before its first run starts
    status: RunStatus | None
    stopped_by_user: bool
    started_at: datetime | None = None
    # Its current or latest run; another run on another branch has another id
    latest_run_id: int | None = None
    stream_id: int | None = None
    activity_tool: str | None = None
    model: str | None = None
    duration_seconds: float | None = None
    # The agent of a subagent that Onyx called or that the user named.
    persona_id: int | None = None
    # That agent's current name. When the viewer cannot load the agent
    # (deleted, or no access): the subagent's description, which is its task
    # for an agent that Onyx called and its name for an agent that the user
    # named.
    agent_name: str | None = None
    # The user named the agent with `@`: its answer shows in the chat.
    named_by_user: bool = False
    # For a named agent, the response of its answer in the turn that named
    # it: its first. A later continuation does not change it.
    answer_run_id: int | None = None
    # The user's vote on that answer.
    current_feedback: QAFeedbackType | None = None


class ChatSubagentHistory(BaseModel):
    """A background agent's saved conversation, as a chat session's."""

    messages: list[ChatMessageDetail]
    packets: list[list[Packet]]
    # The live stream of its running response; its saved packets lag it
    stream: CurrentStreamInfo | None = None


class ChatSessionDetailResponse(BaseModel):
    chat_session_id: UUID
    description: str | None
    persona_id: int | None = None
    persona_name: str | None
    personal_icon_name: str | None
    messages: list[ChatMessageDetail]
    time_created: datetime
    shared_status: ChatSessionSharedStatus
    current_alternate_model: str | None
    current_temperature_override: float | None
    current_reasoning_effort_override: str | None
    deleted: bool = False
    owner_name: str | None = None
    packets: list[list[Packet]]
    # The buffer also retains interrupted work until its cache TTL expires.
    current_stream: CurrentStreamInfo | None = None
    is_processing: bool = False
    # True for sessions pinned to an incognito record mode, so a reload can
    # restore the incognito UI state.
    incognito: bool = False
    # Set on a paged load when the current branch has messages before the page.
    has_older_messages: bool = False
    # The files published in the chat, also by its subagents: the latest
    # version of each artifact, by first publish
    # (db/chat.py:get_chat_published_files).
    # Set on a latest-page load and on a shared chat's load.
    published_files: list[PublishedFileView] | None = None
    # The owner's saved tool options; NULL means the agent's tools.
    tool_options: ToolOptions | None = None
    approvals_version: str = ""


class AdminSearchRequest(BaseModel):
    query: str
    filters: BaseFilters


class AdminSearchResponse(BaseModel):
    documents: list[SearchDoc]


class ChatSessionSummary(BaseModel):
    id: UUID
    name: str | None = None
    persona_id: int | None = None
    time_created: datetime
    shared_status: ChatSessionSharedStatus
    current_alternate_model: str | None = None
    current_temperature_override: float | None = None
    current_reasoning_effort_override: str | None = None


class ChatSessionGroup(BaseModel):
    title: str
    chats: list[ChatSessionSummary]


class ChatSearchResponse(BaseModel):
    groups: list[ChatSessionGroup]
    has_more: bool
    next_page: int | None = None


class BrowserUploadResponse(BaseModel):
    """Paths of the staged copies of the uploaded files, which only the
    browser can open. The `fileChooser` answer passes them; each is used once."""

    paths: list[str]


# How a user may open an artifact link (GET /chat/artifacts/{artifact_id}):
# owner, the owning chat; chat_reader, the chat's shared view; file_only, the
# version alone, which a chat that the user can read holds.
ChatArtifactAccess = Literal["owner", "chat_reader", "file_only"]


class ChatArtifactFile(PublishedFileView):
    """A version of a published file, with the chat that owns it and how
    the user may open it (GET /chat/artifacts/{artifact_id})."""

    chat_id: UUID
    access: ChatArtifactAccess


class HostedPageState(BaseModel):
    """Whether the user's own chat artifact is a hosted page
    (GET /chat/artifacts/{artifact_id}/page)."""

    hosted: bool


class HostedPageView(BaseModel):
    """The newest version of a hosted page, for its owner and for a user
    that it is shared with (GET /chat/pages/{artifact_id})."""

    artifact_id: UUID
    # The chat that owns the file, where its owner asks for changes. None for
    # any other reader: a share of the page is no share of the chat, and the
    # id alone opens a chat that is shared by link.
    chat_id: UUID | None
    name: str
    title: str | None
    version: int
    updated_at: datetime
    # Who published this version. None for a version of an earlier release
    # and for a deleted account.
    published_by_email: str | None
    html: str
    owner_email: str
    # What the user who reads the page may do with it.
    role: HostedPageRole
    # Whether anyone but the owner can open the page.
    has_shares: bool
    # Whether the user who reads the page pinned it to their sidebar.
    pinned: bool
    # The user has no role of the page and reads it as a full admin.
    admin_read: bool = False


class HostedPageForReader(BaseModel):
    """A hosted page as the page routes resolve it for a user who may read
    it: its newest version, its owner and the user's role."""

    file: PublishedFileView
    owner_id: UUID
    role: HostedPageRole
    # The user has no role of their own and reads the page as a full admin.
    admin_read: bool


class HostedPageShareRequest(BaseModel):
    """The role of a share of a hosted page
    (PUT /chat/pages/{artifact_id}/shares/users/{user_id} and
    .../shares/groups/{group_id})."""

    role: HostedPageShareRole


class HostedPageUserShare(BaseModel):
    user_id: UUID
    email: str
    role: HostedPageRole


class HostedPageGroupShare(BaseModel):
    group_id: int
    name: str
    role: HostedPageRole


class HostedPageShares(BaseModel):
    """The users and the groups that a hosted page is shared with, by email
    and by name (GET /chat/pages/{artifact_id}/shares). A group share never
    lists the group's members."""

    users: list[HostedPageUserShare]
    groups: list[HostedPageGroupShare]


class SharedHostedPage(BaseModel):
    """A hosted page of another user that is shared with the user
    (GET /chat/shared-pages)."""

    artifact_id: UUID
    name: str
    title: str | None
    owner_email: str
    # The highest role of the user's shares of the page.
    role: HostedPageRole
    # The latest publish or rename of the file.
    updated_at: datetime


class PinnedHostedPage(BaseModel):
    """A hosted page that the user pinned and can open
    (GET /chat/pinned-pages)."""

    artifact_id: UUID
    name: str
    title: str | None
    pinned_at: datetime


class HostedPageCopy(BaseModel):
    """The user's own copy of a hosted page
    (POST /chat/pages/{artifact_id}/duplicate)."""

    artifact_id: UUID


class HostedPageDetails(BaseModel):
    """The details that the owner of a hosted page changes
    (PUT /chat/pages/{artifact_id}/details)."""

    title: str = Field(min_length=1, max_length=PUBLISH_FILES_MAX_TITLE_CHARS)

    @field_validator("title", mode="before")
    @classmethod
    def storable_text(cls, value: object) -> object:
        # The limits count the text that is stored.
        return sanitize_string(value).strip() if isinstance(value, str) else value


class HostedPageVersion(BaseModel):
    """A version of a hosted page that the page keeps
    (GET /chat/pages/{artifact_id}/versions)."""

    version: int
    created_at: datetime
    # None for a version of an earlier release and for a deleted account.
    published_by_email: str | None
    # The version that the page serves.
    current: bool


class HostedPageRestore(BaseModel):
    """A restore of an earlier version of a hosted page
    (POST /chat/pages/{artifact_id}/versions/{version}/restore)."""

    # The version that the caller saw as the current one.
    expected_current_version: int


class EditableHostedPage(BaseModel):
    """A hosted page that the user can edit (GET /chat/pages)."""

    artifact_id: UUID
    name: str
    title: str | None
    owner_email: str
    # OWNER for the user's own page, else EDITOR.
    role: HostedPageRole


HOSTED_PAGE_COMMENT_MAX_CHARS = 2000


class HostedPageCommentRequest(BaseModel):
    """The text of a new comment on a hosted page
    (POST /chat/pages/{artifact_id}/comments)."""

    content: str = Field(min_length=1, max_length=HOSTED_PAGE_COMMENT_MAX_CHARS)

    @field_validator("content", mode="before")
    @classmethod
    def storable_text(cls, value: object) -> object:
        # The limits count the text that is stored.
        return sanitize_string(value).strip() if isinstance(value, str) else value


class HostedPageCommentView(BaseModel):
    """A comment on a hosted page, for a user who can open the page
    (GET /chat/pages/{artifact_id}/comments)."""

    id: UUID
    # None: the author's account was deleted.
    author_email: str | None
    content: str
    created_at: datetime
    # None: the comment is open.
    resolved_at: datetime | None
    # None for an open comment, and for a resolved one whose resolver's
    # account was deleted.
    resolved_by_email: str | None
    # Whether the user who reads it may delete it: its author and the page's
    # owner.
    can_delete: bool


class HostedPageCommentList(BaseModel):
    """One page of the comments on a hosted page
    (GET /chat/pages/{artifact_id}/comments)."""

    items: list[HostedPageCommentView]
    # The comments that the request lists, over all of its pages.
    total_items: int
    # The resolved comments on the hosted page, also when the list leaves
    # them out.
    resolved_items: int


class AdminHostedPage(BaseModel):
    """A hosted page of any user, for an admin (GET /chat/admin/pages)."""

    artifact_id: UUID
    name: str
    title: str | None
    version: int
    owner_email: str
    # The latest publish or rename of the file.
    updated_at: datetime
    hosted_at: datetime
    # None: nobody has opened the page since it was hosted.
    last_opened_at: datetime | None
    # The publish of the newest version.
    published_at: datetime
    # The names of the integrations that the page's data requests read.
    integrations: list[str]
    shares: HostedPageShares


class HostedPageSearchResult(BaseModel):
    artifact_id: UUID
    # The newest version's title, else the file name.
    title: str
    name: str
    # The publish of the newest version.
    published_at: datetime


class HostedPageSearchResponse(BaseModel):
    """The user's hosted pages that match a search (GET /chat/page-search)."""

    pages: list[HostedPageSearchResult]
    has_more: bool


class HostedPageHandOver(BaseModel):
    """The user who gets a hosted page
    (PUT /chat/admin/pages/{artifact_id}/owner)."""

    user_id: UUID


class HostedPageDataEntry(BaseModel):
    """A named value of a hosted page's saved data, without the value
    (GET /chat/pages/{artifact_id}/data)."""

    name: str
    # A write names the revision that its writer read.
    revision: int
    # The bytes of the value's JSON text.
    size: int
    updated_at: datetime


class HostedPageDataValue(HostedPageDataEntry):
    """A named value of a hosted page's saved data
    (GET /chat/pages/{artifact_id}/data/{name})."""

    value: JsonValue


class HostedPageDataWrite(BaseModel):
    """A write of a named value
    (PUT /chat/pages/{artifact_id}/data/{name})."""

    value: JsonValue
    # The revision that the writer read. None: the name had no value.
    revision: int | None


class PageRequestRun(BaseModel):
    """A run of a data request of a hosted page
    (POST /chat/pages/{artifact_id}/requests/{name}/run)."""

    # The version that the page shows. Only a request of the newest version
    # runs.
    version: int


class PageRequestsApprove(BaseModel):
    """A user's approval of a hosted page's data requests, which run on that
    user's login (POST /chat/pages/{artifact_id}/requests/approve)."""

    # The digest of the review that the user answers.
    approval_hash: str


class PageRequestResult(BaseModel):
    """The result of a data request of a hosted page: the output of its
    action."""

    name: str
    version: int
    result: JsonValue
    # When Onyx made the call. The user gets this result for 15 minutes.
    fetched_at: datetime


# The Onyx extension's socket and the chat's Chrome state (chrome_browser.py).


class ExtensionTokenResponse(BaseModel):
    token: str


class ExtensionHello(BaseModel):
    type: Literal["hello"]
    installation_id: UUID
    label: str = Field(default="Chrome", max_length=200)
    version: str = Field(default="", max_length=50)


class PingMessage(BaseModel):
    type: Literal["ping"]


class CommandResultMessage(CommandResult):
    type: Literal["result"]
    command_id: str = Field(max_length=64)


class GrantReportMessage(BaseModel):
    type: Literal["grant"]
    grant: GrantReport


class GrantEnded(BaseModel):
    type: Literal["grant_ended"]
    chat_session_id: UUID


ExtensionMessage = Annotated[
    PingMessage | CommandResultMessage | GrantReportMessage | GrantEnded,
    Field(discriminator="type"),
]


class ChromeGrantView(BaseModel):
    """The chat's Chrome access as the web app sees it."""

    tabs: list[GrantTab]
    current: str | None
    # The chat's approved sites; "Approve once" sites last only for their turn.
    origins: list[str]
    expires_at: float
    side_panel: bool


class ChromeBrowserState(BaseModel):
    installations: list[Installation]
    grant: ChromeGrantView | None
    # The chat's "Your Chrome" switch; None until the chat's first turn
    use_chrome: bool | None = None


class ChromeSwitchRequest(BaseModel):
    use_chrome: bool
