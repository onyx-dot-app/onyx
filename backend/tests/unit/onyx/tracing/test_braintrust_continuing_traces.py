"""A trace that continues another logs inside the root's Braintrust trace,
which another process may have logged."""

from unittest.mock import MagicMock, patch

from onyx.tracing.braintrust_tracing_processor import BraintrustTracingProcessor


def _fake_trace(trace_id: str, root_trace_id: str | None) -> MagicMock:
    trace = MagicMock()
    trace.trace_id = trace_id
    trace.root_trace_id = root_trace_id
    trace.name = "chat"
    trace.export.return_value = {}
    return trace


def test_continuing_trace_logs_inside_its_root() -> None:
    logger = MagicMock()
    processor = BraintrustTracingProcessor(logger=logger)

    with patch.object(
        BraintrustTracingProcessor, "_root_span_parent", return_value="root-slug"
    ) as root_span_parent:
        processor.on_trace_start(_fake_trace("trace_root", None))
        processor.on_trace_start(_fake_trace("trace_part", "trace_root"))

    root, part = (call.kwargs for call in logger.start_span.call_args_list)
    assert root["span_id"] == root["root_span_id"] == "trace_root"
    assert part["span_id"] == "trace_part"
    assert part["parent"] == "root-slug"
    assert "root_span_id" not in part
    root_span_parent.assert_called_once_with(logger, "trace_root")
