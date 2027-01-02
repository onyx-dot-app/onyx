"""Mapping and error cases of `search` and `fetch`, and the time_cutoff check."""

import json
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
import pytest_asyncio
from fastmcp.exceptions import ToolError
from fastmcp.server.auth.auth import AccessToken

import onyx.mcp_server.tools.search as search_module
import onyx.mcp_server.utils as utils_module
from tests.unit.onyx.mcp_server.tool_result import error_payload

_TOKEN = AccessToken(token="test-token", client_id="test", scopes=[])


@dataclass
class _Stub:
    """What the API server returns, plus the paths the tools called."""

    paths: list[str] = field(default_factory=list)
    bodies: list[dict[str, Any]] = field(default_factory=list)
    search_results: list[dict[str, Any]] = field(default_factory=list)
    content_status: int = 200
    content_body: dict[str, Any] = field(default_factory=dict)


@pytest_asyncio.fixture
async def stub(monkeypatch: pytest.MonkeyPatch) -> AsyncGenerator[_Stub, None]:
    state = _Stub()

    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        state.paths.append(path)
        if request.content:
            state.bodies.append(json.loads(request.content))
        if path.endswith("/manage/indexed-sources"):
            return httpx.Response(200, json={"sources": ["github"]})
        if path.endswith(("/search", "/search/raw")):
            return httpx.Response(200, json={"results": state.search_results})
        if path.endswith("/document/content"):
            return httpx.Response(state.content_status, json=state.content_body)
        return httpx.Response(404, json={"detail": f"unexpected path {path}"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    monkeypatch.setattr(utils_module, "_http_client", client)
    monkeypatch.setattr(search_module, "require_access_token", lambda: _TOKEN)
    yield state
    await client.aclose()


def _result() -> dict[str, Any]:
    return {
        "citation_id": 1,
        "title": "Title",
        "content": "text",
        "link": None,
        "source_type": "jira",
        "updated_at": None,
    }


@pytest.mark.asyncio
# "2026" is a Unix timestamp to pydantic, so it would mean 1970.
@pytest.mark.parametrize("time_cutoff", ["last tuesday", "2026", "1700000000"])
async def test_malformed_time_cutoff_fails_before_any_api_call(
    stub: _Stub, time_cutoff: str
) -> None:
    with pytest.raises(ToolError) as exc:
        await search_module.search_indexed_documents(
            query="anything", time_cutoff=time_cutoff
        )

    payload = error_payload(exc.value)
    assert "time_cutoff" in payload["error"]
    assert payload["results"] == []
    assert stub.paths == []


@pytest.mark.asyncio
@pytest.mark.parametrize("time_cutoff", ["", "  "])
async def test_blank_time_cutoff_means_no_filter(stub: _Stub, time_cutoff: str) -> None:
    stub.search_results = [_result()]

    await search_module.search_indexed_documents(
        query="anything", time_cutoff=time_cutoff
    )

    assert any(path.endswith("/search") for path in stub.paths)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "time_cutoff", ["2025-11-24", "2025-11-24T00:00:00Z", "2025-11-24T08:30:00+02:00"]
)
async def test_iso_time_cutoff_is_accepted(stub: _Stub, time_cutoff: str) -> None:
    stub.search_results = [_result()]

    await search_module.search_indexed_documents(
        query="anything", time_cutoff=time_cutoff
    )

    assert stub.bodies[-1]["time_cutoff"] is not None
