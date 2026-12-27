"""A generation span carries the name the catalog prices the call by."""

from unittest.mock import MagicMock

import pytest

from onyx.llm.interfaces import LLMConfig
from onyx.tracing.flows import LLMFlow
from onyx.tracing.framework.provider import DefaultTraceProvider
from onyx.tracing.framework.setup import get_trace_provider, set_trace_provider
from onyx.tracing.llm_utils import llm_generation_span


@pytest.mark.parametrize(
    ("deployment_name", "base_model", "priced_as"),
    [
        (None, "claude-sonnet-4-5", "claude-sonnet-4-5"),
        # A provider-level deployment serves every model, so it decides.
        ("gpt-6-sol", "claude-sonnet-4-5", None),
        (None, None, None),
    ],
)
def test_aliased_deployment_span_is_priced_by_its_base_model(
    deployment_name: str | None, base_model: str | None, priced_as: str | None
) -> None:
    original_provider = get_trace_provider()
    provider = DefaultTraceProvider()
    set_trace_provider(provider)
    llm = MagicMock()
    llm.config = LLMConfig(
        model_provider="anthropic",
        model_name="my-sonnet",
        temperature=0.0,
        max_input_tokens=200_000,
        deployment_name=deployment_name,
        base_model=base_model,
    )
    try:
        with provider.create_trace("pricing"):
            with llm_generation_span(llm=llm, flow=LLMFlow.CHAT_RESPONSE) as span:
                pass
    finally:
        set_trace_provider(original_provider)

    assert span.span_data.routed_model == priced_as
