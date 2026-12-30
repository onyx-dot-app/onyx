"""Unit coverage for the DB-backed OIDC/Google router: fail-closed provider
resolution, the per-provider client cache (keying, config-rotation bust),
per-provider client construction, and OAuth state/CSRF validation. No DB, no
network, no live IdP."""

import asyncio
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI, Response
from httpx_oauth.clients.google import GoogleOAuth2
from httpx_oauth.clients.openid import OpenIDConfigurationError
from httpx_oauth.exceptions import GetIdEmailError
from sqlalchemy.orm import Session

from onyx.auth import users
from onyx.auth.oidc_client import OpenIDConfigurationIssuerMismatch
from onyx.auth.sso_url_guard import UnsafeSSOUrl
from onyx.auth.users import (
    CSRF_TOKEN_COOKIE_NAME,
    CSRF_TOKEN_KEY,
    decode_and_validate_oauth_state,
    generate_csrf_token,
    generate_state_token,
)
from onyx.db.enums import SSOProviderType
from onyx.db.models import SSOProvider
from onyx.error_handling.exceptions import OnyxError
from onyx.server import oidc_multi
from onyx.utils.sensitive import make_mock_sensitive_value

_OIDC_CONFIG = {
    "client_id": "cid",
    "client_secret": "secret",
    "openid_config_url": "https://idp.example.com/.well-known/openid-configuration",
}
_GOOGLE_CONFIG = {"client_id": "gid", "client_secret": "gsecret"}


@pytest.fixture(autouse=True)
def _stub_idp_url_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    # These tests build clients from fake IdP URLs and stay off the network. The
    # URL guard's own DNS/SSRF checks live in test_sso_url_guard.
    monkeypatch.setattr(oidc_multi, "validate_idp_url", lambda *_a, **_k: None)
    monkeypatch.setattr(
        oidc_multi, "validate_discovered_endpoints", lambda *_a, **_k: None
    )


_DB = cast(Session, object())
_TEST_SECRET = "unit-test-secret"


def _provider(**overrides: object) -> SSOProvider:
    base: dict[str, Any] = {
        "name": "okta",
        "provider_type": SSOProviderType.OIDC,
        "allowed_email_domains": ["companya.com"],
        "config": make_mock_sensitive_value(dict(_OIDC_CONFIG)),
    }
    base.update(overrides)
    return cast(SSOProvider, SimpleNamespace(**base))


def test_resolve_oidc_returns_config(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _provider()
    monkeypatch.setattr(
        oidc_multi, "fetch_sso_provider_by_name", lambda **_kw: provider
    )
    resolved, config = oidc_multi._resolve_oidc_provider(_DB, "okta")
    assert resolved is provider
    assert config == {
        **_OIDC_CONFIG,
        "legacy_callback": False,
        "require_verified_email": False,
        "pkce_enabled": False,
        "scopes": [],
    }


def test_resolve_google_returns_config(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _provider(
        name="google",
        provider_type=SSOProviderType.GOOGLE_OAUTH,
        config=make_mock_sensitive_value(dict(_GOOGLE_CONFIG)),
    )
    monkeypatch.setattr(
        oidc_multi, "fetch_sso_provider_by_name", lambda **_kw: provider
    )
    _resolved, config = oidc_multi._resolve_oidc_provider(_DB, "google")
    assert config == {
        **_GOOGLE_CONFIG,
        "legacy_callback": False,
        "pkce_enabled": False,
        "scopes": [],
    }


def test_resolve_fail_closed_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(oidc_multi, "fetch_sso_provider_by_name", lambda **_kw: None)
    with pytest.raises(OnyxError):
        oidc_multi._resolve_oidc_provider(_DB, "missing")


def test_resolve_fail_closed_saml_type(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _provider(provider_type=SSOProviderType.SAML)
    monkeypatch.setattr(
        oidc_multi, "fetch_sso_provider_by_name", lambda **_kw: provider
    )
    with pytest.raises(OnyxError):
        oidc_multi._resolve_oidc_provider(_DB, "saml-row")


def test_resolve_fail_closed_incomplete_config(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _provider(
        config=make_mock_sensitive_value({"client_id": "c", "client_secret": "s"})
    )
    monkeypatch.setattr(
        oidc_multi, "fetch_sso_provider_by_name", lambda **_kw: provider
    )
    with pytest.raises(OnyxError):
        oidc_multi._resolve_oidc_provider(_DB, "okta")


def test_cache_key_stable_and_config_sensitive() -> None:
    provider = _provider()
    key = oidc_multi._get_cache_key(provider, dict(_OIDC_CONFIG))
    assert key == oidc_multi._get_cache_key(provider, dict(_OIDC_CONFIG))
    rotated = oidc_multi._get_cache_key(
        provider, {**_OIDC_CONFIG, "client_secret": "rotated"}
    )
    assert key != rotated


def test_build_client_google_uses_provider_name() -> None:
    provider = _provider(name="google", provider_type=SSOProviderType.GOOGLE_OAUTH)
    client = oidc_multi._build_client(provider, dict(_GOOGLE_CONFIG))
    assert client.name == "google"


def test_build_client_oidc_uses_provider_name(monkeypatch: pytest.MonkeyPatch) -> None:
    # VerifiedEmailOpenID.__init__ fetches the discovery doc over the network.
    # Stub it so the unit test stays offline.
    def _fake_openid(
        _client_id: str,
        _client_secret: str,
        _config_url: str,
        *,
        name: str,
        **_kwargs: Any,
    ) -> Any:
        return SimpleNamespace(name=name)

    monkeypatch.setattr(oidc_multi, "VerifiedEmailOpenID", _fake_openid)
    client = oidc_multi._build_client(_provider(name="okta"), dict(_OIDC_CONFIG))
    assert client.name == "okta"


def _openid_stub_with_discovery(scopes_supported: list[str] | None) -> Any:
    class _FakeOpenID:
        def __init__(
            self,
            _client_id: str,
            _client_secret: str,
            _config_url: str,
            *,
            name: str,
            base_scopes: list[str] | None = None,
            **_kwargs: Any,
        ) -> None:
            self.name = name
            self.base_scopes = list(base_scopes or [])
            self.openid_configuration: dict[str, Any] = (
                {}
                if scopes_supported is None
                else {"scopes_supported": scopes_supported}
            )

    return _FakeOpenID


def test_offline_access_dropped_when_idp_does_not_advertise_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Amazon Cognito advertises scopes_supported without offline_access and
    # rejects the whole authorize request when it is included.
    monkeypatch.setattr(
        oidc_multi,
        "VerifiedEmailOpenID",
        _openid_stub_with_discovery(["openid", "email", "profile"]),
    )
    client = oidc_multi._build_client(_provider(), dict(_OIDC_CONFIG))
    assert "offline_access" not in (client.base_scopes or [])


def test_offline_access_kept_when_idp_advertises_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        oidc_multi,
        "VerifiedEmailOpenID",
        _openid_stub_with_discovery(["openid", "email", "offline_access"]),
    )
    client = oidc_multi._build_client(_provider(), dict(_OIDC_CONFIG))
    assert "offline_access" in (client.base_scopes or [])


def test_offline_access_kept_when_discovery_has_no_scopes_supported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        oidc_multi, "VerifiedEmailOpenID", _openid_stub_with_discovery(None)
    )
    client = oidc_multi._build_client(_provider(), dict(_OIDC_CONFIG))
    assert "offline_access" in (client.base_scopes or [])


def test_explicitly_configured_offline_access_is_never_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        oidc_multi,
        "VerifiedEmailOpenID",
        _openid_stub_with_discovery(["openid", "email"]),
    )
    config = {**_OIDC_CONFIG, "scopes": ["openid", "email", "offline_access"]}
    client = oidc_multi._build_client(_provider(), config)
    assert "offline_access" in (client.base_scopes or [])


@pytest.mark.asyncio
async def test_client_cache_hits_and_rebuilds_on_config_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    oidc_multi._CLIENT_CACHE.clear()
    builds = {"count": 0}

    def _fake_build(provider: SSOProvider, _config: dict[str, Any]) -> Any:
        builds["count"] += 1
        return SimpleNamespace(name=provider.name)

    monkeypatch.setattr(oidc_multi, "_build_client", _fake_build)
    provider = _provider()

    await oidc_multi._get_oauth_client(provider, dict(_OIDC_CONFIG))
    await oidc_multi._get_oauth_client(provider, dict(_OIDC_CONFIG))
    assert builds["count"] == 1  # same key is a cache hit

    # A rotated secret changes the config hash, so the key changes and rebuilds.
    await oidc_multi._get_oauth_client(
        provider, {**_OIDC_CONFIG, "client_secret": "rotated"}
    )
    assert builds["count"] == 2
    oidc_multi._CLIENT_CACHE.clear()


def test_decode_state_accepts_valid() -> None:
    csrf = generate_csrf_token()
    state = generate_state_token(
        {"next_url": "/", "provider_name": "okta", CSRF_TOKEN_KEY: csrf}, _TEST_SECRET
    )
    request = cast(
        Any,
        SimpleNamespace(
            cookies={CSRF_TOKEN_COOKIE_NAME: csrf}, state=SimpleNamespace()
        ),
    )
    data = decode_and_validate_oauth_state(
        request=request,
        state_value=state,
        state_secret=_TEST_SECRET,
        expected_provider_name="okta",
    )
    assert data[CSRF_TOKEN_KEY] == csrf


def test_decode_state_rejects_mismatched_csrf() -> None:
    csrf = generate_csrf_token()
    state = generate_state_token(
        {"next_url": "/", "provider_name": "okta", CSRF_TOKEN_KEY: csrf}, _TEST_SECRET
    )
    request = cast(Any, SimpleNamespace(cookies={CSRF_TOKEN_COOKIE_NAME: "different"}))
    with pytest.raises(OnyxError):
        decode_and_validate_oauth_state(
            request=request,
            state_value=state,
            state_secret=_TEST_SECRET,
            expected_provider_name="okta",
        )


def test_decode_state_rejects_wrong_provider() -> None:
    # A state minted for one provider must not validate on another's callback.
    csrf = generate_csrf_token()
    state = generate_state_token(
        {"next_url": "/", "provider_name": "okta", CSRF_TOKEN_KEY: csrf}, _TEST_SECRET
    )
    request = cast(
        Any,
        SimpleNamespace(
            cookies={CSRF_TOKEN_COOKIE_NAME: csrf}, state=SimpleNamespace()
        ),
    )
    with pytest.raises(OnyxError):
        decode_and_validate_oauth_state(
            request=request,
            state_value=state,
            state_secret=_TEST_SECRET,
            expected_provider_name="google",
        )


def test_decode_state_rejects_bad_jwt() -> None:
    request = cast(Any, SimpleNamespace(cookies={CSRF_TOKEN_COOKIE_NAME: "x"}))
    with pytest.raises(OnyxError):
        decode_and_validate_oauth_state(
            request=request,
            state_value="not-a-jwt",
            state_secret=_TEST_SECRET,
            expected_provider_name="okta",
        )


# ---------------------------------------------------------------------------
# Legacy callback routing: migrated rows keep the redirect URI their IdP
# client already allowlists, so upgrading never requires an IdP console edit.
# ---------------------------------------------------------------------------


def test_callback_uri_parametric_by_default() -> None:
    provider = _provider()
    assert oidc_multi._callback_uri(provider, dict(_OIDC_CONFIG)).endswith(
        "/api/auth/oidc/okta/callback"
    )


def test_new_callback_uri_matches_the_saved_provider() -> None:
    from onyx.db.sso_provider import new_sso_login_callback_uri, sso_login_callback_uri

    for provider_type in SSOProviderType:
        provider = _provider(name="okta", provider_type=provider_type)
        assert new_sso_login_callback_uri(
            provider_type, "okta", "https://onyx.example"
        ) == sso_login_callback_uri(provider, {}, "https://onyx.example")


def test_callback_uri_legacy_oidc() -> None:
    provider = _provider()
    config: dict[str, object] = {**_OIDC_CONFIG, "legacy_callback": True}
    uri = oidc_multi._callback_uri(provider, config)
    assert uri.endswith("/auth/oidc/callback")
    assert "/api/" not in uri


def test_callback_uri_legacy_google() -> None:
    provider = _provider(name="google", provider_type=SSOProviderType.GOOGLE_OAUTH)
    config: dict[str, object] = {**_GOOGLE_CONFIG, "legacy_callback": True}
    uri = oidc_multi._callback_uri(provider, config)
    assert uri.endswith("/auth/oauth/callback")
    assert "/api/" not in uri


def test_validate_config_accepts_legacy_callback_for_oauth_types() -> None:
    from onyx.db.sso_provider import validate_sso_config

    oidc = validate_sso_config(
        SSOProviderType.OIDC, {**_OIDC_CONFIG, "legacy_callback": True}
    )
    assert oidc["legacy_callback"] is True
    google = validate_sso_config(
        SSOProviderType.GOOGLE_OAUTH, {**_GOOGLE_CONFIG, "legacy_callback": True}
    )
    assert google["legacy_callback"] is True
    assert (
        validate_sso_config(SSOProviderType.OIDC, dict(_OIDC_CONFIG))["legacy_callback"]
        is False
    )


def test_validate_config_require_verified_email_is_oidc_only() -> None:
    from onyx.db.sso_provider import validate_sso_config

    oidc = validate_sso_config(
        SSOProviderType.OIDC, {**_OIDC_CONFIG, "require_verified_email": True}
    )
    assert oidc["require_verified_email"] is True
    assert (
        validate_sso_config(SSOProviderType.OIDC, dict(_OIDC_CONFIG))[
            "require_verified_email"
        ]
        is False
    )
    # The flag only parameterizes the OIDC client, and the Google config
    # model forbids unknown keys.
    with pytest.raises(ValueError):
        validate_sso_config(
            SSOProviderType.GOOGLE_OAUTH,
            {**_GOOGLE_CONFIG, "require_verified_email": True},
        )


def test_build_client_passes_require_verified_email(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _fake_openid(
        _client_id: str,
        _client_secret: str,
        _config_url: str,
        *,
        require_verified_email: bool = False,
        **_kwargs: Any,
    ) -> Any:
        return SimpleNamespace(require_verified_email=require_verified_email)

    monkeypatch.setattr(oidc_multi, "VerifiedEmailOpenID", _fake_openid)
    client = cast(
        Any,
        oidc_multi._build_client(
            _provider(name="entra"),
            {**_OIDC_CONFIG, "require_verified_email": True},
        ),
    )
    assert client.require_verified_email is True


def test_validate_config_rejects_legacy_callback_for_saml() -> None:
    from onyx.db.sso_provider import validate_sso_config

    with pytest.raises(ValueError):
        validate_sso_config(
            SSOProviderType.SAML,
            {
                "idp_entity_id": "e",
                "idp_sso_url": "https://idp/sso",
                "idp_x509_cert": "cert",
                "sp_entity_id": "sp",
                "legacy_callback": True,
            },
        )


def test_login_callback_uri_saml_is_fixed_acs() -> None:
    from onyx.db.sso_provider import sso_login_callback_uri

    provider = _provider(name="corp-saml", provider_type=SSOProviderType.SAML)
    uri = sso_login_callback_uri(provider, {}, "https://onyx.example.com")
    assert uri == "https://onyx.example.com/auth/saml/callback"


def test_fixed_callback_rejects_missing_state() -> None:
    import asyncio

    request = cast(Any, SimpleNamespace(cookies={}))
    with pytest.raises(OnyxError):
        asyncio.run(
            oidc_multi.oidc_login_callback(
                request=request,
                code="code",
                state=None,
                error=None,
                strategy=cast(Any, None),
                user_manager=cast(Any, None),
            )
        )


def test_fixed_callback_rejects_state_without_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    monkeypatch.setattr(oidc_multi, "USER_AUTH_SECRET", _TEST_SECRET)
    csrf = generate_csrf_token()
    state = generate_state_token({"next_url": "/", CSRF_TOKEN_KEY: csrf}, _TEST_SECRET)
    request = cast(
        Any,
        SimpleNamespace(
            cookies={CSRF_TOKEN_COOKIE_NAME: csrf}, state=SimpleNamespace()
        ),
    )
    with pytest.raises(OnyxError):
        asyncio.run(
            oidc_multi.oidc_login_callback(
                request=request,
                code="code",
                state=state,
                error=None,
                strategy=cast(Any, None),
                user_manager=cast(Any, None),
            )
        )


def test_validate_config_pkce_and_scopes_on_oauth_types() -> None:
    from onyx.db.sso_provider import validate_sso_config

    oidc = validate_sso_config(
        SSOProviderType.OIDC,
        {**_OIDC_CONFIG, "pkce_enabled": True, "scopes": ["openid", "email"]},
    )
    assert oidc["pkce_enabled"] is True
    assert oidc["scopes"] == ["openid", "email"]
    google = validate_sso_config(
        SSOProviderType.GOOGLE_OAUTH,
        {**_GOOGLE_CONFIG, "pkce_enabled": True, "scopes": ["openid"]},
    )
    assert google["pkce_enabled"] is True
    # SAML has no OAuth flow, so the fields are invalid there.
    with pytest.raises(ValueError):
        validate_sso_config(
            SSOProviderType.SAML,
            {
                "idp_entity_id": "e",
                "idp_sso_url": "https://idp/sso",
                "idp_x509_cert": "cert",
                "sp_entity_id": "sp",
                "pkce_enabled": True,
            },
        )


def test_pkce_row_true_sufficient_env_can_force_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(oidc_multi, "OIDC_PKCE_ENABLED", False)
    assert oidc_multi._pkce_enabled({"pkce_enabled": True}) is True
    assert oidc_multi._pkce_enabled({"pkce_enabled": False}) is False
    assert oidc_multi._pkce_enabled({}) is False
    monkeypatch.setattr(oidc_multi, "OIDC_PKCE_ENABLED", True)
    assert oidc_multi._pkce_enabled({"pkce_enabled": False}) is True


def test_build_client_scopes_row_over_env(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def _fake_openid(
        _client_id: str,
        _client_secret: str,
        _config_url: str,
        *,
        base_scopes: list[str],
        **_kwargs: Any,
    ) -> Any:
        captured["scopes"] = base_scopes
        return SimpleNamespace(base_scopes=base_scopes)

    monkeypatch.setattr(oidc_multi, "VerifiedEmailOpenID", _fake_openid)
    monkeypatch.setattr(oidc_multi, "OIDC_SCOPE_OVERRIDE", ["env-scope"])

    oidc_multi._build_client(
        _provider(), {**_OIDC_CONFIG, "scopes": ["openid", "profile"]}
    )
    assert captured["scopes"] == ["openid", "profile", "offline_access"]

    # Empty row scopes fall back to the env override.
    oidc_multi._build_client(_provider(), {**_OIDC_CONFIG, "scopes": []})
    assert captured["scopes"] == ["env-scope", "offline_access"]


def test_build_client_google_scopes_row_over_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(oidc_multi, "GOOGLE_OAUTH_SCOPE_OVERRIDE", ["env-scope"])
    provider = _provider(name="google", provider_type=SSOProviderType.GOOGLE_OAUTH)

    client = oidc_multi._build_client(
        provider, {**_GOOGLE_CONFIG, "scopes": ["openid", "email"]}
    )
    assert client.base_scopes == ["openid", "email"]

    client = oidc_multi._build_client(provider, {**_GOOGLE_CONFIG, "scopes": []})
    assert client.base_scopes == ["env-scope"]


def test_state_pins_pkce_mode() -> None:
    # The callback must honor the mode the authorize leg minted, not the
    # row's current setting, so mid-flow provider edits cannot break logins.
    csrf = generate_csrf_token()
    state = generate_state_token(
        {
            "next_url": "/",
            "provider_name": "okta",
            "pkce": True,
            CSRF_TOKEN_KEY: csrf,
        },
        _TEST_SECRET,
    )
    request = cast(
        Any,
        SimpleNamespace(
            cookies={CSRF_TOKEN_COOKIE_NAME: csrf}, state=SimpleNamespace()
        ),
    )
    data = decode_and_validate_oauth_state(
        request=request,
        state_value=state,
        state_secret=_TEST_SECRET,
        expected_provider_name="okta",
    )
    assert data["pkce"] is True


class _StubLoginClient:
    name = "oidc-provider"

    async def get_id_email(self, _access_token: str) -> tuple[str, str]:
        return ("subject-1", "admin@example.com")


@pytest.mark.asyncio
async def test_provider_login_runs_the_default_password_lockdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = SimpleNamespace(is_active=True)
    user_manager = SimpleNamespace(
        oauth_callback=AsyncMock(return_value=user), on_after_login=AsyncMock()
    )
    backend = SimpleNamespace(login=AsyncMock(return_value=Response()))
    lockdown = AsyncMock()
    monkeypatch.setattr(users, "apply_default_password_lockdown_on_sso_login", lockdown)
    monkeypatch.setattr(users, "capture_oauth_login_claims", AsyncMock())
    monkeypatch.setattr(
        users, "fetch_ee_implementation_or_noop", lambda *_a: lambda *_b: "tenant_1"
    )

    await users.complete_login_flow(
        oauth_client=cast(Any, _StubLoginClient()),
        token=cast(Any, {"access_token": "token"}),
        state_data={},
        request=cast(Any, SimpleNamespace(state=SimpleNamespace())),
        user_manager=cast(Any, user_manager),
        backend=cast(Any, backend),
        strategy=cast(Any, object()),
        associate_by_email=True,
        is_verified_by_default=True,
        sso_provider_id=1,
    )

    lockdown.assert_awaited_once_with(user)


class _StubCallbackClient:
    name = "okta"

    def __init__(self, identity: tuple[str, str | None] | Exception) -> None:
        self._identity = identity
        self.get_access_token = AsyncMock(return_value={"access_token": "token"})

    async def get_id_email(self, _access_token: str) -> tuple[str, str | None]:
        if isinstance(self._identity, Exception):
            raise self._identity
        return self._identity


async def _run_callback(
    monkeypatch: pytest.MonkeyPatch,
    *,
    sign_in_test: bool,
    identity: tuple[str, str | None] | Exception,
) -> tuple[Response, AsyncMock]:
    """Run the provider callback with a signed state. Returns the response and
    the mock that stands in for the login completion."""
    monkeypatch.setattr(oidc_multi, "USER_AUTH_SECRET", _TEST_SECRET)
    monkeypatch.setattr(oidc_multi, "MULTI_TENANT", False)
    flow = oidc_multi._CallbackFlow.model_construct(
        client=cast(Any, _StubCallbackClient(identity)),
        config={},
        redirect_uri="https://onyx.example.com/auth/oidc/okta/callback",
        allowed_email_domains=[],
        provider_id=1,
        enforce_verified_domain=True,
    )
    monkeypatch.setattr(oidc_multi, "_load_callback_flow", AsyncMock(return_value=flow))
    login = AsyncMock(return_value=Response())
    monkeypatch.setattr(oidc_multi, "complete_login_flow", login)

    csrf = generate_csrf_token()
    state_data: dict[str, Any] = {
        "provider_name": "okta",
        "pkce": False,
        CSRF_TOKEN_KEY: csrf,
    }
    if sign_in_test:
        state_data[oidc_multi._STATE_SIGN_IN_TEST_KEY] = True
    request = cast(
        Any,
        SimpleNamespace(
            cookies={CSRF_TOKEN_COOKIE_NAME: csrf},
            headers={},
            query_params={},
            state=SimpleNamespace(),
        ),
    )
    response = await oidc_multi.oidc_login_callback_for_provider(
        provider_name="okta",
        request=request,
        code="code",
        state=generate_state_token(state_data, _TEST_SECRET),
        error=None,
        strategy=cast(Any, object()),
        user_manager=cast(Any, object()),
    )
    return response, login


@pytest.mark.asyncio
async def test_sign_in_test_reports_the_email_and_never_logs_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response, login = await _run_callback(
        monkeypatch, sign_in_test=True, identity=("subject-1", "admin@example.com")
    )

    login.assert_not_awaited()
    assert response.status_code == 302
    location = response.headers["location"]
    assert oidc_multi.SIGN_IN_TEST_RESULT_PATH in location
    assert "email=admin%40example.com" in location
    assert "failure=" not in location


@pytest.mark.asyncio
async def test_sign_in_test_reports_a_missing_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response, login = await _run_callback(
        monkeypatch, sign_in_test=True, identity=GetIdEmailError()
    )

    login.assert_not_awaited()
    assert "failure=identity" in response.headers["location"]


@pytest.mark.asyncio
async def test_callback_without_the_test_mark_logs_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, login = await _run_callback(
        monkeypatch, sign_in_test=False, identity=("subject-1", "admin@example.com")
    )

    login.assert_awaited_once()


# Which sign-in a session or a fetch belongs to. Threads and tasks inherit it.
_SIGN_IN: ContextVar[int] = ContextVar("sign_in", default=0)


class _SignInRush:
    """Fakes for the database and the identity provider that record whether the
    sign-in that fetches holds a session, and whether one opens on the event loop."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.holders: set[int] = set()
        self.sessions_on_event_loop = 0
        self.fetches_with_a_session: list[bool] = []
        self.fetch_error: Exception | None = None
        oidc_multi._CLIENT_CACHE.clear()
        monkeypatch.setattr(oidc_multi, "get_session_with_current_tenant", self.session)
        monkeypatch.setattr(
            oidc_multi, "fetch_sso_provider_by_name", lambda **_kwargs: _provider(id=1)
        )
        monkeypatch.setattr(oidc_multi, "_build_client", self.build_client)
        monkeypatch.setattr(oidc_multi, "USER_AUTH_SECRET", _TEST_SECRET)

    @contextmanager
    def session(self) -> Iterator[Session]:
        if threading.current_thread() is threading.main_thread():
            self.sessions_on_event_loop += 1
        self.holders.add(_SIGN_IN.get())
        try:
            yield _DB
        finally:
            self.holders.discard(_SIGN_IN.get())

    def build_client(self, provider: SSOProvider, _config: dict[str, Any]) -> Any:
        time.sleep(0.05)  # test-flakes: allow the provider answers slowly
        self.fetches_with_a_session.append(_SIGN_IN.get() in self.holders)
        if self.fetch_error is not None:
            raise self.fetch_error
        return GoogleOAuth2("cid", "secret", name=provider.name)


async def _authorize(client: httpx.AsyncClient, number: int) -> int:
    _SIGN_IN.set(number)
    return (await client.get("/auth/oidc/okta/authorize")).status_code


@pytest.mark.asyncio
async def test_sign_in_rush_holds_no_session_during_one_shared_fetch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rush = _SignInRush(monkeypatch)
    app = FastAPI()
    app.include_router(oidc_multi.router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://onyx"
    ) as client:
        statuses = await asyncio.gather(*[_authorize(client, n) for n in range(20)])

    assert statuses == [200] * 20
    assert rush.fetches_with_a_session == [False]
    assert rush.sessions_on_event_loop == 0
    oidc_multi._CLIENT_CACHE.clear()


@pytest.mark.asyncio
async def test_callback_flow_holds_no_session_during_the_fetch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rush = _SignInRush(monkeypatch)
    flow = await oidc_multi._load_callback_flow("okta")
    assert (flow.provider_id, flow.allowed_email_domains) == (1, ["companya.com"])
    assert flow.enforce_verified_domain is True
    assert rush.fetches_with_a_session == [False]
    assert rush.sessions_on_event_loop == 0
    oidc_multi._CLIENT_CACHE.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fetch_error", "raised"),
    [
        (UnsafeSSOUrl("blocked"), OnyxError),
        (OpenIDConfigurationError("no answer"), OpenIDConfigurationError),
        (OpenIDConfigurationIssuerMismatch("other"), OpenIDConfigurationIssuerMismatch),
    ],
)
async def test_failed_fetch_reaches_each_waiter_and_is_not_kept(
    monkeypatch: pytest.MonkeyPatch, fetch_error: Exception, raised: type[Exception]
) -> None:
    rush = _SignInRush(monkeypatch)
    rush.fetch_error = fetch_error
    results = await asyncio.gather(
        *[
            oidc_multi._get_oauth_client(_provider(), dict(_OIDC_CONFIG))
            for _ in range(3)
        ],
        return_exceptions=True,
    )
    assert [type(result) for result in results] == [raised] * 3
    # One shared exception would collect the traceback of each waiter.
    assert len({id(result) for result in results}) == 3
    assert len(rush.fetches_with_a_session) == 1

    rush.fetch_error = None
    await oidc_multi._get_oauth_client(_provider(), dict(_OIDC_CONFIG))
    assert len(rush.fetches_with_a_session) == 2
    oidc_multi._CLIENT_CACHE.clear()


@pytest.mark.asyncio
async def test_cancelled_sign_in_does_not_cancel_the_shared_fetch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rush = _SignInRush(monkeypatch)
    first = asyncio.create_task(
        oidc_multi._get_oauth_client(_provider(), dict(_OIDC_CONFIG))
    )
    await asyncio.sleep(0)  # test-flakes: allow one turn of the event loop, no wait
    second = asyncio.create_task(
        oidc_multi._get_oauth_client(_provider(), dict(_OIDC_CONFIG))
    )
    await asyncio.sleep(0)  # test-flakes: allow one turn of the event loop, no wait
    first.cancel()
    assert (await second).name == "okta"
    assert first.cancelled()
    assert rush.fetches_with_a_session == [False]
    oidc_multi._CLIENT_CACHE.clear()


@pytest.mark.asyncio
async def test_stuck_fetch_fails_its_sign_ins_and_holds_few_threads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _SignInRush(monkeypatch)
    release = threading.Event()
    fetches: list[bool] = []
    stuck = True
    # The fetch thread must start within the limit, also on a busy machine.
    limit = 0.5

    def build_client(provider: SSOProvider, _config: dict[str, Any]) -> Any:
        fetches.append(stuck)
        if stuck:
            assert release.wait(10)
        return GoogleOAuth2("cid", "secret", name=provider.name)

    async def sign_ins(count: int) -> list[Any]:
        return await asyncio.gather(
            *[
                oidc_multi._get_oauth_client(_provider(), dict(_OIDC_CONFIG))
                for _ in range(count)
            ],
            return_exceptions=True,
        )

    monkeypatch.setattr(oidc_multi, "_build_client", build_client)
    monkeypatch.setattr(oidc_multi, "_CLIENT_FETCH_LIMIT_SECONDS", limit)
    try:
        failed = await sign_ins(3)
        assert [type(result) for result in failed] == [OpenIDConfigurationError] * 3
        assert fetches == [True]

        # The provider recovers while the first fetch is still stuck.
        stuck = False
        monkeypatch.setattr(oidc_multi, "_CLIENT_FETCH_LIMIT_SECONDS", 5)
        assert [client.name for client in await sign_ins(1)] == ["okta"]
        assert fetches == [True, False]

        oidc_multi._CLIENT_CACHE.clear()
        stuck = True
        monkeypatch.setattr(oidc_multi, "_CLIENT_FETCH_LIMIT_SECONDS", limit)
        for _ in range(5):
            assert isinstance((await sign_ins(1))[0], OpenIDConfigurationError)
        assert fetches.count(True) == oidc_multi._MAX_FETCH_THREADS_PER_PROVIDER
    finally:
        release.set()
    for _ in range(500):
        if not oidc_multi._FETCH_THREADS:
            break
        await asyncio.sleep(0.01)  # test-flakes: allow the threads end
    # A fetch that ends late still serves the next sign-in.
    started = len(fetches)
    assert [client.name for client in await sign_ins(1)] == ["okta"]
    assert len(fetches) == started
    oidc_multi._CLIENT_CACHE.clear()
