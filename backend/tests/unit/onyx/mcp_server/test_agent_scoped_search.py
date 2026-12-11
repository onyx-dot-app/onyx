"""Argument handling in the MCP document-search tool.

`agent`, `source_types` and `document_set_names` all resolve on the search call
itself, so the happy path needs no discovery round trip. A value that does not
resolve must fail rather than be dropped, and the error teaches the caller
without dumping the whole inventory. `retrieval_only` sends the search to
`/search/raw`, and the server setting can force it on.
"""

import json
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
import pytest_asyncio
from fastmcp import Client
from fastmcp.exceptions import ToolError
from fastmcp.server.auth.auth import AccessToken
from mcp.types import TextContent

import onyx.mcp_server.tools.search as search_module
import onyx.mcp_server.utils as utils_module
from tests.unit.onyx.mcp_server.tool_result import error_payload, tool_payload

_TOKEN = AccessToken(token="test-token", client_id="test", scopes=[])


async def _search(**kwargs: Any) -> dict[str, Any]:
    return tool_payload(await search_module.search_indexed_documents(**kwargs))


async def _search_error(**kwargs: Any) -> dict[str, Any]:
    with pytest.raises(ToolError) as exc:
        await search_module.search_indexed_documents(**kwargs)
    return error_payload(exc.value)


@dataclass
class _Stub:
    """Bodies the tool sent to /search or /search/raw, plus what the API
    server returns."""

    search_requests: list[dict[str, Any]]
    agents: list[dict[str, Any]]
    sources: list[str]
    document_sets: list[dict[str, Any]]
    inventory_status: int | None = None
    search_routes: list[str] = field(default_factory=list)
    search_results: list[dict[str, Any]] = field(default_factory=list)


async def _unreachable_indexed_sources(_access_token: AccessToken) -> list[str]:
    raise AssertionError("indexed-sources must not be consulted for an agent search")


@pytest_asyncio.fixture
async def stub(monkeypatch: pytest.MonkeyPatch) -> AsyncGenerator[_Stub, None]:
    """Stand in for the API server the MCP tools call."""
    state = _Stub(
        search_requests=[],
        agents=[
            {"id": 7, "name": "Support", "description": "Customer support"},
            {"id": 9, "name": "Engineering Wiki", "description": "Eng docs"},
        ],
        sources=["github"],
        document_sets=[
            {"name": "Engineering Wiki", "description": "eng"},
            {"name": "Sales Playbook", "description": "sales"},
        ],
    )

    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        is_inventory = path.endswith(
            ("/manage/indexed-sources", "/manage/document-set")
        )
        if is_inventory and state.inventory_status is not None:
            return httpx.Response(state.inventory_status, json={"detail": "boom"})
        if path.endswith("/manage/indexed-sources"):
            return httpx.Response(200, json={"sources": state.sources})
        if path.endswith("/manage/document-set"):
            return httpx.Response(200, json=state.document_sets)
        if path.endswith("/persona"):
            return httpx.Response(200, json=state.agents)
        if path.endswith(("/search", "/search/raw")):
            state.search_routes.append(
                "/search/raw" if path.endswith("/raw") else "/search"
            )
            state.search_requests.append(json.loads(request.content))
            return httpx.Response(200, json={"results": state.search_results})
        return httpx.Response(404, json={"detail": f"unexpected path {path}"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    monkeypatch.setattr(utils_module, "_http_client", client)
    monkeypatch.setattr(search_module, "require_access_token", lambda: _TOKEN)
    yield state
    await client.aclose()


@pytest.mark.asyncio
async def test_agent_name_resolves_to_persona_id(stub: _Stub) -> None:
    payload = await _search(query="anything", agent="Support")

    assert "error" not in payload
    assert len(stub.search_requests) == 1
    assert stub.search_requests[0]["persona_id"] == 7


@pytest.mark.asyncio
async def test_agent_match_is_case_insensitive(stub: _Stub) -> None:
    await _search(query="anything", agent="sUpPoRt")

    assert stub.search_requests[0]["persona_id"] == 7


@pytest.mark.asyncio
async def test_search_without_agent_stays_unscoped(stub: _Stub) -> None:
    await _search(query="anything")

    assert stub.search_requests[0].get("persona_id") is None


@pytest.mark.asyncio
async def test_unknown_agent_errors_without_searching(stub: _Stub) -> None:
    payload = await _search_error(query="anything", agent="no-such-agent")

    assert payload["results"] == []
    assert "no-such-agent" in payload["error"]
    # The wrong scope returned as if it were right is worse than an error, so
    # the tool must not fall back to an unscoped search.
    assert stub.search_requests == []


@pytest.mark.asyncio
async def test_unknown_agent_error_stays_small_for_large_tenants(
    stub: _Stub,
) -> None:
    """Listing every agent duplicates the resource and costs tokens per call."""
    stub.agents = [
        {"id": i, "name": f"Team {i} Knowledge", "description": "d"} for i in range(40)
    ]

    payload = await _search_error(query="anything", agent="totally-unrelated")

    assert "renamed or removed" in payload["error"]
    assert "agents" in payload["error"]
    # The point of the cap: no agent name is enumerated at this size.
    assert not any(entry["name"] in payload["error"] for entry in stub.agents)


@pytest.mark.asyncio
async def test_agent_with_document_sets_is_rejected(stub: _Stub) -> None:
    """Explicit sets replace an agent's scope downstream, so both is refused."""
    payload = await _search_error(
        query="anything", agent="Support", document_set_names=["Engineering Wiki"]
    )

    assert payload["results"] == []
    assert "not both" in payload["error"]
    assert stub.search_requests == []


@pytest.mark.asyncio
async def test_agent_search_runs_without_connector_sources(
    stub: _Stub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An agent can carry attached documents, so the no-sources guard, which
    only counts connector sources, must not block an agent-scoped search."""
    monkeypatch.setattr(
        search_module,
        "get_indexed_sources",
        _unreachable_indexed_sources,
    )

    payload = await _search(query="anything", agent="Support")

    assert "error" not in payload
    assert stub.search_requests[0]["persona_id"] == 7


@pytest.mark.asyncio
async def test_unknown_agent_error_survives_empty_source_list(stub: _Stub) -> None:
    """The agent error is more actionable than the generic no-sources message."""
    stub.sources = []

    payload = await _search_error(query="anything", agent="no-such-agent")

    assert "no-such-agent" in payload["error"]
    assert "Support" in payload["error"]


@pytest.mark.asyncio
async def test_valid_filters_pass_through(stub: _Stub) -> None:
    await _search(
        query="anything",
        source_types=["github"],
        document_set_names=["Engineering Wiki"],
    )

    sent = stub.search_requests[0]
    assert sent["sources"] == ["github"]
    assert sent["document_sets"] == ["Engineering Wiki"]


@pytest.mark.asyncio
async def test_unindexed_source_type_errors_instead_of_being_dropped(
    stub: _Stub,
) -> None:
    """Silently skipping the filter returns a wider result set as if scoped."""
    payload = await _search_error(query="anything", source_types=["confluence"])

    assert payload["results"] == []
    assert "confluence" in payload["error"]
    assert "github" in payload["error"]
    assert stub.search_requests == []


@pytest.mark.asyncio
async def test_unknown_document_set_errors_and_names_the_valid_ones(
    stub: _Stub,
) -> None:
    payload = await _search_error(
        query="anything", document_set_names=["Enginering Wiki"]
    )

    assert payload["results"] == []
    assert "Enginering Wiki" in payload["error"]
    assert "Engineering Wiki" in payload["error"]
    assert stub.search_requests == []


@pytest.mark.asyncio
async def test_inventory_failure_errors(stub: _Stub) -> None:
    """The listings are reachable by anything that can search, so a failure
    here is real trouble — fail loudly rather than search unvalidated."""
    stub.inventory_status = 500

    payload = await _search_error(query="anything", source_types=["github"])

    assert payload["results"] == []
    # Not a _FilterError: the caller supplied nothing wrong, so it surfaces
    # through the tool's generic handler rather than as filter feedback.
    assert "Document search failed" in payload["error"]
    assert "500" in payload["error"]
    assert stub.search_requests == []


@pytest.mark.asyncio
async def test_ambiguous_agent_name_errors(stub: _Stub) -> None:
    stub.agents.append({"id": 11, "name": "support", "description": "same name"})

    payload = await _search_error(query="anything", agent="SUPPORT")

    assert payload["results"] == []
    assert "ambiguous" in payload["error"]
    assert stub.search_requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("requested", "forced", "sent"),
    [(False, False, False), (True, False, True), (False, True, True)],
)
async def test_retrieval_only_calls_retrieve_when_requested_or_forced(
    stub: _Stub,
    monkeypatch: pytest.MonkeyPatch,
    requested: bool,
    forced: bool,
    sent: bool,
) -> None:
    monkeypatch.setattr(search_module, "MCP_SERVER_SEARCH_RETRIEVAL_ONLY", forced)

    payload = await _search(query="anything", retrieval_only=requested)

    assert "error" not in payload
    assert stub.search_routes == ["/search/raw" if sent else "/search"]


def _result(metadata: dict[str, str | list[str]] | None) -> dict[str, Any]:
    return {
        "citation_id": 1,
        "title": "PROJ-1",
        "content": "Fix search",
        "link": None,
        "source_type": "jira",
        "updated_at": None,
        "metadata": metadata,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("retrieval_only", [False, True])
async def test_tags_pass_through(stub: _Stub, retrieval_only: bool) -> None:
    payload = await _search(
        query="anything",
        tags=[search_module.Tag(tag_key="assignee", tag_value="Jane Doe")],
        retrieval_only=retrieval_only,
    )

    assert "error" not in payload
    assert stub.search_requests[0]["tags"] == [
        {"tag_key": "assignee", "tag_value": "Jane Doe"}
    ]


@pytest.mark.asyncio
async def test_metadata_is_returned_and_omitted_when_empty(stub: _Stub) -> None:
    metadata: dict[str, str | list[str]] = {"reporter": "Ada", "labels": ["mcp"]}
    stub.search_results = [_result(metadata), _result(None), _result({})]

    payload = await _search(query="anything")

    with_metadata, without, empty = payload["results"]
    assert with_metadata["metadata"] == metadata
    assert "metadata" not in without
    assert "metadata" not in empty


@pytest.mark.asyncio
async def test_results_are_sent_once_without_structured_content(stub: _Stub) -> None:
    """A structured copy next to the JSON text doubles the tokens a client reads."""
    stub.search_results = [_result({"reporter": "Ada"})]

    async with Client(search_module.mcp_server) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
        result = await client.call_tool("search_indexed_documents", {"query": "x"})

    assert tools["search_indexed_documents"].output_schema is None
    assert result.structured_content is None
    (block,) = result.content
    assert isinstance(block, TextContent)
    assert json.loads(block.text)["results"][0]["title"] == "PROJ-1"
