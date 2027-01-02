"""An MCP token request uses the client of the MCP SDK, so a refresh trusts the
same certificates (the operating system's, through httpx2) as the sign-in."""

import asyncio
from collections.abc import AsyncIterator, Callable
from typing import Any
from unittest.mock import MagicMock

import httpx
import httpx2
import pytest

from onyx.integrations import connections
from onyx.server.features.mcp.ssrf import ResponseTooLarge


def _mcp_client_factory(
    seen: list[httpx2.Request],
) -> Callable[..., httpx2.AsyncClient]:
    def answer(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(
            200, json={"access_token": "minted", "token_type": "Bearer"}
        )

    def factory(**kwargs: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            transport=httpx2.MockTransport(answer), timeout=kwargs.get("timeout")
        )

    return factory


@pytest.mark.parametrize("library", ["httpx", "httpx2"])
def test_an_mcp_token_request_goes_through_the_mcp_client(
    monkeypatch: pytest.MonkeyPatch, library: str
) -> None:
    seen: list[httpx2.Request] = []
    monkeypatch.setattr(
        connections, "mcp_ssrf_httpx_client_factory", _mcp_client_factory(seen)
    )
    form = {"grant_type": "client_credentials", "client_id": "onyx"}
    request = (
        httpx.Request("POST", "https://identity.example/token", data=form)
        if library == "httpx"
        else httpx2.Request("POST", "https://identity.example/token", data=form)
    )

    response = connections._send_token_request(request, mcp=True)

    assert response.status_code == 200
    [sent] = seen
    assert str(sent.url) == "https://identity.example/token"
    assert sent.content == b"grant_type=client_credentials&client_id=onyx"


@pytest.mark.parametrize("mcp", [True, False])
def test_a_token_response_over_the_limit_is_refused_while_it_streams(
    monkeypatch: pytest.MonkeyPatch, mcp: bool
) -> None:
    """A member can set the token URL, so Onyx stops reading a large answer
    at the limit."""
    chunk = b"x" * 64 * 1024
    sent_chunks = 0

    async def large() -> AsyncIterator[bytes]:
        nonlocal sent_chunks
        for _ in range(4 * connections.MAX_TOKEN_RESPONSE_BYTES // len(chunk)):
            sent_chunks += 1
            yield chunk

    def factory(*_: Any, **kwargs: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            transport=httpx2.MockTransport(
                lambda _: httpx2.Response(200, content=large())
            ),
            timeout=kwargs.get("timeout"),
        )

    monkeypatch.setattr(connections, "mcp_ssrf_httpx_client_factory", factory)
    monkeypatch.setattr(connections, "SSRFGuardAsyncClient", factory)
    monkeypatch.setattr(connections, "get_security_settings", MagicMock())
    monkeypatch.setattr(connections, "outbound_ssrf_params", MagicMock())
    request = httpx.Request("POST", "https://identity.example/token")

    with pytest.raises(ResponseTooLarge):
        connections._send_token_request(request, mcp=mcp)
    assert sent_chunks * len(chunk) <= connections.MAX_TOKEN_RESPONSE_BYTES + len(chunk)


def test_a_token_answer_that_never_ends_is_a_temporary_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The client limits each read only, so an answer of one byte now and then
    needs a limit for the whole request."""

    async def slow() -> AsyncIterator[bytes]:
        yield b'{"access_token": "late", '
        await asyncio.wait([asyncio.ensure_future(asyncio.Event().wait())], timeout=5)
        yield b'"token_type": "Bearer"}'

    def factory(**_: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            transport=httpx2.MockTransport(
                lambda _: httpx2.Response(200, content=slow())
            )
        )

    monkeypatch.setattr(connections, "mcp_ssrf_httpx_client_factory", factory)
    monkeypatch.setattr(connections, "_TOKEN_REQUEST_TIMEOUT_S", 0.05)
    request = httpx.Request("POST", "https://identity.example/token")

    with pytest.raises(connections._RefreshTemporaryError, match="too long"):
        connections._grant_from_token_response(request, mcp=True)
