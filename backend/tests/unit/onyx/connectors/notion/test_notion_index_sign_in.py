"""A sign-in and a refresh of a Notion index-only integration (kind
``index``, the Notion preset), through the manual OAuth path, against the
mock Notion OAuth endpoints. The mock is on http, so SSRF protection is
DISABLED; a VALIDATE level refuses the same sign-in."""

from collections.abc import Iterator
from unittest.mock import MagicMock, Mock, patch
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import httpx
import pytest

from onyx.auth import oauth_token_manager
from onyx.configs.constants import DocumentSource
from onyx.connectors.notion.connector import NotionConnector
from onyx.connectors.notion.models import NotionSearchObjectType
from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationKind,
    IntegrationOAuthProviderMode,
    OAuthTokenEndpointAuthMethod,
)
from onyx.db.models import Integration, IntegrationOAuthClient
from onyx.integrations import connections, oauth
from onyx.integrations.connection_models import (
    ConnectionRecord,
    ConnectionSecret,
    IntegrationOAuthAttemptPayload,
    OAuthClientCredentials,
)
from onyx.integrations.index_presets import (
    NOTION_INDEX_PRESET,
    index_preset,
    with_index_preset,
)
from onyx.server.features.integrations.models import OAuthClientInput
from onyx.server.features.mcp.oauth import TokenExchangeFailed
from onyx.server.security.models import SSRFProtectionLevel
from tests.unit.onyx.connectors.notion.notion_mock_helpers import (
    FakeTokenSource,
    MockNotion,
)

_SHARED = "11111111-1111-4111-8111-111111111111"
_OTHER = "22222222-2222-4222-8222-222222222222"
_CORPUS = {
    "members": [{"id": "alice", "email": "alice@example.com"}],
    "pages": [
        {"id": _SHARED, "title": "Shared", "access": {"alice": "full"}},
        {"id": _OTHER, "title": "Other", "access": {"alice": "full"}},
    ],
}


@pytest.fixture(autouse=True)
def client_credentials() -> Iterator[None]:
    """The stored client ID and secret, which the database decrypts."""
    credentials = OAuthClientCredentials(
        client_id="mock-notion-client", client_secret="mock-notion-secret"
    )
    with (
        patch.object(oauth, "read_oauth_client", return_value=credentials),
        patch.object(connections, "read_oauth_client", return_value=credentials),
    ):
        yield


@pytest.fixture
def ssrf_level(monkeypatch: pytest.MonkeyPatch) -> list[SSRFProtectionLevel]:
    """The SSRF level that the token URL check and the refresh client read."""
    level = [SSRFProtectionLevel.DISABLED]
    for module in (oauth_token_manager, connections):
        monkeypatch.setattr(
            module,
            "get_security_settings",
            lambda: Mock(ssrf_protection_level=level[0]),
        )
    return level


def _integration() -> Integration:
    return Integration(
        id=11,
        kind=IntegrationKind.INDEX,
        name="Notion index",
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
    )


def _client_row(mock_url: str) -> IntegrationOAuthClient:
    """The client that a create with the Notion preset stores, with the
    mock's URLs entered over the preset's."""
    entered = with_index_preset(
        index_preset(DocumentSource.NOTION),
        OAuthClientInput(
            provider_mode=IntegrationOAuthProviderMode.MANUAL,
            authorization_url=f"{mock_url}/v1/oauth/authorize",
            token_url=f"{mock_url}/v1/oauth/token",
            client_id="mock-notion-client",
            client_secret="mock-notion-secret",
        ),
    )
    return IntegrationOAuthClient(
        integration_id=11,
        provider_mode=entered.provider_mode,
        authorization_url=entered.authorization_url,
        token_url=entered.token_url,
        scopes=entered.scopes,
        additional_params=entered.additional_params,
        pkce=entered.pkce,
        token_endpoint_auth_method=entered.token_endpoint_auth_method,
    )


def _sign_in(mock_notion: MockNotion, row: IntegrationOAuthClient) -> dict:
    """The authorization redirect, then the code exchange of
    ``_complete_manual``. Returns the secret that it stores."""
    integration = _integration()
    mock_notion._post(
        "/_mock/oauth/next-grant", {"member_id": "alice", "page_ids": [_SHARED]}
    )
    url = oauth._manual_authorization_url(
        integration,
        row,
        "mock-notion-client",
        oauth.MANUAL_OAUTH_REDIRECT_URI,
        "state-1",
        None,
    )
    query = parse_qs(urlparse(url).query)
    assert query["owner"] == ["user"]
    assert "scope" not in query
    redirect = httpx.get(url, follow_redirects=False)
    assert redirect.status_code == 302
    code = parse_qs(urlparse(redirect.headers["location"]).query)["code"][0]

    stored: dict = {}
    with (
        patch.object(oauth, "_lock_and_check_settings_unchanged"),
        patch.object(
            oauth,
            "upsert_connection__no_commit",
            side_effect=lambda _session, **kwargs: stored.update(kwargs),
        ),
    ):
        oauth._complete_manual(
            integration,
            row,
            IntegrationOAuthAttemptPayload.model_construct(
                integration_id=11, for_organization=False, code_verifier=None
            ),
            uuid4(),
            code,
            MagicMock(),
        )
    return stored


def test_notion_preset_fills_the_client() -> None:
    entered = with_index_preset(
        NOTION_INDEX_PRESET,
        OAuthClientInput(
            provider_mode=IntegrationOAuthProviderMode.MANUAL,
            client_id="id",
            client_secret="secret",
        ),
    )
    assert entered.authorization_url == "https://api.notion.com/v1/oauth/authorize"
    assert entered.token_url == "https://api.notion.com/v1/oauth/token"
    assert entered.additional_params == {"owner": "user"}
    assert (
        entered.token_endpoint_auth_method
        is OAuthTokenEndpointAuthMethod.CLIENT_SECRET_BASIC
    )
    assert entered.scopes == []


def test_index_sign_in_and_refresh_on_mock_notion(
    mock_notion: MockNotion, ssrf_level: list[SSRFProtectionLevel]
) -> None:
    assert ssrf_level == [SSRFProtectionLevel.DISABLED]
    mock_notion.load(_CORPUS)
    mock_notion.settings(access_token_ttl_s=3600)
    row = _client_row(mock_notion.url)

    stored = _sign_in(mock_notion, row)
    secret = ConnectionSecret.model_validate(stored["secret"])
    assert secret.access_token and secret.refresh_token
    assert stored["expires_at"] is not None
    assert stored["granted_scopes"] is None

    # The refresh of an index integration takes the token URL path, not the
    # MCP SDK, and stores the rotated refresh token.
    record = MagicMock(spec=ConnectionRecord, secret=secret)
    with patch.object(connections, "get_oauth_client", return_value=row):
        grant = connections._request_refreshed_grant(
            _integration(), MagicMock(), record, MagicMock()
        )
    assert grant.secret.access_token is not None
    assert grant.secret.access_token != secret.access_token
    assert grant.secret.refresh_token not in (None, secret.refresh_token)
    with pytest.raises(httpx.HTTPStatusError):
        mock_notion.refresh(secret.refresh_token or "")

    # The Notion connector reads with the refreshed token: only the page that
    # the page picker shared.
    connector = NotionConnector(recursive_index_enabled=False)
    connector.set_integration_token_source(
        FakeTokenSource(grant.secret.access_token, integration_id=11)
    )
    listed = {
        page["id"]
        for response in connector.source_operations.iter_search(
            object_type=NotionSearchObjectType.PAGE
        )
        for page in response.results
    }
    assert listed == {_SHARED}


@pytest.mark.parametrize(
    "level",
    [level for level in SSRFProtectionLevel if level != SSRFProtectionLevel.DISABLED],
)
def test_http_index_sign_in_is_refused_while_ssrf_protection_is_on(
    mock_notion: MockNotion,
    ssrf_level: list[SSRFProtectionLevel],
    level: SSRFProtectionLevel,
) -> None:
    mock_notion.load(_CORPUS)
    ssrf_level[0] = level
    with pytest.raises(TokenExchangeFailed):
        _sign_in(mock_notion, _client_row(mock_notion.url))
