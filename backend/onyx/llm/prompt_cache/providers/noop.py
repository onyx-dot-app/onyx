"""No-op provider adapter for providers without caching support."""

from onyx.llm.model_request import ChatCompletionMessage
from onyx.llm.prompt_cache.providers.base import PromptCacheProvider
from onyx.llm.prompt_cache.utils import prepare_messages_with_cacheable_transform


class NoOpPromptCacheProvider(PromptCacheProvider):
    """No-op adapter for providers that don't support prompt caching."""

    def supports_caching(self) -> bool:
        """No-op providers don't support caching."""
        return False

    def prepare_messages_for_caching(
        self,
        cacheable_prefix: list[ChatCompletionMessage] | None,
        suffix: list[ChatCompletionMessage],
        continuation: bool,
    ) -> list[ChatCompletionMessage]:
        """Return messages unchanged (no caching support).

        Args:
            cacheable_prefix: Optional cacheable prefix as a message list
            suffix: Non-cacheable suffix as a message list
            continuation: Whether to append suffix to last prefix message.
                Note: When cacheable_prefix is a string, it remains in its own content block.

        Returns:
            Combined messages (prefix + suffix)
        """
        return prepare_messages_with_cacheable_transform(
            cacheable_prefix=cacheable_prefix,
            suffix=suffix,
            continuation=continuation,
            transform_cacheable=None,
        )
