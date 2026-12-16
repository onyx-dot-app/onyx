"""Exercise the self-hosted member flow through Postgres and Redis."""

import asyncio
import hmac
import time
from datetime import datetime, timezone
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from mcp.shared.auth import OAuthToken
from sqlalchemy.orm import Session

from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationOAuthProviderMode,
)
from onyx.db.integration_connection import delete_connection__no_commit, get_connection
from onyx.integrations import broker_config, broker_flow, broker_lifecycle, oauth
from onyx.integrations.broker_client import BrokerClient
from onyx.integrations.call_credentials import resolve_call_credentials
from onyx.integrations.connection_models import read_connection_secret
from onyx.integrations.integration_catalog import CATALOG
from onyx.integrations.kinds import mcp_server
from onyx.integrations.models import CallCredentials
from onyx.server.features.mcp.models import MCPToolListing
from onyx.server.features.mcp.oauth import (
    IntegrationTokenStorage,
    MCPReauthenticationRequired,
)
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import (
    give_access,
    make_mcp_integration,
)
from tests.external_dependency_unit.integrations.conftest import new_oauth_client


def test_member_connect_renew_disconnect(
    db_session: Session, make_test_user: MakeTestUser, monkeypatch: pytest.MonkeyPatch
) -> None:
    gmail = next(p for p in CATALOG["google_workspace"].products if p.key == "gmail")
    integration, _ = make_mcp_integration(
        db_session,
        server_url=gmail.url,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
        oauth_client=new_oauth_client(IntegrationOAuthProviderMode.ONYX),
    )
    give_access(db_session, [integration])
    user = make_test_user("broker_member")
    key = Ed25519PrivateKey.generate()
    actions: list[str] = []
    license_data = "synthetic-private-license"
    loader = Mock(return_value=Mock(license_data=license_data))
    monkeypatch.setattr(
        broker_flow, "fetch_ee_implementation_or_noop", lambda *_: loader
    )

    def respond(request: httpx.Request) -> httpx.Response:
        action = request.url.path.rsplit("/", 1)[1]
        actions.append(action)
        data = jwt.decode(
            request.content,
            key.public_key(),
            algorithms=["EdDSA"],
            audience=str(request.url),
            issuer="paid",
        )["payload"]
        headers = jwt.get_unverified_header(request.content)
        if action == "start":
            enrollment = headers["enroll"]
            assert license_data not in str(headers)
            assert license_data not in str(data)
            message = f"onyx-google-enroll-v1\npaid\nhttps://site.example.org\n{client.thumbprint}\n{enrollment['issued']}"
            assert (
                enrollment["proof"]
                == hmac.digest(license_data.encode(), message.encode(), "sha256").hex()
            )
            assert data["products"] == ["gmail"]
            return httpx.Response(
                200, json={"url": "https://oauth.onyx.app/connect/" + "a" * 43}
            )
        assert "enroll" not in headers
        if action != "redeem":
            assert data["grant_id"] == "g" * 43
        if action == "refresh":
            assert data["credential"] == "v1.redeem"
        else:
            assert "credential" not in data
        if action in ("redeem", "refresh"):
            return httpx.Response(
                200,
                json={
                    "grant_id": "g" * 43,
                    "credential": "v1." + action,
                    "access_token": action + "-token",
                    "expires_at": int(time.time()) + 3600,
                    "scopes": ["openid", *(gmail.managed_scopes(workspace=True) or ())],
                },
            )
        return httpx.Response(204)

    client = BrokerClient(
        tenant_id="paid",
        origin="https://site.example.org",
        key=key,
        transport=httpx.MockTransport(respond),
    )
    for module in (broker_config, broker_flow, broker_lifecycle):
        monkeypatch.setattr(module, "CLIENT", client)
    discover = Mock(return_value=MCPToolListing(tools=[], instructions=None))
    monkeypatch.setattr(mcp_server, "discover_mcp_tools", discover)
    url = oauth.start_integration_oauth(
        integration, user, db_session, session_id="session"
    )
    state = parse_qs(urlsplit(url).query)["state"][0]
    oauth.complete_integration_oauth(
        None, state, user, db_session, session_id="session", ticket="t" * 43
    )
    assert actions == ["start", "redeem", "activate"]
    assert discover.call_args.args[:2] == (
        gmail.url,
        {"Authorization": "Bearer redeem-token"},
    )
    connection = get_connection(db_session, integration.id, user.id)
    assert connection and read_connection_secret(connection).refresh_token is None
    with pytest.raises(MCPReauthenticationRequired):
        asyncio.run(IntegrationTokenStorage(integration.id, user.id).get_tokens())
    with pytest.raises(MCPReauthenticationRequired):
        asyncio.run(
            IntegrationTokenStorage(integration.id, user.id).set_tokens(
                OAuthToken(access_token="stale", token_type="Bearer")
            )
        )
    connection.expires_at = datetime.now(timezone.utc)
    db_session.commit()
    credentials = resolve_call_credentials(integration, user, db_session)
    assert isinstance(credentials, CallCredentials)
    assert credentials.broker_managed
    assert credentials.headers == {"Authorization": "Bearer refresh-token"}
    db_session.refresh(connection)
    local = read_connection_secret(connection)
    assert local.broker_credential == "v1.refresh" and local.refresh_token is None
    assert "v1.refresh" not in repr(local)
    delete_connection__no_commit(db_session, integration.id, user.id)
    db_session.commit()
    broker_lifecycle.reconcile()
    assert actions == ["start", "redeem", "activate", "refresh", "release"]
