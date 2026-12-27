"""A trace that continues another logs inside its root's Braintrust trace,
which another process may have logged. The SDK logs to memory here."""

from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock

import braintrust
import pytest
from braintrust.logger import _internal_with_memory_background_logger
from braintrust.test_helpers import init_test_logger

from onyx.tracing.braintrust_tracing_processor import BraintrustTracingProcessor


def _trace(trace_id: str, root_trace_id: str | None) -> MagicMock:
    trace = MagicMock()
    trace.trace_id = trace_id
    trace.root_trace_id = root_trace_id
    trace.name = "chat"
    trace.export.return_value = {}
    return trace


@pytest.fixture
def memory_logger(
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[tuple[braintrust.Logger, Any], None, None]:
    # init_test_logger replaces the SDK's project lookup for the process.
    monkeypatch.setattr(
        braintrust.logger,
        "_compute_logger_metadata",
        braintrust.logger._compute_logger_metadata,
    )
    with _internal_with_memory_background_logger() as memory:
        yield init_test_logger("trace-continuation"), memory


def test_a_continuing_trace_logs_under_its_ended_root(
    memory_logger: tuple[braintrust.Logger, Any],
) -> None:
    logger, memory = memory_logger
    # A processor for each part: the parts can run in different processes.
    for trace in (_trace("trace_root", None), _trace("trace_part", "trace_root")):
        processor = BraintrustTracingProcessor(logger)
        processor.on_trace_start(trace)
        processor.on_trace_end(trace)
    logger.flush()

    rows = {row["span_id"]: row for row in memory.pop()}
    assert rows["trace_root"]["root_span_id"] == "trace_root"
    assert not rows["trace_root"].get("span_parents")
    assert rows["trace_part"]["root_span_id"] == "trace_root"
    assert rows["trace_part"]["span_parents"] == ["trace_root"]
