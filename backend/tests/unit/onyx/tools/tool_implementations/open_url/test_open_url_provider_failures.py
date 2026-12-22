"""A web content provider's own failure reason reaches the open_url result."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import nullcontext
from typing import Any
from unittest.mock import MagicMock

import pytest
import requests

from onyx.agents.runtime import Agent
from onyx.llm.interfaces import GenerationContext
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import AssistantMessage, ToolCall, ToolResultMessage
from onyx.tools.models import ToolContext
from onyx.tools.tool_implementations.open_url.firecrawl import FirecrawlClient
from onyx.tools.tool_implementations.open_url.models import (
    WebContent,
    WebContentProvider,
)
from onyx.tools.tool_implementations.open_url.open_url_tool import (
    OPEN_URL_SHAPES,
    OpenURLTool,
)
from onyx.tools.tool_implementations.web_search.provider_errors import (
    WebProviderError,
)
from onyx.tracing.flows import LLMFlow
from tests.unit.onyx.agents.fakes import FakeModelClient

URL = "https://example.com/page"


def _tool(provider: WebContentProvider) -> OpenURLTool:
    return OpenURLTool(
        shape=OPEN_URL_SHAPES[ToolFamily.OPENAI],
        tool_id=2,
        document_index=MagicMock(),
        user=MagicMock(),
        content_provider=provider,
    )


def _open_url_result_text(
    monkeypatch: pytest.MonkeyPatch, provider: WebContentProvider
) -> str:
    module = "onyx.tools.tool_implementations.open_url.open_url_tool"
    monkeypatch.setattr(f"{module}.DISABLE_VECTOR_DB", True)
    monkeypatch.setattr(
        f"{module}.get_session_with_current_tenant", lambda: nullcontext(MagicMock())
    )
    tool = _tool(provider)
    call = ToolCall(id="open", name=tool.name, arguments={"urls": [URL]})
    run = Agent(
        FakeModelClient(lambda *_: AssistantMessage(content=[call])),
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        tools=[tool.bind(lambda: ToolContext())],
    ).start(max_steps=1)
    run.result(timeout=5)
    assert run.wait_for_idle(5)
    [result] = [
        message
        for message in run.snapshot().messages
        if isinstance(message, ToolResultMessage)
    ]
    assert result.is_error
    return result.text


def test_firecrawl_error_names_the_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    def _mock_post(_session: Any, *_args: Any, **_kwargs: Any) -> requests.Response:
        response = requests.Response()
        response.status_code = 410
        response._content = (
            b'{"success":false,"code":"ENDPOINT_REMOVED",'
            b'"error":"/v1/scrape is deprecated. Use /v2/scrape instead."}'
        )
        return response

    monkeypatch.setattr(requests.Session, "post", _mock_post)

    text = _open_url_result_text(monkeypatch, FirecrawlClient(api_key="fc-key"))

    assert (
        f"{URL} (Firecrawl returned HTTP 410: /v1/scrape is deprecated. "
        "Use /v2/scrape instead.)"
    ) in text


def test_transport_failure_names_no_url_host_or_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _mock_post(_session: Any, *_args: Any, **_kwargs: Any) -> requests.Response:
        raise requests.ConnectionError(
            "HTTPConnectionPool(host='firecrawl.internal', port=3002): Max retries "
            "exceeded with url: /v2/scrape?key=SECRET"
        )

    monkeypatch.setattr(requests.Session, "post", _mock_post)

    text = _open_url_result_text(monkeypatch, FirecrawlClient(api_key="fc-key"))

    assert f"{URL} (Firecrawl request failed: connection error)" in text
    assert "key=" not in text
    assert "firecrawl.internal" not in text


class _FailingProvider(WebContentProvider):
    def contents(self, urls: Sequence[str]) -> list[WebContent]:  # noqa: ARG002
        raise WebProviderError(
            "Exa", "returned HTTP 402: Insufficient balance", status_code=402
        )


def test_whole_call_failure_names_the_reason_for_each_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = _open_url_result_text(monkeypatch, _FailingProvider())

    assert f"{URL} (Exa returned HTTP 402: Insufficient balance)" in text
