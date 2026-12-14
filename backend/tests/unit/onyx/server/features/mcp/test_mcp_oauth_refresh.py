"""Regression coverage for MCP OAuth refresh: SSE can't use the SDK's
httpx.Auth refresh (open stream), so refresh_mcp_oauth_token_if_expired drives
OAuthClientProvider's refresh step directly instead; STREAMABLE_HTTP calls
refresh inside OnyxOAuthClientProvider.async_auth_flow, single-flighted on the
same cache lock.

Exercises the real OAuthClientProvider/OAuthContext/OnyxTokenStorage code —
client-auth-method branching, endpoint resolution, persistence — mocking only
the DB layer and the outbound network call.
"""

import asyncio
import base64
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import parse_qs, urlencode

import httpx
import pytest

import onyx.server.features.mcp.oauth as mcp_oauth
from onyx.cache.interface import CacheLockAcquisitionError
from onyx.db.enums import MCPOAuthProviderMode, MCPTransport
from onyx.db.models import MCPServer as DbMCPServer
from onyx.server.features.mcp.models import MCPOAuthKeys
from onyx.server.features.mcp.oauth import (
    make_oauth_provider,
    refresh_mcp_oauth_token_if_expired,
)

_TOKEN_ENDPOINT = "https://gitlab.example.com/oauth/token"
_REDIRECT_URI = "https://onyx.example.com/mcp/oauth/callback"


def _server_stub(transport: MCPTransport = MCPTransport.SSE) -> DbMCPServer:
    # AUTO_DISCOVERY: token endpoint comes from persisted METADATA, matching
    # real DCR-registered servers (KNOWN_PROVIDER never negotiates
    # client_secret_basic — see _build_oauth_admin_config_data).
    return cast(
        DbMCPServer,
        SimpleNamespace(
            id=1,
            name="gitlab",
            server_url="https://mcp.gitlab.example.com",
            transport=transport,
            oauth_provider_mode=MCPOAuthProviderMode.AUTO_DISCOVERY,
            oauth_cimd_enabled=True,
            oauth_authorization_endpoint=None,
            oauth_token_endpoint=None,
        ),
    )


class _FakeDbSession:
    def __enter__(self) -> "_FakeDbSession":
        return self

    def __exit__(self, *_exc: Any) -> None:
        return None


class _FakeAsyncHttpClient:
    """Captures the refresh httpx.Request and returns a canned response."""

    def __init__(self, response: httpx.Response, captured: dict[str, Any]):
        self._response = response
        self._captured = captured

    async def __aenter__(self) -> "_FakeAsyncHttpClient":
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        return None

    async def send(self, request: httpx.Request) -> httpx.Response:
        self._captured["sent_request"] = request
        return self._response


@contextmanager
def _noop_shared_lock(*_args: Any, **_kwargs: Any) -> Iterator[None]:
    """Stand-in for the real shared cache lock so these stay pure unit tests (no
    live Redis/Postgres). Single-flight coordination is covered elsewhere."""
    yield


@asynccontextmanager
async def _noop_async_shared_lock(*_args: Any, **_kwargs: Any) -> AsyncIterator[None]:
    yield


def _install_mocks(
    monkeypatch: pytest.MonkeyPatch,
    config_data: dict[str, Any],
    *,
    response: httpx.Response | None,
) -> dict[str, Any]:
    """Patch the DB layer OnyxTokenStorage uses and the outbound network call;
    the real OAuthClientProvider/OAuthContext/OnyxTokenStorage code runs
    untouched. Returns a dict capturing the outbound request + persisted config.
    """
    captured: dict[str, Any] = {}

    # Keep this a true unit test: no live cache backend for the single-flight lock.
    monkeypatch.setattr(mcp_oauth, "cache_shared_lock", _noop_shared_lock)
    monkeypatch.setattr(mcp_oauth, "async_cache_shared_lock", _noop_async_shared_lock)
    monkeypatch.setattr(
        mcp_oauth, "get_session_with_current_tenant", lambda: _FakeDbSession()
    )
    monkeypatch.setattr(
        mcp_oauth,
        "get_connection_config_by_id",
        lambda config_id, _db_session, **_kwargs: SimpleNamespace(id=config_id),
    )
    # extract_connection_data returns the same dict the SDK storage mutates.
    monkeypatch.setattr(
        mcp_oauth,
        "extract_connection_data",
        lambda _config, _apply_mask=False: config_data,
    )

    def _fake_update(config_id: int, _db_session: Any, data: Any = None) -> Any:
        captured["updated_config_data"] = data
        return SimpleNamespace(id=config_id)

    monkeypatch.setattr(mcp_oauth, "update_connection_config", _fake_update)

    fake_client = _FakeAsyncHttpClient(response or httpx.Response(400), captured)
    monkeypatch.setattr(
        mcp_oauth,
        "mcp_ssrf_httpx_client_factory",
        lambda **_kwargs: fake_client,
    )
    return captured


def _token_response(**overrides: Any) -> httpx.Response:
    payload: dict[str, Any] = {
        "access_token": "NEW",
        "token_type": "Bearer",
        "expires_in": 7200,
        "refresh_token": "REFRESH_2",
    }
    payload.update(overrides)
    return httpx.Response(200, json=payload)


def _form_token_response(
    *,
    content_type: str | None = "application/x-www-form-urlencoded; charset=utf-8",
    **overrides: Any,
) -> httpx.Response:
    payload: dict[str, Any] = {
        "access_token": "NEW",
        "token_type": "bearer",
        "expires_in": 7200,
        "refresh_token": "REFRESH_2",
    }
    payload.update(overrides)
    headers = {} if content_type is None else {"content-type": content_type}
    return httpx.Response(200, content=urlencode(payload).encode(), headers=headers)


def test_refreshes_expired_token_with_client_secret_post(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_data: dict[str, Any] = {
        "headers": {"Authorization": "Bearer OLD"},
        MCPOAuthKeys.TOKENS.value: {
            "access_token": "OLD",
            "token_type": "Bearer",
            "expires_in": 7200,
            "refresh_token": "REFRESH_1",
        },
        MCPOAuthKeys.TOKEN_EXPIRES_AT.value: time.time() - 60,  # expired
        MCPOAuthKeys.CLIENT_INFO.value: {
            "client_id": "cid",
            "client_secret": "csecret",
            "redirect_uris": [_REDIRECT_URI],
            "token_endpoint_auth_method": "client_secret_post",
        },
        MCPOAuthKeys.METADATA.value: {
            "issuer": "https://gitlab.example.com",
            "authorization_endpoint": "https://gitlab.example.com/oauth/authorize",
            "token_endpoint": _TOKEN_ENDPOINT,
        },
    }
    captured = _install_mocks(monkeypatch, config_data, response=_token_response())

    header = refresh_mcp_oauth_token_if_expired(_server_stub(), 42)

    assert header == "Bearer NEW"
    sent_request = captured["sent_request"]
    assert str(sent_request.url) == _TOKEN_ENDPOINT
    body = parse_qs(sent_request.content.decode())
    assert body == {
        "grant_type": ["refresh_token"],
        "refresh_token": ["REFRESH_1"],
        "client_id": ["cid"],
        "client_secret": ["csecret"],
    }
    assert "Authorization" not in sent_request.headers
    # Persisted via the real OnyxTokenStorage.set_tokens.
    persisted = captured["updated_config_data"]
    assert persisted[MCPOAuthKeys.TOKENS.value]["access_token"] == "NEW"
    assert persisted[MCPOAuthKeys.TOKENS.value]["refresh_token"] == "REFRESH_2"
    assert persisted["headers"]["Authorization"] == "Bearer NEW"
    assert persisted[MCPOAuthKeys.TOKEN_EXPIRES_AT.value] > time.time()


def test_late_refresh_cannot_overwrite_a_concurrent_reauthentication(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_data: dict[str, Any] = {
        "headers": {"Authorization": "Bearer OLD"},
        MCPOAuthKeys.TOKENS.value: {
            "access_token": "OLD",
            "token_type": "Bearer",
            "refresh_token": "REFRESH_1",
        },
        MCPOAuthKeys.TOKEN_EXPIRES_AT.value: time.time() - 60,
        MCPOAuthKeys.CLIENT_INFO.value: {
            "client_id": "cid",
            "client_secret": "csecret",
            "redirect_uris": [_REDIRECT_URI],
            "token_endpoint_auth_method": "client_secret_post",
        },
        MCPOAuthKeys.METADATA.value: {
            "issuer": "https://gitlab.example.com",
            "authorization_endpoint": "https://gitlab.example.com/oauth/authorize",
            "token_endpoint": _TOKEN_ENDPOINT,
        },
    }
    captured = _install_mocks(
        monkeypatch,
        config_data,
        response=_token_response(
            access_token="LATE_REFRESH",
            refresh_token="REFRESH_2",
        ),
    )

    class ConcurrentReauthenticationClient(_FakeAsyncHttpClient):
        async def send(self, request: httpx.Request) -> httpx.Response:
            config_data[MCPOAuthKeys.TOKENS.value] = {
                "access_token": "REAUTH",
                "token_type": "Bearer",
                "refresh_token": "REAUTH_REFRESH",
            }
            config_data[MCPOAuthKeys.TOKEN_EXPIRES_AT.value] = time.time() + 3600
            config_data["headers"] = {"Authorization": "Bearer REAUTH"}
            return await super().send(request)

    monkeypatch.setattr(
        mcp_oauth,
        "mcp_ssrf_httpx_client_factory",
        lambda **_kwargs: ConcurrentReauthenticationClient(
            _token_response(
                access_token="LATE_REFRESH",
                refresh_token="REFRESH_2",
            ),
            captured,
        ),
    )

    header = refresh_mcp_oauth_token_if_expired(_server_stub(), 42)

    assert header == "Bearer REAUTH"
    assert "updated_config_data" not in captured
    assert config_data[MCPOAuthKeys.TOKENS.value]["access_token"] == "REAUTH"


@pytest.mark.parametrize(
    "content_type",
    ["application/x-www-form-urlencoded; charset=utf-8", None, "application/json"],
)
def test_refreshes_form_encoded_token_response_with_rotated_refresh_token(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    content_type: str | None,
) -> None:
    config_data: dict[str, Any] = {
        "headers": {"Authorization": "Bearer OLD"},
        MCPOAuthKeys.TOKENS.value: {
            "access_token": "OLD",
            "token_type": "Bearer",
            "expires_in": 7200,
            "refresh_token": "REFRESH_1",
        },
        MCPOAuthKeys.TOKEN_EXPIRES_AT.value: time.time() - 60,
        MCPOAuthKeys.CLIENT_INFO.value: {
            "client_id": "cid",
            "client_secret": "csecret",
            "redirect_uris": [_REDIRECT_URI],
            "token_endpoint_auth_method": "client_secret_post",
        },
        MCPOAuthKeys.METADATA.value: {
            "issuer": "https://gitlab.example.com",
            "authorization_endpoint": "https://gitlab.example.com/oauth/authorize",
            "token_endpoint": _TOKEN_ENDPOINT,
        },
    }
    captured = _install_mocks(
        monkeypatch,
        config_data,
        response=_form_token_response(content_type=content_type),
    )

    header = refresh_mcp_oauth_token_if_expired(_server_stub(), 42)

    assert header == "Bearer NEW"
    persisted = captured["updated_config_data"]
    assert persisted[MCPOAuthKeys.TOKENS.value]["access_token"] == "NEW"
    assert persisted[MCPOAuthKeys.TOKENS.value]["refresh_token"] == "REFRESH_2"
    assert persisted["headers"]["Authorization"] == "Bearer NEW"
    assert persisted[MCPOAuthKeys.TOKEN_EXPIRES_AT.value] > time.time()
    assert any(
        record.getMessage() == "mcp_oauth.refresh.succeeded"
        for record in caplog.records
    )
    assert any(
        record.getMessage() == "mcp_oauth.refresh.persisted"
        for record in caplog.records
    )


def test_refresh_uses_basic_auth_for_client_secret_basic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DCR can negotiate `client_secret_basic` (`_build_oauth_admin_config_data_for_update`);
    IdPs that require it reject a body-embedded secret. Exercises the real
    `OAuthContext.prepare_token_auth`, not a hand-rolled copy."""
    config_data: dict[str, Any] = {
        "headers": {"Authorization": "Bearer OLD"},
        MCPOAuthKeys.TOKENS.value: {
            "access_token": "OLD",
            "token_type": "Bearer",
            "expires_in": 3600,
            "refresh_token": "REFRESH_1",
        },
        MCPOAuthKeys.TOKEN_EXPIRES_AT.value: time.time() - 60,
        MCPOAuthKeys.CLIENT_INFO.value: {
            "client_id": "cid",
            "client_secret": "csecret",
            "redirect_uris": [_REDIRECT_URI],
            "token_endpoint_auth_method": "client_secret_basic",
        },
        MCPOAuthKeys.METADATA.value: {
            "issuer": "https://gitlab.example.com",
            "authorization_endpoint": "https://gitlab.example.com/oauth/authorize",
            "token_endpoint": _TOKEN_ENDPOINT,
        },
    }
    captured = _install_mocks(monkeypatch, config_data, response=_token_response())

    header = refresh_mcp_oauth_token_if_expired(_server_stub(), 42)

    assert header == "Bearer NEW"
    sent_request = captured["sent_request"]
    # client_secret must NOT be in the body, and Basic auth header must be set.
    body = parse_qs(sent_request.content.decode())
    assert body == {
        "grant_type": ["refresh_token"],
        "refresh_token": ["REFRESH_1"],
        "client_id": ["cid"],
    }
    assert sent_request.headers["Authorization"] == "Basic Y2lkOmNzZWNyZXQ="


def _client_auth_config(
    *,
    setup_mode: str | None,
    client_secret: str | None,
    token_endpoint_auth_method: str,
    auth_methods_supported: list[str] | None,
) -> dict[str, Any]:
    metadata: dict[str, Any] = {
        "issuer": "https://gitlab.example.com",
        "authorization_endpoint": "https://gitlab.example.com/oauth/authorize",
        "token_endpoint": _TOKEN_ENDPOINT,
    }
    if auth_methods_supported is not None:
        metadata["token_endpoint_auth_methods_supported"] = auth_methods_supported
    config: dict[str, Any] = {
        "headers": {"Authorization": "Bearer OLD"},
        MCPOAuthKeys.TOKENS.value: {
            "access_token": "OLD",
            "token_type": "Bearer",
            "refresh_token": "REFRESH_1",
        },
        MCPOAuthKeys.TOKEN_EXPIRES_AT.value: time.time() - 60,
        MCPOAuthKeys.CLIENT_INFO.value: {
            "client_id": "c id",
            "client_secret": client_secret,
            "redirect_uris": [_REDIRECT_URI],
            "token_endpoint_auth_method": token_endpoint_auth_method,
        },
        MCPOAuthKeys.METADATA.value: metadata,
    }
    if setup_mode is not None:
        config["oauth_setup_mode"] = setup_mode
    return config


@pytest.mark.parametrize("setup_mode", ["own_client", None])
def test_stored_entered_client_refreshes_with_basic_when_server_requires_it(
    monkeypatch: pytest.MonkeyPatch,
    setup_mode: str | None,
) -> None:
    config_data = _client_auth_config(
        setup_mode=setup_mode,
        client_secret="s:e/c",
        token_endpoint_auth_method="client_secret_post",
        auth_methods_supported=["client_secret_basic"],
    )
    captured = _install_mocks(monkeypatch, config_data, response=_token_response())

    header = refresh_mcp_oauth_token_if_expired(_server_stub(), 42)

    assert header == "Bearer NEW"
    sent_request = captured["sent_request"]
    assert parse_qs(sent_request.content.decode()) == {
        "grant_type": ["refresh_token"],
        "refresh_token": ["REFRESH_1"],
        "client_id": ["c id"],
    }
    expected_credentials = base64.b64encode(b"c%20id:s%3Ae%2Fc").decode()
    assert sent_request.headers["Authorization"] == f"Basic {expected_credentials}"
    assert (
        captured["updated_config_data"][MCPOAuthKeys.CLIENT_INFO.value][
            "token_endpoint_auth_method"
        ]
        == "client_secret_post"
    )


@pytest.mark.parametrize(
    ("setup_mode", "auth_methods_supported"),
    [
        ("own_client", ["client_secret_post"]),
        ("own_client", ["client_secret_basic", "client_secret_post"]),
        ("own_client", None),
        ("automatic", ["client_secret_basic"]),
    ],
)
def test_refresh_sends_secret_in_body_unless_entered_client_needs_basic(
    monkeypatch: pytest.MonkeyPatch,
    setup_mode: str,
    auth_methods_supported: list[str] | None,
) -> None:
    config_data = _client_auth_config(
        setup_mode=setup_mode,
        client_secret="csecret",
        token_endpoint_auth_method="client_secret_post",
        auth_methods_supported=auth_methods_supported,
    )
    captured = _install_mocks(monkeypatch, config_data, response=_token_response())

    header = refresh_mcp_oauth_token_if_expired(_server_stub(), 42)

    assert header == "Bearer NEW"
    sent_request = captured["sent_request"]
    assert parse_qs(sent_request.content.decode()) == {
        "grant_type": ["refresh_token"],
        "refresh_token": ["REFRESH_1"],
        "client_id": ["c id"],
        "client_secret": ["csecret"],
    }
    assert "Authorization" not in sent_request.headers


def test_shared_entered_client_refreshes_with_basic_when_server_requires_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shared_config_data = _client_auth_config(
        setup_mode="own_client",
        client_secret="csecret",
        token_endpoint_auth_method="client_secret_post",
        auth_methods_supported=["client_secret_basic"],
    )
    user_config_data = {
        key: value
        for key, value in shared_config_data.items()
        if key not in (MCPOAuthKeys.CLIENT_INFO.value, "oauth_setup_mode")
    }
    configs = {42: user_config_data, 7: shared_config_data}
    captured = _install_mocks(monkeypatch, user_config_data, response=_token_response())
    monkeypatch.setattr(
        mcp_oauth,
        "extract_connection_data",
        lambda config, _apply_mask=False: configs[config.id],
    )

    provider = make_oauth_provider(_server_stub(), 42, 7)
    tokens = asyncio.run(provider.refresh_access_token_if_expired())

    assert tokens is not None
    assert tokens.access_token == "NEW"
    sent_request = captured["sent_request"]
    assert parse_qs(sent_request.content.decode()) == {
        "grant_type": ["refresh_token"],
        "refresh_token": ["REFRESH_1"],
        "client_id": ["c id"],
    }
    expected_credentials = base64.b64encode(b"c%20id:csecret").decode()
    assert sent_request.headers["Authorization"] == f"Basic {expected_credentials}"


def test_public_entered_client_refresh_sends_no_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_data = _client_auth_config(
        setup_mode="own_client",
        client_secret=None,
        token_endpoint_auth_method="none",
        auth_methods_supported=["client_secret_basic"],
    )
    captured = _install_mocks(monkeypatch, config_data, response=_token_response())

    header = refresh_mcp_oauth_token_if_expired(_server_stub(), 42)

    assert header == "Bearer NEW"
    sent_request = captured["sent_request"]
    assert parse_qs(sent_request.content.decode()) == {
        "grant_type": ["refresh_token"],
        "refresh_token": ["REFRESH_1"],
        "client_id": ["c id"],
    }
    assert "Authorization" not in sent_request.headers


def test_no_refresh_when_token_still_valid(monkeypatch: pytest.MonkeyPatch) -> None:
    config_data: dict[str, Any] = {
        "headers": {"Authorization": "Bearer OLD"},
        MCPOAuthKeys.TOKENS.value: {
            "access_token": "OLD",
            "token_type": "Bearer",
            "expires_in": 7200,
            "refresh_token": "REFRESH_1",
        },
        MCPOAuthKeys.TOKEN_EXPIRES_AT.value: time.time() + 3600,  # still valid
        MCPOAuthKeys.CLIENT_INFO.value: {
            "client_id": "cid",
            "redirect_uris": [_REDIRECT_URI],
        },
    }
    captured = _install_mocks(monkeypatch, config_data, response=None)

    header = refresh_mcp_oauth_token_if_expired(_server_stub(), 42)

    # No network call is made, but the currently-persisted header is still
    # handed back (it may reflect a concurrent refresh from another call).
    assert header == "Bearer OLD"
    assert "sent_request" not in captured


def test_no_refresh_without_refresh_token(monkeypatch: pytest.MonkeyPatch) -> None:
    config_data: dict[str, Any] = {
        "headers": {"Authorization": "Bearer OLD"},
        MCPOAuthKeys.TOKENS.value: {"access_token": "OLD", "token_type": "Bearer"},
        MCPOAuthKeys.TOKEN_EXPIRES_AT.value: time.time() - 60,
        MCPOAuthKeys.CLIENT_INFO.value: {
            "client_id": "cid",
            "redirect_uris": [_REDIRECT_URI],
        },
    }
    captured = _install_mocks(monkeypatch, config_data, response=None)

    header = refresh_mcp_oauth_token_if_expired(_server_stub(), 42)

    assert header is None
    assert "sent_request" not in captured


def test_no_refresh_without_client_info(monkeypatch: pytest.MonkeyPatch) -> None:
    config_data: dict[str, Any] = {
        "headers": {"Authorization": "Bearer OLD"},
        MCPOAuthKeys.TOKENS.value: {
            "access_token": "OLD",
            "token_type": "Bearer",
            "refresh_token": "REFRESH_1",
        },
        MCPOAuthKeys.TOKEN_EXPIRES_AT.value: time.time() - 60,
    }
    captured = _install_mocks(monkeypatch, config_data, response=None)

    header = refresh_mcp_oauth_token_if_expired(_server_stub(), 42)

    assert header is None
    assert "sent_request" not in captured


def test_no_refresh_without_persisted_expiry(monkeypatch: pytest.MonkeyPatch) -> None:
    """No persisted `token_expires_at` reads as valid per `is_token_valid()` —
    left to manual reconnect rather than refreshed every call."""
    config_data: dict[str, Any] = {
        "headers": {"Authorization": "Bearer OLD"},
        MCPOAuthKeys.TOKENS.value: {
            "access_token": "OLD",
            "token_type": "Bearer",
            "refresh_token": "REFRESH_1",
        },
        MCPOAuthKeys.CLIENT_INFO.value: {
            "client_id": "cid",
            "redirect_uris": [_REDIRECT_URI],
        },
    }
    captured = _install_mocks(monkeypatch, config_data, response=None)

    header = refresh_mcp_oauth_token_if_expired(_server_stub(), 42)

    assert header == "Bearer OLD"
    assert "sent_request" not in captured


def test_refresh_persists_via_real_onyx_token_storage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OAuth refresh replaces Authorization without dropping custom headers."""
    config_data: dict[str, Any] = {
        "headers": {"Authorization": "Bearer OLD", "X-Custom": "static-value"},
        MCPOAuthKeys.TOKENS.value: {
            "access_token": "OLD",
            "token_type": "Bearer",
            "expires_in": 3600,
            "refresh_token": "REFRESH_1",
        },
        MCPOAuthKeys.TOKEN_EXPIRES_AT.value: time.time() - 60,
        MCPOAuthKeys.CLIENT_INFO.value: {
            "client_id": "cid",
            "redirect_uris": [_REDIRECT_URI],
        },
        MCPOAuthKeys.METADATA.value: {
            "issuer": "https://gitlab.example.com",
            "authorization_endpoint": "https://gitlab.example.com/oauth/authorize",
            "token_endpoint": _TOKEN_ENDPOINT,
        },
    }
    _install_mocks(monkeypatch, config_data, response=_token_response())

    header = refresh_mcp_oauth_token_if_expired(_server_stub(), 42)

    assert header == "Bearer NEW"
    assert config_data["headers"] == {
        "Authorization": "Bearer NEW",
        "X-Custom": "static-value",
    }


def test_refresh_failure_is_non_fatal_to_caller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-200 refresh response raises, and the caller (MCPTool.run) is
    expected to treat that as non-fatal and fall back to the stored token."""
    config_data: dict[str, Any] = {
        "headers": {"Authorization": "Bearer OLD"},
        MCPOAuthKeys.TOKENS.value: {
            "access_token": "OLD",
            "token_type": "Bearer",
            "expires_in": 3600,
            "refresh_token": "REFRESH_1",
        },
        MCPOAuthKeys.TOKEN_EXPIRES_AT.value: time.time() - 60,
        MCPOAuthKeys.CLIENT_INFO.value: {
            "client_id": "cid",
            "redirect_uris": [_REDIRECT_URI],
        },
        MCPOAuthKeys.METADATA.value: {
            "issuer": "https://gitlab.example.com",
            "authorization_endpoint": "https://gitlab.example.com/oauth/authorize",
            "token_endpoint": _TOKEN_ENDPOINT,
        },
    }
    _install_mocks(monkeypatch, config_data, response=httpx.Response(401))

    with pytest.raises(RuntimeError):
        refresh_mcp_oauth_token_if_expired(_server_stub(), 42)


def test_form_encoded_refresh_error_is_logged_without_secrets(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    config_data: dict[str, Any] = {
        "headers": {"Authorization": "Bearer OLD"},
        MCPOAuthKeys.TOKENS.value: {
            "access_token": "OLD_ACCESS_TOKEN",
            "token_type": "Bearer",
            "expires_in": 3600,
            "refresh_token": "ROTATING_REFRESH_TOKEN",
        },
        MCPOAuthKeys.TOKEN_EXPIRES_AT.value: time.time() - 60,
        MCPOAuthKeys.CLIENT_INFO.value: {
            "client_id": "cid",
            "client_secret": "csecret",
            "redirect_uris": [_REDIRECT_URI],
            "token_endpoint_auth_method": "client_secret_post",
        },
        MCPOAuthKeys.METADATA.value: {
            "issuer": "https://github.example.com",
            "authorization_endpoint": "https://github.example.com/oauth/authorize",
            "token_endpoint": "https://github.example.com/oauth/token",
        },
    }
    response = httpx.Response(
        400,
        content=b"error=bad_refresh_token&error_description=refresh+token+expired",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    _install_mocks(monkeypatch, config_data, response=response)

    with pytest.raises(RuntimeError):
        refresh_mcp_oauth_token_if_expired(_server_stub(), 42)

    failed_record = next(
        record
        for record in caplog.records
        if record.getMessage() == "mcp_oauth.refresh.failed"
    )
    started_record = next(
        record
        for record in caplog.records
        if record.getMessage() == "mcp_oauth.refresh.started"
    )
    assert getattr(failed_record, "oauth_error") == "bad_refresh_token"  # noqa: B009  # ods: ignore[getattr]
    assert (
        getattr(failed_record, "response_content_type")  # noqa: B009  # ods: ignore[getattr]
        == "application/x-www-form-urlencoded"
    )
    assert getattr(failed_record, "response_body_format") == "form"  # noqa: B009  # ods: ignore[getattr]
    assert getattr(failed_record, "refresh_attempt_id") == getattr(  # noqa: B009  # ods: ignore[getattr]
        started_record,
        "refresh_attempt_id",  # noqa: B009
    )
    assert "OLD_ACCESS_TOKEN" not in caplog.text
    assert "ROTATING_REFRESH_TOKEN" not in caplog.text
    assert "csecret" not in caplog.text


@pytest.mark.parametrize(
    ("expiry_offset_s", "expected_header"),
    [
        (3600, "Bearer PERSISTED"),
        (-60, None),
    ],
)
def test_lock_contention_returns_persisted_header_or_none(
    monkeypatch: pytest.MonkeyPatch,
    expiry_offset_s: float,
    expected_header: str | None,
) -> None:
    """On lock contention we skip our own refresh and hand back whatever is
    persisted: the winner's fresh header if it has written one, else None when
    the stored token is still expired. Never a network call."""
    config_data: dict[str, Any] = {
        "headers": {"Authorization": "Bearer PERSISTED"},
        MCPOAuthKeys.TOKENS.value: {
            "access_token": "PERSISTED",
            "token_type": "Bearer",
            "expires_in": 7200,
            "refresh_token": "REFRESH_2",
        },
        MCPOAuthKeys.TOKEN_EXPIRES_AT.value: time.time() + expiry_offset_s,
        MCPOAuthKeys.CLIENT_INFO.value: {
            "client_id": "cid",
            "redirect_uris": [_REDIRECT_URI],
        },
    }
    captured = _install_mocks(monkeypatch, config_data, response=_token_response())

    @contextmanager
    def _contended_lock(*_args: Any, **_kwargs: Any) -> Iterator[None]:
        raise CacheLockAcquisitionError("held by a concurrent refresher")
        yield  # pragma: no cover — unreachable, satisfies the generator contract

    monkeypatch.setattr(mcp_oauth, "cache_shared_lock", _contended_lock)

    header = refresh_mcp_oauth_token_if_expired(_server_stub(), 42)

    assert header == expected_header
    assert "sent_request" not in captured


def _expired_grant_config() -> dict[str, Any]:
    return {
        "headers": {"Authorization": "Bearer OLD"},
        MCPOAuthKeys.TOKENS.value: {
            "access_token": "OLD",
            "token_type": "Bearer",
            "refresh_token": "REFRESH_1",
        },
        MCPOAuthKeys.TOKEN_EXPIRES_AT.value: time.time() - 60,
        MCPOAuthKeys.CLIENT_INFO.value: {
            "client_id": "cid",
            "redirect_uris": [_REDIRECT_URI],
        },
        MCPOAuthKeys.METADATA.value: {
            "issuer": "https://gitlab.example.com",
            "authorization_endpoint": "https://gitlab.example.com/oauth/authorize",
            "token_endpoint": _TOKEN_ENDPOINT,
        },
    }


def test_sdk_auth_flow_single_flights_refresh_across_concurrent_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """STREAMABLE_HTTP path: each tool call builds its own provider, so the
    SDK's per-context lock can't serialize their refreshes. Two concurrent
    async_auth_flows must share one refresh under cache_shared_lock — the
    loser re-reads the winner's grant instead of re-redeeming a single-use
    (rotating) refresh token, which providers like Snowflake reject with
    invalid_grant. Each flow runs on its own thread/event loop, matching
    production (run_async_sync_no_cancel per tool call)."""
    config_data = _expired_grant_config()
    thread_lock = threading.Lock()

    @asynccontextmanager
    async def _serializing_lock(*_args: Any, **_kwargs: Any) -> AsyncIterator[None]:
        acquired = thread_lock.acquire(timeout=10)
        if not acquired:
            raise CacheLockAcquisitionError("held by a concurrent refresher")
        try:
            yield
        finally:
            thread_lock.release()

    _install_mocks(monkeypatch, config_data, response=None)
    monkeypatch.setattr(mcp_oauth, "async_cache_shared_lock", _serializing_lock)

    refresh_posts: list[httpx.Request] = []
    authorized_requests: list[str | None] = []

    def handle_request(request: httpx.Request) -> httpx.Response:
        body = parse_qs(request.content.decode()) if request.content else {}
        if body.get("grant_type") == ["refresh_token"]:
            refresh_posts.append(request)
            if body["refresh_token"] != ["REFRESH_1"] or len(refresh_posts) > 1:
                return httpx.Response(
                    400, json={"error": "invalid_grant"}, request=request
                )
            time.sleep(0.05)  # hold the window so the loser arrives mid-refresh
            return httpx.Response(
                200,
                json={
                    "access_token": "NEW",
                    "token_type": "Bearer",
                    "expires_in": 7200,
                    "refresh_token": "REFRESH_2",
                },
                request=request,
            )
        authorized_requests.append(request.headers.get("Authorization"))
        return httpx.Response(200, json={"ok": True}, request=request)

    errors: list[BaseException | None] = [None, None]

    def run_flow(index: int) -> None:
        provider = make_oauth_provider(
            _server_stub(MCPTransport.STREAMABLE_HTTP), 42, None
        )

        async def run() -> None:
            async with httpx.AsyncClient(
                auth=provider,
                transport=httpx.MockTransport(handle_request),
            ) as client:
                await client.post("https://mcp.gitlab.example.com/mcp")

        try:
            asyncio.run(run())
        except BaseException as error:  # noqa: BLE001
            errors[index] = error

    threads = [threading.Thread(target=run_flow, args=(index,)) for index in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == [None, None]
    assert len(refresh_posts) == 1
    assert authorized_requests and all(
        header == "Bearer NEW" for header in authorized_requests
    )
    assert config_data[MCPOAuthKeys.TOKENS.value]["refresh_token"] == "REFRESH_2"
    assert config_data["headers"]["Authorization"] == "Bearer NEW"


def test_sdk_auth_flow_rechecks_grant_inside_the_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After a prior refresh lands, a later call's flow must not refresh again:
    inside the lock it re-reads the stored grant, sees a valid token, and only
    sends the original request."""
    config_data = _expired_grant_config()
    _install_mocks(monkeypatch, config_data, response=None)

    refresh_posts: list[httpx.Request] = []

    def handle_request(request: httpx.Request) -> httpx.Response:
        body = parse_qs(request.content.decode()) if request.content else {}
        if body.get("grant_type") == ["refresh_token"]:
            refresh_posts.append(request)
            return _token_response()
        return httpx.Response(200, json={"ok": True}, request=request)

    provider = make_oauth_provider(_server_stub(MCPTransport.STREAMABLE_HTTP), 42, None)

    async def run() -> None:
        async with httpx.AsyncClient(
            auth=provider,
            transport=httpx.MockTransport(handle_request),
        ) as client:
            await client.post("https://mcp.gitlab.example.com/mcp")

    asyncio.run(run())
    assert len(refresh_posts) == 1
    assert config_data["headers"]["Authorization"] == "Bearer NEW"

    asyncio.run(run())
    assert len(refresh_posts) == 1


def test_sdk_auth_flow_contention_on_one_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """oauth_flow probes run on the shared app event loop, so a waiter must not
    block that loop while the holder's refresh is in flight — a synchronous
    blocking acquire would stall the holder too and deadlock until timeout.
    Two concurrent flows on ONE loop must still single-flight the refresh."""
    config_data = _expired_grant_config()
    lock_held = False
    lock_released = asyncio.Event()
    lock_released.set()

    @asynccontextmanager
    async def _serializing_lock(*_args: Any, **_kwargs: Any) -> AsyncIterator[None]:
        nonlocal lock_held
        await lock_released.wait()
        lock_held = True
        lock_released.clear()
        try:
            yield
        finally:
            lock_held = False
            lock_released.set()

    _install_mocks(monkeypatch, config_data, response=None)
    monkeypatch.setattr(mcp_oauth, "async_cache_shared_lock", _serializing_lock)

    refresh_posts: list[httpx.Request] = []

    def handle_request(request: httpx.Request) -> httpx.Response:
        body = parse_qs(request.content.decode()) if request.content else {}
        if body.get("grant_type") == ["refresh_token"]:
            refresh_posts.append(request)
            if body["refresh_token"] != ["REFRESH_1"] or len(refresh_posts) > 1:
                return httpx.Response(
                    400, json={"error": "invalid_grant"}, request=request
                )
            return _token_response()
        return httpx.Response(200, json={"ok": True}, request=request)

    async def run() -> list[httpx.Response]:
        async def flow() -> httpx.Response:
            provider = make_oauth_provider(
                _server_stub(MCPTransport.STREAMABLE_HTTP), 42, None
            )
            async with httpx.AsyncClient(
                auth=provider,
                transport=httpx.MockTransport(handle_request),
            ) as client:
                return await client.post("https://mcp.gitlab.example.com/mcp")

        return list(await asyncio.gather(flow(), flow()))

    responses = asyncio.run(run())

    assert all(response.status_code == 200 for response in responses)
    assert len(refresh_posts) == 1
    assert config_data[MCPOAuthKeys.TOKENS.value]["refresh_token"] == "REFRESH_2"
    assert config_data["headers"]["Authorization"] == "Bearer NEW"
