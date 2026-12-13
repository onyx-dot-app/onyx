"""Member routes of integrations: the list with status, the user's on/off
choice, connect and disconnect, the Always allow choices, the agent catalog
and the integrations of an agent. An admin gives an organization integration
to people through PUT /admin/integrations/{id}/availability."""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from onyx.auth.permissions import require_permission
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import Permission
from onyx.db.models import User
from onyx.integrations.access import (
    agent_integration_ids_for_user,
    set_member_switch__no_commit,
)
from onyx.integrations.connection_test import check_api_key_fields
from onyx.integrations.connections import (
    IntegrationStatus,
    integration_status,
)
from onyx.integrations.plugin_needs import with_plugin_users
from onyx.integrations.service import (
    action_grants,
    agent_catalog,
    catalog_views,
    get_member_integration,
    list_member_integrations,
    load_unloaded_mcp_actions,
    member_detail,
    member_view,
    save_connection_fields__no_commit,
    set_action_grants__no_commit,
)
from onyx.server.features.integrations.models import (
    ActionGrantsResponse,
    ActionGrantsUpdate,
    AgentIntegrationOption,
    CatalogIntegrationView,
    ConnectionFieldsRequest,
    IntegrationEnableRequest,
    MemberIntegration,
    MemberIntegrationDetail,
)

router = APIRouter(prefix="/integrations")
action_policies_router = APIRouter(prefix="/action-policies")
mobile_plugins_router = APIRouter(prefix="/plugins")

_member = require_permission(Permission.BASIC_ACCESS)
_manager = require_permission(Permission.MANAGE_ACTIONS, allow_scope=True)


@router.get("")
def list_integrations_for_member(
    user: User = Depends(_member),
    db_session: Session = Depends(get_session),
) -> list[MemberIntegration]:
    return with_plugin_users(
        user, list_member_integrations(user, db_session), db_session
    )


@router.get("/catalog")
def list_catalog_for_member(
    user: User = Depends(_member),
) -> list[CatalogIntegrationView]:
    """The entries of the Onyx integration catalog. An action manager sets
    up an entry through POST /admin/integrations, as many times as needed."""
    return catalog_views(user)


@router.get("/agent-catalog")
def get_agent_catalog(
    user: User = Depends(_member),
    db_session: Session = Depends(get_session),
) -> list[AgentIntegrationOption]:
    return agent_catalog(user, db_session)


@router.get("/agents/{persona_id}")
def get_agent_integration_ids(
    persona_id: int,
    # An anonymous chat reads its integrations too: only those open to
    # everyone (agent_integration_ids_for_user).
    user: User = Depends(
        require_permission(Permission.READ_CHAT, allow_anonymous=True)
    ),
    db_session: Session = Depends(get_session),
) -> list[int]:
    """The integrations that a chat of the agent uses for the user."""
    return agent_integration_ids_for_user(user, persona_id, db_session)


@mobile_plugins_router.get("/agents/{persona_id}")
def get_agent_integration_ids_for_mobile(
    persona_id: int,
    user: User = Depends(_member),
    db_session: Session = Depends(get_session),
) -> list[str]:
    """The integration ids as text. The mobile app sends each one back in a
    ``plugin`` tool option."""
    return [
        str(integration_id)
        for integration_id in agent_integration_ids_for_user(
            user, persona_id, db_session
        )
    ]


@router.get("/{integration_id}")
def get_integration_for_member(
    integration_id: int,
    user: User = Depends(_member),
    db_session: Session = Depends(get_session),
) -> MemberIntegrationDetail:
    integration = get_member_integration(user, integration_id, db_session)
    [view] = with_plugin_users(
        user, [member_view(user, integration, db_session)], db_session
    )
    return member_detail(user, integration, view, db_session)


@router.put("/{integration_id}/enabled")
def set_integration_enabled(
    integration_id: int,
    request: IntegrationEnableRequest,
    user: User = Depends(_member),
    db_session: Session = Depends(get_session),
) -> MemberIntegration:
    """Connect or Disconnect an integration."""
    integration = get_member_integration(user, integration_id, db_session)
    set_member_switch__no_commit(user, integration, request.enabled, db_session)
    db_session.commit()
    return member_view(user, integration, db_session)


@router.put("/{integration_id}/connection")
def save_member_connection(
    integration_id: int,
    request: ConnectionFieldsRequest,
    user: User = Depends(_member),
    db_session: Session = Depends(get_session),
) -> IntegrationStatus:
    integration = get_member_integration(user, integration_id, db_session)
    check_api_key_fields(integration, user, request.fields, db_session)
    save_connection_fields__no_commit(integration, user, request.fields, db_session)
    db_session.commit()
    load_unloaded_mcp_actions(integration_id, user, db_session)
    return integration_status(integration, user, db_session)


@router.delete("/{integration_id}/connection")
def delete_member_connection(
    integration_id: int,
    user: User = Depends(_member),
    db_session: Session = Depends(get_session),
) -> MemberIntegration:
    """Disconnect."""
    integration = get_member_integration(user, integration_id, db_session)
    set_member_switch__no_commit(user, integration, False, db_session)
    db_session.commit()
    return member_view(user, integration, db_session)


@action_policies_router.get("/integration/{integration_id}")
def get_action_grants(
    integration_id: int,
    user: User = Depends(_member),
    db_session: Session = Depends(get_session),
) -> ActionGrantsResponse:
    integration = get_member_integration(user, integration_id, db_session)
    return action_grants(user, integration, db_session)


@action_policies_router.put("/integration/{integration_id}")
def save_action_grants(
    integration_id: int,
    request: ActionGrantsUpdate,
    user: User = Depends(_member),
    db_session: Session = Depends(get_session),
) -> ActionGrantsResponse:
    integration = get_member_integration(user, integration_id, db_session)
    set_action_grants__no_commit(user, integration, request.actions, db_session)
    db_session.commit()
    return action_grants(user, integration, db_session)
