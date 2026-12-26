"""Prompt cache adapter that adds no cache markers."""

from onyx.llm.interfaces import LLMConfig
from onyx.llm.model_request import ChatCompletionMessage
from onyx.llm.prompt_cache.providers.base import PromptCacheProvider
from onyx.llm.prompt_cache.utils import prepare_messages_with_cacheable_transform


class NoOpPromptCacheProvider(PromptCacheProvider):
    """Adds no cache markers: for providers without prompt caching and for
    Gemini, which caches repeated prefixes implicitly."""

    def cache_lifetime_seconds(self, llm_config: LLMConfig) -> None:  # noqa: ARG002
        """Implicit caches expire without a stated lifetime."""
        return None

    def prepare_messages_for_caching(
        self,
        cacheable_prefix: list[ChatCompletionMessage] | None,
        suffix: list[ChatCompletionMessage],
        continuation: bool,
        tool_markers: int = 0,  # noqa: ARG002
    ) -> list[ChatCompletionMessage]:
        """Combine the messages without cache markers.

        Args:
            cacheable_prefix: Optional cacheable prefix as a message list
            suffix: Non-cacheable suffix as a message list
            continuation: Whether to append suffix to last prefix message
            tool_markers: Unused; no marker budget to share

        Returns:
            Combined messages (prefix + suffix)
        """
        return prepare_messages_with_cacheable_transform(
            cacheable_prefix=cacheable_prefix,
            suffix=suffix,
            continuation=continuation,
            transform_cacheable=None,
        )
