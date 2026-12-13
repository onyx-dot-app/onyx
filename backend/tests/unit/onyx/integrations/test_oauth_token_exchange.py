from typing import Any
from unittest.mock import MagicMock

import pytest
import requests

from onyx.db.enums import IntegrationKind
from onyx.db.models import Integration, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations import oauth
from onyx.server.features.mcp.oauth import TokenExchangeRefused


def _refused_manual_exchange(*_: Any, **__: Any) -> None:
    response = requests.Response()
    response.status_code = 401
    response._content = b'{"error": "invalid_client"}'
    response.headers["content-type"] = "application/json"
    raise requests.HTTPError(response=response)


@pytest.mark.parametrize("kind", [IntegrationKind.MCP, IntegrationKind.API])
@pytest.mark.parametrize(
    "manager, detail",
    [
        (
            True,
            "Sign-in failed. Check the client ID and client secret in the "
            "sign-in settings.",
        ),
        (False, "Sign-in failed. Ask your admin to check the sign-in settings."),
    ],
)
def test_a_refused_token_exchange_shows_plain_words(
    monkeypatch: pytest.MonkeyPatch, kind: IntegrationKind, manager: bool, detail: str
) -> None:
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

    def refused_mcp(*_: Any) -> None:
        raise TokenExchangeRefused(401, "invalid_client")

    monkeypatch.setattr(oauth, "_complete_mcp", refused_mcp)
    monkeypatch.setattr(oauth, "_client_id_and_secret", lambda *_: ("id", "secret"))
    monkeypatch.setattr(
        oauth, "_manual_urls", lambda *_: ("https://a.example", "https://t.example")
    )
    monkeypatch.setattr(oauth, "integration_oauth_redirect_uri", lambda _: "r")
    monkeypatch.setattr(
        oauth, "exchange_oauth_code_for_token", _refused_manual_exchange
    )

    with pytest.raises(OnyxError) as error:
        oauth.complete_integration_oauth(
            "code", "state", User(email="a@example.com"), MagicMock()
        )

    assert error.value.error_code is OnyxErrorCode.BAD_GATEWAY
    assert error.value.detail == detail
    assert "invalid_client" not in error.value.detail
