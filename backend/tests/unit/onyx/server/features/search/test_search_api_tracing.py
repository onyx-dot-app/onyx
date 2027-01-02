"""POST /api/search opens its own trace.

The endpoint reaches ``SearchTool`` directly instead of going through the chat
LLM loop and the tool runner, so without a trace of its own every generation
span raised by the search pipeline becomes a ``NoOpSpan`` and nothing reaches
Braintrust or Langfuse.
"""

import asyncio
import json
from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from onyx.db.models import User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.exceptions import ClassifiedLLMError
from onyx.llm.models import ToolResult
from onyx.server.features.search.api import search
from onyx.server.features.search.models import SearchRequest
from onyx.tools.constants import SEARCH_TOOL_ID
from onyx.tools.tool_implementations.search.search_tool import SearchTool
from onyx.tracing.framework import set_trace_processors
from onyx.tracing.framework.create import generation_span
from onyx.tracing.framework.span_data import FunctionSpanData, GenerationSpanData
from tests.unit.onyx.tracing.capture import CaptureProcessor

_API = "onyx.server.features.search.api"
_QUERY = "what is the refund policy"
_LLM_FACING = json.dumps({"results": []})


@pytest.fixture
def processor() -> Generator[CaptureProcessor, None, None]:
    capture = CaptureProcessor()
    set_trace_processors([capture])
    try:
        yield capture
    finally:
        set_trace_processors([])


@pytest.fixture
def user() -> MagicMock:
    fake_user = MagicMock(spec=User)
    fake_user.id = uuid4()
    return fake_user


@pytest.fixture
def search_dependencies() -> Generator[MagicMock, None, None]:
    """Stub out everything the endpoint needs to reach ``SearchTool.search``."""
    tool = MagicMock()
    tool.id = 7
    tool.in_code_tool_id = SEARCH_TOOL_ID

    search_tool_cls = MagicMock()
    search_tool_cls.NAME = SearchTool.NAME

    with (
        patch(f"{_API}.get_session_with_current_tenant"),
        patch(f"{_API}.get_default_llm"),
        patch(f"{_API}.check_llm_cost_limit_for_provider"),
        patch(f"{_API}.check_model_spend_limits"),
        patch(f"{_API}.get_current_search_settings"),
        patch(f"{_API}.get_default_document_index"),
        patch(f"{_API}.load_settings"),
        patch(f"{_API}.get_tools", return_value=[tool]),
        patch(f"{_API}.SearchTool", search_tool_cls),
    ):
        yield search_tool_cls.return_value


def _run_search(user: MagicMock, persona_id: int | None = None) -> Any:
    return asyncio.run(
        search(
            request=SearchRequest(query=_QUERY, persona_id=persona_id),
            user=user,
        )
    )


def test_search_records_pipeline_spans_under_one_trace(
    processor: CaptureProcessor,
    user: MagicMock,
    search_dependencies: MagicMock,
) -> None:
    def run(*_args: Any, **_kwargs: Any) -> ToolResult:
        # Stands in for the query expansion / rerank / selection calls the real
        # pipeline makes; each opens a generation span.
        with generation_span(model="some-model"):
            pass
        return ToolResult(content=_LLM_FACING)

    search_dependencies.search.side_effect = run

    _run_search(user)

    assert len(processor.started_traces) == 1
    trace = processor.started_traces[0]
    assert trace.name == "search_api"
    assert trace.export() is not None
    metadata = (trace.export() or {})["metadata"]
    assert metadata["user_id"] == str(user.id)
    assert metadata["persona_id"] is None
    assert metadata["tenant_id"]

    generation, tool_span = processor.ended_spans
    assert isinstance(generation.span_data, GenerationSpanData)
    assert isinstance(tool_span.span_data, FunctionSpanData)

    # The generation span nests under the tool span, which nests under the trace.
    assert generation.trace_id == trace.trace_id
    assert generation.parent_id == tool_span.span_id
    assert tool_span.trace_id == trace.trace_id
    assert tool_span.parent_id is None

    assert tool_span.span_data.name == SearchTool.NAME
    assert tool_span.span_data.input == _QUERY
    assert tool_span.span_data.output == _LLM_FACING


def test_search_records_persona_id_on_the_trace(
    processor: CaptureProcessor,
    user: MagicMock,
    search_dependencies: MagicMock,
) -> None:
    search_dependencies.search.return_value = ToolResult(content=_LLM_FACING)

    with patch(f"{_API}.get_persona_by_id"), patch(f"{_API}.get_llm_for_persona"):
        _run_search(user, persona_id=42)

    metadata = (processor.started_traces[0].export() or {})["metadata"]
    assert metadata["persona_id"] == 42


def test_search_failure_is_recorded_on_the_tool_span(
    processor: CaptureProcessor,
    user: MagicMock,
    search_dependencies: MagicMock,
) -> None:
    search_dependencies.search.side_effect = RuntimeError("index unreachable")

    with pytest.raises(RuntimeError):
        _run_search(user)

    (tool_span,) = processor.ended_spans
    error = tool_span.error
    assert error is not None
    assert error["message"] == "RuntimeError: search failed"
    assert "index unreachable" not in error["message"]
    assert error["data"] is None


@pytest.mark.parametrize(
    ("managed", "expected_code"),
    [
        (False, OnyxErrorCode.CREDENTIAL_INVALID),
        (True, OnyxErrorCode.LLM_PROVIDER_ERROR),
    ],
)
def test_search_provider_auth_error(
    processor: CaptureProcessor,
    user: MagicMock,
    search_dependencies: MagicMock,
    managed: bool,
    expected_code: OnyxErrorCode,
) -> None:
    search_dependencies.llm.config.api_key = "managed" if managed else "customer"
    search_dependencies.search.side_effect = ClassifiedLLMError(
        client_error_msg="sensitive provider response",
        error_code="AUTH_ERROR",
        is_retryable=False,
    )

    with (
        patch("onyx.server.usage_limits._ONYX_MANAGED_API_KEYS", {"managed"}),
        patch("onyx.utils.fleet_query_telemetry.emit_telemetry") as emit,
        pytest.raises(OnyxError) as exc,
    ):
        _run_search(user)

    assert exc.value.error_code == expected_code
    emit.assert_called_once()
    event, data = emit.call_args.args
    assert event == "query"
    assert data["outcome"] == "failure"
    assert data["error_source"] == "llm"
    if not managed:
        assert data["error_code"] == "auth"
    assert "sensitive provider response" not in exc.value.detail
    assert ("API key" in exc.value.detail) == (not managed)
    (tool_span,) = processor.ended_spans
    assert tool_span.error is not None
    assert tool_span.error["message"] == "ClassifiedLLMError: search failed"
