"""Anthropic provider adapter for prompt caching."""

from collections.abc import Sequence
from functools import partial

from pydantic import JsonValue

from onyx.configs.model_configs import LITELLM_EXTRA_BODY
from onyx.llm.interfaces import LLMConfig
from onyx.llm.model_request import ChatCompletionMessage, ToolMessage, UserMessage
from onyx.llm.prompt_cache.providers.base import PromptCacheProvider
from onyx.llm.prompt_cache.utils import prepare_messages_with_cacheable_transform

# The lifetime of an ephemeral cache entry, which each read renews.
EPHEMERAL_CACHE_LIFETIME_SECONDS = 300
# Anthropic accepts 4 markers in a request. A top-level `cache_control`, which an
# operator can add to each request body, is one of them.
# The setting is any JSON value, so a wrong type must not break the import.
_MAX_BREAKPOINTS = (
    3
    if isinstance(LITELLM_EXTRA_BODY, dict) and LITELLM_EXTRA_BODY.get("cache_control")
    else 4
)


def _cache_markers(message: ChatCompletionMessage) -> list[dict[str, JsonValue]]:
    """Caller markers at message and content-block levels."""
    markers = [message.cache_control] if message.cache_control is not None else []
    if isinstance(message.content, list):
        markers.extend(
            part.cache_control
            for part in message.content
            if part.cache_control is not None
        )
    return markers


def _has_one_hour_marker(message: ChatCompletionMessage) -> bool:
    return any(marker.get("ttl") == "1h" for marker in _cache_markers(message))


def _add_anthropic_cache_control(
    messages: Sequence[ChatCompletionMessage],
    *,
    available_breakpoints: int,
    one_hour_marker_follows: bool,
) -> Sequence[ChatCompletionMessage]:
    """Mark the head, context before the newest question, the prefix tail, and
    the opening of the newest answered turn: its question and the reminders after it.

    The context breakpoint allows different questions to reuse shared files.
    The tail also caches the question and tool rounds as the conversation grows.
    Claude models that do not get an earlier turn's thinking back share only the
    prefix up to that turn's opening with it. A breakpoint finds entries at most
    20 positions back, so after a long tool loop only a breakpoint at that
    opening reads the entry that the turn's first request wrote.
    Preserve caller markers and add boundaries only within the remaining budget.
    Anthropic rejects a 5-minute marker ahead of a 1-hour marker, so added
    markers go only after the last 1-hour marker.
    """
    result = list(messages)
    remaining = available_breakpoints - sum(
        len(_cache_markers(message)) for message in result
    )
    if not result or remaining <= 0:
        return result
    first_markable = (
        len(result)
        if one_hour_marker_follows
        else next(
            (
                index
                for index in range(len(result) - 1, -1, -1)
                if _has_one_hour_marker(result[index])
            ),
            0,
        )
    )
    latest_user = next(
        (
            index
            for index in range(len(result) - 1, -1, -1)
            if isinstance(result[index], UserMessage)
        ),
        0,
    )
    # Prioritize growing history when caller markers leave limited space.
    boundaries = [len(result) - 1, 0]
    if latest_user > 0:
        boundaries.append(latest_user - 1)
    # The first request of an answered turn ended at the last of the user
    # messages that open the turn: the question, or a reminder after it. User
    # messages after a tool result belong to the middle of a turn.
    opening: int | None = None
    answered = False
    for index in range(len(result) - 1, -1, -1):
        message = result[index]
        if isinstance(message, UserMessage):
            if answered and opening is None:
                opening = index
            continue
        answered = True
        if opening is not None:
            if not isinstance(message, ToolMessage):
                break
            opening = None
    if opening is not None:
        boundaries.append(opening)
    for index in dict.fromkeys(boundaries):
        if remaining <= 0:
            break
        message = result[index]
        if index < first_markable or message.cache_control is not None:
            continue
        cache_control = {"type": "ephemeral"}
        if isinstance(message.content, list):
            if not message.content or message.content[-1].cache_control is not None:
                continue
            content = [
                *message.content[:-1],
                message.content[-1].model_copy(update={"cache_control": cache_control}),
            ]
            result[index] = message.model_copy(
                update={"content": content, "cache_control": None}
            )
        else:
            result[index] = message.model_copy(update={"cache_control": cache_control})
        remaining -= 1
    return result


class AnthropicPromptCacheProvider(PromptCacheProvider):
    """Anthropic adapter for prompt caching (explicit caching with cache_control).
    implicit caching = just need to ensure byte-equivalent prefixes, and the provider
                       auto-detects and reuses them.
    explicit caching = the caller must do _something_ to enable provider-side caching.
    In this case, anthropic supports explicit caching via the cache_control parameter:
    https://platform.claude.com/docs/en/build-with-claude/prompt-caching
    """

    def caches_leading_system_messages_separately(self) -> bool:
        """The head breakpoint ends after the first system message, so the
        shared system prompt caches across users."""
        return True

    def cache_lifetime_seconds(self, llm_config: LLMConfig) -> int:  # noqa: ARG002
        return EPHEMERAL_CACHE_LIFETIME_SECONDS

    def prepare_messages_for_caching(
        self,
        cacheable_prefix: list[ChatCompletionMessage] | None,
        suffix: list[ChatCompletionMessage],
        continuation: bool,
        tool_markers: int = 0,
    ) -> list[ChatCompletionMessage]:
        """Prepare messages for Anthropic caching.

        Anthropic requires cache_control parameter on cacheable messages.
        We mark the head, context boundary, previous opening, and tail of the
        cacheable prefix.

        Args:
            cacheable_prefix: Optional cacheable prefix
            suffix: Non-cacheable suffix
            continuation: Whether to append suffix to last prefix message
            tool_markers: Caller cache markers on the request's tools, which share
                the budget of 4

        Returns:
            Combined messages with cache_control on cacheable messages
        """
        return prepare_messages_with_cacheable_transform(
            cacheable_prefix=cacheable_prefix,
            suffix=suffix,
            continuation=continuation,
            transform_cacheable=partial(
                _add_anthropic_cache_control,
                available_breakpoints=_MAX_BREAKPOINTS
                - tool_markers
                - sum(len(_cache_markers(message)) for message in suffix),
                one_hour_marker_follows=any(map(_has_one_hour_marker, suffix)),
            ),
        )
