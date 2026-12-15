"""The client credentials sign-in of an MCP server: Onyx gets the organization
token itself, replaces it before it expires, and gets a new one when the
settings change or the server rejects it."""

import base64
import threading
from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qs
from uuid import uuid4

import pytest
from httpx2 import HTTPStatusError, Request, Response
from mcp.types import Tool as MCPLibTool
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationConnectionStatus,
    IntegrationOAuthProviderMode,
    OAuthTokenEndpointAuthMethod,
)
from onyx.db.integration import get_integration_by_id, list_integration_actions
from onyx.db.integration_connection import get_connection
from onyx.db.models import Integration, IntegrationOAuthClient, MCPServer, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.call_credentials import (
    mark_credential_rejected,
    resolve_call_credentials,
)
from onyx.integrations.connection_models import (
    ConnectionSecret,
    ConnectionState,
    read_connection_secret,
)
from onyx.integrations.connections import integration_status, resolve_connection
from onyx.integrations.models import CallCredentials
from onyx.server.features.integrations import admin_api
from onyx.server.features.integrations.models import (
    ConnectionFieldsRequest,
    IntegrationCreate,
    IntegrationUpdate,
    McpServerConfigInput,
    OAuthClientInput,
)
from onyx.server.features.mcp.models import MCPToolListing
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import make_mcp_integration
from tests.external_dependency_unit.integrations.conftest import (
    TOKEN_URL,
    FakeTokenEndpoint,
    add_connection,
    expect_problem,
    expect_resolved,
    expired,
)

SERVER_URL = "https://mcp.example.test/mcp"
_DISCOVER = "onyx.integrations.kinds.mcp_server.discover_mcp_tools"


def _listing(*tools: MCPLibTool) -> MCPToolListing:
    """What discovery returns: the server's tools and no instructions."""
    return MCPToolListing(tools=list(tools), instructions=None)


@pytest.fixture
def admin(make_test_user: MakeTestUser) -> User:
    return make_test_user("client-credentials-admin", is_admin=True)


@pytest.fixture
def cc_token_endpoint(
    token_endpoint: FakeTokenEndpoint,
) -> Generator[FakeTokenEndpoint, None, None]:
    """A token endpoint that, like Pendo, issues no refresh token."""
    token_endpoint.body = {
        "access_token": "minted-1",
        "token_type": "Bearer",
        "expires_in": 3600,
    }
    yield token_endpoint


def _form(endpoint: FakeTokenEndpoint, index: int = -1) -> dict[str, list[str]]:
    return parse_qs(endpoint.requests[index].content.decode())


def _client_input(secret: str | None = "secret-1") -> OAuthClientInput:
    return OAuthClientInput(
        provider_mode=IntegrationOAuthProviderMode.MANUAL,
        token_url=TOKEN_URL,
        client_id="client-1",
        client_secret=secret,
        scopes=["mcp:tools", "mcp:resources"],
    )


def _create_request(**overrides: Any) -> IntegrationCreate:
    values: dict[str, Any] = {
        "name": f"cc-{uuid4().hex[:8]}",
        "auth_mode": IntegrationAuthMode.SHARED,
        "auth_method": IntegrationAuthMethod.CLIENT_CREDENTIALS,
        "config": McpServerConfigInput(server_url=SERVER_URL),
        "oauth_client": _client_input(),
    }
    values.update(overrides)
    return IntegrationCreate(**values)


def _stored_integration(db_session: Session) -> Integration:
    return make_mcp_integration(
        db_session,
        auth_mode=IntegrationAuthMode.SHARED,
        auth_method=IntegrationAuthMethod.CLIENT_CREDENTIALS,
        oauth_client=IntegrationOAuthClient(
            provider_mode=IntegrationOAuthProviderMode.MANUAL,
            token_url=TOKEN_URL,
            client_id="client-1",
            client_secret="secret-1",
            scopes=["mcp:tools"],
        ),
    )[0]


def _soon() -> datetime:
    """Inside the refresh window, not yet expired."""
    return datetime.now(timezone.utc) + timedelta(seconds=30)


def _organization_secret(db_session: Session, integration_id: int) -> ConnectionSecret:
    connection = get_connection(db_session, integration_id, None)
    assert connection is not None
    db_session.refresh(connection)
    return read_connection_secret(connection)


def test_create_gets_a_token_and_loads_the_actions(
    db_session: Session, admin: User, cc_token_endpoint: FakeTokenEndpoint
) -> None:
    with patch(
        _DISCOVER,
        return_value=_listing(MCPLibTool(name="getSessionActivity", input_schema={})),
    ) as discover:
        detail = admin_api.create_integration(_create_request(), admin, db_session)

    assert _form(cc_token_endpoint) == {
        "grant_type": ["client_credentials"],
        "client_id": ["client-1"],
        "client_secret": ["secret-1"],
        "scope": ["mcp:tools mcp:resources"],
    }
    assert discover.call_args.args[1]["Authorization"] == "Bearer minted-1"
    assert [a.key for a in list_integration_actions(detail.id, db_session)] == [
        "getSessionActivity"
    ]
    connection = get_connection(db_session, detail.id, None)
    assert connection is not None
    assert connection.status is IntegrationConnectionStatus.CONNECTED
    assert connection.expires_at is not None
    integration = get_integration_by_id(detail.id, db_session)
    assert integration is not None
    assert integration_status(integration, None, db_session).state is (
        ConnectionState.CONNECTED
    )


def test_client_authentication_round_trips_and_sends_http_basic(
    db_session: Session, admin: User, cc_token_endpoint: FakeTokenEndpoint
) -> None:
    client = _client_input().model_copy(
        update={
            "token_endpoint_auth_method": (
                OAuthTokenEndpointAuthMethod.CLIENT_SECRET_BASIC
            )
        }
    )
    with patch(_DISCOVER, return_value=_listing()):
        detail = admin_api.create_integration(
            _create_request(oauth_client=client), admin, db_session
        )

    assert detail.oauth_client is not None
    assert (
        detail.oauth_client.token_endpoint_auth_method
        is OAuthTokenEndpointAuthMethod.CLIENT_SECRET_BASIC
    )
    request = cc_token_endpoint.requests[-1]
    assert request.headers["Authorization"] == (
        "Basic " + base64.b64encode(b"client-1:secret-1").decode()
    )
    assert _form(cc_token_endpoint) == {
        "grant_type": ["client_credentials"],
        "client_id": ["client-1"],
        "scope": ["mcp:tools mcp:resources"],
    }

    with patch(_DISCOVER, return_value=_listing()):
        updated = admin_api.update_integration(
            detail.id,
            IntegrationUpdate(
                oauth_client=client.model_copy(
                    update={"token_endpoint_auth_method": None, "client_secret": None}
                )
            ),
            admin,
            db_session,
        )
    assert updated.oauth_client is not None
    assert updated.oauth_client.token_endpoint_auth_method is None


def test_create_saves_nothing_when_the_client_is_refused(
    db_session: Session, admin: User, cc_token_endpoint: FakeTokenEndpoint
) -> None:
    cc_token_endpoint.status_code = 401
    cc_token_endpoint.body = {"error": "invalid_client"}
    request = _create_request()
    with pytest.raises(OnyxError) as error, patch(_DISCOVER) as discover:
        admin_api.create_integration(request, admin, db_session)
    db_session.rollback()

    assert error.value.error_code is OnyxErrorCode.INVALID_INPUT
    assert "invalid_client" in error.value.detail
    discover.assert_not_called()
    assert (
        db_session.scalar(select(MCPServer.id).where(MCPServer.name == request.name))
        is None
    )


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"auth_mode": IntegrationAuthMode.INDIVIDUAL}, "one connection"),
        ({"oauth_client": _client_input(secret=None)}, "client secret"),
        (
            {
                "oauth_client": _client_input().model_copy(
                    update={"token_url": "http://auth.example.test/token"}
                )
            },
            "token_url",
        ),
    ],
)
def test_create_refuses_incomplete_settings(
    db_session: Session,
    admin: User,
    cc_token_endpoint: FakeTokenEndpoint,
    overrides: dict[str, Any],
    message: str,
) -> None:
    with pytest.raises(OnyxError) as error:
        admin_api.create_integration(_create_request(**overrides), admin, db_session)
    db_session.rollback()

    assert error.value.error_code is OnyxErrorCode.INVALID_INPUT
    assert message in error.value.detail
    assert cc_token_endpoint.requests == []


def test_first_use_gets_one_token_for_concurrent_calls(
    db_session: Session, cc_token_endpoint: FakeTokenEndpoint
) -> None:
    integration = _stored_integration(db_session)
    cc_token_endpoint.release = threading.Event()
    tenant_id = CURRENT_TENANT_ID_CONTEXTVAR.get()
    tokens: list[str | None] = []
    errors: list[BaseException] = []

    def call() -> None:
        token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
        try:
            with get_session_with_current_tenant() as session:
                own = get_integration_by_id(integration.id, session)
                assert own is not None
                resolved = expect_resolved(resolve_connection(own, None, session))
                assert resolved.secret is not None
                tokens.append(resolved.secret.access_token)
        except BaseException as error:
            errors.append(error)
        finally:
            CURRENT_TENANT_ID_CONTEXTVAR.reset(token)

    threads = [threading.Thread(target=call) for _ in range(2)]
    for thread in threads:
        thread.start()
    assert cc_token_endpoint.entered.wait(timeout=30)
    cc_token_endpoint.release.set()
    for thread in threads:
        thread.join(timeout=60)

    assert errors == []
    assert tokens == ["minted-1", "minted-1"]
    assert len(cc_token_endpoint.requests) == 1


def test_an_expiring_token_is_replaced(
    db_session: Session, cc_token_endpoint: FakeTokenEndpoint
) -> None:
    integration = _stored_integration(db_session)
    add_connection(
        db_session,
        integration,
        None,
        ConnectionSecret(access_token="old", token_type="Bearer"),
        expires_at=_soon(),
    )

    credentials = resolve_call_credentials(integration, None, db_session)

    assert isinstance(credentials, CallCredentials)
    assert credentials.headers["Authorization"] == "Bearer minted-1"
    assert _form(cc_token_endpoint)["grant_type"] == ["client_credentials"]
    assert _organization_secret(db_session, integration.id).access_token == "minted-1"


def test_an_expired_token_at_rest_still_shows_connected(
    db_session: Session, cc_token_endpoint: FakeTokenEndpoint
) -> None:
    integration = _stored_integration(db_session)
    add_connection(
        db_session,
        integration,
        None,
        ConnectionSecret(access_token="old", token_type="Bearer"),
        expires_at=expired(),
    )

    status = integration_status(integration, None, db_session)

    assert status.state is ConnectionState.CONNECTED
    assert cc_token_endpoint.requests == []


def test_a_temporary_error_keeps_the_token_until_it_expires(
    db_session: Session, cc_token_endpoint: FakeTokenEndpoint
) -> None:
    integration = _stored_integration(db_session)
    add_connection(
        db_session,
        integration,
        None,
        ConnectionSecret(access_token="old", token_type="Bearer"),
        expires_at=_soon(),
    )
    cc_token_endpoint.status_code = 503
    cc_token_endpoint.body = {}

    resolved = expect_resolved(resolve_connection(integration, None, db_session))

    assert resolved.secret is not None and resolved.secret.access_token == "old"


def test_a_refused_client_needs_reconnect_and_stops_asking(
    db_session: Session, cc_token_endpoint: FakeTokenEndpoint
) -> None:
    integration = _stored_integration(db_session)
    cc_token_endpoint.status_code = 400
    cc_token_endpoint.body = {"error": "invalid_client"}

    first = expect_problem(resolve_connection(integration, None, db_session))
    second = expect_problem(resolve_connection(integration, None, db_session))

    assert first.code is ConnectionState.NEEDS_RECONNECT
    assert first.reason is not None and "invalid_client" in first.reason
    assert second.code is ConnectionState.NEEDS_RECONNECT
    assert len(cc_token_endpoint.requests) == 1


def test_a_new_secret_gets_a_new_token(
    db_session: Session, admin: User, cc_token_endpoint: FakeTokenEndpoint
) -> None:
    with patch(_DISCOVER, return_value=_listing()):
        detail = admin_api.create_integration(_create_request(), admin, db_session)
    cc_token_endpoint.body = {**cc_token_endpoint.body, "access_token": "minted-2"}

    admin_api.update_integration(
        detail.id,
        IntegrationUpdate(oauth_client=_client_input(secret="secret-2")),
        admin,
        db_session,
    )

    assert _form(cc_token_endpoint)["client_secret"] == ["secret-2"]
    assert _organization_secret(db_session, detail.id).access_token == "minted-2"


def test_a_save_that_sends_a_null_oauth_client_changes_nothing(
    db_session: Session, admin: User, cc_token_endpoint: FakeTokenEndpoint
) -> None:
    with patch(_DISCOVER, return_value=_listing()):
        detail = admin_api.create_integration(_create_request(), admin, db_session)
    requests = len(cc_token_endpoint.requests)

    with (
        patch(
            "onyx.integrations.service.connect_client_credentials__no_commit"
        ) as connect,
        patch("onyx.integrations.service._apply_config") as apply_config,
    ):
        admin_api.update_integration(
            detail.id, IntegrationUpdate(oauth_client=None), admin, db_session
        )

    connect.assert_not_called()
    apply_config.assert_not_called()
    assert len(cc_token_endpoint.requests) == requests


def test_a_new_client_id_needs_its_secret(
    db_session: Session, admin: User, cc_token_endpoint: FakeTokenEndpoint
) -> None:
    with patch(_DISCOVER, return_value=_listing()):
        detail = admin_api.create_integration(_create_request(), admin, db_session)
    requests_before = len(cc_token_endpoint.requests)

    with pytest.raises(OnyxError) as error:
        admin_api.update_integration(
            detail.id,
            IntegrationUpdate(
                oauth_client=_client_input(secret=None).model_copy(
                    update={"client_id": "client-2"}
                )
            ),
            admin,
            db_session,
        )
    db_session.rollback()

    assert error.value.error_code is OnyxErrorCode.INVALID_INPUT
    assert (
        error.value.detail == "Add the token URL, the client ID and the client secret."
    )
    assert len(cc_token_endpoint.requests) == requests_before


def test_a_refused_new_secret_fails_the_save(
    db_session: Session, admin: User, cc_token_endpoint: FakeTokenEndpoint
) -> None:
    with patch(_DISCOVER, return_value=_listing()):
        detail = admin_api.create_integration(_create_request(), admin, db_session)
    cc_token_endpoint.status_code = 401
    cc_token_endpoint.body = {"error": "invalid_client"}

    with pytest.raises(OnyxError) as error:
        admin_api.update_integration(
            detail.id,
            IntegrationUpdate(oauth_client=_client_input(secret="wrong")),
            admin,
            db_session,
        )
    db_session.rollback()

    assert error.value.error_code is OnyxErrorCode.INVALID_INPUT
    assert _organization_secret(db_session, detail.id).access_token == "minted-1"


def test_reconnect_gets_a_new_token(
    db_session: Session, admin: User, cc_token_endpoint: FakeTokenEndpoint
) -> None:
    with patch(_DISCOVER, return_value=_listing()):
        detail = admin_api.create_integration(_create_request(), admin, db_session)
    cc_token_endpoint.body = {**cc_token_endpoint.body, "access_token": "minted-2"}

    status = admin_api.save_organization_connection(
        detail.id, ConnectionFieldsRequest(fields={}), admin, db_session
    )

    assert status.state is ConnectionState.CONNECTED
    assert _organization_secret(db_session, detail.id).access_token == "minted-2"


def test_a_rejected_token_is_replaced_on_the_next_call(
    db_session: Session, cc_token_endpoint: FakeTokenEndpoint
) -> None:
    integration = _stored_integration(db_session)
    credentials = resolve_call_credentials(integration, None, db_session)
    assert isinstance(credentials, CallCredentials)
    db_session.commit()
    cc_token_endpoint.body = {**cc_token_endpoint.body, "access_token": "minted-2"}

    mark_credential_rejected(credentials)
    fresh = resolve_call_credentials(integration, None, db_session)

    assert isinstance(fresh, CallCredentials)
    assert fresh.headers["Authorization"] == "Bearer minted-2"
    assert len(cc_token_endpoint.requests) == 2


def _unauthorized() -> HTTPStatusError:
    request = Request("POST", SERVER_URL)
    return HTTPStatusError(
        "refused", request=request, response=Response(401, request=request)
    )


def test_a_server_that_rejects_the_new_token_does_not_block_the_save(
    db_session: Session,
    admin: User,
    cc_token_endpoint: FakeTokenEndpoint,  # noqa: ARG001
) -> None:
    """The save writes the token in its open transaction, then loads the
    tools. A 401 there must not wait on that row from another session."""
    with patch(_DISCOVER, return_value=_listing()):
        detail = admin_api.create_integration(_create_request(), admin, db_session)
    tenant_id = CURRENT_TENANT_ID_CONTEXTVAR.get()
    errors: list[BaseException] = []

    def save() -> None:
        token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
        try:
            with get_session_with_current_tenant() as session:
                own_admin = session.get(User, admin.id)
                assert own_admin is not None
                admin_api.update_integration(
                    detail.id,
                    IntegrationUpdate(
                        config=McpServerConfigInput(
                            server_url="https://other.example.test/mcp"
                        )
                    ),
                    own_admin,
                    session,
                )
        except BaseException as error:
            errors.append(error)
        finally:
            CURRENT_TENANT_ID_CONTEXTVAR.reset(token)

    with patch(_DISCOVER, side_effect=_unauthorized()):
        thread = threading.Thread(target=save, daemon=True)
        thread.start()
        thread.join(timeout=30)

    assert not thread.is_alive(), "the save waited on its own token row"
    assert errors == []
    assert list_integration_actions(detail.id, db_session) == []


def test_switching_to_client_credentials_loads_the_tools(
    db_session: Session,
    admin: User,
    cc_token_endpoint: FakeTokenEndpoint,  # noqa: ARG001
) -> None:
    with patch("onyx.integrations.service.discover_mcp_tools", return_value=_listing()):
        detail = admin_api.create_integration(
            _create_request(
                auth_mode=IntegrationAuthMode.NONE,
                auth_method=None,
                oauth_client=None,
            ),
            admin,
            db_session,
        )

    with patch(
        _DISCOVER,
        return_value=_listing(MCPLibTool(name="getSessionActivity", input_schema={})),
    ):
        admin_api.update_integration(
            detail.id,
            IntegrationUpdate(
                auth_mode=IntegrationAuthMode.SHARED,
                auth_method=IntegrationAuthMethod.CLIENT_CREDENTIALS,
                oauth_client=_client_input(),
            ),
            admin,
            db_session,
        )

    assert [a.key for a in list_integration_actions(detail.id, db_session)] == [
        "getSessionActivity"
    ]
    assert _organization_secret(db_session, detail.id).access_token == "minted-1"


def test_a_token_error_that_is_not_a_string_is_temporary(
    db_session: Session, cc_token_endpoint: FakeTokenEndpoint
) -> None:
    integration = _stored_integration(db_session)
    cc_token_endpoint.status_code = 400
    cc_token_endpoint.body = {"error": {"code": "invalid_client"}}

    problem = expect_problem(resolve_connection(integration, None, db_session))

    assert problem.code is ConnectionState.NOT_SET_UP
    assert get_connection(db_session, integration.id, None) is None
