"""Main processor for prompt caching."""

from onyx.llm.interfaces import LLMConfig
from onyx.llm.model_request import ChatCompletionMessage
from onyx.llm.model_request import UserMessage as ProviderUserMessage
from onyx.llm.models import UserMessage
from onyx.llm.prompt_cache.providers.factory import get_provider_adapter
from onyx.llm.prompt_cache.providers.noop import NoOpPromptCacheProvider
from onyx.utils.logger import setup_logger

logger = setup_logger()


def process_with_prompt_cache(
    llm_config: LLMConfig,
    cacheable_prefix: list[ChatCompletionMessage] | None,
    suffix: list[ChatCompletionMessage],
    continuation: bool = False,
) -> list[ChatCompletionMessage]:
    """Combine a cacheable prefix and a suffix with the provider's cache markers.

    Args:
        llm_config: Determines the provider and model, and so the cache adapter
        cacheable_prefix: Optional cacheable prefix. If None, no caching is attempted.
        suffix: The non-cacheable suffix to append
        continuation: If True, suffix should be appended to the last message
            of cacheable_prefix rather than being separate messages

    Returns:
        Combined and transformed messages ready for the LLM API call
    """
    if cacheable_prefix is None:
        return suffix

    provider_adapter = get_provider_adapter(llm_config)
    if not provider_adapter.supports_caching():
        logger.debug(
            "Provider %s does not support caching, combining messages without caching",
            llm_config.model_provider,
        )
    try:
        return provider_adapter.prepare_messages_for_caching(
            cacheable_prefix=cacheable_prefix,
            suffix=suffix,
            continuation=continuation,
        )
    except Exception as e:
        # Best-effort: fall back to the messages without cache markers.
        logger.warning(
            "Error processing prompt with caching for provider=%s: %s. Falling back to non-cached behavior.",
            llm_config.model_provider,
            str(e),
        )
        return NoOpPromptCacheProvider().prepare_messages_for_caching(
            cacheable_prefix=cacheable_prefix,
            suffix=suffix,
            continuation=continuation,
        )


def cached_user_message(llm_config: LLMConfig, prefix: str, suffix: str) -> UserMessage:
    """Prepare one continued user prompt with provider-specific cache metadata."""
    message = process_with_prompt_cache(
        llm_config,
        cacheable_prefix=[ProviderUserMessage(content=prefix)],
        suffix=[ProviderUserMessage(content=suffix)],
        continuation=True,
    )[0]
    if not isinstance(message, ProviderUserMessage):
        raise TypeError("User prompt caching must preserve the message role")
    return UserMessage(content=message.content)
