"""Provider request messages in the OpenAI Chat Completions shape."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections.abc import Sequence
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field, JsonValue

from onyx.llm import models as app
from onyx.llm.constants import LlmProviderNames
from onyx.llm.model_capabilities import (
    is_mistral_family_name,
    model_identity_names,
    model_needs_formatting_reenabled,
)
from onyx.llm.models import (
    AnyThinkingBlock,
    ContentPart,
    ReasoningItemBlock,
    TextContentPart,
)
from onyx.tools.tool_name import sanitize_tool_name

if TYPE_CHECKING:
    from onyx.llm.interfaces import LLMConfig

# Specifically for OpenAI models, this prefix needs to be in place for the model to output markdown and correct styling
CODE_BLOCK_MARKDOWN = "Formatting re-enabled. "


class RequestFunctionCall(BaseModel):
    """Complete function call sent in conversation history."""

    name: str
    arguments: str


class ToolCall(BaseModel):
    type: Literal["function"] = "function"
    id: str
    function: RequestFunctionCall


# Base class for all cacheable messages
class CacheableMessage(BaseModel):
    cache_control: dict[str, JsonValue] | None = None
    # Where a provider that places its own markers (OpenAI's
    # prompt_cache_breakpoint) ends a cached prefix. Excluded from model_dump;
    # the LiteLLM wrapper carries it on the serialized message.
    cache_breakpoint: bool = Field(default=False, exclude=True)


class SystemMessage(CacheableMessage):
    role: Literal["system"] = "system"
    content: str


class UserMessage(CacheableMessage):
    role: Literal["user"] = "user"
    content: str | list[ContentPart]


class ReasoningSummaryText(BaseModel):
    type: Literal["summary_text"] = "summary_text"
    text: str


class ReasoningItem(BaseModel):
    """An OpenAI reasoning item as LiteLLM's responses bridge replays it."""

    type: Literal["reasoning"] = "reasoning"
    id: str
    summary: list[ReasoningSummaryText]
    encrypted_content: str


class AssistantMessage(CacheableMessage):
    role: Literal["assistant"] = "assistant"
    content: str | None = None
    tool_calls: list[ToolCall] | None = None
    # Anthropic signed thinking; replayed through `thinking_blocks`.
    thinking_blocks: list[AnyThinkingBlock] | None = None
    # OpenAI reasoning items; replayed through the responses bridge.
    reasoning_items: list[ReasoningItem] | None = None


class ToolMessage(CacheableMessage):
    role: Literal["tool"] = "tool"
    # Parts only on a route that takes images in a tool result
    # (`tool_results_take_images`).
    content: str | list[ContentPart]
    tool_call_id: str


ChatCompletionMessage = SystemMessage | UserMessage | AssistantMessage | ToolMessage


def cacheable_message_count(messages: Sequence[app.Message]) -> int:
    """Count the leading cacheable messages, which end the cacheable prefix
    that provider prompt caching marks."""
    return next(
        (index for index, message in enumerate(messages) if not message.cacheable),
        len(messages),
    )


# custom_config keys that hold credentials: a name segment such as key, token
# or credentials (api_key, AWS_SECRET_ACCESS_KEY, vertex_credentials), not a
# routing key that only contains one (portkey_api_mode).
_CREDENTIAL_CONFIG_KEY = re.compile(
    r"(^|_)(key|secret|token|credentials?|password)(_|$)", re.IGNORECASE
)


def prompt_cache_digest(request: app.GenerationRequest, config: LLMConfig) -> str:
    """A short digest of what decides whether `request` can read the prompt
    cache entry of an earlier request: the model configuration, including its
    reasoning settings, endpoint and the routing in `custom_config` (region,
    project, API surface), without credentials; the system prompt, the tools
    and the options that key the cache (all but the output limit); and the
    cacheable messages before the first model output. Those messages hold the instructions and files that assembly
    places before the conversation, which can change while the chat is idle.
    A change in any of them makes the cache miss."""
    cacheable = request.messages[: cacheable_message_count(request.messages)]
    head = next(
        (
            cacheable[:index]
            for index, message in enumerate(cacheable)
            if isinstance(message, app.AssistantMessage)
        ),
        cacheable,
    )
    payload = json.dumps(
        [
            # Every setting that shapes the provider request, without
            # credentials and the settings that do not key the cache.
            config.model_dump(
                mode="json",
                exclude={"api_key", "custom_config", "temperature", "max_input_tokens"},
            ),
            {
                key: value
                for key, value in (config.custom_config or {}).items()
                if not _CREDENTIAL_CONFIG_KEY.search(key)
            },
            request.system_prompt,
            [message.model_dump(mode="json", exclude={"id"}) for message in head],
            [tool.model_dump(mode="json") for tool in request.tools],
            sorted(request.allowed_tool_names)
            if request.allowed_tool_names is not None
            else None,
            request.options.model_dump(mode="json", exclude={"max_tokens"}),
        ],
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def serialize_request(
    request: app.GenerationRequest, config: LLMConfig
) -> tuple[list[ChatCompletionMessage], int]:
    """Serialize provider messages and return the cacheable prefix length."""
    history = (
        [app.SystemMessage(content=request.system_prompt, cacheable=True)]
        if request.system_prompt
        else []
    ) + request.messages
    messages: list[ChatCompletionMessage] = []
    cacheable_prefix = cacheable_message_count(history)
    # Ollama sends no tool call id with an assistant message, and a Mistral
    # model rejects a tool result whose id it did not see. Only for those
    # models, the tool history goes as text. Any other model gets real tool
    # messages: a model that reads its calls as text writes its next call as
    # text too.
    flatten_tool_history = (
        config.model_provider == LlmProviderNames.OLLAMA_CHAT
        and is_mistral_family_name(
            model_identity_names(
                config.model_name, config.deployment_name, config.base_model
            )
        )
    )
    for message in history:
        if isinstance(message, app.AssistantMessage):
            content = [
                block.model_copy(update={"name": sanitize_tool_name(block.name)})
                if isinstance(block, app.ToolCall)
                else block
                for block in message.content
            ]
            message = message.model_copy(update={"content": content})
            if flatten_tool_history and message.tool_calls:
                calls = [
                    f"[Tool Call] name={call.name} id={call.id} args={json.dumps(call.arguments)}"
                    for call in message.tool_calls
                ]
                messages.append(
                    AssistantMessage(
                        content="\n".join(
                            ([message.text] if message.text else []) + calls
                        )
                    )
                )
                continue
        if isinstance(message, app.ToolResultMessage) and not message.tool_call_id:
            raise ValueError("Provider tool messages require tool_call_id")
        if flatten_tool_history and isinstance(message, app.ToolResultMessage):
            messages.append(
                UserMessage(
                    content=f"[Tool Result] id={message.tool_call_id}\n{message.text}"
                )
            )
        else:
            messages.append(format_provider_message(message))
    if model_needs_formatting_reenabled(
        config.model_name, config.deployment_name, config.base_model
    ):
        for index, message in enumerate(messages):
            if isinstance(message, SystemMessage):
                messages[index] = SystemMessage(
                    content=CODE_BLOCK_MARKDOWN + message.content
                )
                break
    return messages, cacheable_prefix


def merge_leading_system_messages(
    messages: list[ChatCompletionMessage], cacheable_prefix: int
) -> tuple[list[ChatCompletionMessage], int]:
    """Join the leading system messages into one and return the new cacheable
    prefix length. The prefix is empty when it ended inside the merged block."""
    contents: list[str] = []
    for message in messages:
        if not isinstance(message, SystemMessage):
            break
        contents.append(message.content)
    leading = len(contents)
    if leading < 2:
        return messages, cacheable_prefix
    prefix = cacheable_prefix - (leading - 1) if cacheable_prefix >= leading else 0
    return [SystemMessage(content="\n\n".join(contents)), *messages[leading:]], prefix


def later_system_messages_as_user(
    messages: list[ChatCompletionMessage],
) -> list[ChatCompletionMessage]:
    """Send each system message after the first message, such as a compaction
    summary, as a user message in the same place."""
    return [
        UserMessage(content=message.content)
        if index and isinstance(message, SystemMessage)
        else message
        for index, message in enumerate(messages)
    ]


def format_provider_message(message: app.Message) -> ChatCompletionMessage:
    """Serialize message content, replaying thinking only when provider signatures exist."""
    if isinstance(message, app.SystemMessage):
        return SystemMessage(content=message.content)
    if isinstance(message, app.UserMessage):
        return UserMessage(content=message.content)
    if isinstance(message, app.AssistantMessage):
        blocks = message.thinking_blocks or []
        reasoning_items = [
            ReasoningItem(
                id=block.id,
                summary=[ReasoningSummaryText(text=text) for text in block.summary],
                encrypted_content=block.encrypted_content,
            )
            for block in blocks
            if isinstance(block, ReasoningItemBlock)
        ]
        thinking_blocks = [
            block for block in blocks if not isinstance(block, ReasoningItemBlock)
        ]
        return AssistantMessage(
            content=message.text or None,
            thinking_blocks=thinking_blocks or None,
            reasoning_items=reasoning_items or None,
            tool_calls=[
                ToolCall(
                    id=call.id,
                    function=RequestFunctionCall(
                        name=call.name, arguments=json.dumps(call.arguments)
                    ),
                )
                for call in message.tool_calls
            ]
            or None,
        )
    if isinstance(message, app.ToolResultMessage):
        if not message.tool_call_id:
            raise ValueError("Provider tool messages require tool_call_id")
        return ToolMessage(
            content=[TextContentPart(text=message.content), *message.model_parts]
            if message.model_parts
            else message.content,
            tool_call_id=message.tool_call_id,
        )
    raise TypeError(f"Unsupported message type: {type(message).__name__}")


def serialize_tools(tools: Sequence[app.ToolDefinition]) -> list[dict[str, JsonValue]]:
    """Provider tool declarations that own their schemas: LiteLLM's Vertex AI
    route changes a schema in place."""
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": copy.deepcopy(tool.parameters),
                "strict": tool.strict,
            },
        }
        for tool in tools
    ]


def estimate_text_tokens(text: str) -> int:
    """Estimate text size for prompt cache telemetry."""
    return (len(text) + 3) // 4


def cache_split_stats(
    request: app.GenerationRequest, prefix_length: int
) -> dict[str, str]:
    """Describe the serialized prefix using already resolved image/token estimates."""
    stats = {
        "cacheable_prefix_msgs": str(prefix_length),
        "history_msgs": str(len(request.messages) + bool(request.system_prompt)),
    }
    prefix_tokens = 0
    remaining = prefix_length
    if request.system_prompt and remaining:
        prefix_tokens += estimate_text_tokens(request.system_prompt)
        remaining -= 1
    for message in request.messages[:remaining]:
        if message.estimated_tokens is None and (
            isinstance(message, app.UserMessage)
            and not isinstance(message.content, str)
            and any(isinstance(part, app.ImageContentPart) for part in message.content)
            or isinstance(message, app.ToolResultMessage)
            and message.model_parts
            or isinstance(message, app.AssistantMessage)
            and any(not isinstance(part, app.TextContent) for part in message.content)
        ):
            # A text-only estimate would hide image, reasoning, or tool-call costs.
            return stats
        prefix_tokens += (
            message.estimated_tokens
            if message.estimated_tokens is not None
            else estimate_text_tokens(message.text)
        )
    stats["cacheable_prefix_tokens"] = str(prefix_tokens)
    return stats
