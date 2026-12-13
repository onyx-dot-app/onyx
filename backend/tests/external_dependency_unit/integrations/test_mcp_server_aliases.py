"""The admin MCP server routes and the agent tool ids of the public API, which
the Terraform provider calls. They keep the request and response shapes of
the release before integrations and read and write the integration tables."""

from collections.abc import Generator
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.configs.constants import MASK_CREDENTIAL_SHORT
from onyx.db.enums import (
    IntegrationActionPolicyValue,
    IntegrationActionSource,
    IntegrationAuthMethod,
    IntegrationAuthMode,
    LinkValue,
    MCPAuthenticationPerformer,
    MCPAuthenticationType,
    MCPTransport,
    PluginInstallationPolicy,
)
from onyx.db.integration import (
    count_integration_actions,
    create_mcp_server_row__no_commit,
    get_integration_by_kind_row,
    get_integration_of_mcp_server,
    replace_integration_actions__no_commit,
)
from onyx.db.integration_access import (
    load_integration_group_settings,
    load_integration_user_grants,
)
from onyx.db.integration_connection import get_connection
from onyx.db.integration_policy import (
    legacy_tool_integration_links,
    list_persona_link_settings,
)
from onyx.db.models import (
    Integration,
    Integration__UserGroup,
    IntegrationAction,
    MCPServer,
    Tool,
    User,
    UserGroup,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.connection_models import read_connection_secret
from onyx.integrations.models import ActionSettings, IntegrationActionSpec
from onyx.server.features.integrations import admin_api
from onyx.server.features.integrations.models import (
    IntegrationAvailability,
    IntegrationAvailabilityUpdate,
    IntegrationGroupSettingChange,
)
from onyx.server.features.mcp import api as mcp_api
from onyx.server.features.mcp.models import (
    MCPAuthTemplate,
    MCPServerSimpleUpdateRequest,
    MCPToolCreateRequest,
    MCPToolListing,
)
from onyx.server.features.persona import api as persona_api
from onyx.server.features.persona.models import PersonaUpsertRequest
from onyx.server.features.tool import api as tool_api
from onyx.server.features.tool.models import CustomToolCreate
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.craft.db_helpers import make_group
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    make_mcp_integration,
    stored_action_id,
)

SERVER_URL = "https://mcp.example.com/mcp"
OPENAPI_SPEC: dict[str, Any] = {
    "openapi": "3.0.0",
    "info": {"title": "Weather", "description": "Weather", "version": "1.0"},
    "servers": [{"url": "https://weather.example.com"}],
    "paths": {
        "/forecast": {"get": {"operationId": "get_forecast", "summary": "Forecast"}}
    },
}


@pytest.fixture(autouse=True)
def _no_discovery() -> Generator[None, None, None]:
    listing = MCPToolListing(tools=[], instructions=None)
    with (
        patch("onyx.integrations.service.discover_mcp_tools", return_value=listing),
        # The key check of an API key sign-in.
        patch(
            "onyx.integrations.kinds.mcp_server.discover_mcp_tools",
            return_value=listing,
        ),
    ):
        yield


@pytest.fixture
def admin(make_test_user: MakeTestUser) -> User:
    return make_test_user("mcp-alias-admin", is_admin=True)


@pytest.fixture
def created(
    db_session: Session,
    admin: User,  # noqa: ARG001
) -> Generator[list[int], None, None]:
    """Integrations a test makes; deleted before the users."""
    ids: list[int] = []
    try:
        yield ids
    finally:
        delete_integrations(db_session, ids)


def _request(**fields: Any) -> MCPToolCreateRequest:
    values: dict[str, Any] = {
        "name": f"mcp-alias-{uuid4().hex[:8]}",
        "description": "Weather tools",
        "server_url": SERVER_URL,
        "auth_type": MCPAuthenticationType.NONE,
        "auth_performer": MCPAuthenticationPerformer.ADMIN,
        "transport": MCPTransport.STREAMABLE_HTTP,
        "is_public": True,
        "groups": [],
        "users": [],
    }
    values.update(fields)
    return MCPToolCreateRequest(**values)


def _upsert(db_session: Session, admin: User, created: list[int], **fields: Any) -> int:
    response = mcp_api.upsert_mcp_server_alias(_request(**fields), db_session, admin)
    integration = _integration(db_session, response.server_id)
    if integration.id not in created:
        created.append(integration.id)
    return response.server_id


def _integration(db_session: Session, server_id: int) -> Integration:
    integration = get_integration_of_mcp_server(server_id, db_session)
    assert integration is not None
    return integration


def _installation_policy(
    db_session: Session, integration_id: int
) -> PluginInstallationPolicy:
    return db_session.scalars(
        select(Integration.installation_policy).where(Integration.id == integration_id)
    ).one()


def test_create_saves_a_server_that_onyx_cannot_reach(
    db_session: Session, admin: User, created: list[int]
) -> None:
    """The Terraform provider route saves the server before it is reachable,
    as before integrations. The integration has no actions until a refresh."""
    with patch(
        "onyx.integrations.service.discover_mcp_tools",
        side_effect=ConnectionError("unreachable"),
    ):
        server_id = _upsert(db_session, admin, created)

    integration = _integration(db_session, server_id)
    assert count_integration_actions([integration.id], db_session) == {
        integration.id: 0
    }


def test_create_get_update_and_delete_keep_the_old_shapes(
    db_session: Session, admin: User, created: list[int]
) -> None:
    request = _request()
    response = mcp_api.upsert_mcp_server_alias(request, db_session, admin)
    integration = _integration(db_session, response.server_id)
    created.append(integration.id)
    assert response.model_dump() == {
        "server_id": response.server_id,
        "server_name": request.name,
        "server_url": SERVER_URL,
        "auth_type": "NONE",
        "auth_performer": "ADMIN",
        "no_user_authentication_required": True,
    }
    assert integration.auth_mode is IntegrationAuthMode.NONE
    assert _installation_policy(db_session, integration.id) is (
        PluginInstallationPolicy.AVAILABLE
    )

    server = mcp_api.get_mcp_server_alias(response.server_id, db_session, admin)
    assert server.id == response.server_id
    assert server.model_dump(
        include={
            "name",
            "description",
            "server_url",
            "owner",
            "transport",
            "auth_type",
            "auth_performer",
            "status",
            "is_public",
            "groups",
            "users",
            "available_in_craft",
            "tool_count",
            "auth_template",
        }
    ) == {
        "name": request.name,
        "description": "Weather tools",
        "server_url": SERVER_URL,
        "owner": admin.email,
        "transport": MCPTransport.STREAMABLE_HTTP,
        "auth_type": MCPAuthenticationType.NONE,
        "auth_performer": MCPAuthenticationPerformer.ADMIN,
        "status": "CREATED",
        "is_public": True,
        "groups": [],
        "users": [],
        "available_in_craft": False,
        "tool_count": 0,
        "auth_template": None,
    }

    patched = mcp_api.update_mcp_server_alias(
        response.server_id,
        MCPServerSimpleUpdateRequest(available_in_craft=True),
        db_session,
        admin,
    )
    assert patched.available_in_craft is True

    mcp_api.upsert_mcp_server_alias(
        _request(
            name="renamed",
            description="",
            server_url="https://mcp2.example.com/mcp",
            transport=MCPTransport.SSE,
            is_public=False,
            existing_server_id=response.server_id,
        ),
        db_session,
        admin,
    )
    server = mcp_api.get_mcp_server_alias(response.server_id, db_session, admin)
    assert (server.name, server.description, server.server_url, server.transport) == (
        "renamed",
        "",
        "https://mcp2.example.com/mcp",
        MCPTransport.SSE,
    )
    assert server.is_public is False
    assert server.available_in_craft is True
    server_row = db_session.get(MCPServer, response.server_id)
    assert server_row is not None
    db_session.refresh(server_row)
    assert server_row.name == "renamed"
    assert _installation_policy(db_session, integration.id) is (
        PluginInstallationPolicy.NOT_AVAILABLE
    )

    mcp_api.update_mcp_server_alias(
        response.server_id,
        MCPServerSimpleUpdateRequest(is_public=True),
        db_session,
        admin,
    )
    assert _installation_policy(db_session, integration.id) is (
        PluginInstallationPolicy.AVAILABLE
    )

    assert mcp_api.delete_mcp_server_alias(
        response.server_id, db_session, admin
    ).success
    assert db_session.get(Integration, integration.id) is None
    with pytest.raises(OnyxError) as error:
        mcp_api.get_mcp_server_alias(response.server_id, db_session, admin)
    assert error.value.error_code is OnyxErrorCode.NOT_FOUND


def test_a_shared_token_is_write_only_and_rotates(
    db_session: Session, admin: User, created: list[int]
) -> None:
    server_id = _upsert(
        db_session,
        admin,
        created,
        auth_type=MCPAuthenticationType.API_TOKEN,
        api_token="token-one",
        api_token_changed=True,
    )
    integration = _integration(db_session, server_id)
    assert (integration.auth_mode, integration.auth_method) == (
        IntegrationAuthMode.SHARED,
        IntegrationAuthMethod.API_KEY,
    )

    def stored_token() -> str:
        connection = get_connection(db_session, integration.id, None)
        assert connection is not None
        return read_connection_secret(connection).fields["api_key"]

    assert stored_token() == "token-one"
    server = mcp_api.get_mcp_server_alias(server_id, db_session, admin)
    assert server.auth_type is MCPAuthenticationType.API_TOKEN
    assert server.auth_template == MCPAuthTemplate(
        headers={"Authorization": "Bearer {api_key}"}, required_fields=["api_key"]
    )
    assert "token-one" not in server.model_dump_json()

    _upsert(
        db_session,
        admin,
        created,
        description="second",
        auth_type=MCPAuthenticationType.API_TOKEN,
        existing_server_id=server_id,
    )
    assert stored_token() == "token-one"

    _upsert(
        db_session,
        admin,
        created,
        auth_type=MCPAuthenticationType.API_TOKEN,
        api_token="token-two",
        api_token_changed=True,
        existing_server_id=server_id,
    )
    assert stored_token() == "token-two"

    with pytest.raises(OnyxError) as error:
        _upsert(
            db_session,
            admin,
            created,
            auth_type=MCPAuthenticationType.API_TOKEN,
            api_token=MASK_CREDENTIAL_SHORT,
            api_token_changed=True,
            existing_server_id=server_id,
        )
    assert error.value.error_code is OnyxErrorCode.INVALID_INPUT
    db_session.rollback()
    assert stored_token() == "token-two"


def test_a_per_user_template_keeps_literals_and_survives_a_switch_to_shared(
    db_session: Session, admin: User, created: list[int]
) -> None:
    server_id = _upsert(
        db_session,
        admin,
        created,
        auth_type=MCPAuthenticationType.API_TOKEN,
        auth_performer=MCPAuthenticationPerformer.PER_USER,
        auth_template=MCPAuthTemplate(
            headers={"X-Api-Key": "{api_key}", "X-Tenant": "a-literal-value"}
        ),
        admin_credentials={"api_key": "the-admins-own-key"},
        admin_credentials_changed={"api_key": True},
    )
    integration = _integration(db_session, server_id)
    assert integration.auth_mode is IntegrationAuthMode.INDIVIDUAL
    assert integration.header_template == {
        "X-Api-Key": "{api_key}",
        "X-Tenant": "a-literal-value",
    }
    own = get_connection(db_session, integration.id, admin.id)
    assert own is not None
    assert read_connection_secret(own).fields == {"api_key": "the-admins-own-key"}

    server = mcp_api.get_mcp_server_alias(server_id, db_session, admin)
    assert server.auth_performer is MCPAuthenticationPerformer.PER_USER
    assert server.auth_template is not None
    assert server.auth_template.headers["X-Api-Key"] == "{api_key}"
    assert server.auth_template.headers["X-Tenant"] != "a-literal-value"
    assert server.auth_template.required_fields == ["api_key"]

    # An omitted template keeps the stored one.
    _upsert(
        db_session,
        admin,
        created,
        auth_type=MCPAuthenticationType.API_TOKEN,
        api_token="a-shared-token",
        api_token_changed=True,
        existing_server_id=server_id,
    )
    db_session.refresh(integration)
    assert integration.auth_mode is IntegrationAuthMode.SHARED
    assert integration.header_template == {
        "X-Api-Key": "{api_key}",
        "X-Tenant": "a-literal-value",
    }
    shared = get_connection(db_session, integration.id, None)
    assert shared is not None
    assert read_connection_secret(shared).fields == {"api_key": "a-shared-token"}


def test_a_private_per_user_server_saves_the_admins_own_key(
    db_session: Session, admin: User, created: list[int]
) -> None:
    """The admin's own sign-in needs access, which the user list gives in the
    same request."""
    server_id = _upsert(
        db_session,
        admin,
        created,
        is_public=False,
        users=[admin.id],
        auth_type=MCPAuthenticationType.API_TOKEN,
        auth_performer=MCPAuthenticationPerformer.PER_USER,
        auth_template=MCPAuthTemplate(headers={"X-Api-Key": "{api_key}"}),
        admin_credentials={"api_key": "the-admins-own-key"},
        admin_credentials_changed={"api_key": True},
    )

    integration = _integration(db_session, server_id)
    assert _installation_policy(db_session, integration.id) is (
        PluginInstallationPolicy.NOT_AVAILABLE
    )
    own = get_connection(db_session, integration.id, admin.id)
    assert own is not None
    assert read_connection_secret(own).fields == {"api_key": "the-admins-own-key"}


def test_a_new_shared_server_saves_its_token_and_its_access_in_one_request(
    db_session: Session, admin: User, created: list[int]
) -> None:
    """The organization token comes first, so the server is set up when the
    request gives it to users and groups."""
    group = make_group(db_session)
    db_session.commit()
    try:
        server_id = _upsert(
            db_session,
            admin,
            created,
            is_public=False,
            users=[admin.id],
            groups=[group.id],
            auth_type=MCPAuthenticationType.API_TOKEN,
            auth_performer=MCPAuthenticationPerformer.ADMIN,
            api_token="the-organization-token",
            api_token_changed=True,
        )

        integration = _integration(db_session, server_id)
        assert integration.auth_mode is IntegrationAuthMode.SHARED
        shared = get_connection(db_session, integration.id, None)
        assert shared is not None
        assert read_connection_secret(shared).fields == {
            "api_key": "the-organization-token"
        }
        assert [
            grant.user_id
            for grant in load_integration_user_grants(integration.id, db_session)
        ] == [admin.id]
        assert [
            (setting.group_id, setting.installation_policy)
            for setting in load_integration_group_settings(integration.id, db_session)
        ] == [(group.id, PluginInstallationPolicy.AVAILABLE)]
    finally:
        db_session.rollback()
        db_session.execute(
            delete(Integration__UserGroup).where(
                Integration__UserGroup.user_group_id == group.id
            )
        )
        db_session.execute(delete(UserGroup).where(UserGroup.id == group.id))
        db_session.commit()


def test_a_private_user_list_round_trips_and_clears(
    db_session: Session,
    admin: User,
    make_test_user: MakeTestUser,
    created: list[int],
) -> None:
    other = make_test_user("mcp-alias-other")
    server_id = _upsert(
        db_session, admin, created, is_public=False, users=[admin.id, other.id]
    )
    server = mcp_api.get_mcp_server_alias(server_id, db_session, admin)
    assert server.is_public is False
    assert sorted(server.users) == sorted([admin.id, other.id])

    _upsert(
        db_session,
        admin,
        created,
        is_public=False,
        users=[],
        existing_server_id=server_id,
    )
    assert mcp_api.get_mcp_server_alias(server_id, db_session, admin).users == []


def test_a_private_server_that_turns_public_loses_its_groups(
    db_session: Session, admin: User, created: list[int]
) -> None:
    group = make_group(db_session)
    db_session.commit()
    try:
        server_id = _upsert(
            db_session, admin, created, is_public=False, groups=[group.id]
        )
        server = mcp_api.get_mcp_server_alias(server_id, db_session, admin)
        assert server.groups == [group.id]

        mcp_api.update_mcp_server_alias(
            server_id, MCPServerSimpleUpdateRequest(is_public=True), db_session, admin
        )
        mcp_api.update_mcp_server_alias(
            server_id, MCPServerSimpleUpdateRequest(is_public=False), db_session, admin
        )

        server = mcp_api.get_mcp_server_alias(server_id, db_session, admin)
        assert (server.is_public, server.groups) == (False, [])
        assert (
            load_integration_group_settings(
                _integration(db_session, server_id).id, db_session
            )
            == []
        )
    finally:
        db_session.rollback()
        db_session.execute(
            delete(Integration__UserGroup).where(
                Integration__UserGroup.user_group_id == group.id
            )
        )
        db_session.execute(delete(UserGroup).where(UserGroup.id == group.id))
        db_session.commit()


def test_a_public_edit_keeps_the_user_grants_of_a_public_server(
    db_session: Session,
    admin: User,
    make_test_user: MakeTestUser,
    created: list[int],
) -> None:
    other = make_test_user("mcp-alias-granted")
    server_id = _upsert(db_session, admin, created)
    integration = _integration(db_session, server_id)
    admin_api.set_integration_availability(
        integration.id,
        IntegrationAvailabilityUpdate(
            state=IntegrationAvailability.AVAILABLE,
            group_settings=[],
            added_user_ids=[other.id],
        ),
        admin,
        db_session,
    )

    def granted() -> list[object]:
        return [
            grant.user_id
            for grant in load_integration_user_grants(integration.id, db_session)
        ]

    mcp_api.update_mcp_server_alias(
        server_id, MCPServerSimpleUpdateRequest(is_public=True), db_session, admin
    )
    assert granted() == [other.id]

    # A private server that turns public loses its user grants.
    mcp_api.update_mcp_server_alias(
        server_id,
        MCPServerSimpleUpdateRequest(is_public=False, users=[other.id]),
        db_session,
        admin,
    )
    mcp_api.update_mcp_server_alias(
        server_id, MCPServerSimpleUpdateRequest(is_public=True), db_session, admin
    )
    assert granted() == []


def test_agent_tool_ids_round_trip_through_the_integration_links(
    db_session: Session, admin: User, created: list[int]
) -> None:
    tool = tool_api.create_custom_tool(
        CustomToolCreate(
            name=f"agent-tool-{uuid4().hex[:8]}",
            description="",
            definition=OPENAPI_SPEC,
            passthrough_auth=False,
        ),
        db_session,
        admin,
    )
    integration = get_integration_by_kind_row(Integration.tool_id, tool.id, db_session)
    assert integration is not None
    created.append(integration.id)

    def request(tool_ids: list[int], name: str) -> PersonaUpsertRequest:
        return PersonaUpsertRequest(
            name=name,
            description="",
            system_prompt="",
            task_prompt="",
            datetime_aware=False,
            document_set_ids=[],
            tool_ids=tool_ids,
            is_public=True,
        )

    name = f"agent-{uuid4().hex[:8]}"
    agent = persona_api.create_persona(request([tool.id], name), admin, db_session)
    assert [t.id for t in agent.tools] == [tool.id]
    assert [
        t.id for t in persona_api.get_persona(agent.id, admin, db_session).tools
    ] == [tool.id]
    assert len(list_persona_link_settings(db_session, agent.id)) == 1

    updated = persona_api.update_persona(agent.id, request([], name), admin, db_session)
    assert updated.tools == []
    assert list_persona_link_settings(db_session, agent.id) == {}
    # The integration stays; only the link of the agent goes.
    assert db_session.get(Integration, integration.id) is not None


def test_agent_mcp_tool_ids_round_trip_and_change_the_selection(
    db_session: Session, admin: User, created: list[int]
) -> None:
    server_id = _upsert(db_session, admin, created)
    alpha, beta = (
        Tool(name=name, description="", mcp_server_id=server_id, user_id=admin.id)
        for name in ("alpha", "beta")
    )
    db_session.add_all([alpha, beta])
    actions = {
        name: IntegrationAction(
            integration_id=_integration(db_session, server_id).id,
            key=name,
            source=IntegrationActionSource.MCP,
            display_name=name,
            mcp_server_id=server_id,
        )
        for name in ("alpha", "beta")
    }
    db_session.add_all(actions.values())
    db_session.commit()

    def request(tool_ids: list[int], name: str) -> PersonaUpsertRequest:
        return PersonaUpsertRequest(
            name=name,
            description="",
            system_prompt="",
            task_prompt="",
            datetime_aware=False,
            document_set_ids=[],
            tool_ids=tool_ids,
            is_public=True,
        )

    def links() -> list[ActionSettings]:
        return list(list_persona_link_settings(db_session, agent.id).values())

    name = f"agent-{uuid4().hex[:8]}"
    agent = persona_api.create_persona(request([alpha.id], name), admin, db_session)
    assert [t.id for t in agent.tools] == [alpha.id]

    both = persona_api.update_persona(
        agent.id, request([alpha.id, beta.id], name), admin, db_session
    )
    assert sorted(t.id for t in both.tools) == sorted([alpha.id, beta.id])
    assert links() == [
        ActionSettings(
            default=LinkValue.BLOCKED,
            actions={action.id: LinkValue.INHERIT for action in actions.values()},
        )
    ]

    beta_only = persona_api.update_persona(
        agent.id, request([beta.id], name), admin, db_session
    )
    assert [t.id for t in beta_only.tools] == [beta.id]

    cleared = persona_api.update_persona(agent.id, request([], name), admin, db_session)
    assert cleared.tools == []
    assert links() == []


def test_a_private_server_lists_each_group_with_access(
    db_session: Session, admin: User, created: list[int]
) -> None:
    """The legacy view has no group settings, so it lists a group whose own
    setting gives access. A legacy edit keeps the setting."""
    group = make_group(db_session)
    db_session.commit()
    try:
        server_id = _upsert(db_session, admin, created)
        integration = _integration(db_session, server_id)
        admin_api.set_integration_availability(
            integration.id,
            IntegrationAvailabilityUpdate(
                state=IntegrationAvailability.AVAILABLE,
                group_settings=[
                    IntegrationGroupSettingChange(
                        group_id=group.id, state=IntegrationAvailability.AVAILABLE
                    )
                ],
            ),
            admin,
            db_session,
        )

        # A public server lists no groups, so a Terraform plan with
        # groups=[] converges.
        server = mcp_api.get_mcp_server_alias(server_id, db_session, admin)
        assert (server.is_public, server.groups) == (True, [])

        mcp_api.update_mcp_server_alias(
            server_id,
            MCPServerSimpleUpdateRequest(is_public=False),
            db_session,
            admin,
        )
        server = mcp_api.get_mcp_server_alias(server_id, db_session, admin)
        assert (server.is_public, server.groups) == (False, [group.id])

        # A share-only edit keeps the group setting.
        mcp_api.update_mcp_server_alias(
            server_id,
            MCPServerSimpleUpdateRequest(users=[admin.id]),
            db_session,
            admin,
        )
        assert [
            setting.group_id
            for setting in load_integration_group_settings(integration.id, db_session)
        ] == [group.id]

        # The legacy groups are each group with access, so groups=[] takes
        # the access away, setting and all.
        mcp_api.update_mcp_server_alias(
            server_id,
            MCPServerSimpleUpdateRequest(groups=[]),
            db_session,
            admin,
        )
        assert load_integration_group_settings(integration.id, db_session) == []
        server = mcp_api.get_mcp_server_alias(server_id, db_session, admin)
        assert server.groups == []
    finally:
        db_session.rollback()
        db_session.execute(
            delete(Integration__UserGroup).where(
                Integration__UserGroup.user_group_id == group.id
            )
        )
        db_session.execute(delete(UserGroup).where(UserGroup.id == group.id))
        db_session.commit()


def test_tool_ids_of_two_servers_of_one_integration_give_one_link(
    db_session: Session, admin: User, created: list[int]
) -> None:
    """Old tool ids that name tools of two servers of one integration give
    one link of the integration, with the actions of both."""
    integration, first = make_mcp_integration(db_session, tools=("search",))
    created.append(integration.id)
    second = create_mcp_server_row__no_commit(
        integration_id=integration.id,
        name="other",
        description=None,
        owner_email=admin.email,
        server_url=f"https://{uuid4().hex[:8]}.example.com/mcp",
        transport=MCPTransport.STREAMABLE_HTTP,
        sends_chat_file_ids=False,
        db_session=db_session,
    )
    replace_integration_actions__no_commit(
        integration.id,
        [IntegrationActionSource.MCP],
        [
            IntegrationActionSpec(
                key="search",
                source=IntegrationActionSource.MCP,
                display_name="Search",
                description=None,
                read_only=True,
                default_policy=IntegrationActionPolicyValue.ALLOW,
                mcp_server_id=second.id,
            )
        ],
        db_session,
        authoritative=False,
    )
    db_session.commit()
    tools = [
        Tool(id=-1, name="search", mcp_server_id=first.id),
        Tool(id=-2, name="search", mcp_server_id=second.id),
    ]

    [link] = legacy_tool_integration_links(tools, db_session)

    assert link.integration_id == integration.id
    assert set(link.action_settings.actions) == {
        stored_action_id(db_session, integration.id, "search", mcp_server_id=server.id)
        for server in (first, second)
    }
