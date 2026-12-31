"""`read_resource` gives clients that use only tools what resources hold."""

from collections.abc import AsyncGenerator
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from fastmcp import Client
from fastmcp.exceptions import ToolError
from fastmcp.server.auth.auth import AccessToken
from mcp.types import TextContent

import onyx.mcp_server.resources.documents as documents_module
import onyx.mcp_server.resources.skills as skills_resource_module
import onyx.mcp_server.utils as utils_module
from onyx.mcp_server.api import mcp_server
from tests.unit.onyx.mcp_server.tool_result import error_payload


@pytest_asyncio.fixture(autouse=True)
async def api(monkeypatch: pytest.MonkeyPatch) -> AsyncGenerator[None, None]:
    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/plugins/chat-skills"):
            return httpx.Response(200, json=[])
        if request.url.params.get("document_id") == "a/b":
            return httpx.Response(
                200,
                json={
                    "document_id": "a/b",
                    "title": "Leave policy",
                    "link": None,
                    "source_type": "web",
                    "updated_at": None,
                    "metadata": {},
                    "content": "Sixteen weeks.",
                    "truncated": False,
                },
            )
        return httpx.Response(404, json={"error_code": "NOT_FOUND", "detail": "no"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    monkeypatch.setattr(utils_module, "_http_client", client)
    token = AccessToken(token="test-token", client_id="test", scopes=[])
    for module in (documents_module, skills_resource_module):
        monkeypatch.setattr(module, "require_access_token", lambda: token)
    yield
    await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("uri", "text"),
    [
        ("skill://onyx/use-onyx/SKILL.md", "name: use-onyx"),
        ("onyx://documents/a%2Fb", "Sixteen weeks."),
    ],
)
async def test_text_is_sent_once(uri: str, text: str) -> None:
    async with Client(mcp_server) as client:
        result = await client.call_tool("read_resource", {"uri": uri})

    assert result.structured_content is None
    (block,) = result.content
    assert isinstance(block, TextContent)
    assert text in block.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "uri", ["onyx://documents/other", f"skill://{uuid4()}/SKILL.md"]
)
async def test_an_unknown_uri_is_a_tool_error(uri: str) -> None:
    async with Client(mcp_server) as client:
        with pytest.raises(ToolError) as exc:
            await client.call_tool("read_resource", {"uri": uri})

    assert set(error_payload(exc.value)) == {"error"}
