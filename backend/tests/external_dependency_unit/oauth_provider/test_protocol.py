import json
import secrets
import threading
from collections.abc import AsyncGenerator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock, Mock
from urllib.parse import SplitResult, parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from fastapi import Depends, FastAPI, Request
from fastapi_users.jwt import generate_jwt
from fastmcp.server.auth import cimd
from fastmcp.server.auth.ssrf import SSRFFetchError, SSRFFetchResponse
from mcp.shared.auth import OAuthClientInformationFull
from pydantic import AnyUrl
from redis.asyncio import Redis
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from onyx.auth.permissions import require_permission, token_allows
from onyx.auth.pkce import generate_pkce_pair
from onyx.auth.users import (
    SingleTenantJWTStrategy,
    TenantAwareRedisStrategy,
    auth_backend,
    fastapi_users,
    get_redis_strategy,
)
from onyx.configs import app_configs
from onyx.configs.constants import FASTAPI_USERS_AUTH_COOKIE_NAME, AuthBackend
from onyx.db import oauth_provider as oauth_provider_db
from onyx.db.engine.async_sql_engine import reset_sqlalchemy_async_engine
from onyx.db.engine.sql_engine import get_catalog_session
from onyx.db.enums import Permission
from onyx.db.models import OAuthProviderClient, OAuthProviderGrant, User
from onyx.error_handling.exceptions import register_onyx_exception_handlers
from onyx.oauth_provider import auth as oauth_auth
from onyx.oauth_provider import config as oauth_config
from onyx.server.auth_check import check_router_auth
from onyx.server.oauth_provider import api as oauth_api
from onyx.server.oauth_provider import provider as oauth_provider
from onyx.server.oauth_provider.api import router as user_router
from onyx.server.oauth_provider.protocol import _METADATA_FETCH_FAILURES
from onyx.server.oauth_provider.protocol import router as protocol_router
from onyx.server.oauth_provider.provider import _cimd_fetcher
from onyx.utils.audit import (
    AuditAction,
    AuditOutcome,
    actor_from_user,
    emit_audit_event,
)
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.conftest import create_test_user, delete_test_user
from tests.external_dependency_unit.permission_grants import (
    delete_grant_group,
    grant_through_group,
)
from tests.utils.audit import events_for

pytestmark = [
    pytest.mark.asyncio(loop_scope="module"),
    pytest.mark.usefixtures("tenant_context"),
]
_ORIGIN = "http://localhost:3000"
_RESOURCE = f"{_ORIGIN}/mcp/"
_REDIRECT = "http://127.0.0.1:9876/callback"
_UNKNOWN_OAUTH_ACCESS_TOKEN = "onyx_oat_public." + "a" * 43
_UNKNOWN_OAUTH_REFRESH_TOKEN = "onyx_ort_tenant_does_not_exist." + "a" * 43


@pytest.fixture(params=[AuthBackend.REDIS])
def protocol_session_strategy(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> TenantAwareRedisStrategy | SingleTenantJWTStrategy:
    backend = request.param
    monkeypatch.setattr(app_configs, "AUTH_BACKEND", backend)
    if backend == AuthBackend.JWT:
        strategy = SingleTenantJWTStrategy(
            secret="mcp-protocol-jwt-test-secret-longer-than-32-bytes",
            lifetime_seconds=3600,
        )
        monkeypatch.setattr(oauth_api, "get_jwt_strategy", lambda: strategy)
        return strategy
    return get_redis_strategy()


@pytest_asyncio.fixture(loop_scope="module")
async def protocol_client(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    redis_client: Redis,
    protocol_session_strategy: TenantAwareRedisStrategy | SingleTenantJWTStrategy,
) -> AsyncGenerator[httpx.AsyncClient, None]:
    monkeypatch.setattr(app_configs, "WEB_DOMAIN", _ORIGIN)
    monkeypatch.setattr(
        oauth_config,
        "OAUTH_PROVIDER_SETTINGS",
        oauth_config.load_oauth_provider_settings(),
    )
    user = create_test_user(db_session, "mcp_protocol", assign_default_group=False)
    grant_group_id = grant_through_group(
        db_session,
        user,
        [Permission.BASIC_ACCESS, Permission.CREATE_USER_API_KEYS],
    ).id
    db_session.commit()
    app = FastAPI()
    register_onyx_exception_handlers(app)
    app.include_router(protocol_router)
    app.include_router(user_router)
    app.include_router(
        fastapi_users.get_refresh_router(auth_backend, requires_verification=False),
        prefix="/auth",
    )
    app.dependency_overrides[auth_backend.get_strategy] = lambda: (
        protocol_session_strategy
    )

    @app.post("/search")
    def search(
        user: User = Depends(require_permission(Permission.READ_SEARCH)),
    ) -> dict[str, str]:
        emit_audit_event(
            AuditAction.PERMISSION_DENIED,
            AuditOutcome.DENIED,
            actor=actor_from_user(user),
        )
        return {"user_id": str(user.id)}

    @app.post("/search/postgres-query")
    def postgres_query(
        request: Request,
        _: User = Depends(require_permission(Permission.READ_SEARCH)),
    ) -> dict[str, bool]:
        return {"read_chat": token_allows(request, Permission.READ_CHAT)}

    @app.post("/chat/send-chat-message")
    def send_chat_message(
        request: Request,
        _: User = Depends(require_permission(Permission.WRITE_CHAT)),
    ) -> dict[str, bool]:
        return {"basic": token_allows(request, Permission.BASIC_ACCESS)}

    @app.get("/unrelated")
    def unrelated(
        user: User = Depends(require_permission(Permission.READ_SEARCH)),
    ) -> dict[str, str]:
        return {"user_id": str(user.id)}

    check_router_auth(app)
    strategy = protocol_session_strategy
    session_token = await strategy.write_token(user)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app, client=(f"protocol-{uuid4().hex}", 1234)),
        base_url=_ORIGIN,
        cookies={FASTAPI_USERS_AUTH_COOKIE_NAME: session_token},
        headers={"X-Mcp-Test-Owner": str(user.id)},
    ) as client:
        try:
            yield client
        finally:
            await strategy.destroy_token(session_token, user)
            if isinstance(strategy, TenantAwareRedisStrategy):
                await redis_client.delete(f"{strategy.key_prefix}{session_token}")
            db_session.rollback()
            db_session.execute(
                delete(OAuthProviderGrant).where(OAuthProviderGrant.user_id == user.id)
            )
            delete_grant_group(db_session, grant_group_id)
            delete_test_user(db_session, user)
            db_session.commit()
            with get_catalog_session() as catalog:
                clients = catalog.scalars(
                    select(OAuthProviderClient).where(
                        OAuthProviderClient.client_metadata["client_name"].astext
                        == str(user.id)
                    )
                ).all()
                for registered in clients:
                    catalog.delete(registered)
                catalog.commit()
            await reset_sqlalchemy_async_engine()


async def _register(client: httpx.AsyncClient) -> str:
    name = client.headers["X-Mcp-Test-Owner"]
    response = await client.post(
        "/oauth-provider/register",
        json={
            "client_name": name,
            "redirect_uris": [_REDIRECT],
            "grant_types": ["authorization_code", "refresh_token"],
        },
    )
    assert response.status_code == 201, response.text
    payload = response.json()
    assert payload["token_endpoint_auth_method"] == "none"
    assert "client_secret" not in payload
    client_id: str = payload["client_id"]
    return client_id


async def _begin_authorization(
    client: httpx.AsyncClient, client_id: str, redirect_uri: str = _REDIRECT
) -> tuple[str, str]:
    verifier, challenge = generate_pkce_pair()
    response = await client.get(
        "/oauth-provider/authorize",
        params={
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": "read:search",
            "resource": _RESOURCE,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "client-state",
        },
    )
    assert response.status_code == 302, response.text
    handle = parse_qs(urlsplit(response.headers["location"]).query)["request"][0]
    return handle, verifier


async def _authorize(
    client: httpx.AsyncClient, client_id: str, redirect_uri: str = _REDIRECT
) -> tuple[str, str]:
    handle, verifier = await _begin_authorization(client, client_id, redirect_uri)
    details = await client.get("/oauth-provider/consent", params={"request": handle})
    assert details.status_code == 200, details.text
    approval = await client.post(
        "/oauth-provider/consent",
        headers={"Origin": _ORIGIN},
        json={
            "request_id": handle,
            "csrf_token": details.json()["csrf_token"],
            "decision": "allow",
        },
    )
    assert approval.status_code == 200, approval.text
    redirect = parse_qs(urlsplit(approval.json()["redirect_url"]).query)
    assert redirect["state"] == ["client-state"]
    assert redirect["iss"] == [f"{_ORIGIN}/api/oauth-provider"]
    return redirect["code"][0], verifier


async def _exchange(
    client: httpx.AsyncClient,
    client_id: str,
    code: str,
    verifier: str,
    redirect_uri: str = _REDIRECT,
) -> httpx.Response:
    return await client.post(
        "/oauth-provider/token",
        data={
            "client_id": client_id,
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": redirect_uri,
            "resource": _RESOURCE,
        },
    )


async def test_legacy_client_omits_resource_through_authorization_and_refresh(
    protocol_client: httpx.AsyncClient,
) -> None:
    client_id: str = await _register(protocol_client)
    verifier: str
    challenge: str
    verifier, challenge = generate_pkce_pair()
    response: httpx.Response = await protocol_client.get(
        "/oauth-provider/authorize",
        params={
            "client_id": client_id,
            "redirect_uri": _REDIRECT,
            "response_type": "code",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "legacy-client-state",
        },
    )
    assert response.status_code == 302, response.text
    redirect: SplitResult = urlsplit(response.headers["location"])
    assert redirect.path == "/oauth-provider/authorize", response.headers["location"]
    handle: str = parse_qs(redirect.query)["request"][0]
    details: httpx.Response = await protocol_client.get(
        "/oauth-provider/consent", params={"request": handle}
    )
    assert details.status_code == 200, details.text
    approval: httpx.Response = await protocol_client.post(
        "/oauth-provider/consent",
        headers={"Origin": _ORIGIN},
        json={
            "request_id": handle,
            "csrf_token": details.json()["csrf_token"],
            "decision": "allow",
        },
    )
    assert approval.status_code == 200, approval.text
    callback: dict[str, list[str]] = parse_qs(
        urlsplit(approval.json()["redirect_url"]).query
    )
    assert callback["state"] == ["legacy-client-state"]
    tokens: httpx.Response = await protocol_client.post(
        "/oauth-provider/token",
        data={
            "client_id": client_id,
            "grant_type": "authorization_code",
            "code": callback["code"][0],
            "code_verifier": verifier,
            "redirect_uri": _REDIRECT,
        },
    )
    assert tokens.status_code == 200, tokens.text
    refreshed: httpx.Response = await protocol_client.post(
        "/oauth-provider/token",
        data={
            "client_id": client_id,
            "grant_type": "refresh_token",
            "refresh_token": tokens.json()["refresh_token"],
        },
    )
    assert refreshed.status_code == 200, refreshed.text
    introspected: httpx.Response = await protocol_client.get(
        "/oauth-provider/introspect",
        headers={"Authorization": f"Bearer {refreshed.json()['access_token']}"},
    )
    assert introspected.status_code == 200, introspected.text
    assert introspected.json()["resource"] == _RESOURCE


@pytest.mark.parametrize(
    "resource", ["", "https://foreign.example/mcp/", _RESOURCE + "other"]
)
async def test_authorize_rejects_explicit_invalid_resource(
    protocol_client: httpx.AsyncClient,
    resource: str,
) -> None:
    client_id: str = await _register(protocol_client)
    challenge: str
    _, challenge = generate_pkce_pair()
    response: httpx.Response = await protocol_client.get(
        "/oauth-provider/authorize",
        params={
            "client_id": client_id,
            "redirect_uri": _REDIRECT,
            "response_type": "code",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": resource,
        },
    )
    assert response.status_code == 302, response.text
    callback: dict[str, list[str]] = parse_qs(
        urlsplit(response.headers["location"]).query
    )
    assert callback["error"] == ["invalid_request"]


async def test_complete_consent_exchange_refresh_and_revoke(
    protocol_client: httpx.AsyncClient,
) -> None:
    client_id = await _register(protocol_client)
    try:
        code, verifier = await _authorize(protocol_client, client_id)
        response = await _exchange(protocol_client, client_id, code, verifier)
        assert response.status_code == 200, response.text
        tokens = response.json()
        assert tokens["scope"] == "read:search read:chat write:chat"
        bearer = {"Authorization": f"Bearer {tokens['access_token']}"}
        introspected = await protocol_client.get(
            "/oauth-provider/introspect", headers=bearer
        )
        assert introspected.status_code == 200, introspected.text
        assert introspected.json()["resource"] == _RESOURCE
        assert introspected.json()["scopes"] == [
            "read:search",
            "read:chat",
            "write:chat",
        ]
        assert "token" not in introspected.json()
        searched = await protocol_client.post("/search", headers=bearer)
        assert searched.status_code == 200, searched.text
        assert searched.json()["user_id"] == protocol_client.headers["X-Mcp-Test-Owner"]
        queried = await protocol_client.post("/search/postgres-query", headers=bearer)
        assert queried.status_code == 200, queried.text
        assert queried.json() == {"read_chat": True}
        # A skill turn of the token gets no skill authoring tools, which need
        # the token to allow BASIC_ACCESS.
        chatted = await protocol_client.post("/chat/send-chat-message", headers=bearer)
        assert chatted.status_code == 200, chatted.text
        assert chatted.json() == {"basic": False}
        assert (
            await protocol_client.get("/unrelated", headers=bearer)
        ).status_code == 403
        refreshed = await protocol_client.post(
            "/oauth-provider/token",
            data={
                "grant_type": "refresh_token",
                "client_id": client_id,
                "refresh_token": tokens["refresh_token"],
                "resource": _RESOURCE,
            },
        )
        assert refreshed.status_code == 200, refreshed.text
        assert refreshed.json()["refresh_token"] != tokens["refresh_token"]
        revoked = await protocol_client.post(
            "/oauth-provider/revoke",
            data={
                "client_id": client_id,
                "token": refreshed.json()["refresh_token"],
            },
        )
        assert revoked.status_code == 200, revoked.text
        assert (
            await protocol_client.get("/oauth-provider/introspect", headers=bearer)
        ).status_code == 401
    finally:
        with get_catalog_session() as session:
            session.execute(
                delete(OAuthProviderClient).where(
                    OAuthProviderClient.client_id == client_id
                )
            )
            session.commit()


@pytest.mark.parametrize("protocol_session_strategy", [AuthBackend.JWT], indirect=True)
@pytest.mark.parametrize("legacy", [False, True])
async def test_jwt_login_refresh_between_consent_get_and_post(
    protocol_client: httpx.AsyncClient,
    protocol_session_strategy: TenantAwareRedisStrategy | SingleTenantJWTStrategy,
    legacy: bool,
) -> None:
    assert isinstance(protocol_session_strategy, SingleTenantJWTStrategy)
    if legacy:
        strategy = protocol_session_strategy
        token = generate_jwt(
            {
                "sub": protocol_client.headers["X-Mcp-Test-Owner"],
                "aud": strategy.token_audience,
                "iat": int(
                    (datetime.now(timezone.utc) - timedelta(minutes=1)).timestamp()
                ),
            },
            strategy.encode_key,
            3600,
            algorithm=strategy.algorithm,
        )
        protocol_client.cookies.clear()
        protocol_client.cookies.set(FASTAPI_USERS_AUTH_COOKIE_NAME, token)
    client_id = await _register(protocol_client)
    handle, verifier = await _begin_authorization(protocol_client, client_id)
    details = await protocol_client.get(
        "/oauth-provider/consent", params={"request": handle}
    )
    assert details.status_code == 200, details.text
    refreshed = await protocol_client.post("/auth/refresh")
    assert refreshed.status_code == 204, refreshed.text
    approved = await protocol_client.post(
        "/oauth-provider/consent",
        headers={"Origin": _ORIGIN},
        json={
            "request_id": handle,
            "csrf_token": details.json()["csrf_token"],
            "decision": "allow",
        },
    )
    assert approved.status_code == 200, approved.text
    code = parse_qs(urlsplit(approved.json()["redirect_url"]).query)["code"][0]
    exchange = await _exchange(protocol_client, client_id, code, verifier)
    assert exchange.status_code == 200, exchange.text


@pytest.mark.parametrize("protocol_session_strategy", [AuthBackend.JWT], indirect=True)
async def test_separate_jwt_login_cannot_approve_pending_consent(
    protocol_client: httpx.AsyncClient,
    protocol_session_strategy: TenantAwareRedisStrategy | SingleTenantJWTStrategy,
    db_session: Session,
) -> None:
    assert isinstance(protocol_session_strategy, SingleTenantJWTStrategy)
    client_id = await _register(protocol_client)
    handle, _ = await _begin_authorization(protocol_client, client_id)
    details = await protocol_client.get(
        "/oauth-provider/consent", params={"request": handle}
    )
    assert details.status_code == 200, details.text
    user = db_session.get(User, UUID(protocol_client.headers["X-Mcp-Test-Owner"]))
    assert user is not None
    second_login = await protocol_session_strategy.write_token(user)
    protocol_client.cookies.clear()
    protocol_client.cookies.set(FASTAPI_USERS_AUTH_COOKIE_NAME, second_login)
    approval = await protocol_client.post(
        "/oauth-provider/consent",
        headers={"Origin": _ORIGIN},
        json={
            "request_id": handle,
            "csrf_token": details.json()["csrf_token"],
            "decision": "allow",
        },
    )
    assert approval.status_code == 400, approval.text


async def test_wrong_pkce_does_not_redeem_code(
    protocol_client: httpx.AsyncClient,
) -> None:
    client_id = await _register(protocol_client)
    try:
        code, verifier = await _authorize(protocol_client, client_id)
        bad = await _exchange(protocol_client, client_id, code, "a" * 43)
        assert bad.status_code == 400, bad.text
        assert bad.headers["cache-control"] == "no-store"
        assert bad.headers["pragma"] == "no-cache"
        assert bad.headers["access-control-allow-origin"] == "*"
        assert bad.json()["error"] == "invalid_grant"
        assert (
            await _exchange(protocol_client, client_id, code, verifier)
        ).status_code == 200
        assert (
            await _exchange(protocol_client, client_id, code, verifier)
        ).status_code == 400
    finally:
        with get_catalog_session() as session:
            session.execute(
                delete(OAuthProviderClient).where(
                    OAuthProviderClient.client_id == client_id
                )
            )
            session.commit()


async def test_invalid_client_remains_401_without_revoking_grant(
    protocol_client: httpx.AsyncClient,
) -> None:
    client_id = await _register(protocol_client)
    code, verifier = await _authorize(protocol_client, client_id)
    exchange = await _exchange(protocol_client, client_id, code, verifier)
    assert exchange.status_code == 200, exchange.text
    tokens = exchange.json()
    rejected = await protocol_client.post(
        "/oauth-provider/token",
        data={
            "client_id": "unregistered-client",
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
            "resource": _RESOURCE,
        },
    )
    assert rejected.status_code == 401, rejected.text
    assert rejected.headers["cache-control"] == "no-store"
    assert rejected.headers["pragma"] == "no-cache"
    assert rejected.headers["access-control-allow-origin"] == "*"
    assert rejected.json()["error"] == "invalid_client"
    assert (
        await protocol_client.get(
            "/oauth-provider/introspect",
            headers={"Authorization": f"Bearer {tokens['access_token']}"},
        )
    ).status_code == 200


async def test_metadata_and_duplicate_parameter_rejection(
    protocol_client: httpx.AsyncClient,
) -> None:
    response = await protocol_client.get("/oauth-provider/metadata")
    assert response.json()["token_endpoint_auth_methods_supported"] == ["none"]
    response = await protocol_client.post(
        "/oauth-provider/token",
        content="resource=x&resource=y",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_request"
    assert get_current_tenant_id() == "public"


async def test_resource_mismatch_preserves_code(
    protocol_client: httpx.AsyncClient,
) -> None:
    client_id = await _register(protocol_client)
    code, verifier = await _authorize(protocol_client, client_id)
    response = await protocol_client.post(
        "/oauth-provider/token",
        data={
            "client_id": client_id,
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": _REDIRECT,
            "resource": _RESOURCE + "other",
        },
    )
    assert response.status_code == 400
    assert (
        await _exchange(protocol_client, client_id, code, verifier)
    ).status_code == 200


async def test_refresh_replay_revokes_new_tokens(
    protocol_client: httpx.AsyncClient,
) -> None:
    client_id = await _register(protocol_client)
    code, verifier = await _authorize(protocol_client, client_id)
    tokens = (await _exchange(protocol_client, client_id, code, verifier)).json()
    request = {
        "client_id": client_id,
        "grant_type": "refresh_token",
        "refresh_token": tokens["refresh_token"],
        "resource": _RESOURCE,
    }
    refreshed = await protocol_client.post("/oauth-provider/token", data=request)
    assert refreshed.status_code == 200, refreshed.text
    replayed = await protocol_client.post("/oauth-provider/token", data=request)
    assert replayed.status_code == 400
    assert replayed.json()["error"] == "invalid_grant"
    for token in [tokens["access_token"], refreshed.json()["access_token"]]:
        assert (
            await protocol_client.get(
                "/oauth-provider/introspect",
                headers={"Authorization": f"Bearer {token}"},
            )
        ).status_code == 401


async def test_cookie_cannot_override_invalid_oauth_bearer(
    protocol_client: httpx.AsyncClient,
) -> None:
    assert (await protocol_client.get("/oauth-provider/introspect")).status_code == 401
    for token in (_UNKNOWN_OAUTH_ACCESS_TOKEN, _UNKNOWN_OAUTH_REFRESH_TOKEN):
        response = await protocol_client.post(
            "/search", headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code == 401, token


async def test_connected_apps_are_owner_only_and_disconnect_revokes_tokens(
    protocol_client: httpx.AsyncClient,
    db_session: Session,
    redis_client: Redis,
) -> None:
    client_id = await _register(protocol_client)
    code, verifier = await _authorize(protocol_client, client_id)
    exchange = await _exchange(protocol_client, client_id, code, verifier)
    assert exchange.status_code == 200, exchange.text
    tokens = exchange.json()
    bearer = {"Authorization": f"Bearer {tokens['access_token']}"}
    listed = await protocol_client.get("/oauth-provider/grants")
    assert listed.status_code == 200, listed.text
    assert listed.headers["cache-control"] == "no-store"
    grants = listed.json()
    assert len(grants) == 1
    assert grants[0]["client_id"] == client_id
    assert grants[0]["user_id"] == protocol_client.headers["X-Mcp-Test-Owner"]
    grant_path = f"/oauth-provider/grants/{grants[0]['id']}"
    assert (
        await protocol_client.get("/oauth-provider/grants", headers=bearer)
    ).status_code == 403
    assert (await protocol_client.delete(grant_path)).status_code == 403
    assert (
        await protocol_client.delete(
            grant_path, headers={"Origin": "https://other.example"}
        )
    ).status_code == 403

    other_user = create_test_user(
        db_session, "mcp_other_owner", assign_default_group=False
    )
    strategy = get_redis_strategy()
    other_session = await strategy.write_token(other_user)
    try:
        other_headers = {
            "Cookie": f"{FASTAPI_USERS_AUTH_COOKIE_NAME}={other_session}",
            "Origin": _ORIGIN,
        }
        other_list = await protocol_client.get(
            "/oauth-provider/grants", headers=other_headers
        )
        assert other_list.status_code == 200, other_list.text
        assert other_list.json() == []
        assert (
            await protocol_client.delete(grant_path, headers=other_headers)
        ).status_code == 404
        assert (
            await protocol_client.get("/oauth-provider/introspect", headers=bearer)
        ).status_code == 200
    finally:
        await strategy.destroy_token(other_session, other_user)
        await redis_client.delete(f"{strategy.key_prefix}{other_session}")
        delete_test_user(db_session, other_user)
        db_session.commit()

    disconnected = await protocol_client.delete(grant_path, headers={"Origin": _ORIGIN})
    assert disconnected.status_code == 200, disconnected.text
    assert disconnected.json() == {"revoked": True}
    assert (await protocol_client.get("/oauth-provider/grants")).json() == []
    assert (
        await protocol_client.get("/oauth-provider/introspect", headers=bearer)
    ).status_code == 401
    refresh = await protocol_client.post(
        "/oauth-provider/token",
        data={
            "client_id": client_id,
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
            "resource": _RESOURCE,
        },
    )
    assert refresh.status_code == 400, refresh.text
    assert refresh.json()["error"] == "invalid_grant"


async def test_catalog_outage_does_not_consume_refresh_or_revoke_grant(
    protocol_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    client_id = await _register(protocol_client)
    code, verifier = await _authorize(protocol_client, client_id)
    exchange = await _exchange(protocol_client, client_id, code, verifier)
    assert exchange.status_code == 200, exchange.text
    tokens = exchange.json()
    bearer = {"Authorization": f"Bearer {tokens['access_token']}"}
    refresh_request = {
        "client_id": client_id,
        "grant_type": "refresh_token",
        "refresh_token": tokens["refresh_token"],
        "resource": _RESOURCE,
    }
    unavailable = Mock(side_effect=SQLAlchemyError("catalog unavailable"))
    with monkeypatch.context() as outage:
        outage.setattr(oauth_provider, "oauth_provider_owner_is_member", unavailable)
        outage.setattr(oauth_auth, "oauth_provider_owner_is_member", unavailable)
        access = await protocol_client.get("/oauth-provider/introspect", headers=bearer)
        assert access.status_code == 503, access.text
        assert "www-authenticate" not in access.headers
        refresh = await protocol_client.post(
            "/oauth-provider/token", data=refresh_request
        )
        assert refresh.status_code == 503, refresh.text
        assert refresh.json()["error"] == "server_error"
        assert "www-authenticate" not in refresh.headers
    assert unavailable.call_count == 2
    assert (
        await protocol_client.get("/oauth-provider/introspect", headers=bearer)
    ).status_code == 200
    recovered = await protocol_client.post(
        "/oauth-provider/token", data=refresh_request
    )
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["refresh_token"] != tokens["refresh_token"]
    assert (
        await protocol_client.get("/oauth-provider/introspect", headers=bearer)
    ).status_code == 200


async def test_refresh_by_retired_owner_revokes_grant(
    protocol_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    client_id = await _register(protocol_client)
    code, verifier = await _authorize(protocol_client, client_id)
    exchange = await _exchange(protocol_client, client_id, code, verifier)
    assert exchange.status_code == 200, exchange.text
    tokens = exchange.json()
    refresh_request = {
        "client_id": client_id,
        "grant_type": "refresh_token",
        "refresh_token": tokens["refresh_token"],
        "resource": _RESOURCE,
    }
    with monkeypatch.context() as retired:
        retired.setattr(
            oauth_provider, "oauth_provider_owner_is_member", Mock(return_value=False)
        )
        rejected = await protocol_client.post(
            "/oauth-provider/token", data=refresh_request
        )
        assert rejected.status_code == 400, rejected.text
        assert rejected.json()["error"] == "invalid_grant"
    restored = await protocol_client.post("/oauth-provider/token", data=refresh_request)
    assert restored.status_code == 400, restored.text
    assert (
        await protocol_client.get(
            "/oauth-provider/introspect",
            headers={"Authorization": f"Bearer {tokens['access_token']}"},
        )
    ).status_code == 401


async def test_consent_rejects_redirect_removed_from_client_metadata(
    protocol_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    client_id = "https://client.example/changing.json"
    redirect_uris = [_REDIRECT]

    async def fetch_metadata(*_args: object, **_kwargs: object) -> SSRFFetchResponse:
        return SSRFFetchResponse(
            content=json.dumps(
                {
                    "client_id": client_id,
                    "redirect_uris": list(redirect_uris),
                    "token_endpoint_auth_method": "none",
                }
            ).encode(),
            status_code=200,
            headers={"Cache-Control": "no-store"},
        )

    monkeypatch.setattr(cimd, "ssrf_safe_fetch_response", fetch_metadata)
    _cimd_fetcher.cache_clear()
    try:
        handle, _ = await _begin_authorization(protocol_client, client_id)
        details = await protocol_client.get(
            "/oauth-provider/consent", params={"request": handle}
        )
        assert details.status_code == 200, details.text
        redirect_uris[:] = ["http://127.0.0.1:9877/other"]
        approval = await protocol_client.post(
            "/oauth-provider/consent",
            headers={"Origin": _ORIGIN},
            json={
                "request_id": handle,
                "csrf_token": details.json()["csrf_token"],
                "decision": "allow",
            },
        )
        assert approval.status_code == 400, approval.text
        assert "redirect_url" not in approval.json()
    finally:
        _cimd_fetcher.cache_clear()


async def test_open_consent_completes_after_a_metadata_fetch_failure(
    protocol_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    client_id = "https://client.example/recovering.json"
    document = SSRFFetchResponse(
        content=json.dumps(
            {
                "client_id": client_id,
                "redirect_uris": [_REDIRECT],
                "token_endpoint_auth_method": "none",
            }
        ).encode(),
        status_code=200,
        headers={"Cache-Control": "no-store"},
    )
    fetch = AsyncMock(return_value=document)
    monkeypatch.setattr(cimd, "ssrf_safe_fetch_response", fetch)
    _cimd_fetcher.cache_clear()
    try:
        handle, verifier = await _begin_authorization(protocol_client, client_id)
        details = await protocol_client.get(
            "/oauth-provider/consent", params={"request": handle}
        )
        assert details.status_code == 200, details.text

        fetch.side_effect = SSRFFetchError("metadata host unavailable")
        failed = await protocol_client.get(
            "/oauth-provider/authorize", params={"client_id": client_id}
        )
        assert failed.status_code == 400, failed.text
        assert client_id in _METADATA_FETCH_FAILURES
        fetch.side_effect = None

        approval = await protocol_client.post(
            "/oauth-provider/consent",
            headers={"Origin": _ORIGIN},
            json={
                "request_id": handle,
                "csrf_token": details.json()["csrf_token"],
                "decision": "allow",
            },
        )
        assert approval.status_code == 200, approval.text
        code = parse_qs(urlsplit(approval.json()["redirect_url"]).query)["code"][0]
        exchange = await _exchange(protocol_client, client_id, code, verifier)
        assert exchange.status_code == 200, exchange.text
    finally:
        _METADATA_FETCH_FAILURES.clear()
        _cimd_fetcher.cache_clear()


@pytest.mark.parametrize("metadata_document", [False, True])
async def test_consent_and_connected_apps_show_where_access_goes(
    protocol_client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    metadata_document: bool,
) -> None:
    if metadata_document:
        client_id = "https://client.example/oauth/client.json"
        redirect_uri = "https://receiver.example/callback"
        fetch = AsyncMock(
            return_value=SSRFFetchResponse(
                content=json.dumps(
                    {
                        "client_id": client_id,
                        "client_name": "Claude",
                        "redirect_uris": [redirect_uri],
                        "token_endpoint_auth_method": "none",
                        "grant_types": ["authorization_code", "refresh_token"],
                        "response_types": ["code"],
                    }
                ).encode(),
                status_code=200,
                headers={"Cache-Control": "max-age=300"},
            )
        )
        monkeypatch.setattr(cimd, "ssrf_safe_fetch_response", fetch)
        _cimd_fetcher.cache_clear()
        expected = {
            "client_name": "Claude",
            "registration": "client_id_metadata_document",
            "verified": False,
            "redirect_host": "receiver.example",
            "client_id_host": "client.example",
        }
    else:
        client_id = await _register(protocol_client)
        redirect_uri = _REDIRECT
        expected = {
            "client_name": protocol_client.headers["X-Mcp-Test-Owner"],
            "registration": "dynamic_registration",
            "verified": False,
            "redirect_host": "127.0.0.1",
            "client_id_host": None,
        }
    try:
        handle, verifier = await _begin_authorization(
            protocol_client, client_id, redirect_uri
        )
        details = await protocol_client.get(
            "/oauth-provider/consent", params={"request": handle}
        )
        assert details.status_code == 200, details.text
        assert {key: details.json().get(key) for key in expected} == expected
        approval = await protocol_client.post(
            "/oauth-provider/consent",
            headers={"Origin": _ORIGIN},
            json={
                "request_id": handle,
                "csrf_token": details.json()["csrf_token"],
                "decision": "allow",
            },
        )
        assert approval.status_code == 200, approval.text
        code = parse_qs(urlsplit(approval.json()["redirect_url"]).query)["code"][0]
        exchange = await _exchange(
            protocol_client, client_id, code, verifier, redirect_uri
        )
        assert exchange.status_code == 200, exchange.text
        grants = (await protocol_client.get("/oauth-provider/grants")).json()
        assert [
            (grant["client_id"], grant.get("redirect_host")) for grant in grants
        ] == [(client_id, expected["redirect_host"])]
    finally:
        _cimd_fetcher.cache_clear()


async def test_consent_csrf_and_denial(protocol_client: httpx.AsyncClient) -> None:
    client_id = await _register(protocol_client)
    handle, _ = await _begin_authorization(protocol_client, client_id)
    details = await protocol_client.get(
        "/oauth-provider/consent", params={"request": handle}
    )
    csrf = details.json()["csrf_token"]
    payload = {"request_id": handle, "csrf_token": csrf, "decision": "deny"}
    bad_origin = await protocol_client.post(
        "/oauth-provider/consent",
        json=payload,
        headers={"Origin": "https://untrusted.example"},
    )
    assert bad_origin.status_code == 403
    bad_csrf = await protocol_client.post(
        "/oauth-provider/consent",
        json={**payload, "csrf_token": "z" * 43},
        headers={"Origin": _ORIGIN},
    )
    assert bad_csrf.status_code == 400
    denied = await protocol_client.post(
        "/oauth-provider/consent", json=payload, headers={"Origin": _ORIGIN}
    )
    assert denied.status_code == 200, denied.text
    parameters = parse_qs(urlsplit(denied.json()["redirect_url"]).query)
    assert parameters["error"] == ["access_denied"]
    assert "code" not in parameters
    repeated = await protocol_client.post(
        "/oauth-provider/consent", json=payload, headers={"Origin": _ORIGIN}
    )
    assert repeated.status_code == 400


async def test_authorize_metadata_outage_does_not_retry_in_error_handler(
    protocol_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetch = AsyncMock(side_effect=SSRFFetchError("metadata host unavailable"))
    monkeypatch.setattr(cimd, "ssrf_safe_fetch_response", fetch)
    _cimd_fetcher.cache_clear()
    try:
        _, challenge = generate_pkce_pair()
        response = await protocol_client.get(
            "/oauth-provider/authorize",
            params={
                "client_id": "https://client.example/oauth.json",
                "redirect_uri": _REDIRECT,
                "response_type": "code",
                "scope": "read:search",
                "resource": _RESOURCE,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )
        assert response.status_code == 400, response.text
        assert response.json()["error"] == "invalid_request"
        fetch.assert_awaited_once()
    finally:
        _METADATA_FETCH_FAILURES.clear()
        _cimd_fetcher.cache_clear()


async def test_authorize_fetches_no_store_metadata_once_per_request(
    protocol_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    client_id = "https://client.example/no-store.json"
    fetch = AsyncMock(
        return_value=SSRFFetchResponse(
            content=json.dumps(
                {
                    "client_id": client_id,
                    "redirect_uris": [_REDIRECT],
                    "token_endpoint_auth_method": "none",
                }
            ).encode(),
            status_code=200,
            headers={"Cache-Control": "no-store"},
        )
    )
    monkeypatch.setattr(cimd, "ssrf_safe_fetch_response", fetch)
    _cimd_fetcher.cache_clear()
    try:
        for expected_fetches in (1, 2):
            await _begin_authorization(protocol_client, client_id)
            assert fetch.await_count == expected_fetches
    finally:
        _cimd_fetcher.cache_clear()


def _private_key_jwt_metadata(client_id: str, redirect_uri: str) -> SSRFFetchResponse:
    return SSRFFetchResponse(
        content=json.dumps(
            {
                "client_id": client_id,
                "client_name": "ChatGPT",
                "redirect_uris": [redirect_uri],
                "token_endpoint_auth_method": "private_key_jwt",
                "token_endpoint_auth_methods_supported": ["none", "private_key_jwt"],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
            }
        ).encode(),
        status_code=200,
        headers={"Cache-Control": "max-age=300"},
    )


async def test_private_key_jwt_metadata_client_completes_public_flow(
    protocol_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    client_id = "https://chatgpt.example/oauth/client.json"
    redirect_uri = "https://chatgpt.example/connector_platform_oauth_redirect"
    fetch = AsyncMock(return_value=_private_key_jwt_metadata(client_id, redirect_uri))
    monkeypatch.setattr(cimd, "ssrf_safe_fetch_response", fetch)
    _cimd_fetcher.cache_clear()
    try:
        code, verifier = await _authorize(protocol_client, client_id, redirect_uri)
        response = await _exchange(
            protocol_client, client_id, code, verifier, redirect_uri
        )
        assert response.status_code == 200, response.text
        assert response.json()["scope"] == "read:search read:chat write:chat"
    finally:
        _cimd_fetcher.cache_clear()


@pytest.mark.parametrize("redirect_uri", [_REDIRECT, "http://[::1]:9876/callback"])
async def test_private_key_jwt_metadata_client_with_loopback_redirect_is_rejected(
    protocol_client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    redirect_uri: str,
) -> None:
    client_id = "https://signed.example/oauth/client.json"
    fetch = AsyncMock(return_value=_private_key_jwt_metadata(client_id, redirect_uri))
    monkeypatch.setattr(cimd, "ssrf_safe_fetch_response", fetch)
    _cimd_fetcher.cache_clear()
    try:
        _, challenge = generate_pkce_pair()
        response = await protocol_client.get(
            "/oauth-provider/authorize",
            params={
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": "read:search",
                "resource": _RESOURCE,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )
        assert response.status_code == 400, response.text
    finally:
        _cimd_fetcher.cache_clear()


async def test_authorize_rejects_missing_pkce_method(
    protocol_client: httpx.AsyncClient,
) -> None:
    client_id = await _register(protocol_client)
    _, challenge = generate_pkce_pair()
    response = await protocol_client.get(
        "/oauth-provider/authorize",
        params={
            "client_id": client_id,
            "redirect_uri": _REDIRECT,
            "response_type": "code",
            "scope": "read:search",
            "resource": _RESOURCE,
            "code_challenge": challenge,
            "state": "client-state",
        },
    )
    assert response.status_code == 302, response.text
    redirect = parse_qs(urlsplit(response.headers["location"]).query)
    assert redirect["error"] == ["invalid_request"]
    assert "request" not in redirect


async def test_unknown_tenant_revocation_is_success(
    protocol_client: httpx.AsyncClient,
) -> None:
    client_id = await _register(protocol_client)
    unknown = _UNKNOWN_OAUTH_REFRESH_TOKEN
    response = await protocol_client.post(
        "/oauth-provider/revoke", data={"client_id": client_id, "token": unknown}
    )
    assert response.status_code == 200, response.text


async def test_public_client_cannot_register_confidential_method(
    protocol_client: httpx.AsyncClient,
) -> None:
    response = await protocol_client.post(
        "/oauth-provider/register",
        json={
            "client_name": "Unsupported client",
            "redirect_uris": [_REDIRECT],
            "token_endpoint_auth_method": "client_secret_post",
        },
    )
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_client_metadata"


@pytest.mark.parametrize("verifier", ["short", "a" * 129, "é" * 43, "a" * 42 + " "])
async def test_malformed_pkce_verifier_does_not_consume_code(
    protocol_client: httpx.AsyncClient, verifier: str
) -> None:
    client_id = await _register(protocol_client)
    code, valid_verifier = await _authorize(protocol_client, client_id)
    rejected = await _exchange(protocol_client, client_id, code, verifier)
    assert rejected.status_code == 400
    assert rejected.json()["error"] == "invalid_request"
    assert (
        await _exchange(protocol_client, client_id, code, valid_verifier)
    ).status_code == 200


@pytest.mark.usefixtures("audit_stream")
async def test_audit_events_name_the_oauth_client(
    protocol_client: httpx.AsyncClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    owner = protocol_client.headers["X-Mcp-Test-Owner"]
    client_id = await _register(protocol_client)
    code, verifier = await _authorize(protocol_client, client_id)
    exchange = await _exchange(protocol_client, client_id, code, verifier)
    assert exchange.status_code == 200, exchange.text
    grant = (await protocol_client.get("/oauth-provider/grants")).json()[0]

    audited = await protocol_client.post(
        "/search",
        headers={"Authorization": f"Bearer {exchange.json()['access_token']}"},
    )
    assert audited.status_code == 200, audited.text
    revoked = await protocol_client.delete(
        f"/oauth-provider/grants/{grant['id']}", headers={"Origin": _ORIGIN}
    )
    assert revoked.status_code == 200, revoked.text

    (registered,) = events_for(caplog, "oauth_client.register")
    assert registered["resource_id"] == client_id
    assert registered["actor"] is None
    (granted,) = events_for(caplog, "oauth_grant.create")
    assert granted["resource_id"] == grant["id"]
    assert granted["actor"]["user_id"] == owner
    assert granted["extra"]["client_id"] == client_id
    assert granted["extra"]["scopes"] == grant["scopes"]
    (via_token,) = events_for(caplog, "permission.denied")
    assert via_token["actor"]["user_id"] == owner
    assert via_token["actor"]["credential_type"] == "oauth_provider"
    assert via_token["actor"]["credential_id"] == grant["id"]
    assert via_token["actor"]["oauth_client_id"] == client_id
    (revoke,) = events_for(caplog, "oauth_grant.revoke")
    assert revoke["resource_id"] == grant["id"]
    assert revoke["actor"]["credential_type"] == "session"
    assert revoke["extra"]["source"] == "user_disconnect"


@pytest.mark.usefixtures("audit_stream")
async def test_client_token_revocation_writes_a_revoke_event(
    protocol_client: httpx.AsyncClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    owner = protocol_client.headers["X-Mcp-Test-Owner"]
    client_id = await _register(protocol_client)
    code, verifier = await _authorize(protocol_client, client_id)
    exchange = await _exchange(protocol_client, client_id, code, verifier)
    assert exchange.status_code == 200, exchange.text
    grant = (await protocol_client.get("/oauth-provider/grants")).json()[0]

    for _ in range(2):
        revoked = await protocol_client.post(
            "/oauth-provider/revoke",
            data={"client_id": client_id, "token": exchange.json()["access_token"]},
        )
        assert revoked.status_code == 200, revoked.text

    # The second revocation changes nothing, so it writes no event.
    (revoke,) = events_for(caplog, "oauth_grant.revoke")
    assert revoke["resource_id"] == grant["id"]
    assert revoke["actor"]["user_id"] == owner
    assert revoke["actor"]["oauth_client_id"] == client_id
    assert revoke["extra"]["source"] == "token_revocation"


async def test_client_registered_with_older_scopes_may_ask_for_new_ones(
    protocol_client: httpx.AsyncClient,
) -> None:
    registered = await protocol_client.post(
        "/oauth-provider/register",
        json={
            "client_name": protocol_client.headers["X-Mcp-Test-Owner"],
            "redirect_uris": [_REDIRECT],
            "grant_types": ["authorization_code", "refresh_token"],
            "scope": "read:search read:chat",
        },
    )
    assert registered.status_code == 201, registered.text
    _, challenge = generate_pkce_pair()
    response = await protocol_client.get(
        "/oauth-provider/authorize",
        params={
            "client_id": registered.json()["client_id"],
            "redirect_uri": _REDIRECT,
            "response_type": "code",
            "scope": "read:search read:chat write:chat",
            "resource": _RESOURCE,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "client-state",
        },
    )
    assert response.status_code == 302, response.text
    assert "error" not in parse_qs(urlsplit(response.headers["location"]).query)


async def test_registration_stores_only_the_fields_onyx_reads(
    protocol_client: httpx.AsyncClient,
) -> None:
    response = await protocol_client.post(
        "/oauth-provider/register",
        json={
            "client_name": protocol_client.headers["X-Mcp-Test-Owner"],
            "redirect_uris": [_REDIRECT],
            "grant_types": ["authorization_code", "refresh_token"],
            "logo_uri": "https://client.example/logo.png",
            "contacts": ["owner@client.example"],
            "jwks": {"keys": [{"kty": "oct", "k": "a" * 512}]},
            "software_id": "client-software",
            "unknown_field": "value",
        },
    )
    assert response.status_code == 201, response.text
    expected = {
        "client_id",
        "client_id_issued_at",
        "client_name",
        "redirect_uris",
        "grant_types",
        "response_types",
        "token_endpoint_auth_method",
        "scope",
    }
    assert not {"logo_uri", "contacts", "jwks", "software_id", "unknown_field"} & set(
        response.json()
    )
    with get_catalog_session() as catalog:
        stored = catalog.get(OAuthProviderClient, response.json()["client_id"])
        assert stored is not None
        assert set(stored.client_metadata) == expected


async def test_registration_rejects_a_large_body(
    protocol_client: httpx.AsyncClient,
) -> None:
    response = await protocol_client.post(
        "/oauth-provider/register",
        json={
            "client_name": protocol_client.headers["X-Mcp-Test-Owner"],
            "redirect_uris": [_REDIRECT],
            "jwks": {"keys": [{"kty": "oct", "k": "a" * 5 * 1024}]},
        },
    )
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_client_metadata"


async def test_cleanup_deletes_clients_that_never_complete_a_grant(
    protocol_client: httpx.AsyncClient,
) -> None:
    ungranted_id = await _register(protocol_client)
    granted_id = await _register(protocol_client)
    with get_catalog_session() as catalog:
        catalog.execute(
            update(OAuthProviderClient)
            .where(OAuthProviderClient.client_id.in_([ungranted_id, granted_id]))
            .values(
                created_at=OAuthProviderClient.created_at - timedelta(hours=25),
                last_used_at=OAuthProviderClient.last_used_at - timedelta(hours=25),
            )
        )
        catalog.commit()
    code, verifier = await _authorize(protocol_client, granted_id)
    exchange = await _exchange(protocol_client, granted_id, code, verifier)
    assert exchange.status_code == 200, exchange.text
    # An authorization request that the user does not approve is not a grant.
    await _begin_authorization(protocol_client, ungranted_id)
    # An approval that the client never redeems is not a grant either.
    approved_id = await _register(protocol_client)
    await _authorize(protocol_client, approved_id)
    with get_catalog_session() as catalog:
        catalog.execute(
            update(OAuthProviderClient)
            .where(OAuthProviderClient.client_id == approved_id)
            .values(created_at=OAuthProviderClient.created_at - timedelta(hours=25))
        )
        catalog.commit()

    with get_catalog_session() as catalog:
        oauth_provider_db.delete_idle_oauth_provider_clients__no_commit(
            catalog, now=datetime.now(timezone.utc)
        )
        assert catalog.get(OAuthProviderClient, ungranted_id) is None
        assert catalog.get(OAuthProviderClient, approved_id) is None
        assert catalog.get(OAuthProviderClient, granted_id) is not None
        catalog.rollback()


def _simulate_consent_by_an_older_release(client_id: str) -> None:
    # A pod without the awaiting_grant column leaves the flag set at consent.
    with get_catalog_session() as catalog:
        catalog.execute(
            update(OAuthProviderClient)
            .where(OAuthProviderClient.client_id == client_id)
            .values(
                awaiting_grant=True,
                created_at=OAuthProviderClient.created_at - timedelta(hours=25),
            )
        )
        catalog.commit()


def _client_survives_cleanup(client_id: str) -> bool:
    with get_catalog_session() as catalog:
        oauth_provider_db.delete_idle_oauth_provider_clients__no_commit(
            catalog, now=datetime.now(timezone.utc)
        )
        survived = catalog.get(OAuthProviderClient, client_id) is not None
        catalog.rollback()
    return survived


async def test_token_exchange_and_refresh_record_a_grant_left_awaiting(
    protocol_client: httpx.AsyncClient,
) -> None:
    client_id = await _register(protocol_client)
    try:
        code, verifier = await _authorize(protocol_client, client_id)
        _simulate_consent_by_an_older_release(client_id)
        exchange = await _exchange(protocol_client, client_id, code, verifier)
        assert exchange.status_code == 200, exchange.text
        assert _client_survives_cleanup(client_id)

        _simulate_consent_by_an_older_release(client_id)
        refreshed = await protocol_client.post(
            "/oauth-provider/token",
            data={
                "grant_type": "refresh_token",
                "client_id": client_id,
                "refresh_token": exchange.json()["refresh_token"],
                "resource": _RESOURCE,
            },
        )
        assert refreshed.status_code == 200, refreshed.text
        assert _client_survives_cleanup(client_id)
    finally:
        with get_catalog_session() as session:
            session.execute(
                delete(OAuthProviderClient).where(
                    OAuthProviderClient.client_id == client_id
                )
            )
            session.commit()


def _delete_client(client_id: str) -> None:
    with get_catalog_session() as session:
        session.execute(
            delete(OAuthProviderClient).where(
                OAuthProviderClient.client_id == client_id
            )
        )
        session.commit()


def _grant_count(db_session: Session, client_id: str) -> int:
    db_session.expire_all()
    count = db_session.scalar(
        select(func.count())
        .select_from(OAuthProviderGrant)
        .where(OAuthProviderGrant.client_id == client_id)
    )
    assert count is not None
    return count


async def test_first_exchange_fails_when_the_client_cannot_be_marked_granted(
    protocol_client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
) -> None:
    def fail(_client_id: str) -> bool:
        raise SQLAlchemyError("catalog unavailable")

    monkeypatch.setattr(oauth_provider, "mark_oauth_provider_client_granted", fail)
    client_id = await _register(protocol_client)
    try:
        code, verifier = await _authorize(protocol_client, client_id)
        exchange = await _exchange(protocol_client, client_id, code, verifier)
        # Tokens for a client that cleanup can still delete are not issued.
        assert exchange.status_code == 503, exchange.text
        assert _grant_count(db_session, client_id) == 0
    finally:
        _delete_client(client_id)


async def test_first_exchange_fails_when_cleanup_deletes_the_client(
    protocol_client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
) -> None:
    create_grant = oauth_provider.create_oauth_provider_grant__no_commit

    def create_then_cleanup(*args: Any, **kwargs: Any) -> Any:
        pair = create_grant(*args, **kwargs)
        _delete_client(kwargs["client_id"])
        return pair

    client_id = await _register(protocol_client)
    try:
        code, verifier = await _authorize(protocol_client, client_id)
        monkeypatch.setattr(
            oauth_provider,
            "create_oauth_provider_grant__no_commit",
            create_then_cleanup,
        )
        exchange = await _exchange(protocol_client, client_id, code, verifier)
        assert exchange.status_code == 400, exchange.text
        assert exchange.json()["error"] == "invalid_grant"
        assert _grant_count(db_session, client_id) == 0
    finally:
        _delete_client(client_id)


async def test_refresh_ignores_a_failure_to_record_client_use(
    protocol_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_client_id: str) -> None:
        raise SQLAlchemyError("catalog unavailable")

    client_id = await _register(protocol_client)
    try:
        code, verifier = await _authorize(protocol_client, client_id)
        exchange = await _exchange(protocol_client, client_id, code, verifier)
        assert exchange.status_code == 200, exchange.text
        monkeypatch.setattr(oauth_provider, "record_oauth_provider_client_use", fail)
        refreshed = await protocol_client.post(
            "/oauth-provider/token",
            data={
                "grant_type": "refresh_token",
                "client_id": client_id,
                "refresh_token": exchange.json()["refresh_token"],
                "resource": _RESOURCE,
            },
        )
        assert refreshed.status_code == 200, refreshed.text
    finally:
        _delete_client(client_id)


def _recent_clients_awaiting_grant() -> int:
    with get_catalog_session() as catalog:
        count = catalog.scalar(
            select(func.count())
            .select_from(OAuthProviderClient)
            .where(
                OAuthProviderClient.awaiting_grant,
                OAuthProviderClient.created_at
                > datetime.now(timezone.utc) - timedelta(hours=1),
            )
        )
    assert count is not None
    return count


async def test_registration_stops_at_the_hourly_limit_of_ungranted_clients(
    protocol_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        oauth_provider_db,
        "OAUTH_PROVIDER_MAX_UNGRANTED_CLIENTS_PER_HOUR",
        _recent_clients_awaiting_grant() + 1,
    )
    await _register(protocol_client)
    response = await protocol_client.post(
        "/oauth-provider/register",
        json={
            "client_name": protocol_client.headers["X-Mcp-Test-Owner"],
            "redirect_uris": [_REDIRECT],
        },
    )
    assert response.status_code == 429
    assert response.json()["error"] == "temporarily_unavailable"
    assert "Try again later" in response.json()["error_description"]


async def test_concurrent_registrations_do_not_exceed_the_hourly_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    allowed = 3
    monkeypatch.setattr(
        oauth_provider_db,
        "OAUTH_PROVIDER_MAX_UNGRANTED_CLIENTS_PER_HOUR",
        _recent_clients_awaiting_grant() + allowed,
    )
    attempts = 16
    start = threading.Barrier(attempts)
    client_ids = [f"concurrent-{uuid4().hex}" for _ in range(attempts)]

    def register(client_id: str) -> bool:
        client = OAuthClientInformationFull(
            client_id=client_id,
            client_name="concurrent registration test",
            redirect_uris=[AnyUrl(_REDIRECT)],
            token_endpoint_auth_method="none",
        )
        start.wait()
        try:
            oauth_provider_db.register_oauth_provider_client(client, source=None)
        except oauth_provider_db.OAuthProviderRegistrationLimitError:
            return False
        return True

    try:
        with ThreadPoolExecutor(max_workers=attempts) as pool:
            results = list(pool.map(register, client_ids))
        assert sum(results) == allowed
    finally:
        with get_catalog_session() as catalog:
            catalog.execute(
                delete(OAuthProviderClient).where(
                    OAuthProviderClient.client_id.in_(client_ids)
                )
            )
            catalog.commit()


def _public_ip() -> str:
    # 44.0.0.0/8 is globally routable, so get_client_ip accepts it.
    return (
        f"44.{secrets.randbelow(256)}.{secrets.randbelow(256)}.{secrets.randbelow(256)}"
    )


async def _register_from(client: httpx.AsyncClient, forwarded_for: str) -> int:
    response = await client.post(
        "/oauth-provider/register",
        headers={"X-Forwarded-For": forwarded_for},
        json={
            "client_name": client.headers["X-Mcp-Test-Owner"],
            "redirect_uris": [_REDIRECT],
        },
    )
    return response.status_code


async def test_registration_limit_applies_to_each_source(
    protocol_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        oauth_provider_db, "OAUTH_PROVIDER_MAX_UNGRANTED_CLIENTS_PER_SOURCE_PER_HOUR", 2
    )
    sender = _public_ip()
    # The rightmost public hop is the client. A spoofed left hop does not
    # give the sender a new source.
    assert await _register_from(protocol_client, sender) == 201
    assert await _register_from(protocol_client, f"{_public_ip()}, {sender}") == 201
    # Behind an ALB, ingress-nginx appends the ALB's private address after the
    # client address that the ALB appended. Spoofed left hops still do not count.
    assert (
        await _register_from(protocol_client, f"{_public_ip()}, {sender}, 10.0.0.7")
        == 429
    )
    assert await _register_from(protocol_client, sender) == 429
    assert await _register_from(protocol_client, _public_ip()) == 201

    ipv6_prefix = f"2600:{secrets.randbelow(65536):x}:{secrets.randbelow(65536):x}:1"
    assert await _register_from(protocol_client, f"{ipv6_prefix}::1") == 201
    assert await _register_from(protocol_client, f"{ipv6_prefix}::2") == 201
    # Another address in the same /64 is the same source.
    assert await _register_from(protocol_client, f"{ipv6_prefix}::3") == 429


async def test_approved_clients_leave_the_source_limit(
    protocol_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        oauth_provider_db, "OAUTH_PROVIDER_MAX_UNGRANTED_CLIENTS_PER_SOURCE_PER_HOUR", 1
    )
    sender = _public_ip()
    response = await protocol_client.post(
        "/oauth-provider/register",
        headers={"X-Forwarded-For": sender},
        json={
            "client_name": protocol_client.headers["X-Mcp-Test-Owner"],
            "redirect_uris": [_REDIRECT],
            "grant_types": ["authorization_code", "refresh_token"],
        },
    )
    assert response.status_code == 201, response.text
    client_id = response.json()["client_id"]
    assert await _register_from(protocol_client, sender) == 429
    code, verifier = await _authorize(protocol_client, client_id)
    exchange = await _exchange(protocol_client, client_id, code, verifier)
    assert exchange.status_code == 200, exchange.text
    assert await _register_from(protocol_client, sender) == 201


async def test_user_can_approve_a_limited_number_of_new_clients(
    protocol_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        oauth_provider_db, "OAUTH_PROVIDER_MAX_NEW_DYNAMIC_CLIENTS_PER_USER", 1
    )
    first_id = await _register(protocol_client)
    second_id = await _register(protocol_client)
    # Both approvals pass before either client redeems its code.
    first_code, first_verifier = await _authorize(protocol_client, first_id)
    second_code, second_verifier = await _authorize(protocol_client, second_id)

    first = await _exchange(protocol_client, first_id, first_code, first_verifier)
    assert first.status_code == 200, first.text
    second = await _exchange(protocol_client, second_id, second_code, second_verifier)
    assert second.status_code == 400, second.text
    assert second.json()["error"] == "invalid_grant"
    assert "new apps" in second.json()["error_description"]

    handle, _ = await _begin_authorization(protocol_client, second_id)
    details = await protocol_client.get(
        "/oauth-provider/consent", params={"request": handle}
    )
    refused = await protocol_client.post(
        "/oauth-provider/consent",
        headers={"Origin": _ORIGIN},
        json={
            "request_id": handle,
            "csrf_token": details.json()["csrf_token"],
            "decision": "allow",
        },
    )
    assert refused.status_code == 429, refused.text
    assert "new apps" in refused.text

    # A client that the user already approved does not count again.
    code, verifier = await _authorize(protocol_client, first_id)
    again = await _exchange(protocol_client, first_id, code, verifier)
    assert again.status_code == 200, again.text
