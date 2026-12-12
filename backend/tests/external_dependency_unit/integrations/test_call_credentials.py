"""The credential of an MCP call that runs after chat tool construction, and
the Needs reconnect mark when the service rejects an API key."""

import asyncio
from collections.abc import Generator
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolInvocation
from onyx.db.enums import (
    ExternalAppType,
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationConnectionStatus,
    MCPTransport,
    PluginInstallationPolicy,
)
from onyx.db.integration import list_mcp_servers
from onyx.db.integration_connection import get_connection_by_id
from onyx.db.models import Integration, MCPServer, User
from onyx.integrations.call_credentials import (
    mark_credential_rejected,
    mcp_oauth_provider,
    resolve_call_credentials,
    resolve_fresh_call_credentials,
)
from onyx.integrations.connection_models import (
    ConnectionSecret,
    ConnectionState,
    access_token_fingerprint,
)
from onyx.integrations.connections import ConnectionProblem
from onyx.integrations.github_auth import github_authorization_for
from onyx.integrations.models import CallCredentials
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import ToolResult
from onyx.server.features.mcp.models import MCPCallResult
from onyx.server.features.mcp.oauth import (
    IntegrationTokenStorage,
    MCPReauthenticationRequired,
)
from onyx.tools.models import ToolContext
from onyx.tools.tool_implementations.mcp.mcp_tool import MCPTool
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    give_access,
    make_app_integration,
    make_mcp_integration,
)
from tests.external_dependency_unit.integrations.conftest import add_connection

SERVER_URL = "https://mcp.example.com/mcp"


@pytest.fixture
def integration(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[Integration, None, None]:
    integration, _ = make_mcp_integration(
        db_session,
        server_url=SERVER_URL,
        name="keys",
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"Authorization": "Bearer {api_key}"},
    )
    give_access(db_session, [integration])
    try:
        yield integration
    finally:
        delete_integrations(db_session, [integration.id])


def _credentials(
    db_session: Session, integration: Integration, user: User
) -> CallCredentials:
    credentials = resolve_call_credentials(integration, user, db_session)
    if isinstance(credentials, ConnectionProblem):
        pytest.fail(f"expected credentials, got {credentials}")
    return credentials


def _status(db_session: Session, connection_id: int) -> IntegrationConnectionStatus:
    db_session.expire_all()
    connection = get_connection_by_id(db_session, connection_id)
    assert connection is not None
    return connection.status


def test_a_rejected_key_needs_reconnect_but_its_replacement_stays(
    db_session: Session, integration: Integration, make_test_user: MakeTestUser
) -> None:
    rejected = make_test_user("rejected_key")
    replaced = make_test_user("replaced_key")
    for user in (rejected, replaced):
        add_connection(
            db_session, integration, user.id, ConnectionSecret(fields={"api_key": "a"})
        )
    rejected_call = _credentials(db_session, integration, rejected)
    replaced_call = _credentials(db_session, integration, replaced)
    replacement = add_connection(
        db_session, integration, replaced.id, ConnectionSecret(fields={"api_key": "b"})
    )

    mark_credential_rejected(rejected_call)
    mark_credential_rejected(replaced_call)

    assert rejected_call.connection_id is not None
    assert (
        _status(db_session, rejected_call.connection_id)
        is IntegrationConnectionStatus.NEEDS_RECONNECT
    )
    assert replaced_call.connection_id == replacement.id
    assert _status(db_session, replacement.id) is IntegrationConnectionStatus.CONNECTED


def test_a_rejected_oauth_token_needs_reconnect(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    integration, _ = make_mcp_integration(
        db_session,
        server_url=SERVER_URL,
        name="tokens",
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
        header_template={"Authorization": "Bearer {access_token}"},
    )
    try:
        user = make_test_user("rejected_token")
        add_connection(
            db_session, integration, user.id, ConnectionSecret(access_token="t")
        )
        call = _credentials(db_session, integration, user)

        mark_credential_rejected(call)

        assert call.connection_id is not None
        assert (
            _status(db_session, call.connection_id)
            is IntegrationConnectionStatus.NEEDS_RECONNECT
        )
    finally:
        delete_integrations(db_session, [integration.id])


def test_a_call_that_resolves_again_reads_the_current_rows(
    db_session: Session, integration: Integration, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("fresh_call")
    add_connection(
        db_session, integration, user.id, ConnectionSecret(fields={"api_key": "a"})
    )

    call = _credentials(db_session, integration, user)

    fresh = resolve_fresh_call_credentials(call, user.id)
    delete_integrations(db_session, [integration.id])
    deleted = resolve_fresh_call_credentials(call, user.id)

    assert not isinstance(fresh, ConnectionProblem)
    assert fresh.headers == {"Authorization": "Bearer a"}
    assert isinstance(deleted, ConnectionProblem)
    assert deleted.code is ConnectionState.NOT_SET_UP


@pytest.mark.parametrize("change", ["off", "moved"])
def test_a_tool_whose_server_turned_off_or_moved_sends_nothing(
    db_session: Session,
    integration: Integration,
    make_test_user: MakeTestUser,
    change: str,
) -> None:
    """An API key tool sends its construction credential without resolving
    it again; a server that is on at the same URL does not stand in for the
    tool's own server."""
    user = make_test_user(f"server_{change}")
    add_connection(
        db_session, integration, user.id, ConnectionSecret(fields={"api_key": "a"})
    )
    (server,) = list_mcp_servers(integration.id, db_session)
    db_session.add(
        MCPServer(
            integration_id=integration.id,
            owner="admin@example.com",
            name=f"sibling-{change}",
            server_url=SERVER_URL,
            transport=MCPTransport.STREAMABLE_HTTP,
        )
    )
    db_session.commit()
    tool = MCPTool(
        integration_id=integration.id,
        integration_name=integration.name,
        namespace_description=None,
        server_name=integration.name,
        server_url=SERVER_URL,
        transport=MCPTransport.STREAMABLE_HTTP,
        action_id=1,
        tool_name="hello",
        tool_description="hello",
        tool_definition={},
        acting_user_id=user.id,
        credentials=_credentials(db_session, integration, user),
        mcp_server_id=server.id,
    )
    invocation = ToolInvocation(
        call_id="call",
        arguments={},
        cancellation=CancellationSignal(),
        update=lambda _: None,
    )

    with patch(
        "onyx.tools.tool_implementations.mcp.mcp_tool.call_mcp_tool",
        return_value=MCPCallResult(content=[], is_error=False),
    ) as send:
        first = tool.run(invocation, ToolContext())
        if change == "off":
            server.enabled = False
        else:
            server.server_url = "https://mcp.example.com/other"
        db_session.commit()
        second = tool.run(invocation, ToolContext())

    assert isinstance(first, ToolResult) and not first.is_error
    assert send.call_count == 1
    assert isinstance(second, ToolResult) and second.is_error
    assert "settings changed during this chat" in second.text


def test_a_call_after_an_admin_turns_the_integration_off_does_not_resolve(
    db_session: Session, integration: Integration, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("turned_off")
    add_connection(
        db_session, integration, user.id, ConnectionSecret(fields={"api_key": "a"})
    )
    call = _credentials(db_session, integration, user)

    integration.installation_policy = PluginInstallationPolicy.NOT_AVAILABLE
    db_session.commit()
    off = resolve_fresh_call_credentials(call, user.id)

    assert isinstance(off, ConnectionProblem)
    assert off.code is ConnectionState.NOT_SET_UP


def test_a_call_with_no_user_after_the_company_setting_turns_off_does_not_resolve(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> None:
    integration, _ = make_mcp_integration(
        db_session, server_url=SERVER_URL, name="no_user"
    )
    try:
        give_access(db_session, [integration])
        call = resolve_call_credentials(integration, None, db_session)
        assert not isinstance(call, ConnectionProblem)
        on = resolve_fresh_call_credentials(call, None)

        integration.installation_policy = PluginInstallationPolicy.NOT_AVAILABLE
        db_session.commit()
        off = resolve_fresh_call_credentials(call, None)

        assert not isinstance(on, ConnectionProblem)
        assert isinstance(off, ConnectionProblem)
        assert off.code is ConnectionState.NOT_SET_UP
    finally:
        delete_integrations(db_session, [integration.id])


def test_the_github_credential_goes_only_to_users_with_access(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    make_test_user: MakeTestUser,
) -> None:
    integration, _ = make_app_integration(
        db_session,
        app_type=ExternalAppType.GITHUB,
        auth_mode=IntegrationAuthMode.SHARED,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"Authorization": "token {api_key}"},
    )
    try:
        user = make_test_user("github_access")
        add_connection(
            db_session, integration, None, ConnectionSecret(fields={"api_key": "org"})
        )

        off = github_authorization_for(user.id, db_session)
        give_access(db_session, [integration])
        on = github_authorization_for(user.id, db_session)

        assert off is None
        assert on == "token org"
    finally:
        delete_integrations(db_session, [integration.id])


def test_a_token_resolved_again_after_an_endpoint_change_is_not_sent(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    integration, server = make_mcp_integration(
        db_session,
        server_url=SERVER_URL,
        name="moved",
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
        header_template={"Authorization": "Bearer {access_token}"},
    )
    give_access(db_session, [integration])
    try:
        user = make_test_user("moved_endpoint")
        add_connection(
            db_session, integration, user.id, ConnectionSecret(access_token="old")
        )
        call = _credentials(db_session, integration, user)
        add_connection(
            db_session, integration, user.id, ConnectionSecret(access_token="renewed")
        )
        renewed = resolve_fresh_call_credentials(call, user.id)

        server.server_url = "https://other.example.com/mcp"
        add_connection(
            db_session, integration, user.id, ConnectionSecret(access_token="new")
        )
        moved = resolve_fresh_call_credentials(call, user.id)

        assert not isinstance(renewed, ConnectionProblem)
        assert renewed.headers == {"Authorization": "Bearer renewed"}
        assert isinstance(moved, ConnectionProblem)
    finally:
        delete_integrations(db_session, [integration.id])


def test_a_stored_token_read_after_an_endpoint_change_is_not_sent(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    integration, server = make_mcp_integration(
        db_session,
        server_url=SERVER_URL,
        name="moved_storage",
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
        header_template={"Authorization": "Bearer {access_token}"},
    )
    try:
        user = make_test_user("moved_storage")
        add_connection(
            db_session, integration, user.id, ConnectionSecret(access_token="old")
        )
        with patch(
            "onyx.integrations.call_credentials.make_integration_oauth_provider",
            lambda _server, storage: storage,
        ):
            storage = mcp_oauth_provider(
                MagicMock(), _credentials(db_session, integration, user)
            )
        assert isinstance(storage, IntegrationTokenStorage)
        add_connection(
            db_session, integration, user.id, ConnectionSecret(access_token="renewed")
        )
        renewed = asyncio.run(storage.get_tokens())

        server.server_url = "https://other.example.com/mcp"
        add_connection(
            db_session, integration, user.id, ConnectionSecret(access_token="new")
        )

        assert renewed is not None
        assert renewed.access_token == "renewed"
        with pytest.raises(MCPReauthenticationRequired):
            asyncio.run(storage.get_tokens())
    finally:
        delete_integrations(db_session, [integration.id])


def test_a_rejected_renewed_token_needs_reconnect_but_a_new_grant_stays(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    """The MCP SDK can renew the token during the call, so the server can
    reject a token that the call credentials do not hold."""
    integration, _ = make_mcp_integration(
        db_session,
        server_url=SERVER_URL,
        name="renewed_tokens",
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
        header_template={"Authorization": "Bearer {access_token}"},
    )
    try:
        renewed = make_test_user("renewed_token")
        regranted = make_test_user("regranted_token")
        calls: list[CallCredentials] = []
        for user in (renewed, regranted):
            add_connection(
                db_session, integration, user.id, ConnectionSecret(access_token="old")
            )
            calls.append(_credentials(db_session, integration, user))
            add_connection(
                db_session, integration, user.id, ConnectionSecret(access_token="new")
            )
        # The user signs in again before the rejection is recorded.
        add_connection(
            db_session, integration, regranted.id, ConnectionSecret(access_token="b")
        )

        for call in calls:
            mark_credential_rejected(
                call, rejected_token_fingerprint=access_token_fingerprint("new")
            )

        renewed_call, regranted_call = calls
        assert renewed_call.connection_id is not None
        assert regranted_call.connection_id is not None
        assert (
            _status(db_session, renewed_call.connection_id)
            is IntegrationConnectionStatus.NEEDS_RECONNECT
        )
        assert (
            _status(db_session, regranted_call.connection_id)
            is IntegrationConnectionStatus.CONNECTED
        )
    finally:
        delete_integrations(db_session, [integration.id])
