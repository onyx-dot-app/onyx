"""Base interface for provider-specific prompt caching adapters."""

from abc import ABC, abstractmethod

from onyx.llm.interfaces import LLMConfig
from onyx.llm.model_request import ChatCompletionMessage


class PromptCacheProvider(ABC):
    """Abstract base class for provider-specific prompt caching logic."""

    def caches_leading_system_messages_separately(self) -> bool:
        """Whether a cache breakpoint can end between leading system messages.

        Other providers get one merged system message, and any later system
        message as a user message, because some chat templates (such as
        Qwen's) reject a system message that is not first.
        """
        return False

    @abstractmethod
    def cache_lifetime_seconds(self, llm_config: LLMConfig) -> int | None:
        """Seconds that a cached prompt prefix lives after the request that
        last read or wrote it; None when the provider sets no lifetime that
        Onyx can rely on."""
        raise NotImplementedError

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

        Returns:
            Combined and transformed messages ready for LLM API call
        """
        raise NotImplementedError
