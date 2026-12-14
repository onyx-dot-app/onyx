"""The one sign-in flow: start gives the authorization URL, the callback
stores the connection. Only the remote token endpoint is mocked."""

import json
from collections.abc import Callable, Generator
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import httpx2
import pytest
import requests
from fastapi import Request
from mcp import MCPError
from mcp.client.auth import OAuthClientProvider
from mcp.shared.auth import OAuthClientInformationFull, OAuthMetadata
from pydantic import AnyHttpUrl
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.configs.app_configs import WEB_DOMAIN
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationConnectionStatus,
    IntegrationOAuthProviderMode,
    MCPTransport,
    Permission,
)
from onyx.db.integration import (
    list_mcp_servers,
)
from onyx.db.integration_connection import (
    get_connection,
    get_oauth_client,
    upsert_connection__no_commit,
)
from onyx.db.models import Integration, MCPServer, User, UserIntegrationPreference
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.call_credentials import (
    resolve_call_credentials,
    scope_step_up,
)
from onyx.integrations.connection_models import (
    read_connection_secret,
    read_oauth_client,
)
from onyx.integrations.models import CallCredentials
from onyx.integrations.oauth import (
    complete_integration_oauth,
    start_integration_oauth,
)
from onyx.server.features.integrations.connections_api import (
    oauth_callback,
    start_oauth,
)
from onyx.server.features.integrations.models import (
    IntegrationOAuthCallbackRequest,
    IntegrationOAuthStartRequest,
)
from onyx.server.features.mcp.models import MCPToolListing
from onyx.server.features.mcp.oauth import OAuthAuthorizationRequired
from onyx.server.features.mcp.oauth_flow import OAuthAuthorizationRedirect
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import (
    give_access,
    make_app_integration,
    make_mcp_integration,
)
from tests.external_dependency_unit.integrations.conftest import (
    AUTHORIZE_URL,
    TOKEN_URL,
    new_oauth_client,
    token_response,
)


def _http_request(token_scopes: list[Permission] | None) -> Request:
    request = Request({"type": "http"})
    if token_scopes is not None:
        request.state.token_scopes = token_scopes
    return request


def _query(url: str) -> dict[str, str]:
    return {key: values[0] for key, values in parse_qs(urlparse(url).query).items()}


@pytest.fixture
def manual_token_post() -> Generator[MagicMock, None, None]:
    post = MagicMock(
        return_value=token_response(
            {
                "access_token": "user-access",
                "refresh_token": "user-refresh",
                "token_type": "Bearer",
                "expires_in": 3600,
                "scope": "read write",
            }
        )
    )
    # Manual clients post through an SSRF-guarded session.
    with (
        patch.object(requests, "post", post),
        patch.object(requests.Session, "post", post),
        patch("onyx.auth.oauth_token_manager.validate_oauth_endpoint_url"),
    ):
        yield post


def _saved_choice(
    db_session: Session, integration: Integration, user: User
) -> bool | None:
    """The user's saved on/off choice. A sign-in saves On."""
    return db_session.scalar(
        select(UserIntegrationPreference.enabled).where(
            UserIntegrationPreference.user_id == user.id,
            UserIntegrationPreference.integration_id == integration.id,
        )
    )


def _manual(db_session: Session, mode: IntegrationAuthMode) -> Integration:
    return make_app_integration(
        db_session,
        auth_mode=mode,
        auth_method=IntegrationAuthMethod.OAUTH2,
        oauth_client=new_oauth_client(
            IntegrationOAuthProviderMode.MANUAL,
            client_id="manual-client",
            client_secret="manual-secret",
            pkce=True,
            scopes=["read", "write"],
        ),
    )[0]


def test_individual_manual_sign_in_stores_user_connection(
    db_session: Session,
    make_test_user: MakeTestUser,
    manual_token_post: MagicMock,
) -> None:
    integration = _manual(db_session, IntegrationAuthMode.INDIVIDUAL)
    give_access(db_session, [integration])
    user = make_test_user("oauth_individual")

    url = start_integration_oauth(integration, user, db_session, "/plugins")
    query = _query(url)
    assert query["client_id"] == "manual-client"
    assert query["redirect_uri"] == f"{WEB_DOMAIN}/oauth-config/callback"
    assert query["scope"] == "read write"
    assert query["code_challenge_method"] == "S256"

    result = complete_integration_oauth("the-code", query["state"], user, db_session)

    assert result.integration_id == integration.id
    assert result.return_path == "/plugins"
    sent = manual_token_post.call_args.kwargs["data"]
    assert sent["code"] == "the-code"
    assert sent["code_verifier"]
    assert manual_token_post.call_args.args[0] == TOKEN_URL
    connection = get_connection(db_session, integration.id, user.id)
    assert connection is not None
    secret = read_connection_secret(connection)
    assert (secret.access_token, secret.refresh_token) == (
        "user-access",
        "user-refresh",
    )
    assert connection.granted_scopes == ["read", "write"]
    assert connection.expires_at is not None
    assert get_connection(db_session, integration.id, None) is None
    assert _saved_choice(db_session, integration, user) is True

    with pytest.raises(OnyxError):
        complete_integration_oauth("the-code", query["state"], user, db_session)


def test_shared_sign_in_needs_organization_wide_manage_actions(
    db_session: Session,
    make_test_user: MakeTestUser,
    manual_token_post: MagicMock,  # noqa: ARG001
) -> None:
    integration = _manual(db_session, IntegrationAuthMode.SHARED)
    member = make_test_user("oauth_member")
    admin = make_test_user("oauth_admin", is_admin=True)

    with pytest.raises(OnyxError) as error:
        start_integration_oauth(integration, member, db_session)
    assert error.value.error_code is OnyxErrorCode.INSUFFICIENT_PERMISSIONS

    state = _query(start_integration_oauth(integration, admin, db_session))["state"]
    complete_integration_oauth("code", state, admin, db_session)

    assert get_connection(db_session, integration.id, None) is not None
    assert get_connection(db_session, integration.id, admin.id) is None


def test_settings_change_during_sign_in_is_refused(
    db_session: Session,
    make_test_user: MakeTestUser,
    manual_token_post: MagicMock,
) -> None:
    integration = _manual(db_session, IntegrationAuthMode.INDIVIDUAL)
    user = make_test_user("oauth_changed")
    state = _query(start_integration_oauth(integration, user, db_session))["state"]

    oauth_client = get_oauth_client(db_session, integration.id)
    assert oauth_client is not None
    oauth_client.client_id = "other-client"  # ty: ignore[invalid-assignment]
    db_session.commit()

    with pytest.raises(OnyxError) as error:
        complete_integration_oauth("code", state, user, db_session)
    assert "sign-in settings changed" in error.value.detail
    assert manual_token_post.call_count == 0
    assert get_connection(db_session, integration.id, user.id) is None


def _change_client_id(integration_id: int) -> None:
    with get_session_with_current_tenant() as other_session:
        oauth_client = get_oauth_client(other_session, integration_id)
        assert oauth_client is not None
        oauth_client.client_id = "other-client"  # ty: ignore[invalid-assignment]
        other_session.commit()


def test_settings_change_during_the_token_exchange_is_refused(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    integration = _manual(db_session, IntegrationAuthMode.INDIVIDUAL)
    user = make_test_user("oauth_changed_during_exchange")
    state = _query(start_integration_oauth(integration, user, db_session))["state"]

    def post(*_: object, **__: object) -> requests.Response:
        _change_client_id(integration.id)
        return token_response({"access_token": "old-grant", "token_type": "Bearer"})

    with (
        patch.object(requests, "post", post),
        patch.object(requests.Session, "post", post),
        patch("onyx.auth.oauth_token_manager.validate_oauth_endpoint_url"),
        pytest.raises(OnyxError) as error,
    ):
        complete_integration_oauth("code", state, user, db_session)

    assert "sign-in settings changed" in error.value.detail
    db_session.rollback()
    assert get_connection(db_session, integration.id, user.id) is None


def test_a_sign_in_that_cannot_turn_the_integration_on_saves_no_connection(
    db_session: Session,
    make_test_user: MakeTestUser,
    manual_token_post: MagicMock,  # noqa: ARG001
) -> None:
    """The on choice and the connection commit together: a user with no
    access gets neither."""
    integration = _manual(db_session, IntegrationAuthMode.INDIVIDUAL)
    user = make_test_user("oauth_no_access")
    url = start_integration_oauth(integration, user, db_session)

    with pytest.raises(OnyxError):
        complete_integration_oauth("the-code", _query(url)["state"], user, db_session)
    db_session.rollback()

    assert get_connection(db_session, integration.id, user.id) is None


def test_mcp_known_provider_sign_in_uses_sdk_exchange(
    db_session: Session,
    make_test_user: MakeTestUser,
) -> None:
    integration, _ = make_mcp_integration(
        db_session,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
        oauth_client=new_oauth_client(
            IntegrationOAuthProviderMode.MANUAL,
            client_id="mcp-client",
            scopes=["read", "write"],
        ),
    )
    give_access(db_session, [integration])
    user = make_test_user("oauth_mcp")
    seen: list[httpx2.Request] = []

    def token_handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(
            200,
            content=json.dumps(
                {
                    "access_token": "mcp-access",
                    "refresh_token": "mcp-refresh",
                    "token_type": "Bearer",
                    "expires_in": 3600,
                }
            ),
            headers={"content-type": "application/json"},
        )

    def client_factory(**kwargs: Any) -> httpx2.AsyncClient:  # noqa: ARG001
        return httpx2.AsyncClient(transport=httpx2.MockTransport(token_handler))

    url = start_integration_oauth(integration, user, db_session)
    query = _query(url)
    assert query["resource"] == "https://mcp.example.test/mcp"
    assert query["client_id"] == "mcp-client"
    assert query["scope"] == "read write"

    with patch(
        "onyx.server.features.mcp.oauth.mcp_ssrf_httpx_client_factory",
        client_factory,
    ):
        complete_integration_oauth("mcp-code", query["state"], user, db_session)

    assert len(seen) == 1
    assert str(seen[0].url) == TOKEN_URL
    sent = parse_qs(seen[0].content.decode())
    assert sent["code"] == ["mcp-code"]
    assert sent["code_verifier"][0]
    assert _saved_choice(db_session, integration, user) is True
    connection = get_connection(db_session, integration.id, user.id)
    assert connection is not None
    secret = read_connection_secret(connection)
    assert (secret.access_token, secret.refresh_token) == (
        "mcp-access",
        "mcp-refresh",
    )
    # The token response gives no scope, so the requested scopes were granted.
    assert connection.granted_scopes == ["read", "write"]


def _new_mcp_oauth_integration(
    db_session: Session, scopes: list[str] | None = None
) -> Integration:
    """An OAuth MCP integration with no action yet."""
    integration, _ = make_mcp_integration(
        db_session,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
        oauth_client=new_oauth_client(
            IntegrationOAuthProviderMode.MANUAL,
            client_id="mcp-client",
            scopes=scopes or ["read", "write"],
        ),
        tools=(),
    )
    give_access(db_session, [integration])
    return integration


def _sign_in_to_mcp(
    db_session: Session,
    integration: Integration,
    user: User,
    token_answer: dict[str, Any],
    listing: MCPToolListing | Exception | Callable[..., MCPToolListing],
) -> None:
    """An OAuth sign-in whose tool list gives `listing`; a function gives
    the listing of each server URL."""

    def token_handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            content=json.dumps(token_answer),
            headers={"content-type": "application/json"},
        )

    def client_factory(**kwargs: Any) -> httpx2.AsyncClient:  # noqa: ARG001
        return httpx2.AsyncClient(transport=httpx2.MockTransport(token_handler))

    state = _query(start_integration_oauth(integration, user, db_session))["state"]
    with (
        patch(
            "onyx.server.features.mcp.oauth.mcp_ssrf_httpx_client_factory",
            client_factory,
        ),
        patch(
            "onyx.integrations.kinds.mcp_server.discover_mcp_tools",
            side_effect=listing if callable(listing) else [listing],
        ),
    ):
        complete_integration_oauth("mcp-code", state, user, db_session)


_SLACK_REFUSAL = "App is not enabled for Slack MCP server access."


def _http_error(status: int) -> httpx2.HTTPStatusError:
    request = httpx2.Request("POST", "https://mcp.example.test/mcp")
    return httpx2.HTTPStatusError(
        "failed", request=request, response=httpx2.Response(status, request=request)
    )


@pytest.mark.parametrize(
    ("refusal", "reason"),
    [
        (MCPError(code=-32600, message=_SLACK_REFUSAL), _SLACK_REFUSAL),
        (_http_error(401), None),
    ],
)
@pytest.mark.parametrize("is_admin", [False, True])
def test_an_mcp_sign_in_that_the_server_refuses_does_not_connect(
    db_session: Session,
    make_test_user: MakeTestUser,
    refusal: Exception,
    reason: str | None,
    is_admin: bool,
) -> None:
    integration = _new_mcp_oauth_integration(db_session)
    user = make_test_user("oauth_mcp_refused", is_admin=is_admin)
    name = integration.name

    with pytest.raises(OnyxError) as error:
        _sign_in_to_mcp(
            db_session,
            integration,
            user,
            {"access_token": "mcp-access", "token_type": "Bearer"},
            refusal,
        )

    next_step = (
        f"Fix the setup of {name}, then connect again."
        if is_admin
        else f"Ask your admin to fix the setup of {name}."
    )
    expected = f"{name} refused the sign-in. {next_step}"
    if reason is not None:
        expected += f" Error from {name}: {reason}"
    assert error.value.detail == expected
    db_session.rollback()
    assert get_connection(db_session, integration.id, user.id) is None


@pytest.mark.parametrize(
    "failure",
    [
        httpx2.ConnectError("down"),
        _http_error(503),
        _http_error(429),
        MCPError(code=-32000, message="Server busy"),
    ],
)
def test_an_mcp_sign_in_keeps_the_connection_when_the_server_can_pass_later(
    db_session: Session,
    make_test_user: MakeTestUser,
    failure: Exception,
) -> None:
    integration = _new_mcp_oauth_integration(db_session)
    user = make_test_user("oauth_mcp_passing_failure")

    _sign_in_to_mcp(
        db_session,
        integration,
        user,
        {"access_token": "mcp-access", "token_type": "Bearer"},
        failure,
    )

    assert get_connection(db_session, integration.id, user.id) is not None


def test_a_refusal_keeps_a_newer_sign_in(
    db_session: Session,
    make_test_user: MakeTestUser,
) -> None:
    integration = _new_mcp_oauth_integration(db_session)
    user = make_test_user("oauth_mcp_newer_sign_in")

    def newer_sign_in_then_refusal(*_args: Any) -> MCPToolListing:
        with get_session_with_current_tenant() as other_session:
            upsert_connection__no_commit(
                other_session,
                integration_id=integration.id,
                user_id=user.id,
                secret={"access_token": "newer-access", "token_type": "Bearer"},
                expires_at=None,
                granted_scopes=None,
            )
            other_session.commit()
        raise MCPError(code=-32600, message=_SLACK_REFUSAL)

    with pytest.raises(OnyxError):
        _sign_in_to_mcp(
            db_session,
            integration,
            user,
            {"access_token": "mcp-access", "token_type": "Bearer"},
            newer_sign_in_then_refusal,
        )

    db_session.rollback()
    connection = get_connection(db_session, integration.id, user.id)
    assert connection is not None
    assert read_connection_secret(connection).access_token == "newer-access"


def test_a_refusal_after_401_refresh_deletes_the_connection(
    db_session: Session,
    make_test_user: MakeTestUser,
) -> None:
    """When a 401 during the post-sign-in listing causes the OAuth provider to
    refresh and persist a new access token before the server refuses the
    refreshed token too, the refused connection is still deleted."""
    integration = _new_mcp_oauth_integration(db_session)
    user = make_test_user("oauth_mcp_refused_after_refresh")
    refreshes = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal refreshes
        if "token" in str(request.url):
            body = parse_qs(request.content.decode())
            if body.get("grant_type") == ["refresh_token"]:
                refreshes += 1
                token = {
                    "access_token": "refreshed-access",
                    "refresh_token": "refreshed-refresh",
                    "token_type": "Bearer",
                }
            else:
                token = {
                    "access_token": "initial-access",
                    "refresh_token": "initial-refresh",
                    "token_type": "Bearer",
                }
            return httpx2.Response(
                200,
                content=json.dumps(token),
                headers={"content-type": "application/json"},
                request=request,
            )
        return httpx2.Response(401, request=request)

    def client_factory(**kwargs: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            transport=httpx2.MockTransport(handler),
            headers=kwargs.get("headers"),
            auth=kwargs.get("auth"),
        )

    state = _query(start_integration_oauth(integration, user, db_session))["state"]
    with (
        patch(
            "onyx.server.features.mcp.oauth.mcp_ssrf_httpx_client_factory",
            client_factory,
        ),
        patch(
            "onyx.server.features.mcp.client.mcp_ssrf_httpx_client_factory",
            client_factory,
        ),
        pytest.raises(OnyxError) as error,
    ):
        complete_integration_oauth("mcp-code", state, user, db_session)

    assert refreshes == 1
    assert error.value.error_code is OnyxErrorCode.CREDENTIAL_INVALID
    db_session.rollback()
    assert get_connection(db_session, integration.id, user.id) is None


def _first_server_refuses(server_url: str, *_args: Any) -> MCPToolListing:
    if "second" in server_url:
        raise httpx2.ConnectError("down")
    raise MCPError(code=-32600, message=_SLACK_REFUSAL)


def test_an_mcp_sign_in_that_only_one_server_refuses_keeps_the_connection(
    db_session: Session,
    make_test_user: MakeTestUser,
) -> None:
    integration = _new_mcp_oauth_integration(db_session)
    db_session.add(
        MCPServer(
            integration_id=integration.id,
            owner="admin@example.com",
            name=f"{integration.name}-second",
            server_url="https://mcp-second.example.test/mcp",
            transport=MCPTransport.STREAMABLE_HTTP,
        )
    )
    db_session.commit()
    user = make_test_user("oauth_mcp_one_refusal")

    _sign_in_to_mcp(
        db_session,
        integration,
        user,
        {"access_token": "mcp-access", "token_type": "Bearer"},
        _first_server_refuses,
    )

    assert get_connection(db_session, integration.id, user.id) is not None


def test_an_mcp_sign_in_saves_comma_separated_scopes_one_by_one(
    db_session: Session,
    make_test_user: MakeTestUser,
) -> None:
    integration = _new_mcp_oauth_integration(db_session)
    user = make_test_user("oauth_mcp_comma_scopes")

    _sign_in_to_mcp(
        db_session,
        integration,
        user,
        {
            "access_token": "mcp-access",
            "token_type": "Bearer",
            "scope": "read,write",
        },
        MCPToolListing(tools=[], instructions=None),
    )

    connection = get_connection(db_session, integration.id, user.id)
    assert connection is not None
    assert connection.granted_scopes == ["read", "write"]


@pytest.mark.parametrize(
    ("requested", "granted"),
    [(["read", "write"], ["read,write"]), (["read,write"], ["read", "write"])],
)
def test_a_saved_comma_scope_row_covers_its_scopes(
    db_session: Session,
    make_test_user: MakeTestUser,
    requested: list[str],
    granted: list[str],
) -> None:
    """A saved row or a client's scope list can hold one comma-separated
    scope string."""
    integration = _new_mcp_oauth_integration(db_session, requested)
    user = make_test_user("oauth_mcp_saved_comma_scopes")
    _sign_in_to_mcp(
        db_session,
        integration,
        user,
        {"access_token": "mcp-access", "token_type": "Bearer"},
        MCPToolListing(tools=[], instructions=None),
    )
    connection = get_connection(db_session, integration.id, user.id)
    assert connection is not None
    connection.granted_scopes = granted
    db_session.commit()

    credentials = resolve_call_credentials(integration, user, db_session)
    assert isinstance(credentials, CallCredentials)

    assert not scope_step_up(credentials, rejected_token_fingerprint=None)
    db_session.refresh(connection)
    assert connection.status is IntegrationConnectionStatus.CONNECTED


def test_an_mcp_sign_in_of_a_user_with_no_access_saves_no_token(
    db_session: Session,
    make_test_user: MakeTestUser,
) -> None:
    integration, _ = make_mcp_integration(
        db_session,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
        oauth_client=new_oauth_client(
            IntegrationOAuthProviderMode.MANUAL,
            client_id="mcp-client",
            scopes=["read", "write"],
        ),
    )
    user = make_test_user("oauth_mcp_no_access")
    exchanged: list[httpx2.Request] = []

    def token_handler(request: httpx2.Request) -> httpx2.Response:
        exchanged.append(request)
        return httpx2.Response(
            200,
            content=json.dumps({"access_token": "mcp-access", "token_type": "Bearer"}),
            headers={"content-type": "application/json"},
        )

    def client_factory(**kwargs: Any) -> httpx2.AsyncClient:  # noqa: ARG001
        return httpx2.AsyncClient(transport=httpx2.MockTransport(token_handler))

    url = start_integration_oauth(integration, user, db_session)
    with (
        patch(
            "onyx.server.features.mcp.oauth.mcp_ssrf_httpx_client_factory",
            client_factory,
        ),
        pytest.raises(OnyxError),
    ):
        complete_integration_oauth("mcp-code", _query(url)["state"], user, db_session)
    db_session.rollback()

    assert exchanged
    assert get_connection(db_session, integration.id, user.id) is None
    assert _saved_choice(db_session, integration, user) is None


def test_mcp_server_change_during_the_token_exchange_is_refused(
    db_session: Session,
    make_test_user: MakeTestUser,
) -> None:
    integration, _ = make_mcp_integration(
        db_session,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
        oauth_client=new_oauth_client(
            IntegrationOAuthProviderMode.MANUAL, client_id="mcp-client"
        ),
    )
    user = make_test_user("oauth_mcp_changed_during_exchange")

    def token_handler(_: httpx2.Request) -> httpx2.Response:
        with get_session_with_current_tenant() as other_session:
            server = list_mcp_servers(integration.id, other_session)[0]
            assert server is not None
            server.server_url = "https://other.example.test/mcp"
            other_session.commit()
        return httpx2.Response(
            200,
            content=json.dumps({"access_token": "old-grant", "token_type": "Bearer"}),
            headers={"content-type": "application/json"},
        )

    def client_factory(**kwargs: Any) -> httpx2.AsyncClient:  # noqa: ARG001
        return httpx2.AsyncClient(transport=httpx2.MockTransport(token_handler))

    state = _query(start_integration_oauth(integration, user, db_session))["state"]
    with (
        patch(
            "onyx.server.features.mcp.oauth.mcp_ssrf_httpx_client_factory",
            client_factory,
        ),
        pytest.raises(OnyxError) as error,
    ):
        complete_integration_oauth("mcp-code", state, user, db_session)

    assert "sign-in settings changed" in error.value.detail
    db_session.rollback()
    assert get_connection(db_session, integration.id, user.id) is None


def test_first_mcp_discovery_sign_in_registers_a_client_and_completes(
    db_session: Session,
    make_test_user: MakeTestUser,
) -> None:
    """Dynamic registration writes the client id during the sign-in. The
    callback must still accept the attempt."""
    integration, _ = make_mcp_integration(
        db_session,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
        oauth_client=new_oauth_client(IntegrationOAuthProviderMode.DISCOVERY),
    )
    give_access(db_session, [integration])
    user = make_test_user("oauth_mcp_discovery")

    async def discover_and_register(
        oauth_provider: OAuthClientProvider, **_: Any
    ) -> OAuthAuthorizationRedirect:
        context = oauth_provider.context
        context.oauth_metadata = OAuthMetadata(
            issuer=AnyHttpUrl("https://auth.example.test"),
            authorization_endpoint=AnyHttpUrl(AUTHORIZE_URL),
            token_endpoint=AnyHttpUrl(TOKEN_URL),
        )
        registered = OAuthClientInformationFull(
            client_id="registered-client",
            redirect_uris=context.client_metadata.redirect_uris,
            token_endpoint_auth_method="none",
        )
        await context.storage.set_client_info(registered)
        context.client_info = registered
        try:
            await oauth_provider._perform_authorization_code_grant()
        except OAuthAuthorizationRequired as required:
            return OAuthAuthorizationRedirect(
                url=required.authorization.authorization_url
            )
        raise AssertionError("discovery did not stop at the browser boundary")

    seen: list[httpx2.Request] = []

    def token_handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(
            200,
            content=json.dumps(
                {
                    "access_token": "dcr-access",
                    "refresh_token": "dcr-refresh",
                    "token_type": "Bearer",
                    "expires_in": 3600,
                }
            ),
            headers={"content-type": "application/json"},
        )

    def client_factory(**kwargs: Any) -> httpx2.AsyncClient:  # noqa: ARG001
        return httpx2.AsyncClient(transport=httpx2.MockTransport(token_handler))

    with patch("onyx.integrations.oauth.run_oauth_discovery", discover_and_register):
        url = start_integration_oauth(integration, user, db_session)
    query = _query(url)
    assert query["client_id"] == "registered-client"
    db_session.expire_all()
    oauth_client = get_oauth_client(db_session, integration.id)
    assert oauth_client is not None
    assert read_oauth_client(oauth_client).client_id == "registered-client"

    with patch(
        "onyx.server.features.mcp.oauth.mcp_ssrf_httpx_client_factory",
        client_factory,
    ):
        complete_integration_oauth("dcr-code", query["state"], user, db_session)

    assert len(seen) == 1
    assert str(seen[0].url) == TOKEN_URL
    connection = get_connection(db_session, integration.id, user.id)
    assert connection is not None
    assert read_connection_secret(connection).access_token == "dcr-access"


def test_mcp_registration_after_a_settings_change_is_rejected(
    db_session: Session,
    make_test_user: MakeTestUser,
) -> None:
    integration, _ = make_mcp_integration(
        db_session,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
        oauth_client=new_oauth_client(IntegrationOAuthProviderMode.DISCOVERY),
    )
    user = make_test_user("oauth_mcp_late_registration")

    async def change_settings_then_register(
        oauth_provider: OAuthClientProvider, **_: Any
    ) -> OAuthAuthorizationRedirect:
        with get_session_with_current_tenant() as other_session:
            server = list_mcp_servers(integration.id, other_session)[0]
            assert server is not None
            server.server_url = "https://other.example.test/mcp"
            other_session.commit()
        context = oauth_provider.context
        await context.storage.set_client_info(
            OAuthClientInformationFull(
                client_id="late-client",
                redirect_uris=context.client_metadata.redirect_uris,
                token_endpoint_auth_method="none",
            )
        )
        raise AssertionError("the late registration was saved")

    with (
        patch(
            "onyx.integrations.oauth.run_oauth_discovery",
            change_settings_then_register,
        ),
        pytest.raises(OnyxError) as error,
    ):
        start_integration_oauth(integration, user, db_session)

    assert "sign-in settings changed" in error.value.detail
    db_session.expire_all()
    oauth_client = get_oauth_client(db_session, integration.id)
    assert oauth_client is not None
    assert read_oauth_client(oauth_client).client_id is None


def test_mcp_discovery_sends_the_static_headers_of_the_integration(
    db_session: Session,
    make_test_user: MakeTestUser,
) -> None:
    integration, _ = make_mcp_integration(
        db_session,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
        header_template={
            "Authorization": "Bearer {access_token}",
            "X-Tenant": "acme",
            "X-Key": "{api_key}",
        },
        oauth_client=new_oauth_client(IntegrationOAuthProviderMode.DISCOVERY),
    )
    user = make_test_user("oauth_mcp_headers")
    sent: list[dict[str, str]] = []

    async def discover(
        connection_headers: dict[str, str], **_: Any
    ) -> OAuthAuthorizationRedirect:
        sent.append(connection_headers)
        return OAuthAuthorizationRedirect(url=AUTHORIZE_URL)

    with patch("onyx.integrations.oauth.run_oauth_discovery", discover):
        assert start_integration_oauth(integration, user, db_session) == AUTHORIZE_URL

    assert sent == [{"X-Tenant": "acme"}]


def test_start_route_hides_integrations_the_user_cannot_see(
    db_session: Session,
    make_test_user: MakeTestUser,
) -> None:
    integration = _manual(db_session, IntegrationAuthMode.INDIVIDUAL)
    member = make_test_user("route_member")
    admin = make_test_user("route_admin", is_admin=True)

    with pytest.raises(OnyxError) as error:
        start_oauth(
            _http_request(None),
            integration.id,
            IntegrationOAuthStartRequest(),
            user=member,
            db_session=db_session,
        )
    assert error.value.error_code is OnyxErrorCode.NOT_FOUND

    response = start_oauth(
        _http_request(None),
        integration.id,
        IntegrationOAuthStartRequest(return_path="/plugins"),
        user=admin,
        db_session=db_session,
    )
    assert _query(response.authorization_url)["client_id"] == "manual-client"


def test_shared_sign_in_needs_a_token_that_allows_manage_actions(
    db_session: Session,
    make_test_user: MakeTestUser,
    manual_token_post: MagicMock,  # noqa: ARG001
) -> None:
    shared = _manual(db_session, IntegrationAuthMode.SHARED)
    individual = _manual(db_session, IntegrationAuthMode.INDIVIDUAL)
    admin = make_test_user("token_capped_admin", is_admin=True)
    basic_token = _http_request([Permission.BASIC_ACCESS])

    with pytest.raises(OnyxError) as error:
        start_oauth(
            basic_token,
            shared.id,
            IntegrationOAuthStartRequest(organization=True),
            admin,
            db_session,
        )
    assert error.value.error_code is OnyxErrorCode.INSUFFICIENT_PERMISSIONS

    state = _query(start_integration_oauth(shared, admin, db_session))["state"]
    with pytest.raises(OnyxError) as error:
        oauth_callback(
            basic_token,
            IntegrationOAuthCallbackRequest(code="code", state=state),
            admin,
            db_session,
        )
    assert error.value.error_code is OnyxErrorCode.INSUFFICIENT_PERMISSIONS
    assert get_connection(db_session, shared.id, None) is None

    start_oauth(
        basic_token, individual.id, IntegrationOAuthStartRequest(), admin, db_session
    )
