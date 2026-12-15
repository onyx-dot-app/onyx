from __future__ import annotations

from onyx.llm.interfaces import LLMConfig
from onyx.llm.model_request import UserMessage
from onyx.llm.prompt_cache.processor import process_with_prompt_cache


def _anthropic_config() -> LLMConfig:
    return LLMConfig(
        model_provider="anthropic",
        model_name="claude-sonnet",
        temperature=0,
        max_input_tokens=200_000,
    )


def test_canonical_cached_prompt_preserves_continuation_and_cache_boundary() -> None:
    from onyx.llm.models import TextContentPart
    from onyx.llm.prompt_cache.processor import cached_user_message

    message = cached_user_message(_anthropic_config(), "document\n", "chunk")

    assert message.text == "document\nchunk"
    assert isinstance(message.content, list)
    assert message.content == [
        TextContentPart(text="document\n", cache_control={"type": "ephemeral"}),
        TextContentPart(text="chunk"),
    ]


def test_multimodal_continuation_preserves_input_and_cache_control() -> None:
    from onyx.llm.models import (
        ImageContentPart,
        ImageUrlDetail,
        TextContentPart,
    )

    prefix = UserMessage(
        content=[
            TextContentPart(text="Document"),
            ImageContentPart(image_url=ImageUrlDetail(url="https://example.com/image")),
        ]
    )
    suffix = UserMessage(content="Question")
    original_prefix = prefix.model_copy(deep=True)
    original_suffix = suffix.model_copy(deep=True)

    processed = process_with_prompt_cache(
        llm_config=_anthropic_config(),
        cacheable_prefix=[prefix],
        suffix=[suffix],
        continuation=True,
    )

    assert isinstance(processed, list)
    assert len(processed) == 1
    assert isinstance(processed[0], UserMessage)
    assert processed[0].content == [
        TextContentPart(text="Document"),
        ImageContentPart(
            image_url=ImageUrlDetail(url="https://example.com/image"),
            cache_control={"type": "ephemeral"},
        ),
        TextContentPart(text="Question"),
    ]
    assert processed[0].cache_control is None
    assert prefix == original_prefix
    assert suffix == original_suffix
