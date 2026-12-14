"""A member can start a sign-in to an MCP server of their own, so every answer
of the sign-in discovery shares one byte limit."""

import asyncio
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import MagicMock

import httpx2
import pytest

from onyx.db.enums import MCPTransport
from onyx.server.features.mcp import oauth_flow, ssrf
from onyx.server.features.mcp.ssrf import ResponseTooLarge

_LIMIT = 256 * 1024
_CHUNK = b"x" * 16 * 1024


def test_the_sign_in_discovery_stops_reading_large_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent = 0

    async def large() -> AsyncIterator[bytes]:
        nonlocal sent
        for _ in range(8 * _LIMIT // len(_CHUNK)):
            sent += len(_CHUNK)
            yield _CHUNK

    def factory(
        headers: dict[str, str] | None = None,
        timeout: httpx2.Timeout | None = None,
        **_: Any,
    ) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            transport=httpx2.MockTransport(
                lambda _request: httpx2.Response(200, content=large())
            ),
            headers=headers,
            timeout=timeout,
        )

    # The probe of the MCP server reads a metadata answer through the client
    # factory it gets, as the SDK's OAuth flow does.
    async def probe(
        server_url: str,
        *,
        httpx_client_factory: Any = None,
        **_: Any,
    ) -> None:
        make_client = httpx_client_factory or ssrf.mcp_ssrf_httpx_client_factory
        async with make_client() as client:
            response = await client.get(server_url)
            await response.aread()

    monkeypatch.setattr(oauth_flow, "MAX_SIGN_IN_DISCOVERY_BYTES", _LIMIT)
    monkeypatch.setattr(ssrf, "mcp_ssrf_httpx_client_factory", factory)
    monkeypatch.setattr(oauth_flow, "mcp_ssrf_httpx_client_factory", factory)
    monkeypatch.setattr(oauth_flow, "connect_mcp_client", probe)
    provider = MagicMock()
    provider.context.is_token_valid.return_value = False

    with pytest.raises(ResponseTooLarge):
        asyncio.run(
            oauth_flow.run_oauth_discovery(
                oauth_provider=provider,
                server_url="https://mcp.example.com/mcp",
                connection_headers={},
                transport=MCPTransport.STREAMABLE_HTTP,
            )
        )
    # The probe and the well-known fallback share the limit.
    assert sent <= _LIMIT + 2 * len(_CHUNK)
