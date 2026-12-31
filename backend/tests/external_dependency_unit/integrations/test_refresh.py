"""ensure_fresh_connection: one call per connection, temporary and permanent
errors, and each token endpoint source."""

import asyncio
import base64
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from logging import Logger, LoggerAdapter
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs
from uuid import uuid4

import httpx
import pytest
from redis.exceptions import ReadOnlyError
from sqlalchemy import Connection
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool

from onyx.auth import oauth_refresher
from onyx.auth.oauth_refresher import onyx_login_refresh_lock_name
from onyx.cache.factory import get_cache_backend
from onyx.cache.locks import cache_shared_lock
from onyx.db.engine.shard_routing import ShardLookupError
from onyx.db.engine.sql_engine import (
    SqlEngine,
    get_session_with_current_tenant,
    prepare_unpooled_session,
)
from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationConnectionStatus,
    IntegrationOAuthProviderMode,
    OAuthTokenEndpointAuthMethod,
    PluginInstallationPolicy,
)
from onyx.db.integration import get_integration_by_id
from onyx.db.integration_connection import (
    delete_connection__no_commit,
    get_connection_by_id,
    update_connection_secret__no_commit,
    upsert_connection__no_commit,
)
from onyx.db.models import Integration, IntegrationConnection, OAuthAccount, User
from onyx.integrations.call_credentials import (
    resolve_call_credentials,
    resolve_fresh_call_credentials,
    signed_in,
)
from onyx.integrations.connection_models import (
    OAUTH_CLIENT_INFO_KEY,
    OAUTH_METADATA_KEY,
    ConnectionSecret,
    ConnectionState,
    read_connection_secret,
)
from onyx.integrations.connections import (
    ConnectionProblem,
    _save_grant,
    ensure_fresh_connection,
    mark_sign_in_settings_changed,
    renew_connection,
    resolve_connection,
)
from onyx.integrations.models import CallCredentials
from onyx.integrations.unsaved_grant import UnsavedGrant, _entry, read_unsaved_grant
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import (
    give_access,
    make_app_integration,
    make_mcp_integration,
)
from tests.external_dependency_unit.integrations.conftest import (
    TOKEN_URL,
    FakeTokenEndpoint,
    add_connection,
    expired,
    far_future,
    new_oauth_client,
)

logger = setup_logger()


def _manual_integration(
    db_session: Session,
    token_endpoint_auth_method: OAuthTokenEndpointAuthMethod | None = None,
) -> Integration:
    return make_app_integration(
        db_session,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
        header_template={"Authorization": "Bearer {access_token}"},
        oauth_client=new_oauth_client(
            IntegrationOAuthProviderMode.MANUAL,
            client_id="client",
            client_secret="secret",
            token_endpoint_auth_method=token_endpoint_auth_method,
        ),
    )[0]


def _stale_secret() -> ConnectionSecret:
    return ConnectionSecret(
        access_token="old-access", refresh_token="old-refresh", token_type="Bearer"
    )


def test_two_concurrent_refreshes_make_one_call(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
) -> None:
    integration = _manual_integration(db_session)
    user = make_test_user("concurrent_refresh")
    connection = add_connection(
        db_session, integration, user.id, _stale_secret(), expires_at=expired()
    )
    token_endpoint.release = threading.Event()
    lock_attempts = threading.Semaphore(0)

    @contextmanager
    def counted_lock(
        lock_name: str,
        max_time_lock_held_s: float,
        wait_for_lock_s: float,
        logger: Logger | LoggerAdapter,
    ) -> Iterator[None]:
        lock_attempts.release()
        with cache_shared_lock(
            lock_name, max_time_lock_held_s, wait_for_lock_s, logger
        ):
            yield

    tenant_id = CURRENT_TENANT_ID_CONTEXTVAR.get()
    results: list[str | None] = []
    errors: list[BaseException] = []
    start = threading.Barrier(2, timeout=30)

    def refresh() -> None:
        token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
        try:
            with get_session_with_current_tenant() as session:
                own_connection = get_connection_by_id(session, connection.id)
                own_integration = get_integration_by_id(integration.id, session)
                assert own_connection is not None and own_integration is not None
                start.wait()
                fresh = ensure_fresh_connection(
                    own_connection, own_integration, session
                )
                assert fresh is not None
                results.append(read_connection_secret(fresh).access_token)
        except BaseException as error:
            errors.append(error)
            # A blocked peer raises BrokenBarrierError instead of hanging.
            start.abort()
        finally:
            CURRENT_TENANT_ID_CONTEXTVAR.reset(token)

    threads = [threading.Thread(target=refresh) for _ in range(2)]
    with patch("onyx.integrations.connections.cache_shared_lock", counted_lock):
        for thread in threads:
            thread.start()
        # Both callers saw the stale token and asked for the lock while the
        # first one still waits for its token response.
        assert token_endpoint.entered.wait(timeout=30)
        assert lock_attempts.acquire(timeout=30)
        assert lock_attempts.acquire(timeout=30)
        token_endpoint.release.set()
        for thread in threads:
            thread.join(timeout=60)

    assert not errors
    assert len(token_endpoint.requests) == 1
    assert results == ["new-access", "new-access"]
    body = parse_qs(token_endpoint.requests[0].content.decode())
    assert body["grant_type"] == ["refresh_token"]
    assert body["refresh_token"] == ["old-refresh"]
    assert body["client_id"] == ["client"]
    assert str(token_endpoint.requests[0].url) == TOKEN_URL

    db_session.refresh(connection)
    secret = read_connection_secret(connection)
    assert secret.refresh_token == "new-refresh"
    assert connection.expires_at is not None and connection.expires_at > expired()


def _sign_in_during_refresh(
    integration: Integration, user: User, token_endpoint: FakeTokenEndpoint
) -> Callable[..., httpx.Response]:
    """A token endpoint that lets an OAuth callback store a new grant while
    the refresh waits for the response."""

    def send(request: httpx.Request, *, mcp: bool) -> httpx.Response:
        with get_session_with_current_tenant() as session:
            upsert_connection__no_commit(
                session,
                integration_id=integration.id,
                user_id=user.id,
                secret=ConnectionSecret(
                    access_token="callback-access", refresh_token="callback-refresh"
                ).model_dump(mode="json"),
                expires_at=far_future(),
                granted_scopes=None,
            )
            session.commit()
        return token_endpoint.send(request, mcp=mcp)

    return send


@pytest.mark.parametrize("status_code", [200, 400], ids=["refreshed", "refused"])
def test_refresh_result_does_not_replace_a_newer_sign_in(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
    status_code: int,
) -> None:
    integration = _manual_integration(db_session)
    user = make_test_user("refresh_race")
    connection = add_connection(
        db_session, integration, user.id, _stale_secret(), expires_at=expired()
    )
    token_endpoint.status_code = status_code
    if status_code != 200:
        token_endpoint.body = {"error": "invalid_grant"}

    with patch(
        "onyx.integrations.connections._send_token_request",
        _sign_in_during_refresh(integration, user, token_endpoint),
    ):
        ensure_fresh_connection(connection, integration, db_session)

    assert len(token_endpoint.requests) == 1
    db_session.expire_all()
    kept = get_connection_by_id(db_session, connection.id)
    assert kept is not None
    assert kept.status is IntegrationConnectionStatus.CONNECTED
    assert read_connection_secret(kept).access_token == "callback-access"


def test_refresh_result_does_not_undo_a_sign_in_settings_change(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
) -> None:
    integration = _manual_integration(db_session)
    user = make_test_user("refresh_settings_change")
    connection = add_connection(
        db_session, integration, user.id, _stale_secret(), expires_at=expired()
    )

    def send(request: httpx.Request, *, mcp: bool) -> httpx.Response:
        with get_session_with_current_tenant() as session:
            mark_sign_in_settings_changed(integration.id, session)
            session.commit()
        return token_endpoint.send(request, mcp=mcp)

    with patch("onyx.integrations.connections._send_token_request", send):
        ensure_fresh_connection(connection, integration, db_session)

    assert len(token_endpoint.requests) == 1
    db_session.expire_all()
    kept = get_connection_by_id(db_session, connection.id)
    assert kept is not None
    assert kept.status is IntegrationConnectionStatus.NEEDS_RECONNECT
    assert read_connection_secret(kept).access_token == "old-access"


@pytest.mark.parametrize("status_code", [200, 400], ids=["refreshed", "refused"])
def test_refresh_does_not_commit_or_discard_the_work_of_the_caller(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
    status_code: int,
) -> None:
    integration = _manual_integration(db_session)
    name = integration.name
    user = make_test_user("refresh_caller_session")
    connection = add_connection(
        db_session, integration, user.id, _stale_secret(), expires_at=expired()
    )
    token_endpoint.status_code = status_code
    if status_code != 200:
        token_endpoint.body = {"error": "invalid_grant"}
    integration.name = f"{name} renamed"

    fresh = ensure_fresh_connection(connection, integration, db_session)

    assert fresh is not None
    if status_code == 200:
        assert read_connection_secret(fresh).access_token == "new-access"
    else:
        assert fresh.status is IntegrationConnectionStatus.NEEDS_RECONNECT
    assert integration.name == f"{name} renamed"
    db_session.rollback()
    assert integration.name == name


@pytest.mark.parametrize(
    ("configured", "basic"),
    [(None, False), (OAuthTokenEndpointAuthMethod.CLIENT_SECRET_BASIC, True)],
    ids=["automatic", "http_basic"],
)
def test_refresh_with_the_token_url_follows_the_client_authentication_setting(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
    configured: OAuthTokenEndpointAuthMethod | None,
    basic: bool,
) -> None:
    integration = _manual_integration(db_session, configured)
    user = make_test_user("token_url_client_authentication")
    connection = add_connection(
        db_session, integration, user.id, _stale_secret(), expires_at=expired()
    )

    ensure_fresh_connection(connection, integration, db_session)

    assert len(token_endpoint.requests) == 1
    request = token_endpoint.requests[0]
    body = parse_qs(request.content.decode())
    assert body["client_id"] == ["client"]
    if basic:
        assert request.headers["Authorization"] == (
            "Basic " + base64.b64encode(b"client:secret").decode()
        )
        assert "client_secret" not in body
    else:
        assert "Authorization" not in request.headers
        assert body["client_secret"] == ["secret"]


def test_fresh_token_makes_no_call(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
) -> None:
    integration = _manual_integration(db_session)
    user = make_test_user("fresh_token")
    connection = add_connection(
        db_session, integration, user.id, _stale_secret(), expires_at=far_future()
    )
    ensure_fresh_connection(connection, integration, db_session)
    assert token_endpoint.requests == []


def test_a_renewable_expired_token_is_signed_in_without_a_call(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
) -> None:
    integration = _manual_integration(db_session)
    give_access(db_session, [integration])
    user = make_test_user("renewable_signed_in")
    add_connection(
        db_session, integration, user.id, _stale_secret(), expires_at=expired()
    )
    assert signed_in(integration.id, user, db_session)
    assert token_endpoint.requests == []


def test_dead_refresh_token_needs_reconnect_and_keeps_row(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
) -> None:
    integration = _manual_integration(db_session)
    user = make_test_user("dead_refresh")
    connection = add_connection(
        db_session, integration, user.id, _stale_secret(), expires_at=expired()
    )
    token_endpoint.status_code = 400
    token_endpoint.body = {"error": "invalid_grant"}

    result = resolve_connection(integration, user, db_session)

    assert isinstance(result, ConnectionProblem)
    assert result.code is ConnectionState.NEEDS_RECONNECT
    assert "invalid_grant" in result.reason
    kept = get_connection_by_id(db_session, connection.id)
    assert kept is not None
    assert kept.status is IntegrationConnectionStatus.NEEDS_RECONNECT
    assert kept.status_reason == result.reason
    assert read_connection_secret(kept).refresh_token == "old-refresh"

    # A row that needs reconnect is not refreshed again.
    resolve_connection(integration, user, db_session)
    assert len(token_endpoint.requests) == 1


def test_temporary_error_keeps_token(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
) -> None:
    integration = _manual_integration(db_session)
    user = make_test_user("temporary_refresh")
    connection = add_connection(
        db_session, integration, user.id, _stale_secret(), expires_at=expired()
    )
    token_endpoint.status_code = 503
    token_endpoint.body = {"error": "temporarily_unavailable"}

    ensure_fresh_connection(connection, integration, db_session)

    db_session.refresh(connection)
    assert connection.status is IntegrationConnectionStatus.CONNECTED
    assert read_connection_secret(connection).access_token == "old-access"
    assert len(token_endpoint.requests) == 1


def test_client_error_keeps_the_connection_connected(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
) -> None:
    integration = _manual_integration(db_session)
    user = make_test_user("invalid_client_refresh")
    connection = add_connection(
        db_session, integration, user.id, _stale_secret(), expires_at=expired()
    )
    token_endpoint.status_code = 401
    token_endpoint.body = {"error": "invalid_client"}

    ensure_fresh_connection(connection, integration, db_session)

    db_session.refresh(connection)
    assert connection.status is IntegrationConnectionStatus.CONNECTED
    assert len(token_endpoint.requests) == 1


def test_connection_deleted_during_the_lock_wait_is_not_connected(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
) -> None:
    integration = _manual_integration(db_session)
    user = make_test_user("deleted_during_refresh")
    add_connection(
        db_session, integration, user.id, _stale_secret(), expires_at=expired()
    )

    @contextmanager
    def lock_after_a_disconnect(*_: object, **__: object) -> Iterator[None]:
        with get_session_with_current_tenant() as other_session:
            delete_connection__no_commit(other_session, integration.id, user.id)
            other_session.commit()
        yield

    with patch(
        "onyx.integrations.connections.cache_shared_lock", lock_after_a_disconnect
    ):
        result = resolve_connection(integration, user, db_session)

    assert isinstance(result, ConnectionProblem)
    assert result.code is ConnectionState.NOT_CONNECTED
    assert token_endpoint.requests == []


@pytest.mark.parametrize("status_code", [200, 400], ids=["refreshed", "refused"])
def test_connection_deleted_during_the_token_request_is_not_connected(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
    status_code: int,
) -> None:
    integration = _manual_integration(db_session)
    user = make_test_user("deleted_during_token_request")
    connection = add_connection(
        db_session, integration, user.id, _stale_secret(), expires_at=expired()
    )
    token_endpoint.status_code = status_code
    if status_code != 200:
        token_endpoint.body = {"error": "invalid_grant"}

    def send(request: httpx.Request, *, mcp: bool) -> httpx.Response:
        with get_session_with_current_tenant() as other_session:
            delete_connection__no_commit(other_session, integration.id, user.id)
            other_session.commit()
        return token_endpoint.send(request, mcp=mcp)

    with patch("onyx.integrations.connections._send_token_request", send):
        assert ensure_fresh_connection(connection, integration, db_session) is None
        result = resolve_connection(integration, user, db_session)

    assert isinstance(result, ConnectionProblem)
    assert result.code is ConnectionState.NOT_CONNECTED


def _expired_call(
    db_session: Session, integration: Integration, user: User
) -> CallCredentials:
    """What a chat tool holds when its token expired after the turn started."""
    give_access(db_session, [integration])
    add_connection(
        db_session, integration, user.id, _stale_secret(), expires_at=expired()
    )
    call = resolve_call_credentials(integration, user, db_session, refresh=False)
    assert isinstance(call, CallCredentials)
    # The session of the test gives its connection back to the pool.
    db_session.commit()
    return call


def _pool() -> QueuePool:
    pool = SqlEngine.get_engine().pool
    assert isinstance(pool, QueuePool)
    return pool


@pytest.mark.parametrize("kind", ["api", "mcp"])
def test_a_call_holds_no_database_connection_during_the_token_request(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
    kind: str,
) -> None:
    integration = (
        _manual_integration(db_session)
        if kind == "api"
        else _discovery_mcp_integration(db_session)
    )
    user = make_test_user("no_connection_during_request")
    call = _expired_call(db_session, integration, user)
    in_use = _pool().checkedout()
    in_use_during_request: list[int] = []

    def send(request: httpx.Request, *, mcp: bool) -> httpx.Response:
        in_use_during_request.append(_pool().checkedout())
        return token_endpoint.send(request, mcp=mcp)

    with patch("onyx.integrations.connections._send_token_request", send):
        fresh = resolve_fresh_call_credentials(call, user.id)

    assert isinstance(fresh, CallCredentials)
    assert fresh.headers["Authorization"] == "Bearer new-access"
    assert in_use_during_request == [in_use]


@pytest.mark.parametrize("lost_connections", [0, 1])
def test_a_new_refresh_token_is_saved_when_the_pool_is_full(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
    lost_connections: int,
) -> None:
    """The service ended the old refresh token with its answer, so the save
    must not wait for a connection of the pool, or fail for it."""
    integration = _manual_integration(db_session)
    user = make_test_user("save_with_a_full_pool")
    connection = add_connection(
        db_session, integration, user.id, _stale_secret(), expires_at=expired()
    )
    db_session.commit()
    taken: list[Connection] = []
    in_use_at_save: list[int] = []

    routing = patch(
        "onyx.db.engine.sql_engine.get_engine_for_tenant",
        side_effect=ShardLookupError("catalog down"),
    )

    def send(request: httpx.Request, *, mcp: bool) -> httpx.Response:
        while _pool().checkedin():
            taken.append(SqlEngine.get_engine().connect())
        # Nothing finds the database of the tenant after the request.
        routing.start()
        return token_endpoint.send(request, mcp=mcp)

    def save(*args: Any, **kwargs: Any) -> None:
        in_use_at_save.append(_pool().checkedout())
        if len(in_use_at_save) <= lost_connections:
            raise OperationalError("save", {}, Exception("connection lost"))
        update_connection_secret__no_commit(*args, **kwargs)

    try:
        with (
            patch("onyx.integrations.connections._send_token_request", send),
            patch(
                "onyx.integrations.connections.update_connection_secret__no_commit",
                save,
            ),
            patch("onyx.integrations.connections.time"),
        ):
            renew_connection(connection.id, user.id, integration)
        # No save took a connection of the pool.
        assert in_use_at_save == [len(taken)] * (lost_connections + 1)
    finally:
        routing.stop()
        for held in taken:
            held.close()

    db_session.refresh(connection)
    assert read_connection_secret(connection).refresh_token == "new-refresh"
    assert len(token_endpoint.requests) == 1


@pytest.mark.parametrize("refused", [3, 100], ids=["for_some_seconds", "longer"])
def test_a_new_refresh_token_is_saved_when_the_database_takes_no_new_connection(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
    refused: int,
) -> None:
    """The database is at its connection limit when the answer arrives. The
    save waits between its tries, and only the last one uses the pool."""
    integration = _manual_integration(db_session)
    user = make_test_user("save_with_no_new_connection")
    connection = add_connection(
        db_session, integration, user.id, _stale_secret(), expires_at=expired()
    )
    tries = 0

    def open_session() -> AbstractContextManager[Session]:
        nonlocal tries
        tries += 1
        if tries <= refused:
            raise OperationalError("connect", {}, Exception("too many clients"))
        return prepare_unpooled_session()()

    with (
        patch(
            "onyx.integrations.connections.prepare_unpooled_session",
            return_value=open_session,
        ),
        patch("onyx.integrations.connections.time") as clock,
    ):
        fresh = ensure_fresh_connection(connection, integration, db_session)

    assert fresh is not None
    assert read_connection_secret(fresh).refresh_token == "new-refresh"
    assert len(token_endpoint.requests) == 1
    waits = [call.args[0] for call in clock.sleep.call_args_list]
    assert waits[:4] == [0.0, 1.0, 3.0, 6.0]
    assert tries == 4


class _Killed(BaseException):
    """The process ends."""


def _row_with_an_unsaved_grant(
    db_session: Session, user: User, token_endpoint: FakeTokenEndpoint
) -> tuple[Integration, IntegrationConnection]:
    """A connection whose renewed grant did not reach the database: the process
    ended between the answer of the service and the save."""
    integration = _manual_integration(db_session)
    connection = add_connection(
        db_session, integration, user.id, _stale_secret(), expires_at=expired()
    )
    with (
        patch("onyx.integrations.connections._save_grant", side_effect=_Killed),
        pytest.raises(_Killed),
    ):
        renew_connection(connection.id, user.id, integration)
    db_session.refresh(connection)
    assert read_connection_secret(connection).refresh_token == "old-refresh"
    assert len(token_endpoint.requests) == 1
    # The service ended the old refresh token.
    token_endpoint.status_code = 400
    token_endpoint.body = {"error": "invalid_grant"}
    return integration, connection


def test_the_next_renewal_saves_a_grant_that_was_not_saved(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
) -> None:
    user = make_test_user("unsaved_grant")
    integration, connection = _row_with_an_unsaved_grant(
        db_session, user, token_endpoint
    )

    fresh = ensure_fresh_connection(connection, integration, db_session)

    assert fresh is not None
    assert read_connection_secret(fresh).refresh_token == "new-refresh"
    assert fresh.status is IntegrationConnectionStatus.CONNECTED
    assert len(token_endpoint.requests) == 1
    assert read_unsaved_grant(connection.id, _stale_secret()) is None


def test_a_save_that_fails_for_long_leaves_the_grant_for_the_next_renewal(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
) -> None:
    integration = _manual_integration(db_session)
    user = make_test_user("save_fails_for_long")
    call = _expired_call(db_session, integration, user)

    with (
        patch("onyx.integrations.connections.time"),
        patch(
            "onyx.integrations.connections._save_grant",
            side_effect=OperationalError(
                "save", {"secret": "new-refresh"}, Exception()
            ),
        ),
    ):
        failed = resolve_fresh_call_credentials(call, user.id)
    later = resolve_fresh_call_credentials(call, user.id)

    assert isinstance(failed, ConnectionProblem)
    assert failed.retry_later
    assert isinstance(later, CallCredentials)
    assert later.headers["Authorization"] == "Bearer new-access"
    assert len(token_endpoint.requests) == 1


@pytest.mark.parametrize("change", ["reconnect", "settings", "disconnect"])
def test_an_unsaved_grant_does_not_replace_a_later_change(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
    change: str,
) -> None:
    user = make_test_user(f"unsaved_grant_{change}")
    integration, connection = _row_with_an_unsaved_grant(
        db_session, user, token_endpoint
    )
    connection_id = connection.id
    if change == "settings":
        mark_sign_in_settings_changed(integration.id, db_session)
    if change == "disconnect":
        delete_connection__no_commit(db_session, integration.id, user.id)
    db_session.commit()
    if change == "reconnect":
        add_connection(
            db_session,
            integration,
            user.id,
            ConnectionSecret(access_token="mine", refresh_token="mine-refresh"),
            expires_at=far_future(),
        )

    renew_connection(connection_id, user.id, integration)
    renew_connection(connection_id, user.id, integration, rejected=change == "settings")

    db_session.expire_all()
    kept = get_connection_by_id(db_session, connection_id)
    if change == "disconnect":
        assert kept is None
    else:
        assert kept is not None
        assert read_connection_secret(kept).refresh_token == (
            "mine-refresh" if change == "reconnect" else "old-refresh"
        )
    assert len(token_endpoint.requests) == 1


def test_an_expired_unsaved_grant_is_saved_once_while_the_cache_takes_no_writes(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
) -> None:
    """The service keeps the refresh token, the grant that waits has expired,
    and the cache answers reads only, so its entry stays after the save."""
    token_endpoint.body = {
        "access_token": "waited",
        "refresh_token": "old-refresh",
        "expires_in": 1,
    }
    user = make_test_user("unsaved_grant_read_only_cache")
    integration, connection = _row_with_an_unsaved_grant(
        db_session, user, token_endpoint
    )
    token_endpoint.status_code = 200
    token_endpoint.body = {"access_token": "latest", "expires_in": 3600}
    read_only = MagicMock(wraps=get_cache_backend())
    read_only.set.side_effect = read_only.delete.side_effect = ReadOnlyError()
    saves: list[str | None] = []

    def save(connection_id: int, record: Any, grant: UnsavedGrant, db: Session) -> None:
        saves.append(grant.secret.access_token)
        assert len(saves) < 5, "the renewal does not end"
        _save_grant(connection_id, record, grant, db)

    with (
        patch(
            "onyx.integrations.unsaved_grant.get_cache_backend", lambda **_: read_only
        ),
        patch("onyx.integrations.connections._save_grant", save),
    ):
        renew_connection(connection.id, user.id, integration)

    assert saves == ["waited", "latest"]
    assert len(token_endpoint.requests) == 2
    db_session.refresh(connection)
    assert read_connection_secret(connection).access_token == "latest"


def test_an_unsaved_grant_does_not_replace_a_reconnect_with_the_same_refresh_token(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
) -> None:
    user = make_test_user("unsaved_grant_same_refresh_token")
    integration, connection = _row_with_an_unsaved_grant(
        db_session, user, token_endpoint
    )
    add_connection(
        db_session,
        integration,
        user.id,
        ConnectionSecret(access_token="reconnected", refresh_token="old-refresh"),
        expires_at=far_future(),
    )
    token_endpoint.status_code = 200
    token_endpoint.body = {"access_token": "latest", "expires_in": 3600}

    # A source refused the token of the reconnect.
    renew_connection(connection.id, user.id, integration, rejected=True)

    assert len(token_endpoint.requests) == 2
    db_session.refresh(connection)
    assert read_connection_secret(connection).access_token == "latest"


def test_an_unsaved_grant_is_not_readable_in_the_cache(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
) -> None:
    user = make_test_user("unsaved_grant_sealed")
    _, connection = _row_with_an_unsaved_grant(db_session, user, token_endpoint)
    old = _stale_secret()
    name, _ = _entry(connection.id, old)

    sealed = get_cache_backend().get(name)

    assert sealed is not None
    for value in (b"new-access", b"new-refresh", b"old-refresh"):
        assert value not in sealed
    for other in ({"access_token": "another"}, {"refresh_token": "another"}):
        changed = old.model_copy(update=other)
        assert read_unsaved_grant(connection.id, changed) is None
    # Another connection does not get it, also with the same tokens.
    assert read_unsaved_grant(connection.id + 1, old) is None
    # An entry that does not open must not stop the renewals.
    get_cache_backend().set(name, b"broken", ex=60)
    assert read_unsaved_grant(connection.id, old) is None


def test_a_call_whose_access_ends_during_the_token_request_does_not_resolve(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
) -> None:
    integration = _manual_integration(db_session)
    user = make_test_user("access_ends_during_request")
    call = _expired_call(db_session, integration, user)

    def send(request: httpx.Request, *, mcp: bool) -> httpx.Response:
        integration.installation_policy = PluginInstallationPolicy.NOT_AVAILABLE
        db_session.commit()
        return token_endpoint.send(request, mcp=mcp)

    with patch("onyx.integrations.connections._send_token_request", send):
        result = resolve_fresh_call_credentials(call, user.id)

    assert isinstance(result, ConnectionProblem)
    assert result.code is ConnectionState.NOT_SET_UP


def test_a_call_asks_a_failing_token_endpoint_once(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
) -> None:
    integration = _manual_integration(db_session)
    user = make_test_user("one_request_for_a_call")
    call = _expired_call(db_session, integration, user)
    token_endpoint.status_code = 503

    result = resolve_fresh_call_credentials(call, user.id)

    assert isinstance(result, ConnectionProblem)
    assert result.retry_later
    assert len(token_endpoint.requests) == 1


def test_expired_token_after_a_temporary_refresh_error_is_not_used(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
) -> None:
    integration = _manual_integration(db_session)
    user = make_test_user("expired_after_temporary_error")
    connection = add_connection(
        db_session, integration, user.id, _stale_secret(), expires_at=expired()
    )
    token_endpoint.status_code = 503
    token_endpoint.body = {"error": "temporarily_unavailable"}

    result = resolve_connection(integration, user, db_session)

    assert isinstance(result, ConnectionProblem)
    assert result.code is ConnectionState.NEEDS_RECONNECT
    db_session.refresh(connection)
    # The row stays connected, so the next call tries the refresh again.
    assert connection.status is IntegrationConnectionStatus.CONNECTED
    resolve_connection(integration, user, db_session)
    assert len(token_endpoint.requests) == 2


def test_expired_token_without_refresh_token_needs_reconnect(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
) -> None:
    integration = _manual_integration(db_session)
    user = make_test_user("no_refresh_token")
    connection = add_connection(
        db_session,
        integration,
        user.id,
        ConnectionSecret(access_token="old"),
        expires_at=expired(),
    )
    ensure_fresh_connection(connection, integration, db_session)
    assert connection.status is IntegrationConnectionStatus.NEEDS_RECONNECT
    assert token_endpoint.requests == []


_SDK_TOKEN_URL = "https://mcp-auth.example.test/oauth/token"


_REDIRECT_URI = "https://onyx.example.test/mcp/oauth/callback"
_PUBLIC_DCR_CLIENT: dict[str, object] = {
    "client_id": "mcp-client",
    "redirect_uris": [_REDIRECT_URI],
    "token_endpoint_auth_method": "none",
}


def _discovery_mcp_integration(
    db_session: Session,
    *,
    client_info: dict[str, object] | None = _PUBLIC_DCR_CLIENT,
    client_secret: str | None = None,
    token_endpoint_auth_methods_supported: list[str] | None = None,
    token_endpoint_auth_method: OAuthTokenEndpointAuthMethod | None = None,
) -> Integration:
    """A client with the registration ``client_info``, or without one an
    entered client."""
    metadata: dict[str, object] = {
        "issuer": "https://mcp-auth.example.test",
        "authorization_endpoint": "https://mcp-auth.example.test/authorize",
        "token_endpoint": _SDK_TOKEN_URL,
    }
    if token_endpoint_auth_methods_supported is not None:
        metadata["token_endpoint_auth_methods_supported"] = (
            token_endpoint_auth_methods_supported
        )
    registration: dict[str, object] = {OAUTH_METADATA_KEY: metadata}
    if client_info is not None:
        registration[OAUTH_CLIENT_INFO_KEY] = client_info
    return make_mcp_integration(
        db_session,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
        oauth_client=new_oauth_client(
            IntegrationOAuthProviderMode.DISCOVERY,
            client_id="mcp-client",
            client_secret=client_secret,
            registration=registration,
            token_endpoint_auth_method=token_endpoint_auth_method,
        ),
    )[0]


def test_mcp_refresh_uses_sdk_request(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
) -> None:
    integration = _discovery_mcp_integration(db_session)
    user: User = make_test_user("mcp_refresh")
    connection = add_connection(
        db_session, integration, user.id, _stale_secret(), expires_at=expired()
    )
    ensure_fresh_connection(connection, integration, db_session)

    assert len(token_endpoint.requests) == 1
    request = token_endpoint.requests[0]
    assert str(request.url) == _SDK_TOKEN_URL
    body = parse_qs(request.content.decode())
    assert body["refresh_token"] == ["old-refresh"]
    assert body["client_id"] == ["mcp-client"]
    assert read_connection_secret(connection).access_token == "new-access"


@pytest.mark.parametrize(
    ("configured", "supported", "basic"),
    [
        (None, ["client_secret_basic"], True),
        (None, None, False),
        (
            OAuthTokenEndpointAuthMethod.CLIENT_SECRET_BASIC,
            ["client_secret_post"],
            True,
        ),
        (
            OAuthTokenEndpointAuthMethod.CLIENT_SECRET_POST,
            ["client_secret_basic"],
            False,
        ),
    ],
    ids=[
        "automatic_server_lists_only_basic",
        "automatic_no_list",
        "http_basic_server_lists_only_post",
        "request_body_server_lists_only_basic",
    ],
)
def test_mcp_refresh_of_an_entered_client_follows_the_setting_else_the_server(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
    configured: OAuthTokenEndpointAuthMethod | None,
    supported: list[str] | None,
    basic: bool,
) -> None:
    integration = _discovery_mcp_integration(
        db_session,
        client_info=None,
        client_secret="entered:secret",
        token_endpoint_auth_methods_supported=supported,
        token_endpoint_auth_method=configured,
    )
    user: User = make_test_user("mcp_refresh_entered_client")
    connection = add_connection(
        db_session, integration, user.id, _stale_secret(), expires_at=expired()
    )

    ensure_fresh_connection(connection, integration, db_session)

    assert len(token_endpoint.requests) == 1
    request = token_endpoint.requests[0]
    body = parse_qs(request.content.decode())
    assert body["client_id"] == ["mcp-client"]
    if basic:
        assert (
            request.headers["Authorization"]
            == "Basic " + base64.b64encode(b"mcp-client:entered%3Asecret").decode()
        )
        assert "client_secret" not in body
    else:
        assert "Authorization" not in request.headers
        assert body["client_secret"] == ["entered:secret"]
    assert read_connection_secret(connection).access_token == "new-access"


def test_mcp_refresh_of_a_registration_without_a_method_follows_the_server(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
) -> None:
    integration = _discovery_mcp_integration(
        db_session,
        client_info={
            "client_id": "mcp-client",
            "client_secret": "registered-secret",
            "redirect_uris": [_REDIRECT_URI],
        },
        client_secret="registered-secret",
        token_endpoint_auth_methods_supported=["client_secret_basic"],
    )
    user: User = make_test_user("mcp_refresh_registration_without_method")
    connection = add_connection(
        db_session, integration, user.id, _stale_secret(), expires_at=expired()
    )

    ensure_fresh_connection(connection, integration, db_session)

    assert len(token_endpoint.requests) == 1
    request = token_endpoint.requests[0]
    assert request.headers["Authorization"] == (
        "Basic " + base64.b64encode(b"mcp-client:registered-secret").decode()
    )
    assert "client_secret" not in parse_qs(request.content.decode())


def test_mcp_refresh_reads_form_encoded_responses(
    db_session: Session,
    make_test_user: MakeTestUser,
    token_endpoint: FakeTokenEndpoint,
) -> None:
    integration = _discovery_mcp_integration(db_session)
    token_endpoint.form_encoded = True
    rotated = make_test_user("mcp_refresh_form")
    rotated_connection = add_connection(
        db_session, integration, rotated.id, _stale_secret(), expires_at=expired()
    )

    ensure_fresh_connection(rotated_connection, integration, db_session)

    secret = read_connection_secret(rotated_connection)
    assert (secret.access_token, secret.refresh_token) == ("new-access", "new-refresh")
    assert rotated_connection.expires_at is not None

    rejected = make_test_user("mcp_refresh_form_rejected")
    rejected_connection = add_connection(
        db_session, integration, rejected.id, _stale_secret(), expires_at=expired()
    )
    token_endpoint.status_code = 400
    token_endpoint.body = {"error": "invalid_grant"}

    problem = resolve_connection(integration, rejected, db_session)

    assert isinstance(problem, ConnectionProblem)
    assert problem.code is ConnectionState.NEEDS_RECONNECT
    assert "invalid_grant" in problem.reason
    db_session.refresh(rejected_connection)
    assert rejected_connection.status is IntegrationConnectionStatus.NEEDS_RECONNECT


def test_web_login_refresh_waits_for_the_shared_login_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The web refresher and the background refresher take one lock, so they
    do not redeem the same rotating refresh token at the same time."""
    user = MagicMock(spec=User)
    user.id = uuid4()
    user.email = "login-lock@example.com"
    account = MagicMock(spec=OAuthAccount)
    account.refresh_token = "login-refresh"
    account.expires_at = int(time.time())
    user.oauth_accounts = [account]
    db_session = MagicMock()
    db_session.refresh = AsyncMock()
    refresh = AsyncMock(return_value=True)
    monkeypatch.setattr(oauth_refresher, "refresh_oauth_token", refresh)
    monkeypatch.setattr(oauth_refresher, "reload_user_oidc_expiry", AsyncMock())
    monkeypatch.setattr(oauth_refresher, "LOGIN_REFRESH_LOCK_WAIT_S", 0.2)

    with cache_shared_lock(
        onyx_login_refresh_lock_name(user.id),
        max_time_lock_held_s=10,
        wait_for_lock_s=1,
        logger=logger,
    ):
        asyncio.run(
            oauth_refresher.check_and_refresh_oauth_tokens(
                user, db_session, MagicMock()
            )
        )
    refresh.assert_not_awaited()

    asyncio.run(
        oauth_refresher.check_and_refresh_oauth_tokens(user, db_session, MagicMock())
    )
    refresh.assert_awaited_once()
