"""Generation deadlines stop cooperative work and preserve parent runs."""

import threading
from unittest.mock import patch

import httpx
import pytest

from onyx.llm.cancellation import (
    CancellationSignal,
    current_cancellation,
)
from onyx.llm.constants import LlmProviderNames
from onyx.llm.exceptions import LLMTimeoutError
from onyx.llm.factory import get_llm
from onyx.llm.interfaces import GenerationContext
from onyx.llm.models import GenerationRequest
from onyx.llm.multi_llm import LitellmLLM
from onyx.llm.utils import test_llm as probe_llm


@pytest.mark.parametrize("streaming", [False, True])
def test_deadline_stops_cooperative_provider_call(streaming: bool) -> None:
    cleaned_up = threading.Event()
    parent = CancellationSignal()
    client = LitellmLLM(
        api_key="test-key",
        model_provider="openai",
        model_name="gpt-6-luna",
        max_input_tokens=1000,
    )

    def pending_response(**_kwargs: object) -> None:
        signal = current_cancellation()
        assert signal is not None
        try:
            clock.return_value += 1
            signal.check()
        finally:
            cleaned_up.set()

    context = GenerationContext(cancellation=parent, total_timeout_s=0.05)
    with (
        patch("onyx.llm.litellm_singleton.litellm.completion", pending_response),
        patch("onyx.llm.multi_llm.time.monotonic", return_value=10.0) as clock,
    ):
        with pytest.raises(LLMTimeoutError, match="total timeout"):
            if streaming:
                list(client.stream(GenerationRequest(), context))
            else:
                client.invoke(GenerationRequest(), context)
    assert cleaned_up.is_set()
    assert not parent.cancelled


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("rate_limit", [False, True])
def test_public_calls_normalize_provider_failures(
    streaming: bool, rate_limit: bool
) -> None:
    from litellm.exceptions import RateLimitError, Timeout

    from onyx.llm.exceptions import LLMRateLimitError

    client = LitellmLLM(
        api_key="test-key",
        model_provider="openai",
        model_name="gpt-6-luna",
        max_input_tokens=1000,
    )
    error_type = RateLimitError if rate_limit else Timeout
    expected = LLMRateLimitError if rate_limit else LLMTimeoutError
    failure = error_type(
        message="provider error", model="gpt-6-luna", llm_provider="openai"
    )
    method = "stream_raw" if streaming else "invoke_raw"
    with patch.object(client, method, side_effect=failure):
        with pytest.raises(expected, match="provider error"):
            if streaming:
                list(client.stream(GenerationRequest()))
            else:
                client.invoke(GenerationRequest())


def test_nested_cancel_listener_keeps_outer_registration() -> None:
    signal = CancellationSignal()
    cancelled = threading.Event()
    with signal.on_cancel(cancelled.set):
        with signal.on_cancel(cancelled.set):
            pass
        signal.cancel()
    assert cancelled.is_set()


@pytest.mark.parametrize(
    "provider",
    [
        LlmProviderNames.OPENAI,
        LlmProviderNames.OPENAI_COMPATIBLE,
        LlmProviderNames.AZURE,
        LlmProviderNames.LITELLM_PROXY,
        LlmProviderNames.LM_STUDIO,
        LlmProviderNames.PORTKEY,
        LlmProviderNames.ANTHROPIC,
        LlmProviderNames.OLLAMA_CHAT,
        LlmProviderNames.OPENROUTER,
        # LiteLLM refuses the retry argument for this one.
        "gradient_ai",
    ],
)
def test_probe_sends_two_requests_to_a_silent_provider(
    monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    requests: list[httpx.Request] = []

    def send(_: httpx.Client, request: httpx.Request, **_kwargs: object) -> None:
        # LiteLLM also asks a local Ollama for the model's details.
        if request.url.host == "provider.test":
            requests.append(request)
        raise httpx.ConnectTimeout("no answer", request=request)

    monkeypatch.setattr(httpx.Client, "send", send)
    llm = get_llm(
        provider=provider,
        model="local-model",
        max_input_tokens=1000,
        deployment_name=None,
        api_key="test",
        api_base="http://provider.test",
        api_version="2024-10-21",
    )
    with patch("onyx.llm.multi_llm._env_injection_enabled", return_value=False):
        assert probe_llm(llm) is not None
    assert len(requests) == 2
