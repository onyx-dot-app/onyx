import asyncio
import gc
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from onyx.auth import oauth_refresher
from onyx.auth.oauth_refresher import (
    _resolve_refresh_context,
    _resolve_token_endpoint,
    _test_expire_oauth_token,
    check_and_refresh_oauth_tokens,
    check_oauth_account_has_refresh_token,
    get_oauth_accounts_requiring_refresh_token,
    refresh_oauth_token,
)
from onyx.cache.interface import CacheLockAcquisitionError
from onyx.db.enums import SSOProviderType
from onyx.db.models import OAuthAccount
from onyx.utils.sensitive import make_mock_sensitive_value
from tests.unit.fakes import FakeCache

_ENV_DISCOVERY_URL = "https://idp.example.com/.well-known/openid-configuration"


@pytest.fixture(autouse=True)
def _stub_idp_url_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests mock httpx but not DNS, so the SSRF guard's real
    getaddrinfo on the discovery host would stall a no-network CI runner.
    Guard behavior is covered in test_sso_url_guard.py."""
    monkeypatch.setattr(oauth_refresher, "validate_idp_url", lambda *_a, **_k: None)


@pytest.fixture
def legacy_env_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """No provider row resolves and the legacy env credentials are set."""
    monkeypatch.setattr(
        oauth_refresher,
        "fetch_sso_provider_by_name_async",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(oauth_refresher, "OAUTH_CLIENT_ID", "env-cid")
    monkeypatch.setattr(oauth_refresher, "OAUTH_CLIENT_SECRET", "env-secret")


def _provider_row(provider_type: SSOProviderType, config: dict[str, str]) -> MagicMock:
    provider = MagicMock()
    provider.provider_type = provider_type
    provider.config = make_mock_sensitive_value(config)
    return provider


@pytest.mark.asyncio
@pytest.mark.usefixtures("legacy_env_mode")
async def test_refresh_oauth_token_success(
    mock_user: MagicMock,
    mock_oauth_account: MagicMock,
    mock_user_manager: MagicMock,
    mock_db_session: AsyncSession,
) -> None:
    """Test successful OAuth token refresh."""
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "access_token": "new_token",
        "refresh_token": "new_refresh_token",
        "expires_in": 3600,
    }

    mock_client = AsyncMock()
    mock_client.post.return_value = mock_response

    mock_oauth_account.oauth_name = "google"
    mock_oauth_account.refresh_token = "old_refresh_token"

    with patch("onyx.auth.oauth_refresher.SSRFGuardAsyncClient") as client_class_mock:
        client_instance = mock_client
        client_class_mock.return_value.__aenter__.return_value = client_instance

        result = await refresh_oauth_token(
            mock_user, mock_oauth_account, mock_db_session, mock_user_manager
        )

    assert result is True
    mock_client.post.assert_called_once()
    mock_user_manager.user_db.update_oauth_account.assert_called_once()

    update_data = mock_user_manager.user_db.update_oauth_account.call_args[0][2]
    assert update_data["access_token"] == "new_token"
    assert update_data["refresh_token"] == "new_refresh_token"
    assert "expires_at" in update_data


@pytest.mark.asyncio
@pytest.mark.usefixtures("legacy_env_mode")
async def test_refresh_oauth_token_failure(
    mock_user: MagicMock,
    mock_oauth_account: MagicMock,
    mock_user_manager: MagicMock,
    mock_db_session: AsyncSession,
) -> bool:
    """Test OAuth token refresh failure due to HTTP error."""
    mock_response = MagicMock()
    mock_response.status_code = 400

    mock_client = AsyncMock()
    mock_client.post.return_value = mock_response

    # Ensure refresh token exists and provider is supported
    mock_oauth_account.oauth_name = "google"
    mock_oauth_account.refresh_token = "old_refresh_token"

    with patch("onyx.auth.oauth_refresher.SSRFGuardAsyncClient") as client_class_mock:
        client_class_mock.return_value.__aenter__.return_value = mock_client

        result = await refresh_oauth_token(
            mock_user, mock_oauth_account, mock_db_session, mock_user_manager
        )

    assert result is False
    mock_client.post.assert_called_once()
    mock_user_manager.user_db.update_oauth_account.assert_not_called()
    return True


@pytest.mark.asyncio
async def test_refresh_oauth_token_no_refresh_token(
    mock_user: MagicMock,
    mock_oauth_account: MagicMock,
    mock_user_manager: MagicMock,
    mock_db_session: AsyncSession,
) -> None:
    """Test OAuth token refresh when no refresh token is available."""
    mock_oauth_account.refresh_token = None
    mock_oauth_account.oauth_name = "google"

    # No need to mock httpx since it shouldn't be called
    result = await refresh_oauth_token(
        mock_user, mock_oauth_account, mock_db_session, mock_user_manager
    )

    assert result is False


@pytest.mark.asyncio
async def test_check_and_refresh_oauth_tokens(
    mock_user: MagicMock,
    mock_user_manager: MagicMock,
    mock_db_session: AsyncSession,
) -> None:
    """Test checking and refreshing multiple OAuth tokens."""
    now_timestamp = datetime.now(timezone.utc).timestamp()

    # Create an account that needs refreshing (expiring soon)
    expiring_account = MagicMock(spec=OAuthAccount)
    expiring_account.oauth_name = "google"
    expiring_account.refresh_token = "refresh_token_1"
    expiring_account.expires_at = now_timestamp + 60

    # Create an account that doesn't need refreshing (expires later)
    valid_account = MagicMock(spec=OAuthAccount)
    valid_account.oauth_name = "google"
    valid_account.refresh_token = "refresh_token_2"
    valid_account.expires_at = now_timestamp + 3600

    # Create an account without a refresh token
    no_refresh_account = MagicMock(spec=OAuthAccount)
    no_refresh_account.oauth_name = "google"
    no_refresh_account.refresh_token = None
    no_refresh_account.expires_at = now_timestamp + 60

    mock_user.oauth_accounts = [expiring_account, valid_account, no_refresh_account]

    with patch(
        "onyx.auth.oauth_refresher.refresh_oauth_token", AsyncMock(return_value=True)
    ) as mock_refresh:
        await check_and_refresh_oauth_tokens(
            mock_user, mock_db_session, mock_user_manager
        )

    assert mock_refresh.call_count == 1
    mock_refresh.assert_called_once_with(
        mock_user, expiring_account, mock_db_session, mock_user_manager
    )


async def _run_coalesced_refreshes(
    users: tuple[MagicMock, MagicMock],
    db_session: MagicMock,
    user_manager: MagicMock,
    on_refresh: Callable[[MagicMock, MagicMock], None],
) -> AsyncMock:
    """Runs check_and_refresh_oauth_tokens for both users so the second reaches
    the user lock while the first is parked inside refresh_oauth_token.
    `on_refresh(user, account)` models what a completed refresh persists."""
    import asyncio as _asyncio

    refresh_started = _asyncio.Event()
    release_refresh = _asyncio.Event()

    async def slow_refresh(
        user: MagicMock, account: MagicMock, *_args: object, **_kwargs: object
    ) -> bool:
        refresh_started.set()
        await release_refresh.wait()
        on_refresh(user, account)
        return True

    with patch(
        "onyx.auth.oauth_refresher.refresh_oauth_token",
        AsyncMock(side_effect=slow_refresh),
    ) as mock_refresh:
        first = _asyncio.create_task(
            check_and_refresh_oauth_tokens(users[0], db_session, user_manager)
        )
        await refresh_started.wait()
        second = _asyncio.create_task(
            check_and_refresh_oauth_tokens(users[1], db_session, user_manager)
        )
        # Yield once so the second task reaches the lock acquisition.
        await _asyncio.sleep(0)
        release_refresh.set()
        await _asyncio.gather(first, second)
    return mock_refresh


@pytest.mark.asyncio
async def test_check_and_refresh_oauth_tokens_coalesces_concurrent_refresh(
    mock_user_manager: MagicMock,
) -> None:
    """Two concurrent refreshes for the same user trigger only one IdP POST.

    The mocked refresh updates `account.expires_at` the way a real one would,
    so the second coroutine sees a fresh account inside the lock and skips.
    """
    now_timestamp = datetime.now(timezone.utc).timestamp()

    account = MagicMock(spec=OAuthAccount)
    account.oauth_name = "openid"
    account.refresh_token = "rt"
    account.expires_at = now_timestamp + 60

    user = MagicMock()
    user.id = "concurrent-test-user"
    user.email = "concurrent@example.com"
    user.oauth_accounts = [account]

    db_session = MagicMock()
    db_session.refresh = AsyncMock()

    def refreshed(_user: MagicMock, refreshed_account: MagicMock) -> None:
        refreshed_account.expires_at = now_timestamp + 3600

    mock_refresh = await _run_coalesced_refreshes(
        (user, user), db_session, mock_user_manager, refreshed
    )
    assert mock_refresh.call_count == 1


@pytest.mark.asyncio
async def test_coalesced_refresh_updates_stale_oidc_expiry(
    mock_user_manager: MagicMock,
) -> None:
    """The coroutine that skips its refresh still leaves with a live oidc_expiry.

    Each request loads its own User instance before the refresh, so the winner's
    new oidc_expiry never reaches the loser in memory. The loser re-reads it from
    the DB rather than carry the expired one into double_check_user.
    """
    now_timestamp = datetime.now(timezone.utc).timestamp()
    expired_at = now_timestamp - 30
    refreshed_at = int(now_timestamp + 3600)
    # What the DB holds. `db_session.refresh` re-reads it, as a session would.
    persisted: dict[str, Any] = {
        "expires_at": expired_at,
        "oidc_expiry": datetime.fromtimestamp(expired_at, tz=timezone.utc),
    }

    def _request_user() -> MagicMock:
        account = MagicMock(spec=OAuthAccount)
        account.oauth_name = "openid"
        account.refresh_token = "rt"
        account.expires_at = expired_at
        user = MagicMock()
        user.id = "stale-expiry-user"
        user.email = "stale@example.com"
        user.oauth_accounts = [account]
        user.oidc_expiry = persisted["oidc_expiry"]
        return user

    async def reread(obj: MagicMock, attribute_names: list[str] | None = None) -> None:
        if attribute_names == ["oidc_expiry"]:
            obj.oidc_expiry = persisted["oidc_expiry"]
        else:
            obj.expires_at = persisted["expires_at"]

    db_session = MagicMock()
    db_session.refresh = AsyncMock(side_effect=reread)

    def refreshed(winner: MagicMock, account: MagicMock) -> None:
        persisted["expires_at"] = refreshed_at
        persisted["oidc_expiry"] = datetime.fromtimestamp(refreshed_at, tz=timezone.utc)
        account.expires_at = refreshed_at
        winner.oidc_expiry = persisted["oidc_expiry"]

    first_user, second_user = _request_user(), _request_user()
    mock_refresh = await _run_coalesced_refreshes(
        (first_user, second_user), db_session, mock_user_manager, refreshed
    )
    assert mock_refresh.call_count == 1
    assert first_user.oidc_expiry == second_user.oidc_expiry
    assert second_user.oidc_expiry == datetime.fromtimestamp(
        refreshed_at, tz=timezone.utc
    )


@pytest.mark.asyncio
async def test_failed_oidc_expiry_reload_is_logged_not_raised(
    mock_user: MagicMock,
    mock_user_manager: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A reload failure must not break the request, but it must leave a trace."""
    account = MagicMock(spec=OAuthAccount)
    account.oauth_name = "openid"
    account.refresh_token = "rt"
    account.expires_at = datetime.now(timezone.utc).timestamp() + 60
    mock_user.oauth_accounts = [account]

    async def refresh(
        _obj: MagicMock, attribute_names: list[str] | None = None
    ) -> None:
        if attribute_names == ["oidc_expiry"]:
            raise RuntimeError("connection reset")

    db_session = MagicMock()
    db_session.refresh = AsyncMock(side_effect=refresh)

    with (
        patch(
            "onyx.auth.oauth_refresher.refresh_oauth_token",
            AsyncMock(return_value=True),
        ) as mock_refresh,
        caplog.at_level("ERROR"),
    ):
        await check_and_refresh_oauth_tokens(mock_user, db_session, mock_user_manager)

    mock_refresh.assert_called_once()
    assert "Could not reload oidc_expiry" in caplog.text


@pytest.mark.asyncio
async def test_lock_wait_timeout_reloads_oidc_expiry(
    mock_user_manager: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A request that cannot get the refresh lock still re-reads oidc_expiry,
    which the holder of the lock may have renewed."""
    now_timestamp = datetime.now(timezone.utc).timestamp()
    renewed = datetime.fromtimestamp(now_timestamp + 3600, tz=timezone.utc)
    account = MagicMock(spec=OAuthAccount)
    account.oauth_name = "openid"
    account.refresh_token = "rt"
    account.expires_at = now_timestamp - 30
    user = MagicMock()
    user.id = "lock-timeout-user"
    user.email = "lock-timeout@example.com"
    user.oauth_accounts = [account]
    user.oidc_expiry = datetime.fromtimestamp(now_timestamp - 30, tz=timezone.utc)

    @asynccontextmanager
    async def _contended(*_args: Any, **_kwargs: Any) -> AsyncIterator[None]:
        raise CacheLockAcquisitionError("held elsewhere")
        yield

    async def reread(obj: MagicMock, attribute_names: list[str] | None = None) -> None:
        if attribute_names == ["oidc_expiry"]:
            obj.oidc_expiry = renewed

    monkeypatch.setattr(oauth_refresher, "async_cache_shared_lock", _contended)
    db_session = MagicMock()
    db_session.refresh = AsyncMock(side_effect=reread)

    with patch(
        "onyx.auth.oauth_refresher.refresh_oauth_token", AsyncMock()
    ) as mock_refresh:
        await check_and_refresh_oauth_tokens(user, db_session, mock_user_manager)

    mock_refresh.assert_not_called()
    assert user.oidc_expiry == renewed


@pytest.mark.asyncio
async def test_get_oauth_accounts_requiring_refresh_token(mock_user: MagicMock) -> None:
    """Test identifying OAuth accounts that need refresh tokens."""
    # Create accounts with and without refresh tokens
    account_with_token = MagicMock(spec=OAuthAccount)
    account_with_token.oauth_name = "google"
    account_with_token.refresh_token = "refresh_token"

    account_without_token = MagicMock(spec=OAuthAccount)
    account_without_token.oauth_name = "google"
    account_without_token.refresh_token = None

    second_account_without_token = MagicMock(spec=OAuthAccount)
    second_account_without_token.oauth_name = "github"
    second_account_without_token.refresh_token = ""

    mock_user.oauth_accounts = [
        account_with_token,
        account_without_token,
        second_account_without_token,
    ]

    accounts_needing_refresh = await get_oauth_accounts_requiring_refresh_token(
        mock_user
    )

    assert len(accounts_needing_refresh) == 2
    assert account_without_token in accounts_needing_refresh
    assert second_account_without_token in accounts_needing_refresh
    assert account_with_token not in accounts_needing_refresh


@pytest.mark.asyncio
async def test_check_oauth_account_has_refresh_token(
    mock_user: MagicMock, mock_oauth_account: MagicMock
) -> None:
    """Test checking if an OAuth account has a refresh token."""
    mock_oauth_account.refresh_token = "refresh_token"
    has_token = await check_oauth_account_has_refresh_token(
        mock_user, mock_oauth_account
    )
    assert has_token is True

    mock_oauth_account.refresh_token = None
    has_token = await check_oauth_account_has_refresh_token(
        mock_user, mock_oauth_account
    )
    assert has_token is False

    # Test with empty string refresh token
    mock_oauth_account.refresh_token = ""
    has_token = await check_oauth_account_has_refresh_token(
        mock_user, mock_oauth_account
    )
    assert has_token is False


@pytest.mark.asyncio
async def test_resolve_token_endpoint_google_static(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Static provider URLs (e.g. Google) bypass discovery."""
    # Clear discovery cache so a misbehaving fallback would surface as a fetch.
    monkeypatch.setattr(oauth_refresher, "_OIDC_TOKEN_ENDPOINT_CACHE", {})
    endpoint = await _resolve_token_endpoint("google")
    assert endpoint == "https://oauth2.googleapis.com/token"


@pytest.mark.asyncio
async def test_resolve_token_endpoint_openid_via_discovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """For OIDC ("openid"), the token endpoint is read from the discovery doc."""
    monkeypatch.setattr(oauth_refresher, "_OIDC_TOKEN_ENDPOINT_CACHE", {})
    monkeypatch.setattr(
        oauth_refresher,
        "OPENID_CONFIG_URL",
        "https://idp.example.com/.well-known/openid-configuration",
    )

    discovery_response = MagicMock()
    discovery_response.status_code = 200
    discovery_response.json.return_value = {
        "token_endpoint": "https://idp.example.com/oauth2/v2.0/token",
    }
    discovery_response.raise_for_status.return_value = None

    mock_client = AsyncMock()
    mock_client.get.return_value = discovery_response

    with patch("onyx.auth.oauth_refresher.SSRFGuardAsyncClient") as client_class_mock:
        client_class_mock.return_value.__aenter__.return_value = mock_client
        endpoint = await _resolve_token_endpoint("openid")

    assert endpoint == "https://idp.example.com/oauth2/v2.0/token"
    # Cached after first successful fetch, keyed by discovery URL.
    cached_entry = oauth_refresher._OIDC_TOKEN_ENDPOINT_CACHE.get(
        "https://idp.example.com/.well-known/openid-configuration"
    )
    assert cached_entry is not None
    assert cached_entry[0] == "https://idp.example.com/oauth2/v2.0/token"

    # Subsequent calls do not re-fetch the discovery document.
    mock_client.get.reset_mock()
    endpoint_cached = await _resolve_token_endpoint("openid")
    assert endpoint_cached == "https://idp.example.com/oauth2/v2.0/token"
    mock_client.get.assert_not_called()


@pytest.mark.asyncio
async def test_resolve_token_endpoint_openid_cache_ttl_expiry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An expired cache entry triggers a fresh discovery fetch."""
    import time as _time

    monkeypatch.setattr(
        oauth_refresher,
        "OPENID_CONFIG_URL",
        "https://idp.example.com/.well-known/openid-configuration",
    )
    monkeypatch.setattr(oauth_refresher, "OIDC_DISCOVERY_CACHE_TTL_SECONDS", 1)
    # Pre-populate the cache with an entry that's already past TTL.
    expired_fetched_at = _time.monotonic() - 60.0
    monkeypatch.setattr(
        oauth_refresher,
        "_OIDC_TOKEN_ENDPOINT_CACHE",
        {
            "https://idp.example.com/.well-known/openid-configuration": (
                "https://idp.example.com/old-token-endpoint",
                expired_fetched_at,
            ),
        },
    )

    discovery_response = MagicMock()
    discovery_response.status_code = 200
    discovery_response.raise_for_status.return_value = None
    discovery_response.json.return_value = {
        "token_endpoint": "https://idp.example.com/new-token-endpoint",
    }

    mock_client = AsyncMock()
    mock_client.get.return_value = discovery_response

    with patch("onyx.auth.oauth_refresher.SSRFGuardAsyncClient") as client_class_mock:
        client_class_mock.return_value.__aenter__.return_value = mock_client
        endpoint = await _resolve_token_endpoint("openid")

    # Must NOT return the stale cached URL; a fresh fetch is required.
    assert endpoint == "https://idp.example.com/new-token-endpoint"
    mock_client.get.assert_called_once()


@pytest.mark.asyncio
async def test_resolve_token_endpoint_openid_no_config_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without OPENID_CONFIG_URL configured, "openid" resolves to None."""
    monkeypatch.setattr(oauth_refresher, "_OIDC_TOKEN_ENDPOINT_CACHE", {})
    monkeypatch.setattr(oauth_refresher, "OPENID_CONFIG_URL", "")
    endpoint = await _resolve_token_endpoint("openid")
    assert endpoint is None


@pytest.mark.asyncio
async def test_resolve_token_endpoint_unknown_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unknown providers return None and trigger no network calls."""
    monkeypatch.setattr(oauth_refresher, "_OIDC_TOKEN_ENDPOINT_CACHE", {})
    endpoint = await _resolve_token_endpoint("github")
    assert endpoint is None


@pytest.mark.asyncio
async def test_resolve_token_endpoint_openid_invalid_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-JSON discovery body degrades to None instead of crashing."""
    monkeypatch.setattr(oauth_refresher, "_OIDC_TOKEN_ENDPOINT_CACHE", {})
    monkeypatch.setattr(
        oauth_refresher,
        "OPENID_CONFIG_URL",
        "https://idp.example.com/.well-known/openid-configuration",
    )

    discovery_response = MagicMock()
    discovery_response.status_code = 200
    discovery_response.raise_for_status.return_value = None
    discovery_response.json.side_effect = ValueError("not valid JSON")

    mock_client = AsyncMock()
    mock_client.get.return_value = discovery_response

    with patch("onyx.auth.oauth_refresher.SSRFGuardAsyncClient") as client_class_mock:
        client_class_mock.return_value.__aenter__.return_value = mock_client
        endpoint = await _resolve_token_endpoint("openid")

    assert endpoint is None
    # The failure is negative-cached so a hard-down IdP is not re-fetched on
    # every request within the (short) negative TTL.
    entry = oauth_refresher._OIDC_TOKEN_ENDPOINT_CACHE.get(
        "https://idp.example.com/.well-known/openid-configuration"
    )
    assert entry is not None and entry[0] is None
    mock_client.get.reset_mock()
    endpoint_again = await _resolve_token_endpoint("openid")
    assert endpoint_again is None
    mock_client.get.assert_not_called()


@pytest.mark.asyncio
async def test_resolve_token_endpoint_openid_concurrent_fetches_coalesce(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Concurrent callers must trigger only one discovery request."""
    import asyncio as _asyncio

    monkeypatch.setattr(oauth_refresher, "_OIDC_TOKEN_ENDPOINT_CACHE", {})
    monkeypatch.setattr(
        oauth_refresher,
        "OPENID_CONFIG_URL",
        "https://idp.example.com/.well-known/openid-configuration",
    )

    fetch_started = _asyncio.Event()
    release_fetch = _asyncio.Event()

    async def slow_get(*_args: object, **_kwargs: object) -> MagicMock:
        # Park the first caller inside the discovery fetch so subsequent
        # callers must wait on the lock; the test fails (call_count > 1) if
        # they slip past the lock and fire their own fetch.
        fetch_started.set()
        await release_fetch.wait()
        response = MagicMock()
        response.status_code = 200
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "token_endpoint": "https://idp.example.com/oauth2/v2.0/token",
        }
        return response

    mock_client = AsyncMock()
    mock_client.get.side_effect = slow_get

    with patch("onyx.auth.oauth_refresher.SSRFGuardAsyncClient") as client_class_mock:
        client_class_mock.return_value.__aenter__.return_value = mock_client

        first = _asyncio.create_task(_resolve_token_endpoint("openid"))
        await fetch_started.wait()
        # Second + third callers must block on the lock until `first` finishes.
        second = _asyncio.create_task(_resolve_token_endpoint("openid"))
        third = _asyncio.create_task(_resolve_token_endpoint("openid"))
        # Yield control so the queued tasks reach the lock.
        await _asyncio.sleep(0)
        release_fetch.set()
        results = await _asyncio.gather(first, second, third)

    assert all(r == "https://idp.example.com/oauth2/v2.0/token" for r in results)
    assert mock_client.get.call_count == 1


@pytest.mark.asyncio
@pytest.mark.usefixtures("legacy_env_mode")
async def test_refresh_oauth_token_openid_provider(
    mock_user: MagicMock,
    mock_oauth_account: MagicMock,
    mock_user_manager: MagicMock,
    mock_db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OIDC ("openid") accounts refresh via the discovery-resolved endpoint."""
    import time as _time

    # Pre-populate the cache so the refresh test does not depend on the
    # discovery-doc fetch path (covered separately above). Include a fresh
    # `fetched_at` so the entry is well within the TTL window.
    monkeypatch.setattr(
        oauth_refresher,
        "_OIDC_TOKEN_ENDPOINT_CACHE",
        {
            _ENV_DISCOVERY_URL: (
                "https://idp.example.com/oauth2/v2.0/token",
                _time.monotonic(),
            ),
        },
    )
    monkeypatch.setattr(oauth_refresher, "OPENID_CONFIG_URL", _ENV_DISCOVERY_URL)

    mock_oauth_account.oauth_name = "openid"
    mock_oauth_account.refresh_token = "old_refresh_token"

    token_response = MagicMock()
    token_response.status_code = 200
    token_response.json.return_value = {
        "access_token": "new_token",
        "refresh_token": "new_refresh_token",
        "expires_in": 3600,
    }

    mock_client = AsyncMock()
    mock_client.post.return_value = token_response

    with patch("onyx.auth.oauth_refresher.SSRFGuardAsyncClient") as client_class_mock:
        client_class_mock.return_value.__aenter__.return_value = mock_client
        result = await refresh_oauth_token(
            mock_user, mock_oauth_account, mock_db_session, mock_user_manager
        )

    assert result is True
    mock_client.post.assert_called_once()
    posted_url = mock_client.post.call_args[0][0]
    assert posted_url == "https://idp.example.com/oauth2/v2.0/token"
    mock_user_manager.user_db.update_oauth_account.assert_called_once()


@pytest.mark.asyncio
async def test_expire_oauth_token(
    mock_user: MagicMock,
    mock_oauth_account: MagicMock,
    mock_user_manager: MagicMock,
    mock_db_session: AsyncSession,
) -> None:
    """Tests the testing utility function for token expiration."""
    mock_oauth_account.oauth_name = "google"
    mock_oauth_account.refresh_token = "test_refresh_token"
    mock_oauth_account.access_token = "test_access_token"

    result = await _test_expire_oauth_token(
        mock_user,
        mock_oauth_account,
        mock_db_session,
        mock_user_manager,
        expire_in_seconds=10,
    )

    assert result is True
    mock_user_manager.user_db.update_oauth_account.assert_called_once()

    update_data = mock_user_manager.user_db.update_oauth_account.call_args[0][2]
    assert "expires_at" in update_data

    now = datetime.now(timezone.utc).timestamp()
    assert update_data["expires_at"] - now >= 8.8
    assert update_data["expires_at"] - now <= 11.2


@pytest.mark.asyncio
async def test_resolve_context_from_oidc_provider_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An account named after an OIDC provider row refreshes with that row's
    credentials and its discovery-resolved endpoint, whatever the row's name."""
    import time as _time

    row = _provider_row(
        SSOProviderType.OIDC,
        {
            "client_id": "row-cid",
            "client_secret": "row-secret",
            "openid_config_url": "https://keycloak.example.com/.well-known/openid-configuration",
        },
    )
    monkeypatch.setattr(
        oauth_refresher,
        "fetch_sso_provider_by_name_async",
        AsyncMock(return_value=row),
    )
    monkeypatch.setattr(
        oauth_refresher,
        "_OIDC_TOKEN_ENDPOINT_CACHE",
        {
            "https://keycloak.example.com/.well-known/openid-configuration": (
                "https://keycloak.example.com/token",
                _time.monotonic(),
            ),
        },
    )
    # Env creds absent: the row must be sufficient on its own.
    monkeypatch.setattr(oauth_refresher, "OAUTH_CLIENT_ID", "")
    monkeypatch.setattr(oauth_refresher, "OAUTH_CLIENT_SECRET", "")

    context = await _resolve_refresh_context(MagicMock(), "keycloak")
    assert context is not None
    assert context.token_endpoint == "https://keycloak.example.com/token"
    assert context.client_id == "row-cid"
    assert context.client_secret == "row-secret"


@pytest.mark.asyncio
async def test_resolve_context_from_google_provider_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Google rows use the static Google token endpoint with row credentials."""
    row = _provider_row(
        SSOProviderType.GOOGLE_OAUTH,
        {"client_id": "g-cid", "client_secret": "g-secret"},
    )
    monkeypatch.setattr(
        oauth_refresher,
        "fetch_sso_provider_by_name_async",
        AsyncMock(return_value=row),
    )
    monkeypatch.setattr(oauth_refresher, "OAUTH_CLIENT_ID", "")
    monkeypatch.setattr(oauth_refresher, "OAUTH_CLIENT_SECRET", "")

    context = await _resolve_refresh_context(MagicMock(), "google")
    assert context is not None
    assert context.token_endpoint == "https://oauth2.googleapis.com/token"
    assert context.client_id == "g-cid"
    assert context.client_secret == "g-secret"


@pytest.mark.asyncio
async def test_resolve_context_row_lookup_failure_rolls_back_and_skips(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed lookup may have aborted the shared transaction, so the session
    is rolled back and this refresh is skipped rather than POSTing a refresh
    whose result could not be persisted."""
    monkeypatch.setattr(
        oauth_refresher,
        "fetch_sso_provider_by_name_async",
        AsyncMock(side_effect=RuntimeError("db down")),
    )
    monkeypatch.setattr(oauth_refresher, "OAUTH_CLIENT_ID", "env-cid")
    monkeypatch.setattr(oauth_refresher, "OAUTH_CLIENT_SECRET", "env-secret")

    session = MagicMock()
    session.rollback = AsyncMock()
    context = await _resolve_refresh_context(session, "google")
    assert context is None
    session.rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_resolve_context_no_row_unknown_name_returns_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a row, names outside the legacy set have no refresh path."""
    monkeypatch.setattr(
        oauth_refresher,
        "fetch_sso_provider_by_name_async",
        AsyncMock(return_value=None),
    )
    context = await _resolve_refresh_context(MagicMock(), "keycloak")
    assert context is None


@pytest.mark.asyncio
async def test_resolve_context_env_without_credentials_returns_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The legacy path refuses to POST empty credentials to the IdP."""
    monkeypatch.setattr(
        oauth_refresher,
        "fetch_sso_provider_by_name_async",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(oauth_refresher, "OAUTH_CLIENT_ID", "")
    monkeypatch.setattr(oauth_refresher, "OAUTH_CLIENT_SECRET", "")

    context = await _resolve_refresh_context(MagicMock(), "google")
    assert context is None


@pytest.mark.asyncio
async def test_resolve_context_unreadable_row_config_returns_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A row whose config cannot be decrypted disables refresh for its
    accounts instead of falling back to env credentials or raising."""
    row = MagicMock()
    row.provider_type = SSOProviderType.OIDC
    row.config = MagicMock()
    row.config.get_value.side_effect = ValueError("bad key")
    monkeypatch.setattr(
        oauth_refresher,
        "fetch_sso_provider_by_name_async",
        AsyncMock(return_value=row),
    )
    monkeypatch.setattr(oauth_refresher, "OAUTH_CLIENT_ID", "env-cid")
    monkeypatch.setattr(oauth_refresher, "OAUTH_CLIENT_SECRET", "env-secret")

    context = await _resolve_refresh_context(MagicMock(), "keycloak")
    assert context is None


@pytest.mark.asyncio
async def test_resolve_context_null_row_config_returns_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A row whose config decrypts to None resolves like an empty config
    (missing credentials) instead of raising AttributeError."""
    row = MagicMock()
    row.provider_type = SSOProviderType.OIDC
    row.config = MagicMock()
    row.config.get_value.return_value = None
    monkeypatch.setattr(
        oauth_refresher,
        "fetch_sso_provider_by_name_async",
        AsyncMock(return_value=row),
    )

    context = await _resolve_refresh_context(MagicMock(), "keycloak")
    assert context is None


def test_discovery_under_contention_works_on_each_new_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_url = "https://idp.example.com/.well-known/openid-configuration"

    async def slow_get(*_args: Any, **_kwargs: Any) -> MagicMock:
        await asyncio.sleep(0.01)  # test-flakes: allow keep the lock held
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"token_endpoint": "https://idp.example.com/t"}
        return response

    mock_client = AsyncMock()
    mock_client.get.side_effect = slow_get

    async def two_concurrent_discoveries() -> list[str | None]:
        oauth_refresher._OIDC_TOKEN_ENDPOINT_CACHE.pop(config_url, None)
        return list(
            await asyncio.gather(
                oauth_refresher._get_oidc_token_endpoint(config_url),
                oauth_refresher._get_oidc_token_endpoint(config_url),
            )
        )

    monkeypatch.setattr(oauth_refresher, "_OIDC_TOKEN_ENDPOINT_CACHE", {})
    with patch("onyx.auth.oauth_refresher.SSRFGuardAsyncClient") as client_class_mock:
        client_class_mock.return_value.__aenter__.return_value = mock_client
        for _ in range(2):
            assert asyncio.run(two_concurrent_discoveries()) == [
                "https://idp.example.com/t",
                "https://idp.example.com/t",
            ]
    # A used lock refers to its loop; a lock kept here would keep the loop.
    gc.collect()
    assert all(
        len(locks) == 0 for locks in oauth_refresher._OIDC_DISCOVERY_LOCKS.values()
    )


def _idp_response(status_code: int, body: dict[str, str]) -> MagicMock:
    response = MagicMock()
    response.status_code = status_code
    response.json.return_value = body
    return response


async def _refresh_expiring_account(
    user: MagicMock,
    account: MagicMock,
    user_manager: MagicMock,
    db_session: MagicMock,
    response: MagicMock,
    calls: int,
) -> AsyncMock:
    """Runs the per-request refresh `calls` times against one IdP response."""
    account.oauth_name = "google"
    account.expires_at = datetime.now(timezone.utc).timestamp() + 60
    user.oauth_accounts = [account]
    mock_client = AsyncMock()
    mock_client.post.return_value = response
    with patch("onyx.auth.oauth_refresher.SSRFGuardAsyncClient") as client_class_mock:
        client_class_mock.return_value.__aenter__.return_value = mock_client
        for _ in range(calls):
            await check_and_refresh_oauth_tokens(user, db_session, user_manager)
    return mock_client.post


@pytest.mark.asyncio
@pytest.mark.usefixtures("legacy_env_mode")
@pytest.mark.parametrize(
    "response",
    [
        _idp_response(401, {"error": "invalid_client"}),
        _idp_response(401, {}),
        _idp_response(400, {"error": "invalid_grant"}),
    ],
    ids=["401-invalid_client", "401-no-error", "400-invalid_grant"],
)
async def test_refused_refresh_token_is_not_retried(
    mock_user: MagicMock,
    mock_oauth_account: MagicMock,
    mock_user_manager: MagicMock,
    mock_db_session: MagicMock,
    response: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """After the IdP refuses a refresh token, later requests in the backoff
    window do not POST it again and do not log again."""
    with caplog.at_level("INFO"):
        post = await _refresh_expiring_account(
            mock_user,
            mock_oauth_account,
            mock_user_manager,
            mock_db_session,
            response,
            calls=5,
        )

    post.assert_called_once()
    assert caplog.text.count("Failed to refresh OAuth token: Status") == 1
    assert caplog.text.count("about to expire - refreshing") == 1
    assert mock_oauth_account.refresh_token not in caplog.text


@pytest.mark.asyncio
@pytest.mark.usefixtures("legacy_env_mode")
async def test_new_refresh_token_is_tried_after_refusal(
    mock_user: MagicMock,
    mock_oauth_account: MagicMock,
    mock_user_manager: MagicMock,
    mock_db_session: MagicMock,
) -> None:
    """A new login stores a new refresh token, which the backoff does not block."""
    refused = _idp_response(400, {"error": "invalid_grant"})
    await _refresh_expiring_account(
        mock_user, mock_oauth_account, mock_user_manager, mock_db_session, refused, 1
    )

    mock_oauth_account.refresh_token = "refresh-token-from-new-login"
    post = await _refresh_expiring_account(
        mock_user, mock_oauth_account, mock_user_manager, mock_db_session, refused, 1
    )

    post.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.usefixtures("legacy_env_mode")
async def test_transient_refresh_failure_is_retried(
    mock_user: MagicMock,
    mock_oauth_account: MagicMock,
    mock_user_manager: MagicMock,
    mock_db_session: MagicMock,
) -> None:
    """A server error can clear on its own, so the next request retries."""
    post = await _refresh_expiring_account(
        mock_user,
        mock_oauth_account,
        mock_user_manager,
        mock_db_session,
        _idp_response(503, {"error": "temporarily_unavailable"}),
        calls=2,
    )

    assert post.call_count == 2


@pytest.mark.usefixtures("legacy_env_mode")
def test_sync_refresh_skips_refused_refresh_token(
    mock_user: MagicMock,
    mock_oauth_account: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The no-request refresh path honors the same backoff."""
    monkeypatch.setattr(
        oauth_refresher, "fetch_sso_provider_by_name", MagicMock(return_value=None)
    )
    mock_client = AsyncMock()
    mock_client.post.return_value = _idp_response(400, {"error": "invalid_grant"})
    with patch("onyx.auth.oauth_refresher.SSRFGuardAsyncClient") as client_class_mock:
        client_class_mock.return_value.__aenter__.return_value = mock_client
        for _ in range(3):
            assert not oauth_refresher.refresh_oauth_account_sync(
                mock_user, mock_oauth_account, MagicMock()
            )

    mock_client.post.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.usefixtures("legacy_env_mode")
async def test_login_during_backoff_renews_request_expiry(
    mock_user: MagicMock,
    mock_oauth_account: MagicMock,
    mock_user_manager: MagicMock,
    mock_db_session: MagicMock,
) -> None:
    """A request loads the refused token and an expired oidc_expiry. A login
    then stores a new token and a new expiry. The request re-reads both, so
    double_check_user does not reject it, and the new token is not POSTed."""
    refused = _idp_response(400, {"error": "invalid_grant"})
    await _refresh_expiring_account(
        mock_user, mock_oauth_account, mock_user_manager, mock_db_session, refused, 1
    )

    now_timestamp = datetime.now(timezone.utc).timestamp()
    stale_expiry = datetime.fromtimestamp(now_timestamp - 30, tz=timezone.utc)
    login_expiry = datetime.fromtimestamp(now_timestamp + 3600, tz=timezone.utc)
    mock_user.oidc_expiry = stale_expiry

    async def reread(obj: MagicMock, attribute_names: list[str] | None = None) -> None:
        if attribute_names == ["oidc_expiry"]:
            obj.oidc_expiry = login_expiry
        else:
            obj.refresh_token = "refresh-token-from-new-login"
            obj.expires_at = login_expiry.timestamp()

    db_session = MagicMock()
    db_session.refresh = AsyncMock(side_effect=reread)
    mock_client = AsyncMock()
    with patch("onyx.auth.oauth_refresher.SSRFGuardAsyncClient") as client_class_mock:
        client_class_mock.return_value.__aenter__.return_value = mock_client
        await check_and_refresh_oauth_tokens(mock_user, db_session, mock_user_manager)

    assert mock_user.oidc_expiry == login_expiry
    mock_client.post.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.usefixtures("legacy_env_mode")
async def test_refresh_resumes_when_backoff_expires(
    mock_user: MagicMock,
    mock_oauth_account: MagicMock,
    mock_user_manager: MagicMock,
    mock_db_session: MagicMock,
    oauth_refresh_cache: FakeCache,
) -> None:
    """The refusal is cached for one hour. When the entry expires, the next
    request POSTs the token again."""
    refused = _idp_response(400, {"error": "invalid_grant"})
    await _refresh_expiring_account(
        mock_user, mock_oauth_account, mock_user_manager, mock_db_session, refused, 1
    )
    key = oauth_refresher._refresh_backoff_key(mock_oauth_account.refresh_token)
    assert (
        oauth_refresh_cache.expiries[key]
        == oauth_refresher.OAUTH_REFRESH_FAILURE_BACKOFF_S
        == 3600
    )

    oauth_refresh_cache.delete(key)
    post = await _refresh_expiring_account(
        mock_user, mock_oauth_account, mock_user_manager, mock_db_session, refused, 1
    )

    post.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.usefixtures("legacy_env_mode")
@pytest.mark.parametrize("failing_call", ["exists", "set"])
async def test_refresh_continues_when_backoff_cache_fails(
    mock_user: MagicMock,
    mock_oauth_account: MagicMock,
    mock_user_manager: MagicMock,
    mock_db_session: MagicMock,
    oauth_refresh_cache: FakeCache,
    monkeypatch: pytest.MonkeyPatch,
    failing_call: str,
) -> None:
    """A cache outage does not block refresh: each request POSTs as before
    the backoff existed."""
    monkeypatch.setattr(
        oauth_refresh_cache,
        failing_call,
        MagicMock(side_effect=RedisError("cache down")),
    )

    post = await _refresh_expiring_account(
        mock_user,
        mock_oauth_account,
        mock_user_manager,
        mock_db_session,
        _idp_response(400, {"error": "invalid_grant"}),
        calls=2,
    )

    assert post.call_count == 2
