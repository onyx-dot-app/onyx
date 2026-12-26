"""Prepare Onyx message content, attachments, reminders, and token estimates."""

import json
from collections.abc import Callable, Sequence

from onyx.agents.compaction import IMAGE_TOKEN_ESTIMATE
from onyx.chat.models import PromptMetadata
from onyx.chat.tool_images import (
    ToolImage,
    capped_positions,
    tool_image_parts,
    tool_images,
)
from onyx.configs.app_configs import ENABLE_AZURE_IMAGE_CAP
from onyx.file_store.models import ChatFileType, ChatLoadedFile
from onyx.llm.interfaces import LLMConfig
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
from onyx.prompts.chat_prompts import (
    IMAGE_DROP_REMINDER,
    NO_TEXT_USER_MESSAGE,
    NON_VISION_IMAGE_MARKER,
)
from onyx.prompts.constants import SYSTEM_REMINDER_TAG_CLOSE, SYSTEM_REMINDER_TAG_OPEN
from onyx.utils.b64 import get_image_type_from_bytes
from onyx.utils.logger import setup_logger

logger = setup_logger()


# Azure OpenAI documents a 50-image limit per request; other Azure-hosted
# models don't publish one. When ENABLE_AZURE_IMAGE_CAP=true is set, we cap
# all Azure providers at 50 to avoid raw 400s from the gateway. Off by
# default — no cap is applied to any provider.
_AZURE_DEFAULT_IMAGE_CAP = 50

_NON_VISION_MARKER_TOKEN_FALLBACK = 40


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


def _select_recent_image_indices(
    history: Sequence[Message], cap: int
) -> tuple[set[tuple[int, int]], int]:
    """Pick which (msg_idx, part_idx) positions to keep when the request has
    more images than the cap. Walks messages newest-to-oldest (recency wins
    across turns) but walks images within each message in attachment order
    (earlier positions preferred). Project images are in the fixed preamble,
    so newer user attachments take priority when the cap is reached.

    Returns the keep-set and the count of images that would be dropped. Only
    image parts on non-reminder user messages count, so cap slots aren't
    wasted on images that would never reach the LLM.
    """
    keep: set[tuple[int, int]] = set()
    total = 0
    for msg_idx in range(len(history) - 1, -1, -1):
        msg = history[msg_idx]
        if not isinstance(msg, UserMessage) or prompt_metadata(msg).is_reminder:
            continue
        for part_idx, part in enumerate(_user_content_parts(msg)):
            if isinstance(part, TextContentPart):
                continue
            total += 1
            if len(keep) < cap:
                keep.add((msg_idx, part_idx))
    return keep, max(0, total - cap)


def _format_user_message(
    message: UserMessage,
    message_index: int,
    supports_images: bool,
    keep_images: set[tuple[int, int]] | None,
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
        if keep_images is not None and (message_index, part_index) not in keep_images:
            continue
        # History can contain images even when the current model cannot accept
        # them (e.g. the user switched models mid-session). Sending them yields a
        # provider 400, so replay a text marker instead.
        if not supports_images:
            marker = (
                NON_VISION_IMAGE_MARKER.format(file_id=part.file_id)
                if isinstance(part, ChatLoadedFile)
                else "[Image omitted: the selected model does not support image input.]"
            )
            content.append(TextContentPart(text=marker))
            image_tokens += (
                token_counter(marker)
                if token_counter is not None
                else _NON_VISION_MARKER_TOKEN_FALLBACK
            )
        elif isinstance(part, ImageContentPart):
            content.append(part.model_copy(deep=True))
            image_tokens += IMAGE_TOKEN_ESTIMATE
        else:
            # Materialization updates the descriptor; only the loader cache is shared.
            part = part.model_copy()
            try:
                image_type = get_image_type_from_bytes(part.content)
                image_url = f"data:{image_type};base64,{part.to_base64()}"
                content.extend(
                    [
                        TextContentPart(
                            text=f"[attached image — file_id: {part.file_id}]"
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
    image_cap = (
        resolve_image_cap(llm_config.model_provider) if supports_image_input else None
    )
    keep_image_indices: set[tuple[int, int]] | None = None
    image_drop_notice: str | None = None
    if image_cap is not None:
        keep_image_indices, dropped_image_count = _select_recent_image_indices(
            history, image_cap
        )
        if dropped_image_count > 0:
            logger.warning(
                "Image cap enforced: provider=%s model=%s cap=%d dropped=%d",
                llm_config.model_provider,
                llm_config.model_name,
                image_cap,
                dropped_image_count,
            )
            image_drop_notice = IMAGE_DROP_REMINDER.format(
                dropped_count=dropped_image_count
            )

    shown_tool_images = capped_positions(
        [len(images) for images in result_images.values()]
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
                _format_user_message(
                    msg, idx, supports_image_input, keep_image_indices, token_counter
                )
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
