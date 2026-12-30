"""Admin routes of integrations. A scoped action manager reaches them too
and manages only the private integrations that it owns."""

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from onyx.auth.permissions import require_permission
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import Permission, PluginInstallationPolicy
from onyx.db.integration_connection import delete_connection__no_commit
from onyx.db.models import Integration, User
from onyx.integrations.connection_test import (
    check_api_key_fields,
    run_connection_test__no_commit,
)
from onyx.integrations.connections import (
    IntegrationStatus,
    integration_catalog_entry,
)
from onyx.integrations.index_presets import index_preset_views
from onyx.integrations.models import RequestedServer
from onyx.integrations.oauth import MANUAL_OAUTH_REDIRECT_URI
from onyx.integrations.plugin_needs import requested_servers
from onyx.integrations.service import (
    admin_actions,
    admin_detail,
    admin_setup_reason,
    create_integration__no_commit,
    delete_integration_for_user__no_commit,
    get_manageable_integration,
    get_viewable_integration,
    import_openapi_document,
    introspect_graphql_endpoint,
    link_server_url__no_commit,
    list_admin_integrations,
    load_unloaded_mcp_actions,
    organization_status,
    refresh_actions__no_commit,
    refuse_disconnect_while_required,
    refuse_wider_access_while_needs_setup,
    save_connection_fields__no_commit,
    set_admin_actions__no_commit,
    set_availability__no_commit,
    unlink_server_url__no_commit,
    update_integration__no_commit,
)
from onyx.server.features.integrations.models import (
    AdminIntegration,
    AdminIntegrationDetail,
    ConnectionFieldsRequest,
    ConnectionTestResult,
    GraphQLConfigInput,
    GraphQLIntrospectRequest,
    IndexPresetView,
    IntegrationActionsResponse,
    IntegrationActionsUpdate,
    IntegrationAvailability,
    IntegrationAvailabilityUpdate,
    IntegrationCreate,
    IntegrationUpdate,
    OpenApiConfigView,
    OpenApiEndpointsRequest,
    ServerUrlRequest,
)

router = APIRouter(prefix="/admin/integrations")


_manager = require_permission(Permission.MANAGE_ACTIONS, allow_scope=True)


@router.get("")
def list_integrations_admin(
    user: User = Depends(_manager),
    db_session: Session = Depends(get_session),
) -> list[AdminIntegration]:
    return list_admin_integrations(user, db_session)


@router.get("/requested")
def list_requested_integrations(
    user: User = Depends(require_permission(Permission.MANAGE_ACTIONS)),
    db_session: Session = Depends(get_session),
) -> list[RequestedServer]:
    return requested_servers(user, db_session)


@router.get("/index-presets")
def list_index_presets(
    _: User = Depends(require_permission(Permission.MANAGE_ACTIONS)),
) -> list[IndexPresetView]:
    """The sources whose index-only integration Onyx can set up from a
    client ID and secret: POST /admin/integrations with
    ``{"shape": "index_only", "source": ...}``."""
    return index_preset_views(MANUAL_OAUTH_REDIRECT_URI)


@router.post("/openapi-import")
def import_openapi_spec(
    request: OpenApiEndpointsRequest,
    _: User = Depends(_manager),
) -> OpenApiConfigView:
    return import_openapi_document(request)


@router.post("/graphql-introspect")
def introspect_graphql(
    request: GraphQLIntrospectRequest,
    _: User = Depends(_manager),
) -> GraphQLConfigInput:
    return introspect_graphql_endpoint(request)


def _connect_with_fields__no_commit(
    integration: Integration,
    user: User | None,
    fields: dict[str, str],
    db_session: Session,
) -> None:
    """Check the key against the saved sign-in, then save the connection of
    ``user``, or of the organization when ``user`` is None. A refused key
    raises before anything is saved."""
    db_session.flush()
    check_api_key_fields(integration, user, fields, db_session)
    save_connection_fields__no_commit(integration, user, fields, db_session)


@router.post("")
def create_integration(
    request: IntegrationCreate,
    user: User = Depends(_manager),
    db_session: Session = Depends(get_session),
) -> AdminIntegrationDetail:
    return create_and_commit(request, user, db_session)


def create_and_commit(
    request: IntegrationCreate,
    user: User,
    db_session: Session,
    *,
    personal: bool = False,
) -> AdminIntegrationDetail:
    integration = create_integration__no_commit(
        user, request, db_session, personal=personal
    )
    if request.organization_fields:
        _connect_with_fields__no_commit(
            integration, None, request.organization_fields, db_session
        )
    if request.user_fields:
        _connect_with_fields__no_commit(
            integration, user, request.user_fields, db_session
        )
    if integration.installation_policy == PluginInstallationPolicy.REQUIRED or any(
        setting.state is IntegrationAvailability.REQUIRED
        for setting in request.group_settings
    ):
        # The gate would block each user on an integration nobody can use.
        db_session.flush()
        refuse_wider_access_while_needs_setup(
            admin_setup_reason(integration, db_session),
            "Create this integration with a lower install setting. Finish its "
            "setup, then make it Required.",
        )
    db_session.commit()
    if personal or integration_catalog_entry(integration, db_session) is not None:
        # A catalog app: the MCP servers that list their tools with no
        # sign-in, as Google's do, give them now. A personal integration gets
        # no connection test after Add, so its actions load here.
        load_unloaded_mcp_actions(integration.id, user, db_session)
    return admin_detail(user, integration, db_session)


@router.get("/{integration_id}")
def get_integration_admin(
    integration_id: int,
    user: User = Depends(_manager),
    db_session: Session = Depends(get_session),
) -> AdminIntegrationDetail:
    integration = get_viewable_integration(user, integration_id, db_session)
    return admin_detail(user, integration, db_session)


@router.patch("/{integration_id}")
def update_integration(
    integration_id: int,
    request: IntegrationUpdate,
    user: User = Depends(_manager),
    db_session: Session = Depends(get_session),
) -> AdminIntegrationDetail:
    integration = update_integration__no_commit(
        user, integration_id, request, db_session
    )
    if request.organization_fields:
        _connect_with_fields__no_commit(
            integration, None, request.organization_fields, db_session
        )
    db_session.commit()
    if request.organization_fields:
        # As a connect on its own route: the actions of the account load now.
        load_unloaded_mcp_actions(integration_id, user, db_session)
    return admin_detail(user, integration, db_session)


@router.delete("/{integration_id}", status_code=204)
def delete_integration(
    integration_id: int,
    user: User = Depends(_manager),
    db_session: Session = Depends(get_session),
) -> Response:
    delete_integration_for_user__no_commit(user, integration_id, db_session)
    db_session.commit()
    return Response(status_code=204)


@router.put("/{integration_id}/availability")
def set_integration_availability(
    integration_id: int,
    request: IntegrationAvailabilityUpdate,
    user: User = Depends(_manager),
    db_session: Session = Depends(get_session),
) -> AdminIntegrationDetail:
    integration = get_manageable_integration(
        user, integration_id, db_session, lock=True
    )
    set_availability__no_commit(user, integration, request, db_session)
    db_session.commit()
    return admin_detail(user, integration, db_session)


@router.get("/{integration_id}/actions")
def get_integration_actions(
    integration_id: int,
    user: User = Depends(_manager),
    db_session: Session = Depends(get_session),
) -> IntegrationActionsResponse:
    integration = get_viewable_integration(user, integration_id, db_session)
    return admin_actions(integration, db_session)


@router.put("/{integration_id}/actions")
def set_integration_actions(
    integration_id: int,
    request: IntegrationActionsUpdate,
    user: User = Depends(_manager),
    db_session: Session = Depends(get_session),
) -> IntegrationActionsResponse:
    integration = get_manageable_integration(
        user, integration_id, db_session, lock=True
    )
    set_admin_actions__no_commit(integration, request, db_session)
    db_session.commit()
    return admin_actions(integration, db_session)


@router.post("/{integration_id}/actions/refresh")
def refresh_integration_actions(
    integration_id: int,
    user: User = Depends(_manager),
    db_session: Session = Depends(get_session),
) -> IntegrationActionsResponse:
    integration = get_manageable_integration(user, integration_id, db_session)
    refresh_actions__no_commit(user, integration, db_session)
    db_session.commit()
    return admin_actions(integration, db_session)


@router.put("/{integration_id}/server-urls")
def link_integration_server_url(
    integration_id: int,
    request: ServerUrlRequest,
    user: User = Depends(_manager),
    db_session: Session = Depends(get_session),
) -> list[str]:
    integration = get_manageable_integration(
        user, integration_id, db_session, lock=True
    )
    urls = link_server_url__no_commit(integration, request.url)
    db_session.commit()
    return urls


@router.delete("/{integration_id}/server-urls")
def unlink_integration_server_url(
    integration_id: int,
    url: str,
    user: User = Depends(_manager),
    db_session: Session = Depends(get_session),
) -> list[str]:
    integration = get_manageable_integration(
        user, integration_id, db_session, lock=True
    )
    urls = unlink_server_url__no_commit(integration, url)
    db_session.commit()
    return urls


@router.post("/{integration_id}/test")
def test_integration_connection(
    integration_id: int,
    action_id: int | None = None,
    user: User = Depends(_manager),
    db_session: Session = Depends(get_session),
) -> ConnectionTestResult:
    integration = get_manageable_integration(user, integration_id, db_session)
    result = run_connection_test__no_commit(user, integration, action_id, db_session)
    db_session.commit()
    return result


@router.put("/{integration_id}/organization-connection")
def save_organization_connection(
    integration_id: int,
    request: ConnectionFieldsRequest,
    user: User = Depends(_manager),
    db_session: Session = Depends(get_session),
) -> IntegrationStatus:
    integration = get_manageable_integration(user, integration_id, db_session)
    _connect_with_fields__no_commit(integration, None, request.fields, db_session)
    db_session.commit()
    load_unloaded_mcp_actions(integration_id, user, db_session)
    return organization_status(integration, db_session)


@router.delete("/{integration_id}/organization-connection")
def delete_organization_connection(
    integration_id: int,
    user: User = Depends(_manager),
    db_session: Session = Depends(get_session),
) -> IntegrationStatus:
    integration = get_manageable_integration(user, integration_id, db_session)
    refuse_disconnect_while_required(integration, db_session)
    delete_connection__no_commit(db_session, integration.id, None)
    db_session.commit()
    return organization_status(integration, db_session)
