import asyncio

import httpx2
import pytest
from mcp.client.auth.exceptions import OAuthRegistrationError

from onyx.db.enums import OAuthTokenEndpointAuthMethod
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.mcp import oauth_discovery
from onyx.server.features.mcp.models import MCPOAuthDiscoveryRequest

_CIMD_CLIENT_ID = "https://onyx.example/api/mcp/oauth/client-metadata"


@pytest.mark.parametrize(
    "registration,cimd,authorize_status,automatic,client_metadata",
    [
        (None, False, None, False, False),
        ("https://issuer.example/register", False, None, True, False),
        (None, True, 302, True, True),
        (None, True, 400, False, False),
        ("https://issuer.example/register", True, 500, True, False),
        (None, True, 429, True, None),
    ],
)
def test_discovery_reads_capabilities_without_registration(
    monkeypatch: pytest.MonkeyPatch,
    registration: str | None,
    cimd: bool,
    authorize_status: int | None,
    automatic: bool,
    client_metadata: bool | None,
) -> None:
    requests: list[httpx2.Request] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        assert request.method == "GET"
        assert "authorization" not in request.headers
        if request.url.path == "/mcp":
            return httpx2.Response(
                401,
                headers={
                    "www-authenticate": 'Bearer resource_metadata="https://mcp.example/metadata"'
                },
            )
        if request.url.path == "/metadata":
            return httpx2.Response(
                200,
                json={
                    "resource": "https://mcp.example/mcp",
                    "authorization_servers": ["https://issuer.example"],
                },
            )
        if request.url.path == "/authorize":
            assert authorize_status is not None
            assert request.url.params["client_id"] == _CIMD_CLIENT_ID
            assert request.url.params["resource"] == "https://mcp.example/mcp"
            return httpx2.Response(authorize_status)
        return httpx2.Response(
            200,
            json={
                "issuer": "https://issuer.example",
                "authorization_endpoint": "https://issuer.example/authorize",
                "token_endpoint": "https://issuer.example/token",
                "response_types_supported": ["code"],
                "registration_endpoint": registration,
                "client_id_metadata_document_supported": cimd,
            },
        )

    monkeypatch.setattr(
        oauth_discovery,
        "mcp_ssrf_httpx_client_factory",
        lambda **_: httpx2.AsyncClient(transport=httpx2.MockTransport(respond)),
    )
    monkeypatch.setattr(
        oauth_discovery,
        "validated_mcp_oauth_client_metadata_url",
        lambda: _CIMD_CLIENT_ID,
    )
    result, _ = asyncio.run(
        oauth_discovery.discover_oauth_capabilities("https://mcp.example/mcp")
    )
    assert result.status == "metadata_found"
    assert result.supports_automatic_registration is automatic
    assert result.supports_client_metadata is client_metadata
    assert result.authorization_endpoint == "https://issuer.example/authorize"
    assert len(requests) == (4 if cimd else 3)


@pytest.mark.parametrize(
    ("supported", "expected"),
    [
        (["client_secret_basic"], OAuthTokenEndpointAuthMethod.CLIENT_SECRET_BASIC),
        (
            ["client_secret_basic", "client_secret_post"],
            OAuthTokenEndpointAuthMethod.CLIENT_SECRET_POST,
        ),
        (["client_secret_post"], OAuthTokenEndpointAuthMethod.CLIENT_SECRET_POST),
        (None, OAuthTokenEndpointAuthMethod.CLIENT_SECRET_POST),
    ],
    ids=["basic_only", "both", "post_only", "no_list"],
)
def test_discovery_fills_in_the_client_authentication(
    monkeypatch: pytest.MonkeyPatch,
    supported: list[str] | None,
    expected: OAuthTokenEndpointAuthMethod,
) -> None:
    def respond(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/mcp":
            return httpx2.Response(401)
        if request.url.path.startswith("/.well-known/oauth-authorization-server"):
            return httpx2.Response(
                200,
                json={
                    "issuer": "https://mcp.example",
                    "authorization_endpoint": "https://mcp.example/authorize",
                    "token_endpoint": "https://mcp.example/token",
                    "response_types_supported": ["code"],
                    "token_endpoint_auth_methods_supported": supported,
                },
            )
        return httpx2.Response(404)

    monkeypatch.setattr(
        oauth_discovery,
        "mcp_ssrf_httpx_client_factory",
        lambda **_: httpx2.AsyncClient(transport=httpx2.MockTransport(respond)),
    )
    result, _ = asyncio.run(
        oauth_discovery.discover_oauth_capabilities("https://mcp.example/mcp")
    )
    assert result.status == "metadata_found"
    assert result.token_endpoint_auth_method is expected


def test_private_instance_skips_client_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        oauth_discovery, "validated_mcp_oauth_client_metadata_url", lambda: None
    )
    assert (
        asyncio.run(
            oauth_discovery._client_metadata_accepted(
                "https://issuer.example/authorize", "https://mcp.example/mcp"
            )
        )
        is False
    )


@pytest.mark.parametrize("unreachable", [False, True])
def test_unknown_metadata_does_not_claim_registration_is_unsupported(
    monkeypatch: pytest.MonkeyPatch, unreachable: bool
) -> None:
    def respond(request: httpx2.Request) -> httpx2.Response:
        if unreachable:
            raise httpx2.ConnectError("private details", request=request)
        return httpx2.Response(404, text="<html>private details</html>")

    monkeypatch.setattr(
        oauth_discovery,
        "mcp_ssrf_httpx_client_factory",
        lambda **_: httpx2.AsyncClient(transport=httpx2.MockTransport(respond)),
    )
    result, _ = asyncio.run(
        oauth_discovery.discover_oauth_capabilities("https://mcp.example/mcp")
    )
    assert result.status == ("unreachable" if unreachable else "metadata_missing")
    assert result.supports_automatic_registration is None


def test_registration_error_is_sanitized_through_nested_task_groups() -> None:
    upstream = OAuthRegistrationError(
        "Registration failed: 404 <html>secret=private</html>"
    )
    error = oauth_discovery.oauth_setup_error(
        ExceptionGroup("transport", [ExceptionGroup("oauth", [upstream])])
    )
    assert error.extra == {"oauth_error": "client_registration_failed"}
    assert "own OAuth client" in error.detail
    assert "private" not in error.detail
    assert "html" not in error.detail


def test_onyx_error_survives_nested_task_groups() -> None:
    rejected = OnyxError(
        OnyxErrorCode.INVALID_INPUT,
        "client metadata rejected",
        extra={"oauth_error": "client_metadata_rejected"},
    )
    error = oauth_discovery.oauth_setup_error(
        ExceptionGroup(
            "transport", [RuntimeError("cleanup"), ExceptionGroup("oauth", [rejected])]
        )
    )
    assert error is rejected


def test_discovery_checks_server_management_before_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock, MagicMock

    from onyx.error_handling.error_codes import OnyxErrorCode
    from onyx.error_handling.exceptions import OnyxError
    from onyx.server.features.mcp import api

    server = MagicMock(integration_id=7)
    monkeypatch.setattr(api, "get_session_with_current_tenant", MagicMock())
    monkeypatch.setattr(api, "get_mcp_server_by_id", lambda *_: server)
    denied = MagicMock(side_effect=OnyxError(OnyxErrorCode.INSUFFICIENT_PERMISSIONS))
    discover = AsyncMock()
    monkeypatch.setattr(api, "get_manageable_integration", denied)
    monkeypatch.setattr(api, "discover_oauth_capabilities", discover)
    with pytest.raises(OnyxError):
        asyncio.run(
            api.discover_admin_oauth(
                MCPOAuthDiscoveryRequest(server_id=42),
                MagicMock(),
            )
        )
    discover.assert_not_called()


@pytest.mark.parametrize(
    "metadata_kind", ["wrong_resource", "empty_servers", "invalid_json"]
)
def test_invalid_resource_metadata_never_follows_untrusted_issuer(
    monkeypatch: pytest.MonkeyPatch, metadata_kind: str
) -> None:
    requested_hosts: list[str] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        requested_hosts.append(request.url.host)
        if request.url.path == "/mcp":
            return httpx2.Response(401)
        if "oauth-protected-resource" in request.url.path:
            if metadata_kind == "invalid_json":
                return httpx2.Response(200, text="<html>not metadata</html>")
            return httpx2.Response(
                200,
                json={
                    "resource": "https://other.example/mcp"
                    if metadata_kind == "wrong_resource"
                    else "https://mcp.example/mcp",
                    "authorization_servers": []
                    if metadata_kind == "empty_servers"
                    else ["https://untrusted.example"],
                },
            )
        return httpx2.Response(404)

    monkeypatch.setattr(
        oauth_discovery,
        "mcp_ssrf_httpx_client_factory",
        lambda **_: httpx2.AsyncClient(transport=httpx2.MockTransport(respond)),
    )
    result, _ = asyncio.run(
        oauth_discovery.discover_oauth_capabilities("https://mcp.example/mcp")
    )
    assert result.status == "metadata_missing"
    assert result.supports_automatic_registration is None
    assert set(requested_hosts) == {"mcp.example"}


@pytest.mark.parametrize("failure", ["server_error", "timeout"])
def test_provider_outage_is_unknown_not_unsupported(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    def respond(request: httpx2.Request) -> httpx2.Response:
        if failure == "timeout":
            raise httpx2.ReadTimeout("secret upstream URL", request=request)
        return httpx2.Response(503)

    monkeypatch.setattr(
        oauth_discovery,
        "mcp_ssrf_httpx_client_factory",
        lambda **_: httpx2.AsyncClient(transport=httpx2.MockTransport(respond)),
    )
    result, _ = asyncio.run(
        oauth_discovery.discover_oauth_capabilities("https://mcp.example/mcp")
    )
    assert result.status == "unreachable"
    assert result.supports_automatic_registration is None


@pytest.mark.parametrize("hop", ["challenge", "redirect"])
def test_discovery_blocks_metadata_network_hops_without_exposing_internal_url(
    monkeypatch: pytest.MonkeyPatch, hop: str
) -> None:
    from onyx.server.features.mcp import ssrf
    from onyx.server.security.store import _build_env_defaults

    monkeypatch.setattr(ssrf, "get_security_settings", _build_env_defaults)
    requests: list[str] = []
    blocked_url = "http://169.254.169.254/latest/meta-data/"

    async def respond(
        _transport: httpx2.AsyncHTTPTransport, request: httpx2.Request
    ) -> httpx2.Response:
        requests.append(str(request.url))
        if hop == "redirect":
            return httpx2.Response(302, headers={"location": blocked_url})
        return httpx2.Response(
            401,
            headers={"www-authenticate": f'Bearer resource_metadata="{blocked_url}"'},
        )

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", respond)
    result, _ = asyncio.run(
        oauth_discovery.discover_oauth_capabilities("https://8.8.8.8/mcp")
    )
    assert result.status == "unreachable"
    assert result.supports_automatic_registration is None
    assert requests == ["https://8.8.8.8/mcp"]
    assert blocked_url not in result.model_dump_json()


@pytest.mark.parametrize(
    "error,reason",
    [
        (httpx2.ConnectError("secret"), "connection_failed"),
        (TimeoutError("secret"), "connection_failed"),
        (RuntimeError("secret"), "oauth_failed"),
        (ExceptionGroup("secret", [RuntimeError("secret")]), "oauth_failed"),
        (
            ExceptionGroup(
                "secret", [RuntimeError("secret"), OAuthRegistrationError("secret")]
            ),
            "client_registration_failed",
        ),
    ],
)
def test_oauth_error_classification_never_exposes_upstream_details(
    error: Exception, reason: str
) -> None:
    result = oauth_discovery.oauth_setup_error(error)
    assert result.extra == {"oauth_error": reason}
    assert "secret" not in result.detail


@pytest.mark.parametrize("outcome", ["allowed", "forbidden", "missing"])
def test_discovery_route_authorizes_in_worker_and_closes_session_before_http(
    monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    import threading
    from contextlib import contextmanager
    from types import SimpleNamespace
    from typing import Iterator, cast
    from unittest.mock import MagicMock

    from fastapi import FastAPI
    from fastapi.routing import APIRoute
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session

    from onyx.db.models import MCPServer, User
    from onyx.error_handling.error_codes import OnyxErrorCode
    from onyx.error_handling.exceptions import (
        OnyxError,
        register_onyx_exception_handlers,
    )
    from onyx.server.features.mcp import api
    from onyx.server.features.mcp.models import MCPOAuthDiscoveryResponse

    app = FastAPI()
    app.include_router(api.admin_router)
    register_onyx_exception_handlers(app)
    route = next(
        route
        for route in app.routes
        if isinstance(route, APIRoute) and route.path == "/admin/mcp/oauth/discover"
    )
    user_dependency = route.dependant.dependencies[0].call
    assert user_dependency is not None
    user = cast(User, SimpleNamespace(email="admin@example.com"))
    app.dependency_overrides[user_dependency] = lambda: user
    events: list[str] = []
    worker_threads: list[int] = []
    http_threads: list[int] = []

    @contextmanager
    def session() -> Iterator[Session]:
        worker_threads.append(threading.get_ident())
        events.append("session_open")
        try:
            yield MagicMock(spec=Session)
        finally:
            events.append("session_closed")

    def lookup(_id: int, _db: Session) -> MCPServer:
        worker_threads.append(threading.get_ident())
        if outcome == "missing":
            raise ValueError("not found")
        return cast(
            MCPServer,
            SimpleNamespace(
                id=42,
                integration_id=7,
                server_url="https://example.com/mcp",
                name="MCP",
            ),
        )

    def can_manage(_user: User, integration_id: int, _db: Session) -> None:
        assert integration_id == 7
        worker_threads.append(threading.get_ident())
        if outcome == "forbidden":
            raise OnyxError(OnyxErrorCode.INSUFFICIENT_PERMISSIONS, "no")

    async def discover(url: str) -> tuple[MCPOAuthDiscoveryResponse, str | None]:
        assert url == "https://example.com/mcp"
        assert events == ["session_open", "session_closed"]
        http_threads.append(threading.get_ident())
        return MCPOAuthDiscoveryResponse(status="metadata_missing"), None

    monkeypatch.setattr(api, "get_session_with_current_tenant", session)
    monkeypatch.setattr(api, "get_mcp_server_by_id", lookup)
    monkeypatch.setattr(api, "get_manageable_integration", can_manage)
    monkeypatch.setattr(api, "discover_oauth_capabilities", discover)
    with TestClient(app) as client:
        response = client.post("/admin/mcp/oauth/discover", json={"server_id": 42})
    assert (
        response.status_code
        == {"allowed": 200, "forbidden": 403, "missing": 404}[outcome]
    )
    assert events == ["session_open", "session_closed"]
    assert len(set(worker_threads)) == 1
    if outcome == "allowed":
        assert http_threads[0] != worker_threads[0]
        assert response.json()["supports_automatic_registration"] is None
    else:
        assert http_threads == []
