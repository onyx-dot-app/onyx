"""Rows for tests of integrations: an integration with its kind row, an
optional OAuth client and actions, its access, an agent link, and policy
rows."""

import json
from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID, uuid4

from pydantic import JsonValue
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.db.enums import (
    ExternalAppType,
    IntegrationActionPolicyValue,
    IntegrationActionSource,
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationKind,
    MCPTransport,
    PluginInstallationPolicy,
)
from onyx.db.external_app import delete_external_app__no_commit
from onyx.db.integration import (
    replace_integration_actions__no_commit,
    write_openapi_document__no_commit,
)
from onyx.db.integration_access import set_integration_preferences__no_commit
from onyx.db.integration_policy import (
    list_persona_link_settings,
    write_persona_integration_links__no_commit,
)
from onyx.db.models import (
    ApiApp,
    ExternalApp,
    Integration,
    Integration__User,
    Integration__UserGroup,
    IntegrationAction,
    IntegrationActionPolicy,
    IntegrationOAuthClient,
    MCPServer,
    Tool,
)
from onyx.integrations.integration_catalog import confirms_actions
from onyx.integrations.kinds.api import sync_integration_actions__no_commit
from onyx.integrations.models import (
    ActionSettings,
    IntegrationActionSpec,
    PersonaIntegrationLink,
    default_action_policy,
)

DEFAULT_INPUT_SCHEMA: dict[str, JsonValue] = {
    "type": "object",
    "properties": {"name": {"type": "string"}},
    "required": ["name"],
}


def _add_integration(
    db_session: Session,
    *,
    kind: IntegrationKind,
    name: str | None,
    auth_mode: IntegrationAuthMode,
    auth_method: IntegrationAuthMethod | None,
    header_template: dict[str, str] | None,
    oauth_client: IntegrationOAuthClient | None = None,
    users_can_save_always_allow: bool = True,
    external_app_id: int | None = None,
    tool_id: int | None = None,
) -> Integration:
    integration = Integration(
        kind=kind,
        name=name or f"integration-{uuid4().hex[:8]}",
        auth_mode=auth_mode,
        auth_method=auth_method,
        header_template=header_template,
        users_can_save_always_allow=users_can_save_always_allow,
        external_app_id=external_app_id,
        tool_id=tool_id,
    )
    db_session.add(integration)
    db_session.flush()
    if oauth_client is not None:
        oauth_client.integration_id = integration.id
        db_session.add(oauth_client)
        db_session.flush()
    return integration


def add_mcp_server(
    db_session: Session,
    *,
    owner: str,
    name: str,
    server_url: str = "https://mcp.example.test/mcp",
    is_public: bool = True,
) -> MCPServer:
    """An MCP server row with an integration that has no sign-in, flushed
    and not committed."""
    integration = _add_integration(
        db_session,
        kind=IntegrationKind.MCP,
        name=name,
        auth_mode=IntegrationAuthMode.NONE,
        auth_method=None,
        header_template=None,
    )
    server = MCPServer(
        integration_id=integration.id,
        owner=owner,
        name=name,
        server_url=server_url,
        is_public=is_public,
    )
    db_session.add(server)
    db_session.flush()
    return server


def make_mcp_integration(
    db_session: Session,
    *,
    server_url: str = "https://mcp.example.test/mcp",
    name: str | None = None,
    tools: Sequence[str] = ("hello",),
    read_only: Mapping[str, bool] | None = None,
    input_schema: dict[str, JsonValue] | None = None,
    output_schema: dict[str, JsonValue] | None = None,
    description: str | None = None,
    auth_mode: IntegrationAuthMode = IntegrationAuthMode.NONE,
    auth_method: IntegrationAuthMethod | None = None,
    header_template: dict[str, str] | None = None,
    users_can_save_always_allow: bool = True,
    oauth_client: IntegrationOAuthClient | None = None,
) -> tuple[Integration, MCPServer]:
    """An MCP server integration whose actions are ``tools``.
    ``oauth_client`` is an unsaved row; this function links and saves it."""
    integration_name = name or f"mcp-{uuid4().hex[:8]}"
    integration = _add_integration(
        db_session,
        kind=IntegrationKind.MCP,
        name=integration_name,
        auth_mode=auth_mode,
        auth_method=auth_method,
        header_template=header_template,
        oauth_client=oauth_client,
        users_can_save_always_allow=users_can_save_always_allow,
    )
    server = MCPServer(
        integration_id=integration.id,
        owner="admin@example.com",
        name=integration_name,
        server_url=server_url,
        transport=MCPTransport.STREAMABLE_HTTP,
    )
    db_session.add(server)
    db_session.flush()
    replace_integration_actions__no_commit(
        integration.id,
        [IntegrationActionSource.MCP],
        [
            IntegrationActionSpec(
                key=tool,
                source=IntegrationActionSource.MCP,
                display_name=tool.title(),
                description=description or f"The {tool} tool.",
                read_only=(read_only or {}).get(tool),
                default_policy=default_action_policy(
                    (read_only or {}).get(tool), confirms_actions(server_url)
                ),
                input_schema=(
                    input_schema if input_schema is not None else DEFAULT_INPUT_SCHEMA
                ),
                output_schema=output_schema,
                mcp_server_id=server.id,
            )
            for tool in tools
        ],
        db_session,
        authoritative=True,
    )
    db_session.commit()
    return integration, server


def make_app_integration(
    db_session: Session,
    *,
    name: str | None = None,
    app_type: ExternalAppType = ExternalAppType.CUSTOM,
    upstream_url_patterns: list[str] | None = None,
    auth_template: dict[str, Any] | None = None,
    organization_credentials: dict[str, Any] | None = None,
    auth_mode: IntegrationAuthMode = IntegrationAuthMode.NONE,
    auth_method: IntegrationAuthMethod | None = None,
    header_template: dict[str, str] | None = None,
    oauth_client: IntegrationOAuthClient | None = None,
) -> tuple[Integration, ExternalApp]:
    """An external app integration: a preset (``app_type``) or a CUSTOM app,
    with the actions that its kind finds. ``oauth_client`` is an unsaved row;
    this function links and saves it."""
    app_name = name or f"app-{uuid4().hex[:8]}"
    app = ExternalApp(
        name=app_name,
        app_type=app_type,
        enabled=True,
        upstream_url_patterns=upstream_url_patterns or [],
        auth_template=auth_template or {},
        organization_credentials=organization_credentials or {},
    )
    db_session.add(app)
    db_session.flush()
    integration = _add_integration(
        db_session,
        kind=IntegrationKind.API,
        name=app_name,
        auth_mode=auth_mode,
        auth_method=auth_method,
        header_template=header_template,
        oauth_client=oauth_client,
        external_app_id=app.id,
    )
    sync_integration_actions__no_commit(integration, db_session)
    db_session.commit()
    return integration, app


def make_openapi_integration(
    db_session: Session,
    *,
    openapi_schema: dict[str, Any],
    name: str | None = None,
    auth_mode: IntegrationAuthMode = IntegrationAuthMode.NONE,
    auth_method: IntegrationAuthMethod | None = None,
    header_template: dict[str, str] | None = None,
) -> tuple[Integration, Tool]:
    tool = Tool(
        name=f"openapi-{uuid4().hex[:8]}",
        description="OpenAPI tool",
        openapi_schema=openapi_schema,
        enabled=True,
        passthrough_auth=False,
    )
    db_session.add(tool)
    db_session.flush()
    integration = _add_integration(
        db_session,
        kind=IntegrationKind.API,
        name=name,
        auth_mode=auth_mode,
        auth_method=auth_method,
        header_template=header_template,
        tool_id=tool.id,
    )
    write_openapi_document__no_commit(
        integration, json.dumps(openapi_schema), openapi_schema, db_session
    )
    sync_integration_actions__no_commit(integration, db_session)
    db_session.commit()
    return integration, tool


def set_integration_access(
    db_session: Session,
    integration: Integration,
    *,
    installation_policy: PluginInstallationPolicy = (
        PluginInstallationPolicy.NOT_AVAILABLE
    ),
    owner_user_id: UUID | None = None,
    granted_user_ids: Sequence[UUID] = (),
    available_group_ids: Sequence[int] = (),
) -> None:
    """Set the creator and the company install setting of the integration,
    give it to each user, and make it Available to each group. A Not
    available integration is also given to its creator, as the upgrade gives
    each private integration to its owner."""
    integration.owner_user_id = owner_user_id
    integration.installation_policy = installation_policy
    granted = set(granted_user_ids)
    if (
        owner_user_id is not None
        and installation_policy is PluginInstallationPolicy.NOT_AVAILABLE
    ):
        granted.add(owner_user_id)
    db_session.add_all(
        Integration__User(integration_id=integration.id, user_id=user_id)
        for user_id in sorted(granted)
    )
    db_session.add_all(
        Integration__UserGroup(
            integration_id=integration.id,
            user_group_id=group_id,
            installation_policy=PluginInstallationPolicy.AVAILABLE,
        )
        for group_id in available_group_ids
    )
    db_session.commit()


def give_access(
    db_session: Session,
    integrations: Sequence[Integration],
    *,
    for_everyone: bool = True,
    installation_policy: PluginInstallationPolicy | None = None,
    owner_user_id: UUID | None = None,
    turned_on_for: Sequence[UUID] = (),
) -> None:
    """``for_everyone``: each user has access, with ``installation_policy``
    (Available when None). Else the integrations are Off and given only to
    ``owner_user_id``. Each user of ``turned_on_for`` connected them."""
    for integration in integrations:
        set_integration_access(
            db_session,
            integration,
            installation_policy=(
                installation_policy or PluginInstallationPolicy.AVAILABLE
                if for_everyone
                else PluginInstallationPolicy.NOT_AVAILABLE
            ),
            owner_user_id=owner_user_id,
        )
    for user_id in turned_on_for:
        set_integration_preferences__no_commit(
            user_id, [integration.id for integration in integrations], True, db_session
        )
    db_session.commit()


def turn_off_integrations(
    db_session: Session, user_id: UUID, integrations: Sequence[Integration]
) -> None:
    """Save the choice of the user to turn each integration off."""
    set_integration_preferences__no_commit(
        user_id, [integration.id for integration in integrations], False, db_session
    )
    db_session.commit()


def stored_action_id(
    db_session: Session,
    integration_id: int,
    key: str,
    *,
    mcp_server_id: int | None = None,
) -> int:
    """The id of the stored action of the integration with this key (a tool
    of ``mcp_server_id`` when given)."""
    return db_session.scalars(
        select(IntegrationAction.id).where(
            IntegrationAction.integration_id == integration_id,
            IntegrationAction.key == key,
            *(
                []
                if mcp_server_id is None
                else [IntegrationAction.mcp_server_id == mcp_server_id]
            ),
        )
    ).one()


def link_persona(
    db_session: Session,
    persona_id: int,
    integration_id: int,
    action_settings: ActionSettings | None = None,
) -> None:
    """Add the integration to the agent's links, with ``action_settings``
    (by action id). The other links of the agent stay."""
    links = list_persona_link_settings(db_session, persona_id)
    links[integration_id] = action_settings or ActionSettings()
    write_persona_integration_links__no_commit(
        persona_id,
        [
            PersonaIntegrationLink(integration_id=link_id, action_settings=settings)
            for link_id, settings in links.items()
        ],
        db_session,
    )
    db_session.commit()


def set_policy(
    db_session: Session,
    integration_id: int,
    action: int | str | None,
    policy: IntegrationActionPolicyValue,
    *,
    user_id: UUID | None = None,
) -> None:
    """An admin row (no user) or a user's row of an action: its id, or the
    key of the integration's one stored action of that name. None is the
    default row."""
    db_session.add(
        IntegrationActionPolicy(
            integration_id=integration_id,
            action_id=(
                stored_action_id(db_session, integration_id, action)
                if isinstance(action, str)
                else action
            ),
            user_id=user_id,
            policy=policy,
        )
    )
    db_session.commit()


def delete_integrations(db_session: Session, integration_ids: Sequence[int]) -> None:
    """Delete the integrations with their kind rows. The other rows of an
    integration go by cascade."""
    db_session.rollback()
    if not integration_ids:
        return
    integrations = db_session.scalars(
        select(Integration).where(Integration.id.in_(integration_ids))
    ).all()
    app_ids = [i.external_app_id for i in integrations if i.external_app_id]
    tool_ids = [i.tool_id for i in integrations if i.tool_id]
    api_app_ids = [i.api_app_id for i in integrations if i.api_app_id]
    for app_id in app_ids:
        delete_external_app__no_commit(db_session, app_id)
    db_session.execute(delete(Integration).where(Integration.id.in_(integration_ids)))
    db_session.execute(delete(Tool).where(Tool.id.in_(tool_ids)))
    db_session.execute(delete(ApiApp).where(ApiApp.id.in_(api_app_ids)))
    db_session.execute(delete(ExternalApp).where(ExternalApp.id.in_(app_ids)))
    db_session.commit()
