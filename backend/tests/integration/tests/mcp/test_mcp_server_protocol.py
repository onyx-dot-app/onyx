"""Integration tests for the MCP server's protocol contract."""

from __future__ import annotations

import json
from typing import Any

import httpx
from mcp import ClientSession
from mcp.types import CallToolResult, TextContent

from tests.integration.common_utils.constants import MCP_SERVER_URL
from tests.integration.common_utils.managers.api_key import APIKeyManager
from tests.integration.common_utils.managers.cc_pair import CCPairManager
from tests.integration.common_utils.managers.document import DocumentManager
from tests.integration.common_utils.managers.llm_provider import LLMProviderManager
from tests.integration.common_utils.test_models import DATestUser
from tests.integration.tests.mcp.test_mcp_server_search import (
    auth_headers,
    run_with_mcp_session,
)

READ_ONLY_TOOLS = {
    "search_indexed_documents",
    "query_metadata",
    "search_web",
    "open_urls",
}


def _call(
    headers: dict[str, str], tool: str, arguments: dict[str, Any]
) -> CallToolResult:
    async def _action(session: ClientSession) -> CallToolResult:
        await session.initialize()
        return await session.call_tool(tool, arguments)

    return run_with_mcp_session(headers, _action)


def _text_payload(result: CallToolResult) -> dict[str, Any]:
    (block,) = result.content
    assert isinstance(block, TextContent)
    payload = json.loads(block.text)
    assert isinstance(payload, dict)
    return payload


def test_mcp_failures_set_is_error_and_empty_results_do_not(
    admin_user: DATestUser,
) -> None:
    LLMProviderManager.create(user_performing_action=admin_user)
    api_key = APIKeyManager.create(user_performing_action=admin_user)
    cc_pair = CCPairManager.create_from_scratch(user_performing_action=admin_user)
    DocumentManager.seed_doc_with_content(cc_pair, "MCP error test document", api_key)
    headers = auth_headers(admin_user, "mcp-errors")

    bad_date = _call(
        headers,
        "search_indexed_documents",
        {"query": "anything", "time_cutoff": "last tuesday"},
    )
    assert bad_date.is_error
    assert "time_cutoff" in _text_payload(bad_date)["error"]

    empty = _call(
        headers,
        "search_indexed_documents",
        {
            "query": "qzxv unmatched",
            "retrieval_only": True,
            "time_cutoff": "2999-01-01",
        },
    )
    assert not empty.is_error, empty
    assert _text_payload(empty)["results"] == []


def test_mcp_tools_are_annotated_read_only(admin_user: DATestUser) -> None:
    headers = auth_headers(admin_user, "mcp-annotations")

    async def _action(session: ClientSession) -> Any:
        await session.initialize()
        return await session.list_tools()

    tools = {tool.name: tool for tool in run_with_mcp_session(headers, _action).tools}
    assert READ_ONLY_TOOLS <= set(tools)
    for name in READ_ONLY_TOOLS:
        annotations = tools[name].annotations
        assert annotations is not None and annotations.read_only_hint, name
        assert tools[name].title, name
    assert tools["search_web"].annotations.open_world_hint  # type: ignore[union-attr]
    assert tools["open_urls"].annotations.open_world_hint  # type: ignore[union-attr]
    assert not tools["search_indexed_documents"].annotations.open_world_hint  # type: ignore[union-attr]


def _rpc(method: str, request_id: int, params: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}


def test_mcp_server_is_stateless_and_checks_origin(admin_user: DATestUser) -> None:
    headers = {
        **auth_headers(admin_user, "mcp-stateless"),
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "MCP-Protocol-Version": "2025-06-18",
    }
    url = f"{MCP_SERVER_URL.rstrip('/')}/"
    with httpx.Client(timeout=30) as client:
        initialized = client.post(
            url,
            headers=headers,
            json=_rpc(
                "initialize",
                1,
                {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "stateless-test", "version": "1"},
                },
            ),
        )
        assert initialized.status_code == 200, initialized.text
        assert "mcp-session-id" not in initialized.headers

        # No session id: any replica can serve the next request.
        listed = client.post(url, headers=headers, json=_rpc("tools/list", 2, {}))
        assert listed.status_code == 200, listed.text
        assert '"search_indexed_documents"' in listed.text

        evil = client.post(
            url,
            headers={**headers, "Origin": "https://evil.example"},
            json=_rpc("tools/list", 3, {}),
        )
        assert evil.status_code == 403
