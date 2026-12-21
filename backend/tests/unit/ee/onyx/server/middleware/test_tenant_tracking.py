"""Tests for the api-server tenant-resolution middleware.

Focus: tenant resolution must **fail closed**. A transient Redis error during
the cookie- or Bearer-header session-token lookup must propagate (500), not get
swallowed into a silent default-schema fallback — otherwise a request could be
served against the wrong tenant. (Contrast license enforcement, which fails
*open*; tenant routing is a data-isolation boundary and must not.)
"""

import asyncio
import json
import secrets
import threading
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from anyio import fail_after, to_thread
from starlette.requests import Request
from starlette.testclient import TestClient
from starlette.types import Message, Receive, Scope, Send

from ee.onyx.auth import workspace_tokens
from ee.onyx.auth.users import generate_anonymous_user_jwt_token
from ee.onyx.server.middleware import tenant_tracking
from onyx.configs.constants import ANONYMOUS_USER_COOKIE_NAME
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.middleware import api_prefix

MODULE = "ee.onyx.server.middleware.tenant_tracking"


def _request(headers: dict[str, str] | None = None) -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    return Request({"type": "http", "method": "GET", "path": "/me", "headers": raw})


def test_custom_api_prefix_allowlist(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api_prefix, "APP_API_PREFIX", "v2")
    assert tenant_tracking._is_path_allowed("/v2/auth/login") is True
    assert tenant_tracking._is_path_allowed("/v2/chat") is False


def test_a_lapsed_playground_admin_can_still_talk_to_sales() -> None:
    assert tenant_tracking._is_path_allowed("/api/playground/trial/talk-to-sales")
    assert not tenant_tracking._is_path_allowed("/api/playground/onboarding")


@pytest.mark.parametrize("path", ["/health", "/health/ready", "/metrics"])
def test_probe_paths_skip_tenant_resolution_under_api_prefix(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """Probes must never reach the Redis session lookup, prefixed or not."""
    monkeypatch.setattr(api_prefix, "APP_API_PREFIX", "v2")
    stripped = api_prefix.strip_api_prefix(f"/v2{path}")
    assert stripped in tenant_tracking.TENANT_RESOLUTION_SKIP_PATHS


@pytest.mark.asyncio
@patch(f"{MODULE}.retrieve_auth_token_data_from_bearer")
@patch(f"{MODULE}.retrieve_auth_token_data_from_redis")
async def test_bearer_redis_error_propagates_not_default(
    mock_cookie: AsyncMock,
    mock_bearer: AsyncMock,
) -> None:
    """A Redis failure on the Bearer lookup must surface as 500, not fall back to
    the default schema (the bug the `finally` block used to mask)."""
    mock_cookie.return_value = None
    mock_bearer.side_effect = ValueError("redis down")

    req = _request({"Authorization": "Bearer opaque_session_token"})
    with pytest.raises(OnyxError) as exc:
        await tenant_tracking._get_tenant_id_from_request(req, MagicMock())
    assert exc.value.status_code == 500


@pytest.mark.asyncio
@patch(f"{MODULE}.retrieve_auth_token_data_from_redis")
async def test_invalid_tenant_id_in_session_is_a_bad_request(
    mock_cookie: AsyncMock,
) -> None:
    """The catch-all must not turn the 400 into a 500."""
    mock_cookie.return_value = {"tenant_id": "not a schema; drop"}

    with pytest.raises(OnyxError) as exc:
        await tenant_tracking._get_tenant_id_from_request(_request(), MagicMock())
    assert exc.value.status_code == 400


@pytest.mark.asyncio
@patch(f"{MODULE}.retrieve_auth_token_data_from_bearer")
@patch(f"{MODULE}.retrieve_auth_token_data_from_redis")
async def test_cookie_redis_error_propagates_not_default(
    mock_cookie: AsyncMock,
    mock_bearer: AsyncMock,
) -> None:
    """Same fail-closed guarantee for the pre-existing cookie path."""
    mock_cookie.side_effect = ValueError("redis down")

    req = _request()
    with pytest.raises(OnyxError) as exc:
        await tenant_tracking._get_tenant_id_from_request(req, MagicMock())
    assert exc.value.status_code == 500
    mock_bearer.assert_not_called()


@pytest.mark.asyncio
@patch(f"{MODULE}.retrieve_auth_token_data_from_bearer")
@patch(f"{MODULE}.retrieve_auth_token_data_from_redis")
async def test_bearer_resolves_tenant(
    mock_cookie: AsyncMock,
    mock_bearer: AsyncMock,
) -> None:
    """Happy path: a mobile Bearer token resolves its tenant from Redis."""
    mock_cookie.return_value = None
    mock_bearer.return_value = {"tenant_id": "tenant_dev"}

    req = _request({"Authorization": "Bearer opaque_session_token"})
    tenant_id = await tenant_tracking._get_tenant_id_from_request(req, MagicMock())
    assert tenant_id == "tenant_dev"


@pytest.mark.asyncio
@patch(f"{MODULE}.retrieve_auth_token_data_from_bearer")
@patch(f"{MODULE}.retrieve_auth_token_data_from_redis")
async def test_no_auth_has_no_workspace(
    mock_cookie: AsyncMock,
    mock_bearer: AsyncMock,
) -> None:
    mock_cookie.return_value = None
    mock_bearer.return_value = None

    req = _request()
    tenant_id = await tenant_tracking._get_tenant_id_from_request(req, MagicMock())
    assert tenant_id is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "authorization",
    [
        "Bearer onyx_pat_randompart",
        "Bearer on_randompart",
        "Bearer onyx_scim_randompart",
        "Bearer onyx_pat_.randompart",
        "on_randompart",
    ],
)
@patch(f"{MODULE}.retrieve_auth_token_data_from_bearer")
@patch(f"{MODULE}.retrieve_auth_token_data_from_redis")
async def test_a_workspace_token_without_a_workspace_is_unauthenticated(
    mock_cookie: AsyncMock,
    mock_bearer: AsyncMock,
    authorization: str,
) -> None:
    """The default schema holds no tokens, so the token lookup there would
    fail. The request gets 401 instead."""
    mock_cookie.return_value = None
    mock_bearer.return_value = None

    req = _request({"Authorization": authorization})
    with pytest.raises(OnyxError) as exc:
        await tenant_tracking._get_tenant_id_from_request(req, MagicMock())
    assert exc.value.status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "authorization", ["Bearer on_tenant_dev.random", "on_tenant_dev.random"]
)
async def test_an_api_key_selects_its_workspace(authorization: str) -> None:
    """API key authentication accepts the key with or without "Bearer "."""
    req = _request({"Authorization": authorization})
    with patch(f"{MODULE}.require_live_workspace") as verify:
        tenant_id = await tenant_tracking._get_tenant_id_from_request(req, MagicMock())
    assert tenant_id == "tenant_dev"
    verify.assert_awaited_once_with(tenant_id, req)


@pytest.mark.asyncio
@patch(f"{MODULE}.retrieve_auth_token_data_from_bearer")
@patch(f"{MODULE}.retrieve_auth_token_data_from_redis")
async def test_a_raw_pat_is_not_a_credential(
    mock_cookie: AsyncMock,
    mock_bearer: AsyncMock,
) -> None:
    """PAT authentication reads a PAT only after "Bearer "."""
    mock_cookie.return_value = None
    mock_bearer.return_value = None

    req = _request({"Authorization": "onyx_pat_randompart"})
    tenant_id = await tenant_tracking._get_tenant_id_from_request(req, MagicMock())
    assert tenant_id is None


@pytest.mark.asyncio
@patch(f"{MODULE}.retrieve_auth_token_data_from_bearer")
@patch(f"{MODULE}.retrieve_auth_token_data_from_redis")
async def test_a_session_token_with_a_workspace_token_prefix_resolves(
    mock_cookie: AsyncMock,
    mock_bearer: AsyncMock,
) -> None:
    """A random session token can start with a token prefix. Its session
    still selects the workspace."""
    mock_cookie.return_value = None
    mock_bearer.return_value = {"tenant_id": "tenant_dev"}

    req = _request({"Authorization": "Bearer on_sessiontoken"})
    tenant_id = await tenant_tracking._get_tenant_id_from_request(req, MagicMock())
    assert tenant_id == "tenant_dev"


@pytest.mark.asyncio
@patch(f"{MODULE}.retrieve_auth_token_data_from_bearer")
@patch(f"{MODULE}.retrieve_auth_token_data_from_redis")
async def test_client_supplied_cookie_cannot_select_a_workspace(
    mock_cookie: AsyncMock,
    mock_bearer: AsyncMock,
) -> None:
    """A bare cookie carries no proof of workspace membership."""
    mock_cookie.return_value = None
    mock_bearer.return_value = None

    req = _request({"cookie": "onyx_tid=tenant_victim"})
    tenant_id = await tenant_tracking._get_tenant_id_from_request(req, MagicMock())
    assert tenant_id is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload", [{}, {"tenant_id": "public"}, {"tenant_id": "tenant_template"}]
)
async def test_session_without_a_workspace_is_rejected(payload: dict[str, str]) -> None:
    with patch(f"{MODULE}.retrieve_auth_token_data_from_redis", return_value=payload):
        with pytest.raises(OnyxError) as exc:
            await tenant_tracking._get_tenant_id_from_request(_request(), MagicMock())
    assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_signed_anonymous_workspace_takes_precedence_over_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("ee.onyx.auth.users.USER_AUTH_SECRET", secrets.token_hex(32))
    cookie = generate_anonymous_user_jwt_token("tenant_dev")
    request = _request({"cookie": f"{ANONYMOUS_USER_COOKIE_NAME}={cookie}"})
    with patch(
        f"{MODULE}.retrieve_auth_token_data_from_redis",
        return_value={"tenant_id": "tenant_i-abc"},
    ):
        assert (
            await tenant_tracking._get_tenant_id_from_request(request, MagicMock())
            == "tenant_dev"
        )


# --- The read-only week ------------------------------------------------------


async def _send_through(
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    path: str,
    *,
    read_only: bool = True,
    gated: bool = False,
    lookup_fails: bool = False,
    playground: bool = True,
) -> tuple[bool, int | None, dict[str, object] | None, MagicMock]:
    """Runs one request through the middleware for tenant `tenant_ro`. Returns
    whether the app ran, the refusal's status and body, and the read-only
    lookup."""
    monkeypatch.setattr(tenant_tracking, "MULTI_TENANT", True)
    monkeypatch.setattr(tenant_tracking, "IS_PLAYGROUND", playground)
    monkeypatch.setattr(tenant_tracking, "is_tenant_gated", lambda _tenant: gated)
    lookup = MagicMock(
        side_effect=ConnectionError("cache down") if lookup_fails else None,
        return_value=read_only,
    )
    monkeypatch.setattr(tenant_tracking, "is_tenant_read_only", lookup)
    monkeypatch.setattr(
        tenant_tracking,
        "_get_tenant_id_from_request",
        AsyncMock(return_value="tenant_ro"),
    )
    app = AsyncMock()
    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    async def receive() -> Message:
        return {"type": "http.disconnect"}

    scope: Scope = {"type": "http", "method": method, "path": path, "headers": []}
    middleware = tenant_tracking.tenant_id_middleware(app, MagicMock())
    await middleware(scope, receive, send)
    if app.await_count:
        return True, None, None, lookup
    body = sent[1]["body"]
    assert isinstance(body, bytes)
    status = sent[0]["status"]
    assert isinstance(status, int)
    return False, status, json.loads(body), lookup


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS"])
async def test_a_read_only_tenant_reads_without_a_lookup(
    monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    ran, _, _, lookup = await _send_through(monkeypatch, method, "/api/chat/search")

    assert ran
    lookup.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
async def test_a_read_only_tenant_cannot_write(
    monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    ran, status, body, _ = await _send_through(
        monkeypatch, method, "/api/chat/send-chat-message"
    )

    assert not ran
    assert status == 403
    assert body is not None
    assert body["error_code"] == "TRIAL_READ_ONLY"
    # The web adds the way to sales to a playground refusal.
    assert body["policy"] == "playground"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    ["/api/auth/logout", "/api/playground/trial/talk-to-sales", "/api/admin/search"],
)
async def test_a_read_only_tenant_signs_out_and_asks_sales(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    ran, _, _, _ = await _send_through(monkeypatch, "POST", path)

    assert ran


@pytest.mark.asyncio
async def test_an_open_tenant_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    ran, _, _, _ = await _send_through(
        monkeypatch, "POST", "/api/chat/send-chat-message", read_only=False
    )

    assert ran


@pytest.mark.asyncio
async def test_a_cache_error_lets_the_write_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran, _, _, _ = await _send_through(
        monkeypatch, "POST", "/api/chat/send-chat-message", lookup_fails=True
    )

    assert ran


@pytest.mark.asyncio
async def test_a_gated_tenant_is_still_gated(monkeypatch: pytest.MonkeyPatch) -> None:
    ran, status, body, _ = await _send_through(
        monkeypatch, "POST", "/api/chat/send-chat-message", gated=True
    )

    assert not ran
    assert status == 402
    assert body is not None
    assert body["error_code"] == "SUBSCRIPTION_INACTIVE"


@pytest.mark.asyncio
async def test_cloud_writes_skip_the_read_only_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran, _, _, lookup = await _send_through(
        monkeypatch, "POST", "/api/chat/send-chat-message", playground=False
    )

    assert ran
    lookup.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/api/connector/oauth/callback/confluence",
        "/api/manage/connector/google-drive/callback",
        "/api/manage/admin/genai-api-key/validate",
    ],
)
async def test_a_read_only_tenant_cannot_run_a_get_that_writes(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    ran, status, body, _ = await _send_through(monkeypatch, "GET", path)

    assert not ran
    assert status == 403
    assert body is not None
    assert body["error_code"] == "TRIAL_READ_ONLY"


@pytest.mark.asyncio
@pytest.mark.parametrize("workspace", ["public", "tenant_template", "tenant_dev"])
async def test_workspace_token_requires_a_live_workspace(workspace: str) -> None:
    request = _request({"Authorization": f"Bearer onyx_pat_{workspace}.random"})
    with (
        patch.object(workspace_tokens, "check_workspace", return_value=False) as exists,
        patch.object(
            workspace_tokens, "get_cached_shard_for_tenant", return_value="shard"
        ),
    ):
        with pytest.raises(OnyxError) as exc:
            await tenant_tracking._get_tenant_id_from_request(request, MagicMock())
    assert exc.value.status_code == 401
    if workspace == "tenant_dev":
        exists.assert_called_once_with(
            "shard", workspace, await workspace_tokens._credential(request)
        )
    else:
        exists.assert_not_called()


@pytest.mark.asyncio
async def test_cancelled_admission_returns_the_slot() -> None:
    release = threading.Event()
    queued = MagicMock()
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(release.wait, 5)
        try:
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(0):
                    await workspace_tokens.run_auth_lookup(pool, queued)
        finally:
            release.set()
        async with asyncio.timeout(2):
            request_id = ContextVar("request_id", default="unset")
            request_id.set("next")
            assert (
                await workspace_tokens.run_auth_lookup(pool, request_id.get) == "next"
            )
            assert (
                await asyncio.get_running_loop().run_in_executor(pool, request_id.get)
                == "unset"
            )
    queued.assert_not_called()


@pytest.mark.asyncio
async def test_workspace_lookup_is_independent_of_sync_endpoint_capacity() -> None:
    shared = to_thread.current_default_thread_limiter()
    previous = shared.total_tokens
    shared.total_tokens = 1
    try:
        with (
            patch.object(
                workspace_tokens, "get_cached_shard_for_tenant", return_value="cached"
            ),
            patch.object(
                workspace_tokens, "check_workspace", return_value=True
            ) as check,
        ):
            async with shared, asyncio.timeout(2):
                await asyncio.create_task(
                    workspace_tokens.require_live_workspace("tenant_dev")
                )
            check.assert_called_once_with("cached", "tenant_dev", None)
    finally:
        shared.total_tokens = previous


@pytest.mark.asyncio
async def test_saturated_shard_does_not_block_other_workspaces() -> None:
    release = threading.Event()
    entered = asyncio.Event()
    loop = asyncio.get_running_loop()
    # One blocked query can exhaust the event loop's entire default executor.
    loop.set_default_executor(ThreadPoolExecutor(max_workers=1))

    def check(shard: str, tenant: str, credential: object) -> bool:
        if shard == "slow":
            loop.call_soon_threadsafe(entered.set)
            return release.wait(10)
        return shard == "healthy" and tenant == "tenant_dev" and credential is not None

    request = _request({"Authorization": "Bearer onyx_pat_tenant_dev.random"})
    with (
        patch.object(workspace_tokens, "pool_budget_for_shard", return_value=(4, 0)),
        patch.object(
            workspace_tokens,
            "get_cached_shard_for_tenant",
            side_effect=["slow", "healthy"],
        ),
        patch.object(workspace_tokens, "check_workspace", check),
        fail_after(3),
    ):
        slow = workspace_tokens._lookup_pool("slow")
        first = asyncio.create_task(
            workspace_tokens.require_live_workspace("tenant_i-a")
        )
        try:
            await entered.wait()
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            next_check = workspace_tokens.run_auth_lookup(slow, lambda: True)
            await workspace_tokens.require_live_workspace("tenant_dev", request)
            assert not next_check.done()
        finally:
            release.set()
        assert await next_check


@pytest.mark.parametrize(
    ("path", "media_type"),
    [
        ("/custom/scim/v2/Users", "application/scim+json"),
        ("/custom/scim/v20/Users", "application/json"),
        ("/custom/me", "application/json"),
    ],
)
def test_rejected_token_uses_route_error_format(
    monkeypatch: pytest.MonkeyPatch, path: str, media_type: str
) -> None:
    monkeypatch.setattr(api_prefix, "APP_API_PREFIX", "custom")
    monkeypatch.setattr(tenant_tracking, "MULTI_TENANT", True)
    middleware = tenant_tracking.tenant_id_middleware(AsyncMock(), MagicMock())
    response = TestClient(middleware).get(
        path, headers={"Authorization": "Bearer onyx_scim_public.invalid"}
    )
    assert response.status_code == 401
    assert response.headers["content-type"] == media_type
    if media_type == "application/json":
        assert response.json()["error_code"] == "UNAUTHENTICATED"


@pytest.mark.asyncio
@pytest.mark.parametrize("header", ["Authorization", "X-Onyx-Authorization"])
@pytest.mark.parametrize("prefix", ["Bearer ", ""])
async def test_legacy_key_hash_is_offloaded(header: str, prefix: str) -> None:
    request = _request({header: f"{prefix}dn_tenant_dev.secret"})
    main = threading.get_ident()

    def digest(token: str) -> str:
        assert token == "dn_tenant_dev.secret"
        assert threading.get_ident() != main
        return "digest"

    with (
        patch("onyx.auth.api_key.hash_api_key", side_effect=digest),
        patch.object(
            workspace_tokens, "get_cached_shard_for_tenant", return_value="test"
        ),
        patch.object(workspace_tokens, "check_workspace", return_value=True) as lookup,
    ):
        await workspace_tokens.require_live_workspace("tenant_dev", request)
        lookup.assert_called_once_with("test", "tenant_dev", ("api_key", "digest"))


def test_the_unsubscribe_link_ignores_the_browser_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its signed token says whose emails stop, so a session that cannot be
    read, or a lapsed or read-only workspace in it, must not block it."""

    async def resolve(*_args: object) -> str:
        raise OnyxError(OnyxErrorCode.INTERNAL_ERROR, "redis down")

    async def handler(_scope: Scope, _receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"unsubscribed"})

    monkeypatch.setattr(tenant_tracking, "MULTI_TENANT", True)
    monkeypatch.setattr(tenant_tracking, "_get_tenant_id_from_request", resolve)
    client = TestClient(tenant_tracking.tenant_id_middleware(handler, MagicMock()))

    response = client.post(
        "/api/email/unsubscribe?token=signed",
        cookies={"fastapiusersauth": "stale-session"},
    )

    assert response.status_code == 200
