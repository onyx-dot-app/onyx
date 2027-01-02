"""Live checks that a repeated prompt prefix is read from the provider's cache."""

import os

import pytest

from onyx.llm.exceptions import ClassifiedLLMError
from onyx.llm.interfaces import GenerationContext
from onyx.llm.models import (
    GenerationOptions,
    GenerationRequest,
    Usage,
    UserMessage,
)
from onyx.llm.multi_llm import LitellmLLM
from onyx.tracing.flows import LLMFlow
from tests.common.models import CI_ANTHROPIC_MODEL
from tests.utils.secret_names import TestSecret

VERTEX_CLAUDE_MODEL_ENV = "VERTEX_CLAUDE_PROMPT_CACHE_MODEL"
DEFAULT_VERTEX_CLAUDE_MODEL = "claude-opus-4-5@20251101"
# A regional endpoint: the global endpoint can serve the second call from a
# region that does not hold the first call's cache entry.
VERTEX_CLAUDE_LOCATION_ENV = "VERTEX_CLAUDE_PROMPT_CACHE_LOCATION"
DEFAULT_VERTEX_CLAUDE_LOCATION = "us-east5"


def _assert_second_call_reads_cached_system_prompt(llm: LitellmLLM) -> None:
    """The first call writes the shared system prompt to the cache, and a second
    call with a different question reads it."""
    import random
    import string

    # The random salt keeps earlier runs' cache entries from matching.
    salt = "".join(random.choices(string.ascii_lowercase, k=32))
    system_prompt = f"{salt} You answer questions about this document.\n" + " ".join(
        f"Section {i}: This section discusses neural networks, deep learning, "
        f"natural language processing, computer vision, and reinforcement "
        f"learning, and how they change the way people use computers."
        for i in range(250)
    )
    usages: list[Usage] = []
    for question in (
        "Reply with exactly one lowercase word: topics",
        "Reply with exactly one lowercase word: neural",
    ):
        try:
            response = llm.invoke(
                GenerationRequest(
                    system_prompt=system_prompt,
                    messages=[UserMessage(content=question)],
                    options=GenerationOptions(max_tokens=16),
                ),
                GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
            )
        except ClassifiedLLMError as exc:
            if exc.error_code != "NOT_FOUND":
                raise
            pytest.fail(
                f"{llm.config.model_provider} cannot reach "
                f"{llm.config.model_name!r}. Set the test's model to a "
                f"Claude model that the account can use. Original error: {exc}"
            )
        if response.usage is None:
            pytest.fail(f"No usage reported for {llm.config.model_name!r}")
        print(f"{llm.config.model_provider} usage: {response.usage}")
        usages.append(response.usage)

    first, second = usages
    assert first.cache_creation_input_tokens > 0, first
    assert second.cache_read_input_tokens >= 0.9 * first.cache_creation_input_tokens, (
        first,
        second,
    )


@pytest.mark.secrets(TestSecret.ANTHROPIC_API_KEY)
def test_anthropic_prompt_caching_reads_cache(
    test_secrets: dict[TestSecret, str],
) -> None:
    _assert_second_call_reads_cached_system_prompt(
        LitellmLLM(
            api_key=test_secrets[TestSecret.ANTHROPIC_API_KEY],
            model_provider="anthropic",
            model_name=CI_ANTHROPIC_MODEL,
            max_input_tokens=200_000,
        )
    )


@pytest.mark.secrets(TestSecret.VERTEX_AI_SERVICE_ACCOUNT_JSON)
def test_vertex_claude_prompt_caching_reads_cache(
    test_secrets: dict[TestSecret, str],
) -> None:
    _assert_second_call_reads_cached_system_prompt(
        LitellmLLM(
            api_key=None,
            model_provider="vertex_ai",
            model_name=os.environ.get(
                VERTEX_CLAUDE_MODEL_ENV, DEFAULT_VERTEX_CLAUDE_MODEL
            ),
            max_input_tokens=200_000,
            custom_config={
                "vertex_credentials": test_secrets[
                    TestSecret.VERTEX_AI_SERVICE_ACCOUNT_JSON
                ],
                "vertex_location": os.environ.get(
                    VERTEX_CLAUDE_LOCATION_ENV, DEFAULT_VERTEX_CLAUDE_LOCATION
                ),
            },
        )
    )


@pytest.mark.secrets(
    TestSecret.AZURE_AI_CLAUDE_API_KEY, TestSecret.AZURE_AI_CLAUDE_API_BASE
)
def test_azure_claude_prompt_caching_reads_cache(
    azure_claude_llm: LitellmLLM,
) -> None:
    _assert_second_call_reads_cached_system_prompt(azure_claude_llm)
