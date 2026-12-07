from datetime import datetime
from enum import Enum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from onyx.agents.models import MessageDelivery, RunStatus
from onyx.chat.mention_models import Mentions, RecordedMention
from onyx.configs.constants import DocumentSource, MessageType, SessionType
from onyx.context.search.models import BaseFilters, SavedSearchDoc, SearchDoc, Tag
from onyx.db.enums import (
    ApprovalDecidedVia,
    ApprovalDecision,
    ChatSessionSharedStatus,
)
from onyx.db.models import ChatSession
from onyx.file_store.models import FileDescriptor
from onyx.llm.models import GenerationRequestParams
from onyx.llm.override_models import LLMOverride
from onyx.server.features.action_policies.models import DecisionBody
from onyx.server.query_and_chat.streaming_models import Packet, StreamingError
from onyx.tools.models import ToolOptions
from onyx.tools.tool_implementations.question.models import ToolQuestionAnswer
from onyx.tools.tool_implementations.sandbox.models import PublishedFileView
from onyx.utils.datetime import is_known_timezone
from onyx.utils.logger import setup_logger
from onyx.utils.postgres_sanitization import sanitize_string

logger = setup_logger()

AUTO_PLACE_AFTER_LATEST_MESSAGE = -1


class MessageOrigin(str, Enum):
    """Origin of a chat message, for telemetry. The Slack and Discord bot
    origins also keep the sandbox tools out of the turn."""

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
    incognito: bool = False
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


class SendMessageRequest(BaseModel):
    message: str

    llm_override: LLMOverride | None = None
    llm_overrides: list[LLMOverride] | None = None

    tool_options: ToolOptions | None = None

    file_descriptors: list[FileDescriptor] = []

    mentions: Mentions = Field(
        default_factory=list,
        description=(
            "What the user tagged in this message with `@`. A `skill` mention "
            "names a chat skill; its SKILL.md, as it is when the question is "
            "accepted, goes to the model after the question in this turn and "
            "later ones. Skills the user cannot use are ignored, and the "
            "message text never tags anything."
        ),
    )

    deep_research: bool = False

    mcp_headers: dict[str, str] | None = None

    origin: MessageOrigin = MessageOrigin.UNSET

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

    parent_message_id: int | None = AUTO_PLACE_AFTER_LATEST_MESSAGE
    chat_session_id: UUID | None = None
    chat_session_info: ChatSessionCreationRequest | None = None

    stream: bool = True

    protocol_version: Literal[1, 2] = 1

    include_citations: bool = True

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
            "What the user tagged in this message with `@`. A `skill` mention "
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
    regenerate: bool = False


class ChatSessionUpdateRequest(BaseModel):
    sharing_status: ChatSessionSharedStatus


class DeleteAllSessionsRequest(BaseModel):
    session_type: SessionType


class RenameChatSessionResponse(BaseModel):
    new_name: str


class StopChatResponse(BaseModel):
    message: str


class ChatApprovalDecisionRequest(DecisionBody):
    mcp_headers: dict[str, str] | None = None


class CurrentStreamInfo(BaseModel):
    """Unfinished response available for stream reconnection."""

    stream_id: int
    response_ids: list[int] = Field(default_factory=list)


class ApprovalDecisionResponse(BaseModel):
    approval_id: UUID
    decision: Literal[ApprovalDecision.APPROVED, ApprovalDecision.REJECTED]
    decided_via: ApprovalDecidedVia
    continuation: CurrentStreamInfo | None = None


class ChatQuestionAnswersRequest(BaseModel):
    """The user's answers to a question request's questions, from its card, or
    a message that the user typed in the chat instead, which answers every
    question of the response that waits."""

    model_config = ConfigDict(extra="forbid")

    answers: list[ToolQuestionAnswer] | None = None
    message: str | None = None
    mcp_headers: dict[str, str] | None = None

    @model_validator(mode="after")
    def require_one_answer(self) -> "ChatQuestionAnswersRequest":
        if (self.answers is None) == (self.message is None):
            raise ValueError("Give either answers or a message")
        if self.message is not None and not sanitize_string(self.message).strip():
            raise ValueError("A message must contain text")
        return self


class QuestionAnswersResponse(BaseModel):
    question_request_id: UUID
    continuation: CurrentStreamInfo | None = None


class StopSubagentsRequest(BaseModel):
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
        )


class ChatSessionsResponse(BaseModel):
    sessions: list[ChatSessionDetails]
    has_more: bool = False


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
    current_feedback: str | None = None
    processing_duration_seconds: float | None = None
    preferred_response_id: int | None = None
    model_display_name: str | None = None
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
    current_stream: CurrentStreamInfo | None = None
    approvals_version: str = ""


class ChatSubagent(BaseModel):
    """A background agent that the chat's selected branch started."""

    id: UUID
    path: str
    status: RunStatus | None
    stopped_by_user: bool
    started_at: datetime | None = None
    latest_run_id: int | None = None
    stream_id: int | None = None
    activity_tool: str | None = None
    model: str | None = None
    duration_seconds: float | None = None


class ChatSubagentHistory(BaseModel):
    """A background agent's saved conversation, as a chat session's."""

    messages: list[ChatMessageDetail]
    packets: list[list[Packet]]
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
    current_stream: CurrentStreamInfo | None = None
    is_processing: bool = False
    incognito: bool = False
    has_older_messages: bool = False
    published_files: list[PublishedFileView] | None = None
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
    """Paths of uploaded files, relative to the chat session directory."""

    paths: list[str]


ChatArtifactAccess = Literal["owner", "chat_reader", "file_only"]


class ChatArtifactFile(PublishedFileView):
    """A version of a published file, with the chat that owns it and how
    the user may open it (GET /chat/artifacts/{artifact_id})."""

    chat_id: UUID
    access: ChatArtifactAccess
