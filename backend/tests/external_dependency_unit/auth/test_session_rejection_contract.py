"""
The strategy's classification must survive the fastapi-users plumbing (which
collapses invalid tokens to None) and land as an error_code in the /me 403 body.
An unrecognized token's response also expires the cookie.
The classification matrix lives in test_session_token_strategy.py.
"""

import json
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import cast
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import Connection, text
from sqlalchemy.exc import ProgrammingError

import onyx.auth.users as auth_users
import onyx.server.manage.users as manage_users
from ee.onyx.auth.workspace_tokens import require_live_workspace
from ee.onyx.db import workspace_tokens
from ee.onyx.server.middleware import tenant_tracking
from onyx.auth.session_tokens import build_session_token_value, cookie_transport
from onyx.auth.users import TenantAwareRedisStrategy, current_chat_accessible_user
from onyx.configs.app_configs import REDIS_AUTH_KEY_PREFIX
from onyx.configs.constants import FASTAPI_USERS_AUTH_COOKIE_NAME
from onyx.db.engine import tenant_utils
from onyx.db.engine.sql_engine import SqlEngine
from onyx.db.models import User
from onyx.error_handling.exceptions import register_onyx_exception_handlers
from onyx.redis.redis_pool import get_raw_redis_client
from onyx.server.manage.users import router as user_router
from onyx.utils.logger import setup_logger
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.db.shard_test_utils import (
    create_schema,
    drop_schema,
)


@pytest.fixture
def app() -> FastAPI:
    fastapi_app = FastAPI()
    fastapi_app.include_router(user_router)
    register_onyx_exception_handlers(fastapi_app)

    @fastapi_app.get("/chat-accessible")
    def chat_accessible(
        user: User = Depends(current_chat_accessible_user),
    ) -> dict[str, str]:
        return {"user_id": str(user.id)}

    return fastapi_app


def _client(app: FastAPI, token: str) -> AsyncClient:
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver")
    client.cookies.set(FASTAPI_USERS_AUTH_COOKIE_NAME, token)
    return client


def _session_set_cookies(response: httpx.Response) -> list[str]:
    return [
        cookie
        for cookie in response.headers.get_list("set-cookie")
        if cookie.startswith(f"{FASTAPI_USERS_AUTH_COOKIE_NAME}=")
    ]


async def _assert_clears_session_cookie(response: httpx.Response) -> None:
    session_cookies = _session_set_cookies(response)
    assert len(session_cookies) == 1
    logout_response = await cookie_transport.get_logout_response()
    assert session_cookies[0] == logout_response.headers["set-cookie"]
    attributes = [part.strip() for part in session_cookies[0].split(";")]
    assert attributes[0] == f'{FASTAPI_USERS_AUTH_COOKIE_NAME}=""'
    assert "Max-Age=0" in attributes
    assert "Path=/" in attributes
    assert not any(part.lower().startswith("domain=") for part in attributes)
    assert not any(part.lower().startswith("expires=") for part in attributes)


@asynccontextmanager
async def _expired_session_token(user: User) -> AsyncIterator[str]:
    token = await TenantAwareRedisStrategy().write_token(user)
    redis = get_raw_redis_client()
    redis_key = REDIS_AUTH_KEY_PREFIX + token
    try:
        # Push the logical expiry into the past; the physical key stays put.
        raw_value = cast(bytes | None, redis.get(redis_key))
        assert raw_value is not None
        data = json.loads(raw_value)
        data["expires_at"] = (
            datetime.now(timezone.utc) - timedelta(minutes=5)
        ).isoformat()
        redis.set(redis_key, json.dumps(data), keepttl=True)
        yield token
    finally:
        redis.delete(redis_key)


def _enable_anonymous_access(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(manage_users, "anonymous_user_enabled", lambda **_: True)
    monkeypatch.setattr(auth_users, "anonymous_user_enabled", lambda **_: True)


@pytest.mark.asyncio
@pytest.mark.usefixtures("tenant_context")
async def test_expired_session_yields_403_with_expired_code(
    app: FastAPI, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("session_contract_expired")
    async with _expired_session_token(user) as token:
        async with _client(app, token) as client:
            response = await client.get("/me")

    assert response.status_code == 403
    assert response.json()["error_code"] == "SESSION_EXPIRED"
    # The cookie stays for the grace window so other tabs can name the reason.
    assert _session_set_cookies(response) == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("tenant_context", "db_session")
@pytest.mark.parametrize(
    "stored_value", [None, "not json"], ids=["absent", "unreadable"]
)
async def test_unrecognized_session_yields_403_and_clears_cookie(
    app: FastAPI, stored_value: str | None
) -> None:
    token = secrets.token_urlsafe()
    redis = get_raw_redis_client()
    redis_key = REDIS_AUTH_KEY_PREFIX + token
    if stored_value is not None:
        redis.set(redis_key, stored_value, ex=60)
    try:
        async with _client(app, token) as client:
            response = await client.get("/me")
    finally:
        redis.delete(redis_key)

    assert response.status_code == 403
    assert response.json()["error_code"] == "SESSION_UNRECOGNIZED"
    await _assert_clears_session_cookie(response)


@pytest.mark.asyncio
@pytest.mark.usefixtures("tenant_context", "db_session")
@pytest.mark.parametrize("path", ["/me", "/chat-accessible"])
async def test_anonymous_fallback_clears_unrecognized_cookie(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    _enable_anonymous_access(monkeypatch)

    async with _client(app, secrets.token_urlsafe()) as client:
        response = await client.get(path)

    assert response.status_code == 200
    await _assert_clears_session_cookie(response)


@pytest.mark.asyncio
@pytest.mark.usefixtures("tenant_context")
@pytest.mark.parametrize("path", ["/me", "/chat-accessible"])
async def test_anonymous_fallback_keeps_expired_cookie(
    app: FastAPI,
    make_test_user: MakeTestUser,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
) -> None:
    _enable_anonymous_access(monkeypatch)
    user = make_test_user("session_contract_expired")

    async with _expired_session_token(user) as token:
        async with _client(app, token) as client:
            response = await client.get(path)

    assert response.status_code == 200
    assert _session_set_cookies(response) == []


@pytest.mark.asyncio
async def test_session_outlives_workspace(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tenant_tracking, "MULTI_TENANT", True)
    monkeypatch.setattr(tenant_tracking, "is_tenant_gated", lambda _: False)
    app.add_middleware(tenant_tracking.tenant_id_middleware, logger=setup_logger())
    tenant_id = f"tenant_{uuid4()}"
    token = secrets.token_urlsafe()
    key = REDIS_AUTH_KEY_PREFIX + token
    redis = get_raw_redis_client()
    redis.set(
        key,
        build_session_token_value(
            user_id=str(uuid4()),
            tenant_id=tenant_id,
            issued_at=datetime.now(timezone.utc),
            expires_at=None,
        ),
        ex=300,
    )
    engine = SqlEngine.get_engine()
    try:
        async with _client(app, token) as client:
            create_schema(engine, tenant_id)
            try:
                # A missing table in a live workspace is a database error.
                with pytest.raises(ProgrammingError):
                    await client.get("/me")
                with (
                    patch.object(
                        tenant_tracking,
                        "require_live_workspace",
                        side_effect=TimeoutError,
                    ) as lookup,
                    pytest.raises(ProgrammingError),
                ):
                    await client.get("/me")
                lookup.assert_awaited_once_with(tenant_id)
            finally:
                drop_schema(engine, tenant_id)
            response = await client.get("/me")
            assert response.status_code == 401
            assert response.json()["error_code"] == "UNAUTHENTICATED"
    finally:
        redis.delete(key)


@pytest.mark.asyncio
async def test_only_authentication_limits_the_schema_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed: list[str] = []
    exists = tenant_utils.schema_exists_on_connection

    def record_timeout(connection: Connection, tenant_id: str) -> bool:
        observed.append(connection.execute(text("SHOW statement_timeout")).scalar_one())
        return exists(connection, tenant_id)

    monkeypatch.setattr(workspace_tokens, "schema_exists_on_connection", record_timeout)
    monkeypatch.setattr(tenant_utils, "schema_exists_on_connection", record_timeout)
    with SqlEngine.get_engine().connect() as connection:
        default = connection.execute(text("SHOW statement_timeout")).scalar_one()

    tenant = f"tenant_{uuid4()}"
    engine = SqlEngine.get_engine()
    create_schema(engine, tenant)
    try:
        assert tenant_utils.tenant_schema_exists(tenant)
        await require_live_workspace(tenant)
        assert tenant_utils.tenant_schema_exists(tenant)
    finally:
        drop_schema(engine, tenant)
    assert observed == [default, "2s", default]
