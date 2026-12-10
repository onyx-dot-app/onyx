"""An MCP token request uses the client of the MCP SDK, so a refresh trusts the
same certificates (the operating system's, through httpx2) as the sign-in."""

from collections.abc import Callable
from typing import Any

import httpx
import httpx2
import pytest

from onyx.integrations import connections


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
