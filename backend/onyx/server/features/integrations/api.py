"""Member routes of integrations: the list with status, the user's on/off
choice, connect and disconnect, the Always allow choices, the agent catalog
and the integrations of an agent. An admin gives an organization integration
to people through PUT /admin/integrations/{id}/availability."""

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from onyx.auth.permissions import require_permission
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import IntegrationAuthMode, Permission
from onyx.db.integration import lock_integration__no_commit
from onyx.db.models import User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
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
    admin_detail,
    agent_catalog,
    catalog_sign_in_scopes,
    catalog_views,
    check_can_set_up_catalog_entry_personally,
    delete_integration_for_user__no_commit,
    get_manageable_integration,
    get_member_integration,
    list_member_integrations,
    load_unloaded_mcp_actions,
    member_detail,
    member_view,
    save_connection_fields__no_commit,
    set_action_grants__no_commit,
    update_integration__no_commit,
)
from onyx.server.features.integrations import admin_api
from onyx.server.features.integrations.models import (
    ActionGrantsResponse,
    ActionGrantsUpdate,
    AdminIntegrationDetail,
    AgentIntegrationOption,
    CatalogIntegrationView,
    ConnectionFieldsRequest,
    GraphQLConfigInput,
    GraphQLIntrospectRequest,
    IntegrationAvailability,
    IntegrationCreate,
    IntegrationEnableRequest,
    IntegrationUpdate,
    McpServerConfigInput,
    MemberIntegration,
    MemberIntegrationDetail,
    OpenApiConfigView,
    OpenApiEndpointsRequest,
)
from onyx.server.utils import bounded_body_route

# A spec, its endpoint lines and their JSON escapes fit. The service checks
# the 5 MB limit of each one after the parse.
_MAX_REQUEST_BYTES = 20 * 1024 * 1024
router = APIRouter(
    prefix="/integrations", route_class=bounded_body_route(_MAX_REQUEST_BYTES)
)
action_policies_router = APIRouter(prefix="/action-policies")
mobile_plugins_router = APIRouter(prefix="/plugins")

_member = require_permission(Permission.BASIC_ACCESS)
_manager = require_permission(Permission.MANAGE_ACTIONS, allow_scope=True)
_creator = require_permission(Permission.CREATE_INTEGRATIONS)
_spec_reader = require_permission(Permission.CREATE_INTEGRATIONS, allow_scope=True)


@router.post("/openapi")
def import_openapi_spec(
    request: OpenApiEndpointsRequest, user: User = Depends(_spec_reader)
) -> OpenApiConfigView:
    return admin_api.import_openapi_spec(request, user)


@router.post("/graphql")
def introspect_graphql(
    request: GraphQLIntrospectRequest, user: User = Depends(_spec_reader)
) -> GraphQLConfigInput:
    return admin_api.introspect_graphql(request, user)


_ORGANIZATION_SIGN_IN_REFUSED = (
    "Your own integration signs in with your own key or account. One key "
    "or account for the organization is set up in the Admin panel."
)


def _refuse_organization_sign_in(auth_mode: IntegrationAuthMode | None) -> None:
    """A private integration signs in as its creator. Organization
    credentials (one key, one OAuth account, machine to machine) are set up
    only on the admin routes."""
    if auth_mode is IntegrationAuthMode.SHARED:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, _ORGANIZATION_SIGN_IN_REFUSED)


@router.post("")
def create_own_integration(
    request: IntegrationCreate,
    user: User = Depends(_creator),
    db_session: Session = Depends(get_session),
) -> AdminIntegrationDetail:
    _refuse_organization_sign_in(request.auth_mode)
    if request.organization_fields:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, _ORGANIZATION_SIGN_IN_REFUSED)
    config = request.config
    if isinstance(config, McpServerConfigInput) and config.catalog_key is not None:
        check_can_set_up_catalog_entry_personally(user, config.catalog_key)
    # Off: only its creator, as its owner, gets it, and it is on for them.
    private = request.model_copy(update={"state": IntegrationAvailability.OFF})
    return admin_api.create_and_commit(private, user, db_session, personal=True)


@router.get("/{integration_id}/configuration")
def get_own_integration_configuration(
    integration_id: int,
    user: User = Depends(_creator),
    db_session: Session = Depends(get_session),
) -> AdminIntegrationDetail:
    """The settings of the caller's own private integration, for its
    Configuration tab in Customize."""
    integration = get_manageable_integration(
        user, integration_id, db_session, own_private=True
    )
    return admin_detail(user, integration, db_session, own_private=True)


@router.patch("/{integration_id}")
def update_own_integration(
    integration_id: int,
    request: IntegrationUpdate,
    user: User = Depends(_creator),
    db_session: Session = Depends(get_session),
) -> AdminIntegrationDetail:
    # The checks below must read the state that the lock protects: an admin
    # can share the integration between an unlocked read and the update.
    lock_integration__no_commit(integration_id, db_session)
    # Only the caller's own private integration. Manager rights stay on the
    # admin routes, where the token must allow manage:actions.
    integration = get_manageable_integration(
        user, integration_id, db_session, own_private=True
    )
    fields = request.model_fields_set
    auth_mode = (
        request.auth_mode
        if "auth_mode" in fields and request.auth_mode is not None
        else integration.auth_mode
    )
    auth_method = (
        request.auth_method if "auth_method" in fields else integration.auth_method
    )
    # An integration saved with organization credentials before this rule
    # keeps them; only a change to them is refused. A new OAuth client is
    # such a change, also with the same sign-in method.
    if (auth_mode, auth_method) != (
        integration.auth_mode,
        integration.auth_method,
    ) or (request.oauth_client is not None and "oauth_client" in fields):
        _refuse_organization_sign_in(auth_mode)
    if request.organization_fields:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, _ORGANIZATION_SIGN_IN_REFUSED)
    updated = update_integration__no_commit(
        user, integration_id, request, db_session, own_private=True
    )
    db_session.commit()
    return admin_detail(user, updated, db_session, own_private=True)


@router.delete("/{integration_id}", status_code=204)
def delete_own_integration(
    integration_id: int,
    user: User = Depends(_creator),
    db_session: Session = Depends(get_session),
) -> Response:
    delete_integration_for_user__no_commit(
        user, integration_id, db_session, own_private=True
    )
    db_session.commit()
    return Response(status_code=204)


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
    up an entry for the organization through POST /admin/integrations. A
    user who creates integrations, a manager too, sets one up as their own
    private integration through POST /integrations."""
    return catalog_views(user)


@router.get("/catalog/{key}/scopes")
def get_catalog_sign_in_scopes(
    key: str,
    products: list[str] = Query(default_factory=list),
    user: User = Depends(_member),
) -> list[str]:
    """The scopes that a sign-in with the organization's own OAuth client
    asks for, for these products of the catalog entry, so an admin can add
    them to the client in the vendor's console. Only a user who can set up
    the entry reads them."""
    return catalog_sign_in_scopes(user, key, products)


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
