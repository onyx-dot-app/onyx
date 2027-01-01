import time
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from unittest.mock import MagicMock, patch

import httpx
import pytest
from litellm.exceptions import MidStreamFallbackError, RateLimitError
from litellm.exceptions import Timeout as LiteLLMTimeout
from litellm.types.utils import Delta as LiteLLMDelta
from litellm.types.utils import ModelResponseStream as LiteLLMStream
from litellm.types.utils import StreamingChoices as LiteLLMChoice

from onyx.llm.cancellation import generation_scope, wait_before_retry
from onyx.llm.exceptions import litellm_exception_to_error_msg
from onyx.llm.interfaces import GenerationContext
from onyx.llm.model_request import ChatCompletionMessage
from onyx.llm.model_request import UserMessage as ProviderUserMessage
from onyx.llm.model_response import Delta, ModelResponseStream, StreamingChoice
from onyx.llm.models import (
    GenerationDoneEvent,
    GenerationRequest,
    TextDeltaEvent,
    ThinkingDeltaEvent,
    UserMessage,
)
from onyx.llm.multi_llm import (
    LitellmLLM,
    LLMRateLimitError,
    LLMTimeoutError,
    _is_quota_error,
    _rate_limit_backoff_s,
)


def _make_fake_llm() -> MagicMock:
    llm = MagicMock()
    llm.config.model_name = "gpt-test"
    llm.config.model_provider = "openai"
    llm._track_llm_cost = MagicMock()
    return llm


def _make_prompt() -> list[ChatCompletionMessage]:
    return [ProviderUserMessage(content="hello")]


def _make_stream_response(content: str) -> ModelResponseStream:
    return ModelResponseStream(
        id="chunk-1",
        created="1",
        choice=StreamingChoice(delta=Delta(content=content)),
    )


def test_stream_retries_timeout_before_first_chunk() -> None:
    fake_llm = _make_fake_llm()
    translated_chunk = _make_stream_response("hello")
    attempt_count = 0

    def completion_side_effect(**_kwargs: object) -> list[object]:
        nonlocal attempt_count
        attempt_count += 1
        if attempt_count == 1:
            raise LiteLLMTimeout("timed out", "gpt-test", "openai")
        return [object()]

    fake_llm._completion = MagicMock(side_effect=completion_side_effect)

    with (
        patch("onyx.llm.multi_llm.LLM_FIRST_CHUNK_MAX_RETRIES", 1),
        patch("onyx.llm.multi_llm.is_true_openai_model", return_value=False),
        patch(
            "onyx.llm.model_response.from_litellm_model_response_stream",
            return_value=translated_chunk,
        ),
        patch("onyx.llm.multi_llm.logger") as mock_logger,
    ):
        # Bind the unbound method to a fake self to isolate retry behavior.
        results = list(LitellmLLM.stream_raw(fake_llm, prompt=_make_prompt()))

    assert len(results) == 1
    assert results[0].choice.delta.content == "hello"
    assert fake_llm._completion.call_count == 2
    mock_logger.warning.assert_called_once()


def test_stream_does_not_retry_after_first_chunk() -> None:
    fake_llm = _make_fake_llm()
    translated_chunk = _make_stream_response("partial")

    def stream_then_timeout() -> Iterator[object]:
        yield object()
        raise LiteLLMTimeout("timed out", "gpt-test", "openai")

    fake_llm._completion = MagicMock(return_value=stream_then_timeout())

    with (
        patch("onyx.llm.multi_llm.LLM_FIRST_CHUNK_MAX_RETRIES", 2),
        patch("onyx.llm.multi_llm.is_true_openai_model", return_value=False),
        patch(
            "onyx.llm.model_response.from_litellm_model_response_stream",
            return_value=translated_chunk,
        ),
        patch("onyx.llm.multi_llm.logger") as mock_logger,
    ):
        # Bind the unbound method to a fake self to isolate retry behavior.
        with pytest.raises(LLMTimeoutError) as raised:
            list(LitellmLLM.stream_raw(fake_llm, prompt=_make_prompt()))

    assert isinstance(raised.value.__cause__, LiteLLMTimeout)
    assert fake_llm._completion.call_count == 1
    mock_logger.warning.assert_not_called()


def test_stream_keeps_the_answer_when_the_body_fails_after_finish_reason() -> None:
    fake_llm = _make_fake_llm()
    answer = _make_stream_response("answer")
    finish = ModelResponseStream(
        id="chunk-2", created="1", choice=StreamingChoice(finish_reason="stop")
    )
    translated = iter([answer, finish])

    def finish_then_timeout() -> Iterator[object]:
        yield object()
        yield object()
        raise LiteLLMTimeout("timed out", "gpt-test", "openai")

    fake_llm._completion = MagicMock(return_value=finish_then_timeout())

    with (
        patch("onyx.llm.multi_llm.is_true_openai_model", return_value=False),
        patch(
            "onyx.llm.model_response.from_litellm_model_response_stream",
            side_effect=lambda _chunk: next(translated),
        ),
    ):
        results = list(LitellmLLM.stream_raw(fake_llm, prompt=_make_prompt()))

    assert results == [answer, finish]
    assert fake_llm._completion.call_count == 1


def test_stream_maps_a_rate_limit_wrapped_mid_stream() -> None:
    """litellm wraps a 429 raised during a stream in MidStreamFallbackError and
    leaves __cause__ empty. The gateway checks for LLMRateLimitError, and chat's
    classifier follows __cause__, so both need the unwrapped 429."""
    fake_llm = _make_fake_llm()
    translated_chunk = _make_stream_response("partial")
    rate_limit = RateLimitError("rate limited", "openai", "gpt-test")

    def stream_then_rate_limit() -> Iterator[object]:
        yield object()
        raise MidStreamFallbackError(
            message="rate limited",
            model="gpt-test",
            llm_provider="openai",
            original_exception=rate_limit,
        )

    fake_llm._completion = MagicMock(return_value=stream_then_rate_limit())

    with (
        patch("onyx.llm.multi_llm.is_true_openai_model", return_value=False),
        patch(
            "onyx.llm.model_response.from_litellm_model_response_stream",
            return_value=translated_chunk,
        ),
    ):
        with pytest.raises(LLMRateLimitError) as raised:
            list(LitellmLLM.stream_raw(fake_llm, prompt=_make_prompt()))

    assert raised.value.__cause__ is rate_limit
    assert fake_llm._completion.call_count == 1


def _rate_limit(
    retry_after: str | None = None, message: str = "rate limited"
) -> RateLimitError:
    headers = {"retry-after": retry_after} if retry_after is not None else {}
    return RateLimitError(
        message,
        "openai",
        "gpt-test",
        response=httpx.Response(
            429,
            headers=headers,
            request=httpx.Request("POST", "https://api.openai.com"),
        ),
    )


@pytest.mark.parametrize(
    ("retry_after", "waits"),
    [
        # No Retry-After: the wait doubles on each attempt.
        (None, [2.0, 4.0]),
        # The provider's Retry-After, never longer than the cap.
        ("7", [7.0, 7.0]),
        ("600", [30.0, 30.0]),
    ],
)
def test_stream_retries_a_rate_limit_before_the_first_chunk_after_a_wait(
    retry_after: str | None, waits: list[float]
) -> None:
    fake_llm = _make_fake_llm()
    translated_chunk = _make_stream_response("hello")
    attempt_count = 0

    def completion_side_effect(**_kwargs: object) -> list[object]:
        nonlocal attempt_count
        attempt_count += 1
        if attempt_count <= 2:
            raise _rate_limit(retry_after)
        return [object()]

    fake_llm._completion = MagicMock(side_effect=completion_side_effect)

    with (
        patch("onyx.llm.multi_llm.LLM_FIRST_CHUNK_MAX_RETRIES", 2),
        patch("onyx.llm.multi_llm.is_true_openai_model", return_value=False),
        patch(
            "onyx.llm.model_response.from_litellm_model_response_stream",
            return_value=translated_chunk,
        ),
        patch("onyx.llm.multi_llm.wait_before_retry") as wait,
    ):
        results = list(LitellmLLM.stream_raw(fake_llm, prompt=_make_prompt()))

    assert [chunk.choice.delta.content for chunk in results] == ["hello"]
    assert fake_llm._completion.call_count == 3
    assert [call.args[0] for call in wait.call_args_list] == waits


def test_stream_raises_the_rate_limit_after_the_last_retry() -> None:
    fake_llm = _make_fake_llm()
    fake_llm._completion = MagicMock(side_effect=_rate_limit())

    with (
        patch("onyx.llm.multi_llm.LLM_FIRST_CHUNK_MAX_RETRIES", 1),
        patch("onyx.llm.multi_llm.is_true_openai_model", return_value=False),
        patch("onyx.llm.multi_llm.wait_before_retry") as wait,
    ):
        with pytest.raises(LLMRateLimitError):
            list(LitellmLLM.stream_raw(fake_llm, prompt=_make_prompt()))

    assert fake_llm._completion.call_count == 2
    assert wait.call_count == 1


def _real_llm() -> LitellmLLM:
    return LitellmLLM(
        api_key="test-key",
        model_provider="openai",
        model_name="gpt-6-luna",
        max_input_tokens=1000,
    )


def test_stream_retries_a_rate_limit_of_the_initial_request() -> None:
    # _completion maps the 429 of the request to LLMRateLimitError.
    completion = MagicMock(side_effect=_rate_limit("3"))

    with (
        patch("onyx.llm.multi_llm.LLM_FIRST_CHUNK_MAX_RETRIES", 1),
        patch("onyx.llm.litellm_singleton.litellm.completion", completion),
        patch("onyx.llm.multi_llm.wait_before_retry") as wait,
    ):
        with pytest.raises(LLMRateLimitError):
            list(_real_llm().stream_raw(prompt=_make_prompt()))

    assert completion.call_count == 2
    assert [call.args[0] for call in wait.call_args_list] == [3.0]


def test_stream_does_not_retry_an_exhausted_quota() -> None:
    completion = MagicMock(
        side_effect=_rate_limit(
            message="You exceeded your current quota (insufficient_quota)."
        )
    )

    with (
        patch("onyx.llm.multi_llm.LLM_FIRST_CHUNK_MAX_RETRIES", 2),
        patch("onyx.llm.litellm_singleton.litellm.completion", completion),
        patch("onyx.llm.multi_llm.wait_before_retry") as wait,
    ):
        with pytest.raises(LLMRateLimitError):
            list(_real_llm().stream_raw(prompt=_make_prompt()))

    assert completion.call_count == 1
    wait.assert_not_called()


def test_the_retry_wait_ends_at_the_generation_deadline() -> None:
    started = time.monotonic()
    with generation_scope(GenerationContext(total_timeout_s=0.05)):
        with pytest.raises(LLMTimeoutError):
            wait_before_retry(30.0)
    assert time.monotonic() - started < 5.0


def _mapped(error: RateLimitError) -> LLMRateLimitError:
    mapped = LLMRateLimitError(error)
    mapped.__cause__ = error
    return mapped


def test_an_http_date_retry_after_sets_the_wait() -> None:
    retry_at = datetime.now(timezone.utc) + timedelta(seconds=20)
    error = _mapped(_rate_limit(format_datetime(retry_at, usegmt=True)))

    assert _rate_limit_backoff_s(error, attempt=0) == pytest.approx(20.0, abs=2.0)


def test_a_message_override_does_not_hide_an_exhausted_quota() -> None:
    error = _mapped(_rate_limit(message="insufficient_quota"))

    # The mappings come from the environment into the default argument.
    with patch.object(
        litellm_exception_to_error_msg,
        "__defaults__",
        (False, {"insufficient_quota": "Contact your administrator."}),
    ):
        assert _is_quota_error(error)


def test_a_retry_after_in_the_litellm_headers_sets_the_wait() -> None:
    # LiteLLM's Anthropic mapping raises without the provider response.
    error = RateLimitError("rate limited", "anthropic", "claude-test")
    error.litellm_response_headers = httpx.Headers({"retry-after": "9"})  # ty: ignore[unresolved-attribute]

    assert _rate_limit_backoff_s(_mapped(error), attempt=0) == 9.0


def test_an_exhausted_litellm_proxy_budget_is_a_quota_error() -> None:
    error = _mapped(
        _rate_limit(
            message="Budget has been exceeded! Current cost: 10.0, Max budget: 5.0"
        )
    )

    assert _is_quota_error(error)


def _vertex_chat_llm() -> LitellmLLM:
    return LitellmLLM(
        api_key="test-key",
        model_provider="vertex_ai",
        model_name="gemini-3-flash",
        max_input_tokens=1000,
    )


@pytest.mark.parametrize("metadata_only", [False, True])
def test_vertex_chat_retries_an_empty_gemini_stream(metadata_only: bool) -> None:
    llm = _vertex_chat_llm()
    role = LiteLLMStream(choices=[LiteLLMChoice(delta=LiteLLMDelta(role="assistant"))])
    stop = LiteLLMStream(
        choices=[LiteLLMChoice(finish_reason="MALFORMED_FUNCTION_CALL")]
    )
    answer = LiteLLMStream(
        choices=[LiteLLMChoice(delta=LiteLLMDelta(content="answer"))]
    )
    empty = [role, stop] if metadata_only else []
    completion = MagicMock(side_effect=[empty, [answer]])
    request = GenerationRequest(messages=[UserMessage(content="hello")])

    with (
        patch("onyx.llm.multi_llm.LLM_FIRST_CHUNK_MAX_RETRIES", 1),
        patch.object(llm, "_completion", completion),
    ):
        events = list(llm.stream(request))

    assert [event.text for event in events if isinstance(event, TextDeltaEvent)] == [
        "answer"
    ]
    assert completion.call_count == 2


@pytest.mark.parametrize(
    ("last_reason", "mapped_reason"),
    [
        ("SAFETY", "content_filter"),
        ("MAX_TOKENS", "length"),
        ("STOP", "stop"),
    ],
)
def test_vertex_chat_keeps_the_terminal_empty_gemini_reason(
    last_reason: str, mapped_reason: str
) -> None:
    llm = _vertex_chat_llm()
    stop = LiteLLMStream(choices=[LiteLLMChoice(finish_reason="STOP")])
    terminal = LiteLLMStream(choices=[LiteLLMChoice(finish_reason=last_reason)])
    retries = 1 if last_reason == "STOP" else 2
    completion = MagicMock(side_effect=[[stop], [terminal]])
    request = GenerationRequest(messages=[UserMessage(content="hello")])

    with (
        patch("onyx.llm.multi_llm.LLM_FIRST_CHUNK_MAX_RETRIES", retries),
        patch.object(llm, "_completion", completion),
    ):
        events = list(llm.stream(request))

    assert not any(isinstance(event, TextDeltaEvent) for event in events)
    assert isinstance(events[-1], GenerationDoneEvent)
    assert events[-1].stop_reason == mapped_reason
    assert completion.call_count == 2


def test_vertex_chat_does_not_retry_after_gemini_reasoning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    llm = _vertex_chat_llm()
    thinking = LiteLLMStream(
        choices=[LiteLLMChoice(delta=LiteLLMDelta(reasoning_content="plan"))]
    )
    stop = LiteLLMStream(choices=[LiteLLMChoice(finish_reason="STOP")])
    completion = MagicMock(return_value=[thinking, stop])
    request = GenerationRequest(messages=[UserMessage(content="hello")])

    with (
        patch("onyx.llm.multi_llm.LLM_FIRST_CHUNK_MAX_RETRIES", 2),
        patch.object(llm, "_completion", completion),
    ):
        events = list(llm.stream(request))

    assert [
        event.text for event in events if isinstance(event, ThinkingDeltaEvent)
    ] == ["plan"]
    assert isinstance(events[-1], GenerationDoneEvent)
    assert events[-1].stop_reason == "stop"
    assert completion.call_count == 1
    assert "stop_reason=stop" in caplog.text
