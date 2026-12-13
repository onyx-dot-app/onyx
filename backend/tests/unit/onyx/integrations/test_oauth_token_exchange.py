from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock

import pytest
import requests

from onyx.db.enums import IntegrationKind
from onyx.db.models import Integration, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations import oauth
from onyx.server.features.mcp.oauth import TokenExchangeFailed, TokenExchangeRefused

_MANAGER_DETAIL = (
    "Sign-in failed. Check the client ID and client secret in the sign-in settings."
)
_MEMBER_DETAIL = "Sign-in failed. Ask your admin to check the sign-in settings."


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
    manual_exchange: Callable[..., None] = _refused_manual_exchange,
    error: str | None = None,
) -> OnyxError:
    integration = Integration(id=7, kind=kind, name="Docs")
    attempt = MagicMock()
    attempt.payload.integration_id = 7
    attempt.payload.for_organization = False
    attempt.payload.mcp = None
    monkeypatch.setattr(
        oauth.INTEGRATION_OAUTH_ATTEMPTS, "consume", lambda **_: attempt
    )
    monkeypatch.setattr(oauth, "get_integration_by_id", lambda *_: integration)
    monkeypatch.setattr(oauth, "_check_may_connect", lambda *_: False)
    client = MagicMock(scopes=[], additional_params=None)
    monkeypatch.setattr(oauth, "_check_settings_unchanged", lambda *_: client)
    monkeypatch.setattr(oauth, "manages_integration", lambda *_: manager)
    monkeypatch.setattr(
        oauth,
        "_complete_mcp",
        mcp_exchange or _raises(TokenExchangeRefused(401, "invalid_client")),
    )
    monkeypatch.setattr(oauth, "_client_id_and_secret", lambda *_: ("id", "secret"))
    monkeypatch.setattr(
        oauth, "_manual_urls", lambda *_: ("https://a.example", "https://t.example")
    )
    monkeypatch.setattr(oauth, "integration_oauth_redirect_uri", lambda _: "r")
    monkeypatch.setattr(oauth, "exchange_oauth_code_for_token", manual_exchange)

    with pytest.raises(OnyxError) as raised:
        oauth.complete_integration_oauth(
            None if error else "code",
            "state",
            User(email="a@example.com"),
            MagicMock(),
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
    "mcp_failure",
    [
        TokenExchangeFailed("the token URL is not allowed"),
        TokenExchangeFailed("the token request failed (ConnectError)"),
        TokenExchangeFailed("the token response is not valid"),
    ],
    ids=["blocked", "unreachable", "invalid_response"],
)
@pytest.mark.parametrize(
    "manager, detail", [(True, _MANAGER_DETAIL), (False, _MEMBER_DETAIL)]
)
def test_every_failed_mcp_token_exchange_shows_plain_words(
    monkeypatch: pytest.MonkeyPatch,
    mcp_failure: TokenExchangeFailed,
    manager: bool,
    detail: str,
) -> None:
    error = _callback(
        monkeypatch, IntegrationKind.MCP, manager, mcp_exchange=_raises(mcp_failure)
    )

    assert error.detail == detail


@pytest.mark.parametrize(
    "manual_exchange",
    [_unreachable_manual_exchange, _invalid_manual_exchange],
    ids=["unreachable", "invalid_response"],
)
@pytest.mark.parametrize(
    "manager, detail", [(True, _MANAGER_DETAIL), (False, _MEMBER_DETAIL)]
)
def test_every_failed_rest_token_exchange_shows_plain_words(
    monkeypatch: pytest.MonkeyPatch,
    manual_exchange: Callable[..., None],
    manager: bool,
    detail: str,
) -> None:
    error = _callback(
        monkeypatch, IntegrationKind.API, manager, manual_exchange=manual_exchange
    )

    assert error.detail == detail
    assert "token.internal" not in error.detail


@pytest.mark.parametrize(
    "oauth_error, manager, detail",
    [
        (
            "invalid_scope",
            True,
            "Docs refused the sign-in request. Check the scopes.",
        ),
        (
            "unauthorized_client",
            True,
            "Docs refused the sign-in request. Check the sign-in settings.",
        ),
        ("invalid_scope", False, _MEMBER_DETAIL),
        ("access_denied", False, "Docs did not give Onyx access. Try again."),
    ],
)
def test_a_provider_error_shows_plain_words(
    monkeypatch: pytest.MonkeyPatch, oauth_error: str, manager: bool, detail: str
) -> None:
    error = _callback(monkeypatch, IntegrationKind.MCP, manager, error=oauth_error)

    assert error.error_code is OnyxErrorCode.INVALID_INPUT
    assert error.detail == detail
    assert error.extra == {"oauth_error": oauth_error}
    assert "mail.read" not in error.detail
