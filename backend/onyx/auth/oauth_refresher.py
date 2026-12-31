import asyncio
import hashlib
import os
import threading
import time
import uuid
import weakref
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, cast

import httpx
from fastapi.concurrency import run_in_threadpool
from fastapi_users.manager import BaseUserManager
from pydantic import BaseModel, ConfigDict, Field, SkipValidation
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from onyx.auth.schemas import RefreshedLoginToken
from onyx.auth.sso_url_guard import UnsafeSSOUrl, validate_idp_url
from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CACHE_TRANSIENT_ERRORS, CacheLockAcquisitionError
from onyx.cache.locks import async_cache_shared_lock
from onyx.configs.app_configs import (
    OAUTH_CLIENT_ID,
    OAUTH_CLIENT_SECRET,
    OPENID_CONFIG_URL,
)
from onyx.db.auth import reload_user_oidc_expiry
from onyx.db.enums import SSOProviderType
from onyx.db.models import OAuthAccount, SSOProvider, User
from onyx.db.sso_provider import (
    fetch_sso_provider_by_name,
    fetch_sso_provider_by_name_async,
)
from onyx.server.security.models import outbound_ssrf_params
from onyx.server.security.store import get_security_settings
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import run_async_sync_no_cancel
from onyx.utils.url import SSRFException, SSRFGuardAsyncClient
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

GOOGLE_TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"

# Legacy env-credential refresh endpoints, keyed by oauth_account.oauth_name.
REFRESH_ENDPOINTS: Dict[str, str] = {
    "google": GOOGLE_TOKEN_ENDPOINT,
}

# Token endpoints from OIDC discovery, keyed by discovery URL. A None entry
# negative-caches a failed fetch (short TTL) so a hard-down IdP is not re-tried
# per request. Positive entries re-fetch after the long TTL (endpoint rotation).
_OIDC_TOKEN_ENDPOINT_CACHE: Dict[str, tuple[Optional[str], float]] = {}

# Default 1 hour: matches Microsoft Entra's default access-token lifetime, so
# at worst one refresh fails after an endpoint rotation before we self-heal.
OIDC_DISCOVERY_CACHE_TTL_SECONDS: int = int(
    os.environ.get("OIDC_DISCOVERY_CACHE_TTL_SECONDS") or 3600
)

# Negative entries retry quickly so a transient IdP outage self-heals fast.
OIDC_DISCOVERY_NEGATIVE_TTL_SECONDS: int = 45

# Per-discovery-URL locks so one IdP's hanging fetch never blocks another's.
# An asyncio lock works on one event loop only, and the sync refresh runs each
# call on a new loop, so each loop has its own locks. A used lock refers to
# its loop, so the locks are held weakly or the loop is never freed.
_OIDC_DISCOVERY_LOCKS: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, weakref.WeakValueDictionary[str, asyncio.Lock]
] = weakref.WeakKeyDictionary()
_OIDC_DISCOVERY_LOCKS_GUARD = threading.Lock()


def _get_discovery_lock(config_url: str) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    with _OIDC_DISCOVERY_LOCKS_GUARD:
        locks = _OIDC_DISCOVERY_LOCKS.get(loop)
        if locks is None:
            locks = weakref.WeakValueDictionary()
            _OIDC_DISCOVERY_LOCKS[loop] = locks
        lock = locks.get(config_url)
        if lock is None:
            lock = asyncio.Lock()
            locks[config_url] = lock
        return lock


# The cache lock serializes the refresh of one user's login tokens across
# processes: web requests, background jobs and the sandbox proxy.
LOGIN_REFRESH_LOCK_LEASE_S = 60.0
LOGIN_REFRESH_LOCK_WAIT_S = 35.0


def onyx_login_refresh_lock_name(user_id: uuid.UUID) -> str:
    return f"onyx_login_refresh:{get_current_tenant_id()}:{user_id}"


# A refresh token the IdP refuses is not sent again for this long. The cache
# key is a hash of the token, so a new login (a new token) ends the pause.
OAUTH_REFRESH_FAILURE_BACKOFF_S = 3600

# OAuth errors (RFC 6749 5.2) that a retry with the same token cannot fix.
_DEFINITIVE_REFRESH_ERRORS = frozenset(
    {"invalid_grant", "invalid_client", "unauthorized_client"}
)


def _refresh_backoff_key(refresh_token: str) -> str:
    digest = hashlib.sha256(refresh_token.encode("utf-8")).hexdigest()
    return f"oauth_refresh_backoff:{digest}"


def login_refresh_refused(refresh_token: str) -> bool:
    """True while a refusal of this token is cached. Fails open."""
    try:
        return get_cache_backend().exists(_refresh_backoff_key(refresh_token))
    except CACHE_TRANSIENT_ERRORS as e:
        logger.warning("Could not read OAuth refresh backoff: %s", e)
        return False


def _back_off_refresh(refresh_token: str) -> None:
    try:
        get_cache_backend().set(
            _refresh_backoff_key(refresh_token),
            1,
            ex=OAUTH_REFRESH_FAILURE_BACKOFF_S,
        )
    except CACHE_TRANSIENT_ERRORS as e:
        logger.warning("Could not store OAuth refresh backoff: %s", e)


def _refresh_error_code(response: httpx.Response) -> Optional[str]:
    try:
        body = response.json()
    except ValueError:
        return None
    error = body.get("error") if isinstance(body, dict) else None
    return error if isinstance(error, str) else None


def _cached_token_endpoint(config_url: str) -> tuple[bool, Optional[str]]:
    """(hit, endpoint) for a URL. A hit with None is a live negative entry."""
    entry = _OIDC_TOKEN_ENDPOINT_CACHE.get(config_url)
    if entry is None:
        return False, None
    endpoint, fetched_at = entry
    ttl = (
        OIDC_DISCOVERY_CACHE_TTL_SECONDS
        if endpoint
        else OIDC_DISCOVERY_NEGATIVE_TTL_SECONDS
    )
    if (time.monotonic() - fetched_at) >= ttl:
        return False, None
    return True, endpoint


async def _revalidate_cached_endpoint(endpoint: Optional[str]) -> Optional[str]:
    """Re-check a cached endpoint against the live SSRF setting, so tightening
    the setting is not bypassed for the endpoint's remaining cache TTL."""
    if endpoint is None:
        return None
    try:
        await run_in_threadpool(validate_idp_url, endpoint, field="token_endpoint")
    except UnsafeSSOUrl as e:
        logger.warning("Cached token endpoint now fails SSRF policy: %s", e)
        return None
    return endpoint


async def _get_oidc_token_endpoint(config_url: str) -> Optional[str]:
    """Resolve token_endpoint from an OIDC discovery document. The per-URL
    lock + double check coalesce concurrent fetches into one request.

    Refresh runs long after the admin configured the row, and it POSTs the
    client secret and the user's refresh token to whatever the document names,
    so both the document URL and that endpoint are held to the same bound the
    login path applies.
    """
    if not config_url:
        return None
    try:
        await run_in_threadpool(validate_idp_url, config_url, field="openid_config_url")
    except UnsafeSSOUrl as e:
        logger.warning("Refusing OIDC discovery for refresh: %s", e)
        return None
    hit, cached = _cached_token_endpoint(config_url)
    if hit:
        return await _revalidate_cached_endpoint(cached)
    async with _get_discovery_lock(config_url):
        # Re-check inside the lock — another coroutine may have populated
        # the cache while we were waiting to acquire it.
        hit, cached = _cached_token_endpoint(config_url)
        if hit:
            return await _revalidate_cached_endpoint(cached)
        token_endpoint: Optional[str] = None
        try:
            async with SSRFGuardAsyncClient(
                outbound_ssrf_params(get_security_settings().ssrf_protection_level)
            ) as client:
                response = await client.get(config_url, timeout=10.0)
                response.raise_for_status()
                config: Dict[str, Any] = response.json()
            raw_endpoint = config.get("token_endpoint")
            if isinstance(raw_endpoint, str) and raw_endpoint:
                await run_in_threadpool(
                    validate_idp_url, raw_endpoint, field="token_endpoint"
                )
                token_endpoint = raw_endpoint
        except (httpx.HTTPError, ValueError, SSRFException) as e:
            # ValueError covers json.JSONDecodeError on a non-JSON body, and
            # UnsafeSSOUrl when the document names a non-public endpoint.
            # SSRFException is a connection the SSRF setting refuses. All leave
            # token_endpoint unset, so refresh declines to post the secret.
            logger.warning("Failed to fetch OIDC discovery document: %s", e)
        _OIDC_TOKEN_ENDPOINT_CACHE[config_url] = (token_endpoint, time.monotonic())
        return token_endpoint


async def _resolve_token_endpoint(provider: str) -> Optional[str]:
    """Legacy env-credential resolution for accounts with no provider row:
    "openid" resolves via the env discovery URL, other names are static."""
    static = REFRESH_ENDPOINTS.get(provider)
    if static:
        return static
    if provider == "openid":
        return await _get_oidc_token_endpoint(OPENID_CONFIG_URL)
    return None


class _RefreshContext(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True)

    # Keep stored values until HTTPX handles the URL and form body.
    token_endpoint: SkipValidation[str]
    client_id: SkipValidation[str]
    # repr=False keeps the secret out of any future log/repr of the context.
    client_secret: SkipValidation[str] = Field(repr=False)


async def _resolve_refresh_context(
    db_session: AsyncSession, oauth_name: str
) -> Optional[_RefreshContext]:
    """Endpoint + client credentials for an account: the provider row matching
    oauth_name wins, rowless accounts fall back to the legacy env config."""
    try:
        provider = await fetch_sso_provider_by_name_async(db_session, oauth_name)
    except Exception:
        # A failed lookup may have aborted the shared transaction that later
        # persists the token: roll back and skip, or a rotating IdP's fresh
        # refresh token would be minted and then lost.
        logger.exception(
            "SSO provider lookup failed for %s; skipping token refresh", oauth_name
        )
        try:
            await db_session.rollback()
        except Exception:
            logger.exception("Session rollback failed after provider lookup error")
        return None
    return await _refresh_context_for_provider(provider, oauth_name)


async def _refresh_context_for_provider(
    provider: SSOProvider | None, oauth_name: str
) -> Optional[_RefreshContext]:
    if provider is not None and provider.provider_type is not SSOProviderType.SAML:
        try:
            raw_config = (
                provider.config.get_value(apply_mask=False) if provider.config else None
            )
            config: Dict[str, Any] = raw_config or {}
        except Exception:
            # Never fall back to env creds (a different app registration).
            logger.exception(
                "Could not read SSO provider %s config (re-encryption needed after "
                "a key rotation?); token refresh disabled for its accounts",
                oauth_name,
            )
            return None
        client_id = config.get("client_id") or ""
        client_secret = config.get("client_secret") or ""
        endpoint = (
            GOOGLE_TOKEN_ENDPOINT
            if provider.provider_type is SSOProviderType.GOOGLE_OAUTH
            else await _get_oidc_token_endpoint(config.get("openid_config_url") or "")
        )
        if endpoint and client_id and client_secret:
            return _RefreshContext(
                token_endpoint=endpoint,
                client_id=client_id,
                client_secret=client_secret,
            )
        logger.error(
            "SSO provider %s cannot refresh tokens: has_endpoint=%s "
            "has_client_id=%s has_client_secret=%s",
            oauth_name,
            bool(endpoint),
            bool(client_id),
            bool(client_secret),
        )
        return None

    endpoint = await _resolve_token_endpoint(oauth_name)
    if not endpoint:
        logger.warning("Refresh endpoint not configured for provider: %s", oauth_name)
        return None
    if not OAUTH_CLIENT_ID or not OAUTH_CLIENT_SECRET:
        logger.error(
            "No OAuth credentials configured to refresh provider: %s", oauth_name
        )
        return None
    return _RefreshContext(
        token_endpoint=endpoint,
        client_id=OAUTH_CLIENT_ID,
        client_secret=OAUTH_CLIENT_SECRET,
    )


async def _test_expire_oauth_token(
    user: User,
    oauth_account: OAuthAccount,
    db_session: AsyncSession,  # noqa: ARG001
    user_manager: BaseUserManager[User, Any],
    expire_in_seconds: int = 10,
) -> bool:
    """
    Utility function for testing - Sets an OAuth token to expire in a short time
    to facilitate testing of the refresh flow.
    Not used in production code.
    """
    try:
        new_expires_at = int(
            (datetime.now(timezone.utc).timestamp() + expire_in_seconds)
        )

        updated_data: Dict[str, Any] = {"expires_at": new_expires_at}

        await user_manager.user_db.update_oauth_account(  # ty: ignore[invalid-argument-type]
            user,  # ty: ignore[invalid-argument-type]
            cast(Any, oauth_account),
            updated_data,
        )

        return True
    except Exception as e:
        logger.exception("Error setting artificial expiration: %s", str(e))
        return False


async def _request_login_token_refresh(
    context: _RefreshContext, refresh_token: str
) -> Optional[RefreshedLoginToken]:
    """POST the refresh grant. None when the IdP refuses it, or refused this
    token within the backoff window."""
    if await asyncio.to_thread(login_refresh_refused, refresh_token):
        return None
    async with SSRFGuardAsyncClient(
        outbound_ssrf_params(get_security_settings().ssrf_protection_level)
    ) as client:
        response = await client.post(
            context.token_endpoint,
            data={
                "client_id": context.client_id,
                "client_secret": context.client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
    if response.status_code != 200:
        error_code = _refresh_error_code(response)
        if response.status_code == 401 or error_code in _DEFINITIVE_REFRESH_ERRORS:
            await asyncio.to_thread(_back_off_refresh, refresh_token)
            logger.error(
                "Failed to refresh OAuth token: Status %s, error %s. Not retrying "
                "this refresh token for %ss or until the user signs in again",
                response.status_code,
                error_code,
                OAUTH_REFRESH_FAILURE_BACKOFF_S,
            )
        else:
            logger.error(
                "Failed to refresh OAuth token: Status %s, error %s",
                response.status_code,
                error_code,
            )
        return None

    token_data = response.json()
    new_access_token = token_data.get("access_token")
    if not isinstance(new_access_token, str) or not new_access_token:
        logger.error("OAuth refresh response has no access token")
        return None
    expires_in = token_data.get("expires_in")
    return RefreshedLoginToken(
        access_token=new_access_token,
        refresh_token=token_data.get("refresh_token", refresh_token),
        expires_at=(
            int(datetime.now(timezone.utc).timestamp() + expires_in)
            if expires_in
            else None
        ),
    )


async def refresh_oauth_token(
    user: User,
    oauth_account: OAuthAccount,
    db_session: AsyncSession,
    user_manager: BaseUserManager[User, Any],
) -> bool:
    """
    Attempt to refresh an OAuth token that's about to expire or has expired.
    Returns True if successful, False otherwise.
    """
    if not oauth_account.refresh_token:
        logger.warning(
            "No refresh token available for %s's %s account",
            user.email,
            oauth_account.oauth_name,
        )
        return False

    provider = oauth_account.oauth_name
    context = await _resolve_refresh_context(db_session, provider)
    if context is None:
        return False

    try:
        logger.info("Refreshing OAuth token for %s's %s account", user.email, provider)

        refreshed = await _request_login_token_refresh(
            context, oauth_account.refresh_token
        )
        if refreshed is None:
            return False

        updated_data: Dict[str, Any] = {
            "access_token": refreshed.access_token,
            "refresh_token": refreshed.refresh_token,
        }

        if refreshed.expires_at:
            updated_data["expires_at"] = refreshed.expires_at

            if get_security_settings().track_external_idp_expiry:
                oidc_expiry = datetime.fromtimestamp(
                    refreshed.expires_at, tz=timezone.utc
                )
                await user_manager.user_db.update(user, {"oidc_expiry": oidc_expiry})
                user.oidc_expiry = oidc_expiry

        await user_manager.user_db.update_oauth_account(  # ty: ignore[invalid-argument-type]
            user,  # ty: ignore[invalid-argument-type]
            cast(Any, oauth_account),
            updated_data,
        )

        logger.info("Successfully refreshed OAuth token for %s", user.email)
        return True

    except Exception as e:
        logger.exception("Error refreshing OAuth token: %s", str(e))
        return False


def refresh_oauth_account_sync(
    user: User, oauth_account: OAuthAccount, db_session: Session
) -> bool:
    """Refresh one login token with a sync session, for work that runs with
    no web request (background jobs, the sandbox proxy). The caller holds the
    lock and commits."""
    if not oauth_account.refresh_token:
        return False
    oauth_name = oauth_account.oauth_name
    try:
        provider = fetch_sso_provider_by_name(db_session, oauth_name)
        context = run_async_sync_no_cancel(
            _refresh_context_for_provider(provider, oauth_name)
        )
        if context is None:
            return False
        refreshed = run_async_sync_no_cancel(
            _request_login_token_refresh(context, oauth_account.refresh_token)
        )
    except Exception:
        logger.exception("Error refreshing OAuth token for %s", user.email)
        return False
    if refreshed is None:
        return False

    oauth_account.access_token = refreshed.access_token
    oauth_account.refresh_token = refreshed.refresh_token
    if refreshed.expires_at:
        oauth_account.expires_at = refreshed.expires_at
        if get_security_settings().track_external_idp_expiry:
            user.oidc_expiry = datetime.fromtimestamp(
                refreshed.expires_at, tz=timezone.utc
            )
    return True


async def _reload_oidc_expiry(db_session: AsyncSession, user: User) -> None:
    """This User was loaded before any concurrent refresh. Its oidc_expiry is
    re-read so a stale one cannot reject the request."""
    try:
        await reload_user_oidc_expiry(db_session, user)
    except Exception:
        logger.exception(
            "Could not reload oidc_expiry for %s, a stale value may "
            "reject this request",
            user.email,
        )


async def _refresh_if_still_stale(
    user: User,
    oauth_account: OAuthAccount,
    db_session: AsyncSession,
    user_manager: BaseUserManager[User, Any],
    now_timestamp: float,
    buffer_seconds: int,
) -> None:
    """Re-read the account under the refresh locks, so a caller that waited
    sees the refreshed `expires_at` (and `refresh_token` for IdPs that
    rotate) and skips the redundant POST."""
    try:
        await db_session.refresh(oauth_account)
    except Exception:
        pass

    await _reload_oidc_expiry(db_session, user)

    if (
        oauth_account.expires_at
        and oauth_account.expires_at - now_timestamp >= buffer_seconds
    ):
        return

    logger.info("OAuth token for %s is about to expire - refreshing", user.email)
    success = await refresh_oauth_token(user, oauth_account, db_session, user_manager)
    if not success:
        logger.warning(
            "Failed to refresh OAuth token. User may need to re-authenticate."
        )


async def _stored_token_backed_off(
    db_session: AsyncSession, user: User, oauth_account: OAuthAccount
) -> bool:
    """True when the refresh token in the database is in backoff. A login
    since this request loaded the user can store a new token and a new
    oidc_expiry, so both are re-read before the skip."""
    if not await asyncio.to_thread(login_refresh_refused, oauth_account.refresh_token):
        return False
    try:
        await db_session.refresh(oauth_account)
    except Exception:
        pass
    await _reload_oidc_expiry(db_session, user)
    stored_token = oauth_account.refresh_token
    return not stored_token or await asyncio.to_thread(
        login_refresh_refused, stored_token
    )


async def check_and_refresh_oauth_tokens(
    user: User,
    db_session: AsyncSession,
    user_manager: BaseUserManager[User, Any],
) -> None:
    """
    Check if any OAuth tokens are expired or about to expire and refresh them.
    """
    if not hasattr(user, "oauth_accounts") or not user.oauth_accounts:
        return

    now_timestamp = datetime.now(timezone.utc).timestamp()

    # Buffer time to refresh tokens before they expire (in seconds)
    buffer_seconds = 300  # 5 minutes

    for oauth_account in user.oauth_accounts:
        # Skip accounts without refresh tokens
        if not oauth_account.refresh_token:
            continue

        if (
            oauth_account.expires_at
            and oauth_account.expires_at - now_timestamp < buffer_seconds
        ):
            # Skip quietly: the refusal was logged when it was cached.
            if await _stored_token_backed_off(db_session, user, oauth_account):
                continue
            try:
                async with async_cache_shared_lock(
                    onyx_login_refresh_lock_name(user.id),
                    max_time_lock_held_s=LOGIN_REFRESH_LOCK_LEASE_S,
                    wait_for_lock_s=LOGIN_REFRESH_LOCK_WAIT_S,
                    logger=logger,
                ):
                    await _refresh_if_still_stale(
                        user,
                        oauth_account,
                        db_session,
                        user_manager,
                        now_timestamp,
                        buffer_seconds,
                    )
            except CacheLockAcquisitionError:
                logger.warning(
                    "OAuth token refresh for %s is already running elsewhere",
                    user.email,
                )
                await _reload_oidc_expiry(db_session, user)


async def check_oauth_account_has_refresh_token(
    user: User,  # noqa: ARG001
    oauth_account: OAuthAccount,
) -> bool:
    """
    Check if an OAuth account has a refresh token.
    Returns True if a refresh token exists, False otherwise.
    """
    return bool(oauth_account.refresh_token)


async def get_oauth_accounts_requiring_refresh_token(user: User) -> List[OAuthAccount]:
    """
    Returns a list of OAuth accounts for a user that are missing refresh tokens.
    These accounts will need re-authentication to get refresh tokens.
    """
    if not hasattr(user, "oauth_accounts") or not user.oauth_accounts:
        return []

    accounts_needing_refresh = []
    for oauth_account in user.oauth_accounts:
        has_refresh_token = await check_oauth_account_has_refresh_token(
            user, oauth_account
        )
        if not has_refresh_token:
            accounts_needing_refresh.append(oauth_account)

    return accounts_needing_refresh
