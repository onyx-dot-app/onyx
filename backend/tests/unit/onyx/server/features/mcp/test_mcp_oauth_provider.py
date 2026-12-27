import asyncio
import base64
import hashlib
import json
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import httpx2
import pytest
from mcp.client.auth.exceptions import OAuthFlowError
from mcp.client.auth.utils import create_client_registration_request
from mcp.shared.auth import (
    OAuthClientInformationFull,
    OAuthMetadata,
    OAuthToken,
    ProtectedResourceMetadata,
)

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.connection_models import access_token_fingerprint
from onyx.server.features.mcp import oauth
from onyx.utils.url import SSRFException

_AUTHORIZATION_URL = "https://accounts.example.com/authorize"
_TOKEN_URL = "https://accounts.example.com/token"
_REDIRECT_URI = "https://onyx.example.com/mcp/oauth/callback"


def _client_information(
    client_id: str = "client-id",
    token_endpoint_auth_method: str | None = "client_secret_post",
    client_secret: str | None = "client-id-secret",
) -> OAuthClientInformationFull:
    return OAuthClientInformationFull(
        client_id=client_id,
        client_secret=client_secret,
        redirect_uris=[_REDIRECT_URI],
        token_endpoint_auth_method=token_endpoint_auth_method,
    )


class _MemoryTokenStorage:
    def __init__(self) -> None:
        self.tokens: OAuthToken | None = None
        self.client_info = _client_information()

    async def get_tokens(self) -> OAuthToken | None:
        return self.tokens

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self.tokens = tokens

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        return self.client_info

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self.client_info = client_info


class _RecordingAuthorizationStorage(oauth.IntegrationTokenStorage):
    def __init__(self, client_info: OAuthClientInformationFull | None = None) -> None:
        self.tokens: OAuthToken | None = None
        self.client_info = client_info or _client_information()
        self.persisted_client_information: OAuthClientInformationFull | None = None

    @property
    def refresh_lock_name(self) -> str:
        return "test-refresh-lock"

    def bind_oauth_context(self, context: oauth.OAuthContext) -> None:
        del context

    async def get_tokens(self) -> OAuthToken | None:
        return self.tokens

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        return self.client_info

    async def set_client_info(self, info: OAuthClientInformationFull) -> None:
        self.client_info = info

    async def set_tokens(self, tokens: OAuthToken) -> None:
        del tokens
        raise AssertionError("authorization must persist registration with its tokens")

    async def set_refreshed_tokens(
        self, tokens: OAuthToken, redeemed_refresh_token: str | None
    ) -> bool:
        del tokens, redeemed_refresh_token
        raise AssertionError("no refresh in these tests")

    async def discard_persisted_tokens(
        self, redeemed_refresh_token: str | None
    ) -> bool:
        del redeemed_refresh_token
        return False

    async def set_authorization_result(
        self,
        tokens: OAuthToken,
        client_information: OAuthClientInformationFull,
    ) -> None:
        self.tokens = tokens
        self.persisted_client_information = client_information


def _provider(
    storage: _MemoryTokenStorage | _RecordingAuthorizationStorage,
    *,
    authorization_request_handler: oauth.AuthorizationRequestHandler | None = None,
    server_url: str = "https://mcp.example.com/mcp",
) -> oauth.OnyxOAuthClientProvider:
    provider = oauth.OnyxOAuthClientProvider(
        server_url=server_url,
        client_metadata=oauth.OAuthClientMetadata(
            client_name="Onyx",
            redirect_uris=[oauth.AnyUrl(_REDIRECT_URI)],
            scope="files:read offline_access",
        ),
        storage=storage,
        refresh_log_context={
            "mcp_server_id": 42,
            "mcp_server_name": "Protected MCP",
            "connection_config_id": 101,
            "transport": "STREAMABLE_HTTP",
            "oauth_provider_mode": "AUTO_DISCOVERY",
            "oauth_cimd_enabled": True,
        },
        authorization_request_handler=authorization_request_handler,
    )
    provider.context.client_info = storage.client_info
    provider.context.protected_resource_metadata = ProtectedResourceMetadata(
        resource="https://mcp.example.com/mcp",
        authorization_servers=["https://accounts.example.com"],
    )
    provider.context.oauth_metadata = OAuthMetadata(
        issuer="https://accounts.example.com",
        authorization_endpoint=_AUTHORIZATION_URL,
        token_endpoint=_TOKEN_URL,
    )
    return provider


def _authorization_required_response(request: httpx2.Request) -> httpx2.Response:
    if "oauth-protected-resource" in request.url.path:
        return httpx2.Response(
            200,
            json={
                "resource": "https://mcp.example.com/mcp",
                "authorization_servers": ["https://accounts.example.com"],
            },
            request=request,
        )
    if "oauth-authorization-server" in request.url.path:
        return httpx2.Response(
            200,
            json={
                "issuer": "https://accounts.example.com",
                "authorization_endpoint": _AUTHORIZATION_URL,
                "token_endpoint": _TOKEN_URL,
            },
            request=request,
        )
    assert request.url.path == "/mcp"
    return httpx2.Response(
        401,
        headers={
            "WWW-Authenticate": (
                'Bearer resource_metadata="https://mcp.example.com/'
                '.well-known/oauth-protected-resource/mcp"'
            )
        },
        request=request,
    )


def test_authorization_request_adds_requested_scopes_and_google_offline_access() -> (
    None
):
    provider = _provider(_MemoryTokenStorage())
    provider.requested_scopes = ["files:write", "files:read"]
    provider.allowed_scopes = {"files:read", "files:write"}
    provider.context.oauth_metadata = OAuthMetadata(
        issuer="https://accounts.google.com",
        authorization_endpoint="https://accounts.google.com/o/oauth2/v2/auth",
        token_endpoint="https://oauth2.googleapis.com/token",
    )

    request = provider.build_resumable_authorization_request()

    query = parse_qs(urlparse(request.authorization_url).query)
    assert query["scope"] == ["files:read files:write"]
    assert (query["access_type"], query["prompt"]) == (["offline"], ["consent"])


def test_authorization_request_binds_state_pkce_scope_and_resource() -> None:
    provider = _provider(_MemoryTokenStorage())

    request = provider.build_resumable_authorization_request()

    query = parse_qs(urlparse(request.authorization_url).query)
    expected_challenge = (
        base64.urlsafe_b64encode(
            hashlib.sha256(request.code_verifier.encode()).digest()
        )
        .rstrip(b"=")
        .decode()
    )
    assert query["state"] == [request.state]
    assert query["code_challenge"] == [expected_challenge]
    assert query["code_challenge_method"] == ["S256"]
    assert query["scope"] == ["files:read offline_access"]
    assert query["resource"] == ["https://mcp.example.com/mcp"]


# An id and a secret with characters that RFC 6749 2.3.1 form-encodes.
_CLIENT_ID = "jama client"
_CLIENT_SECRET = "s3cr:t/+=&"
_CLIENT_BASIC = base64.b64encode(b"jama%20client:s3cr%3At%2F%2B%3D%26").decode()

# (client, methods the server metadata lists, Basic header, client_secret in
# the body)
_TOKEN_AUTH_CASES = {
    "entered_client_server_lists_only_basic": (
        _client_information(_CLIENT_ID, None, client_secret=_CLIENT_SECRET),
        ["client_secret_basic"],
        _CLIENT_BASIC,
        None,
    ),
    "entered_client_server_lists_basic_and_post": (
        _client_information(_CLIENT_ID, None, client_secret=_CLIENT_SECRET),
        ["client_secret_basic", "client_secret_post"],
        None,
        _CLIENT_SECRET,
    ),
    "entered_client_server_lists_no_methods": (
        _client_information(_CLIENT_ID, None, client_secret=_CLIENT_SECRET),
        None,
        None,
        _CLIENT_SECRET,
    ),
    "public_client": (
        _client_information(_CLIENT_ID, "none", client_secret=None),
        ["client_secret_basic"],
        None,
        None,
    ),
    "registered_post_client_server_lists_only_basic": (
        _client_information(
            _CLIENT_ID,
            "client_secret_post",
            client_secret=_CLIENT_SECRET,
        ),
        ["client_secret_basic"],
        None,
        _CLIENT_SECRET,
    ),
    "registered_basic_client_server_lists_only_post": (
        _client_information(
            _CLIENT_ID,
            "client_secret_basic",
            client_secret=_CLIENT_SECRET,
        ),
        ["client_secret_post"],
        _CLIENT_BASIC,
        None,
    ),
}


def _with_token_auth_methods(
    provider: oauth.OnyxOAuthClientProvider, supported: list[str] | None
) -> oauth.OnyxOAuthClientProvider:
    provider.context.oauth_metadata = OAuthMetadata(
        issuer="https://accounts.example.com",
        authorization_endpoint=_AUTHORIZATION_URL,
        token_endpoint=_TOKEN_URL,
        token_endpoint_auth_methods_supported=supported,
    )
    return provider


def _assert_client_authentication(
    token_request: httpx2.Request, basic: str | None, posted_secret: str | None
) -> dict[str, list[str]]:
    """Checks the client authentication and returns the rest of the body."""
    if basic is None:
        assert "Authorization" not in token_request.headers
    else:
        assert token_request.headers["Authorization"] == f"Basic {basic}"
    body = parse_qs(token_request.content.decode())
    assert body.pop("client_secret", None) == (
        [posted_secret] if posted_secret is not None else None
    )
    assert body.pop("client_id") == [_CLIENT_ID]
    return body


@pytest.mark.parametrize(
    ("client_info", "supported", "basic", "posted_secret"),
    list(_TOKEN_AUTH_CASES.values()),
    ids=list(_TOKEN_AUTH_CASES),
)
def test_authorization_code_exchange_authenticates_the_client_and_persists(
    monkeypatch: pytest.MonkeyPatch,
    client_info: OAuthClientInformationFull,
    supported: list[str] | None,
    basic: str | None,
    posted_secret: str | None,
) -> None:
    storage = _RecordingAuthorizationStorage(client_info)
    token_requests: list[httpx2.Request] = []

    def handle_token_request(request: httpx2.Request) -> httpx2.Response:
        token_requests.append(request)
        return httpx2.Response(
            200,
            json={
                "access_token": "new-access-token",
                "refresh_token": "new-refresh-token",
                "token_type": "Bearer",
                "expires_in": 3600,
            },
            request=request,
        )

    monkeypatch.setattr(
        oauth,
        "mcp_ssrf_httpx_client_factory",
        lambda **_kwargs: httpx2.AsyncClient(
            transport=httpx2.MockTransport(handle_token_request)
        ),
    )
    provider = _with_token_auth_methods(_provider(storage), supported)

    tokens = asyncio.run(
        provider.complete_authorization_code_exchange("auth-code", "v" * 128)
    )

    assert tokens.access_token == "new-access-token"
    assert storage.tokens == tokens
    assert storage.persisted_client_information == client_info
    assert len(token_requests) == 1
    assert _assert_client_authentication(token_requests[0], basic, posted_secret) == {
        "grant_type": ["authorization_code"],
        "code": ["auth-code"],
        "redirect_uri": [_REDIRECT_URI],
        "code_verifier": ["v" * 128],
        "resource": ["https://mcp.example.com/mcp"],
    }


def test_authorization_code_exchange_accepts_form_encoded_token_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = _RecordingAuthorizationStorage()

    def handle_token_request(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            content=urlencode(
                {
                    "access_token": "new-access-token",
                    "refresh_token": "new-refresh-token",
                    "token_type": "Bearer",
                    "expires_in": "3600",
                    "refresh_token_expires_in": "28800",
                }
            ).encode(),
            headers={"content-type": "application/x-www-form-urlencoded"},
            request=request,
        )

    monkeypatch.setattr(
        oauth,
        "mcp_ssrf_httpx_client_factory",
        lambda **_kwargs: httpx2.AsyncClient(
            transport=httpx2.MockTransport(handle_token_request)
        ),
    )

    tokens = asyncio.run(
        _provider(storage).complete_authorization_code_exchange("auth-code", "v" * 128)
    )

    assert tokens.access_token == "new-access-token"
    assert tokens.refresh_token == "new-refresh-token"
    assert storage.tokens == tokens


def test_a_token_answer_over_the_limit_is_refused_while_it_streams(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A member can sign in to a server of their own, so Onyx stops reading a
    large token answer at the limit."""
    chunk = b"x" * 64 * 1024
    sent = 0

    async def large() -> Any:
        nonlocal sent
        for _ in range(4 * oauth.MAX_TOKEN_RESPONSE_BYTES // len(chunk)):
            sent += len(chunk)
            yield chunk

    monkeypatch.setattr(
        oauth,
        "mcp_ssrf_httpx_client_factory",
        lambda **_kwargs: httpx2.AsyncClient(
            transport=httpx2.MockTransport(
                lambda _request: httpx2.Response(200, content=large())
            )
        ),
    )
    storage = _RecordingAuthorizationStorage()

    with pytest.raises(oauth.TokenExchangeFailed):
        asyncio.run(
            _provider(storage).complete_authorization_code_exchange(
                "auth-code", "v" * 128
            )
        )
    assert sent <= oauth.MAX_TOKEN_RESPONSE_BYTES + len(chunk)


def test_failed_token_exchange_does_not_persist_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = _RecordingAuthorizationStorage()

    def handle_token_request(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            401,
            json={"error": "invalid_grant", "access_token": "must-not-leak"},
            request=request,
        )

    monkeypatch.setattr(
        oauth,
        "mcp_ssrf_httpx_client_factory",
        lambda **_kwargs: httpx2.AsyncClient(
            transport=httpx2.MockTransport(handle_token_request)
        ),
    )

    with pytest.raises(OnyxError) as exc_info:
        asyncio.run(
            _provider(storage).complete_authorization_code_exchange(
                "rejected-code", "v" * 128
            )
        )

    assert exc_info.value.error_code is OnyxErrorCode.BAD_GATEWAY
    assert exc_info.value.status_code == 502
    # The OAuth error goes to the log; the user gets plain words.
    assert isinstance(exc_info.value, oauth.TokenExchangeRefused)
    assert (exc_info.value.token_status, exc_info.value.oauth_error) == (
        401,
        "invalid_grant",
    )
    assert "invalid_grant" not in exc_info.value.detail
    assert "must-not-leak" not in exc_info.value.detail
    assert storage.tokens is None
    assert storage.persisted_client_information is None


def test_invalid_token_response_is_safe_and_not_persisted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = _RecordingAuthorizationStorage()

    def handle_token_request(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            content=b"provider-secret: must-not-leak",
            request=request,
        )

    monkeypatch.setattr(
        oauth,
        "mcp_ssrf_httpx_client_factory",
        lambda **_kwargs: httpx2.AsyncClient(
            transport=httpx2.MockTransport(handle_token_request)
        ),
    )

    with pytest.raises(OnyxError) as exc_info:
        asyncio.run(
            _provider(storage).complete_authorization_code_exchange(
                "auth-code", "v" * 128
            )
        )

    assert isinstance(exc_info.value, oauth.TokenExchangeFailed)
    assert exc_info.value.error_code is OnyxErrorCode.BAD_GATEWAY
    assert exc_info.value.cause == "the token response is not valid"
    assert "provider-secret" not in exc_info.value.detail
    assert storage.tokens is None
    assert storage.persisted_client_information is None


@pytest.mark.parametrize(
    ("failure", "expected_cause"),
    [
        (SSRFException("blocked endpoint"), "the token URL is not allowed"),
        (
            httpx2.ConnectError("provider unavailable"),
            "the token request failed (ConnectError)",
        ),
    ],
)
def test_token_exchange_sanitizes_transport_failures_without_persisting(
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception,
    expected_cause: str,
) -> None:
    storage = _RecordingAuthorizationStorage()

    def failing_client_factory(**_kwargs: object) -> httpx2.AsyncClient:
        if isinstance(failure, SSRFException):
            raise failure

        def handle_request(request: httpx2.Request) -> httpx2.Response:
            raise httpx2.ConnectError(str(failure), request=request)

        return httpx2.AsyncClient(transport=httpx2.MockTransport(handle_request))

    monkeypatch.setattr(
        oauth,
        "mcp_ssrf_httpx_client_factory",
        failing_client_factory,
    )

    with pytest.raises(OnyxError) as exc_info:
        asyncio.run(
            _provider(storage).complete_authorization_code_exchange(
                "auth-code", "v" * 128
            )
        )

    # The callback turns this class into plain words for the user.
    assert isinstance(exc_info.value, oauth.TokenExchangeFailed)
    assert exc_info.value.cause == expected_cause
    assert "provider unavailable" not in exc_info.value.detail
    assert storage.tokens is None


def test_sdk_handoff_raises_the_same_authorization_attempt_it_records() -> None:
    handoffs: list[Any] = []

    async def persist_handoff(request: Any, _context: Any) -> None:
        handoffs.append(request)

    provider = _provider(
        _MemoryTokenStorage(), authorization_request_handler=persist_handoff
    )

    async def run() -> None:
        async with httpx2.AsyncClient(
            auth=provider,
            transport=httpx2.MockTransport(_authorization_required_response),
        ) as client:
            await client.get("https://mcp.example.com/mcp")

    with pytest.raises(oauth.OAuthAuthorizationRequired) as exc_info:
        asyncio.run(run())

    assert handoffs == [exc_info.value.authorization]
    assert handoffs[0].state
    assert handoffs[0].code_verifier


def test_noninteractive_provider_requires_reconnection() -> None:
    provider = _provider(_MemoryTokenStorage())

    async def run() -> None:
        async with httpx2.AsyncClient(
            auth=provider,
            transport=httpx2.MockTransport(_authorization_required_response),
        ) as client:
            await client.get("https://mcp.example.com/mcp")

    with pytest.raises(
        oauth.MCPReauthenticationRequired,
        match="Please reconnect to the server through Onyx",
    ) as error:
        asyncio.run(run())
    assert error.value.rejected_token_fingerprint is None


@pytest.mark.parametrize(
    ("status", "www_authenticate", "token_rejected"),
    [
        (401, 'Bearer error="invalid_token"', True),
        (403, 'Bearer error="insufficient_scope", scope="files:write"', False),
    ],
)
def test_reauthentication_says_whether_the_server_rejected_the_stored_token(
    status: int, www_authenticate: str, token_rejected: bool
) -> None:
    storage = _MemoryTokenStorage()
    storage.tokens = OAuthToken(access_token="stored-token", token_type="Bearer")
    provider = _provider(storage)

    def respond(request: httpx2.Request) -> httpx2.Response:
        if request.url.path != "/mcp":
            return _authorization_required_response(request)
        assert request.headers["Authorization"] == "Bearer stored-token"
        return httpx2.Response(
            status,
            headers={
                "WWW-Authenticate": f"{www_authenticate}, "
                'resource_metadata="https://mcp.example.com/'
                '.well-known/oauth-protected-resource/mcp"'
            },
            request=request,
        )

    async def run() -> None:
        async with httpx2.AsyncClient(
            auth=provider, transport=httpx2.MockTransport(respond)
        ) as client:
            await client.get("https://mcp.example.com/mcp")

    with pytest.raises(oauth.MCPReauthenticationRequired) as error:
        asyncio.run(run())
    assert error.value.rejected_token_fingerprint == (
        access_token_fingerprint("stored-token") if token_rejected else None
    )


@pytest.mark.parametrize(
    ("refresh_status", "server_takes_new_token", "succeeds"),
    [
        (200, True, True),
        # The refresh token is dead too: the user signs in again.
        (400, True, False),
        # The server refuses the new token as well: one refresh only.
        (200, False, False),
    ],
)
def test_a_refused_access_token_is_refreshed_once_before_a_new_sign_in(
    refresh_status: int, server_takes_new_token: bool, succeeds: bool
) -> None:
    storage = _MemoryTokenStorage()
    # The stored expiry has not passed, so no refresh runs before the call.
    storage.tokens = OAuthToken(
        access_token="old-token",
        token_type="Bearer",
        expires_in=3600,
        refresh_token="refresh-token",
    )
    provider = _provider(storage)
    refreshes: list[str] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        if request.url == httpx2.URL(_TOKEN_URL):
            refreshes.append(parse_qs(request.content.decode())["refresh_token"][0])
            if refresh_status != 200:
                return httpx2.Response(
                    refresh_status, json={"error": "invalid_grant"}, request=request
                )
            return httpx2.Response(
                200,
                json={
                    "access_token": "new-token",
                    "token_type": "Bearer",
                    "expires_in": 3600,
                },
                request=request,
            )
        if request.url.path == "/mcp" and (
            server_takes_new_token
            and request.headers.get("Authorization") == "Bearer new-token"
        ):
            return httpx2.Response(200, json={}, request=request)
        return _authorization_required_response(request)

    async def run() -> int:
        async with httpx2.AsyncClient(
            auth=provider, transport=httpx2.MockTransport(respond)
        ) as client:
            return (await client.get("https://mcp.example.com/mcp")).status_code

    if succeeds:
        assert asyncio.run(run()) == 200
        assert storage.tokens is not None
        assert storage.tokens.access_token == "new-token"
    else:
        with pytest.raises(oauth.MCPReauthenticationRequired) as error:
            asyncio.run(run())
        assert error.value.rejected_token_fingerprint == access_token_fingerprint(
            "old-token" if refresh_status != 200 else "new-token"
        )
    assert refreshes == ["refresh-token"]


def test_the_refresh_after_a_refused_token_follows_a_redirect_of_the_token_url() -> (
    None
):
    storage = _MemoryTokenStorage()
    storage.tokens = OAuthToken(
        access_token="old-token",
        token_type="Bearer",
        expires_in=3600,
        refresh_token="refresh-token",
    )
    provider = _provider(storage)
    moved = f"{_TOKEN_URL}/"

    def respond(request: httpx2.Request) -> httpx2.Response:
        if request.url == httpx2.URL(_TOKEN_URL):
            return httpx2.Response(307, headers={"Location": moved}, request=request)
        if request.url == httpx2.URL(moved):
            return httpx2.Response(
                200,
                json={
                    "access_token": "new-token",
                    "token_type": "Bearer",
                    "expires_in": 3600,
                },
                request=request,
            )
        if (
            request.url.path == "/mcp"
            and request.headers.get("Authorization") == "Bearer new-token"
        ):
            return httpx2.Response(200, json={}, request=request)
        return _authorization_required_response(request)

    async def run() -> int:
        async with httpx2.AsyncClient(
            auth=provider, transport=httpx2.MockTransport(respond)
        ) as client:
            return (await client.get("https://mcp.example.com/mcp")).status_code

    assert asyncio.run(run()) == 200
    assert storage.tokens is not None
    assert storage.tokens.access_token == "new-token"


def test_dynamic_registration_names_onyx_a_web_application() -> None:
    request = create_client_registration_request(
        None, oauth.mcp_oauth_client_metadata("Docs", []), "https://identity.example"
    )

    body = json.loads(request.content)
    assert body["application_type"] == "web"
    assert body["redirect_uris"] == [oauth.mcp_oauth_redirect_uri()]


_GOOGLE_AUTHORIZATION_SERVER_METADATA: dict[str, Any] = {
    "issuer": "https://accounts.google.com",
    "authorization_endpoint": "https://accounts.google.com/o/oauth2/v2/auth",
    "device_authorization_endpoint": "https://oauth2.googleapis.com/device/code",
    "token_endpoint": "https://oauth2.googleapis.com/token",
    "userinfo_endpoint": "https://openidconnect.googleapis.com/v1/userinfo",
    "revocation_endpoint": "https://oauth2.googleapis.com/revoke",
    "jwks_uri": "https://www.googleapis.com/oauth2/v3/certs",
    "response_types_supported": ["code", "token", "id_token", "none"],
    "response_modes_supported": ["query", "fragment", "form_post"],
    "subject_types_supported": ["public"],
    "id_token_signing_alg_values_supported": ["RS256"],
    "scopes_supported": ["openid", "email", "profile"],
    "token_endpoint_auth_methods_supported": [
        "client_secret_post",
        "client_secret_basic",
    ],
    "code_challenge_methods_supported": ["plain", "S256"],
    "grant_types_supported": [
        "authorization_code",
        "refresh_token",
        "urn:ietf:params:oauth:grant-type:device_code",
        "urn:ietf:params:oauth:grant-type:jwt-bearer",
    ],
    "authorization_response_iss_parameter_supported": True,
}


def _metadata_server(
    server_url: str,
    resource_metadata_url: str,
    resource_metadata: dict[str, Any],
    authorization_server_metadata: dict[str, Any],
) -> httpx2.MockTransport:
    def respond(request: httpx2.Request) -> httpx2.Response:
        if str(request.url) == resource_metadata_url:
            return httpx2.Response(200, json=resource_metadata, request=request)
        if (
            "oauth-authorization-server" in request.url.path
            or "openid-configuration" in request.url.path
        ):
            return httpx2.Response(
                200, json=authorization_server_metadata, request=request
            )
        assert str(request.url) == server_url
        return httpx2.Response(
            401,
            headers={
                "WWW-Authenticate": f'Bearer resource_metadata="{resource_metadata_url}"'
            },
            request=request,
        )

    return httpx2.MockTransport(respond)


def _sign_in(
    server_url: str,
    resource_metadata_url: str,
    resource_metadata: dict[str, Any],
    authorization_server_metadata: dict[str, Any],
) -> str:
    """Run the SDK sign-in until the browser handoff; return its URL."""

    async def persist_handoff(_request: Any, _context: Any) -> None:
        return None

    provider = _provider(
        _MemoryTokenStorage(),
        authorization_request_handler=persist_handoff,
        server_url=server_url,
    )

    async def run() -> None:
        async with httpx2.AsyncClient(
            auth=provider,
            transport=_metadata_server(
                server_url,
                resource_metadata_url,
                resource_metadata,
                authorization_server_metadata,
            ),
        ) as client:
            await client.get(server_url)

    with pytest.raises(oauth.OAuthAuthorizationRequired) as exc_info:
        asyncio.run(run())
    return exc_info.value.authorization.authorization_url


@pytest.mark.parametrize(
    ("authorization_server", "issuer"),
    [
        ("https://accounts.google.com/", "https://accounts.google.com"),
        ("https://accounts.google.com", "https://accounts.google.com/"),
    ],
)
def test_google_sign_in_accepts_a_root_issuer_with_either_trailing_slash(
    authorization_server: str, issuer: str
) -> None:
    """Google lists its authorization server with a trailing slash, and its
    metadata names the issuer without one."""
    authorization_url = _sign_in(
        "https://gmailmcp.googleapis.com/mcp/v1",
        "https://gmailmcp.googleapis.com/.well-known/oauth-protected-resource/mcp/v1",
        {
            "authorization_servers": [authorization_server],
            "bearer_methods_supported": ["header"],
            "resource": "https://gmailmcp.googleapis.com/mcp/v1",
            "scopes_supported": [
                "https://www.googleapis.com/auth/gmail.readonly",
                "https://www.googleapis.com/auth/gmail.send",
            ],
        },
        {**_GOOGLE_AUTHORIZATION_SERVER_METADATA, "issuer": issuer},
    )

    assert authorization_url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")


@pytest.mark.parametrize(
    ("server_url", "resource_metadata_url", "resource_metadata", "metadata"),
    [
        pytest.param(
            "https://mcp.linear.app/mcp",
            "https://mcp.linear.app/.well-known/oauth-protected-resource/mcp",
            {
                "resource": "https://mcp.linear.app/mcp",
                "authorization_servers": ["https://mcp.linear.app"],
                "scopes_supported": ["read", "write"],
                "bearer_methods_supported": ["header"],
            },
            {
                "issuer": "https://mcp.linear.app",
                "authorization_endpoint": "https://mcp.linear.app/authorize",
                "token_endpoint": "https://mcp.linear.app/token",
                "registration_endpoint": "https://mcp.linear.app/register",
                "scopes_supported": ["read", "write", "openid", "email"],
                "response_types_supported": ["code"],
                "code_challenge_methods_supported": ["S256"],
                "authorization_response_iss_parameter_supported": True,
                "client_id_metadata_document_supported": True,
            },
            id="linear",
        ),
        pytest.param(
            "https://mcp.notion.com/mcp",
            "https://mcp.notion.com/.well-known/oauth-protected-resource/mcp",
            {
                "resource": "https://mcp.notion.com/mcp",
                "authorization_servers": ["https://mcp.notion.com"],
                "scopes_supported": ["default"],
                "bearer_methods_supported": ["header"],
                "resource_name": "Notion MCP (Beta)",
            },
            {
                "issuer": "https://mcp.notion.com",
                "authorization_endpoint": "https://mcp.notion.com/authorize",
                "token_endpoint": "https://mcp.notion.com/token",
                "registration_endpoint": "https://mcp.notion.com/register",
                "response_types_supported": ["code"],
                "code_challenge_methods_supported": ["S256"],
                "authorization_response_iss_parameter_supported": True,
                "client_id_metadata_document_supported": True,
            },
            id="notion",
        ),
        pytest.param(
            "https://mcp.slack.com/mcp",
            "https://mcp.slack.com/.well-known/oauth-protected-resource",
            {
                "resource": "https://mcp.slack.com",
                "authorization_servers": ["https://mcp.slack.com"],
                "bearer_methods_supported": ["header", "form"],
                "scopes_supported": ["channels:history", "chat:write"],
                "resource_name": "Slack API",
            },
            {
                "issuer": "https://mcp.slack.com",
                "authorization_endpoint": "https://slack.com/oauth/v2_user/authorize",
                "token_endpoint": "https://slack.com/api/oauth.v2.user.access",
                "response_types_supported": ["code"],
                "token_endpoint_auth_methods_supported": ["client_secret_post"],
                "code_challenge_methods_supported": ["S256"],
            },
            id="slack",
        ),
    ],
)
def test_sign_in_accepts_an_issuer_that_matches_exactly(
    server_url: str,
    resource_metadata_url: str,
    resource_metadata: dict[str, Any],
    metadata: dict[str, Any],
) -> None:
    authorization_url = _sign_in(
        server_url, resource_metadata_url, resource_metadata, metadata
    )

    assert authorization_url.startswith(f"{metadata['authorization_endpoint']}?")


@pytest.mark.parametrize(
    ("authorization_server", "issuer"),
    [
        ("https://auth.example.com/tenant/", "https://auth.example.com/tenant"),
        ("https://auth.example.com/tenant", "https://auth.example.com/tenant/"),
        ("https://auth.example.com/", "https://other.example.com"),
        ("https://auth.example.com", "https://auth.example.com:8443"),
    ],
)
def test_sign_in_rejects_an_issuer_of_another_server(
    authorization_server: str, issuer: str
) -> None:
    async def persist_handoff(_request: Any, _context: Any) -> None:
        raise AssertionError("the sign-in must stop before the browser handoff")

    provider = _provider(
        _MemoryTokenStorage(), authorization_request_handler=persist_handoff
    )
    transport = _metadata_server(
        "https://mcp.example.com/mcp",
        "https://mcp.example.com/.well-known/oauth-protected-resource/mcp",
        {
            "resource": "https://mcp.example.com/mcp",
            "authorization_servers": [authorization_server],
        },
        {
            "issuer": issuer,
            "authorization_endpoint": _AUTHORIZATION_URL,
            "token_endpoint": _TOKEN_URL,
        },
    )

    async def run() -> None:
        async with httpx2.AsyncClient(auth=provider, transport=transport) as client:
            await client.get("https://mcp.example.com/mcp")

    with pytest.raises(OAuthFlowError, match="issuer mismatch"):
        asyncio.run(run())
