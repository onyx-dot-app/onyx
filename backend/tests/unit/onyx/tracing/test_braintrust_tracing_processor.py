import sys
from unittest.mock import MagicMock, patch

import pytest

from onyx.tracing.framework.span_data import FunctionSpanData, GenerationSpanData

# The connector tests also define a top-level package named braintrust. Stub the
# optional SDK so full-suite collection cannot bind this import to that package.
with patch.dict(sys.modules, {"braintrust": MagicMock()}):
    from onyx.tracing.braintrust_tracing_processor import BraintrustTracingProcessor


def test_generation_cost_prices_cache_creation_at_write_rate() -> None:
    span = MagicMock()
    span.started_at = None
    span.ended_at = None
    span.span_data = GenerationSpanData(
        model="claude-sonnet-4-5",
        model_config={"model_provider": "anthropic"},
        usage={
            "input_tokens": 3000,
            "output_tokens": 0,
            "cache_creation_input_tokens": 2000,
        },
    )

    processor = BraintrustTracingProcessor()
    metrics = processor._generation_log_data(span)["metrics"]

    assert metrics["cost_cents"] == pytest.approx(1.05)


def test_function_spans_log_their_metadata() -> None:
    span = MagicMock()
    span.span_data = FunctionSpanData(
        name="echo",
        input="{}",
        output="ok",
        metadata={"code_mode.call_id": "code:0", "code_mode.index": 0},
    )
    data = BraintrustTracingProcessor()._function_log_data(span)
    assert data["metadata"] == {"code_mode.call_id": "code:0", "code_mode.index": 0}


def test_generation_starts_with_its_own_flow_and_root_attribution() -> None:
    processor = BraintrustTracingProcessor()
    root = MagicMock()
    processor._spans["root"] = root
    processor._trace_metadata["root"] = {"flow": "parent", "tenant_id": "tenant"}
    span = MagicMock()
    span.trace_id = "root"
    span.parent_id = None
    span.started_at = None
    span.span_data = GenerationSpanData(model_config={"flow": "chat_response"})
    processor.on_span_start(span)
    kwargs = root.start_span.call_args.kwargs
    assert kwargs["name"] == "chat_response"
    assert kwargs["metadata"] == {"flow": "chat_response", "tenant_id": "tenant"}
    assert processor._trace_metadata["root"]["flow"] == "parent"


def _function_span(span_id: str, parent_id: str | None) -> MagicMock:
    span = MagicMock()
    span.trace_id = "root"
    span.span_id = span_id
    span.parent_id = parent_id
    span.started_at = None
    span.ended_at = None
    span.error = None
    span.span_data = FunctionSpanData(name=span_id, input=None, output=None)
    return span


def test_a_span_starts_under_its_parent_after_the_parent_ended() -> None:
    """A background agent's spans start under the tool call that started the
    agent, which ends first."""
    processor = BraintrustTracingProcessor()
    root = MagicMock()
    processor._spans["root"] = root
    spawn = _function_span("spawn", None)
    processor.on_span_start(spawn)
    processor.on_span_end(spawn)

    processor.on_span_start(_function_span("child", "spawn"))

    spawn_span = root.start_span.return_value
    assert spawn_span.start_span.call_args.kwargs["id"] == "child"
    trace = MagicMock()
    trace.trace_id = "root"
    processor.on_trace_end(trace)
    assert processor._ended_spans == {}
