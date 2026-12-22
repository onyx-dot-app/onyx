import base64
import io
from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock, Mock
from uuid import UUID

import pytest
import requests
from mcp.shared.auth import OAuthMetadata
from pydantic import AnyHttpUrl
from urllib3.response import HTTPResponse

from onyx.auth import oauth_token_manager
from onyx.db.enums import (
    IntegrationKind,
    OAuthTokenEndpointAuthMethod,
    PluginInstallationPolicy,
)
from onyx.db.models import Integration, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations import oauth
from onyx.server.features.mcp.oauth import (
    TokenExchangeFailed,
    TokenExchangeRefused,
    TokenResponseUnreadable,
)

_MANAGER_DETAIL = (
    "Sign-in failed. Check the client ID and client secret in the sign-in settings."
)
_MEMBER_DETAIL = "Sign-in failed. Ask your admin to check the sign-in settings."
_UNREACHABLE_FIXER = (
    "Onyx could not reach the sign-in server of Docs. Check the token URL."
)
_UNREACHABLE_MEMBER = (
    "Onyx could not reach the sign-in server of Docs. "
    "Ask your admin to check the sign-in settings."
)
_UNREADABLE_FIXER = "The sign-in server of Docs sent an answer Onyx cannot read."
_UNREADABLE_MEMBER = (
    f"{_UNREADABLE_FIXER} Ask your admin to check the sign-in settings."
)
_OWNER_ID = UUID("00000000-0000-0000-0000-000000000001")


def _refused_manual_exchange(*_: Any, **__: Any) -> None:
    response = requests.Response()
    response.status_code = 401
    response._content = b'{"error": "invalid_client"}'
    response.headers["content-type"] = "application/json"
    raise requests.HTTPError(response=response)


def _unreachable_manual_exchange(*_: Any, **__: Any) -> None:
    raise requests.ConnectionError("token.internal:443 refused the connection")


def _invalid_manual_exchange(*_: Any, **__: Any) -> None:
    raise ValueError("The token response has no access_token")


def _not_json_manual_exchange(*_: Any, **__: Any) -> None:
    raise requests.exceptions.JSONDecodeError("Expecting value", "<html>", 0)


def _check_token_url(url: str, **_: Any) -> None:
    if "internal" in url:
        raise ValueError("Access to this host is not allowed.")


def _raises(error: Exception) -> Callable[..., None]:
    def run(*_: Any, **__: Any) -> None:
        raise error

    return run


def _callback(
    monkeypatch: pytest.MonkeyPatch,
    kind: IntegrationKind,
    manager: bool,
    *,
    mcp_exchange: Callable[..., None] | None = None,
    manual_exchange: Callable[..., object] = _refused_manual_exchange,
    error: str | None = None,
    owner: bool = False,
    token_url: str = "https://t.example",
    token_endpoint_auth_method: OAuthTokenEndpointAuthMethod | None = None,
    iss: str | None = None,
    issuer_metadata: OAuthMetadata | None = None,
) -> OnyxError:
    integration = Integration(
        id=7,
        kind=kind,
        name="Docs",
        owner_user_id=_OWNER_ID,
        installation_policy=PluginInstallationPolicy.NOT_AVAILABLE,
    )
    attempt = MagicMock()
    attempt.payload.integration_id = 7
    attempt.payload.for_organization = False
    attempt.payload.mcp = (
        None if issuer_metadata is None else MagicMock(oauth_metadata=issuer_metadata)
    )
    monkeypatch.setattr(
        oauth.INTEGRATION_OAUTH_ATTEMPTS, "consume", lambda **_: attempt
    )
    monkeypatch.setattr(oauth, "get_integration_by_id", lambda *_: integration)
    monkeypatch.setattr(oauth, "_check_may_connect", lambda *_: False)
    client = MagicMock(
        scopes=[],
        additional_params=None,
        token_endpoint_auth_method=token_endpoint_auth_method,
    )
    monkeypatch.setattr(oauth, "_check_settings_unchanged", lambda *_: client)
    monkeypatch.setattr(oauth, "manages_integration", lambda *_: manager)
    monkeypatch.setattr(oauth, "owns_private_integration", lambda *_: owner)
    monkeypatch.setattr(
        oauth,
        "_complete_mcp",
        mcp_exchange or _raises(TokenExchangeRefused(401, "invalid_client")),
    )
    monkeypatch.setattr(oauth, "_client_id_and_secret", lambda *_: ("id", "secret"))
    monkeypatch.setattr(
        oauth, "_manual_urls", lambda *_: ("https://a.example", token_url)
    )
    monkeypatch.setattr(oauth, "validate_oauth_endpoint_url", _check_token_url)
    monkeypatch.setattr(oauth, "integration_oauth_redirect_uri", lambda _: "r")
    monkeypatch.setattr(oauth, "exchange_oauth_code_for_token", manual_exchange)

    with pytest.raises(OnyxError) as raised:
        oauth.complete_integration_oauth(
            None if error else "code",
            "state",
            User(id=_OWNER_ID if owner else None, email="a@example.com"),
            MagicMock(),
            iss=iss,
            error=error,
            error_description="Scope mail.read is not valid for client 1234"
            if error
            else None,
        )
    return raised.value


@pytest.mark.parametrize("kind", [IntegrationKind.MCP, IntegrationKind.API])
@pytest.mark.parametrize(
    "manager, detail", [(True, _MANAGER_DETAIL), (False, _MEMBER_DETAIL)]
)
def test_a_refused_token_exchange_shows_plain_words(
    monkeypatch: pytest.MonkeyPatch, kind: IntegrationKind, manager: bool, detail: str
) -> None:
    error = _callback(monkeypatch, kind, manager)

    assert error.error_code is OnyxErrorCode.BAD_GATEWAY
    assert error.detail == detail
    assert "invalid_client" not in error.detail


@pytest.mark.parametrize(
    "mcp_failure, fixer_detail, member_detail",
    [
        (
            TokenExchangeFailed("the token URL is not allowed"),
            _UNREACHABLE_FIXER,
            _UNREACHABLE_MEMBER,
        ),
        (
            TokenExchangeFailed("the token request failed (ConnectError)"),
            _UNREACHABLE_FIXER,
            _UNREACHABLE_MEMBER,
        ),
        (
            TokenResponseUnreadable("the token response is not valid"),
            _UNREADABLE_FIXER,
            _UNREADABLE_MEMBER,
        ),
    ],
    ids=["blocked", "unreachable", "invalid_response"],
)
@pytest.mark.parametrize("manager", [True, False])
def test_every_failed_mcp_token_exchange_shows_plain_words(
    monkeypatch: pytest.MonkeyPatch,
    mcp_failure: TokenExchangeFailed,
    fixer_detail: str,
    member_detail: str,
    manager: bool,
) -> None:
    error = _callback(
        monkeypatch, IntegrationKind.MCP, manager, mcp_exchange=_raises(mcp_failure)
    )

    assert error.detail == (fixer_detail if manager else member_detail)


@pytest.mark.parametrize(
    "manual_exchange, token_url, fixer_detail, member_detail",
    [
        (
            _unreachable_manual_exchange,
            "https://t.example",
            _UNREACHABLE_FIXER,
            _UNREACHABLE_MEMBER,
        ),
        (
            _refused_manual_exchange,
            "https://token.internal",
            _UNREACHABLE_FIXER,
            _UNREACHABLE_MEMBER,
        ),
        (
            _invalid_manual_exchange,
            "https://t.example",
            _UNREADABLE_FIXER,
            _UNREADABLE_MEMBER,
        ),
        (
            _not_json_manual_exchange,
            "https://t.example",
            _UNREADABLE_FIXER,
            _UNREADABLE_MEMBER,
        ),
    ],
    ids=["unreachable", "blocked", "invalid_response", "not_json"],
)
@pytest.mark.parametrize("manager", [True, False])
def test_every_failed_rest_token_exchange_shows_plain_words(
    monkeypatch: pytest.MonkeyPatch,
    manual_exchange: Callable[..., None],
    token_url: str,
    fixer_detail: str,
    member_detail: str,
    manager: bool,
) -> None:
    error = _callback(
        monkeypatch,
        IntegrationKind.API,
        manager,
        manual_exchange=manual_exchange,
        token_url=token_url,
    )

    assert error.detail == (fixer_detail if manager else member_detail)
    assert "token.internal" not in error.detail


def test_the_rest_code_exchange_sends_the_stored_client_authentication(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refused = requests.Response()
    refused.status_code = 401
    refused.raw = HTTPResponse(
        body=io.BytesIO(b'{"error": "invalid_client"}'),
        status=401,
        preload_content=False,
    )
    post = Mock(return_value=refused)
    monkeypatch.setattr(oauth_token_manager, "validate_oauth_endpoint_url", Mock())
    monkeypatch.setattr(oauth_token_manager.requests.Session, "post", post)

    _callback(
        monkeypatch,
        IntegrationKind.API,
        True,
        manual_exchange=oauth_token_manager.exchange_oauth_code_for_token,
        token_endpoint_auth_method=OAuthTokenEndpointAuthMethod.CLIENT_SECRET_BASIC,
    )

    assert post.call_args.kwargs["headers"]["Authorization"] == (
        "Basic " + base64.b64encode(b"id:secret").decode()
    )
    assert "client_secret" not in post.call_args.kwargs["data"]


@pytest.mark.parametrize("kind", [IntegrationKind.MCP, IntegrationKind.API])
def test_the_owner_of_a_private_integration_is_told_what_to_fix(
    monkeypatch: pytest.MonkeyPatch, kind: IntegrationKind
) -> None:
    error = _callback(monkeypatch, kind, False, owner=True)

    assert error.detail == _MANAGER_DETAIL


def test_the_owner_of_a_private_integration_is_told_to_check_the_scopes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error = _callback(
        monkeypatch, IntegrationKind.MCP, False, owner=True, error="invalid_scope"
    )

    assert error.detail.startswith("Docs denied the sign-in. Check the scopes.")


@pytest.mark.parametrize(
    "oauth_error, manager, detail",
    [
        (
            "invalid_scope",
            True,
            "Docs denied the sign-in. Check the scopes.",
        ),
        (
            "unauthorized_client",
            True,
            "Docs denied the sign-in. Check the sign-in settings.",
        ),
        (
            "invalid_scope",
            False,
            "Docs denied the sign-in. Ask your admin to check the sign-in settings.",
        ),
        (
            "access_denied",
            False,
            "The sign-in to Docs was cancelled or denied. Try again.",
        ),
    ],
)
def test_a_provider_error_shows_plain_words(
    monkeypatch: pytest.MonkeyPatch, oauth_error: str, manager: bool, detail: str
) -> None:
    error = _callback(monkeypatch, IntegrationKind.MCP, manager, error=oauth_error)

    assert error.error_code is OnyxErrorCode.INVALID_INPUT
    assert error.detail == (
        f"{detail} Error from Docs: Scope mail.read is not valid for client 1234"
    )
    assert error.extra == {"oauth_error": oauth_error}


_ISSUER_METADATA = OAuthMetadata(
    issuer=AnyHttpUrl("https://accounts.example.com"),
    authorization_endpoint=AnyHttpUrl("https://accounts.example.com/authorize"),
    token_endpoint=AnyHttpUrl("https://accounts.example.com/token"),
    authorization_response_iss_parameter_supported=True,
)


def test_a_denial_without_iss_shows_the_denial(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error = _callback(
        monkeypatch,
        IntegrationKind.MCP,
        False,
        error="access_denied",
        issuer_metadata=_ISSUER_METADATA,
    )

    assert error.detail.startswith(
        "The sign-in to Docs was cancelled or denied. Try again."
    )
    assert error.extra == {"oauth_error": "access_denied"}


def test_a_provider_error_from_a_different_server_is_not_shown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error = _callback(
        monkeypatch,
        IntegrationKind.MCP,
        False,
        error="access_denied",
        iss="https://evil.example.com",
        issuer_metadata=_ISSUER_METADATA,
    )

    assert error.extra == {"oauth_error": "issuer_mismatch"}
    assert "mail.read" not in error.detail
