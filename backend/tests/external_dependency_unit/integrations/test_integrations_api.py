"""The integration API, called through its route functions against the
database: create of each kind, the permission rules, sign-in changes, the
actions, the member choices, the agent integrations and the public tool aliases."""

import json
import logging
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from httpx2 import ConnectError, HTTPStatusError, Request, Response
from mcp import MCPError
from mcp.types import Tool as MCPLibTool
from mcp.types import ToolAnnotations
from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from onyx.cache.factory import get_cache_backend
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    IntegrationActionPolicyValue,
    IntegrationActionSource,
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationConnectionStatus,
    IntegrationKind,
    IntegrationOAuthProviderMode,
    LinkValue,
    PluginInstallationPolicy,
)
from onyx.db.integration import (
    get_api_app_for_integration,
    get_integration_by_kind_row,
    get_openapi_tool_for_integration,
    list_integration_actions,
    list_mcp_servers,
)
from onyx.db.integration_access import load_integration_user_grants
from onyx.db.integration_connection import get_connection, get_oauth_client
from onyx.db.integration_policy import list_persona_link_settings
from onyx.db.models import (
    ApiApp,
    Integration,
    Integration__User,
    IntegrationConnection,
    IntegrationOAuthClient,
    Marketplace,
    MCPServer,
    Persona,
    Plugin,
    Tool,
    User,
)
from onyx.db.persona import upsert_persona
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations import service
from onyx.integrations.connection_models import (
    ConnectionSecret,
    ConnectionState,
    read_connection_secret,
)
from onyx.integrations.connections import (
    connect_with_fields__no_commit,
    integration_status,
)
from onyx.integrations.integration_catalog import CATALOG
from onyx.integrations.models import (
    OTHER_REQUEST_ACTION_KEY,
    ActionSettings,
    EffectivePolicy,
    IntegrationActionSpec,
    McpServerActions,
    PersonaIntegrationLink,
)
from onyx.integrations.oauth import start_integration_oauth
from onyx.integrations.plugin_needs import member_need_views, need_counts
from onyx.integrations.service import (
    check_chat_can_use,
    list_member_integrations,
    load_unloaded_mcp_actions,
)
from onyx.server.features.integrations import admin_api, api
from onyx.server.features.integrations.models import (
    ActionGrantsUpdate,
    AdminIntegrationDetail,
    ConnectionFieldsRequest,
    CredentialField,
    GraphQLConfigInput,
    IntegrationActionsUpdate,
    IntegrationAvailability,
    IntegrationAvailabilityUpdate,
    IntegrationCreate,
    IntegrationShape,
    IntegrationStateReason,
    IntegrationUpdate,
    McpServerConfigInput,
    MemberIntegration,
    MemberIntegrationState,
    OAuthClientInput,
    OpenApiConfigInput,
)
from onyx.server.features.mcp.client import MCPToolListIncomplete
from onyx.server.features.mcp.models import MCPToolListing
from onyx.server.features.mcp.oauth import MCPReauthenticationRequired
from onyx.server.features.persona import api as persona_api
from onyx.server.features.tool import api as tool_api
from onyx.server.features.tool.models import (
    CustomToolCreate,
    CustomToolUpdate,
    Header,
    ToolUserPreferences,
)
from onyx.skills.models import PluginNeed
from onyx.utils.encryption import mask_string
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    give_access,
    make_mcp_integration,
    stored_action_id,
)
from tests.external_dependency_unit.permission_grants import manage_default_groups

OPENAPI_SPEC: dict[str, Any] = {
    "openapi": "3.0.0",
    "info": {"title": "Weather", "description": "Weather", "version": "1.0"},
    "servers": [{"url": "https://weather.example.com"}],
    "paths": {
        "/forecast": {
            "get": {"operationId": "get_forecast", "summary": "Get the forecast"},
            "post": {"operationId": "set_alert", "summary": "Set an alert"},
        }
    },
}


class Created:
    def __init__(self) -> None:
        self.ids: list[int] = []

    def add(self, integration_id: int) -> int:
        self.ids.append(integration_id)
        return integration_id


def _server_ids(db_session: Session, integration_id: int) -> list[int]:
    """The MCP servers of the integration, which a listing answered for."""
    return [server.id for server in list_mcp_servers(integration_id, db_session)]


@pytest.fixture
def admin(make_test_user: MakeTestUser) -> User:
    return make_test_user("u6-admin", is_admin=True)


@pytest.fixture
def scoped(make_test_user: MakeTestUser, db_session: Session) -> User:
    user = make_test_user("u6-scoped")
    manage_default_groups(db_session, user)
    db_session.commit()
    return user


@pytest.fixture
def member(make_test_user: MakeTestUser) -> User:
    return make_test_user("u6-member")


@pytest.fixture
def created(
    db_session: Session,
    admin: User,  # noqa: ARG001
    scoped: User,  # noqa: ARG001
    member: User,  # noqa: ARG001
) -> Generator[Created, None, None]:
    """Integrations a test makes; deleted before the users."""
    tracker = Created()
    try:
        yield tracker
    finally:
        delete_integrations(db_session, tracker.ids)


def _openapi_create(
    *, state: IntegrationAvailability | None = None, name: str | None = None
) -> IntegrationCreate:
    return IntegrationCreate(
        state=state,
        name=name or f"weather-{uuid4().hex[:8]}",
        description="Forecasts",
        auth_mode=IntegrationAuthMode.SHARED,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"X-Api-Key": "{api_key}"},
        config=OpenApiConfigInput(openapi_document=json.dumps(OPENAPI_SPEC)),
    )


def _plugin_rows(db_session: Session) -> tuple[int, int]:
    """The count of plugins and of marketplaces."""
    return (
        db_session.scalar(select(func.count()).select_from(Plugin)) or 0,
        db_session.scalar(select(func.count()).select_from(Marketplace)) or 0,
    )


def _make_available(db_session: Session, integration_id: int) -> None:
    """Make the integration Available to the organization."""
    integration = db_session.get(Integration, integration_id)
    assert integration is not None
    integration.installation_policy = PluginInstallationPolicy.AVAILABLE
    db_session.commit()


def test_create_openapi_makes_integration_tool_and_actions_and_no_plugin(
    db_session: Session, admin: User, created: Created
) -> None:
    plugin_rows = _plugin_rows(db_session)
    detail = admin_api.create_integration(_openapi_create(), admin, db_session)
    created.add(detail.id)

    assert detail.kind is IntegrationKind.API
    assert detail.shape is IntegrationShape.OPENAPI
    assert detail.credential_fields[0].key == "api_key"
    assert detail.setup_reason is not None
    assert detail.can_manage is True
    tool = get_openapi_tool_for_integration(detail.id, db_session)
    assert tool is not None and tool.openapi_schema == OPENAPI_SPEC
    assert _plugin_rows(db_session) == plugin_rows
    assert detail.state is IntegrationAvailability.AVAILABLE
    actions = {
        action.key: action for action in list_integration_actions(detail.id, db_session)
    }
    assert set(actions) == {"get_forecast", "set_alert", OTHER_REQUEST_ACTION_KEY}
    assert detail.action_count == 3


def test_a_scoped_managers_integration_starts_off_and_given_to_it(
    db_session: Session, scoped: User, created: Created
) -> None:
    detail = admin_api.create_integration(_openapi_create(), scoped, db_session)
    created.add(detail.id)

    assert detail.state is IntegrationAvailability.OFF
    # The creator has access as its owner, with no grant.
    assert detail.user_grants == []
    view = api.get_integration_for_member(detail.id, scoped, db_session)
    assert view.access.user_enabled is True
    with pytest.raises(OnyxError):
        admin_api.create_integration(
            _openapi_create(state=IntegrationAvailability.AVAILABLE),
            scoped,
            db_session,
        )


def test_a_header_change_keeps_the_stored_credential_fields(
    db_session: Session, admin: User, created: Created
) -> None:
    detail = admin_api.create_integration(_openapi_create(), admin, db_session)
    created.add(detail.id)
    admin_api.update_integration(
        detail.id,
        IntegrationUpdate(
            credential_fields=[
                CredentialField(key="api_key", label="Weather key", secret=False)
            ]
        ),
        admin,
        db_session,
    )

    updated = admin_api.update_integration(
        detail.id,
        IntegrationUpdate(
            header_template={
                "X-Api-Key": "{api_key}",
                "X-Region": "{region}",
                "X-Team": "blue",
            }
        ),
        admin,
        db_session,
    )

    assert [
        (field.key, field.label, field.secret) for field in updated.credential_fields
    ] == [("api_key", "Weather key", False), ("region", "Region", True)]


def test_a_spec_with_no_server_url_does_not_break_the_admin_list(
    db_session: Session, admin: User, created: Created
) -> None:
    detail = admin_api.create_integration(_openapi_create(), admin, db_session)
    created.add(detail.id)
    api_app = get_api_app_for_integration(detail.id, db_session)
    assert api_app is not None
    api_app.openapi_document = json.dumps({**OPENAPI_SPEC, "servers": []})
    api_app.base_url = ""
    db_session.commit()

    listed = admin_api.list_integrations_admin(admin, db_session)

    assert detail.id in {view.id for view in listed}


def test_create_mcp_discovers_tools_of_a_public_server(
    db_session: Session, scoped: User, created: Created
) -> None:
    def discover(*_args: Any, **_kwargs: Any) -> MCPToolListing:
        assert (
            db_session.scalar(
                select(MCPServer.id).where(
                    MCPServer.server_url == "https://mcp.example.com/mcp"
                )
            )
            is None
        )
        return MCPToolListing(
            tools=[
                MCPLibTool(
                    name="search",
                    input_schema={"type": "object"},
                    annotations=ToolAnnotations(read_only_hint=True),
                )
            ],
            instructions=None,
        )

    plugin_rows = _plugin_rows(db_session)
    with patch(
        "onyx.integrations.service.discover_mcp_tools", side_effect=discover
    ) as fetch:
        detail = admin_api.create_integration(
            IntegrationCreate(
                name=f"mcp-{uuid4().hex[:8]}",
                auth_mode=IntegrationAuthMode.NONE,
                config=McpServerConfigInput(server_url="https://mcp.example.com/mcp"),
            ),
            scoped,
            db_session,
        )
    created.add(detail.id)
    fetch.assert_called_once()
    assert detail.kind is IntegrationKind.MCP
    server = list_mcp_servers(detail.id, db_session)[0]
    assert server is not None and server.server_url == "https://mcp.example.com/mcp"
    assert [a.key for a in list_integration_actions(detail.id, db_session)] == [
        "search"
    ]
    assert _plugin_rows(db_session) == plugin_rows
    integration = db_session.get(Integration, detail.id)
    assert integration is not None
    assert integration.owner_user_id == scoped.id
    assert integration.installation_policy is PluginInstallationPolicy.NOT_AVAILABLE
    assert server is not None
    assert (
        db_session.scalar(select(Tool.id).where(Tool.mcp_server_id == server.id))
        is None
    )


_INSTRUCTIONS = "\n  Answers questions about repositories.  \nUse search first."


@pytest.mark.parametrize(
    ("description", "instructions", "expected"),
    [
        (None, _INSTRUCTIONS, "Answers questions about repositories."),
        ("Ours.", _INSTRUCTIONS, "Ours."),
        # The description is plain text, so Markdown markers go.
        (
            None,
            "# Everything Server – **Server** Instructions\nUse `echo`.",
            "Everything Server – Server Instructions",
        ),
    ],
)
def test_server_instructions_fill_only_an_empty_description(
    db_session: Session,
    scoped: User,
    created: Created,
    description: str | None,
    instructions: str,
    expected: str,
) -> None:
    listing = MCPToolListing(
        tools=[MCPLibTool(name="search", input_schema={"type": "object"})],
        instructions=instructions,
    )
    with patch("onyx.integrations.service.discover_mcp_tools", return_value=listing):
        detail = admin_api.create_integration(
            IntegrationCreate(
                name=f"mcp-{uuid4().hex[:8]}",
                description=description,
                auth_mode=IntegrationAuthMode.NONE,
                config=McpServerConfigInput(server_url="https://mcp.example.com/mcp"),
            ),
            scoped,
            db_session,
        )
    created.add(detail.id)

    integration = db_session.get(Integration, detail.id)
    assert integration is not None
    assert integration.description == expected


def test_the_chat_refresh_does_not_fill_the_description(
    db_session: Session, scoped: User, created: Created
) -> None:
    with patch(
        "onyx.integrations.service.discover_mcp_tools",
        return_value=MCPToolListing(tools=[], instructions=None),
    ):
        detail = admin_api.create_integration(
            IntegrationCreate(
                name=f"mcp-{uuid4().hex[:8]}",
                auth_mode=IntegrationAuthMode.NONE,
                config=McpServerConfigInput(server_url="https://mcp.example.com/mcp"),
            ),
            scoped,
            db_session,
        )
    created.add(detail.id)
    integration = db_session.get(Integration, detail.id)
    assert integration is not None and integration.description is None

    listing = McpServerActions(
        actions=[],
        instructions="Answers questions about my account.",
        listed_server_ids=_server_ids(db_session, integration.id),
    )
    with patch(
        "onyx.integrations.service.prepare_mcp_actions_fetch",
        return_value=lambda: listing,
    ):
        service._refresh_mcp_actions(integration.id, "token")

    db_session.refresh(integration)
    assert integration.description is None


def _described_spec(
    key: str, description: str, mcp_server_id: int
) -> IntegrationActionSpec:
    return IntegrationActionSpec(
        key=key,
        source=IntegrationActionSource.MCP,
        display_name=key,
        description=description,
        read_only=None,
        default_policy=IntegrationActionPolicyValue.ASK,
        mcp_server_id=mcp_server_id,
    )


@pytest.mark.parametrize(
    ("auth_mode", "expected_keys", "expected_description"),
    [
        # One member's credential must not change what other members see:
        # no new tools, and no descriptions about that member's account.
        (IntegrationAuthMode.INDIVIDUAL, ["saved"], "The saved tool."),
        (IntegrationAuthMode.SHARED, ["member_only", "saved"], "New description."),
        (IntegrationAuthMode.NONE, ["member_only", "saved"], "New description."),
    ],
)
def test_the_chat_refresh_changes_tools_only_from_a_shared_connection(
    db_session: Session,
    created: Created,
    auth_mode: IntegrationAuthMode,
    expected_keys: list[str],
    expected_description: str,
) -> None:
    integration, _ = make_mcp_integration(
        db_session, tools=("saved",), auth_mode=auth_mode
    )
    created.add(integration.id)
    [server_id] = _server_ids(db_session, integration.id)
    listing = McpServerActions(
        actions=[
            _described_spec("saved", "New description.", server_id),
            _described_spec(
                "member_only", "Only this member's account has it.", server_id
            ),
        ],
        instructions=None,
        listed_server_ids=[server_id],
    )
    with patch(
        "onyx.integrations.service.prepare_mcp_actions_fetch",
        return_value=lambda: listing,
    ):
        service._refresh_mcp_actions(integration.id, "token")

    db_session.expire_all()
    actions = {
        action.key: action
        for action in list_integration_actions(integration.id, db_session)
    }
    assert sorted(actions) == expected_keys
    assert actions["saved"].description == expected_description
    assert {action.mcp_server_id for action in actions.values()} == {server_id}


@pytest.mark.parametrize(
    ("header_template", "discovers"),
    [
        # A shared server whose headers need no member's value is refreshed.
        (None, True),
        # A header that needs the chatting member's email would put that
        # member's view of the server into the catalog that every member reads.
        ({"X-User": "{user_email}"}, False),
    ],
)
def test_the_chat_refresh_sends_no_member_values(
    db_session: Session,
    created: Created,
    header_template: dict[str, str] | None,
    discovers: bool,
    request: pytest.FixtureRequest,
) -> None:
    integration, _ = make_mcp_integration(
        db_session, tools=("saved",), header_template=header_template
    )
    created.add(integration.id)
    # Integration IDs repeat across test databases, but the cache does not.
    key = f"{service._MCP_ACTIONS_REFRESH_KEY_PREFIX}{integration.id}"
    get_cache_backend().delete(key)
    request.addfinalizer(lambda: get_cache_backend().delete(key))
    discover = MagicMock(return_value=MCPToolListing(tools=[], instructions=None))
    with (
        patch(
            "onyx.integrations.service.start_thread_with_context",
            side_effect=lambda target, args, **_: target(*args),
        ),
        patch("onyx.integrations.kinds.mcp_server.discover_mcp_tools", discover),
    ):
        service.refresh_mcp_actions_in_background(integration.id)

    assert discover.called is discovers
    for call in discover.call_args_list:
        assert "X-User" not in (call.args[1] or {})


def test_the_chat_refresh_holds_no_session_while_the_server_answers(
    db_session: Session, created: Created
) -> None:
    integration, _ = make_mcp_integration(db_session, tools=("saved",))
    created.add(integration.id)
    open_sessions: list[Session] = []

    @contextmanager
    def tracked_session() -> Generator[Session, None, None]:
        with get_session_with_current_tenant() as session:
            open_sessions.append(session)
            try:
                yield session
            finally:
                open_sessions.remove(session)

    def discover(*_args: Any, **_kwargs: Any) -> MCPToolListing:
        assert open_sessions == []
        return MCPToolListing(
            tools=[MCPLibTool(name="added", input_schema={"type": "object"})],
            instructions=None,
        )

    with (
        patch(
            "onyx.integrations.service.get_session_with_current_tenant",
            tracked_session,
        ),
        patch("onyx.integrations.kinds.mcp_server.discover_mcp_tools", discover),
    ):
        service._refresh_mcp_actions(integration.id, "token")

    db_session.expire_all()
    assert sorted(
        action.key for action in list_integration_actions(integration.id, db_session)
    ) == ["added", "saved"]


@pytest.mark.parametrize(
    ("status", "detail"),
    [(429, "is limiting requests"), (500, "Could not reach")],
)
def test_the_chat_refresh_logs_a_failed_server_as_one_warning(
    db_session: Session,
    created: Created,
    caplog: pytest.LogCaptureFixture,
    status: int,
    detail: str,
) -> None:
    integration, _ = make_mcp_integration(db_session, tools=("saved",))
    created.add(integration.id)
    request = Request("POST", "https://mcp.example.test/mcp")
    error = HTTPStatusError(
        "failed", request=request, response=Response(status, request=request)
    )

    with (
        patch(
            "onyx.integrations.kinds.mcp_server.discover_mcp_tools", side_effect=error
        ),
        caplog.at_level(logging.INFO),
    ):
        service._refresh_mcp_actions(integration.id, "token")

    records = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert [(r.levelno, r.exc_info) for r in records] == [(logging.WARNING, None)]
    assert detail in records[0].getMessage()


def test_create_mcp_saves_nothing_when_discovery_fails(
    db_session: Session, admin: User
) -> None:
    name = f"mcp-down-{uuid4().hex[:8]}"
    with (
        patch(
            "onyx.integrations.service.discover_mcp_tools",
            side_effect=ConnectError("down"),
        ),
        pytest.raises(OnyxError) as error,
    ):
        admin_api.create_integration(
            IntegrationCreate(
                name=name,
                auth_mode=IntegrationAuthMode.NONE,
                config=McpServerConfigInput(server_url="https://mcp.example.com/mcp"),
            ),
            admin,
            db_session,
        )
    assert error.value.error_code is OnyxErrorCode.BAD_GATEWAY
    db_session.rollback()
    assert (
        db_session.scalar(select(Integration.id).where(Integration.name == name))
        is None
    )
    assert db_session.scalar(select(MCPServer.id).where(MCPServer.name == name)) is None


def test_create_rolls_back_when_a_step_fails(db_session: Session, admin: User) -> None:
    name = f"rollback-{uuid4().hex[:8]}"
    with (
        patch(
            "onyx.integrations.service.sync_integration_actions__no_commit",
            side_effect=RuntimeError("boom"),
        ),
        pytest.raises(RuntimeError),
    ):
        admin_api.create_integration(_openapi_create(name=name), admin, db_session)
    db_session.rollback()
    assert (
        db_session.scalar(select(Integration.id).where(Integration.name == name))
        is None
    )
    assert db_session.scalar(select(Tool.id).where(Tool.name == name)) is None


def _delete_shape_create(shape: str) -> IntegrationCreate:
    config: McpServerConfigInput | GraphQLConfigInput = (
        McpServerConfigInput(server_url="https://mcp.example.com/mcp")
        if shape == "mcp_server"
        else GraphQLConfigInput(
            endpoint_url="https://gql.example.com/graphql",
            graphql_schema="type Query { ticket(id: ID!): String }",
        )
    )
    return IntegrationCreate(
        name=f"delete-{uuid4().hex[:8]}",
        auth_mode=IntegrationAuthMode.SHARED,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"Authorization": "Bearer {token}"},
        config=config,
    )


@pytest.mark.parametrize("shape", ["mcp_server", "graphql"])
def test_delete_removes_the_kind_row(
    db_session: Session, admin: User, created: Created, shape: str
) -> None:
    """The kind row, the OAuth client and the connections go with the
    integration, so no row is left that names it."""
    integration_id = admin_api.create_integration(
        _delete_shape_create(shape), admin, db_session
    ).id
    created.add(integration_id)
    integration = db_session.get(Integration, integration_id)
    assert integration is not None
    connect_with_fields__no_commit(
        integration,
        None if integration.auth_mode is IntegrationAuthMode.SHARED else admin,
        {"token": "a-token"},
        db_session,
    )
    db_session.commit()
    kind_rows: list[tuple[type[Any], int | None]] = [
        *(
            (MCPServer, server.id)
            for server in list_mcp_servers(integration.id, db_session)
        ),
        (ApiApp, integration.api_app_id),
    ]
    kind_rows = [(model, row_id) for model, row_id in kind_rows if row_id is not None]
    assert len(kind_rows) == 1

    admin_api.delete_integration(integration_id, admin, db_session)

    db_session.expire_all()
    assert db_session.get(Integration, integration_id) is None
    assert db_session.get(kind_rows[0][0], kind_rows[0][1]) is None
    assert db_session.get(IntegrationOAuthClient, integration_id) is None
    assert (
        db_session.scalar(
            select(func.count())
            .select_from(IntegrationConnection)
            .where(IntegrationConnection.integration_id == integration_id)
        )
        == 0
    )


def test_a_scoped_manager_cannot_set_the_company_setting(
    db_session: Session, scoped: User
) -> None:
    with pytest.raises(OnyxError) as error:
        admin_api.create_integration(
            _openapi_create(state=IntegrationAvailability.AVAILABLE),
            scoped,
            db_session,
        )
    assert error.value.status_code == 403


def test_only_global_manager_sets_onyx_login(
    db_session: Session, scoped: User, admin: User, created: Created
) -> None:
    request = IntegrationCreate(
        name=f"login-{uuid4().hex[:8]}",
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.ONYX_LOGIN,
        config=OpenApiConfigInput(openapi_document=json.dumps(OPENAPI_SPEC)),
    )
    with pytest.raises(OnyxError) as error:
        admin_api.create_integration(request, scoped, db_session)
    assert error.value.status_code == 403
    db_session.rollback()
    created.add(admin_api.create_integration(request, admin, db_session).id)


def test_scoped_owner_manages_its_personal_integration(
    db_session: Session, scoped: User, created: Created
) -> None:
    detail = admin_api.create_integration(
        _openapi_create(state=IntegrationAvailability.OFF), scoped, db_session
    )
    created.add(detail.id)
    updated = admin_api.update_integration(
        detail.id, IntegrationUpdate(name="Renamed"), scoped, db_session
    )
    assert updated.name == "Renamed"
    assert updated.can_manage is True


def test_scoped_non_owner_cannot_see_or_change(
    db_session: Session, scoped: User, admin: User, created: Created
) -> None:
    detail = admin_api.create_integration(
        _openapi_create(state=IntegrationAvailability.OFF), admin, db_session
    )
    created.add(detail.id)
    with pytest.raises(OnyxError) as error:
        admin_api.update_integration(
            detail.id, IntegrationUpdate(name="x"), scoped, db_session
        )
    assert error.value.status_code == 404
    assert detail.id not in {
        view.id for view in admin_api.list_integrations_admin(scoped, db_session)
    }


def test_organization_library_integration_needs_global_manager(
    db_session: Session, scoped: User, created: Created
) -> None:
    detail = admin_api.create_integration(
        _openapi_create(state=IntegrationAvailability.OFF), scoped, db_session
    )
    created.add(detail.id)
    _make_available(db_session, detail.id)

    view = admin_api.get_integration_admin(detail.id, scoped, db_session)
    assert view.can_manage is False
    with pytest.raises(OnyxError) as error:
        admin_api.update_integration(
            detail.id, IntegrationUpdate(name="x"), scoped, db_session
        )
    assert error.value.status_code == 403
    with pytest.raises(OnyxError):
        admin_api.delete_integration(detail.id, scoped, db_session)


def test_group_manager_of_a_shared_plugin_cannot_change_it(
    db_session: Session, scoped: User, admin: User, created: Created
) -> None:
    """A share of an integration with a group manager does not give the right
    to change it."""
    detail = admin_api.create_integration(
        _openapi_create(state=IntegrationAvailability.OFF), admin, db_session
    )
    created.add(detail.id)
    db_session.add(Integration__User(integration_id=detail.id, user_id=scoped.id))
    db_session.commit()
    with pytest.raises(OnyxError) as error:
        admin_api.delete_integration(detail.id, scoped, db_session)
    assert error.value.status_code == 403


def _oauth_create() -> IntegrationCreate:
    return IntegrationCreate(
        name=f"oauth-{uuid4().hex[:8]}",
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
        oauth_client=OAuthClientInput(
            provider_mode=IntegrationOAuthProviderMode.MANUAL,
            authorization_url="https://auth.example.com/authorize",
            token_url="https://auth.example.com/token",
            client_id="client-1",
            client_secret="secret-1",
        ),
        config=OpenApiConfigInput(openapi_document=json.dumps(OPENAPI_SPEC)),
    )


def test_a_custom_mcp_server_keeps_an_entered_client_in_discovery(
    db_session: Session, admin: User, created: Created
) -> None:
    with patch(
        "onyx.integrations.kinds.mcp_server.discover_mcp_tools",
        return_value=MCPToolListing(tools=[], instructions=None),
    ):
        detail = admin_api.create_integration(
            IntegrationCreate(
                name=f"mcp-{uuid4().hex[:8]}",
                auth_mode=IntegrationAuthMode.INDIVIDUAL,
                auth_method=IntegrationAuthMethod.OAUTH2,
                oauth_client=OAuthClientInput(
                    provider_mode=IntegrationOAuthProviderMode.DISCOVERY,
                    authorization_url="",
                    token_url="",
                    client_id="own-client",
                    client_secret="own-secret-0123456789",
                ),
                config=McpServerConfigInput(server_url="https://mcp.example.com/mcp"),
            ),
            admin,
            db_session,
        )
    created.add(detail.id)

    client = detail.oauth_client
    assert client is not None
    assert client.provider_mode is IntegrationOAuthProviderMode.DISCOVERY
    assert client.client_id == "own-client"
    assert client.authorization_url == "" and client.token_url == ""
    assert client.token_endpoint_auth_method is None
    stored = get_oauth_client(db_session, detail.id)
    assert stored is not None and stored.client_secret is not None
    assert stored.client_secret.get_value(apply_mask=False) == "own-secret-0123456789"


def _create_discovery_mcp(
    db_session: Session, admin: User, created: Created
) -> AdminIntegrationDetail:
    with patch(
        "onyx.integrations.kinds.mcp_server.discover_mcp_tools",
        return_value=MCPToolListing(tools=[], instructions=None),
    ):
        detail = admin_api.create_integration(
            IntegrationCreate(
                name=f"mcp-{uuid4().hex[:8]}",
                auth_mode=IntegrationAuthMode.INDIVIDUAL,
                auth_method=IntegrationAuthMethod.OAUTH2,
                oauth_client=OAuthClientInput(
                    provider_mode=IntegrationOAuthProviderMode.DISCOVERY,
                    authorization_url="",
                    token_url="",
                ),
                config=McpServerConfigInput(server_url="https://mcp.example.com/mcp"),
            ),
            admin,
            db_session,
        )
    created.add(detail.id)
    return detail


@pytest.mark.parametrize(
    ("client_id", "registration", "legacy", "shown"),
    [
        ("own-client", None, False, True),
        ("dcr-client", {"client_info": {"client_id": "dcr-client"}}, False, False),
        (None, {"client_info": {"client_id": "dcr-client"}}, True, False),
    ],
    ids=["entered", "registered", "legacy_registered"],
)
def test_the_view_shows_only_a_client_that_an_admin_entered(
    db_session: Session,
    admin: User,
    created: Created,
    client_id: str | None,
    registration: dict[str, Any] | None,
    legacy: bool,
    shown: bool,
) -> None:
    from onyx.db.enums import IntegrationLegacyFormat
    from onyx.db.integration_connection import (
        set_oauth_client_credentials__no_commit,
    )

    detail = _create_discovery_mcp(db_session, admin, created)
    stored = get_oauth_client(db_session, detail.id)
    assert stored is not None
    set_oauth_client_credentials__no_commit(
        db_session,
        stored,
        client_id=client_id,
        client_secret="secret-0123456789-abcd",
        registration=registration or {},
    )
    if legacy:
        stored.legacy_format = IntegrationLegacyFormat.MCP_CONFIG.value
    db_session.commit()

    view = admin_api.get_integration_admin(detail.id, admin, db_session)
    assert view.oauth_client is not None
    if shown:
        assert view.oauth_client.client_id == client_id
        assert view.oauth_client.client_secret == mask_string("secret-0123456789-abcd")
        assert "0123456789" not in view.oauth_client.client_secret
    else:
        assert view.oauth_client.client_id is None
        assert view.oauth_client.client_secret is None


def test_an_account_change_keeps_the_registered_client_and_connections(
    db_session: Session, admin: User, member: User, created: Created
) -> None:
    from onyx.db.integration_connection import (
        set_oauth_client_credentials__no_commit,
        upsert_connection__no_commit,
    )

    detail = _create_discovery_mcp(db_session, admin, created)
    stored = get_oauth_client(db_session, detail.id)
    assert stored is not None
    registration = {"client_info": {"client_id": "dcr-client"}}
    set_oauth_client_credentials__no_commit(
        db_session,
        stored,
        client_id="dcr-client",
        client_secret="dcr-secret-0123456789",
        registration=registration,
    )
    for user_id in (member.id, None):
        upsert_connection__no_commit(
            db_session,
            integration_id=detail.id,
            user_id=user_id,
            secret=ConnectionSecret(access_token="token").model_dump(mode="json"),
            expires_at=None,
            granted_scopes=None,
        )
    db_session.commit()

    # The form sends back the client that it read, with no client id.
    view = admin_api.get_integration_admin(detail.id, admin, db_session)
    assert view.oauth_client is not None and view.oauth_client.client_id is None
    admin_api.update_integration(
        detail.id,
        IntegrationUpdate(
            auth_mode=IntegrationAuthMode.SHARED,
            oauth_client=OAuthClientInput(**view.oauth_client.model_dump()),
        ),
        admin,
        db_session,
    )

    db_session.expire_all()
    stored = get_oauth_client(db_session, detail.id)
    assert stored is not None
    assert stored.client_id is not None and stored.client_secret is not None
    assert stored.client_id.get_value(apply_mask=False) == "dcr-client"
    assert stored.client_secret.get_value(apply_mask=False) == "dcr-secret-0123456789"
    assert stored.registration is not None
    assert stored.registration.get_value(apply_mask=False) == registration
    for user_id in (member.id, None):
        connection = get_connection(db_session, detail.id, user_id)
        assert connection is not None
        assert connection.status is IntegrationConnectionStatus.CONNECTED


def test_a_masked_client_secret_keeps_the_stored_one(
    db_session: Session, admin: User, member: User, created: Created
) -> None:
    from onyx.db.integration_connection import upsert_connection__no_commit

    request = _oauth_create()
    assert request.oauth_client is not None
    request.oauth_client.client_secret = "secret-0123456789-abcd"
    detail = admin_api.create_integration(request, admin, db_session)
    created.add(detail.id)
    upsert_connection__no_commit(
        db_session,
        integration_id=detail.id,
        user_id=member.id,
        secret=ConnectionSecret(access_token="token").model_dump(mode="json"),
        expires_at=None,
        granted_scopes=None,
    )
    db_session.commit()
    client = detail.oauth_client
    assert client is not None and client.client_secret is not None

    admin_api.update_integration(
        detail.id,
        IntegrationUpdate(oauth_client=OAuthClientInput(**client.model_dump())),
        admin,
        db_session,
    )

    db_session.expire_all()
    stored = get_oauth_client(db_session, detail.id)
    assert stored is not None and stored.client_secret is not None
    assert stored.client_secret.get_value(apply_mask=False) == "secret-0123456789-abcd"
    connection = get_connection(db_session, detail.id, member.id)
    assert connection is not None
    assert connection.status is IntegrationConnectionStatus.CONNECTED


def test_a_reader_that_cannot_manage_sees_no_oauth_client(
    db_session: Session, admin: User, scoped: User, created: Created
) -> None:
    request = _oauth_create()
    assert request.oauth_client is not None
    request.oauth_client.client_secret = "secret-0123456789-abcd"
    detail = admin_api.create_integration(request, admin, db_session)
    created.add(detail.id)
    _make_available(db_session, detail.id)

    view = admin_api.get_integration_admin(detail.id, scoped, db_session)
    assert view.can_manage is False
    assert view.oauth_client is not None
    assert view.oauth_client.token_url == "https://auth.example.com/token"
    assert view.oauth_client.client_id is None
    assert view.oauth_client.client_secret is None


def test_client_id_change_resets_connections_and_secret_change_does_not(
    db_session: Session, admin: User, member: User, created: Created
) -> None:
    from onyx.db.integration_connection import upsert_connection__no_commit

    detail = admin_api.create_integration(_oauth_create(), admin, db_session)
    created.add(detail.id)
    upsert_connection__no_commit(
        db_session,
        integration_id=detail.id,
        user_id=member.id,
        secret=ConnectionSecret(access_token="token").model_dump(mode="json"),
        expires_at=None,
        granted_scopes=None,
    )
    db_session.commit()

    client = detail.oauth_client
    assert client is not None
    same_id = OAuthClientInput(
        **client.model_dump(exclude={"client_secret"}), client_secret="secret-2"
    )
    admin_api.update_integration(
        detail.id, IntegrationUpdate(oauth_client=same_id), admin, db_session
    )
    connection = get_connection(db_session, detail.id, member.id)
    assert connection is not None
    assert connection.status is IntegrationConnectionStatus.CONNECTED
    stored = get_oauth_client(db_session, detail.id)
    assert stored is not None and stored.client_secret is not None
    assert stored.client_secret.get_value(apply_mask=False) == "secret-2"

    new_client_id = OAuthClientInput(
        **client.model_dump(exclude={"client_secret"}),
        client_secret=None,
    )
    new_client_id.client_id = "client-2"
    admin_api.update_integration(
        detail.id, IntegrationUpdate(oauth_client=new_client_id), admin, db_session
    )
    db_session.expire_all()
    connection = get_connection(db_session, detail.id, member.id)
    assert connection is not None
    assert connection.status is IntegrationConnectionStatus.NEEDS_RECONNECT
    stored = get_oauth_client(db_session, detail.id)
    # The secret of the old client is not the new client's.
    assert stored is not None and stored.client_secret is None


def test_a_new_header_field_resets_connections_and_a_literal_change_does_not(
    db_session: Session, admin: User, member: User, created: Created
) -> None:
    request = _openapi_create()
    request.auth_mode = IntegrationAuthMode.INDIVIDUAL
    detail = admin_api.create_integration(request, admin, db_session)
    created.add(detail.id)
    integration = db_session.get(Integration, detail.id)
    assert integration is not None
    connect_with_fields__no_commit(integration, member, {"api_key": "k"}, db_session)
    db_session.commit()

    def status() -> IntegrationConnectionStatus:
        db_session.expire_all()
        connection = get_connection(db_session, detail.id, member.id)
        assert connection is not None
        return connection.status

    admin_api.update_integration(
        detail.id,
        IntegrationUpdate(header_template={"X-Api-Key": "{api_key}", "X-Team": "a"}),
        admin,
        db_session,
    )
    admin_api.update_integration(
        detail.id,
        IntegrationUpdate(
            credential_fields=[
                CredentialField(key="api_key", label="Weather key", secret=True)
            ]
        ),
        admin,
        db_session,
    )
    assert status() is IntegrationConnectionStatus.CONNECTED

    updated = admin_api.update_integration(
        detail.id,
        IntegrationUpdate(
            header_template={"X-Api-Key": "{api_key}", "X-Tenant": "{tenant}"},
            credential_fields=[
                CredentialField(key="api_key", label="Weather key", secret=True)
            ],
        ),
        admin,
        db_session,
    )
    assert [field.key for field in updated.credential_fields] == ["api_key", "tenant"]
    assert status() is IntegrationConnectionStatus.NEEDS_RECONNECT


def test_an_oauth_template_cannot_use_a_placeholder_that_oauth_does_not_fill(
    db_session: Session, admin: User, created: Created
) -> None:
    detail = admin_api.create_integration(_openapi_create(), admin, db_session)
    created.add(detail.id)

    with pytest.raises(OnyxError) as error:
        admin_api.update_integration(
            detail.id,
            IntegrationUpdate(
                auth_method=IntegrationAuthMethod.OAUTH2,
                oauth_client=_oauth_create().oauth_client,
                header_template={"X-Api-Key": "{api_key}"},
            ),
            admin,
            db_session,
        )
    assert error.value.error_code is OnyxErrorCode.INVALID_INPUT
    db_session.rollback()

    updated = admin_api.update_integration(
        detail.id,
        IntegrationUpdate(
            auth_method=IntegrationAuthMethod.OAUTH2,
            oauth_client=_oauth_create().oauth_client,
            header_template={"Authorization": "Bearer {access_token}"},
        ),
        admin,
        db_session,
    )
    assert updated.header_template == {"Authorization": "Bearer {access_token}"}


def test_a_switch_to_oauth_drops_the_api_key_template_and_fields(
    db_session: Session, admin: User, created: Created
) -> None:
    detail = admin_api.create_integration(_openapi_create(), admin, db_session)
    created.add(detail.id)
    oauth_client = _oauth_create().oauth_client

    updated = admin_api.update_integration(
        detail.id,
        IntegrationUpdate(
            auth_method=IntegrationAuthMethod.OAUTH2, oauth_client=oauth_client
        ),
        admin,
        db_session,
    )

    assert updated.header_template is None
    assert updated.credential_fields == []
    integration = db_session.get(Integration, detail.id)
    assert integration is not None
    db_session.refresh(integration)
    assert integration.header_template is None
    assert integration.credential_fields is None


def test_scoped_owner_starts_the_organization_sign_in_of_its_integration(
    db_session: Session, scoped: User, member: User, created: Created
) -> None:
    """A scoped manage:actions holder signs in for the organization on an
    integration in its "My uploads"; another member cannot."""
    request = _oauth_create()
    request.auth_mode = IntegrationAuthMode.SHARED
    detail = admin_api.create_integration(request, scoped, db_session)
    created.add(detail.id)
    integration = db_session.get(Integration, detail.id)
    assert integration is not None

    url = start_integration_oauth(integration, scoped, db_session)
    assert url.startswith("https://auth.example.com/authorize")

    with pytest.raises(OnyxError) as error:
        start_integration_oauth(integration, member, db_session)
    assert error.value.error_code is OnyxErrorCode.INSUFFICIENT_PERMISSIONS


def test_per_user_key_mcp_without_a_template_needs_setup(
    db_session: Session, admin: User, member: User, created: Created
) -> None:
    """A migrated per-user API key MCP server whose template did not read has
    no fields for new users to fill, so the admin list shows it as not ready.
    The status of a user does not change."""
    integration, _ = make_mcp_integration(
        db_session,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.API_KEY,
    )
    created.add(integration.id)

    view = admin_api.get_integration_admin(integration.id, admin, db_session)
    assert view.setup_reason is IntegrationStateReason.MISSING_HEADER_TEMPLATE
    assert (
        integration_status(integration, member, db_session).state
        is not ConnectionState.NOT_SET_UP
    )

    integration.header_template = {"X-Api-Key": "{api_key}"}
    db_session.commit()
    view = admin_api.get_integration_admin(integration.id, admin, db_session)
    assert view.setup_reason is None


def test_install_setting_does_not_go_up_until_setup_is_finished(
    db_session: Session, admin: User, created: Created
) -> None:
    """An organization API key integration with no key needs setup, so its
    install setting cannot go up. The chosen setting applies after setup."""
    detail = admin_api.create_integration(_openapi_create(), admin, db_session)
    created.add(detail.id)
    assert detail.setup_reason is not None
    required = IntegrationAvailabilityUpdate(state=IntegrationAvailability.REQUIRED)

    with pytest.raises(OnyxError) as error:
        admin_api.set_integration_availability(detail.id, required, admin, db_session)
    assert error.value.error_code is OnyxErrorCode.INVALID_INPUT
    # Off needs no setup.
    admin_api.set_integration_availability(
        detail.id,
        IntegrationAvailabilityUpdate(state=IntegrationAvailability.OFF),
        admin,
        db_session,
    )

    admin_api.save_organization_connection(
        detail.id, ConnectionFieldsRequest(fields={"api_key": "k"}), admin, db_session
    )
    view = admin_api.get_integration_admin(detail.id, admin, db_session)
    assert view.state is IntegrationAvailability.OFF
    admin_api.set_integration_availability(detail.id, required, admin, db_session)
    assert (
        admin_api.get_integration_admin(detail.id, admin, db_session).state
        is IntegrationAvailability.REQUIRED
    )


def test_access_can_be_taken_away_while_setup_is_not_finished(
    db_session: Session, admin: User, member: User, created: Created
) -> None:
    detail = admin_api.create_integration(_openapi_create(), admin, db_session)
    created.add(detail.id)
    admin_api.save_organization_connection(
        detail.id, ConnectionFieldsRequest(fields={"api_key": "k"}), admin, db_session
    )

    def give(user_ids: list[UUID]) -> AdminIntegrationDetail:
        granted = {
            grant.user_id
            for grant in load_integration_user_grants(detail.id, db_session)
        }
        return admin_api.set_integration_availability(
            detail.id,
            IntegrationAvailabilityUpdate(
                state=IntegrationAvailability.OFF,
                added_user_ids=sorted(set(user_ids) - granted),
                removed_user_ids=sorted(granted - set(user_ids)),
            ),
            admin,
            db_session,
        )

    give([admin.id, member.id])
    admin_api.delete_organization_connection(detail.id, admin, db_session)

    assert [grant.user_id for grant in give([member.id]).user_grants] == [member.id]
    with pytest.raises(OnyxError):
        give([member.id, admin.id])


def test_organization_connection_put_and_delete(
    db_session: Session, admin: User, created: Created
) -> None:
    detail = admin_api.create_integration(_openapi_create(), admin, db_session)
    created.add(detail.id)
    status = admin_api.save_organization_connection(
        detail.id, ConnectionFieldsRequest(fields={"api_key": "k"}), admin, db_session
    )
    assert status.state.value == "connected"
    assert (
        admin_api.get_integration_admin(detail.id, admin, db_session).setup_reason
        is None
    )
    status = admin_api.delete_organization_connection(detail.id, admin, db_session)
    assert status.state.value == "not_set_up"
    assert status.reason == "Connect the account of the organization."
    view = admin_api.get_integration_admin(detail.id, admin, db_session)
    assert view.organization_status is not None
    assert view.organization_status.reason == "Connect the account of the organization."
    assert view.setup_reason is IntegrationStateReason.ORGANIZATION_NOT_CONNECTED


def test_admin_view_tells_the_admin_to_reconnect_after_a_sign_in_change(
    db_session: Session, admin: User, member: User, created: Created
) -> None:
    detail = admin_api.create_integration(_openapi_create(), admin, db_session)
    created.add(detail.id)
    admin_api.save_organization_connection(
        detail.id, ConnectionFieldsRequest(fields={"api_key": "k"}), admin, db_session
    )
    admin_api.update_integration(
        detail.id,
        IntegrationUpdate(
            header_template={"X-Api-Key": "{api_key}", "X-Tenant": "{tenant}"}
        ),
        admin,
        db_session,
    )

    view = admin_api.get_integration_admin(detail.id, admin, db_session)
    assert view.organization_status is not None
    assert view.organization_status.state.value == "needs_reconnect"
    assert view.organization_status.reason == (
        "The sign-in settings changed. Connect the account of the organization again."
    )
    member_view = api.get_integration_for_member(detail.id, member, db_session)
    assert member_view.status.reason == "Your admin changed the sign-in settings"


def test_a_masked_connection_value_is_refused(
    db_session: Session, admin: User, created: Created
) -> None:
    detail = admin_api.create_integration(_openapi_create(), admin, db_session)
    created.add(detail.id)
    secret = "real-organization-key-123"
    admin_api.save_organization_connection(
        detail.id,
        ConnectionFieldsRequest(fields={"api_key": secret}),
        admin,
        db_session,
    )
    with pytest.raises(OnyxError) as error:
        admin_api.save_organization_connection(
            detail.id,
            ConnectionFieldsRequest(fields={"api_key": mask_string(secret)}),
            admin,
            db_session,
        )
    assert error.value.status_code == 400
    db_session.rollback()
    connection = get_connection(db_session, detail.id, None)
    assert connection is not None
    assert read_connection_secret(connection).fields == {"api_key": secret}


def test_connection_save_holds_the_integration_row_lock(
    db_session: Session, admin: User, created: Created
) -> None:
    """A settings change takes the same lock, so it cannot commit between
    the checks of the save and its write."""
    detail = admin_api.create_integration(_openapi_create(), admin, db_session)
    created.add(detail.id)
    admin_api.save_organization_connection(
        detail.id, ConnectionFieldsRequest(fields={"api_key": "k"}), admin, db_session
    )
    integration = db_session.get(Integration, detail.id)
    assert integration is not None

    connect_with_fields__no_commit(integration, None, {"api_key": "k2"}, db_session)
    try:
        with get_session_with_current_tenant() as other:
            with pytest.raises(OperationalError):
                other.execute(
                    select(Integration.id)
                    .where(Integration.id == detail.id)
                    .with_for_update(nowait=True)
                )
    finally:
        db_session.rollback()


def test_admin_actions_get_put_and_refresh(
    db_session: Session, admin: User, created: Created
) -> None:
    detail = admin_api.create_integration(_openapi_create(), admin, db_session)
    created.add(detail.id)
    other = admin_api.create_integration(_openapi_create(), admin, db_session)
    created.add(other.id)
    actions = admin_api.get_integration_actions(detail.id, admin, db_session)
    by_key = {action.key: action for action in actions.actions}
    assert {key: action.id for key, action in by_key.items()} == {
        action.key: action.id
        for action in list_integration_actions(detail.id, db_session)
    }
    assert by_key["get_forecast"].default_policy.value == "allow"
    assert by_key["set_alert"].default_policy.value == "ask"
    forecast, alert = by_key["get_forecast"].id, by_key["set_alert"].id

    updated = admin_api.set_integration_actions(
        detail.id,
        IntegrationActionsUpdate(
            default_policy=EffectivePolicy.BLOCKED,
            actions={forecast: EffectivePolicy.ASK},
        ),
        admin,
        db_session,
    )
    by_id = {action.id: action for action in updated.actions}
    assert updated.default_policy is EffectivePolicy.BLOCKED
    assert by_id[forecast].effective_admin_policy is EffectivePolicy.ASK
    assert by_id[alert].effective_admin_policy is EffectivePolicy.BLOCKED
    assert by_id[alert].admin_policy is None

    refreshed = admin_api.refresh_integration_actions(detail.id, admin, db_session)
    assert {action.key: action.id for action in refreshed.actions} == {
        "get_forecast": forecast,
        "set_alert": alert,
        OTHER_REQUEST_ACTION_KEY: by_key[OTHER_REQUEST_ACTION_KEY].id,
    }

    # An id that is no action, and an action of another integration.
    for unknown in (
        max(by_id) + 100_000,
        stored_action_id(db_session, other.id, "set_alert"),
    ):
        with pytest.raises(OnyxError) as error:
            admin_api.set_integration_actions(
                detail.id,
                IntegrationActionsUpdate(actions={unknown: EffectivePolicy.ASK}),
                admin,
                db_session,
            )
        assert error.value.error_code is OnyxErrorCode.INVALID_INPUT
        db_session.rollback()

    # A save from a stale page names only what it changed, so it keeps the
    # newer settings of the other rows, the default row too.
    admin_api.set_integration_actions(
        detail.id,
        IntegrationActionsUpdate(actions={alert: EffectivePolicy.ALLOW}),
        admin,
        db_session,
    )
    stale = admin_api.set_integration_actions(
        detail.id,
        IntegrationActionsUpdate(actions={forecast: EffectivePolicy.BLOCKED}),
        admin,
        db_session,
    )
    by_key = {action.key: action for action in stale.actions}
    assert stale.default_policy is EffectivePolicy.BLOCKED
    assert by_key["get_forecast"].admin_policy is EffectivePolicy.BLOCKED
    assert by_key["set_alert"].admin_policy is EffectivePolicy.ALLOW


def test_refresh_of_an_mcp_server_stores_discovered_tools(
    db_session: Session, admin: User, created: Created
) -> None:
    integration, _ = make_mcp_integration(
        db_session,
        server_url="https://mcp.example.com/mcp",
        name=f"mcp-{uuid4().hex[:8]}",
        tools=("old",),
    )
    created.add(integration.id)
    give_access(db_session, [integration])
    [server_id] = _server_ids(db_session, integration.id)
    spec = IntegrationActionSpec(
        key="new",
        source=IntegrationActionSource.MCP,
        display_name="New",
        description=None,
        read_only=None,
        default_policy=IntegrationActionPolicyValue.ALLOW,
        mcp_server_id=server_id,
    )
    with patch(
        "onyx.integrations.service.fetch_mcp_actions",
        return_value=McpServerActions(
            actions=[spec], instructions=None, listed_server_ids=[server_id]
        ),
    ):
        refreshed = admin_api.refresh_integration_actions(
            integration.id, admin, db_session
        )
    assert [(action.key, action.mcp_server_id) for action in refreshed.actions] == [
        ("new", server_id)
    ]


def _unloaded_server(db_session: Session, created: Created) -> Integration:
    integration, _ = make_mcp_integration(
        db_session,
        server_url="https://mcp.example.com/mcp",
        name=f"mcp-{uuid4().hex[:8]}",
        tools=(),
    )
    created.add(integration.id)
    give_access(db_session, [integration])
    return integration


def test_a_chat_does_not_continue_with_an_integration_the_user_cannot_use(
    db_session: Session, admin: User, created: Created
) -> None:
    """An admin's Off makes an integration Not available: a connect card's
    Continue refuses it, whatever its sign-in."""
    integration = _unloaded_server(db_session, created)
    integration.installation_policy = PluginInstallationPolicy.NOT_AVAILABLE
    db_session.commit()

    with pytest.raises(OnyxError) as refused:
        check_chat_can_use(integration.id, integration.name, admin, db_session)

    assert refused.value.error_code is OnyxErrorCode.INVALID_INPUT


def test_a_sign_in_loads_the_actions_of_an_mcp_server_that_has_none(
    db_session: Session, admin: User, created: Created
) -> None:
    integration = _unloaded_server(db_session, created)
    server = list_mcp_servers(integration.id, db_session)[0]
    assert server is not None
    spec = IntegrationActionSpec(
        key="new",
        source=IntegrationActionSource.MCP,
        display_name="New",
        description=None,
        read_only=None,
        default_policy=IntegrationActionPolicyValue.ALLOW,
        mcp_server_id=server.id,
    )
    with patch(
        "onyx.integrations.service.fetch_mcp_actions",
        return_value=McpServerActions(
            actions=[spec],
            instructions=None,
            listed_server_ids=_server_ids(db_session, integration.id),
        ),
    ) as fetch:
        load_unloaded_mcp_actions(integration.id, admin, db_session)
        # A server that has actions keeps them until a refresh.
        load_unloaded_mcp_actions(integration.id, admin, db_session)
    assert fetch.call_count == 1
    assert [
        action.key for action in list_integration_actions(integration.id, db_session)
    ] == ["new"]


def test_a_sign_in_lists_a_server_that_an_earlier_listing_found_empty(
    db_session: Session, admin: User, created: Created
) -> None:
    """One member's own sign-in can list no tools. The next sign-in lists the
    server again, so another member's sign-in can load the tools."""
    integration = _unloaded_server(db_session, created)
    [server_id] = _server_ids(db_session, integration.id)
    empty = McpServerActions(
        actions=[], instructions=None, listed_server_ids=[server_id]
    )
    with patch("onyx.integrations.service.fetch_mcp_actions", return_value=empty):
        load_unloaded_mcp_actions(integration.id, admin, db_session)
    listed = McpServerActions(
        actions=[
            IntegrationActionSpec(
                key="new",
                source=IntegrationActionSource.MCP,
                display_name="New",
                description=None,
                read_only=None,
                default_policy=IntegrationActionPolicyValue.ALLOW,
                mcp_server_id=server_id,
            )
        ],
        instructions=None,
        listed_server_ids=[server_id],
    )
    with patch("onyx.integrations.service.fetch_mcp_actions", return_value=listed):
        load_unloaded_mcp_actions(integration.id, admin, db_session)

    assert [
        action.key for action in list_integration_actions(integration.id, db_session)
    ] == ["new"]


def test_a_sign_in_to_a_server_that_does_not_answer_leaves_no_actions(
    db_session: Session, admin: User, created: Created
) -> None:
    integration = _unloaded_server(db_session, created)
    with patch(
        "onyx.integrations.service.fetch_mcp_actions",
        side_effect=OnyxError(OnyxErrorCode.BAD_GATEWAY, "The server is down."),
    ):
        load_unloaded_mcp_actions(integration.id, admin, db_session)
    assert list_integration_actions(integration.id, db_session) == []


def test_a_chat_continues_only_with_the_actions_of_a_connected_server(
    db_session: Session, admin: User, created: Created
) -> None:
    integration = _unloaded_server(db_session, created)
    with (
        patch(
            "onyx.integrations.service.fetch_mcp_actions",
            side_effect=OnyxError(OnyxErrorCode.BAD_GATEWAY, "The server is down."),
        ),
        pytest.raises(OnyxError) as refused,
    ):
        check_chat_can_use(integration.id, integration.name, admin, db_session)
    assert refused.value.error_code is OnyxErrorCode.BAD_GATEWAY
    assert "could not load its actions" in refused.value.detail

    # The next answer loads the actions that the sign-in did not.
    [server_id] = _server_ids(db_session, integration.id)
    spec = IntegrationActionSpec(
        key="new",
        source=IntegrationActionSource.MCP,
        display_name="New",
        description=None,
        read_only=None,
        default_policy=IntegrationActionPolicyValue.ALLOW,
        mcp_server_id=server_id,
    )
    with patch(
        "onyx.integrations.service.fetch_mcp_actions",
        return_value=McpServerActions(
            actions=[spec], instructions=None, listed_server_ids=[server_id]
        ),
    ):
        check_chat_can_use(integration.id, integration.name, admin, db_session)
    assert [
        (action.key, action.mcp_server_id)
        for action in list_integration_actions(integration.id, db_session)
    ] == [("new", server_id)]


def test_a_chat_does_not_continue_without_a_sign_in(
    db_session: Session, admin: User, created: Created
) -> None:
    integration, _ = make_mcp_integration(
        db_session,
        tools=(),
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"Authorization": "Bearer {api_key}"},
    )
    created.add(integration.id)
    with (
        patch("onyx.integrations.service.fetch_mcp_actions") as fetch,
        pytest.raises(OnyxError) as refused,
    ):
        check_chat_can_use(integration.id, integration.name, admin, db_session)
    assert refused.value.error_code is OnyxErrorCode.INVALID_INPUT
    assert refused.value.detail == f"{integration.name} is not connected"
    fetch.assert_not_called()


def test_a_member_key_save_loads_the_actions_of_a_server_that_has_none(
    db_session: Session, admin: User, created: Created
) -> None:
    integration = admin_api.create_integration(
        IntegrationCreate(
            name=f"mcp-{uuid4().hex[:8]}",
            auth_mode=IntegrationAuthMode.INDIVIDUAL,
            auth_method=IntegrationAuthMethod.API_KEY,
            header_template={"Authorization": "Bearer {api_key}"},
            config=McpServerConfigInput(server_url="https://mcp.example.com/mcp"),
        ),
        admin,
        db_session,
    )
    created.add(integration.id)
    assert list_integration_actions(integration.id, db_session) == []

    with patch(
        "onyx.integrations.kinds.mcp_server.discover_mcp_tools",
        return_value=MCPToolListing(
            tools=[MCPLibTool(name="search", input_schema={})], instructions=None
        ),
    ):
        api.save_member_connection(
            integration.id,
            ConnectionFieldsRequest(fields={"api_key": "member-key"}),
            admin,
            db_session,
        )

    assert [
        action.key for action in list_integration_actions(integration.id, db_session)
    ] == ["search"]


def test_refresh_refuses_actions_of_a_server_url_that_changed_meanwhile(
    db_session: Session, admin: User, created: Created
) -> None:
    integration, server = make_mcp_integration(
        db_session,
        server_url="https://mcp.example.com/mcp",
        name=f"mcp-{uuid4().hex[:8]}",
        tools=("old",),
    )
    created.add(integration.id)
    give_access(db_session, [integration])
    server_id = server.id
    spec = IntegrationActionSpec(
        key="new",
        source=IntegrationActionSource.MCP,
        display_name="New",
        description=None,
        read_only=None,
        default_policy=IntegrationActionPolicyValue.ALLOW,
    )

    def discover_while_the_url_changes(*_: object, **__: object) -> McpServerActions:
        with get_session_with_current_tenant() as other_session:
            other_server = other_session.get(MCPServer, server_id)
            assert other_server is not None
            other_server.server_url = "https://other.example.com/mcp"
            other_session.commit()
        return McpServerActions(
            actions=[spec],
            instructions=None,
            listed_server_ids=_server_ids(db_session, integration.id),
        )

    with (
        patch(
            "onyx.integrations.service.fetch_mcp_actions",
            side_effect=discover_while_the_url_changes,
        ),
        pytest.raises(OnyxError) as raised,
    ):
        admin_api.refresh_integration_actions(integration.id, admin, db_session)

    assert raised.value.error_code is OnyxErrorCode.CONFLICT
    db_session.rollback()
    assert [
        action.key for action in list_integration_actions(integration.id, db_session)
    ] == ["old"]


def test_refresh_refuses_actions_of_a_header_template_that_changed_meanwhile(
    db_session: Session, admin: User, created: Created
) -> None:
    integration, _ = make_mcp_integration(
        db_session,
        name=f"mcp-{uuid4().hex[:8]}",
        tools=("old",),
        header_template={"X-Team": "blue"},
    )
    integration_id = created.add(integration.id)
    give_access(db_session, [integration])
    spec = IntegrationActionSpec(
        key="new",
        source=IntegrationActionSource.MCP,
        display_name="New",
        description=None,
        read_only=None,
        default_policy=IntegrationActionPolicyValue.ALLOW,
    )

    def discover_while_the_headers_change(*_: object, **__: object) -> McpServerActions:
        with get_session_with_current_tenant() as other_session:
            other = other_session.get(Integration, integration_id)
            assert other is not None
            other.header_template = {"X-Team": "red"}
            other_session.commit()
        return McpServerActions(
            actions=[spec],
            instructions=None,
            listed_server_ids=_server_ids(db_session, integration.id),
        )

    with (
        patch(
            "onyx.integrations.service.fetch_mcp_actions",
            side_effect=discover_while_the_headers_change,
        ),
        pytest.raises(OnyxError) as raised,
    ):
        admin_api.refresh_integration_actions(integration_id, admin, db_session)

    assert raised.value.error_code is OnyxErrorCode.CONFLICT
    db_session.rollback()
    assert [
        action.key for action in list_integration_actions(integration_id, db_session)
    ] == ["old"]


def _unauthorized(
    status: int, headers: dict[str, str] | None = None
) -> HTTPStatusError:
    request = Request("POST", "https://mcp.example.com/mcp")
    return HTTPStatusError(
        "refused",
        request=request,
        response=Response(status, headers=headers, request=request),
    )


@pytest.mark.parametrize(
    ("connect", "failure", "status", "detail"),
    [
        (False, None, 400, "Connect {name} first to load its actions."),
        (
            True,
            _unauthorized(401),
            400,
            "{name} refused the key. Connect it again.",
        ),
        (
            True,
            _unauthorized(403),
            400,
            "{name} refused the key. Connect it again.",
        ),
        (
            True,
            MCPReauthenticationRequired(),
            400,
            "{name} refused the key. Connect it again.",
        ),
        (
            True,
            _unauthorized(
                403,
                {"WWW-Authenticate": 'Bearer error_description="App not installed"'},
            ),
            400,
            "{name} refused the key. Connect it again. "
            "Error from {name}: App not installed",
        ),
        (True, ConnectError("refused"), 502, "Could not reach {name}."),
        (
            True,
            MCPError(code=-32600, message="App is not enabled for MCP access."),
            502,
            "Error from {name}: App is not enabled for MCP access.",
        ),
        (
            True,
            MCPToolListIncomplete("The server's tool list has more than 100 pages."),
            502,
            "{name}: The server's tool list has more than 100 pages.",
        ),
    ],
)
def test_refresh_of_an_individual_mcp_server_uses_the_admin_connection(
    db_session: Session,
    admin: User,
    created: Created,
    connect: bool,
    failure: Exception | None,
    status: int,
    detail: str,
) -> None:
    name = f"mcp-{uuid4().hex[:8]}"
    with patch(
        "onyx.integrations.kinds.mcp_server.discover_mcp_tools",
        side_effect=AssertionError("Create does not discover"),
    ):
        integration = admin_api.create_integration(
            IntegrationCreate(
                name=name,
                auth_mode=IntegrationAuthMode.INDIVIDUAL,
                auth_method=IntegrationAuthMethod.API_KEY,
                header_template={"Authorization": "Bearer {api_key}"},
                config=McpServerConfigInput(server_url="https://mcp.example.com/mcp"),
            ),
            admin,
            db_session,
        )
    created.add(integration.id)
    if connect:
        api.save_member_connection(
            integration.id,
            ConnectionFieldsRequest(fields={"api_key": "admin-key"}),
            admin,
            db_session,
        )

    with (
        patch(
            "onyx.integrations.kinds.mcp_server.discover_mcp_tools",
            side_effect=failure,
        ) as discover,
        pytest.raises(OnyxError) as error,
    ):
        admin_api.refresh_integration_actions(integration.id, admin, db_session)

    assert error.value.status_code == status
    assert error.value.detail == detail.format(name=name)
    if connect:
        assert discover.call_args.args[1] == {"Authorization": "Bearer admin-key"}
    else:
        discover.assert_not_called()


def test_a_switch_to_an_organization_key_saves_the_key_with_it_or_nothing(
    db_session: Session, admin: User, member: User, created: Created
) -> None:
    with patch(
        "onyx.integrations.kinds.mcp_server.discover_mcp_tools",
        return_value=MCPToolListing(tools=[], instructions=None),
    ):
        integration_id = created.add(
            admin_api.create_integration(
                IntegrationCreate(
                    name=f"mcp-{uuid4().hex[:8]}",
                    auth_mode=IntegrationAuthMode.INDIVIDUAL,
                    auth_method=IntegrationAuthMethod.API_KEY,
                    header_template={"Authorization": "Bearer {api_key}"},
                    config=McpServerConfigInput(
                        server_url="https://mcp.example.com/mcp"
                    ),
                ),
                admin,
                db_session,
            ).id
        )
    _member_connection(db_session, integration_id, member)
    switch = IntegrationUpdate(
        auth_mode=IntegrationAuthMode.SHARED,
        auth_method=IntegrationAuthMethod.API_KEY,
        organization_fields={"api_key": "wrong-key"},
    )

    with (
        patch(
            "onyx.integrations.kinds.mcp_server.discover_mcp_tools",
            side_effect=_unauthorized(401),
        ),
        pytest.raises(OnyxError) as error,
    ):
        admin_api.update_integration(integration_id, switch, admin, db_session)
    assert error.value.error_code is OnyxErrorCode.CREDENTIAL_INVALID
    db_session.rollback()
    db_session.expire_all()
    integration = db_session.get(Integration, integration_id)
    assert integration is not None
    assert integration.auth_mode is IntegrationAuthMode.INDIVIDUAL
    assert (
        _connection_status(db_session, integration_id, member)
        is IntegrationConnectionStatus.CONNECTED
    )
    assert get_connection(db_session, integration_id, None) is None

    with patch(
        "onyx.integrations.kinds.mcp_server.discover_mcp_tools",
        return_value=MCPToolListing(tools=[], instructions=None),
    ):
        detail = admin_api.update_integration(
            integration_id,
            switch.model_copy(update={"organization_fields": {"api_key": "key"}}),
            admin,
            db_session,
        )
    assert detail.auth_mode is IntegrationAuthMode.SHARED
    db_session.expire_all()
    assert get_connection(db_session, integration_id, None) is not None


def test_member_connect_refuses_a_key_that_the_mcp_server_rejects(
    db_session: Session, admin: User, member: User, created: Created
) -> None:
    with patch(
        "onyx.integrations.kinds.mcp_server.discover_mcp_tools",
        return_value=MCPToolListing(tools=[], instructions=None),
    ):
        integration = admin_api.create_integration(
            IntegrationCreate(
                name=f"mcp-{uuid4().hex[:8]}",
                auth_mode=IntegrationAuthMode.INDIVIDUAL,
                auth_method=IntegrationAuthMethod.API_KEY,
                header_template={
                    "Authorization": "Bearer {api_key}",
                    "X-User": "{user_email}",
                },
                config=McpServerConfigInput(server_url="https://mcp.example.com/mcp"),
            ),
            admin,
            db_session,
        )
    created.add(integration.id)

    with (
        patch(
            "onyx.integrations.kinds.mcp_server.discover_mcp_tools",
            side_effect=_unauthorized(401),
        ) as discover,
        pytest.raises(OnyxError) as error,
    ):
        api.save_member_connection(
            integration.id,
            ConnectionFieldsRequest(fields={"api_key": "wrong-key"}),
            member,
            db_session,
        )
    assert error.value.error_code is OnyxErrorCode.CREDENTIAL_INVALID
    assert discover.call_args.args[1] == {
        "Authorization": "Bearer wrong-key",
        "X-User": member.email,
    }
    db_session.rollback()

    with patch(
        "onyx.integrations.kinds.mcp_server.discover_mcp_tools",
        return_value=MCPToolListing(tools=[], instructions=None),
    ):
        status = api.save_member_connection(
            integration.id,
            ConnectionFieldsRequest(fields={"api_key": "right-key"}),
            member,
            db_session,
        )
    assert status.state is ConnectionState.CONNECTED


def test_member_cannot_change_an_action_the_admin_blocks(
    db_session: Session, admin: User, member: User, created: Created
) -> None:
    detail = admin_api.create_integration(_openapi_create(), admin, db_session)
    created.add(detail.id)
    alert = stored_action_id(db_session, detail.id, "set_alert")
    admin_api.set_integration_actions(
        detail.id,
        IntegrationActionsUpdate(actions={alert: EffectivePolicy.BLOCKED}),
        admin,
        db_session,
    )

    for value in (EffectivePolicy.ALLOW, EffectivePolicy.ASK):
        with pytest.raises(OnyxError) as error:
            api.save_action_grants(
                detail.id,
                ActionGrantsUpdate(actions={alert: value}),
                member,
                db_session,
            )
        assert error.value.error_code is OnyxErrorCode.INVALID_INPUT
        assert "Set an alert" in error.value.detail
        db_session.rollback()
    assert all(
        action.user_policy is None
        for action in api.get_action_grants(detail.id, member, db_session).actions
    )


def test_member_can_block_or_ask_for_an_action_the_admin_allows(
    db_session: Session, admin: User, member: User, created: Created
) -> None:
    detail = admin_api.create_integration(_openapi_create(), admin, db_session)
    created.add(detail.id)
    admin_api.update_integration(
        detail.id,
        IntegrationUpdate(users_can_save_always_allow=False),
        admin,
        db_session,
    )

    forecast = stored_action_id(db_session, detail.id, "get_forecast")
    alert = stored_action_id(db_session, detail.id, "set_alert")

    def user_policies() -> dict[int, EffectivePolicy | None]:
        return {
            action.id: action.user_policy
            for action in api.get_action_grants(detail.id, member, db_session).actions
            if action.key != OTHER_REQUEST_ACTION_KEY
        }

    # get_forecast is read only, so the admin allows it; set_alert asks.
    api.save_action_grants(
        detail.id,
        ActionGrantsUpdate(
            actions={forecast: EffectivePolicy.ASK, alert: EffectivePolicy.BLOCKED}
        ),
        member,
        db_session,
    )
    assert user_policies() == {
        forecast: EffectivePolicy.ASK,
        alert: EffectivePolicy.BLOCKED,
    }

    # An Allow equal to the admin value follows the admin again. An Ask is
    # kept even when the admin also asks, so an agent's Allow cannot skip it.
    api.save_action_grants(
        detail.id,
        ActionGrantsUpdate(
            actions={forecast: EffectivePolicy.ALLOW, alert: EffectivePolicy.ASK}
        ),
        member,
        db_session,
    )
    assert user_policies() == {forecast: None, alert: EffectivePolicy.ASK}

    # None clears the Ask, so the action follows the admin.
    api.save_action_grants(
        detail.id,
        ActionGrantsUpdate(actions={alert: None}),
        member,
        db_session,
    )
    assert user_policies() == {forecast: None, alert: None}

    # An id that is no action of the integration is refused.
    with pytest.raises(OnyxError) as error:
        api.save_action_grants(
            detail.id,
            ActionGrantsUpdate(actions={max(forecast, alert) + 100_000: None}),
            member,
            db_session,
        )
    assert error.value.error_code is OnyxErrorCode.INVALID_INPUT


def test_the_member_list_marks_the_integrations_that_the_user_added(
    db_session: Session, admin: User, member: User, created: Created
) -> None:
    integration_id = created.add(
        admin_api.create_integration(_openapi_create(), admin, db_session).id
    )

    by_admin = {
        view.id: view for view in api.list_integrations_for_member(admin, db_session)
    }
    by_member = {
        view.id: view for view in api.list_integrations_for_member(member, db_session)
    }

    assert by_admin[integration_id].created_by_you
    assert not by_member[integration_id].created_by_you


def test_the_creator_of_an_off_integration_gets_it_as_created_by_you(
    db_session: Session, admin: User, member: User, created: Created
) -> None:
    """The creator has access to an Off integration. Another user gets a
    no-access row with no owner."""
    integration, _ = make_mcp_integration(db_session)
    created.add(integration.id)
    integration.owner_user_id = member.id
    integration.installation_policy = PluginInstallationPolicy.NOT_AVAILABLE
    db_session.commit()

    def row_for(user: User) -> MemberIntegration:
        [row] = [
            row
            for row in service.list_member_integrations(
                user, db_session, each_integration=True
            )
            if row.id == integration.id
        ]
        return row

    creator_row = row_for(member)
    other_row = row_for(admin)

    assert creator_row.access.state is not MemberIntegrationState.NOT_AVAILABLE
    assert creator_row.created_by_you
    assert other_row.access.state is MemberIntegrationState.NOT_AVAILABLE
    assert not other_row.created_by_you


def test_a_product_that_was_never_on_meets_no_need_but_names_its_integration(
    db_session: Session, member: User, created: Created
) -> None:
    """A plugin that needs a product that the admin left unchecked sees the
    integration from the catalog with the product off, and not the catalog
    entry to set up. A member without access sees only that the need is not
    available."""
    entry = CATALOG["google_workspace"]
    on_product, off_product = entry.products[:2]
    integration, _ = make_mcp_integration(db_session, server_url=on_product.url)
    created.add(integration.id)
    need = PluginNeed(name=off_product.key, url=off_product.url, transport="http")

    for can_see in (False, True):
        if can_see:
            give_access(db_session, [integration], turned_on_for=[member.id])
            db_session.commit()
        [view] = member_need_views(
            [need],
            list_member_integrations(member, db_session, each_integration=True),
            can_set_up=True,
        )

        assert (view.integration_id, view.catalog_key, view.reason) == (
            (integration.id, None, IntegrationStateReason.PRODUCT_OFF)
            if can_see
            else (None, None, IntegrationStateReason.NO_ACCESS)
        )
        assert need_counts([view]).available_count == 0


def test_member_cannot_reach_a_private_integration(
    db_session: Session, scoped: User, member: User, created: Created
) -> None:
    detail = admin_api.create_integration(
        _openapi_create(state=IntegrationAvailability.OFF), scoped, db_session
    )
    created.add(detail.id)
    with pytest.raises(OnyxError) as error:
        api.get_integration_for_member(detail.id, member, db_session)
    assert error.value.status_code == 404


def test_agent_catalog_lists_the_integrations_the_user_has_access_to(
    db_session: Session, admin: User, member: User, created: Created
) -> None:
    detail = admin_api.create_integration(_openapi_create(), admin, db_session)
    created.add(detail.id)
    options = {
        option.id: option for option in api.get_agent_catalog(member, db_session)
    }
    assert options[detail.id].name == detail.name
    assert {action.key for action in options[detail.id].actions} == {
        "get_forecast",
        "set_alert",
        OTHER_REQUEST_ACTION_KEY,
    }
    assert options[detail.id].users_can_save_always_allow


def _persona(
    db_session: Session,
    user: User,
    *,
    tool_ids: list[int] | None,
    integration_links: list[PersonaIntegrationLink] | None,
    persona_id: int | None = None,
) -> int:
    persona = upsert_persona(
        user=user,
        name=f"agent-{uuid4().hex[:8]}" if persona_id is None else "agent-edit",
        description="",
        starter_messages=None,
        system_prompt="",
        task_prompt="",
        datetime_aware=True,
        is_public=True,
        db_session=db_session,
        tool_ids=tool_ids,
        integration_links=integration_links,
        persona_id=persona_id,
    )
    return persona.id


def _blocked_except(action_ids: list[int]) -> ActionSettings:
    """The settings that old MCP tool ids give: each other action Blocked."""
    return ActionSettings(
        default=LinkValue.BLOCKED,
        actions=dict.fromkeys(action_ids, LinkValue.INHERIT),
    )


def test_persona_integrations_and_legacy_tool_ids(
    db_session: Session, admin: User, created: Created
) -> None:
    openapi = admin_api.create_integration(_openapi_create(), admin, db_session)
    created.add(openapi.id)
    openapi_tool = get_openapi_tool_for_integration(openapi.id, db_session)
    assert openapi_tool is not None
    mcp, server = make_mcp_integration(
        db_session,
        server_url="https://mcp.example.com/mcp",
        name=f"mcp-{uuid4().hex[:8]}",
        tools=("hello", "bye"),
    )
    created.add(mcp.id)
    give_access(db_session, [mcp])
    old_mcp_tool = _old_mcp_tool(db_session, server.id, "hello")

    persona_id = _persona(
        db_session,
        admin,
        tool_ids=[openapi_tool.id, old_mcp_tool.id],
        integration_links=None,
    )
    assert list_persona_link_settings(db_session, persona_id) == {
        openapi.id: ActionSettings(),
        mcp.id: _blocked_except([stored_action_id(db_session, mcp.id, "hello")]),
    }
    snapshot = persona_api.get_persona(persona_id, admin, db_session)
    assert [
        (link.integration_id, link.integration_name) for link in snapshot.integrations
    ] == sorted(
        [(openapi.id, openapi.name), (mcp.id, mcp.name)], key=lambda link: link[1]
    )

    _persona(
        db_session, admin, tool_ids=[], integration_links=None, persona_id=persona_id
    )
    assert list_persona_link_settings(db_session, persona_id) == {}


def _old_mcp_tool(db_session: Session, server_id: int, name: str) -> Tool:
    tool = Tool(
        name=name,
        description="",
        mcp_server_id=server_id,
        enabled=True,
        passthrough_auth=False,
    )
    db_session.add(tool)
    db_session.commit()
    return tool


def test_legacy_tool_ids_of_two_servers_give_one_link_for_each_server(
    db_session: Session, admin: User, created: Created
) -> None:
    """A tool name that the request did not select on a server stays blocked
    on that server, also when the request selects it on another server."""
    first, first_server = make_mcp_integration(
        db_session, name=f"mcp-{uuid4().hex[:8]}", tools=("alpha", "beta")
    )
    second, second_server = make_mcp_integration(
        db_session, name=f"mcp-{uuid4().hex[:8]}", tools=("beta",)
    )
    created.add(first.id)
    created.add(second.id)
    give_access(db_session, [first, second])
    alpha = _old_mcp_tool(db_session, first_server.id, "alpha")
    beta = _old_mcp_tool(db_session, second_server.id, "beta")

    persona_id = _persona(
        db_session, admin, tool_ids=[alpha.id, beta.id], integration_links=None
    )

    assert list_persona_link_settings(db_session, persona_id) == {
        first.id: _blocked_except([stored_action_id(db_session, first.id, "alpha")]),
        second.id: _blocked_except([stored_action_id(db_session, second.id, "beta")]),
    }


def test_an_agent_link_needs_access_to_the_integration(
    db_session: Session, admin: User, member: User, created: Created
) -> None:
    """An editor adds only an integration that the editor has access to. A
    link that the agent has stays when an editor with no access saves old
    tool ids."""
    mcp, server = make_mcp_integration(
        db_session, name=f"mcp-{uuid4().hex[:8]}", tools=("hello",)
    )
    created.add(mcp.id)
    give_access(db_session, [mcp], for_everyone=False, owner_user_id=admin.id)
    hello = _old_mcp_tool(db_session, server.id, "hello")
    link = PersonaIntegrationLink(integration_id=mcp.id)

    with pytest.raises(ValueError, match="do not have access"):
        _persona(db_session, member, tool_ids=None, integration_links=[link])
    db_session.rollback()

    persona_id = _persona(db_session, admin, tool_ids=None, integration_links=[link])
    persona = db_session.get(Persona, persona_id)
    assert persona is not None
    persona.user_id = member.id
    db_session.commit()

    _persona(
        db_session,
        member,
        tool_ids=[hello.id],
        integration_links=None,
        persona_id=persona_id,
    )

    assert list_persona_link_settings(db_session, persona_id) == {
        mcp.id: ActionSettings()
    }
    assert api.get_agent_integration_ids(persona_id, member, db_session) == []
    assert api.get_agent_integration_ids(persona_id, admin, db_session) == [mcp.id]


def _member_connection(db_session: Session, integration_id: int, user: User) -> None:
    from onyx.db.integration_connection import upsert_connection__no_commit

    upsert_connection__no_commit(
        db_session,
        integration_id=integration_id,
        user_id=user.id,
        secret=ConnectionSecret(access_token="token").model_dump(mode="json"),
        expires_at=None,
        granted_scopes=None,
    )
    db_session.commit()


def _connection_status(
    db_session: Session, integration_id: int, user: User
) -> IntegrationConnectionStatus:
    db_session.expire_all()
    connection = get_connection(db_session, integration_id, user.id)
    assert connection is not None
    return connection.status


def test_a_destination_change_resets_connections(
    db_session: Session, admin: User, member: User, created: Created
) -> None:
    integration_id = created.add(
        admin_api.create_integration(_openapi_create(), admin, db_session).id
    )
    _member_connection(db_session, integration_id, member)

    admin_api.update_integration(
        integration_id, IntegrationUpdate(name="Renamed"), admin, db_session
    )
    assert (
        _connection_status(db_session, integration_id, member)
        is IntegrationConnectionStatus.CONNECTED
    )
    tool = get_openapi_tool_for_integration(integration_id, db_session)
    assert tool is not None
    assert (tool.name, tool.display_name) == ("Renamed", "Renamed")

    config = OpenApiConfigInput(
        openapi_document=json.dumps(
            {
                **OPENAPI_SPEC,
                "servers": [{"url": "https://new.example.com"}],
                "paths": {
                    "/forecast": {
                        "get": {
                            "operationId": "get_forecast",
                            "summary": "Get the forecast",
                        }
                    }
                },
            }
        )
    )
    admin_api.update_integration(
        integration_id, IntegrationUpdate(config=config), admin, db_session
    )
    assert (
        _connection_status(db_session, integration_id, member)
        is IntegrationConnectionStatus.NEEDS_RECONNECT
    )
    assert sorted(
        a.key for a in list_integration_actions(integration_id, db_session)
    ) == ["get_forecast", OTHER_REQUEST_ACTION_KEY]


def test_scoped_owner_cannot_move_an_onyx_login_integration(
    db_session: Session, scoped: User, created: Created
) -> None:
    detail = admin_api.create_integration(
        _openapi_create(state=IntegrationAvailability.OFF), scoped, db_session
    )
    created.add(detail.id)
    integration = db_session.get(Integration, detail.id)
    assert integration is not None
    integration.auth_mode = IntegrationAuthMode.INDIVIDUAL
    integration.auth_method = IntegrationAuthMethod.ONYX_LOGIN
    integration.header_template = {"Authorization": "Bearer {access_token}"}
    db_session.commit()

    for update in (
        IntegrationUpdate(
            config=OpenApiConfigInput(
                openapi_document=json.dumps(
                    {
                        **OPENAPI_SPEC,
                        "servers": [{"url": "https://other.example.com"}],
                    }
                )
            )
        ),
        IntegrationUpdate(header_template={"Authorization": "Bearer {access_token}"}),
    ):
        with pytest.raises(OnyxError) as error:
            admin_api.update_integration(detail.id, update, scoped, db_session)
        assert error.value.error_code is OnyxErrorCode.INSUFFICIENT_PERMISSIONS
        db_session.rollback()


def test_saving_a_legacy_oauth_client_keeps_its_credentials(
    db_session: Session, admin: User, member: User, created: Created
) -> None:
    from onyx.db.enums import IntegrationLegacyFormat
    from onyx.integrations.connection_models import read_oauth_client

    detail = admin_api.create_integration(_oauth_create(), admin, db_session)
    created.add(detail.id)
    stored = get_oauth_client(db_session, detail.id)
    assert stored is not None
    stored.legacy_format = IntegrationLegacyFormat.MCP_CONFIG.value
    stored.client_id = None
    stored.client_secret = None
    stored.registration = {  # ty: ignore[invalid-assignment]
        "client_info": {"client_id": "legacy-id", "client_secret": "legacy-secret"}
    }
    db_session.commit()
    _member_connection(db_session, detail.id, member)

    view = admin_api.get_integration_admin(detail.id, admin, db_session)
    assert view.oauth_client is not None
    assert view.oauth_client.client_id == "legacy-id"
    assert view.oauth_client.client_secret is not None
    assert "legacy-secret" not in view.oauth_client.client_secret

    admin_api.update_integration(
        detail.id,
        IntegrationUpdate(
            oauth_client=OAuthClientInput(
                **view.oauth_client.model_dump(exclude={"client_secret"})
            )
        ),
        admin,
        db_session,
    )

    assert (
        _connection_status(db_session, detail.id, member)
        is IntegrationConnectionStatus.CONNECTED
    )
    stored = get_oauth_client(db_session, detail.id)
    assert stored is not None and stored.legacy_format is None
    credentials = read_oauth_client(stored)
    assert credentials.client_id == "legacy-id"
    assert credentials.client_secret == "legacy-secret"


def test_turning_default_chat_off_makes_the_plugin_available(
    db_session: Session, admin: User, created: Created
) -> None:

    snapshot = tool_api.create_custom_tool(
        CustomToolCreate(
            name=f"chat-{uuid4().hex[:8]}",
            description="Chat",
            definition=OPENAPI_SPEC,
            custom_headers=[],
            passthrough_auth=False,
        ),
        db_session,
        admin,
    )
    integration = get_integration_by_kind_row(
        Integration.tool_id, snapshot.id, db_session
    )
    assert integration is not None
    created.add(integration.id)

    for enabled, policy in (
        (True, PluginInstallationPolicy.REQUIRED),
        (False, PluginInstallationPolicy.AVAILABLE),
    ):
        updated = tool_api.update_custom_tool(
            snapshot.id,
            CustomToolUpdate(default_chat_enabled=enabled),
            db_session,
            admin,
        )
        assert updated.default_chat_enabled is enabled
        db_session.refresh(integration)
        assert integration.installation_policy is policy


def test_a_member_cannot_turn_off_a_required_tool(
    db_session: Session, admin: User, member: User, created: Created
) -> None:
    snapshot = tool_api.create_custom_tool(
        CustomToolCreate(
            name=f"required-{uuid4().hex[:8]}",
            description="Required",
            definition=OPENAPI_SPEC,
            custom_headers=[],
            passthrough_auth=False,
            default_chat_enabled=True,
        ),
        db_session,
        admin,
    )
    integration = get_integration_by_kind_row(
        Integration.tool_id, snapshot.id, db_session
    )
    assert integration is not None
    created.add(integration.id)

    with pytest.raises(OnyxError) as error:
        tool_api.update_tool_user_preferences(
            snapshot.id, ToolUserPreferences(enabled_in_chat=False), db_session, member
        )
    assert error.value.error_code is OnyxErrorCode.INVALID_INPUT


def test_a_member_row_carries_the_install_setting_for_the_user(
    db_session: Session, admin: User, member: User, created: Created
) -> None:
    from onyx.db.models import Integration__UserGroup, User__UserGroup, UserGroup

    detail = admin_api.create_integration(_openapi_create(), admin, db_session)
    created.add(detail.id)
    group = UserGroup(name=f"u6-required-{uuid4().hex[:8]}")
    db_session.add(group)
    db_session.flush()
    db_session.add(User__UserGroup(user_id=member.id, user_group_id=group.id))
    db_session.add(
        Integration__UserGroup(
            integration_id=detail.id,
            user_group_id=group.id,
            installation_policy=PluginInstallationPolicy.REQUIRED,
        )
    )
    db_session.commit()
    try:
        listed = {
            view.id: view
            for view in api.list_integrations_for_member(member, db_session)
        }
        assert listed[detail.id].access.installation_policy is (
            PluginInstallationPolicy.REQUIRED
        )
        assert listed[detail.id].access.user_enabled is True
        member_view = api.get_integration_for_member(detail.id, member, db_session)
        assert member_view.access.installation_policy is (
            PluginInstallationPolicy.REQUIRED
        )
    finally:
        db_session.delete(group)
        db_session.commit()


def test_literal_header_values_are_masked_and_kept_on_save(
    db_session: Session, scoped: User, created: Created
) -> None:
    secret = "static-secret-value-123"
    request = _openapi_create(state=IntegrationAvailability.OFF)
    request.header_template = {"X-Api-Key": "{api_key}", "X-Static": secret}
    detail = admin_api.create_integration(request, scoped, db_session)
    created.add(detail.id)
    assert detail.header_template is not None
    masked = detail.header_template["X-Static"]
    assert masked != secret
    assert detail.header_template["X-Api-Key"] == "{api_key}"

    updated = admin_api.update_integration(
        detail.id,
        IntegrationUpdate(
            header_template={"X-Api-Key": "{api_key}", "X-Static": masked}
        ),
        scoped,
        db_session,
    )
    assert updated.header_template == detail.header_template
    integration = db_session.get(Integration, detail.id)
    assert integration is not None
    db_session.refresh(integration)
    assert integration.header_template == {"X-Api-Key": "{api_key}", "X-Static": secret}

    with pytest.raises(OnyxError) as error:
        admin_api.update_integration(
            detail.id,
            IntegrationUpdate(header_template={"X-Other": masked}),
            scoped,
            db_session,
        )
    assert error.value.status_code == 400

    # A reader that cannot manage the integration gets no header values.
    _make_available(db_session, detail.id)
    view = admin_api.get_integration_admin(detail.id, scoped, db_session)
    assert view.can_manage is False
    assert view.header_template is None


def test_custom_tool_alias_reads_and_keeps_migrated_headers(
    db_session: Session, admin: User, created: Created
) -> None:
    """A migrated API key tool keeps its headers on the organization
    connection in the old format and has no header template."""
    snapshot = tool_api.create_custom_tool(
        CustomToolCreate(
            name=f"migrated-{uuid4().hex[:8]}",
            description="Migrated",
            definition=OPENAPI_SPEC,
            custom_headers=[],
            passthrough_auth=False,
        ),
        db_session,
        admin,
    )
    integration = get_integration_by_kind_row(
        Integration.tool_id, snapshot.id, db_session
    )
    assert integration is not None
    created.add(integration.id)
    integration.auth_mode = IntegrationAuthMode.SHARED
    integration.auth_method = IntegrationAuthMethod.API_KEY
    db_session.execute(
        text(
            "INSERT INTO integration_connection "
            "(integration_id, user_id, secret, legacy_format, status) "
            "VALUES (:integration_id, NULL, convert_to(:headers, 'UTF8'), "
            "'tool_headers', 'connected')"
        ),
        {
            "integration_id": integration.id,
            "headers": json.dumps([{"key": "X-Api-Key", "value": "abc{1}-secret"}]),
        },
    )
    db_session.commit()

    fetched = tool_api.get_custom_tool(snapshot.id, db_session, admin)
    assert fetched.custom_headers is not None
    assert [header["key"] for header in fetched.custom_headers] == ["X-Api-Key"]
    masked = fetched.custom_headers[0]["value"]
    assert masked != "abc{1}-secret"

    tool_api.update_custom_tool(
        snapshot.id,
        CustomToolUpdate(custom_headers=[Header(key="X-Api-Key", value=masked)]),
        db_session,
        admin,
    )
    db_session.expire_all()
    connection = get_connection(db_session, integration.id, None)
    assert connection is not None
    assert read_connection_secret(connection).fields == {"X-Api-Key": "abc{1}-secret"}


def test_only_a_manager_reads_custom_tool_header_values(
    db_session: Session, admin: User, member: User, created: Created
) -> None:
    """Members read tool and agent snapshots, so they get no part of a shared
    header secret. A manager keeps the partial mask, which Terraform compares
    with its known value."""
    secret = "sk-proj-AAAABBBBCCCCDDDD"
    snapshot = tool_api.create_custom_tool(
        CustomToolCreate(
            name=f"shared-key-{uuid4().hex[:8]}",
            description="Shared key",
            definition=OPENAPI_SPEC,
            custom_headers=[Header(key="X-Api-Key", value=secret)],
            passthrough_auth=False,
        ),
        db_session,
        admin,
    )
    integration = get_integration_by_kind_row(
        Integration.tool_id, snapshot.id, db_session
    )
    assert integration is not None
    created.add(integration.id)
    give_access(db_session, [integration])

    managed = tool_api.get_custom_tool(snapshot.id, db_session, admin)
    assert managed.custom_headers == [
        {"key": "X-Api-Key", "value": mask_string(secret)}
    ]
    assert (
        tool_api.get_custom_tool(snapshot.id, db_session, member).custom_headers is None
    )

    persona_id = _persona(
        db_session, admin, tool_ids=[snapshot.id], integration_links=None
    )
    for reader in (member, admin):
        agent = persona_api.get_persona(persona_id, reader, db_session)
        tool = next(tool for tool in agent.tools if tool.id == snapshot.id)
        assert tool.custom_headers is None


def test_custom_tool_alias_keeps_a_passthrough_header_with_braces(
    db_session: Session, admin: User, created: Created
) -> None:
    snapshot = tool_api.create_custom_tool(
        CustomToolCreate(
            name=f"passthrough-{uuid4().hex[:8]}",
            description="Passthrough",
            definition=OPENAPI_SPEC,
            custom_headers=[Header(key="X-Meta", value='{"team":"blue"}')],
            passthrough_auth=True,
        ),
        db_session,
        admin,
    )
    integration = get_integration_by_kind_row(
        Integration.tool_id, snapshot.id, db_session
    )
    assert integration is not None
    created.add(integration.id)

    fetched = tool_api.get_custom_tool(snapshot.id, db_session, admin)
    assert fetched.custom_headers is not None
    assert [header["key"] for header in fetched.custom_headers] == ["X-Meta"]
    tool_api.update_custom_tool(
        snapshot.id,
        CustomToolUpdate(
            custom_headers=[Header(**header) for header in fetched.custom_headers],
            passthrough_auth=True,
        ),
        db_session,
        admin,
    )
    db_session.expire_all()
    assert integration.header_template is not None
    assert integration.header_template["X-Meta"] == '{{"team":"blue"}}'


def test_custom_tool_alias_save_keeps_oauth_sign_in(
    db_session: Session, admin: User, created: Created
) -> None:
    snapshot = tool_api.create_custom_tool(
        CustomToolCreate(
            name=f"oauth-{uuid4().hex[:8]}",
            description="OAuth",
            definition=OPENAPI_SPEC,
            custom_headers=[Header(key="X-Team", value="blue")],
            passthrough_auth=False,
        ),
        db_session,
        admin,
    )
    integration = get_integration_by_kind_row(
        Integration.tool_id, snapshot.id, db_session
    )
    assert integration is not None
    created.add(integration.id)
    integration.auth_mode = IntegrationAuthMode.SHARED
    integration.auth_method = IntegrationAuthMethod.OAUTH2
    integration.header_template = {
        "Authorization": "Bearer {access_token}",
        "X-Team": "blue",
    }
    db_session.add(
        IntegrationOAuthClient(
            integration_id=integration.id,
            provider_mode=IntegrationOAuthProviderMode.MANUAL,
            authorization_url="https://auth.example.com/authorize",
            token_url="https://auth.example.com/token",
            client_id="client-id",
        )
    )
    db_session.commit()

    fetched = tool_api.get_custom_tool(snapshot.id, db_session, admin)
    assert fetched.custom_headers is not None
    tool_api.update_custom_tool(
        snapshot.id,
        CustomToolUpdate(
            name="Renamed",
            custom_headers=[Header(**header) for header in fetched.custom_headers],
            passthrough_auth=fetched.passthrough_auth,
        ),
        db_session,
        admin,
    )
    db_session.expire_all()
    kept = db_session.get(Integration, integration.id)
    assert kept is not None
    assert kept.name == "Renamed"
    assert kept.auth_method is IntegrationAuthMethod.OAUTH2
    assert get_oauth_client(db_session, integration.id) is not None

    with pytest.raises(OnyxError) as exc:
        tool_api.update_custom_tool(
            snapshot.id,
            CustomToolUpdate(custom_headers=[Header(key="X-Team", value="red")]),
            db_session,
            admin,
        )
    assert exc.value.error_code is OnyxErrorCode.INVALID_INPUT


_TOO_LARGE_TEXT = "x" * (5 * 1024 * 1024 + 1)


@pytest.mark.parametrize("field", ["openapi_document", "endpoints", "graphql_schema"])
def test_a_document_over_5_mb_is_refused_on_create_and_update(
    db_session: Session, admin: User, created: Created, field: str
) -> None:
    small: OpenApiConfigInput | GraphQLConfigInput
    large: OpenApiConfigInput | GraphQLConfigInput
    if field == "graphql_schema":
        small = GraphQLConfigInput(
            endpoint_url="https://gql.example.com/graphql",
            graphql_schema="type Query { ticket(id: ID!): String }",
        )
        large = GraphQLConfigInput(
            endpoint_url="https://gql.example.com/graphql",
            graphql_schema=_TOO_LARGE_TEXT,
        )
    else:
        small = OpenApiConfigInput(openapi_document=json.dumps(OPENAPI_SPEC))
        large = (
            OpenApiConfigInput(openapi_document=_TOO_LARGE_TEXT)
            if field == "openapi_document"
            else OpenApiConfigInput(
                base_url="https://weather.example.com",
                endpoints=[f"GET /forecast {_TOO_LARGE_TEXT}"],
            )
        )

    def create(config: OpenApiConfigInput | GraphQLConfigInput) -> IntegrationCreate:
        return IntegrationCreate(
            name=f"large-{uuid4().hex[:8]}",
            auth_mode=IntegrationAuthMode.NONE,
            config=config,
        )

    with pytest.raises(OnyxError) as error:
        admin_api.create_integration(create(large), admin, db_session)
    assert error.value.error_code is OnyxErrorCode.PAYLOAD_TOO_LARGE
    db_session.rollback()

    detail = admin_api.create_integration(create(small), admin, db_session)
    created.add(detail.id)
    with pytest.raises(OnyxError) as error:
        admin_api.update_integration(
            detail.id, IntegrationUpdate(config=large), admin, db_session
        )
    assert error.value.error_code is OnyxErrorCode.PAYLOAD_TOO_LARGE


def test_the_custom_tool_alias_refuses_a_spec_over_5_mb(
    db_session: Session, admin: User, created: Created
) -> None:
    large = {
        **OPENAPI_SPEC,
        "info": {**OPENAPI_SPEC["info"], "description": _TOO_LARGE_TEXT},
    }

    def tool(definition: dict[str, Any]) -> CustomToolCreate:
        return CustomToolCreate(
            name=f"large-{uuid4().hex[:8]}",
            description="Large",
            definition=definition,
            custom_headers=[],
            passthrough_auth=False,
        )

    with pytest.raises(OnyxError) as error:
        tool_api.create_custom_tool(tool(large), db_session, admin)
    assert error.value.error_code is OnyxErrorCode.PAYLOAD_TOO_LARGE
    db_session.rollback()

    snapshot = tool_api.create_custom_tool(tool(OPENAPI_SPEC), db_session, admin)
    integration = get_integration_by_kind_row(
        Integration.tool_id, snapshot.id, db_session
    )
    assert integration is not None
    created.add(integration.id)
    with pytest.raises(OnyxError) as error:
        tool_api.update_custom_tool(
            snapshot.id, CustomToolUpdate(definition=large), db_session, admin
        )
    assert error.value.error_code is OnyxErrorCode.PAYLOAD_TOO_LARGE


# Edits that must not leave stale state


def _mcp_spec(key: str, mcp_server_id: int | None = None) -> IntegrationActionSpec:
    return IntegrationActionSpec(
        key=key,
        source=IntegrationActionSource.MCP,
        display_name=key,
        description=None,
        read_only=None,
        default_policy=IntegrationActionPolicyValue.ASK,
        mcp_server_id=mcp_server_id,
    )


def test_a_server_url_change_replaces_the_actions_of_the_old_server(
    db_session: Session, admin: User, created: Created
) -> None:
    integration, server = make_mcp_integration(
        db_session,
        server_url="https://old.example.com/mcp",
        name=f"mcp-{uuid4().hex[:8]}",
        tools=("old_tool",),
    )
    created.add(integration.id)

    with patch(
        "onyx.integrations.service.fetch_mcp_actions",
        return_value=McpServerActions(
            actions=[_mcp_spec("new_tool", server.id)],
            instructions=None,
            listed_server_ids=[server.id],
        ),
    ):
        admin_api.update_integration(
            integration.id,
            IntegrationUpdate(
                config=McpServerConfigInput(server_url="https://new.example.com/mcp")
            ),
            admin,
            db_session,
        )
    assert [a.key for a in list_integration_actions(integration.id, db_session)] == [
        "new_tool"
    ]

    with patch(
        "onyx.integrations.service.fetch_mcp_actions",
        side_effect=ConnectError("down"),
    ):
        admin_api.update_integration(
            integration.id,
            IntegrationUpdate(
                config=McpServerConfigInput(server_url="https://down.example.com/mcp")
            ),
            admin,
            db_session,
        )
    # The actions of the old server stay unavailable until a listing confirms them.
    assert [
        (a.key, a.available)
        for a in list_integration_actions(integration.id, db_session)
    ] == [("new_tool", False)]


def test_the_policy_of_a_removed_action_does_not_come_back(
    db_session: Session, admin: User, created: Created
) -> None:
    from onyx.db.models import IntegrationActionPolicy

    integration, server = make_mcp_integration(
        db_session,
        server_url="https://mcp.example.com/mcp",
        name=f"mcp-{uuid4().hex[:8]}",
        tools=("tool",),
    )
    created.add(integration.id)
    tool_id = stored_action_id(db_session, integration.id, "tool")
    admin_api.set_integration_actions(
        integration.id,
        IntegrationActionsUpdate(actions={tool_id: EffectivePolicy.BLOCKED}),
        admin,
        db_session,
    )

    for actions in ([], [_mcp_spec("tool", server.id)]):
        with patch(
            "onyx.integrations.service.fetch_mcp_actions",
            return_value=McpServerActions(
                actions=actions,
                instructions=None,
                listed_server_ids=_server_ids(db_session, integration.id),
            ),
        ):
            admin_api.refresh_integration_actions(integration.id, admin, db_session)

    assert stored_action_id(db_session, integration.id, "tool") != tool_id
    assert (
        db_session.scalars(
            select(IntegrationActionPolicy).where(
                IntegrationActionPolicy.integration_id == integration.id
            )
        ).all()
        == []
    )


def test_a_server_that_does_not_answer_after_an_edit_keeps_the_policies(
    db_session: Session, admin: User, created: Created
) -> None:
    from onyx.db.enums import MCPTransport

    integration, server = make_mcp_integration(
        db_session,
        server_url="https://mcp.example.com/mcp",
        name=f"mcp-{uuid4().hex[:8]}",
        tools=("tool",),
    )
    created.add(integration.id)
    tool_id = stored_action_id(db_session, integration.id, "tool")
    admin_api.set_integration_actions(
        integration.id,
        IntegrationActionsUpdate(actions={tool_id: EffectivePolicy.BLOCKED}),
        admin,
        db_session,
    )

    with patch(
        "onyx.integrations.service.fetch_mcp_actions",
        side_effect=ConnectError("down"),
    ):
        admin_api.update_integration(
            integration.id,
            IntegrationUpdate(
                config=McpServerConfigInput(
                    server_url="https://mcp.example.com/mcp",
                    transport=MCPTransport.SSE,
                )
            ),
            admin,
            db_session,
        )
    assert [
        (a.id, a.available)
        for a in list_integration_actions(integration.id, db_session)
    ] == [(tool_id, False)]

    with patch(
        "onyx.integrations.service.fetch_mcp_actions",
        return_value=McpServerActions(
            actions=[_mcp_spec("tool", server.id)],
            instructions=None,
            listed_server_ids=[server.id],
        ),
    ):
        actions = admin_api.refresh_integration_actions(
            integration.id, admin, db_session
        )

    assert [(a.id, a.available, a.admin_policy) for a in actions.actions] == [
        (tool_id, True, EffectivePolicy.BLOCKED)
    ]


def test_a_spec_sync_keeps_the_policy_of_the_other_request_action(
    db_session: Session, created: Created
) -> None:
    """The other-request action has its own source, so a listing of the
    operations does not delete it or its policy."""
    from onyx.db.enums import IntegrationActionPolicyValue, IntegrationActionSource
    from onyx.db.integration import replace_integration_actions__no_commit
    from onyx.db.models import IntegrationAction, IntegrationActionPolicy

    integration, _ = make_mcp_integration(
        db_session,
        server_url="https://mcp.example.com/mcp",
        name=f"mcp-{uuid4().hex[:8]}",
        tools=(),
    )
    created.add(integration.id)
    other_requests = IntegrationAction(
        integration_id=integration.id,
        key=OTHER_REQUEST_ACTION_KEY,
        source=IntegrationActionSource.EXTERNAL_APP,
        display_name="Any other request",
    )
    db_session.add(other_requests)
    db_session.flush()
    db_session.add(
        IntegrationActionPolicy(
            integration_id=integration.id,
            action_id=other_requests.id,
            policy=IntegrationActionPolicyValue.BLOCKED,
        )
    )
    db_session.flush()

    replace_integration_actions__no_commit(
        integration.id,
        [IntegrationActionSource.OPENAPI],
        [],
        db_session,
        authoritative=True,
    )

    assert db_session.scalars(
        select(IntegrationActionPolicy.action_id).where(
            IntegrationActionPolicy.integration_id == integration.id
        )
    ).all() == [other_requests.id]


def test_a_refresh_without_an_action_drops_its_policy_after_a_failed_edit(
    db_session: Session, admin: User, created: Created
) -> None:
    from onyx.db.enums import MCPTransport
    from onyx.db.models import IntegrationActionPolicy

    integration, server = make_mcp_integration(
        db_session,
        server_url="https://mcp.example.com/mcp",
        name=f"mcp-{uuid4().hex[:8]}",
        tools=("tool",),
    )
    created.add(integration.id)
    tool_id = stored_action_id(db_session, integration.id, "tool")
    admin_api.set_integration_actions(
        integration.id,
        IntegrationActionsUpdate(actions={tool_id: EffectivePolicy.BLOCKED}),
        admin,
        db_session,
    )
    with patch(
        "onyx.integrations.service.fetch_mcp_actions",
        side_effect=ConnectError("down"),
    ):
        admin_api.update_integration(
            integration.id,
            IntegrationUpdate(
                config=McpServerConfigInput(
                    server_url="https://mcp.example.com/mcp",
                    transport=MCPTransport.SSE,
                )
            ),
            admin,
            db_session,
        )

    for actions in (
        [_mcp_spec("other", server.id)],
        [_mcp_spec("other", server.id), _mcp_spec("tool", server.id)],
    ):
        with patch(
            "onyx.integrations.service.fetch_mcp_actions",
            return_value=McpServerActions(
                actions=actions,
                instructions=None,
                listed_server_ids=_server_ids(db_session, integration.id),
            ),
        ):
            admin_api.refresh_integration_actions(integration.id, admin, db_session)

    assert stored_action_id(db_session, integration.id, "tool") != tool_id
    assert (
        db_session.scalars(
            select(IntegrationActionPolicy).where(
                IntegrationActionPolicy.integration_id == integration.id
            )
        ).all()
        == []
    )


def test_a_switch_from_oauth_to_no_sign_in_drops_the_token_template(
    db_session: Session, admin: User, created: Created
) -> None:
    detail = admin_api.create_integration(
        _oauth_create().model_copy(
            update={"header_template": {"Authorization": "Bearer {access_token}"}}
        ),
        admin,
        db_session,
    )
    created.add(detail.id)

    updated = admin_api.update_integration(
        detail.id,
        IntegrationUpdate(auth_mode=IntegrationAuthMode.NONE, auth_method=None),
        admin,
        db_session,
    )

    assert updated.header_template is None


def test_a_scheme_relative_server_url_with_a_blocked_host_is_refused_on_fetch() -> None:
    from onyx.integrations.service import import_openapi_document
    from onyx.server.features.integrations.models import OpenApiEndpointsRequest

    blocked = json.dumps(
        {**OPENAPI_SPEC, "servers": [{"url": "//169.254.169.254/api"}]}
    )
    # The admin's base URL replaces a URL with no scheme in an uploaded spec.
    with_query = json.dumps(
        {**OPENAPI_SPEC, "servers": [{"url": "//pets.example.com/api?v=1"}]}
    )
    for document in (blocked, with_query):
        import_openapi_document(OpenApiEndpointsRequest(openapi_document=document))

    response = MagicMock(
        status_code=200, headers={}, url="https://specs.example.com/openapi.json"
    )
    response.raw.read1.side_effect = [blocked.encode(), b""]
    get = MagicMock()
    get.return_value.__enter__.return_value = response
    with (
        patch("onyx.integrations.service.ssrf_safe_get", get),
        pytest.raises(OnyxError) as error,
    ):
        import_openapi_document(
            OpenApiEndpointsRequest(spec_url="https://specs.example.com/openapi.json")
        )
    assert error.value.error_code is OnyxErrorCode.VALIDATION_ERROR


def test_a_spec_with_a_blocked_server_url_is_refused_on_import() -> None:
    from onyx.integrations.service import import_openapi_document
    from onyx.server.features.integrations.models import OpenApiEndpointsRequest

    spec = {**OPENAPI_SPEC, "servers": [{"url": "http://169.254.169.254"}]}
    with pytest.raises(OnyxError) as error:
        import_openapi_document(
            OpenApiEndpointsRequest(openapi_document=json.dumps(spec))
        )
    assert error.value.error_code is OnyxErrorCode.VALIDATION_ERROR

    relative = {**OPENAPI_SPEC, "servers": [{"url": "/api/v3"}]}
    view = import_openapi_document(
        OpenApiEndpointsRequest(openapi_document=json.dumps(relative))
    )
    assert view.base_url == "/api/v3"

    broken = {**OPENAPI_SPEC, "servers": [{"url": "https://[broken"}]}
    with pytest.raises(OnyxError) as error:
        import_openapi_document(
            OpenApiEndpointsRequest(openapi_document=json.dumps(broken))
        )
    assert error.value.error_code is OnyxErrorCode.VALIDATION_ERROR

    # The admin's base URL replaces the relative URL of an uploaded spec.
    with_query = {**OPENAPI_SPEC, "servers": [{"url": "/api?version=1"}]}
    view = import_openapi_document(
        OpenApiEndpointsRequest(openapi_document=json.dumps(with_query))
    )
    assert view.base_url == "/api?version=1"

    # The client resolves the relative URL of a fetched spec, query included.
    response = MagicMock(
        status_code=200, headers={}, url="https://pets.example.com/spec.json"
    )
    response.raw.read1.side_effect = [json.dumps(with_query).encode(), b""]
    get = MagicMock()
    get.return_value.__enter__.return_value = response
    with (
        patch("onyx.integrations.service.ssrf_safe_get", get),
        pytest.raises(OnyxError) as error,
    ):
        import_openapi_document(
            OpenApiEndpointsRequest(spec_url="https://pets.example.com/spec.json")
        )
    assert error.value.error_code is OnyxErrorCode.VALIDATION_ERROR


def test_a_key_is_trimmed_and_a_key_that_a_header_cannot_carry_is_refused(
    db_session: Session, admin: User, member: User, created: Created
) -> None:
    with patch(
        "onyx.integrations.kinds.mcp_server.discover_mcp_tools",
        return_value=MCPToolListing(tools=[], instructions=None),
    ):
        integration = admin_api.create_integration(
            IntegrationCreate(
                name=f"mcp-{uuid4().hex[:8]}",
                auth_mode=IntegrationAuthMode.INDIVIDUAL,
                auth_method=IntegrationAuthMethod.API_KEY,
                header_template={"Authorization": "Bearer {api_key}"},
                config=McpServerConfigInput(server_url="https://mcp.example.com/mcp"),
            ),
            admin,
            db_session,
        )
    created.add(integration.id)

    for unsendable in ("key\u2713", "caf\u00e9"):
        with pytest.raises(OnyxError) as error:
            api.save_member_connection(
                integration.id,
                ConnectionFieldsRequest(fields={"api_key": unsendable}),
                member,
                db_session,
            )
        assert error.value.error_code is OnyxErrorCode.INVALID_INPUT
        db_session.rollback()

    with patch(
        "onyx.integrations.kinds.mcp_server.discover_mcp_tools",
        return_value=MCPToolListing(tools=[], instructions=None),
    ) as discover:
        api.save_member_connection(
            integration.id,
            ConnectionFieldsRequest(fields={"api_key": "  right-key \n"}),
            member,
            db_session,
        )
    assert discover.call_args.args[1] == {"Authorization": "Bearer right-key"}


def test_a_member_can_clear_always_allow_after_the_admin_turns_it_off(
    db_session: Session, admin: User, member: User, created: Created
) -> None:
    detail = admin_api.create_integration(_openapi_create(), admin, db_session)
    created.add(detail.id)
    alert = stored_action_id(db_session, detail.id, "set_alert")
    api.save_action_grants(
        detail.id,
        ActionGrantsUpdate(actions={alert: EffectivePolicy.ALLOW}),
        member,
        db_session,
    )
    admin_api.update_integration(
        detail.id,
        IntegrationUpdate(users_can_save_always_allow=False),
        admin,
        db_session,
    )

    with pytest.raises(OnyxError):
        api.save_action_grants(
            detail.id,
            ActionGrantsUpdate(actions={alert: EffectivePolicy.ALLOW}),
            member,
            db_session,
        )
    db_session.rollback()
    api.save_action_grants(
        detail.id, ActionGrantsUpdate(actions={alert: None}), member, db_session
    )
    assert all(
        action.user_policy is None
        for action in api.get_action_grants(detail.id, member, db_session).actions
    )


def test_a_request_cannot_repeat_a_group_or_an_agent_integration() -> None:
    from onyx.server.features.integrations.models import (
        IntegrationGroupSettingChange,
    )
    from onyx.server.features.persona.models import PersonaUpsertRequest

    change = IntegrationGroupSettingChange(group_id=1, state=None)
    with pytest.raises(ValidationError):
        IntegrationAvailabilityUpdate(
            state=IntegrationAvailability.AVAILABLE, group_settings=[change, change]
        )

    def agent(links: list[PersonaIntegrationLink] | None) -> PersonaUpsertRequest:
        return PersonaUpsertRequest(
            name="agent",
            description="",
            system_prompt="",
            task_prompt="",
            datetime_aware=False,
            document_set_ids=[],
            tool_ids=[],
            integrations=links,
        )

    first = PersonaIntegrationLink(integration_id=1)
    with pytest.raises(ValidationError):
        agent([first, PersonaIntegrationLink(integration_id=1)])
    assert agent([first, PersonaIntegrationLink(integration_id=2)]).integrations
    assert agent(None).integrations is None


def test_linked_server_urls_dedupe_and_stop_at_the_limit(
    db_session: Session, admin: User, created: Created
) -> None:
    from onyx.integrations.service import MAX_LINKED_SERVER_URLS
    from onyx.server.features.integrations.models import ServerUrlRequest

    detail = admin_api.create_integration(_openapi_create(), admin, db_session)
    created.add(detail.id)

    def link(url: str) -> list[str]:
        return admin_api.link_integration_server_url(
            detail.id, ServerUrlRequest(url=url), admin, db_session
        )

    assert link("https://mcp.example.com/mcp/") == ["https://mcp.example.com/mcp"]
    assert link("https://mcp.example.com/mcp?client=claude") == [
        "https://mcp.example.com/mcp"
    ]
    for index in range(1, MAX_LINKED_SERVER_URLS):
        link(f"https://mcp{index}.example.com/mcp")
    with pytest.raises(OnyxError):
        link("https://one-too-many.example.com/mcp")


def test_member_list_carries_the_saved_values_and_server_url(
    db_session: Session, admin: User, member: User, created: Created
) -> None:
    with patch(
        "onyx.integrations.service.discover_mcp_tools",
        return_value=MCPToolListing(tools=[], instructions=None),
    ):
        mcp = admin_api.create_integration(
            IntegrationCreate(
                name=f"mcp-{uuid4().hex[:8]}",
                auth_mode=IntegrationAuthMode.NONE,
                config=McpServerConfigInput(server_url="https://mcp.example.com/mcp"),
            ),
            admin,
            db_session,
        )
    created.add(mcp.id)

    listed = {
        view.id: view for view in api.list_integrations_for_member(member, db_session)
    }
    assert listed[mcp.id].server_url == "https://mcp.example.com/mcp"


def test_action_views_flag_the_other_request_action_that_always_asks(
    db_session: Session, admin: User, created: Created
) -> None:
    openapi = admin_api.create_integration(_openapi_create(), admin, db_session)
    created.add(openapi.id)

    admin_actions = admin_api.get_integration_actions(
        openapi.id, admin, db_session
    ).actions
    assert {a.key: a.always_asks for a in admin_actions} == {
        "get_forecast": False,
        "set_alert": False,
        OTHER_REQUEST_ACTION_KEY: True,
    }
    member_actions = api.get_integration_for_member(openapi.id, admin, db_session)
    assert {a.key: a.always_asks for a in member_actions.actions} == {
        "get_forecast": False,
        "set_alert": False,
        OTHER_REQUEST_ACTION_KEY: True,
    }


def test_member_cannot_save_always_allow_for_an_action_that_always_asks(
    db_session: Session, admin: User, member: User, created: Created
) -> None:
    openapi = admin_api.create_integration(_openapi_create(), admin, db_session)
    created.add(openapi.id)
    _make_available(db_session, openapi.id)

    with pytest.raises(OnyxError) as error:
        api.save_action_grants(
            openapi.id,
            ActionGrantsUpdate(
                actions={
                    stored_action_id(
                        db_session, openapi.id, OTHER_REQUEST_ACTION_KEY
                    ): EffectivePolicy.ALLOW
                }
            ),
            member,
            db_session,
        )
    assert error.value.error_code is OnyxErrorCode.INVALID_INPUT
    assert all(
        action.user_policy is None
        for action in api.get_action_grants(openapi.id, member, db_session).actions
    )
