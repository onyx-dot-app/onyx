"""Prepare Onyx message content, attachments, reminders, and token estimates."""

import base64
import json
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict

from onyx.agents.compaction import IMAGE_TOKEN_ESTIMATE
from onyx.chat.models import PromptMetadata
from onyx.chat.tool_images import (
    ToolImage,
    shown_positions,
    tool_image_parts,
    tool_images,
)
from onyx.configs.app_configs import ENABLE_AZURE_IMAGE_CAP
from onyx.file_store.model_images import (
    COMPACT_MODEL_IMAGE,
    STANDARD_MODEL_IMAGE,
    ModelImageSize,
    model_image,
)
from onyx.file_store.models import ChatFileType, ChatLoadedFile, ModelImage
from onyx.llm.constants import LlmProviderNames
from onyx.llm.interfaces import LLMConfig, ToolFamily
from onyx.llm.models import (
    AssistantMessage,
    ImageContentPart,
    ImageUrlDetail,
    Message,
    SystemMessage,
    TextContentPart,
    ToolResultMessage,
    UserMessage,
)
from onyx.llm.utils import model_supports_image_input
from onyx.llm.well_known_providers.constants import AZURE_AI_PROVIDER_NAME
from onyx.prompts.chat_prompts import (
    IMAGE_DROP_REMINDER,
    NO_TEXT_USER_MESSAGE,
    NON_VISION_IMAGE_MARKER,
    REDUCED_IMAGE_LABEL,
    UNUSABLE_IMAGE_MARKER,
)
from onyx.prompts.constants import SYSTEM_REMINDER_TAG_CLOSE, SYSTEM_REMINDER_TAG_OPEN
from onyx.tools.tool_implementations.mcp.results import MAX_MCP_IMAGES_PER_REQUEST
from onyx.utils.b64 import get_image_type_from_bytes
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import run_functions_tuples_in_parallel

logger = setup_logger()


# Azure OpenAI documents a 50-image limit per request; other Azure-hosted
# models don't publish one. When ENABLE_AZURE_IMAGE_CAP=true is set, we cap
# all Azure providers at 50 to avoid raw 400s from the gateway. Off by
# default — no cap is applied to any provider.
_AZURE_DEFAULT_IMAGE_CAP = 50

_NON_VISION_MARKER_TOKEN_FALLBACK = 40

# The documented limits of one request. The provider counts the base64 text of
# the images, and the rest of the request needs room too.
_IMAGE_SHARE_OF_REQUEST = 0.9
_MAX_REQUEST_BYTES = 128 * 1000 * 1000  # Claude API; OpenAI and Gemini take more.
_MAX_FOUNDRY_CLAUDE_REQUEST_BYTES = 32 * 1000 * 1000
_MAX_VERTEX_CLAUDE_REQUEST_BYTES = 30 * 1000 * 1000
_MAX_BEDROCK_REQUEST_BYTES = 20 * 1000 * 1000
_BEDROCK_PROVIDERS = (
    LlmProviderNames.BEDROCK.value,
    LlmProviderNames.BEDROCK_CONVERSE.value,
)
_CLAUDE_API_HOST = "api.anthropic.com"
_AZURE_HOST_SUFFIX = ".azure.com"
# Of the image bytes, what attached images leave for the images of tools once a
# chat has any. Tools get the rest too when the attached images do not need it.
# A fixed share, and not the bytes of the tool images: those go down again when
# old tool images leave, and would change the size of the attached images.
_TOOL_IMAGE_SHARE = 1 / 3
_MAX_BEDROCK_IMAGES_PER_MESSAGE = 20
# Claude takes only smaller images in a request with more images than this.
_MAX_STANDARD_IMAGES = 20
# Images over a request limit are left out in groups, oldest first, so that a
# new image changes the start of the request, which the provider caches, only
# once per group.
_IMAGE_EVICTION_STEP = 5
_MAX_PARALLEL_IMAGE_LOADS = 8

# The place of an image: its message and its part in that message.
_ImagePosition = tuple[int, int]


def prompt_metadata(message: Message) -> PromptMetadata:
    """Return request metadata without changing the message content."""
    return (
        message.metadata
        if isinstance(message.metadata, PromptMetadata)
        else PromptMetadata()
    )


def count_message_tokens(message: Message, token_counter: Callable[[str], int]) -> int:
    metadata = prompt_metadata(message)
    if metadata.token_count is not None:
        return metadata.token_count
    count = token_counter(message.text)
    if isinstance(message, AssistantMessage):
        count += sum(
            token_counter(json.dumps(call.arguments)) for call in message.tool_calls
        )
        if message.thinking_blocks:
            # Encrypted reasoning is opaque: its size says nothing about the
            # tokens it holds, so replayed reasoning is not estimated.
            count += token_counter(
                json.dumps(
                    [
                        block.model_dump(exclude={"encrypted_content"})
                        for block in message.thinking_blocks
                    ]
                )
            )
    return count


def resolve_image_cap(model_provider: str) -> int | None:
    """Return the configured Azure image limit, or None for uncapped requests."""
    if ENABLE_AZURE_IMAGE_CAP and model_provider.startswith("azure"):
        return _AZURE_DEFAULT_IMAGE_CAP
    return None


def _user_content_parts(
    message: UserMessage,
) -> list[TextContentPart | ImageContentPart | ChatLoadedFile]:
    # Keep native content order; file bytes stay lazy until image selection finishes.
    parts: list[TextContentPart | ImageContentPart | ChatLoadedFile] = (
        [TextContentPart(text=message.content)]
        if isinstance(message.content, str)
        else list(message.content)
    )
    parts.extend(
        image
        for image in prompt_metadata(message).image_files or []
        if image.file_type == ChatFileType.IMAGE
    )
    return parts


def _images_by_priority(
    history: Sequence[Message],
) -> dict[_ImagePosition, ImageContentPart | ChatLoadedFile]:
    """The images of the user messages, the ones to keep first at the start:
    messages newest to oldest (recency wins across turns), and the images of
    one message in attachment order. Project images are in the fixed preamble,
    so newer user attachments take priority. Reminder messages do not count,
    so no slot goes to an image that would never reach the LLM."""
    return {
        (msg_idx, part_idx): part
        for msg_idx, msg in reversed(list(enumerate(history)))
        if isinstance(msg, UserMessage) and not prompt_metadata(msg).is_reminder
        for part_idx, part in enumerate(_user_content_parts(msg))
        if not isinstance(part, TextContentPart)
    }


class _RequestImages(BaseModel):
    """What a request sends of the images in its user messages."""

    model_config = ConfigDict(frozen=True)

    kept: frozenset[_ImagePosition]
    # The attached files among `kept`.
    files: Mapping[_ImagePosition, ModelImage]
    dropped_count: int
    sent_bytes: int


def _max_image_bytes(llm_config: LLMConfig) -> int:
    return int(_max_request_bytes(llm_config) * _IMAGE_SHARE_OF_REQUEST)


def _max_request_bytes(llm_config: LLMConfig) -> int:
    provider = llm_config.model_provider
    if provider in _BEDROCK_PROVIDERS:
        return _MAX_BEDROCK_REQUEST_BYTES
    if llm_config.tool_family is not ToolFamily.CLAUDE:
        return _MAX_REQUEST_BYTES
    if provider == LlmProviderNames.VERTEX_AI:
        return _MAX_VERTEX_CLAUDE_REQUEST_BYTES
    if provider == AZURE_AI_PROVIDER_NAME:
        return _MAX_FOUNDRY_CLAUDE_REQUEST_BYTES
    if provider == LlmProviderNames.ANTHROPIC:
        # Claude on Azure arrives here too, with the endpoint of its resource
        # (llm/api_surfaces.py:resolve_serving_provider).
        endpoint = llm_config.endpoint
        host = urlsplit(endpoint).hostname or "" if endpoint else _CLAUDE_API_HOST
        if host == _CLAUDE_API_HOST:
            return _MAX_REQUEST_BYTES
        if host.endswith(_AZURE_HOST_SUFFIX):
            return _MAX_FOUNDRY_CLAUDE_REQUEST_BYTES
    # A gateway or a proxy can send Claude requests to any of these platforms.
    return _MAX_BEDROCK_REQUEST_BYTES


def _select_request_images(
    history: Sequence[Message],
    llm_config: LLMConfig,
    *,
    max_bytes: int,
    tool_image_count: int,
) -> _RequestImages:
    """Fit the images of the user messages into the limits of the provider:
    first with a smaller copy of each image, then without the oldest ones. The
    result depends only on the history and the model, so it is the same in
    each turn until a new image crosses a limit."""
    images = _images_by_priority(history)
    kept = list(images)
    image_cap = resolve_image_cap(llm_config.model_provider)
    if image_cap is not None:
        kept = kept[:image_cap]
    if llm_config.model_provider in _BEDROCK_PROVIDERS:
        per_message: Counter[int] = Counter()
        within: list[_ImagePosition] = []
        for position in kept:
            per_message[position[0]] += 1
            if per_message[position[0]] <= _MAX_BEDROCK_IMAGES_PER_MESSAGE:
                within.append(position)
        kept = within

    def load(size: ModelImageSize) -> dict[_ImagePosition, ModelImage]:
        files = [
            (position, image)
            for position in kept
            if isinstance(image := images[position], ChatLoadedFile)
        ]
        loaded = run_functions_tuples_in_parallel(
            [(model_image, (image, size)) for _, image in files],
            max_workers=_MAX_PARALLEL_IMAGE_LOADS,
        )
        return {
            position: image for (position, _), image in zip(files, loaded, strict=True)
        }

    def sent_bytes(position: _ImagePosition) -> int:
        image = images[position]
        if isinstance(image, ImageContentPart):
            return len(image.image_url.url)
        # Base64 makes 4 characters of 3 bytes.
        return (len(files[position].content or b"") + 2) // 3 * 4

    standard = len(kept) + tool_image_count <= _MAX_STANDARD_IMAGES
    files = load(STANDARD_MODEL_IMAGE if standard else COMPACT_MODEL_IMAGE)
    if standard and sum(map(sent_bytes, kept)) > max_bytes:
        files = load(COMPACT_MODEL_IMAGE)
    while kept and sum(map(sent_bytes, kept)) > max_bytes:
        del kept[-_IMAGE_EVICTION_STEP:]

    dropped_count = len(images) - len(kept)
    if dropped_count:
        logger.warning(
            "Images left out of a request: provider=%s model=%s sent=%d dropped=%d",
            llm_config.model_provider,
            llm_config.model_name,
            len(kept),
            dropped_count,
        )
    return _RequestImages(
        kept=frozenset(kept),
        files={position: files[position] for position in kept if position in files},
        dropped_count=dropped_count,
        sent_bytes=sum(map(sent_bytes, kept)),
    )


def _marker_tokens(marker: str, token_counter: Callable[[str], int] | None) -> int:
    return (
        token_counter(marker)
        if token_counter is not None
        else _NON_VISION_MARKER_TOKEN_FALLBACK
    )


def _format_user_message(
    message: UserMessage,
    message_index: int,
    images: _RequestImages | None,
    token_counter: Callable[[str], int] | None = None,
) -> UserMessage:
    if isinstance(message.content, str) and not prompt_metadata(message).image_files:
        return UserMessage(
            content=message.content if message.content.strip() else NO_TEXT_USER_MESSAGE
        )
    content: list[TextContentPart | ImageContentPart] = []
    image_tokens = 0
    for part_index, part in enumerate(_user_content_parts(message)):
        if isinstance(part, TextContentPart):
            # A message of images only has an empty text part.
            if part.text.strip():
                content.append(part.model_copy(deep=True))
            continue
        if images is not None and (message_index, part_index) not in images.kept:
            continue
        # History can contain images even when the current model cannot accept
        # them (e.g. the user switched models mid-session). Sending them yields a
        # provider 400, so replay a text marker instead.
        if images is None:
            marker = (
                NON_VISION_IMAGE_MARKER.format(file_id=part.file_id)
                if isinstance(part, ChatLoadedFile)
                else "[Image omitted: the selected model does not support image input.]"
            )
            content.append(TextContentPart(text=marker))
            image_tokens += _marker_tokens(marker, token_counter)
        elif isinstance(part, ImageContentPart):
            content.append(part.model_copy(deep=True))
            image_tokens += IMAGE_TOKEN_ESTIMATE
        else:
            image = images.files[(message_index, part_index)]
            if image.problem is not None:
                marker = UNUSABLE_IMAGE_MARKER.format(
                    file_id=part.file_id, problem=image.problem
                )
                content.append(TextContentPart(text=marker))
                image_tokens += _marker_tokens(marker, token_counter)
                continue
            try:
                data = image.content or b""
                image_type = get_image_type_from_bytes(data)
                image_url = (
                    f"data:{image_type};base64,{base64.b64encode(data).decode()}"
                )
                content.extend(
                    [
                        TextContentPart(
                            text=f"[attached image — file_id: {part.file_id}]"
                            if image.reduction is None
                            else REDUCED_IMAGE_LABEL.format(
                                file_id=part.file_id, reduction=image.reduction
                            )
                        ),
                        ImageContentPart(
                            image_url=ImageUrlDetail(url=image_url, detail=None)
                        ),
                    ]
                )
                image_tokens += part.token_count
            except Exception as error:
                logger.warning(
                    "Failed to load image %s: %s. Skipping image.",
                    part.file_id,
                    error,
                    exc_info=True,
                )
    if not content:
        content.append(TextContentPart(text=NO_TEXT_USER_MESSAGE))
    metadata = prompt_metadata(message)
    text_tokens = (
        max(0, metadata.token_count - metadata.image_token_count)
        if metadata.token_count is not None
        else token_counter(message.text)
        if token_counter is not None
        else (len(message.text) + 3) // 4
    )
    return UserMessage(content=content, estimated_tokens=text_tokens + image_tokens)


def _result_tool_images(history: Sequence[Message]) -> dict[int, list[ToolImage]]:
    """The images of each tool result, by the result's index. A result whose
    call is not in the assistant message before it is left out, as
    `messages_for_model` leaves it out."""
    results: dict[int, list[ToolImage]] = {}
    call_ids: set[str] = set()
    for index, msg in enumerate(history):
        if isinstance(msg, AssistantMessage):
            call_ids = {call.id for call in msg.tool_calls}
        elif not isinstance(msg, ToolResultMessage):
            call_ids = set()
        elif msg.tool_call_id in call_ids and (images := tool_images(msg)):
            results[index] = images
    return results


def prepare_model_messages(  # noqa: C901
    history: Sequence[Message],
    llm_config: LLMConfig,
    *,
    token_counter: Callable[[str], int] | None = None,
) -> list[Message]:
    """Resolve attachments, tool images and reminders into model messages;
    each is a new message object whose nested content may be shared with
    `history`. The images of a tool result go into that result when the
    request route takes them (`LLMConfig.tool_results_take_images`). Other
    routes take only text in a tool result, so the images of a step's results
    go in one user message after the step's last result: a message between
    results would end the step for `completed_tool_call_ids`."""
    messages: list[Message] = []
    result_images = _result_tool_images(history)
    images_in_results = bool(result_images) and llm_config.tool_results_take_images
    supports_image_input = True
    if result_images or any(
        isinstance(msg, UserMessage)
        and not prompt_metadata(msg).is_reminder
        and any(
            not isinstance(part, TextContentPart) for part in _user_content_parts(msg)
        )
        for msg in history
    ):
        supports_image_input = (
            llm_config.supports_images
            if llm_config.supports_images is not None
            else model_supports_image_input(
                llm_config.model_name,
                llm_config.model_provider,
                llm_config.deployment_name,
                llm_config.base_model,
                llm_config.model_configuration_id,
            )
        )

    # Native images and file attachments share one request limit. Text markers use no slots.
    max_image_bytes = _max_image_bytes(llm_config)
    request_images = (
        _select_request_images(
            history,
            llm_config,
            max_bytes=int(
                max_image_bytes * ((1 - _TOOL_IMAGE_SHARE) if result_images else 1)
            ),
            # Not the count after the cap: it goes down again when old tool
            # images leave, and would change the size of the attached images.
            tool_image_count=min(
                sum(map(len, result_images.values())), MAX_MCP_IMAGES_PER_REQUEST
            ),
        )
        if supports_image_input
        else None
    )
    image_drop_notice = (
        IMAGE_DROP_REMINDER.format(dropped_count=request_images.dropped_count)
        if request_images is not None and request_images.dropped_count
        else None
    )

    shown_tool_images = (
        shown_positions(
            list(result_images.values()), max_image_bytes - request_images.sent_bytes
        )
        if request_images is not None
        else set()
    )
    result_numbers = {index: number for number, index in enumerate(result_images)}
    # The image parts of the current step's results, for a separate message.
    step_parts: list[TextContentPart | ImageContentPart] = []
    step_tokens = 0

    for idx, msg in enumerate(history):
        if isinstance(msg, SystemMessage):
            messages.append(msg.model_copy(update={"metadata": None}))

        elif isinstance(msg, UserMessage) and not prompt_metadata(msg).is_reminder:
            messages.append(
                _format_user_message(msg, idx, request_images, token_counter)
            )

        elif isinstance(msg, UserMessage) and prompt_metadata(msg).is_reminder:
            wrapped_content = (
                f"{SYSTEM_REMINDER_TAG_OPEN}\n{msg.text}\n{SYSTEM_REMINDER_TAG_CLOSE}"
            )
            reminder_msg = UserMessage(
                content=wrapped_content,
            )
            messages.append(reminder_msg)

        elif isinstance(msg, AssistantMessage):
            # Model input needs content, not the saved citation/document graph.
            messages.append(msg.model_copy(update={"metadata": None}))

        elif isinstance(msg, ToolResultMessage):
            # All remaining fields are scalars; application tool details stay in history.
            messages.append(msg.model_copy(update={"metadata": None, "details": None}))

        else:
            raise TypeError(f"Unsupported message type: {type(msg).__name__}")

        if messages[-1].estimated_tokens is None:
            messages[-1].estimated_tokens = (
                count_message_tokens(msg, token_counter)
                if token_counter is not None
                else prompt_metadata(msg).token_count
            )
        messages[-1].cacheable = msg.cacheable or prompt_metadata(msg).should_cache

        if idx in result_images:
            images = result_images[idx]
            built = tool_image_parts(
                images,
                [
                    (result_numbers[idx], n) in shown_tool_images
                    for n in range(len(images))
                ],
                supports_images=supports_image_input,
                token_counter=token_counter,
            )
            if images_in_results:
                result_message = messages[-1]
                if not isinstance(result_message, ToolResultMessage):
                    raise RuntimeError("Bug: tool images without a tool result")
                result_message.model_parts = list(built.parts)
                result_message.estimated_tokens = (
                    result_message.estimated_tokens or 0
                ) + built.estimated_tokens
            else:
                step_parts.extend(built.parts)
                step_tokens += built.estimated_tokens

        following = history[idx + 1] if idx + 1 < len(history) else None
        if step_parts and not isinstance(following, ToolResultMessage):
            messages.append(
                UserMessage(
                    content=step_parts,
                    estimated_tokens=step_tokens,
                    cacheable=messages[-1].cacheable,
                )
            )
            step_parts = []
            step_tokens = 0

    # Tell the model when image limits removed content from the request.
    if image_drop_notice is not None:
        wrapped = (
            f"{SYSTEM_REMINDER_TAG_OPEN}\n"
            f"{image_drop_notice}\n"
            f"{SYSTEM_REMINDER_TAG_CLOSE}"
        )
        messages.append(UserMessage(content=wrapped))

    return messages
