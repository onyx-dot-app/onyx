"""Per-request-resolved multi-provider OAuth2/OIDC login.

Resolves the enabled provider row from the database on each request so one
deployment can serve multiple Google and generic OIDC IdPs. Ships dark when no
matching provider rows exist.

Provider rows are per-workspace, and on cloud a login request carries no session
to resolve the workspace from. Both halves of the flow therefore name it
explicitly: authorize takes the signed pin discovery issued, and the callback
reads it back out of the OAuth state Onyx signed on the way out.
"""

import asyncio
import copy
import hashlib
import json
import uuid
from collections import Counter
from collections.abc import AsyncGenerator, Generator
from contextlib import contextmanager
from enum import Enum
from typing import Any
from urllib.parse import quote_plus, urlencode

import httpx
from cachetools import TTLCache
from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi_users.authentication import Strategy
from httpx_oauth.clients.google import GoogleOAuth2
from httpx_oauth.clients.openid import BASE_SCOPES, OpenIDConfigurationError
from httpx_oauth.exceptions import GetIdEmailError
from httpx_oauth.oauth2 import BaseOAuth2, GetAccessTokenError, OAuth2Token
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from onyx.auth.mobile_sso.sso_completion import apply_mobile_state
from onyx.auth.oidc_client import VerifiedEmailOpenID, log_token_exchange_failure
from onyx.auth.sso_tenant_token import (
    SSO_TENANT_TOKEN_PARAM,
    decode_sso_tenant_token,
)
from onyx.auth.sso_url_guard import (
    UnsafeSSOUrl,
    validate_discovered_endpoints,
    validate_idp_url,
)
from onyx.auth.sso_web_error import delete_pkce_cookie, redirect_sso_errors_to_web
from onyx.auth.users import (
    CSRF_TOKEN_COOKIE_NAME,
    CSRF_TOKEN_KEY,
    STATE_TOKEN_LIFETIME_SECONDS,
    OAuth2AuthorizeResponse,
    UserManager,
    auth_backend,
    complete_login_flow,
    decode_and_validate_oauth_state,
    generate_csrf_token,
    generate_pkce_pair,
    generate_state_token,
    get_pkce_cookie_name,
    get_user_manager,
)
from onyx.configs.app_configs import (
    GOOGLE_LOGIN_BASE_SCOPES,
    GOOGLE_OAUTH_SCOPE_OVERRIDE,
    OIDC_PKCE_ENABLED,
    OIDC_SCOPE_OVERRIDE,
    USER_AUTH_SECRET,
    WEB_DOMAIN,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import SSOProviderType
from onyx.db.models import SSOProvider, User
from onyx.db.sso_provider import (
    fetch_sso_provider_by_name,
    sso_login_callback_uri,
    validate_sso_config,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.utils.fleet_telemetry import LoginFailure
from onyx.utils.logger import setup_logger
from onyx.utils.url import sanitize_next_url
from shared_configs.configs import MULTI_TENANT
from shared_configs.contextvars import (
    CURRENT_TENANT_ID_CONTEXTVAR,
    SESSION_TENANT_OVERRIDE_CONTEXTVAR,
    get_current_tenant_id,
)

logger = setup_logger()

router = APIRouter(prefix="/auth/oidc")

_NO_WORKSPACE_DETAIL = (
    "Sign-in did not identify a workspace. Return to the login page and enter "
    "your email to continue."
)

# Named in the OAuth state so the callback can reach the workspace whose
# provider row started the flow.
_STATE_TENANT_KEY = "tenant_id"
# Set only by the admin sign-in test. The callback then reports what the
# provider returned and stops before it reads or writes a user.
_STATE_SIGN_IN_TEST_KEY = "sign_in_test"
SIGN_IN_TEST_RESULT_PATH = "/auth/sso-test"

_CLIENT_CACHE_TTL_SECONDS = 600
# The text of a provider's error goes in the fragment of the sign-in test
# result URL. The limit keeps that URL well under the size that browsers and
# proxies accept.
_PROVIDER_ANSWER_MAX_ENCODED_BYTES = 1800
# Hardcoded off: linking a second IdP to an existing account by verified email is
# an account-takeover vector when two IdPs can assert one domain.
_ALLOW_AUTO_LINK = False

_ClientKey = tuple[str, str, SSOProviderType, str]
_CLIENT_CACHE: TTLCache[_ClientKey, BaseOAuth2[Any]] = TTLCache(
    maxsize=128, ttl=_CLIENT_CACHE_TTL_SECONDS
)
_CLIENT_BUILDS: dict[_ClientKey, asyncio.Task[BaseOAuth2[Any]]] = {}
# The HTTP timeout starts again with each byte, so a provider that sends its
# document very slowly needs a limit for the whole fetch.
_CLIENT_FETCH_LIMIT_SECONDS = 15.0
# A thread cannot be cancelled, so a fetch over the limit keeps its thread until
# the provider ends it. This bounds the threads that one provider can hold.
_MAX_FETCH_THREADS_PER_PROVIDER = 3
_FETCH_THREADS: Counter[_ClientKey] = Counter()
_COOKIE_SECURE = WEB_DOMAIN.startswith("https")


@contextmanager
def _pinned_workspace(tenant_id: str | None) -> Generator[None, None, None]:
    """Bind the authorize call, or the callback's whole tail, to one workspace.
    The override is what keeps a pinned login there: session issuance and
    post-register read it instead of re-deriving from the address."""
    if not MULTI_TENANT:
        yield
        return
    if not tenant_id:
        raise OnyxError(OnyxErrorCode.UNAUTHORIZED, _NO_WORKSPACE_DETAIL)
    tenant_token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
    override_token = SESSION_TENANT_OVERRIDE_CONTEXTVAR.set(tenant_id)
    try:
        yield
    finally:
        SESSION_TENANT_OVERRIDE_CONTEXTVAR.reset(override_token)
        CURRENT_TENANT_ID_CONTEXTVAR.reset(tenant_token)


async def pin_authorize_workspace(request: Request) -> AsyncGenerator[None, None]:
    """The authorize call has no session cookie to resolve a workspace from and
    instead presents the pin discovery issued."""
    workspace_token = request.query_params.get(SSO_TENANT_TOKEN_PARAM)
    tenant_id = decode_sso_tenant_token(workspace_token) if workspace_token else None
    with _pinned_workspace(tenant_id):
        yield


def _state_workspace(state_data: dict[str, Any]) -> str | None:
    tenant_id = state_data.get(_STATE_TENANT_KEY)
    return tenant_id if isinstance(tenant_id, str) and tenant_id else None


def _resolve_oidc_provider(
    db_session: Session, provider_name: str
) -> tuple[SSOProvider, dict[str, Any]]:
    provider = fetch_sso_provider_by_name(
        db_session=db_session,
        name=provider_name,
        enabled_only=True,
    )
    if provider is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "unknown OIDC provider")
    if provider.provider_type not in (
        SSOProviderType.GOOGLE_OAUTH,
        SSOProviderType.OIDC,
    ):
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "unknown OIDC provider")
    return provider, _login_config(provider)


def _login_config(provider: SSOProvider) -> dict[str, Any]:
    if provider.config is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "unknown OIDC provider")

    raw_config = provider.config.get_value(apply_mask=False)
    try:
        return validate_sso_config(provider.provider_type, raw_config)
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "unknown OIDC provider") from e


async def _load_oidc_provider(
    provider_name: str,
) -> tuple[SSOProvider, dict[str, Any]]:
    """The session closes before the caller calls the IdP, and its connection is
    taken in a thread. Many sign-ins at once would otherwise use up the pool, and a
    wait for a connection on the event loop stops the requests that could give one
    back."""

    def read() -> tuple[SSOProvider, dict[str, Any]]:
        with get_session_with_current_tenant() as db_session:
            return _resolve_oidc_provider(db_session, provider_name)

    return await run_in_threadpool(read)


def _pkce_enabled(config: dict[str, Any]) -> bool:
    """PKCE is on when the provider row enables it. The deployment-wide env
    flag can still force it on while that flag exists."""
    return bool(config.get("pkce_enabled")) or OIDC_PKCE_ENABLED


def _drop_unadvertised_offline_access(client: BaseOAuth2[Any]) -> None:
    """Some IdPs (e.g. Amazon Cognito) fail the entire authorize request on
    scopes they don't support, so the auto-added offline_access scope only
    survives when the discovery doc advertises it. A discovery doc without
    scopes_supported keeps the scope, since support can't be ruled out."""
    discovery = (
        getattr(client, "openid_configuration", None) or {}  # ods: ignore[getattr]
    )
    supported = discovery.get("scopes_supported")
    if supported is None or "offline_access" in supported:
        return
    client.base_scopes = [
        scope for scope in (client.base_scopes or []) if scope != "offline_access"
    ]


def _build_client(provider: SSOProvider, config: dict[str, Any]) -> BaseOAuth2[Any]:
    if provider.provider_type is SSOProviderType.OIDC:
        # Re-checked here, not just on write, so a row stored before the guard
        # existed cannot be fetched either. Cached with the client, so this
        # costs one resolution per TTL rather than one per login.
        validate_idp_url(config["openid_config_url"], field="openid_config_url")
        # Scope overrides let providers request extra API scopes (e.g. MS Graph
        # User.Read for claims capture): the row's scopes win, then the env
        # override while it exists. offline_access secures refresh tokens.
        scopes = list(config.get("scopes") or OIDC_SCOPE_OVERRIDE or BASE_SCOPES)
        offline_access_auto_added = "offline_access" not in scopes
        if offline_access_auto_added:
            scopes.append("offline_access")
        client = VerifiedEmailOpenID(
            config["client_id"],
            config["client_secret"],
            config["openid_config_url"],
            name=provider.name,
            base_scopes=scopes,
            require_verified_email=config.get("require_verified_email", False),
        )
        # The document is attacker-chosen once its URL is, and the endpoints it
        # names are fetched next, so they get the same treatment as the URL.
        validate_discovered_endpoints(
            getattr(client, "openid_configuration", None)  # ods: ignore[getattr]
        )
        # Explicitly configured offline_access is always respected as-is.
        if offline_access_auto_added:
            _drop_unadvertised_offline_access(client)
        return client
    if provider.provider_type is SSOProviderType.GOOGLE_OAUTH:
        return GoogleOAuth2(
            config["client_id"],
            config["client_secret"],
            scopes=list(
                config.get("scopes")
                or GOOGLE_OAUTH_SCOPE_OVERRIDE
                or GOOGLE_LOGIN_BASE_SCOPES
            ),
            name=provider.name,
        )

    raise OnyxError(OnyxErrorCode.NOT_FOUND, "unknown OIDC provider")


def _get_cache_key(provider: SSOProvider, config: dict[str, Any]) -> _ClientKey:
    config_hash = hashlib.sha256(
        json.dumps(config, sort_keys=True).encode("utf-8")
    ).hexdigest()
    # Tenant-scope the key so two tenants with a same-named provider never share
    # a client.
    return get_current_tenant_id(), provider.name, provider.provider_type, config_hash


async def _build_and_cache_client(
    cache_key: _ClientKey, provider: SSOProvider, config: dict[str, Any]
) -> BaseOAuth2[Any]:
    if _FETCH_THREADS[cache_key] >= _MAX_FETCH_THREADS_PER_PROVIDER:
        raise OpenIDConfigurationError("Earlier fetches of this provider still run")
    _FETCH_THREADS[cache_key] += 1
    fetch = asyncio.create_task(run_in_threadpool(_build_client, provider, config))

    def finish(done: asyncio.Task[BaseOAuth2[Any]]) -> None:
        _FETCH_THREADS[cache_key] -= 1
        if not _FETCH_THREADS[cache_key]:
            del _FETCH_THREADS[cache_key]
        # A fetch that ends after the limit still helps the next sign-in. The read
        # of the exception keeps asyncio from logging it.
        if not done.cancelled() and done.exception() is None:
            _CLIENT_CACHE.setdefault(cache_key, done.result())

    fetch.add_done_callback(finish)
    done, _ = await asyncio.wait({fetch}, timeout=_CLIENT_FETCH_LIMIT_SECONDS)
    if not done:
        raise OpenIDConfigurationError("The provider did not answer in time")
    return fetch.result()


async def _get_oauth_client(
    provider: SSOProvider, config: dict[str, Any]
) -> BaseOAuth2[Any]:
    # Building an OIDC client fetches the IdP discovery doc over the network, so
    # cache per provider+config (Google clients share the cache, no fetch). The
    # TTL bounds how long stale IdP discovery data lives before a rebuild.
    cache_key = _get_cache_key(provider, config)
    cached_client = _CLIENT_CACHE.get(cache_key)
    if cached_client is not None:
        return cached_client

    # Concurrent sign-ins share one fetch, so a slow IdP takes one thread and not
    # one for each sign-in. A failed fetch is not kept.
    build = _CLIENT_BUILDS.get(cache_key)
    if build is None:
        build = asyncio.create_task(
            _build_and_cache_client(cache_key, provider, config)
        )
        _CLIENT_BUILDS[cache_key] = build

        def finish(done: asyncio.Task[BaseOAuth2[Any]]) -> None:
            _CLIENT_BUILDS.pop(cache_key, None)
            # asyncio logs an exception that nobody reads, as when all waiting
            # sign-ins were cancelled.
            if not done.cancelled():
                done.exception()

        build.add_done_callback(finish)
    # `wait` does not cancel the fetch when one of the sign-ins is cancelled.
    await asyncio.wait({build})
    error = build.exception()
    if isinstance(error, UnsafeSSOUrl):
        # A row stored before the write guard, or a discovery doc that started
        # naming a rejected endpoint, reaches this browser-facing path. Surface a
        # clean error rather than letting the ValueError escape as a raw 400.
        raise OnyxError(
            OnyxErrorCode.BAD_GATEWAY,
            "This provider's sign-in URL is not reachable.",
        ) from error
    if error is not None:
        # Each sign-in raises its own copy. The traceback of a shared exception
        # grows with each of them, and each one logs it.
        raise copy.copy(error) from error
    return build.result()


def _set_oauth_cookie(
    response: Response,
    *,
    key: str,
    value: str,
) -> None:
    response.set_cookie(
        key=key,
        value=value,
        max_age=STATE_TOKEN_LIFETIME_SECONDS,
        path="/",
        secure=_COOKIE_SECURE,
        httponly=True,
        samesite="lax",
    )


def _callback_uri(provider: SSOProvider, config: dict[str, Any]) -> str:
    # Legacy-callback rows land on the web wrappers at the legacy paths, which
    # forward to this router. The fixed /callback below resolves the row from
    # the signed state.
    return sso_login_callback_uri(provider, config, WEB_DOMAIN)


@router.get(
    "/{provider_name}/authorize", dependencies=[Depends(pin_authorize_workspace)]
)
async def oidc_login_for_provider(
    provider_name: str,
    request: Request,
    # A browser that opens this URL itself (a native app's sign-in) needs the
    # redirect; the web page reads the URL from the JSON instead.
    redirect: bool = Query(False),
    # Native-app SSO: present => the callback returns a one-time PKCE code to
    # the app's allowlisted deep link instead of a web session cookie.
    mobile_redirect_uri: str | None = Query(None),
    app_state: str | None = Query(None),
    app_code_challenge: str | None = Query(None),
) -> Response:
    provider, config = await _load_oidc_provider(provider_name)
    return await _authorize_response(
        provider,
        config,
        request,
        redirect=redirect,
        mobile_redirect_uri=mobile_redirect_uri,
        app_state=app_state,
        app_code_challenge=app_code_challenge,
        sign_in_test=False,
    )


async def sign_in_test_authorize_response(
    provider: SSOProvider, request: Request
) -> Response:
    """Start a sign-in test: the authorization URL of a real login, with a
    signed state that makes the callback stop before it reads or writes a
    user. Only the admin API calls this, so only an admin can mint that state."""
    return await _authorize_response(
        provider,
        _login_config(provider),
        request,
        redirect=False,
        mobile_redirect_uri=None,
        app_state=None,
        app_code_challenge=None,
        sign_in_test=True,
    )


async def _authorize_response(
    provider: SSOProvider,
    config: dict[str, Any],
    request: Request,
    *,
    redirect: bool,
    mobile_redirect_uri: str | None,
    app_state: str | None,
    app_code_challenge: str | None,
    sign_in_test: bool,
) -> Response:
    client = await _get_oauth_client(provider, config)
    redirect_uri = _callback_uri(provider, config)
    next_url = sanitize_next_url(request.query_params.get("next"))
    csrf_token = generate_csrf_token()
    use_pkce = _pkce_enabled(config)
    state_data: dict[str, Any] = {
        "next_url": next_url,
        "provider_name": provider.name,
        # Pins this flow's PKCE mode, so a provider edit mid-login cannot
        # make the callback disagree with the authorization request.
        "pkce": use_pkce,
        # The IdP redirect arrives with no session, so the state is the only
        # thing carrying the workspace across the round trip.
        _STATE_TENANT_KEY: get_current_tenant_id(),
        CSRF_TOKEN_KEY: csrf_token,
    }
    if sign_in_test:
        state_data[_STATE_SIGN_IN_TEST_KEY] = True
    # No-op for web; for a native app, marks the signed state so the shared
    # login completion returns the app's one-time code.
    apply_mobile_state(state_data, mobile_redirect_uri, app_state, app_code_challenge)
    state = generate_state_token(state_data, USER_AUTH_SECRET)

    extras: dict[str, str] | None = None
    if provider.provider_type is SSOProviderType.GOOGLE_OAUTH:
        extras = {"access_type": "offline", "prompt": "consent"}

    code_verifier: str | None = None
    if use_pkce:
        code_verifier, code_challenge = generate_pkce_pair()
        authorization_url = await client.get_authorization_url(
            redirect_uri,
            state=state,
            code_challenge=code_challenge,
            code_challenge_method="S256",
            extras_params=extras,
        )
    else:
        authorization_url = await client.get_authorization_url(
            redirect_uri,
            state=state,
            extras_params=extras,
        )

    response: Response
    if redirect:
        response = RedirectResponse(authorization_url, status_code=302)
    else:
        response = JSONResponse(
            content=OAuth2AuthorizeResponse(
                authorization_url=authorization_url
            ).model_dump()
        )
    _set_oauth_cookie(
        response,
        key=CSRF_TOKEN_COOKIE_NAME,
        value=csrf_token,
    )
    if code_verifier is not None:
        _set_oauth_cookie(
            response,
            key=get_pkce_cookie_name(state),
            value=code_verifier,
        )

    return response


class _CallbackFlow(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    client: BaseOAuth2[Any]
    config: dict[str, Any]
    redirect_uri: str
    allowed_email_domains: list[str]
    provider_id: int
    enforce_verified_domain: bool


async def _load_callback_flow(provider_name: str) -> _CallbackFlow:
    provider, config = await _load_oidc_provider(provider_name)
    return _CallbackFlow(
        client=await _get_oauth_client(provider, config),
        config=config,
        redirect_uri=_callback_uri(provider, config),
        allowed_email_domains=list(provider.allowed_email_domains),
        provider_id=provider.id,
        # A tenant-controlled OIDC IdP can assert any address, so its login
        # may only vouch for a domain the workspace has verified. Google
        # cannot assert a domain it does not own, so it is trusted as-is.
        enforce_verified_domain=(
            provider.provider_type is not SSOProviderType.GOOGLE_OAUTH
        ),
    )


async def _exchange_code(
    request: Request,
    flow: _CallbackFlow,
    code: str,
    state: str,
    state_data: dict[str, Any],
) -> tuple[OAuth2Token, bool]:
    """Trade the authorization code for a token. Returns it with the flow's
    PKCE mode."""
    # The state pins the flow's PKCE mode. States without the claim fall
    # back to the row's setting so logins in flight across a deploy complete.
    use_pkce = (
        bool(state_data["pkce"]) if "pkce" in state_data else _pkce_enabled(flow.config)
    )
    code_verifier: str | None = None
    if use_pkce:
        code_verifier = request.cookies.get(get_pkce_cookie_name(state))
        if not code_verifier:
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                "Missing PKCE verifier cookie in OAuth callback",
            )

    try:
        token = await flow.client.get_access_token(
            code, flow.redirect_uri, code_verifier
        )
    except GetAccessTokenError as e:
        log_token_exchange_failure(e)
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "Authorization code exchange failed",
        ) from e
    return token, use_pkce


class SignInTestFailure(str, Enum):
    """Why a sign-in test failed. The result page has a message for each."""

    DENIED = "denied"
    INVALID = "invalid"
    PROVIDER = "provider"
    EXCHANGE = "exchange"
    IDENTITY = "identity"


def _provider_error_reason(response: httpx.Response | None) -> str:
    """The provider's own reason for an error, such as an API that is not
    enabled. Only the standard error fields: a raw body can hold user data."""
    if response is None:
        return ""
    try:
        body = response.json()
    except ValueError:
        return "body is not JSON"
    if not isinstance(body, dict):
        return "body is not a JSON object"
    error = body.get("error")
    if isinstance(error, dict):
        reason, detail = error.get("status"), error.get("message")
    else:
        reason, detail = error, body.get("error_description")
    return _cut_provider_answer(f"{reason or ''} {detail or ''}")


def _cut_provider_answer(text: str) -> str:
    """Cut text that a provider sent to the size limit of the result URL. The
    URL holds the text percent-encoded, so the limit counts encoded bytes."""
    kept: list[str] = []
    size = 0
    for character in text.strip():
        size += len(quote_plus(character))
        if size > _PROVIDER_ANSWER_MAX_ENCODED_BYTES:
            break
        kept.append(character)
    return "".join(kept)


def _is_sign_in_test(request: Request, state: str | None, provider_name: str) -> bool:
    """True only for a valid state that the admin sign-in test signed. A state
    that fails validation is not a test, so the login path rejects it."""
    if state is None:
        return False
    try:
        state_data = decode_and_validate_oauth_state(
            request=request,
            state_value=state,
            state_secret=USER_AUTH_SECRET,
            expected_provider_name=provider_name,
        )
    except OnyxError:
        return False
    return state_data.get(_STATE_SIGN_IN_TEST_KEY) is True


async def _run_sign_in_test(
    request: Request,
    provider_name: str,
    code: str | None,
    state: str,
    error: str | None,
) -> tuple[SignInTestFailure | None, str | None, str]:
    """Do what a login does up to the verified identity, and no more."""
    if error is not None:
        # The standard error fields of the provider's redirect.
        description = request.query_params.get("error_description") or ""
        return (
            SignInTestFailure.DENIED,
            None,
            _cut_provider_answer(f"{error} {description}"),
        )
    if code is None:
        return SignInTestFailure.INVALID, None, ""
    state_data = decode_and_validate_oauth_state(
        request=request,
        state_value=state,
        state_secret=USER_AUTH_SECRET,
        expected_provider_name=provider_name,
    )
    with _pinned_workspace(_state_workspace(state_data)):
        # A provider that does not answer is a result of the test, not a
        # server error: the three steps catch the network failure too.
        try:
            flow = await _load_callback_flow(provider_name)
        except (OnyxError, OpenIDConfigurationError, httpx.RequestError) as e:
            logger.warning(
                "Sign-in test of %s: provider not usable: %s", provider_name, e
            )
            return SignInTestFailure.PROVIDER, None, ""
        try:
            token, _ = await _exchange_code(request, flow, code, state, state_data)
        except (OnyxError, httpx.RequestError) as e:
            logger.warning(
                "Sign-in test of %s: code exchange failed: %s", provider_name, e
            )
            cause = e.__cause__
            return (
                SignInTestFailure.EXCHANGE,
                None,
                _provider_error_reason(cause.response)
                if isinstance(cause, GetAccessTokenError)
                else "",
            )
        try:
            _, account_email = await flow.client.get_id_email(token["access_token"])
        except GetIdEmailError as e:
            reason = _provider_error_reason(e.response)
            logger.warning(
                "Sign-in test of %s: no verified identity: %s (provider answered %s: %s)",
                provider_name,
                e,
                e.response.status_code if e.response is not None else "nothing",
                reason,
            )
            return SignInTestFailure.IDENTITY, None, reason
        except httpx.RequestError as e:
            logger.warning(
                "Sign-in test of %s: the identity request failed: %s", provider_name, e
            )
            return SignInTestFailure.IDENTITY, None, ""
    if account_email is None:
        return SignInTestFailure.IDENTITY, None, ""
    return None, account_email, ""


async def _finish_sign_in_test(
    request: Request,
    provider_name: str,
    code: str | None,
    state: str | None,
    error: str | None,
) -> Response:
    """End a sign-in test on its result page. This path has no user manager
    and no session strategy, so it cannot create a user, a link or a session."""
    if state is None:
        raise RuntimeError("Bug: a sign-in test has a validated state")
    failure, account_email, provider_answer = await _run_sign_in_test(
        request, provider_name, code, state, error
    )
    params = {"provider": provider_name}
    if failure is not None:
        params["failure"] = failure.value
        # The provider's own words, for the admin who runs the test.
        if provider_answer:
            params["answer"] = provider_answer
    elif account_email is not None:
        params["email"] = account_email
    # In the fragment, which a browser does not send to a server: the result
    # holds an email address, and it must not reach an access log.
    response = RedirectResponse(
        f"{WEB_DOMAIN}{SIGN_IN_TEST_RESULT_PATH}#{urlencode(params)}",
        status_code=302,
    )
    if request.cookies.get(get_pkce_cookie_name(state)) is not None:
        delete_pkce_cookie(response, state)
    return response


@router.get("/callback")
@redirect_sso_errors_to_web(LoginFailure.OIDC)
async def oidc_login_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    strategy: Strategy[User, uuid.UUID] = Depends(auth_backend.get_strategy),
    user_manager: UserManager = Depends(get_user_manager),
) -> Response:
    """Fixed callback for rows whose IdP client allowlists a legacy redirect
    URI. The row is resolved from the signed state, the same per-request
    routing the SAML callback does with issuers."""
    if state is None:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "Missing state parameter in OAuth callback",
        )
    state_data = decode_and_validate_oauth_state(
        request=request,
        state_value=state,
        state_secret=USER_AUTH_SECRET,
    )
    provider_name = state_data.get("provider_name")
    if not provider_name:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "OAuth state does not identify a provider",
        )
    return await oidc_login_callback_for_provider(
        provider_name=provider_name,
        request=request,
        code=code,
        state=state,
        error=error,
        strategy=strategy,
        user_manager=user_manager,
    )


@router.get("/{provider_name}/callback")
@redirect_sso_errors_to_web(LoginFailure.OIDC)
async def oidc_login_callback_for_provider(
    provider_name: str,
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    strategy: Strategy[User, uuid.UUID] = Depends(auth_backend.get_strategy),
    user_manager: UserManager = Depends(get_user_manager),
) -> Response:
    if _is_sign_in_test(request, state, provider_name):
        return await _finish_sign_in_test(request, provider_name, code, state, error)

    if error is not None:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "Authorization request failed or was denied",
        )
    if code is None:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "Missing authorization code in OAuth callback",
        )
    if state is None:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "Missing state parameter in OAuth callback",
        )

    # Validated before the workspace is read out of it, so a tampered or expired
    # state is rejected here before any workspace is selected.
    state_data = decode_and_validate_oauth_state(
        request=request,
        state_value=state,
        state_secret=USER_AUTH_SECRET,
        expected_provider_name=provider_name,
    )
    pinned_tenant_id = _state_workspace(state_data)

    # Everything below runs inside the pinned workspace: the client cache is
    # keyed on the current tenant, and session issuance reads the override.
    with _pinned_workspace(pinned_tenant_id):
        flow = await _load_callback_flow(provider_name)
        token, use_pkce = await _exchange_code(request, flow, code, state, state_data)

        redirect_response = await complete_login_flow(
            oauth_client=flow.client,
            token=token,
            state_data=state_data,
            request=request,
            user_manager=user_manager,
            backend=auth_backend,
            strategy=strategy,
            associate_by_email=_ALLOW_AUTO_LINK,
            is_verified_by_default=True,
            allowed_email_domains_override=flow.allowed_email_domains,
            enforce_verified_domain=flow.enforce_verified_domain,
            sso_provider_id=flow.provider_id,
        )

    if use_pkce:
        delete_pkce_cookie(redirect_response, state)

    return redirect_response
