"""The playground's caps on MCP servers and custom APIs (OpenAPI and GraphQL),
counted from real integrations."""

import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.db.engine.sql_engine import get_session_with_tenant
from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationOAuthProviderMode,
)
from onyx.db.models import User
from onyx.db.usage import count_custom_apis, count_mcp_servers
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.models import McpServerActions
from onyx.server import usage_limits
from onyx.server.features.integrations import admin_api
from onyx.server.features.integrations.models import (
    GraphQLConfigInput,
    IntegrationCreate,
    IntegrationUpdate,
    McpServerConfigInput,
    OAuthClientInput,
    OpenApiConfigInput,
)
from onyx.server.features.mcp.models import MCPToolListing
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    make_mcp_integration,
)

SDL = "type Query { ticket(id: ID!): String }"


def _spec(operation_id: str) -> dict[str, Any]:
    return {
        "openapi": "3.0.0",
        "info": {"title": "Weather", "description": "Weather", "version": "1.0"},
        "servers": [{"url": "https://weather.example.com"}],
        "paths": {
            "/forecast": {"get": {"operationId": operation_id, "summary": "Get"}}
        },
    }


@pytest.fixture
def admin(make_test_user: MakeTestUser) -> User:
    return make_test_user("integration-caps-admin", is_admin=True)


@pytest.fixture(autouse=True)
def _no_mcp_discovery() -> Iterator[None]:
    """An MCP server with no sign-in is discovered on add; nothing to reach."""
    with patch(
        "onyx.integrations.service.discover_mcp_tools",
        return_value=MCPToolListing(tools=[], instructions=None),
    ):
        yield


def _add(db_session: Session, user: User, config: Any) -> int:
    return admin_api.create_integration(
        IntegrationCreate(
            name=f"cap-{uuid4().hex[:8]}",
            auth_mode=IntegrationAuthMode.NONE,
            config=config,
        ),
        user,
        db_session,
    ).id


def _mcp() -> McpServerConfigInput:
    return McpServerConfigInput(server_url="https://mcp.example.com/mcp")


def test_counts_mcp_servers_and_custom_apis(db_session: Session, admin: User) -> None:
    """OpenAPI and GraphQL share the custom API count; a delete lowers it."""
    mcp_before = count_mcp_servers(db_session)
    apis_before = count_custom_apis(db_session)

    _add(db_session, admin, _mcp())
    openapi = _add(
        db_session,
        admin,
        OpenApiConfigInput(openapi_document=json.dumps(_spec("get_forecast"))),
    )
    _add(
        db_session,
        admin,
        GraphQLConfigInput(
            endpoint_url="https://tickets.example.com/graphql", graphql_schema=SDL
        ),
    )

    assert count_mcp_servers(db_session) == mcp_before + 1
    assert count_custom_apis(db_session) == apis_before + 2

    admin_api.delete_integration(openapi, admin, db_session)
    assert count_custom_apis(db_session) == apis_before + 1


@pytest.fixture
def at_cap() -> Iterator[MagicMock]:
    """The playground's checks, with the cap set by the test."""
    with (
        patch.object(usage_limits, "IS_PLAYGROUND", True),
        patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
        patch.object(usage_limits, "tenant_limit_override_fn") as cap,
        patch.object(usage_limits, "mt_cloud_telemetry"),
        patch.object(usage_limits, "get_cache_backend", return_value=MagicMock()),
    ):
        yield cap


def test_the_one_past_the_cap_is_refused_and_not_saved(
    db_session: Session, admin: User, at_cap: MagicMock
) -> None:
    at_cap.return_value = count_mcp_servers(db_session)

    with pytest.raises(OnyxError) as raised:
        _add(db_session, admin, _mcp())

    assert raised.value.error_code == OnyxErrorCode.RATE_LIMITED
    db_session.rollback()
    assert count_mcp_servers(db_session) == at_cap.return_value


def test_the_cap_holds_when_two_admins_add_at_once(
    db_session: Session, admin: User, at_cap: MagicMock
) -> None:
    """Two adds racing for the last place: the integration lock makes the
    second count after the first committed, so exactly one is added."""
    at_cap.return_value = count_mcp_servers(db_session) + 1
    added: list[int] = []

    def add() -> str:
        with get_session_with_tenant(
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
        ) as session:
            user = session.get_one(User, admin.id)
            try:
                added.append(_add(session, user, _mcp()))
            except OnyxError:
                return "refused"
            return "added"

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(add), pool.submit(add)]
            outcomes = [future.result() for future in futures]
        assert sorted(outcomes) == ["added", "refused"]
        assert count_mcp_servers(db_session) == at_cap.return_value
    finally:
        delete_integrations(db_session, added)


def test_the_cap_is_checked_after_the_server_is_reached(
    db_session: Session, admin: User
) -> None:
    """A server Onyx signs in to by itself is reached while it is added. The
    cap's lock is taken after that, so a slow server holds no other add."""
    events: list[str] = []
    with (
        patch(
            "onyx.integrations.service.connect_client_credentials__no_commit",
            side_effect=lambda *_: events.append("token"),
        ),
        patch(
            "onyx.integrations.service.fetch_mcp_actions",
            side_effect=lambda *_: (
                events.append("actions")
                or McpServerActions(actions=[], instructions=None, listed_server_ids=[])
            ),
        ),
        patch(
            "onyx.integrations.service.check_integration_cap",
            side_effect=lambda *_: events.append("cap"),
        ),
    ):
        integration = admin_api.create_integration(
            IntegrationCreate(
                name=f"cap-{uuid4().hex[:8]}",
                auth_mode=IntegrationAuthMode.SHARED,
                auth_method=IntegrationAuthMethod.CLIENT_CREDENTIALS,
                oauth_client=OAuthClientInput(
                    provider_mode=IntegrationOAuthProviderMode.MANUAL,
                    token_url="https://auth.example.com/token",
                    client_id="client-1",
                    client_secret="secret-1",
                ),
                config=_mcp(),
            ),
            admin,
            db_session,
        )
    try:
        assert events == ["token", "actions", "cap"]
    finally:
        delete_integrations(db_session, [integration.id])


def test_catalog_integrations_leave_the_cap_to_the_tenants_own_servers(
    db_session: Session, admin: User, at_cap: MagicMock
) -> None:
    """Integrations whose servers are catalog products do not count, so the
    tenant still adds as many MCP servers of its own as the cap allows."""
    at_cap.return_value = count_mcp_servers(db_session) + 5
    from_catalog: list[int] = []
    added: list[int] = []
    try:
        for url in (
            "https://gmailmcp.googleapis.com/mcp/v1",
            "https://mcp.linear.app/mcp",
            "https://mcp.notion.com/mcp",
        ):
            integration, _ = make_mcp_integration(db_session, server_url=url)
            from_catalog.append(integration.id)
        db_session.commit()

        added.extend(_add(db_session, admin, _mcp()) for _ in range(5))
    finally:
        db_session.rollback()
        delete_integrations(db_session, [*from_catalog, *added])


def test_a_catalog_integration_moved_to_its_own_server_counts_toward_the_cap(
    db_session: Session, admin: User, at_cap: MagicMock
) -> None:
    """An integration whose server is a catalog product does not count. When
    an update moves it to a server that is no catalog product, it counts, so
    the update is refused at the cap."""
    integration, _ = make_mcp_integration(
        db_session, server_url="https://mcp.linear.app/mcp"
    )
    integration_id = integration.id
    try:
        at_cap.return_value = count_mcp_servers(db_session)

        with pytest.raises(OnyxError) as raised:
            admin_api.update_integration(
                integration_id,
                IntegrationUpdate(config=_mcp()),
                admin,
                db_session,
            )

        assert raised.value.error_code == OnyxErrorCode.RATE_LIMITED
    finally:
        db_session.rollback()
        delete_integrations(db_session, [integration_id])
