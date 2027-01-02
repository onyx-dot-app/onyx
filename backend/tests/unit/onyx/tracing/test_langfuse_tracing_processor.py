"""Unit tests for LangfuseTracingProcessor metadata handling."""

from collections.abc import Mapping
from contextlib import nullcontext
from types import MappingProxyType
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from onyx.tracing.framework.span_data import FunctionSpanData, GenerationSpanData
from onyx.tracing.langfuse_tracing_processor import LangfuseTracingProcessor
from onyx.tracing.masking import MASKING_LENGTH


def _make_trace(metadata: Mapping[str, Any]) -> MagicMock:
    trace = MagicMock()
    trace.trace_id = "trace-123"
    trace.root_trace_id = None
    trace.name = "run_llm_loop"
    trace.export.return_value = {"metadata": metadata}
    return trace


def _make_client_with_observation() -> tuple[MagicMock, MagicMock]:
    observation = MagicMock()
    observation.trace_id = "lf-trace-1"
    observation.id = "lf-span-1"
    client = MagicMock()
    client.start_observation.return_value = observation
    return client, observation


def _make_span(trace_id: str, span_id: str) -> MagicMock:
    span = MagicMock()
    span.trace_id = trace_id
    span.span_id = span_id
    span.parent_id = None
    span.span_data = GenerationSpanData(model="gpt-6.2-sol")
    return span


def test_on_trace_start_promotes_user_id_and_session_id() -> None:
    """user_id and chat_session_id must ride on the observation as first-class
    correlating attributes so Langfuse populates the Users and Sessions views.
    """
    client, _ = _make_client_with_observation()
    processor = LangfuseTracingProcessor(client=client)

    metadata = {
        "tenant_id": "tenant-abc",
        "chat_session_id": "session-xyz",
        "user_id": "user-42",
    }
    with patch(
        "onyx.tracing.langfuse_tracing_processor.propagate_attributes"
    ) as propagate:
        propagate.return_value = nullcontext()
        processor.on_trace_start(_make_trace(metadata))

    propagate.assert_called_once()
    kwargs = propagate.call_args.kwargs
    assert kwargs["user_id"] == "user-42"
    assert kwargs["session_id"] == "session-xyz"
    assert kwargs["trace_name"] == "run_llm_loop"
    assert kwargs["metadata"] == metadata


def test_on_trace_start_omits_missing_user_id() -> None:
    """Anonymous / unattributed traces still start, just without a user."""
    client, _ = _make_client_with_observation()
    processor = LangfuseTracingProcessor(client=client)

    metadata = {"tenant_id": "tenant-abc", "chat_session_id": "session-xyz"}
    with patch(
        "onyx.tracing.langfuse_tracing_processor.propagate_attributes"
    ) as propagate:
        propagate.return_value = nullcontext()
        processor.on_trace_start(_make_trace(metadata))

    kwargs = propagate.call_args.kwargs
    assert "user_id" not in kwargs
    assert kwargs["session_id"] == "session-xyz"


def test_on_trace_start_coerces_non_string_user_id() -> None:
    """User ids that arrive as ints (e.g. from User.id) are coerced to strings."""
    client, _ = _make_client_with_observation()
    processor = LangfuseTracingProcessor(client=client)

    metadata = {"chat_session_id": "session-xyz", "user_id": 7}
    with patch(
        "onyx.tracing.langfuse_tracing_processor.propagate_attributes"
    ) as propagate:
        propagate.return_value = nullcontext()
        processor.on_trace_start(_make_trace(metadata))

    assert propagate.call_args.kwargs["user_id"] == "7"


def test_child_spans_repeat_the_trace_attributes() -> None:
    """Correlating attributes only reach observations created inside the
    propagation block, so every child observation must re-apply them.
    """
    client, _ = _make_client_with_observation()
    processor = LangfuseTracingProcessor(client=client)

    metadata = {"chat_session_id": "session-xyz", "user_id": "user-42"}
    with patch(
        "onyx.tracing.langfuse_tracing_processor.propagate_attributes"
    ) as propagate:
        propagate.return_value = nullcontext()
        processor.on_trace_start(_make_trace(metadata))
        processor.on_span_start(_make_span("trace-123", "span-1"))

    assert propagate.call_count == 2
    assert propagate.call_args.kwargs["session_id"] == "session-xyz"
    assert propagate.call_args.kwargs["user_id"] == "user-42"


def test_calculate_cost_prices_cache_creation_at_write_rate() -> None:
    processor = LangfuseTracingProcessor(client=MagicMock())
    data = GenerationSpanData(
        model="claude-sonnet-4-6",
        model_config={"model_provider": "anthropic"},
        usage={
            "input_tokens": 3000,
            "output_tokens": 0,
            "cache_creation_input_tokens": 2000,
        },
    )

    assert processor._calculate_cost(data) == pytest.approx(0.0105)


@pytest.mark.parametrize("config_kind", ["dict", "proxy", "none"])
def test_on_span_end_exports_cache_metadata_from_optional_mapping(
    config_kind: str,
) -> None:
    client, observation = _make_client_with_observation()
    processor = LangfuseTracingProcessor(client=client)
    metadata: dict[str, str] = {
        "cacheable_prefix_msgs": "2",
        "cacheable_prefix_tokens": "100",
        "history_msgs": "3",
    }
    config: Mapping[str, Any] | None = (
        MappingProxyType(metadata) if config_kind == "proxy" else metadata
    )
    if config_kind == "none":
        config = None
    span = _make_span("trace-123", "span-1")
    span.span_data = GenerationSpanData(model="test-model", model_config=config)
    span.error = None
    processor._spans[span.span_id] = observation

    processor.on_span_end(span)

    observation.update.assert_called_once()
    update: dict[str, Any] = observation.update.call_args.kwargs
    if config is None:
        assert "metadata" not in update
    else:
        assert update["metadata"] == metadata
    observation.end.assert_called_once()


def test_on_span_end_masks_generation_reasoning_and_tools() -> None:
    client, observation = _make_client_with_observation()
    processor = LangfuseTracingProcessor(client=client)
    span = _make_span("trace-123", "span-1")
    span.span_data = GenerationSpanData(
        model="test-model",
        reasoning="Authorization: Bearer SECRET " + "x" * (2 * MASKING_LENGTH),
        tools=[{"name": "echo", "description": "y" * (2 * MASKING_LENGTH)}],
    )
    span.error = None
    processor._spans[span.span_id] = observation

    processor.on_span_end(span)

    metadata: dict[str, Any] = observation.update.call_args.kwargs["metadata"]
    assert "SECRET" not in metadata["reasoning"]
    assert "[TRUNCATED" in metadata["reasoning"]
    assert "[TRUNCATED" in metadata["tools"][0]["description"]


def test_on_span_end_exports_function_span_metadata() -> None:
    client, observation = _make_client_with_observation()
    processor = LangfuseTracingProcessor(client=client)
    span = _make_span("trace-123", "span-1")
    span.span_data = FunctionSpanData(
        name="echo", input="{}", output="ok", metadata={"code_mode.index": 1}
    )
    span.error = None
    processor._spans[span.span_id] = observation

    processor.on_span_end(span)

    update: dict[str, Any] = observation.update.call_args.kwargs
    assert update["metadata"] == {"code_mode.index": 1}


def test_on_span_end_bounds_a_large_function_output() -> None:
    client, observation = _make_client_with_observation()
    processor = LangfuseTracingProcessor(client=client)
    span = _make_span("trace-123", "span-1")
    output = "HEAD" + "x" * (2 * MASKING_LENGTH) + "TAIL"
    span.span_data = FunctionSpanData(name="echo", input="{}", output=output)
    span.error = None
    processor._spans[span.span_id] = observation

    processor.on_span_end(span)

    exported = observation.update.call_args.kwargs["output"]
    assert isinstance(exported, str)
    assert len(exported) < MASKING_LENGTH + 100
    assert exported.startswith("HEAD")
    assert "TAIL[TRUNCATED" in exported


def test_on_span_end_masks_a_bearer_token_across_the_cut() -> None:
    client, observation = _make_client_with_observation()
    processor = LangfuseTracingProcessor(client=client)
    span = _make_span("trace-123", "span-1")
    token = "Z" * 40
    # The kept tail starts in the middle of the token.
    tail = "y" * (MASKING_LENGTH // 5 - len(token) // 2)
    output = "x" * (2 * MASKING_LENGTH) + "Authorization: Bearer " + token + tail
    span.span_data = FunctionSpanData(name="echo", input="{}", output=output)
    span.error = None
    processor._spans[span.span_id] = observation

    processor.on_span_end(span)

    exported = observation.update.call_args.kwargs["output"]
    assert isinstance(exported, str)
    assert "[TRUNCATED" in exported
    assert "Z" not in exported


def test_on_span_end_masks_a_bearer_token_in_the_error() -> None:
    client, observation = _make_client_with_observation()
    processor = LangfuseTracingProcessor(client=client)
    span = _make_span("trace-123", "span-1")
    span.span_data = FunctionSpanData(name="echo", input="{}", output="failed")
    span.error = {"message": "Authorization: Bearer SECRET", "data": None}
    processor._spans[span.span_id] = observation

    processor.on_span_end(span)

    update: dict[str, Any] = observation.update.call_args.kwargs
    assert update["level"] == "ERROR"
    assert "SECRET" not in update["status_message"]


def test_a_span_starts_under_its_parent_after_the_parent_ended() -> None:
    """A background agent's spans start under the tool call that started the
    agent, which ends first."""
    root, spawn_observation = MagicMock(), MagicMock()
    root.trace_id = spawn_observation.trace_id = "lf-trace-1"
    root.id, spawn_observation.id = "lf-root", "lf-spawn"
    client = MagicMock()
    client.start_observation.side_effect = [root, spawn_observation, MagicMock()]
    processor = LangfuseTracingProcessor(client=client)
    trace = _make_trace({})
    spawn = _make_span("trace-123", "spawn")
    child = _make_span("trace-123", "child")
    child.parent_id = "spawn"

    with patch(
        "onyx.tracing.langfuse_tracing_processor.propagate_attributes"
    ) as propagate:
        propagate.return_value = nullcontext()
        processor.on_trace_start(trace)
        processor.on_span_start(spawn)
        processor.on_span_end(spawn)
        processor.on_span_start(child)

    assert client.start_observation.call_args.kwargs["trace_context"] == {
        "trace_id": "lf-trace-1",
        "parent_span_id": "lf-spawn",
    }
    processor.on_trace_end(trace)
    assert processor._langfuse_span_ids == {}


def test_a_continuing_trace_joins_the_langfuse_trace_of_its_root() -> None:
    client, _ = _make_client_with_observation()
    processor = LangfuseTracingProcessor(client=client)
    root = _make_trace({})
    part = _make_trace({})
    part.trace_id = "trace-456"
    part.root_trace_id = root.trace_id
    other = _make_trace({})
    other.trace_id = "trace-789"

    with patch(
        "onyx.tracing.langfuse_tracing_processor.propagate_attributes"
    ) as propagate:
        propagate.return_value = nullcontext()
        for trace in (root, part, other):
            processor.on_trace_start(trace)

    root_id, part_id, other_id = (
        call.kwargs["trace_context"]["trace_id"]
        for call in client.start_observation.call_args_list
    )
    assert part_id == root_id
    assert other_id != root_id
