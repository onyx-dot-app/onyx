"""Vertex AI provider adapter for prompt caching."""

from onyx.llm.model_request import ChatCompletionMessage
from onyx.llm.prompt_cache.providers.base import PromptCacheProvider
from onyx.llm.prompt_cache.utils import prepare_messages_with_cacheable_transform


class VertexAIPromptCacheProvider(PromptCacheProvider):
    """Gemini adapter: Gemini caches repeated prefixes implicitly, so messages
    stay unchanged. Explicit Gemini context caches are not created."""

    def supports_caching(self) -> bool:
        """Gemini supports implicit prompt caching."""
        return True

    def prepare_messages_for_caching(
        self,
        cacheable_prefix: list[ChatCompletionMessage] | None,
        suffix: list[ChatCompletionMessage],
        continuation: bool,
    ) -> list[ChatCompletionMessage]:
        """Combine the messages without cache markers.

        Args:
            cacheable_prefix: Optional cacheable prefix
            suffix: Non-cacheable suffix
            continuation: Whether to append suffix to last prefix message

        Returns:
            Combined messages ready for LLM API call
        """
        return prepare_messages_with_cacheable_transform(
            cacheable_prefix=cacheable_prefix,
            suffix=suffix,
            continuation=continuation,
            transform_cacheable=None,
        )
