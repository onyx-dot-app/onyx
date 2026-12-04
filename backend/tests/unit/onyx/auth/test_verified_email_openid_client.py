"""The hardened OpenID client must reject any present email_verified value
other than true, tolerate an absent claim unless the provider opts into
require_verified_email, and refuse discovery documents whose issuer does
not own the configured endpoint."""

from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest
from httpx_oauth.exceptions import GetIdEmailError
from httpx_oauth.oauth2 import GetAccessTokenError

from onyx.auth.oidc_client import (
    OpenIDConfigurationIssuerMismatch,
    VerifiedEmailOpenID,
    log_token_exchange_failure,
    validate_issuer_owns_config_url,
)

_ISSUER = "https://idp.companyb.com"
_CONFIG_URL = f"{_ISSUER}/.well-known/openid-configuration"


def _discovery(issuer: str = _ISSUER) -> dict[str, Any]:
    return {
        "issuer": issuer,
        "authorization_endpoint": f"{_ISSUER}/auth",
        "token_endpoint": f"{_ISSUER}/token",
        "userinfo_endpoint": f"{_ISSUER}/userinfo",
        "grant_types_supported": ["authorization_code"],
        "token_endpoint_auth_methods_supported": ["client_secret_basic"],
    }


def _build_client(
    discovery: dict[str, Any],
    config_url: str = _CONFIG_URL,
    require_verified_email: bool = False,
) -> VerifiedEmailOpenID:
    discovery_response = MagicMock()
    discovery_response.json.return_value = discovery
    http_client = MagicMock()
    http_client.__enter__ = MagicMock(return_value=http_client)
    http_client.__exit__ = MagicMock(return_value=None)
    http_client.get.return_value = discovery_response
    with patch("httpx_oauth.clients.openid.httpx.Client", return_value=http_client):
        return VerifiedEmailOpenID(
            "cid",
            "csecret",
            config_url,
            require_verified_email=require_verified_email,
        )


class _FakeResponse:
    def __init__(
        self, payload: Any, status_code: int = 200, json_raises: bool = False
    ) -> None:
        self._payload = payload
        self.status_code = status_code
        self._json_raises = json_raises

    def json(self) -> Any:
        if self._json_raises:
            raise ValueError("not valid JSON")
        return self._payload


class _FakeAsyncClient:
    def __init__(self, response: _FakeResponse) -> None:
        self._response = response

    async def get(self, *_args: Any, **_kwargs: Any) -> _FakeResponse:
        return self._response

    async def __aenter__(self) -> "_FakeAsyncClient":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None


def _with_userinfo(
    client: VerifiedEmailOpenID,
    payload: Any,
    status_code: int = 200,
    json_raises: bool = False,
) -> None:
    fake = _FakeAsyncClient(_FakeResponse(payload, status_code, json_raises))
    client.get_httpx_client = MagicMock(return_value=fake)


@pytest.mark.asyncio
async def test_verified_email_is_returned() -> None:
    client = _build_client(_discovery())
    _with_userinfo(
        client, {"sub": "s1", "email": "bob@companyb.com", "email_verified": True}
    )
    assert await client.get_id_email("tok") == ("s1", "bob@companyb.com")


@pytest.mark.asyncio
async def test_explicitly_unverified_email_rejected() -> None:
    client = _build_client(_discovery())
    _with_userinfo(
        client, {"sub": "s1", "email": "bob@companyb.com", "email_verified": False}
    )
    with pytest.raises(GetIdEmailError):
        await client.get_id_email("tok")


@pytest.mark.asyncio
async def test_absent_verified_claim_accepted_by_default() -> None:
    client = _build_client(_discovery())
    _with_userinfo(client, {"sub": "s1", "email": "bob@companyb.com"})
    assert await client.get_id_email("tok") == ("s1", "bob@companyb.com")


@pytest.mark.asyncio
async def test_absent_verified_claim_rejected_when_required() -> None:
    client = _build_client(_discovery(), require_verified_email=True)
    _with_userinfo(client, {"sub": "s1", "email": "bob@companyb.com"})
    with pytest.raises(GetIdEmailError):
        await client.get_id_email("tok")


@pytest.mark.asyncio
@pytest.mark.parametrize("required", [False, True])
@pytest.mark.parametrize("claim", [False, "true", "false", 1, None])
async def test_present_non_true_claim_rejected_in_both_modes(
    required: bool, claim: Any
) -> None:
    # Only a genuinely absent claim is tolerable. A present malformed value
    # (explicit null included) rejects regardless of the strict flag.
    client = _build_client(_discovery(), require_verified_email=required)
    _with_userinfo(
        client, {"sub": "s1", "email": "bob@companyb.com", "email_verified": claim}
    )
    with pytest.raises(GetIdEmailError):
        await client.get_id_email("tok")


@pytest.mark.asyncio
async def test_missing_email_passes_through() -> None:
    client = _build_client(_discovery())
    _with_userinfo(client, {"sub": "machine-1"})
    assert await client.get_id_email("tok") == ("machine-1", None)


@pytest.mark.asyncio
async def test_userinfo_error_status_raises() -> None:
    client = _build_client(_discovery())
    _with_userinfo(client, {}, status_code=401)
    with pytest.raises(GetIdEmailError):
        await client.get_id_email("tok")


@pytest.mark.asyncio
async def test_non_string_email_rejected() -> None:
    client = _build_client(_discovery())
    _with_userinfo(client, {"sub": "s1", "email": ["a@b.com"], "email_verified": True})
    with pytest.raises(GetIdEmailError):
        await client.get_id_email("tok")


@pytest.mark.asyncio
async def test_invalid_json_rejected() -> None:
    client = _build_client(_discovery())
    _with_userinfo(client, None, json_raises=True)
    with pytest.raises(GetIdEmailError):
        await client.get_id_email("tok")


@pytest.mark.asyncio
async def test_non_object_body_rejected() -> None:
    client = _build_client(_discovery())
    _with_userinfo(client, ["not", "an", "object"])
    with pytest.raises(GetIdEmailError):
        await client.get_id_email("tok")


@pytest.mark.asyncio
async def test_missing_sub_rejected() -> None:
    client = _build_client(_discovery())
    _with_userinfo(client, {"email": "bob@companyb.com", "email_verified": True})
    with pytest.raises(GetIdEmailError):
        await client.get_id_email("tok")


def test_issuer_mismatch_rejected_at_construction() -> None:
    with pytest.raises(OpenIDConfigurationIssuerMismatch):
        _build_client(_discovery(issuer="https://evil.example.com"))


def test_lookalike_host_prefix_rejected() -> None:
    # discovery reports issuer https://idp.companyb.com, but the configured
    # endpoint is on the look-alike host idp.companyb.com.attacker.com
    lookalike = "https://idp.companyb.com.attacker.com/.well-known/openid-configuration"
    with pytest.raises(OpenIDConfigurationIssuerMismatch):
        _build_client(_discovery(), config_url=lookalike)


def test_missing_issuer_rejected() -> None:
    discovery = _discovery()
    del discovery["issuer"]
    with pytest.raises(OpenIDConfigurationIssuerMismatch):
        _build_client(discovery)


def test_expected_issuer_exposed() -> None:
    client = _build_client(_discovery())
    assert client.expected_issuer == _ISSUER


def test_validate_issuer_allows_trailing_slash_difference() -> None:
    validate_issuer_owns_config_url(f"{_ISSUER}/", _CONFIG_URL)


def test_path_based_issuer_dot_segments_rejected() -> None:
    with pytest.raises(OpenIDConfigurationIssuerMismatch):
        validate_issuer_owns_config_url(
            "https://idp.example.com/oidc",
            "https://idp.example.com/oidc/../../evil/.well-known/openid-configuration",
        )


def test_path_based_issuer_legit_config_accepted() -> None:
    validate_issuer_owns_config_url(
        "https://idp.example.com/oidc",
        "https://idp.example.com/oidc/.well-known/openid-configuration",
    )


def _encode_times(segment: str, times: int) -> str:
    encoded = "".join(f"%{ord(ch):02x}" for ch in segment)
    for _ in range(times - 1):
        encoded = encoded.replace("%", "%25")
    return encoded


def test_encoding_beyond_decode_bound_fails_closed() -> None:
    # 12 levels of encoding exceeds _fully_decoded's bound, so it must NOT
    # silently validate a still-encoded traversal.
    deep = _encode_times("..", 12)
    with pytest.raises(OpenIDConfigurationIssuerMismatch):
        validate_issuer_owns_config_url(
            "https://idp.example.com/oidc",
            f"https://idp.example.com/oidc/{deep}/evil/.well-known/openid-configuration",
        )


@pytest.mark.parametrize(
    "encoded",
    [
        "%2e%2e",  # single-encoded ..
        "%252e%252e",  # double-encoded
        "%25252e%25252e",  # triple-encoded
    ],
)
def test_encoded_dot_segments_rejected(encoded: str) -> None:
    with pytest.raises(OpenIDConfigurationIssuerMismatch):
        validate_issuer_owns_config_url(
            "https://idp.example.com/oidc",
            f"https://idp.example.com/oidc/{encoded}/evil/.well-known/openid-configuration",
        )


def _exchange_log_detail(error: GetAccessTokenError) -> str:
    with patch("onyx.auth.oidc_client.logger") as mock_logger:
        log_token_exchange_failure(error)
    ((_, detail), _kwargs) = mock_logger.warning.call_args
    return str(detail)


def test_exchange_failure_logs_error_body_on_one_line() -> None:
    error = GetAccessTokenError(
        "Client error '400 Bad Request' for url 'https://idp/token'\n"
        "For more information check: https://developer.mozilla.org",
        httpx.Response(400, text='{"error":"invalid_grant"}'),
    )
    detail = _exchange_log_detail(error)
    assert "invalid_grant" in detail
    assert "400 Bad Request" in detail
    assert "\n" not in detail


def test_exchange_failure_never_logs_non_error_body() -> None:
    # A malformed 2xx raises the same error type carrying the token payload.
    error = GetAccessTokenError(
        "Invalid JSON content",
        httpx.Response(200, text='{"access_token":"live-token"}'),
    )
    detail = _exchange_log_detail(error)
    assert "live-token" not in detail
    assert "Invalid JSON content" in detail


def test_exchange_failure_summarizes_non_oauth_error_body() -> None:
    # A proxy's HTML error page may reflect request material, so never log it raw.
    error = GetAccessTokenError(
        "Server error '502 Bad Gateway' for url 'https://idp/token'",
        httpx.Response(502, text="<html>secret-echo</html>"),
    )
    detail = _exchange_log_detail(error)
    assert "secret-echo" not in detail
    assert "unparseable body" in detail


def test_exchange_failure_without_response_logs_message_only() -> None:
    detail = _exchange_log_detail(GetAccessTokenError("connection failed"))
    assert detail == "connection failed"


_B2C_ISSUER = "https://tenant.b2clogin.com/11111111-2222-3333-4444-555555555555/v2.0/"
_B2C_CONFIG_URL = (
    "https://tenant.b2clogin.com/11111111-2222-3333-4444-555555555555"
    "/v2.0/.well-known/openid-configuration?p=B2C_1A_SIGNIN"
)


def _b2c_discovery() -> dict[str, Any]:
    base = "https://tenant.b2clogin.com/11111111-2222-3333-4444-555555555555"
    return {
        **_discovery(_B2C_ISSUER),
        "authorization_endpoint": f"{base}/oauth2/v2.0/authorize?p=b2c_1a_signin",
        "token_endpoint": f"{base}/oauth2/v2.0/token?p=b2c_1a_signin",
        "userinfo_endpoint": f"{base}/openid/v2.0/userinfo?p=b2c_1a_signin",
    }


@pytest.mark.asyncio
async def test_b2c_policy_query_authorize_url_keeps_one_query() -> None:
    client = _build_client(_b2c_discovery(), config_url=_B2C_CONFIG_URL)

    url = await client.get_authorization_url(
        "https://onyx.example.com/auth/oidc/callback", state="s"
    )

    parsed = httpx.URL(url)
    assert url.count("?") == 1
    assert parsed.params["p"] == "b2c_1a_signin"
    assert parsed.params["state"] == "s"
    assert (
        parsed.params["redirect_uri"] == "https://onyx.example.com/auth/oidc/callback"
    )


@pytest.mark.asyncio
async def test_plain_authorize_endpoint_unchanged() -> None:
    client = _build_client(_discovery())

    url = await client.get_authorization_url("https://cb", state="s")

    assert url.startswith(f"{_ISSUER}/auth?")
    assert httpx.URL(url).params["state"] == "s"


@pytest.mark.asyncio
async def test_a_refused_userinfo_endpoint_is_a_controlled_rejection() -> None:
    from onyx.utils.url import SSRFException

    class _RefusingClient(_FakeAsyncClient):
        async def get(self, *_args: Any, **_kwargs: Any) -> _FakeResponse:
            raise SSRFException("refused")

    client = _build_client(_discovery())
    client.get_httpx_client = MagicMock(return_value=_RefusingClient(_FakeResponse({})))
    with pytest.raises(GetIdEmailError):
        await client.get_id_email("tok")


@pytest.mark.asyncio
async def test_a_refused_token_endpoint_is_a_token_exchange_error() -> None:
    from onyx.utils.url import SSRFException

    client = _build_client(_discovery())
    with (
        patch(
            "httpx_oauth.oauth2.BaseOAuth2.get_access_token",
            side_effect=SSRFException("refused"),
        ),
        pytest.raises(GetAccessTokenError),
    ):
        await client.get_access_token("code", "https://onyx.example/callback")
