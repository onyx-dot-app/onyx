"""Base interface for provider-specific prompt caching adapters."""

from abc import ABC, abstractmethod

from onyx.llm.model_request import ChatCompletionMessage


class PromptCacheProvider(ABC):
    """Abstract base class for provider-specific prompt caching logic."""

    @abstractmethod
    def supports_caching(self) -> bool:
        """Whether this provider supports prompt caching.

        Returns:
            True if caching is supported, False otherwise
        """
        raise NotImplementedError

    def caches_leading_system_messages_separately(self) -> bool:
        """Whether a cache breakpoint can end between leading system messages.

        Other providers get one merged system message, because some chat
        templates (such as Qwen's) reject a second system message.
        """
        return False

    @abstractmethod
    def prepare_messages_for_caching(
        self,
        cacheable_prefix: list[ChatCompletionMessage] | None,
        suffix: list[ChatCompletionMessage],
        continuation: bool,
    ) -> list[ChatCompletionMessage]:
        """Transform messages to enable caching.

        Args:
            cacheable_prefix: Optional cacheable prefix as a message list
            suffix: Non-cacheable suffix as a message list
            continuation: If True, suffix should be appended to the last message
                of cacheable_prefix rather than being separate messages.
                Note: When cacheable_prefix is a string, it should remain in its own
                content block even if continuation=True.

        Returns:
            Combined and transformed messages ready for LLM API call
        """
        raise NotImplementedError
