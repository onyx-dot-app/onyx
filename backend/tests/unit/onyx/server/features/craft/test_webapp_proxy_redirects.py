"""The webapp proxy must return upstream redirects to the browser, not follow
them from the api-server."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from starlette.requests import Request

from onyx.server.features.build import webapp_proxy

_SANDBOX_URL = "http://sandbox-x:3000"
_REDIRECT_TARGET = "http://internal-service.local:9090/private"


def test_proxy_returns_redirect_without_following_it() -> None:
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if request.url.host == "sandbox-x":
            return httpx.Response(302, headers={"location": _REDIRECT_TARGET})
        return httpx.Response(200, text="followed")

    real_async_client = httpx.AsyncClient

    def client_with_mock_transport(**kwargs: Any) -> httpx.AsyncClient:
        return real_async_client(transport=httpx.MockTransport(handler), **kwargs)

    request = Request(
        {
            "type": "http",
            "method": "GET",
            "scheme": "http",
            "path": "/",
            "query_string": b"",
            "headers": [],
        }
    )

    async def run() -> tuple[int, str | None]:
        try:
            response = await webapp_proxy._proxy_request("", request, uuid4())
            return response.status_code, response.headers.get("location")
        finally:
            if webapp_proxy._ASYNC_PROXY_CLIENT is not None:
                await webapp_proxy._ASYNC_PROXY_CLIENT.aclose()

    with (
        patch.object(webapp_proxy, "_ASYNC_PROXY_CLIENT", None),
        patch.object(webapp_proxy.httpx, "AsyncClient", client_with_mock_transport),
        patch.object(
            webapp_proxy, "_get_sandbox_url", AsyncMock(return_value=_SANDBOX_URL)
        ),
    ):
        status_code, location = asyncio.run(run())

    assert status_code == 302
    assert location == _REDIRECT_TARGET
    assert len(seen_urls) == 1
    assert seen_urls[0].startswith(_SANDBOX_URL)
