from collections.abc import Sequence
from datetime import datetime
from enum import Enum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, SerializeAsAny


class ToolChoiceOptions(str, Enum):
    REQUIRED = "required"
    AUTO = "auto"
    NONE = "none"


class LLMErrorInfo(BaseModel):
    message: str
    error_code: str
    is_retryable: bool
    tool_choice: ToolChoiceOptions | None = None
    finish_reason: str | None = None


class NamedToolChoice(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str


ToolChoice = ToolChoiceOptions | NamedToolChoice


class ReasoningEffort(str, Enum):
    """Reasoning effort levels for models that support extended thinking.

    Different providers map these values differently:
    - OpenAI: Uses "low", "medium", "high" directly for reasoning_effort. Recently added "none" for 5 series
              which is like "minimal"
    - Claude: Uses budget_tokens with different values for each level
    - Gemini: Uses "none", "low", "medium", "high" for thinking_budget (via litellm mapping)
    """

    AUTO = "auto"
    OFF = "off"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    XHIGH = "xhigh"


# Reasoning-effort values a user may pin per chat session. AUTO is excluded
# because a cleared override (NULL) already resolves to AUTO.
USER_SELECTABLE_REASONING_EFFORTS: frozenset[ReasoningEffort] = frozenset(
    {
        ReasoningEffort.OFF,
        ReasoningEffort.LOW,
        ReasoningEffort.MEDIUM,
        ReasoningEffort.HIGH,
        ReasoningEffort.XHIGH,
    }
)


def parse_user_selectable_reasoning_effort(value: str) -> ReasoningEffort:
    """Parse a user-supplied override value. Raises ValueError for an unknown
    value or an explicit "auto", neither of which is user-selectable."""
    effort = ReasoningEffort(value)
    if effort not in USER_SELECTABLE_REASONING_EFFORTS:
        raise ValueError(f"{value!r} is not a selectable reasoning effort")
    return effort


_REASONING_EFFORT_RANK: dict[ReasoningEffort, int] = {
    ReasoningEffort.OFF: 0,
    ReasoningEffort.LOW: 1,
    ReasoningEffort.MEDIUM: 2,
    ReasoningEffort.HIGH: 3,
    ReasoningEffort.XHIGH: 4,
}


def reasoning_effort_exceeds(effort: ReasoningEffort, cap: ReasoningEffort) -> bool:
    """Whether `effort` asks for more thinking than `cap` allows."""
    return _REASONING_EFFORT_RANK[effort] > _REASONING_EFFORT_RANK[cap]


class UserChatDefaults(BaseModel):
    """A user's own chat defaults, resolved below any admin per-model
    setting. See resolve_reasoning_effort for the reasoning chain."""

    temperature_default: float | None = None
    reasoning_effort_default: ReasoningEffort | None = None


def resolve_reasoning_effort(
    requested: ReasoningEffort,
    *,
    default: ReasoningEffort | None,
    user_default: ReasoningEffort | None,
    maximum: ReasoningEffort | None,
) -> ReasoningEffort:
    """Settle a request against the admin's per-model default, the user's own
    default, and the cap.

    Ordered chain, first concrete source wins. The cap applies last and
    unconditionally.

    AUTO is concretized before clamping because it maps to medium downstream,
    which would quietly exceed a cap of LOW.
    """
    if requested != ReasoningEffort.AUTO:
        effort = requested
    elif default is not None and default != ReasoningEffort.AUTO:
        effort = default
    elif user_default is not None and user_default != ReasoningEffort.AUTO:
        effort = user_default
    else:
        if maximum is None:
            return ReasoningEffort.AUTO
        effort = ReasoningEffort.MEDIUM

    if maximum is not None and reasoning_effort_exceeds(effort, maximum):
        return maximum
    return effort


class TextContentPart(BaseModel):
    type: Literal["text"] = "text"
    text: str
    # Some providers (e.g. Anthropic/Gemini) support prompt caching controls on content blocks.
    cache_control: dict[str, JsonValue] | None = None


class ImageUrlDetail(BaseModel):
    url: str
    detail: Literal["auto", "low", "high"] | None = None


class ImageContentPart(BaseModel):
    type: Literal["image_url"] = "image_url"
    image_url: ImageUrlDetail
    cache_control: dict[str, JsonValue] | None = None
    # The text that replaces the image when the provider rejects image input
    # (`without_fallback_images`). Never sent.
    fallback_text: str | None = Field(default=None, exclude=True)


ContentPart = TextContentPart | ImageContentPart


# The signature is minted by the provider and must be round-tripped unmodified
# for replay to be accepted.
class ThinkingBlock(BaseModel):
    type: Literal["thinking"] = "thinking"
    thinking: str = ""
    signature: str | None = None


class RedactedThinkingBlock(BaseModel):
    type: Literal["redacted_thinking"] = "redacted_thinking"
    data: str


# An OpenAI Responses API reasoning item. The provider mints the id and the
# encrypted content; both are replayed unmodified. Only the provider that
# issued the encrypted content can read it.
class ReasoningItemBlock(BaseModel):
    type: Literal["reasoning_item"] = "reasoning_item"
    id: str
    summary: list[str] = Field(default_factory=list)
    encrypted_content: str


AnyThinkingBlock = Annotated[
    ThinkingBlock | RedactedThinkingBlock | ReasoningItemBlock,
    Field(discriminator="type"),
]


class Usage(BaseModel):
    completion_tokens: int
    prompt_tokens: int
    total_tokens: int
    cache_creation_input_tokens: int
    cache_read_input_tokens: int


class TextContent(BaseModel):
    type: Literal["text"] = "text"
    text: str


class ThinkingContent(BaseModel):
    type: Literal["thinking"] = "thinking"
    text: str
    blocks: list[AnyThinkingBlock] | None = None


class ToolCall(BaseModel):
    type: Literal["tool_call"] = "tool_call"
    id: str
    name: str
    arguments: dict[str, JsonValue]
    argument_error: str | None = None
    raw_arguments: str | None = None
    arguments_complete: bool = True


AssistantContent = Annotated[
    TextContent | ThinkingContent | ToolCall, Field(discriminator="type")
]


class BaseMessage(BaseModel):
    id: str | None = None
    metadata: SerializeAsAny[BaseModel] | None = Field(default=None, exclude=True)
    estimated_tokens: int | None = Field(default=None, exclude=True)
    # Marks a stable prompt prefix for provider prompt caching; never sent as content.
    cacheable: bool = Field(default=False, exclude=True)


class MessageRole(str, Enum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL_RESULT = "tool_result"
    TOOL = "tool"


class SystemMessage(BaseMessage):
    role: Literal[MessageRole.SYSTEM] = MessageRole.SYSTEM
    content: str

    @property
    def text(self) -> str:
        return self.content


class UserMessage(BaseMessage):
    role: Literal[MessageRole.USER] = MessageRole.USER
    content: str | list[ContentPart]

    @property
    def text(self) -> str:
        return content_text(self.content)


class SentRequest(BaseModel):
    """When the request that generated a message was sent, and to which
    model."""

    model_config = ConfigDict(frozen=True)

    sent_at: datetime
    provider: str
    model: str
    # The model's tool family (`LLMConfig.tool_family`).
    tool_family: str
    # The request's cl100k count, which converts the provider's usage into
    # its tokens per counted token.
    counted_tokens: int | None = None


class AssistantMessage(BaseMessage):
    role: Literal[MessageRole.ASSISTANT] = MessageRole.ASSISTANT
    content: list[AssistantContent] = Field(default_factory=list)
    stop_reason: str | None = None
    error_message: str | None = None
    usage: Usage | None = None
    # Set by the agent runtime when it sends the request.
    request: SentRequest | None = None

    @property
    def text(self) -> str:
        return "".join(
            block.text for block in self.content if isinstance(block, TextContent)
        )

    @property
    def thinking(self) -> str:
        return "".join(
            block.text for block in self.content if isinstance(block, ThinkingContent)
        )

    @property
    def thinking_blocks(self) -> list[AnyThinkingBlock] | None:
        return [
            block
            for content in self.content
            if isinstance(content, ThinkingContent)
            for block in content.blocks or []
        ] or None

    @property
    def tool_calls(self) -> list[ToolCall]:
        return [block for block in self.content if isinstance(block, ToolCall)]


class ToolResultFields(BaseMessage):
    """What a tool's result and its recorded message share."""

    # What the model reads: the tool's bounded view of its value.
    content: str
    details: SerializeAsAny[BaseModel] | None = None
    is_error: bool = False
    terminate: bool = False

    @property
    def text(self) -> str:
        return self.content


class ToolResult(ToolResultFields):
    """What a tool returns."""

    # The value that `content` bounds, set when the bound left part of it out.
    # A code mode program receives it (code_mode/stubs.py:program_value), and
    # in a chat with a sandbox the spill writes it to a file
    # (sandbox/spill.py). A recorded ToolResultMessage has no such field, so
    # it is never saved.
    full_value: str | BaseModel | None = Field(default=None, exclude=True, repr=False)
    # The structured content of the CallToolResult that a code mode program
    # receives from a tool whose result kind is CALL_TOOL_RESULT
    # (code_mode/stubs.py:program_value). Live only, like `full_value`.
    structured_content: dict[str, JsonValue] | None = Field(
        default=None, exclude=True, repr=False
    )


class ToolResultMessage(ToolResultFields):
    role: Literal[MessageRole.TOOL_RESULT] = MessageRole.TOOL_RESULT
    tool_call_id: str
    tool_name: str
    # Content after `content` in one model request, such as the images that
    # the call returned. Prompt assembly sets it, so history never keeps it.
    model_parts: list[ContentPart] | None = Field(default=None, exclude=True)


Message = Annotated[
    SystemMessage | UserMessage | AssistantMessage | ToolResultMessage,
    Field(discriminator="role"),
]


def content_text(content: str | list[ContentPart]) -> str:
    if isinstance(content, str):
        return content
    return "".join(part.text for part in content if isinstance(part, TextContentPart))


def _parts_without_fallback_images(parts: list[ContentPart]) -> list[ContentPart]:
    return [
        TextContentPart(text=part.fallback_text)
        if isinstance(part, ImageContentPart) and part.fallback_text is not None
        else part
        for part in parts
    ]


def _has_fallback_image(parts: list[ContentPart]) -> bool:
    return any(
        isinstance(part, ImageContentPart) and part.fallback_text is not None
        for part in parts
    )


def without_fallback_images(messages: Sequence["Message"]) -> list["Message"] | None:
    """The messages with each image that has a fallback text replaced by that
    text, or None when no image has one."""
    result: list[Message] = []
    changed = False
    for message in messages:
        if (
            isinstance(message, UserMessage)
            and not isinstance(message.content, str)
            and _has_fallback_image(message.content)
        ):
            message = message.model_copy(
                update={"content": _parts_without_fallback_images(message.content)}
            )
            changed = True
        elif (
            isinstance(message, ToolResultMessage)
            and message.model_parts
            and _has_fallback_image(message.model_parts)
        ):
            message = message.model_copy(
                update={
                    "model_parts": _parts_without_fallback_images(message.model_parts)
                }
            )
            changed = True
        result.append(message)
    return result if changed else None


class ToolDefinition(BaseModel):
    model_config = ConfigDict(frozen=True)
    name: str
    description: str
    parameters: dict[str, JsonValue]
    # The author supplies a strict-compatible schema and accepts nullable defaults.
    strict: bool = False


class GenerationOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool_choice: ToolChoice = ToolChoiceOptions.AUTO
    reasoning_effort: ReasoningEffort = ReasoningEffort.AUTO
    max_tokens: int | None = Field(default=None, gt=0)
    structured_response_format: dict[str, JsonValue] | None = None


class GenerationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    messages: list[Message] = Field(default_factory=list)
    system_prompt: str = ""
    tools: list[ToolDefinition] = Field(default_factory=list)
    allowed_tool_names: frozenset[str] | None = None
    options: GenerationOptions = Field(default_factory=GenerationOptions)
    reserved_tool_call_ids: frozenset[str] = frozenset()


class GenerationRequestParams(BaseModel):
    """Effective provider settings for the attempt that produced the response."""

    model_config = ConfigDict(extra="forbid")
    model_name: str
    model_provider: str
    reasoning_effort: ReasoningEffort
    max_tokens: int | None
    sent_kwargs: dict[str, JsonValue]


class _Event(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    request_params: GenerationRequestParams | None = None


class GenerationLifecycleEvent(_Event):
    """Generation status; content arrives through incremental content events."""


class GenerationStartEvent(GenerationLifecycleEvent):
    type: Literal["start"] = "start"


class GenerationDoneEvent(GenerationLifecycleEvent):
    type: Literal["done"] = "done"
    usage: Usage | None = None
    stop_reason: str | None = None


class GenerationErrorEvent(GenerationLifecycleEvent):
    type: Literal["error"] = "error"
    usage: Usage | None = None
    stop_reason: Literal["error", "aborted"] = "error"
    error_message: str


class GenerationTextEvent(_Event):
    content_index: int = Field(ge=0)
    text: str = ""


class TextDeltaEvent(GenerationTextEvent):
    type: Literal["text_delta"] = "text_delta"


class ThinkingStartEvent(_Event):
    type: Literal["thinking_start"] = "thinking_start"
    content_index: int = Field(ge=0)


class ThinkingDeltaEvent(GenerationTextEvent):
    blocks: list[AnyThinkingBlock] | None = None
    type: Literal["thinking_delta"] = "thinking_delta"


class GenerationToolCallEvent(_Event):
    content_index: int = Field(ge=0)


class ToolCallStartEvent(GenerationToolCallEvent):
    type: Literal["tool_call_start"] = "tool_call_start"
    tool_call_id: str
    tool_name: str


class ToolCallDeltaEvent(GenerationToolCallEvent):
    type: Literal["tool_call_delta"] = "tool_call_delta"
    arguments_delta: str


class ToolCallEndEvent(GenerationToolCallEvent):
    type: Literal["tool_call_end"] = "tool_call_end"
    tool_call: ToolCall


GenerationContentEvent = Annotated[
    TextDeltaEvent
    | ThinkingStartEvent
    | ThinkingDeltaEvent
    | ToolCallStartEvent
    | ToolCallDeltaEvent
    | ToolCallEndEvent,
    Field(discriminator="type"),
]


GenerationEvent = Annotated[
    GenerationStartEvent
    | GenerationDoneEvent
    | GenerationErrorEvent
    | TextDeltaEvent
    | ThinkingStartEvent
    | ThinkingDeltaEvent
    | ToolCallStartEvent
    | ToolCallDeltaEvent
    | ToolCallEndEvent,
    Field(discriminator="type"),
]


def apply_generation_event(message: AssistantMessage, event: GenerationEvent) -> None:
    """Mutate caller-owned output while preserving its identity and application metadata.

    The caller must serialize access to the message. Mutable event payloads are
    copied, so later message updates cannot alter the event. Copy the message
    before exposing it as a snapshot.
    """
    if isinstance(event, (GenerationStartEvent, ThinkingStartEvent)):
        return
    if isinstance(event, (GenerationDoneEvent, GenerationErrorEvent)):
        message.stop_reason = event.stop_reason
        message.error_message = (
            event.error_message if isinstance(event, GenerationErrorEvent) else None
        )
        message.usage = event.usage.model_copy(deep=True) if event.usage else None
        return
    index = event.content_index
    if index > len(message.content):
        raise ValueError("Generation update skips a content block")
    if isinstance(event, ToolCallStartEvent):
        if index != len(message.content):
            raise ValueError("Tool start targets existing content")
        message.content.append(
            ToolCall(
                id=event.tool_call_id,
                name=event.tool_name,
                arguments={},
                raw_arguments="",
                arguments_complete=False,
            )
        )
        return
    if isinstance(event, (ToolCallDeltaEvent, ToolCallEndEvent)):
        if index == len(message.content):
            raise ValueError("Tool update requires a started call")
        block = message.content[index]
        if not isinstance(block, ToolCall):
            raise ValueError("Tool update targets non-tool content")
        if isinstance(event, ToolCallDeltaEvent):
            block.raw_arguments = (block.raw_arguments or "") + event.arguments_delta
        else:
            message.content[index] = event.tool_call.model_copy(deep=True)
        return
    if index == len(message.content):
        message.content.append(
            ThinkingContent(text="")
            if isinstance(event, ThinkingDeltaEvent)
            else TextContent(text="")
        )
    content = message.content[index]
    if isinstance(event, ThinkingDeltaEvent):
        if not isinstance(content, ThinkingContent):
            raise ValueError("Thinking update targets non-thinking content")
        content.text += event.text
        if event.blocks:
            if content.blocks is None:
                content.blocks = []
            for block in event.blocks:
                last = content.blocks[-1] if content.blocks else None
                # Providers stream one thinking block as text fragments and then
                # its signature. Merge them so the block can be replayed.
                if (
                    isinstance(block, ThinkingBlock)
                    and isinstance(last, ThinkingBlock)
                    and not last.signature
                ):
                    last.thinking += block.thinking
                    last.signature = block.signature
                else:
                    content.blocks.append(block.model_copy(deep=True))
    else:
        if not isinstance(content, TextContent):
            raise ValueError("Text update targets non-text content")
        content.text += event.text


class VoiceCatalogModel(BaseModel):
    """A speech-to-text or text-to-speech model a provider type offers."""

    name: str
    display_name: str
    direction: Literal["stt", "tts"]
    recommended: bool = False
