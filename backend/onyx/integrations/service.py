"""The logic of the integration API: who manages an integration, create,
update and delete, the views, the action policies and the connections."""

import json
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any
from urllib.parse import urljoin, urlparse
from uuid import UUID, uuid4

import requests
import urllib3
from graphql import get_introspection_query
from sqlalchemy.orm import Session

from onyx.auth.oauth_token_manager import validate_oauth_endpoint_url
from onyx.auth.permissions import has_global_permission, has_permission
from onyx.cache.factory import get_cache_backend
from onyx.db.connector import fetch_connector_names_for_integration
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    IntegrationActionPolicyValue,
    IntegrationActionSource,
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationKind,
    IntegrationOAuthProviderMode,
    MCPTransport,
    Permission,
    PermissionAuthority,
    PluginInstallationPolicy,
    UsageType,
)
from onyx.db.integration import (
    check_integration_action_ids,
    count_integration_actions,
    create_graphql_app_row__no_commit,
    create_mcp_server_row__no_commit,
    create_openapi_tool_row__no_commit,
    delete_integration__no_commit,
    delete_oauth_client__no_commit,
    get_api_app_for_integration,
    get_integration_by_id,
    insert_integration__no_commit,
    list_integration_actions,
    list_integration_actions_by_id,
    list_integrations,
    list_integrations_by_ids,
    list_mcp_servers,
    list_mcp_servers_by_integration,
    listed_mcp_server_ids,
    loaded_mcp_server_ids,
    lock_integration,
    lock_integration__no_commit,
    mark_actions_unavailable__no_commit,
    rename_kind_row__no_commit,
    replace_integration_actions__no_commit,
    set_integration_description_if_empty__no_commit,
    set_policy_rows__no_commit,
    upsert_oauth_client__no_commit,
    write_openapi_document__no_commit,
)
from onyx.db.integration_access import (
    UserIntegrationState,
    change_integration_user_grants__no_commit,
    group_limited_integration_ids,
    inaccessible_integration_ids,
    integrations_given_to_others,
    integrations_outside_manager_scope,
    is_member_private,
    load_integration_group_settings,
    load_integration_user_grants,
    load_user_integration_states,
    set_integration_group_settings__no_commit,
    set_integration_preferences__no_commit,
    user_can_use_integration,
)
from onyx.db.integration_connection import (
    get_oauth_client,
    get_oauth_clients,
    list_connections,
)
from onyx.db.integration_policy import (
    get_policy_rows,
    list_policy_rows,
)
from onyx.db.models import (
    Integration,
    IntegrationAction,
    IntegrationOAuthClient,
    MCPServer,
    User,
)
from onyx.db.plugin_access import policy_rank
from onyx.db.scheduled_task import record_removed_task_integration__no_commit
from onyx.db.scoped_permissions import users_outside_managed_groups
from onyx.db.users import fetch_users_by_ids
from onyx.db.utils import UNSET
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.access import (
    availability_scope,
    member_access_state,
    set_member_on__no_commit,
)
from onyx.integrations.call_credentials import signed_in
from onyx.integrations.connection_models import (
    LEGACY_SIGN_IN_REJECTED_REASON,
    SCOPE_INSUFFICIENT_REASON,
    SIGN_IN_EXPIRED_REASON,
    SIGN_IN_REJECTED_REASON,
    SIGN_IN_SETTINGS_CHANGED_REASON,
    ConnectionSecret,
    ConnectionState,
    SignInSettings,
    is_entered_client,
    read_connection_secret,
    read_oauth_client,
)
from onyx.integrations.connections import (
    IntegrationStatus,
    MissingHeaderValueError,
    checked_credential_fields,
    connect_client_credentials__no_commit,
    connect_with_fields__no_commit,
    credential_field_keys,
    credential_fields_json,
    default_credential_label,
    has_placeholder,
    header_field_keys,
    header_template_missing,
    integration_catalog_entry,
    integration_statuses,
    mark_sign_in_settings_changed,
    mcp_catalog_entries,
    mcp_sign_in_scopes,
    oauth_client_configured,
    render_headers,
    sign_in_host,
    sign_in_settings_for,
)
from onyx.integrations.index_presets import (
    index_preset,
    index_preset_of,
    with_index_preset,
)
from onyx.integrations.integration_catalog import (
    CATALOG,
    catalog_entry_of,
    catalog_product_of,
    load_mcp_server_config,
    mcp_server_config,
    onyx_client,
    onyx_client_serves,
    product_allowed,
    server_identity,
    uses_onyx_client,
)
from onyx.integrations.kinds.api import (
    ApiKindHandler,
    sync_integration_actions__no_commit,
)
from onyx.integrations.kinds.mcp_server import (
    check_mcp_credential_fields,
    fetch_mcp_actions,
    mcp_action_specs,
    prepare_mcp_actions_fetch,
)
from onyx.integrations.models import (
    CatalogIntegration,
    CatalogProduct,
    EffectivePolicy,
    IntegrationActionSpec,
    McpEndpoint,
    McpServerActions,
    McpServerPlan,
)
from onyx.integrations.openapi_endpoints import (
    EndpointLinesError,
    apply_endpoint_lines,
    detected_sign_in,
    drop_uncallable_operations,
    endpoint_lines,
    keep_operations,
    operation_keys,
    spec_discovery_urls,
)
from onyx.integrations.policy import (
    STORED_TO_EFFECTIVE,
    action_default_policy,
    admin_policy,
    always_asks,
)
from onyx.server.features.integrations.models import (
    AVAILABILITY_OF_POLICY,
    POLICY_OF_AVAILABILITY,
    ActionGrantsResponse,
    AdminIntegration,
    AdminIntegrationDetail,
    AgentIntegrationOption,
    CatalogEntryProduct,
    CatalogIntegrationView,
    CatalogProductView,
    CredentialField,
    GraphQLConfigInput,
    GraphQLIntrospectRequest,
    IndexOnlyConfig,
    IntegrationAccess,
    IntegrationAccessScope,
    IntegrationActionsResponse,
    IntegrationActionsUpdate,
    IntegrationActionView,
    IntegrationAvailability,
    IntegrationAvailabilityUpdate,
    IntegrationConfigInput,
    IntegrationConfigView,
    IntegrationCreate,
    IntegrationGroupSettingView,
    IntegrationShape,
    IntegrationStateReason,
    IntegrationUpdate,
    IntegrationUserGrantView,
    McpServerConfigInput,
    McpServerConfigView,
    MemberAction,
    MemberIntegration,
    MemberIntegrationDetail,
    MemberIntegrationState,
    MemberProductView,
    OAuthClientInput,
    OAuthClientView,
    OpenApiConfigInput,
    OpenApiConfigView,
    OpenApiEndpointsRequest,
)
from onyx.server.features.mcp.client import (
    MCPToolListIncomplete,
    discover_mcp_tools,
    has_auth_rejection_response,
    http_status,
    server_message,
    unfollowed_redirect,
)
from onyx.server.features.mcp.client_metadata import mcp_oauth_redirect_uri
from onyx.server.features.mcp.models import (
    REMOTE_MCP_TRANSPORTS,
    UNSUPPORTED_TRANSPORT_MESSAGE,
    MCPToolListing,
)
from onyx.server.features.mcp.ssrf import validate_mcp_url
from onyx.server.manage.voice.text_utils import strip_markdown_for_tts
from onyx.server.security.models import outbound_ssrf_params, ssrf_error_hint
from onyx.server.security.store import get_security_settings
from onyx.server.usage_limits import check_integration_cap
from onyx.tools.argument_overrides import (
    flatten_root_schema,
    top_level_argument_schemas,
)
from onyx.tools.tool_implementations.api_app.graphql_tool import (
    graphql_error_message,
    introspection_to_sdl,
    looks_like_graphql,
)
from onyx.tools.tool_implementations.api_app.openapi_parsing import (
    check_nesting_depth,
    openapi_server_url,
    openapi_to_url,
    parse_openapi_document,
    validate_openapi_schema,
)
from onyx.tools.tool_implementations.api_app.rest_tool import validate_api_app_url
from onyx.tools.tool_implementations.http_request import (
    ToolRequestError,
    ToolRequestFailure,
    send_tool_request,
)
from onyx.utils.encryption import is_masked_credential, mask_string
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import start_thread_with_context
from onyx.utils.url import (
    BodyReadError,
    BodyReadFailure,
    SSRFException,
    mcp_server_url_problem,
    normalize_mcp_server_url,
    read_bounded_body,
    ssrf_safe_get,
)
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

# The longest description that an MCP server's instructions fill in.
MAX_DESCRIPTION_FROM_INSTRUCTIONS_CHARS = 500
# How often chat loads an MCP server's tools again, per integration.
MCP_ACTIONS_REFRESH_INTERVAL_S = 60 * 60
# The SDK caps a server cache hint at a day, too.
MCP_ACTIONS_MAX_REFRESH_TTL_S = 24 * 60 * 60
_MCP_ACTIONS_REFRESH_KEY_PREFIX = "mcp_actions_refresh:"

_MAX_SPEC_BYTES = 5 * 1024 * 1024
_SPEC_FETCH_TIMEOUT_SECONDS = 15
_NOT_GRAPHQL = "Could not load the schema. This URL is not a GraphQL endpoint."


_TOKEN_METHODS = frozenset(
    {
        IntegrationAuthMethod.OAUTH2,
        IntegrationAuthMethod.API_KEY,
        IntegrationAuthMethod.ONYX_LOGIN,
        IntegrationAuthMethod.CLIENT_CREDENTIALS,
    }
)
# Sign-in methods that keep their settings in an OAuth client row.
_OAUTH_CLIENT_METHODS = frozenset(
    {IntegrationAuthMethod.OAUTH2, IntegrationAuthMethod.CLIENT_CREDENTIALS}
)


def is_off(integration: Integration) -> bool:
    """The company setting is Off: only the granted users and groups get it."""
    return integration.installation_policy == PluginInstallationPolicy.NOT_AVAILABLE


def managed_integration_ids(
    user: User, integrations: Collection[Integration], db_session: Session
) -> set[int]:
    """The integrations that ``user`` manages. An organization-wide action
    manager manages each one. A scoped manager manages the ones that it added
    while they are Off and each of their grants and group settings is within
    the groups that it manages."""
    authority = has_permission(user, Permission.MANAGE_ACTIONS)
    if authority is PermissionAuthority.GLOBAL:
        return {integration.id for integration in integrations}
    if authority is PermissionAuthority.NONE:
        return set()
    added = [
        integration.id
        for integration in integrations
        if integration.owner_user_id == user.id and is_off(integration)
    ]
    return set(added) - integrations_outside_manager_scope(user, added, db_session)


def manages_integration(
    user: User, integration: Integration, db_session: Session
) -> bool:
    return integration.id in managed_integration_ids(user, [integration], db_session)


def own_private_integration_ids(
    user: User, integrations: Collection[Integration], db_session: Session
) -> set[int]:
    """The caller's own private integrations, which the member routes change:
    the ones given to nobody else. Changing one given to others needs manager
    authority, which only the admin routes check."""
    if has_permission(user, Permission.CREATE_INTEGRATIONS) is PermissionAuthority.NONE:
        return set()
    own_off = [i.id for i in integrations if i.owner_user_id == user.id and is_off(i)]
    return set(own_off) - integrations_given_to_others(own_off, user.id, db_session)


def owns_private_integration(
    user: User, integration: Integration, db_session: Session
) -> bool:
    return integration.id in own_private_integration_ids(
        user, [integration], db_session
    )


def _integration_or_404(
    integration_id: int, db_session: Session, *, lock: bool = False
) -> Integration:
    integration = (
        lock_integration(integration_id, db_session)
        if lock
        else get_integration_by_id(integration_id, db_session)
    )
    if integration is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Integration not found.")
    return integration


def get_viewable_integration(
    user: User, integration_id: int, db_session: Session
) -> Integration:
    integration = _integration_or_404(integration_id, db_session)
    if not (
        manages_integration(user, integration, db_session)
        or user_can_use_integration(db_session, integration.id, user.id)
    ):
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Integration not found.")
    return integration


def get_manageable_integration(
    user: User,
    integration_id: int,
    db_session: Session,
    *,
    lock: bool = False,
    own_private: bool = False,
) -> Integration:
    """With ``own_private`` (the member routes), only the caller's own
    private integration."""
    integration = _integration_or_404(integration_id, db_session, lock=lock)
    if own_private:
        if owns_private_integration(user, integration, db_session):
            return integration
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Integration not found.")
    if manages_integration(user, integration, db_session):
        return integration
    if user_can_use_integration(db_session, integration.id, user.id):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "Only an organization-wide action manager can change this integration.",
        )
    raise OnyxError(OnyxErrorCode.NOT_FOUND, "Integration not found.")


def _check_onyx_login(user: User, method: IntegrationAuthMethod | None) -> None:
    if method is IntegrationAuthMethod.ONYX_LOGIN and not has_global_permission(
        user, Permission.MANAGE_ACTIONS
    ):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "Only an organization-wide action manager can send users' Onyx login "
            "to an integration.",
        )


def _shapes(
    integrations: Collection[Integration], *, skip_unknown: bool = False
) -> dict[int, IntegrationShape]:
    """The shape of each integration. ``skip_unknown`` leaves out an
    integration with no shape, e.g. one that a later release wrote, so that a
    list still shows the others."""
    shapes: dict[int, IntegrationShape] = {}
    for integration in integrations:
        if integration.kind is IntegrationKind.MCP:
            shapes[integration.id] = IntegrationShape.MCP_SERVER
        elif integration.kind is IntegrationKind.INDEX:
            shapes[integration.id] = IntegrationShape.INDEX_ONLY
        elif integration.tool_id is not None:
            shapes[integration.id] = IntegrationShape.OPENAPI
        # For one release a REST app also has its tool row, so an api_app
        # row alone is a GraphQL app.
        elif integration.api_app_id is not None:
            shapes[integration.id] = IntegrationShape.GRAPHQL
        elif skip_unknown:
            logger.warning(
                "Skipping integration %s: it has no settings of a known shape.",
                integration.id,
            )
        else:
            raise OnyxError(
                OnyxErrorCode.NOT_FOUND,
                f"Integration {integration.id} has no API settings.",
            )
    return shapes


def catalog_entry_works_personally(entry: CatalogIntegration) -> bool:
    """A private integration needs no OAuth client that the organization
    registers in the vendor's console: with none, it could never connect."""
    return not entry.needs_oauth_client or onyx_client(entry) is not None


def catalog_product_works_personally(
    entry: CatalogIntegration, product: CatalogProduct
) -> bool:
    """A product of a private integration signs in with no OAuth client of
    the organization: the entry registers its own, or Onyx's client serves
    that product."""
    return not entry.needs_oauth_client or (
        onyx_client(entry) is not None and product.onyx_client
    )


def _can_set_up_personally(user: User, entry: CatalogIntegration) -> bool:
    return has_global_permission(
        user, Permission.CREATE_INTEGRATIONS
    ) and catalog_entry_works_personally(entry)


def check_can_set_up_catalog_entry_personally(user: User, key: str) -> None:
    entry = _catalog_entry(key)
    if not _can_set_up_personally(user, entry):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            f"{entry.name} needs an OAuth client that an admin registers. "
            "Set it up for the organization in Admin, Integrations.",
        )


def _can_set_up(user: User, entry: CatalogIntegration) -> bool:
    """An action manager sets up the entry for the organization; a creator
    sets it up for their own use when it needs no client of the
    organization."""
    return has_permission(user, Permission.MANAGE_ACTIONS) is not (
        PermissionAuthority.NONE
    ) or _can_set_up_personally(user, entry)


def catalog_sign_in_scopes(
    user: User, key: str, product_keys: Sequence[str]
) -> list[str]:
    """The scopes that a sign-in with the organization's own client asks
    for, for these products of a catalog entry, as the sign-in reads them
    (`mcp_sign_in_scopes`). An admin copies the list, so a server that cannot
    be read fails it. Only a user who can set up the entry reads it."""
    entry = _catalog_entry(key)
    if not _can_set_up(user, entry):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            f"You cannot set up {entry.name}.",
        )
    urls = {product.key: product.url for product in entry.products}
    chosen = list(dict.fromkeys(product_keys))
    unknown = sorted(set(chosen) - urls.keys())
    if unknown:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"{entry.name} has no product {', '.join(unknown)}.",
        )
    return mcp_sign_in_scopes([urls[product] for product in chosen], strict=True)[0]


def catalog_views(user: User) -> list[CatalogIntegrationView]:
    """The entries of the Onyx integration catalog. An action manager sets up
    each entry for the organization, as many times as needed."""
    views: list[CatalogIntegrationView] = []
    for entry in sorted(CATALOG.values(), key=lambda entry: entry.name):
        onyx = onyx_client(entry) is not None
        personal = _can_set_up_personally(user, entry)
        views.append(
            CatalogIntegrationView(
                key=entry.key,
                name=entry.name,
                description=entry.description,
                category=entry.category,
                needs_oauth_client=entry.needs_oauth_client,
                onyx_client_available=onyx,
                can_set_up=_can_set_up(user, entry),
                can_set_up_personally=personal,
                redirect_uri=mcp_oauth_redirect_uri(),
                console_url=entry.setup.console_url,
                setup_steps=list(entry.setup.steps),
                apis_to_enable=list(entry.setup.apis_to_enable),
                enable_command=entry.setup.enable_command,
                products=[
                    CatalogEntryProduct(
                        key=product.key,
                        name=product.name,
                        url=product.url,
                        default_on=product.default_on,
                        allowed=(allowed := product_allowed(product, onyx)),
                        reason=(
                            None if allowed else IntegrationStateReason.NEEDS_OWN_CLIENT
                        ),
                    )
                    for product in entry.products
                ],
            )
        )
    return views


def _check_server_url(server_url: str, *, allow_relative: bool = False) -> None:
    try:
        parsed = urlparse(server_url)
    except ValueError as e:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            f"Server URL '{server_url}' is not valid: {e}",
        ) from e
    if parsed.query or parsed.fragment:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            f"Server URL '{server_url}' cannot have a query or a fragment.",
        )
    if allow_relative and not parsed.scheme:
        if not parsed.netloc:
            return
        # The client gives a scheme-relative URL the scheme of the spec URL.
        server_url = f"https:{server_url}"
    try:
        # No DNS at save time; each call resolves and checks again.
        validate_api_app_url(server_url, resolve_dns=False)
    except (SSRFException, ValueError) as e:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            f"Server URL '{server_url}' is not allowed: {e}",
        ) from e


def _check_member_private_url(integration: Integration, db_session: Session) -> None:
    """The server URL of a member's private API integration gets the admin
    SSRF level, as its calls do."""
    if integration.kind is not IntegrationKind.API:
        return
    db_session.flush()
    app = get_api_app_for_integration(integration.id, db_session)
    if (
        app is None
        or not app.base_url
        or not is_member_private(integration, db_session)
    ):
        return
    try:
        validate_api_app_url(app.base_url, resolve_dns=False, member_private=True)
    except (SSRFException, ValueError) as e:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            f"Server URL '{app.base_url}' is not allowed: {e}"
            f"{ssrf_error_hint(app.base_url, e)}",
        ) from e


def validate_openapi_definition(definition: dict[str, Any]) -> None:
    try:
        validate_openapi_schema(definition)
    except (ValueError, TypeError, KeyError, AttributeError) as e:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, str(e)) from e
    _check_server_url(openapi_to_url(definition))


def check_api_document_size(text: str, label: str) -> None:
    """Refuse an API document, endpoint list or schema that the spec import
    could not take."""
    if len(text.encode()) > _MAX_SPEC_BYTES:
        raise OnyxError(
            OnyxErrorCode.PAYLOAD_TOO_LARGE, f"The {label} is larger than 5 MB."
        )


def _openapi_document(
    config: OpenApiConfigInput,
    stored: str | None,
    *,
    title: str,
    description: str | None,
) -> tuple[str, dict[str, Any]]:
    """The document to store and its parsed spec: the one sent, or the
    endpoint lines applied to the one sent, else to ``stored``. A line error
    names its line in ``extra.line_errors``."""
    if config.openapi_document is not None:
        check_api_document_size(config.openapi_document, "spec")
    if config.endpoints is not None:
        check_api_document_size("\n".join(config.endpoints), "endpoint list")
    try:
        if config.endpoints is None:
            if config.openapi_document is None:
                raise RuntimeError("Bug: the model requires a document or lines.")
            document = config.openapi_document
        else:
            document = apply_endpoint_lines(
                (
                    config.openapi_document
                    if config.openapi_document is not None
                    else stored
                ),
                title=title,
                description=description,
                base_url=(config.base_url or "").strip(),
                lines=config.endpoints,
            )
            # The kept operations can make a document that is too large fit,
            # so with operations only the final document is checked.
            if document != stored and config.operations is None:
                check_api_document_size(document, "spec")
        if config.operations is not None:
            document = keep_operations(
                document, config.operations, max_bytes=_MAX_SPEC_BYTES
            )
            check_api_document_size(document, "spec")
        spec = parse_openapi_document(document)
    except EndpointLinesError as e:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            str(e),
            extra={"line_errors": [error.model_dump() for error in e.errors]},
        ) from e
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, str(e)) from e
    validate_openapi_definition(spec)
    return document, spec


def _openapi_view(document: str, spec: dict[str, Any]) -> OpenApiConfigView:
    try:
        base_url = openapi_to_url(spec)
    except ValueError:
        base_url = ""
    return OpenApiConfigView(
        openapi_document=document, base_url=base_url, endpoints=endpoint_lines(spec)
    )


def _imported_view(document: str, spec_url: str | None) -> OpenApiConfigView:
    """The view of a spec to import, without the operations that no tool can
    call. Runs the checks of create except the server URL ones: the client
    may still set the URL. A document that is not a spec at all is
    ``INVALID_INPUT``; a spec that fails the checks is ``VALIDATION_ERROR``."""
    try:
        spec = parse_openapi_document(document)
    except ValueError as e:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, f"This is not an OpenAPI spec: {e}"
        ) from e
    if "openapi" not in spec and "swagger" not in spec:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "This is not an OpenAPI spec: it has no `openapi` field.",
        )
    try:
        check_nesting_depth(spec)
        document, skipped = drop_uncallable_operations(document, spec)
        validate_openapi_schema(spec, check_server_url=False)
    except (ValueError, TypeError, KeyError, AttributeError) as e:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, str(e)) from e
    view = _openapi_view(document, spec)
    view.skipped = skipped
    info = spec.get("info")
    info = info if isinstance(info, dict) else {}
    title, text = info.get("title"), info.get("description")
    view.title = title.strip() or None if isinstance(title, str) else None
    line = text.strip().split("\n")[0] if isinstance(text, str) else ""
    plain = strip_markdown_for_tts(line)[:MAX_DESCRIPTION_FROM_INSTRUCTIONS_CHARS]
    view.description = plain or None
    view.operation_keys = operation_keys(spec)
    # OpenAPI resolves a relative URL against the server URL as written (the
    # view's base URL drops its trailing slash), which is "/" when there is
    # none, and that against the spec URL. Of several servers none is the base.
    try:
        server = openapi_server_url(spec) if spec.get("servers") else "/"
        server_url: str | None = urljoin(spec_url or "", server)
    except ValueError:
        server_url = None
    view.detected_sign_in = detected_sign_in(spec, server_url)
    return view


def import_openapi_document(request: OpenApiEndpointsRequest) -> OpenApiConfigView:
    """The base URL and the endpoint lines of a spec to import. A spec URL
    that Onyx cannot reach is ``BAD_GATEWAY``. A non-2xx answer is
    ``INVALID_INPUT``: the server is up, but the URL is not a spec, as for a
    GraphQL endpoint that only takes POST."""
    if request.openapi_document is not None:
        check_api_document_size(request.openapi_document, "spec")
        return _checked_import(
            _imported_view(request.openapi_document, None), fetched=False
        )
    if request.spec_url is None:
        raise RuntimeError("Bug: the model requires the spec text or a URL.")
    spec_url = request.spec_url.strip()
    try:
        return _import_spec_url(spec_url)
    except OnyxError as not_a_spec:
        if not_a_spec.error_code is not OnyxErrorCode.INVALID_INPUT:
            raise
        # The URL answered, so a guess that Onyx cannot fetch is no spec. A
        # BAD_GATEWAY here would make the client skip the GraphQL check.
        for candidate in spec_discovery_urls(spec_url):
            try:
                return _import_spec_url(candidate)
            except OnyxError as e:
                if e.error_code in (
                    OnyxErrorCode.VALIDATION_ERROR,
                    OnyxErrorCode.PAYLOAD_TOO_LARGE,
                ):
                    raise
        raise not_a_spec


def _import_spec_url(spec_url: str) -> OpenApiConfigView:
    policy = outbound_ssrf_params(get_security_settings().ssrf_protection_level)
    try:
        with ssrf_safe_get(
            spec_url,
            timeout=_SPEC_FETCH_TIMEOUT_SECONDS,
            trust_env=False,
            allow_private_network=policy.allow_private_network,
            block_loopback_and_link_local=policy.block_loopback_and_link_local,
            block_link_local_only=policy.block_link_local_only,
            stream=True,
        ) as response:
            if not 200 <= response.status_code < 300:
                # The client tells a mistyped URL (404) from an API base URL
                # that only has no spec.
                raise OnyxError(
                    OnyxErrorCode.INVALID_INPUT,
                    f"The spec URL answered with HTTP {response.status_code}.",
                    extra={"answer_status": response.status_code},
                )
            body = read_bounded_body(
                response,
                max_bytes=_MAX_SPEC_BYTES,
                deadline_seconds=_SPEC_FETCH_TIMEOUT_SECONDS,
            ).content
            # After redirects; a relative server URL resolves against it.
            found_at = response.url
    except BodyReadError as e:
        if e.failure is BodyReadFailure.TOO_LARGE:
            raise OnyxError(
                OnyxErrorCode.PAYLOAD_TOO_LARGE, "The spec is larger than 5 MB."
            ) from e
        raise OnyxError(
            OnyxErrorCode.BAD_GATEWAY, "The spec URL did not answer in time."
        ) from e
    except (SSRFException, ValueError) as e:
        raise OnyxError(
            OnyxErrorCode.BAD_GATEWAY,
            f"Onyx cannot fetch the spec: {e}{ssrf_error_hint(spec_url, e)}",
            extra={"blocked": True},
        ) from e
    except (requests.RequestException, urllib3.exceptions.HTTPError) as e:
        # The URL and the error text can carry tokens of a signed spec URL.
        logger.warning(
            "Could not fetch the spec at host %s: %s",
            urlparse(spec_url).hostname,
            type(e).__name__,
        )
        raise OnyxError(
            OnyxErrorCode.BAD_GATEWAY, "Onyx could not connect to the spec URL."
        ) from e
    view = _checked_import(
        _imported_view(body.decode("utf-8", errors="replace"), found_at),
        fetched=True,
    )
    view.spec_url = found_at
    return view


def _checked_import(view: OpenApiConfigView, *, fetched: bool) -> OpenApiConfigView:
    # The client hides the base URL field for the single server URL of a
    # spec, so the admin cannot correct it after the import. The client
    # resolves a relative URL against the spec URL of a fetched spec. For an
    # uploaded spec, the admin's base URL replaces a URL with no scheme.
    base_url = view.base_url.strip()
    try:
        absolute = bool(urlparse(base_url).scheme)
    except ValueError:
        absolute = True
    if fetched or absolute:
        _check_server_url(base_url, allow_relative=True)
    return view


def _graphql_endpoint_url(config: GraphQLConfigInput) -> str:
    """The stripped endpoint URL. Raises ``OnyxError`` for a blocked host or
    a schema over the size limit."""
    check_api_document_size(config.graphql_schema, "schema")
    endpoint_url = config.endpoint_url.strip()
    try:
        # No DNS at save time; each call resolves and checks again.
        validate_api_app_url(endpoint_url, resolve_dns=False)
    except (SSRFException, ValueError) as e:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            f"Endpoint URL '{endpoint_url}' is not allowed: {e}",
        ) from e
    return endpoint_url


def introspect_graphql_endpoint(
    request: GraphQLIntrospectRequest,
) -> GraphQLConfigInput:
    """The schema of an endpoint that answers an introspection query, sent
    with the headers of ``request.header_template`` filled from
    ``request.fields``, or with no sign-in. An endpoint that Onyx cannot
    reach is ``BAD_GATEWAY``. An endpoint that looks like GraphQL and refuses
    the query with no sign-in is ``INVALID_INPUT`` with ``needs_key``. An
    answer with a GraphQL ``errors`` list and no schema is ``INVALID_INPUT``
    with ``graphql_error`` and the first message."""
    endpoint_url = request.endpoint_url.strip()
    headers = (
        render_headers(request.header_template, ConnectionSecret(fields=request.fields))
        if request.header_template
        else {}
    )
    try:
        response = send_tool_request(
            "POST",
            endpoint_url,
            headers=headers,
            # An admin setup fetch: the admin SSRF level, as for the spec URL
            # import and MCP servers, not the chat tool policy.
            ssrf=outbound_ssrf_params(get_security_settings().ssrf_protection_level),
            max_response_bytes=_MAX_SPEC_BYTES,
            json_body={"query": get_introspection_query(descriptions=True)},
            # The HTTP rules of the spec URL fetch and MCP setup.
            timeout=_SPEC_FETCH_TIMEOUT_SECONDS,
            trust_env=False,
        )
    except ToolRequestError as e:
        reason: str = e.failure.value
        if e.failure is ToolRequestFailure.BLOCKED and isinstance(
            e.__cause__, Exception
        ):
            reason = f"{e.__cause__}{ssrf_error_hint(endpoint_url, e.__cause__)}"
        raise OnyxError(
            OnyxErrorCode.BAD_GATEWAY, f"Onyx could not reach the endpoint: {reason}"
        ) from e
    if not response.ok:
        raise _introspection_refused(
            endpoint_url, response.status_code, response.body, signed_in=bool(headers)
        )
    if response.truncated:
        raise OnyxError(
            OnyxErrorCode.PAYLOAD_TOO_LARGE,
            "The schema is larger than 5 MB. Upload a smaller SDL file.",
        )
    try:
        answer = json.loads(response.body)
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, _NOT_GRAPHQL) from e
    data = answer.get("data") if isinstance(answer, dict) else None
    # A GraphQL server reports a failed query with a 2xx status and an
    # `errors` list, also next to a `data` object with a null `__schema`, so
    # the answer still marks the URL as GraphQL.
    api_error = graphql_error_message(answer)
    graphql_failure = (
        OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"The API answered with an error: {api_error.rstrip('.')}.",
            extra={"graphql_error": True},
        )
        if api_error is not None
        else None
    )
    if not isinstance(data, dict):
        raise graphql_failure or OnyxError(OnyxErrorCode.INVALID_INPUT, _NOT_GRAPHQL)
    try:
        sdl = introspection_to_sdl(answer)
    except ValueError as e:
        raise graphql_failure or OnyxError(OnyxErrorCode.INVALID_INPUT, str(e)) from e
    return GraphQLConfigInput(endpoint_url=endpoint_url, graphql_schema=sdl)


def _introspection_refused(
    endpoint_url: str, status_code: int, body: bytes, *, signed_in: bool
) -> OnyxError:
    if status_code in (401, 403):
        if signed_in:
            return OnyxError(
                OnyxErrorCode.CREDENTIAL_INVALID,
                "The endpoint refused the key. Check the key.",
            )
        if looks_like_graphql(endpoint_url, body.decode("utf-8", errors="replace")):
            return OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "This looks like a GraphQL API that needs a key. "
                "Add the key, or upload the schema.",
                extra={"needs_key": True},
            )
    if status_code >= 500:
        return OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"Could not load the schema. The endpoint answered with HTTP "
            f"{status_code}.",
        )
    return OnyxError(OnyxErrorCode.INVALID_INPUT, _NOT_GRAPHQL)


_TOKEN_PLACEHOLDERS = frozenset({"access_token", "refresh_token", "token_type"})


def _unfillable_placeholders(
    auth_method: IntegrationAuthMethod | None,
    header_template: Mapping[str, str] | None,
) -> list[str]:
    if auth_method is IntegrationAuthMethod.API_KEY or not header_template:
        return []
    allowed = _TOKEN_PLACEHOLDERS if auth_method is not None else frozenset()
    return sorted(set(header_field_keys(header_template)) - allowed)


def _check_template_fits(
    auth_method: IntegrationAuthMethod | None,
    header_template: Mapping[str, str] | None,
) -> None:
    """A header template may use only the placeholders the sign-in method
    fills; an API key method fills the fields that the template names."""
    unknown = _unfillable_placeholders(auth_method, header_template)
    if unknown:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "This sign-in method cannot fill the header placeholders: "
            + ", ".join(unknown),
        )


def _validate_sign_in(
    *,
    shape: IntegrationShape,
    auth_mode: IntegrationAuthMode,
    auth_method: IntegrationAuthMethod | None,
    header_template: Mapping[str, str] | None,
    oauth_client: OAuthClientInput | None,
    stored_client: IntegrationOAuthClient | None,
) -> None:
    if shape is IntegrationShape.INDEX_ONLY:
        _validate_index_only_sign_in(
            auth_mode, auth_method, oauth_client, stored_client
        )
    if auth_mode is IntegrationAuthMode.NONE:
        if auth_method is not None:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "An integration with no sign-in has no sign-in method.",
            )
        return
    if auth_method is None:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Pick a sign-in method.")
    if auth_method not in _TOKEN_METHODS:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"This integration cannot sign in with {auth_method.value}.",
        )
    if (
        auth_method is IntegrationAuthMethod.ONYX_LOGIN
        and auth_mode is not IntegrationAuthMode.INDIVIDUAL
    ):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "The Onyx login sign-in needs a connection for each user.",
        )
    if auth_method is IntegrationAuthMethod.API_KEY and not (
        header_template and header_field_keys(header_template)
    ):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "An API key sign-in needs a header with a {placeholder}.",
        )
    if auth_method is IntegrationAuthMethod.CLIENT_CREDENTIALS:
        _validate_client_credentials(
            shape=shape,
            auth_mode=auth_mode,
            oauth_client=oauth_client,
            stored_client=stored_client,
        )
        return
    if auth_method is not IntegrationAuthMethod.OAUTH2:
        return
    if oauth_client is None:
        if stored_client is not None:
            return
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Add the OAuth client settings.")
    mode = oauth_client.provider_mode
    if mode.discovers and shape is not IntegrationShape.MCP_SERVER:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Only an MCP server can discover its OAuth settings.",
        )
    if mode is IntegrationOAuthProviderMode.MANUAL:
        if not oauth_client.authorization_url or not oauth_client.token_url:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "Add the authorization URL and the token URL.",
            )
        _validate_manual_oauth_url(oauth_client.authorization_url, "authorization_url")
        _validate_manual_oauth_url(oauth_client.token_url, "token_url")


def _index_only_request(
    request: IntegrationCreate,
    config: IndexOnlyConfig,
    *,
    by_organization_manager: bool,
) -> IntegrationCreate:
    """The create with the source preset's OAuth settings where the admin
    entered none."""
    if not by_organization_manager:
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "An index-only integration serves personal index templates. Only an "
            "organization-wide action manager can add one.",
        )
    if config.source is None:
        return request
    return request.model_copy(
        update={
            "oauth_client": with_index_preset(
                index_preset(config.source), request.oauth_client
            )
        }
    )


def _validate_index_only_sign_in(
    auth_mode: IntegrationAuthMode,
    auth_method: IntegrationAuthMethod | None,
    oauth_client: OAuthClientInput | None,
    stored_client: IntegrationOAuthClient | None,
) -> None:
    """An index-only integration exists for users to sign in to: one
    connection for each user, through a manual OAuth client."""
    if (
        auth_mode is not IntegrationAuthMode.INDIVIDUAL
        or auth_method is not IntegrationAuthMethod.OAUTH2
    ):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "An index-only integration signs in each user with OAuth.",
        )
    mode = (
        oauth_client.provider_mode
        if oauth_client is not None
        else stored_client.provider_mode
        if stored_client is not None
        else None
    )
    if mode is not IntegrationOAuthProviderMode.MANUAL:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "An index-only integration needs the OAuth client settings: the "
            "authorization URL, the token URL, the client ID and the secret.",
        )


def _validate_manual_oauth_url(url: str, field: str) -> None:
    """Store-time check of a manual OAuth client's URL, with the rule the
    token exchange and refresh use: https, unless SSRF protection is
    DISABLED."""
    try:
        validate_oauth_endpoint_url(
            url, resolve_dns=False, allow_http_when_unprotected=True
        )
    except (SSRFException, ValueError) as e:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"Invalid {field}: {e}{ssrf_error_hint(url, e)}",
        ) from e


def _validate_client_credentials(
    *,
    shape: IntegrationShape,
    auth_mode: IntegrationAuthMode,
    oauth_client: OAuthClientInput | None,
    stored_client: IntegrationOAuthClient | None,
) -> None:
    if shape is not IntegrationShape.MCP_SERVER:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Only an MCP server can sign in with client credentials.",
        )
    if auth_mode is not IntegrationAuthMode.SHARED:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "A client credentials sign-in is one connection for the organization.",
        )
    if oauth_client is None:
        if stored_client is not None:
            return
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Add the token URL, the client ID and the client secret.",
        )
    if oauth_client.provider_mode is not IntegrationOAuthProviderMode.MANUAL:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "A client credentials sign-in uses the manual OAuth settings.",
        )
    if (
        not oauth_client.token_url
        or not oauth_client.client_id
        # A stored secret serves only the same client.
        or not (
            oauth_client.client_secret
            or (
                stored_client is not None
                and read_oauth_client(stored_client).client_id == oauth_client.client_id
            )
        )
    ):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Add the token URL, the client ID and the client secret.",
        )
    _validate_manual_oauth_url(oauth_client.token_url, "token_url")


def _write_oauth_client(
    integration: Integration,
    oauth_client: OAuthClientInput,
    *,
    db_session: Session,
) -> None:
    onyx = oauth_client.provider_mode is IntegrationOAuthProviderMode.ONYX
    upsert_oauth_client__no_commit(
        integration_id=integration.id,
        provider_mode=oauth_client.provider_mode,
        authorization_url=oauth_client.authorization_url or None,
        token_url=oauth_client.token_url or None,
        scopes=oauth_client.scopes,
        additional_params=oauth_client.additional_params,
        pkce=oauth_client.pkce,
        # Only a manual client that an admin enters takes the setting: Onyx's
        # own client and a discovery client authenticate as their source says.
        token_endpoint_auth_method=(
            oauth_client.token_endpoint_auth_method
            if oauth_client.provider_mode is IntegrationOAuthProviderMode.MANUAL
            and oauth_client.client_id
            else None
        ),
        # Onyx's own client comes from the deployment at each use.
        client_id=None if onyx else oauth_client.client_id or None,
        # A masked secret is the view's copy of the stored one.
        client_secret=(
            None
            if onyx
            else oauth_client.client_secret
            if oauth_client.client_secret
            and not is_masked_credential(oauth_client.client_secret)
            else UNSET
        ),
        db_session=db_session,
    )


def _mcp_target(
    integration_id: int, db_session: Session
) -> tuple[tuple[McpEndpoint, ...], dict[str, str] | None] | None:
    integration = get_integration_by_id(integration_id, db_session)
    if integration is None:
        return None
    return (
        load_mcp_server_config(integration, db_session).endpoints,
        integration.header_template,
    )


@contextmanager
def _reaching(name: str, *, log_traceback: bool = True) -> Iterator[None]:
    """An error that is not an ``OnyxError`` becomes a 502, except a 429
    or a refused sign-in from the server and a redirect to another origin.
    The server's reason follows as 'Error from X'."""
    try:
        yield
    except OnyxError as error:
        reason = server_message(error)
        if reason is None or reason in error.detail:
            raise
        raise OnyxError(
            error.error_code, f"{error.detail} Error from {name}: {reason}"
        ) from error
    except MCPToolListIncomplete as error:
        logger.warning("Could not read the tool list of %s: %s", name, error)
        raise OnyxError(OnyxErrorCode.BAD_GATEWAY, f"{name}: {error}") from error
    except Exception as error:
        location = unfollowed_redirect(error)
        if location is not None:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                f"{name} redirects to {location}. "
                "If that is the correct server, use that URL as the server URL.",
            ) from error
        if http_status(error) == 429:
            raise OnyxError(
                OnyxErrorCode.RATE_LIMITED,
                f"{name} is limiting requests. Try again later.",
            ) from error
        reason = server_message(error)
        # Not a 401: the web app reads a 401 as the end of the Onyx session.
        if has_auth_rejection_response(error):
            detail = (
                f"{name} refused the sign-in. Check the sign-in settings and try again."
            )
            raise OnyxError(
                OnyxErrorCode.CREDENTIAL_INVALID,
                detail if reason is None else f"{detail} Error from {name}: {reason}",
            ) from error
        if log_traceback:
            logger.exception("Could not reach %s", name)
        raise OnyxError(
            OnyxErrorCode.BAD_GATEWAY,
            f"Error from {name}: {reason}"
            if reason is not None
            else f"Could not reach {name}.",
        ) from error


def _discover_new_server(
    name: str,
    server_url: str,
    transport: MCPTransport,
    header_template: Mapping[str, str] | None,
    user: User,
) -> MCPToolListing:
    """The tools of an MCP server with no sign-in, before anything is saved."""
    try:
        headers = render_headers(
            header_template, None, extra_values={"user_email": user.email}
        )
    except MissingHeaderValueError as error:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, error.detail) from error
    with _reaching(name):
        return discover_mcp_tools(server_url, headers, transport=transport)


def _save_mcp_actions(
    integration: Integration,
    listing: McpServerActions,
    db_session: Session,
    *,
    by_admin: bool,
) -> None:
    """Save the tools of a listing. Only a listing that an admin started with
    the organization connection or no sign-in sees each tool of the server,
    so only it deletes the tools that it leaves out, with their policies and
    settings. A listing with one member's own sign-in (individual) can see
    fewer tools, and a background refresh lacks the chat's headers: they only
    add and update tools."""
    authoritative = (
        by_admin and integration.auth_mode is not IntegrationAuthMode.INDIVIDUAL
    )
    replace_integration_actions__no_commit(
        integration.id,
        [IntegrationActionSource.MCP],
        listing.actions,
        db_session,
        authoritative=authoritative,
        listed_mcp_server_ids=listing.listed_server_ids,
    )
    # The server's own description of itself fills an empty description;
    # one that an admin wrote stays. Not from another refresh: a member's
    # credential can return instructions about that member's account.
    if not by_admin:
        return
    first_line = next(
        (
            plain
            for line in (listing.instructions or "").splitlines()
            if (plain := strip_markdown_for_tts(line))
        ),
        None,
    )
    if first_line:
        set_integration_description_if_empty__no_commit(
            integration.id,
            first_line[:MAX_DESCRIPTION_FROM_INSTRUCTIONS_CHARS],
            db_session,
        )


def _save_mcp_listing__no_commit(
    integration: Integration,
    target: tuple[tuple[McpEndpoint, ...], dict[str, str] | None] | None,
    listing: McpServerActions,
    db_session: Session,
    *,
    by_admin: bool,
) -> None:
    """Discovery calls the server, so it runs before the lock. Under the
    lock, an update that changed the server meanwhile refuses the result."""
    lock_integration__no_commit(integration.id, db_session)
    if _mcp_target(integration.id, db_session) != target:
        raise OnyxError(
            OnyxErrorCode.CONFLICT,
            "The server settings changed while Onyx loaded the actions. "
            "Refresh the actions again.",
        )
    _save_mcp_actions(integration, listing, db_session, by_admin=by_admin)


def _discover_and_sync(
    integration: Integration, user: User | None, db_session: Session
) -> None:
    if integration.kind is IntegrationKind.MCP:
        target = _mcp_target(integration.id, db_session)
        listing = fetch_mcp_actions(integration, user, db_session)
        _save_mcp_listing__no_commit(
            integration, target, listing, db_session, by_admin=True
        )
        return
    if integration.kind is IntegrationKind.INDEX:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"{integration.name} only signs users in for a personal index. It "
            "has no actions.",
        )
    sync_integration_actions__no_commit(integration, db_session)


def _catalog_entry(key: str) -> CatalogIntegration:
    entry = CATALOG.get(key)
    if entry is None:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, f"The Onyx catalog has no integration '{key}'."
        )
    return entry


def _config_catalog_entry(config: McpServerConfigInput) -> CatalogIntegration | None:
    """The catalog entry that a config names: its catalog key, else the entry
    of the catalog product at its server URL (None for a custom server)."""
    if config.catalog_key is not None:
        return _catalog_entry(config.catalog_key)
    if config.server_url is None:
        return None
    return catalog_entry_of([config.server_url])


def _check_onyx_client_choice(
    entry: CatalogIntegration | None, oauth_client: OAuthClientInput | None
) -> None:
    """Onyx's own client serves only a catalog integration, and only where
    the deployment has one for its entry."""
    if (
        oauth_client is not None
        and oauth_client.provider_mode is IntegrationOAuthProviderMode.ONYX
        and (entry is None or onyx_client(entry) is None)
    ):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Onyx has no OAuth client for this integration. Use your own client.",
        )


def _catalog_oauth_client(
    entry: CatalogIntegration,
    auth_method: IntegrationAuthMethod | None,
    oauth_client: OAuthClientInput | None,
) -> OAuthClientInput:
    """The OAuth client of a catalog integration: the one that the admin sent,
    else none, which signs in with DCR or CIMD. The onyx provider mode picks
    Onyx's own client. The servers publish the endpoints, so the client has
    none."""
    if auth_method is not IntegrationAuthMethod.OAUTH2:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, f"{entry.name} signs in with OAuth."
        )
    if oauth_client is None:
        return OAuthClientInput(provider_mode=IntegrationOAuthProviderMode.DISCOVERY)
    if not oauth_client.provider_mode.discovers:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"{entry.name} publishes its OAuth settings. Send only the client ID "
            "and secret, with the discovery provider mode, or pick Onyx's client.",
        )
    _check_onyx_client_choice(entry, oauth_client)
    return oauth_client


def _plan_mcp_servers(
    config: McpServerConfigInput,
    entry: CatalogIntegration | None,
    servers: Sequence[MCPServer],
    provider_mode: IntegrationOAuthProviderMode | None,
    *,
    new: bool,
    integration_name: str,
    server_name: str | None = None,
) -> list[McpServerPlan]:
    """The servers of an MCP integration after a create (``new``) or an
    update: the one at the server URL, or the products of the catalog entry. A
    product has a row only once it was on: on a create each product that is on by
    default, on an update a product that the request turns on. A
    product that the request leaves out keeps its row. A new product server
    is at the catalog URL; a stored one keeps its URL, the product's URL or a
    former URL of it, so the servers stay one catalog entry. With
    Onyx's own client, each server that is on is a product that it serves
    (``onyx_client_serves``). ``server_name``: the name that the server at
    the server URL gave in initialize, when Onyx asked it."""
    if entry is None:
        if config.server_url is None:
            raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Send a server URL.")
        if len(servers) > 1:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "This integration has a server for each catalog product. Change "
                "its products.",
            )
        validate_mcp_url(config.server_url, "server_url", require_https=False)
        match = catalog_product_of(config.server_url)
        row = servers[0] if servers else None
        plans = [
            McpServerPlan(
                server_id=row.id if row is not None else None,
                name=match.product.name
                if match is not None
                else row.name
                if row is not None and row.server_url == config.server_url
                else server_name or integration_name,
                url=config.server_url,
                # A request with only a URL keeps a product that is off off.
                # Another server has no product to turn on, so it is on.
                enabled=row.enabled
                if row is not None
                and match is not None
                and (stored := catalog_product_of(row.server_url)) is not None
                and (stored.entry.key, stored.product.key)
                == (match.entry.key, match.product.key)
                else True,
            )
        ]
        serving = match.entry if match is not None else None
    else:
        onyx = uses_onyx_client(entry, provider_mode)
        rows: dict[str, MCPServer] = {}
        for server in servers:
            match = catalog_product_of(server.server_url)
            if match is None or match.entry.key != entry.key:
                raise OnyxError(
                    OnyxErrorCode.INVALID_INPUT,
                    f"This integration is not {entry.name}.",
                )
            rows[match.product.key] = server
        chosen = {product.key: product for product in config.products or []}
        unknown = sorted(set(chosen) - {product.key for product in entry.products})
        if unknown:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                f"{entry.name} has no product {', '.join(unknown)}.",
            )
        plans: list[McpServerPlan] = []
        for product in entry.products:
            row = rows.get(product.key)
            request = chosen.get(product.key)
            if request is not None:
                enabled = request.enabled
            elif row is not None:
                enabled = row.enabled
            else:
                enabled = new and product.default_on and product_allowed(product, onyx)
            if row is None and not enabled:
                continue
            plans.append(
                McpServerPlan(
                    server_id=row.id if row is not None else None,
                    name=product.name,
                    # A stored server keeps its URL, also a former URL of its
                    # product; a new one takes the catalog URL.
                    url=row.server_url if row is not None else product.url,
                    enabled=enabled,
                )
            )
        if new and not plans:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT, f"Turn on a product of {entry.name}."
            )
        serving = entry
    if provider_mode is IntegrationOAuthProviderMode.ONYX and (
        serving is None
        or (
            onyx_client(serving) is not None
            and not onyx_client_serves(
                serving, [plan.url for plan in plans if plan.enabled]
            )
        )
    ):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Onyx's OAuth client serves only the catalog products that it can "
            "use. Turn the others off, or use your own OAuth client.",
        )
    return plans


def _apply_server_plans(
    integration: Integration,
    config: McpServerConfigInput,
    plans: Sequence[McpServerPlan],
    servers: Sequence[MCPServer],
    owner_email: str,
    db_session: Session,
) -> bool:
    """Write the servers of an MCP integration. The actions of a server that
    went off, or whose URL or transport changed, are unavailable until a
    listing confirms them; their rows and references stay. A
    request that leaves out the transport keeps the stored one. Returns
    whether the tools need a sync: a server came on, or its URL or transport
    changed."""
    by_id = {server.id: server for server in servers}
    sets_transport = "transport" in config.model_fields_set
    needs_sync = False
    for plan in plans:
        server = by_id.get(plan.server_id) if plan.server_id is not None else None
        if server is None:
            create_mcp_server_row__no_commit(
                integration_id=integration.id,
                name=plan.name,
                description=integration.description,
                owner_email=owner_email,
                server_url=plan.url,
                transport=config.transport,
                sends_chat_file_ids=bool(config.sends_chat_file_ids),
                db_session=db_session,
                enabled=plan.enabled,
            )
            needs_sync |= plan.enabled
            continue
        transport = config.transport if sets_transport else server.transport
        changed = plan.url != server.server_url or server.transport is not transport
        needs_sync |= plan.enabled and (changed or not server.enabled)
        if changed or not plan.enabled:
            mark_actions_unavailable__no_commit(
                integration.id, db_session, mcp_server_id=server.id
            )
        server.server_url = plan.url
        server.name = plan.name
        server.enabled = plan.enabled
        server.transport = transport
        if config.sends_chat_file_ids is not None:
            server.sends_chat_file_ids = config.sends_chat_file_ids
    db_session.flush()
    return needs_sync


# The shapes the playground caps per tenant, and the cap each counts against.
_CAPPED_SHAPES: dict[IntegrationShape, UsageType] = {
    IntegrationShape.MCP_SERVER: UsageType.MCP_SERVERS,
    IntegrationShape.OPENAPI: UsageType.CUSTOM_APIS,
    IntegrationShape.GRAPHQL: UsageType.CUSTOM_APIS,
}


def create_integration__no_commit(
    user: User,
    request: IntegrationCreate,
    db_session: Session,
    *,
    save_unreachable_server: bool = False,
    personal: bool = False,
) -> Integration:
    """Make the integration, its kind row, its OAuth client and its actions,
    for the organization. The user is its creator, who always has access as
    its owner, with no right to manage from that. An organization-wide action
    manager sets the company setting (Available when left out). A scoped
    manager adds it Off. The group settings and the user grants are saved with
    it, within the user's ``availability_scope``.
    The caller commits; an error leaves nothing.
    With ``save_unreachable_server``, an MCP server with no sign-in that
    cannot be reached is saved with no actions until a refresh."""
    organization_wide = has_global_permission(user, Permission.MANAGE_ACTIONS)
    if not organization_wide and request.state not in (
        None,
        IntegrationAvailability.OFF,
    ):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "Only an organization-wide action manager can set the organization "
            "setting.",
        )
    group_settings = {
        setting.group_id: (
            POLICY_OF_AVAILABILITY[setting.state] if setting.state is not None else None
        )
        for setting in request.group_settings
    }
    if personal and (group_settings or request.added_user_ids):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Your own integration is only for you. It takes no group settings "
            "or user grants.",
        )
    check_grant_scope(
        user,
        availability_scope(user, db_session),
        group_settings,
        request.added_user_ids,
        db_session,
    )
    name = request.name.strip()
    if not name:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Give the integration a name.")
    config = request.config
    shape = IntegrationShape(config.shape)
    if isinstance(config, IndexOnlyConfig):
        request = _index_only_request(
            request, config, by_organization_manager=organization_wide and not personal
        )
    auth_method = (
        None if request.auth_mode is IntegrationAuthMode.NONE else request.auth_method
    )
    # A server added by URL at a catalog product is that product.
    entry = (
        _config_catalog_entry(config)
        if isinstance(config, McpServerConfigInput)
        else None
    )
    guided = (
        entry
        if isinstance(config, McpServerConfigInput) and config.catalog_key is not None
        else None
    )
    oauth_client = (
        _catalog_oauth_client(entry, auth_method, request.oauth_client)
        if entry is not None
        else request.oauth_client
    )
    _check_onyx_client_choice(entry, oauth_client)
    header_template = request.header_template
    _check_template_fits(auth_method, header_template)
    _check_onyx_login(user, auth_method)
    _validate_sign_in(
        shape=shape,
        auth_mode=request.auth_mode,
        auth_method=auth_method,
        header_template=header_template,
        oauth_client=oauth_client,
        stored_client=None,
    )
    if isinstance(config, McpServerConfigInput):
        # A STDIO server's "URL" is a command, so the transport goes first.
        _validate_mcp_transport(config.transport)
    openapi = (
        _openapi_document(config, None, title=name, description=request.description)
        if isinstance(config, OpenApiConfigInput)
        else None
    )
    graphql_endpoint_url = (
        _graphql_endpoint_url(config)
        if isinstance(config, GraphQLConfigInput)
        else None
    )
    mcp_listing: MCPToolListing | None = None
    if (
        isinstance(config, McpServerConfigInput)
        and config.server_url is not None
        and request.auth_mode is IntegrationAuthMode.NONE
    ):
        validate_mcp_url(config.server_url, "server_url", require_https=False)
        try:
            mcp_listing = _discover_new_server(
                name, config.server_url, config.transport, header_template, user
            )
        except OnyxError as error:
            if (
                not save_unreachable_server
                or error.error_code is not OnyxErrorCode.BAD_GATEWAY
            ):
                raise
            logger.warning(
                "Saving MCP integration %s with no actions: %s", name, error.detail
            )
    plans = (
        _plan_mcp_servers(
            config,
            guided,
            [],
            oauth_client.provider_mode if oauth_client else None,
            new=True,
            integration_name=name,
            server_name=mcp_listing.server_name if mcp_listing is not None else None,
        )
        if isinstance(config, McpServerConfigInput)
        else []
    )

    tool_id: int | None = None
    api_app_id: int | None = None
    if openapi is not None:
        tool_id = create_openapi_tool_row__no_commit(
            name=name,
            description=request.description,
            user_id=user.id,
            openapi_spec=openapi[1],
            db_session=db_session,
        ).id
    elif isinstance(config, GraphQLConfigInput) and graphql_endpoint_url is not None:
        api_app_id = create_graphql_app_row__no_commit(
            endpoint_url=graphql_endpoint_url,
            graphql_schema=config.graphql_schema,
            db_session=db_session,
        ).id
    integration = insert_integration__no_commit(
        name=name,
        description=request.description,
        owner_user_id=user.id,
        installation_policy=(
            POLICY_OF_AVAILABILITY[request.state or IntegrationAvailability.AVAILABLE]
            if organization_wide
            else PluginInstallationPolicy.NOT_AVAILABLE
        ),
        auth_mode=request.auth_mode,
        auth_method=auth_method,
        credential_fields=(
            credential_fields_json(request.credential_fields, header_template)
            if auth_method is IntegrationAuthMethod.API_KEY
            else None
        ),
        header_template=header_template,
        tool_id=tool_id,
        api_app_id=api_app_id,
        index_only=shape is IntegrationShape.INDEX_ONLY,
        db_session=db_session,
    )
    change_integration_user_grants__no_commit(
        integration, request.added_user_ids, [], db_session
    )
    set_integration_group_settings__no_commit(integration, group_settings, db_session)
    if openapi is not None:
        write_openapi_document__no_commit(integration, *openapi, db_session)
    mcp_actions: McpServerActions | None = None
    if isinstance(config, McpServerConfigInput):
        _apply_server_plans(integration, config, plans, [], user.email, db_session)
        if mcp_listing is not None:
            (endpoint,) = load_mcp_server_config(integration, db_session).endpoints
            mcp_actions = McpServerActions(
                actions=mcp_action_specs(mcp_listing.tools, endpoint),
                instructions=mcp_listing.instructions,
                listed_server_ids=[endpoint.mcp_server_id],
            )

    if auth_method in _OAUTH_CLIENT_METHODS and oauth_client:
        _write_oauth_client(integration, oauth_client, db_session=db_session)
    if auth_method is IntegrationAuthMethod.CLIENT_CREDENTIALS:
        # Onyx can sign in by itself, so the actions load right away.
        db_session.flush()
        connect_client_credentials__no_commit(integration, db_session)
        with _reaching(name):
            mcp_actions = fetch_mcp_actions(integration, user, db_session)

    if not organization_wide or personal:
        # The creator has access as its owner (db/integration_access.py). A
        # personal create (POST /integrations) also turns it on for a manager.
        set_integration_preferences__no_commit(
            user.id, [integration.id], True, db_session
        )

    if mcp_actions is not None:
        _save_mcp_actions(integration, mcp_actions, db_session, by_admin=True)
    elif shape not in (IntegrationShape.MCP_SERVER, IntegrationShape.INDEX_ONLY):
        _check_member_private_url(integration, db_session)
        sync_integration_actions__no_commit(integration, db_session)

    capped = _CAPPED_SHAPES.get(shape)
    if capped is not None:
        # Last, after every remote call above, so the lock covers only the
        # count and the caller's commit. The count includes this integration.
        db_session.flush()
        check_integration_cap(db_session, get_current_tenant_id(), capped)
    return integration


def _apply_config(
    integration: Integration,
    shape: IntegrationShape,
    config: IntegrationConfigInput,
    oauth_client: OAuthClientInput | None,
    db_session: Session,
) -> bool:
    """Write the kind settings of an update. Returns whether the actions
    need a sync."""
    if IntegrationShape(config.shape) is not shape:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "The kind of an integration cannot change."
        )
    if isinstance(config, McpServerConfigInput):
        # A STDIO server's "URL" is a command, so the transport goes first.
        _validate_mcp_transport(config.transport)
        servers = list_mcp_servers(integration.id, db_session)
        # A server URL at a catalog product plans as a custom server, which
        # _plan_mcp_servers names after its product.
        entry = (
            _catalog_entry(config.catalog_key)
            if config.catalog_key is not None
            else None
        )
        current = catalog_entry_of(server.server_url for server in servers)
        if (
            entry is not None
            and servers
            and (current is None or current.key != entry.key)
        ):
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                f"This integration is not {entry.name}. An integration holds the "
                "servers of one catalog entry.",
            )
        stored_client = get_oauth_client(db_session, integration.id)
        provider_mode = (
            oauth_client.provider_mode
            if oauth_client is not None
            else stored_client.provider_mode
            if stored_client is not None
            else None
        )
        plans = _plan_mcp_servers(
            config,
            entry,
            servers,
            provider_mode,
            new=False,
            integration_name=integration.name,
        )
        changed = _apply_server_plans(
            integration, config, plans, servers, integration.name, db_session
        )
        if changed and current is not None:
            # A catalog integration does not count toward the cap; one whose
            # servers left the catalog does.
            db_session.flush()
            check_integration_cap(
                db_session,
                get_current_tenant_id(),
                _CAPPED_SHAPES[IntegrationShape.MCP_SERVER],
            )
        if changed:
            # A cache hint of the old servers must not hold back the new ones.
            get_cache_backend().delete(
                f"{_MCP_ACTIONS_REFRESH_KEY_PREFIX}{integration.id}"
            )
        return changed
    if isinstance(config, OpenApiConfigInput):
        stored = get_api_app_for_integration(integration.id, db_session)
        document, spec = _openapi_document(
            config,
            stored.openapi_document if stored is not None else None,
            title=integration.name,
            description=integration.description,
        )
        write_openapi_document__no_commit(integration, document, spec, db_session)
        return True
    if isinstance(config, IndexOnlyConfig):
        # No settings of its kind and no actions.
        return False
    endpoint_url = _graphql_endpoint_url(config)
    api_app = get_api_app_for_integration(integration.id, db_session)
    if api_app is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "The GraphQL app is missing.")
    api_app.base_url = endpoint_url
    api_app.graphql_schema = config.graphql_schema
    return True


def _updated_header_template(
    integration: Integration,
    request: IntegrationUpdate,
    auth_method: IntegrationAuthMethod | None,
) -> dict[str, str] | None:
    if "header_template" in request.model_fields_set:
        return (
            keep_masked_values(
                request.header_template, integration.header_template or {}
            )
            if request.header_template is not None
            else None
        )
    if auth_method is integration.auth_method:
        return integration.header_template
    if integration.auth_method is IntegrationAuthMethod.API_KEY or (
        _unfillable_placeholders(auth_method, integration.header_template)
    ):
        # The new method cannot fill the placeholders of the old one.
        return None
    return integration.header_template


_SIGN_IN_FIELDS = frozenset(
    {"auth_mode", "auth_method", "header_template", "credential_fields", "oauth_client"}
)


def update_integration__no_commit(
    user: User,
    integration_id: int,
    request: IntegrationUpdate,
    db_session: Session,
    *,
    own_private: bool = False,
) -> Integration:
    """Apply a partial update. A change of the sign-in settings sets each
    connection to Needs reconnect; a change of only the client secret does
    not. The caller commits."""
    integration = get_manageable_integration(
        user, integration_id, db_session, lock=True, own_private=own_private
    )
    fields = request.model_fields_set
    shape = _shapes([integration])[integration.id]
    stored_client = get_oauth_client(db_session, integration.id, for_update=True)
    before = sign_in_settings_for(
        integration, stored_client, sign_in_host(integration, db_session)
    )
    fields_before = set(credential_field_keys(integration))

    if "name" in fields and request.name is not None:
        name = request.name.strip()
        if not name:
            raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Give the integration a name.")
        integration.name = name
        rename_kind_row__no_commit(integration, name, db_session)
    if "description" in fields:
        integration.description = request.description
    if (
        "users_can_save_always_allow" in fields
        and request.users_can_save_always_allow is not None
    ):
        integration.users_can_save_always_allow = request.users_can_save_always_allow

    auth_mode = (
        request.auth_mode
        if "auth_mode" in fields and request.auth_mode is not None
        else integration.auth_mode
    )
    auth_method = (
        request.auth_method if "auth_method" in fields else integration.auth_method
    )
    if auth_mode is IntegrationAuthMode.NONE:
        auth_method = None
    header_template = _updated_header_template(integration, request, auth_method)
    if "header_template" in fields:
        _check_template_fits(auth_method, header_template)
    # The catalog entry after the save: a new server URL or catalog key can
    # make the integration a catalog entry, whose sign-in rules then apply.
    stored_entry = integration_catalog_entry(integration, db_session)
    planned = request.config if "config" in fields else None
    entry = (
        _config_catalog_entry(planned)
        if isinstance(planned, McpServerConfigInput)
        else stored_entry
    )
    # The client that the save writes: the one sent, else, for a catalog
    # sign-in with no client to keep, the discovery client of the catalog.
    # A null client is no client sent: it changes nothing.
    sent_client = request.oauth_client if "oauth_client" in fields else None
    written_client = sent_client
    becomes_catalog = entry is not None and (
        stored_entry is None or stored_entry.key != entry.key
    )
    # The catalog's sign-in rules apply when the integration becomes a
    # catalog entry or its sign-in method or client changes. A save that
    # keeps them, such as a new token, keeps the stored sign-in.
    # An explicit null client keeps the stored one.
    if entry is not None and (
        becomes_catalog
        or auth_method is not integration.auth_method
        or sent_client is not None
    ):
        # The client after the save: the one sent, else the stored one, else
        # the discovery client of the catalog, which the save then stores.
        checked = _catalog_oauth_client(
            entry,
            auth_method,
            sent_client
            if sent_client is not None
            else OAuthClientInput(provider_mode=stored_client.provider_mode)
            if stored_client is not None
            else None,
        )
        if stored_client is None and written_client is None:
            written_client = checked
    _check_onyx_client_choice(entry, sent_client)
    if auth_method is not integration.auth_method or fields & {
        "config",
        "header_template",
    }:
        _check_onyx_login(user, auth_method)
    # A save that changes no sign-in setting keeps the stored one. A migrated
    # API key integration has no header template: its headers are in its
    # legacy connection.
    if fields & _SIGN_IN_FIELDS:
        _validate_sign_in(
            shape=shape,
            auth_mode=auth_mode,
            auth_method=auth_method,
            header_template=header_template,
            oauth_client=written_client,
            stored_client=stored_client,
        )
    integration.auth_mode = auth_mode
    integration.auth_method = auth_method
    integration.header_template = header_template
    if auth_method is not IntegrationAuthMethod.API_KEY:
        integration.credential_fields = None
    elif "credential_fields" in fields or "header_template" in fields:
        integration.credential_fields = credential_fields_json(
            request.credential_fields,
            header_template,
            None if "credential_fields" in fields else integration.credential_fields,
        )

    if auth_method not in _OAUTH_CLIENT_METHODS:
        if stored_client is not None:
            delete_oauth_client__no_commit(integration.id, db_session)
    elif written_client is not None:
        _write_oauth_client(integration, written_client, db_session=db_session)

    config = request.config if "config" in fields else None
    if config is None and entry is not None and sent_client is not None:
        # A new client checks the products and URLs that it can serve.
        # No transport: each server keeps its own.
        config = McpServerConfigInput(catalog_key=entry.key)
    needs_sync = (
        _apply_config(integration, shape, config, written_client, db_session)
        if config is not None
        else False
    )
    _check_member_private_url(integration, db_session)
    db_session.flush()

    new_token = _apply_sign_in_change(
        integration,
        before,
        fields_before,
        new_client=sent_client is not None,
        reload_actions=needs_sync,
        db_session=db_session,
    )
    if needs_sync or new_token:
        if integration.kind is IntegrationKind.MCP:
            _reload_mcp_actions(integration, user, db_session)
        else:
            sync_integration_actions__no_commit(integration, db_session)
    return integration


def _apply_sign_in_change(
    integration: Integration,
    before: SignInSettings,
    fields_before: set[str],
    *,
    new_client: bool,
    reload_actions: bool,
    db_session: Session,
) -> bool:
    """Returns whether a client credentials sign-in got a new token."""
    after = sign_in_settings_for(
        integration,
        get_oauth_client(db_session, integration.id),
        sign_in_host(integration, db_session),
    )
    # A new field leaves each saved connection without a value for it.
    if before != after or not set(credential_field_keys(integration)) <= fields_before:
        mark_sign_in_settings_changed(integration.id, db_session)
    if integration.auth_method is not IntegrationAuthMethod.CLIENT_CREDENTIALS or not (
        before != after or new_client or reload_actions
    ):
        return False
    # A new token from the new settings, and a refused client fails the save.
    # A new secret alone also gets a new token. The token is written in this
    # transaction before the tools load, so loading them never waits on a
    # token request in another session that this transaction blocks.
    connect_client_credentials__no_commit(integration, db_session)
    return True


def _reload_mcp_actions(
    integration: Integration, user: User, db_session: Session
) -> None:
    """The actions of a changed MCP integration. The actions of a server
    whose URL or transport changed are unavailable (``_apply_server_plans``)
    until a listing of the new server confirms them, so the old server's
    actions do not reach chat. A server that does not answer leaves them so
    until a refresh; their rows and references stay."""
    try:
        with _reaching(integration.name):
            listing = fetch_mcp_actions(integration, user, db_session)
    except OnyxError as error:
        logger.info(
            "Integration %s: no actions until a refresh: %s",
            integration.id,
            error.detail,
        )
        return
    _save_mcp_actions(integration, listing, db_session, by_admin=True)


def delete_integration_for_user__no_commit(
    user: User, integration_id: int, db_session: Session, *, own_private: bool = False
) -> None:
    integration = get_manageable_integration(
        user, integration_id, db_session, lock=True, own_private=own_private
    )
    # The connector foreign key is ON DELETE RESTRICT: deleting the
    # integration would delete every user's personal index, or leave a
    # search-time check with no sign-in.
    connector_names = fetch_connector_names_for_integration(db_session, integration.id)
    if connector_names:
        raise OnyxError(
            OnyxErrorCode.CONFLICT,
            "Connectors use this integration (personal index templates, or "
            "a search-time access check): "
            f"{', '.join(connector_names)}. Delete them or remove the "
            "integration from them first.",
        )
    record_removed_task_integration__no_commit(
        db_session, integration.id, integration.name
    )
    delete_integration__no_commit(integration, db_session)


def _setup_problem(
    integration: Integration, status: IntegrationStatus
) -> IntegrationStateReason | None:
    """Why only an admin can make the integration work for anyone: its setup
    is not done, or the organization account of a shared sign-in does not
    work. ``status`` is of the organization account, or of the user."""
    if status.state is ConnectionState.NOT_SET_UP:
        return IntegrationStateReason.NOT_SET_UP
    if (
        integration.auth_mode is IntegrationAuthMode.SHARED
        and status.state is not ConnectionState.CONNECTED
    ):
        return IntegrationStateReason.ORGANIZATION_NOT_CONNECTED
    return None


_RECONNECT_REASONS = {
    SIGN_IN_EXPIRED_REASON: IntegrationStateReason.SIGN_IN_EXPIRED,
    SIGN_IN_REJECTED_REASON: IntegrationStateReason.SIGN_IN_REVOKED,
    LEGACY_SIGN_IN_REJECTED_REASON: IntegrationStateReason.SIGN_IN_REVOKED,
    SIGN_IN_SETTINGS_CHANGED_REASON: IntegrationStateReason.SIGN_IN_SETTINGS_CHANGED,
    SCOPE_INSUFFICIENT_REASON: IntegrationStateReason.NEEDS_MORE_ACCESS,
}


def member_state(
    state: UserIntegrationState | None,
    integration: Integration,
    status: IntegrationStatus,
) -> tuple[MemberIntegrationState, IntegrationStateReason | None, str | None]:
    """The one rule for what a user gets from an integration: the state, why
    it is not connected, and the service's own words. ``state`` is None
    when the user has no access. ``status`` is the connection status for
    the user: of the organization account when the integration has one."""
    if state is None:
        return (
            MemberIntegrationState.NOT_AVAILABLE,
            IntegrationStateReason.NO_ACCESS,
            None,
        )
    problem = _setup_problem(integration, status)
    if problem is not None:
        return MemberIntegrationState.NOT_AVAILABLE, problem, None
    # Connect cannot fix it, so it shows before the user's choice.
    if (
        integration.auth_method is IntegrationAuthMethod.ONYX_LOGIN
        and status.state is not ConnectionState.CONNECTED
    ):
        return (
            MemberIntegrationState.NOT_CONNECTED,
            IntegrationStateReason.ONYX_LOGIN_UNAVAILABLE,
            status.reason,
        )
    if not state.turned_on:
        return (
            MemberIntegrationState.NOT_CONNECTED,
            IntegrationStateReason.TURNED_OFF
            if state.choice is False
            else IntegrationStateReason.NEVER_CONNECTED,
            None,
        )
    if status.state is ConnectionState.NEEDS_RECONNECT:
        return (
            MemberIntegrationState.NOT_CONNECTED,
            _RECONNECT_REASONS.get(
                status.reason or "", IntegrationStateReason.SIGN_IN_EXPIRED
            ),
            status.reason,
        )
    if status.state is not ConnectionState.CONNECTED:
        return (
            MemberIntegrationState.NOT_CONNECTED,
            IntegrationStateReason.NEVER_CONNECTED,
            None,
        )
    return MemberIntegrationState.CONNECTED, None, None


def _access_views(
    integrations: Collection[Integration],
    states: Mapping[int, UserIntegrationState],
    statuses: Mapping[int, IntegrationStatus],
    managed: Collection[int],
) -> dict[int, IntegrationAccess]:
    """The access facts of each integration for the user. ``statuses`` are
    the connection statuses for the user; ``managed`` the integrations that
    the user manages."""
    views: dict[int, IntegrationAccess] = {}
    for integration in integrations:
        state = states.get(integration.id)
        member, reason, message = member_state(
            state, integration, statuses[integration.id]
        )
        views[integration.id] = IntegrationAccess(
            state=member,
            reason=reason,
            message=message,
            required=state is not None
            and state.installation_policy is PluginInstallationPolicy.REQUIRED,
            installation_policy=(
                state.installation_policy
                if state is not None
                else integration.installation_policy
            ),
            user_choice=state.choice if state is not None else None,
            user_enabled=state.turned_on if state is not None else False,
            can_manage=integration.id in managed,
        )
    return views


def _credential_fields(integration: Integration) -> list[CredentialField]:
    stored: dict[str, dict[str, Any]] = {
        str(field.get("key")): field for field in integration.credential_fields or []
    }
    fields: list[CredentialField] = []
    for key in credential_field_keys(integration):
        field = stored.get(key, {})
        label = str(field.get("label") or "")
        # Older rows saved the raw name, such as "api key", as the label.
        if not label or label == key.replace("_", " "):
            label = default_credential_label(key)
        fields.append(
            CredentialField(
                key=key, label=label, secret=bool(field.get("secret", True))
            )
        )
    return fields


def _argument_names(input_schema: Mapping[str, Any] | None) -> list[str]:
    return sorted(top_level_argument_schemas(input_schema))


def _requires_argument(schema: Any, depth: int = 0) -> bool:
    """Whether ``schema`` or a nested ``anyOf``/``oneOf``/``allOf`` branch
    requires an argument. A schema too deep to check counts as requiring
    one."""
    if not isinstance(schema, dict):
        return False
    if depth > 32:
        return True
    return bool(schema.get("required")) or any(
        _requires_argument(branch, depth + 1)
        for keyword in ("anyOf", "oneOf", "allOf")
        if isinstance(alternatives := schema.get(keyword), list)
        for branch in alternatives
    )


def action_can_test(action: IntegrationAction | IntegrationActionSpec) -> bool:
    """A read-only action with no required argument is a safe call. A path
    parameter is required, also when the schema does not say so. An
    ``anyOf``/``oneOf``/``allOf`` branch at any depth that requires an
    argument counts as required."""
    return (
        action.read_only is True
        and not _requires_argument(flatten_root_schema(dict(action.input_schema or {})))
        and "{" not in (action.path_template or "")
    )


def safe_test_actions(
    integration: Integration, actions: list[IntegrationAction], db_session: Session
) -> list[IntegrationAction]:
    """The actions that a connection test can call. An API row saved before
    actions listed their required arguments does not list them, so the check
    reads the spec as it is now. With no readable spec, none is safe. An
    action that no listing has confirmed is not safe: its tool can be gone."""
    actions = [action for action in actions if action.available]
    if integration.kind is not IntegrationKind.API:
        return [action for action in actions if action_can_test(action)]
    try:
        specs = ApiKindHandler().discover_actions(integration, db_session)
    except OnyxError:
        return []
    testable = {spec.key for spec in specs if action_can_test(spec)}
    return [action for action in actions if action.key in testable]


def _action_views(
    kind: IntegrationKind,
    actions: list[IntegrationAction],
    admin_rows: Mapping[int | None, IntegrationActionPolicyValue],
    testable_ids: Collection[int] = (),
) -> list[IntegrationActionView]:
    return [
        IntegrationActionView(
            id=action.id,
            key=action.key,
            available=action.available,
            display_name=action.display_name,
            description=action.description,
            read_only=action.read_only,
            default_policy=action_default_policy(action),
            admin_policy=(
                STORED_TO_EFFECTIVE[admin_rows[action.id]]
                if action.id in admin_rows
                else None
            ),
            effective_admin_policy=admin_policy(admin_rows, action),
            always_asks=always_asks(kind, action.key),
            argument_names=_argument_names(action.input_schema),
            mcp_server_id=action.mcp_server_id,
            can_test=action.id in testable_ids,
        )
        for action in actions
    ]


def _setup_reason(
    integration: Integration,
    oauth_client: IntegrationOAuthClient | None,
    entry: CatalogIntegration | None,
) -> tuple[IntegrationStateReason, str]:
    if header_template_missing(integration):
        return (
            IntegrationStateReason.MISSING_HEADER_TEMPLATE,
            "Add the header template.",
        )
    if not oauth_client_configured(integration, oauth_client, entry):
        return IntegrationStateReason.MISSING_CLIENT, "Add the OAuth client ID."
    return (
        IntegrationStateReason.ORGANIZATION_NOT_CONNECTED,
        "Connect the account of the organization.",
    )


_SIGN_IN_CHANGED_ADMIN_REASON = (
    "The sign-in settings changed. Connect the account of the organization again."
)


def _organization_statuses(
    integrations: Collection[Integration], db_session: Session
) -> dict[int, IntegrationStatus]:
    """The status of each organization connection, with a reason that tells
    the admin what to do."""
    # The old organization row of an integration with no template may not
    # read, so its status is not resolved.
    statuses = integration_statuses(
        [
            integration
            for integration in integrations
            if not header_template_missing(integration)
        ],
        None,
        db_session,
    )
    for integration_id, status in statuses.items():
        if status.reason == SIGN_IN_SETTINGS_CHANGED_REASON:
            statuses[integration_id] = status.model_copy(
                update={"reason": _SIGN_IN_CHANGED_ADMIN_REASON}
            )
    for integration in integrations:
        if header_template_missing(integration):
            statuses[integration.id] = IntegrationStatus(
                state=ConnectionState.NOT_SET_UP,
                reason=None,
            )
    not_set_up = [
        integration
        for integration in integrations
        if statuses[integration.id].state is ConnectionState.NOT_SET_UP
    ]
    oauth_clients = get_oauth_clients(
        db_session, [integration.id for integration in not_set_up]
    )
    entries = mcp_catalog_entries(list(oauth_clients), db_session)
    for integration in not_set_up:
        statuses[integration.id] = statuses[integration.id].model_copy(
            update={
                "reason": _setup_reason(
                    integration,
                    oauth_clients.get(integration.id),
                    entries.get(integration.id),
                )[1]
            }
        )
    return statuses


def organization_status(
    integration: Integration, db_session: Session
) -> IntegrationStatus:
    return _organization_statuses([integration], db_session)[integration.id]


def admin_setup_reason(
    integration: Integration, db_session: Session
) -> IntegrationStateReason | None:
    """What the setup of the integration needs, as the admin views show it
    (``_admin_state``); None when it is done."""
    _, reason, _ = _admin_state(
        integration,
        organization_status(integration, db_session),
        get_oauth_client(db_session, integration.id),
        list_mcp_servers(integration.id, db_session),
    )
    return reason


def refuse_wider_access_while_needs_setup(
    setup_reason: IntegrationStateReason | None,
    message: str = (
        "Finish the setup of this integration before you give it to more people."
    ),
) -> None:
    """Refuse a write that gives the integration to more people while its
    setup needs something (``admin_setup_reason``)."""
    if setup_reason is not None:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, message)


def refuse_disconnect_while_required(
    integration: Integration, db_session: Session
) -> None:
    """Without the organization connection a Required integration needs
    setup, and each user who must have it loses it."""
    if integration.installation_policy is PluginInstallationPolicy.REQUIRED or any(
        setting.installation_policy is PluginInstallationPolicy.REQUIRED
        for setting in load_integration_group_settings(integration.id, db_session)
    ):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "This integration is Required. Lower its install setting before you "
            "disconnect the organization account.",
        )


def check_company_setting_change(
    integration: Integration,
    policy: PluginInstallationPolicy,
    setup_reason: IntegrationStateReason | None,
) -> None:
    """An integration that needs setup (``setup_reason``) takes only a lower
    company install setting, so an admin can take back one that lost its
    setup."""
    if policy_rank(policy) > policy_rank(integration.installation_policy):
        refuse_wider_access_while_needs_setup(setup_reason)


def check_group_setting_changes(
    integration: Integration,
    changes: Mapping[int, PluginInstallationPolicy | None],
    db_session: Session,
    company_after: PluginInstallationPolicy,
    setup_reason: IntegrationStateReason | None,
) -> None:
    """As ``check_company_setting_change``, for each group. A group with no
    own setting uses the company setting: the stored one now, and
    ``company_after``, the one that the same write saves, after."""
    company = integration.installation_policy
    current = {
        setting.group_id: setting.installation_policy
        for setting in load_integration_group_settings(integration.id, db_session)
    }
    if any(
        policy_rank(policy or company_after)
        > policy_rank(current.get(group_id) or company)
        for group_id, policy in changes.items()
    ):
        refuse_wider_access_while_needs_setup(setup_reason)


def check_grant_scope(
    user: User,
    scope: IntegrationAccessScope,
    group_ids: Iterable[int],
    user_ids: Collection[UUID],
    db_session: Session,
) -> None:
    """Refuse a change of the settings of ``group_ids`` or of the grants of
    ``user_ids`` outside the groups that a scoped manager manages."""
    if scope.group_ids is None:
        return
    managed = set(scope.group_ids)
    if any(group_id not in managed for group_id in group_ids):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "You can change only the groups that you manage.",
        )
    if users_outside_managed_groups(user, user_ids, db_session):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "You can give the integration only to members of the groups "
            "that you manage.",
        )


def set_availability__no_commit(
    user: User,
    integration: Integration,
    update: IntegrationAvailabilityUpdate,
    db_session: Session,
) -> None:
    """Set who gets a locked integration that the user manages: the company
    setting, the group settings and the user grants, within the user's
    ``availability_scope``. A write with no company setting keeps it, so a
    scoped manager can leave it out. While the integration needs setup, only a
    change that gives no more access than now is accepted."""
    policy = (
        POLICY_OF_AVAILABILITY[update.state]
        if update.state is not None
        else integration.installation_policy
    )
    group_changes = {
        setting.group_id: (
            POLICY_OF_AVAILABILITY[setting.state] if setting.state is not None else None
        )
        for setting in update.group_settings
    }
    granted = (
        {
            grant.user_id
            for grant in load_integration_user_grants(integration.id, db_session)
        }
        if update.added_user_ids or update.removed_user_ids
        else set()
    )
    # The grants that the write changes; adding a granted user, or removing
    # one with no grant, changes nothing.
    added = set(update.added_user_ids) - granted
    removed = set(update.removed_user_ids) & granted
    scope = availability_scope(user, db_session)
    if scope.group_ids is not None and policy != integration.installation_policy:
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "Only an organization-wide action manager can change the "
            "organization setting.",
        )
    check_grant_scope(user, scope, group_changes, added | removed, db_session)
    setup_reason = admin_setup_reason(integration, db_session)
    check_company_setting_change(integration, policy, setup_reason)
    check_group_setting_changes(
        integration, group_changes, db_session, policy, setup_reason
    )
    # A new user grant gives the integration to more people.
    if added:
        refuse_wider_access_while_needs_setup(setup_reason)
    integration.installation_policy = policy
    db_session.flush()
    if added or removed:
        change_integration_user_grants__no_commit(
            integration, added, removed, db_session
        )
    if group_changes:
        set_integration_group_settings__no_commit(
            integration, group_changes, db_session
        )


def _owner_emails(
    integrations: Collection[Integration], db_session: Session
) -> dict[int, str]:
    """The email of the owner of each integration that has one."""
    owner_ids = {
        integration.id: integration.owner_user_id
        for integration in integrations
        if integration.owner_user_id is not None
    }
    emails = {
        owner.id: owner.email
        for owner in fetch_users_by_ids(db_session, list(set(owner_ids.values())))
    }
    return {
        integration_id: emails[owner_id]
        for integration_id, owner_id in owner_ids.items()
        if owner_id in emails
    }


def _admin_state(
    integration: Integration,
    organization: IntegrationStatus,
    oauth_client: IntegrationOAuthClient | None,
    servers: Sequence[MCPServer],
) -> tuple[IntegrationAvailability, IntegrationStateReason | None, str | None]:
    """The company setting of an integration for admins, what its setup
    needs, and the service's own words."""
    state = AVAILABILITY_OF_POLICY[integration.installation_policy]
    problem = _setup_problem(integration, organization)
    entry = catalog_entry_of(server.server_url for server in servers)
    if problem is IntegrationStateReason.NOT_SET_UP:
        return state, _setup_reason(integration, oauth_client, entry)[0], None
    if problem is not None:
        return state, problem, organization.reason
    onyx = uses_onyx_client(
        entry, oauth_client.provider_mode if oauth_client is not None else None
    )
    if onyx and any(
        server.enabled
        and (match := catalog_product_of(server.server_url)) is not None
        and not product_allowed(match.product, onyx)
        for server in servers
    ):
        return state, IntegrationStateReason.NEEDS_OWN_CLIENT, None
    return state, None, None


def _admin_views(
    user: User,
    integrations: Collection[Integration],
    db_session: Session,
    *,
    skip_unknown: bool = False,
) -> list[AdminIntegration]:
    shapes = _shapes(integrations, skip_unknown=skip_unknown)
    integrations = [i for i in integrations if i.id in shapes]
    owner_emails = _owner_emails(integrations, db_session)
    statuses = _organization_statuses(integrations, db_session)
    managed = managed_integration_ids(user, integrations, db_session)
    access = _access_views(
        integrations,
        _integration_states(user, db_session),
        integration_statuses(integrations, user, db_session),
        managed,
    )
    action_counts = count_integration_actions(
        [integration.id for integration in integrations], db_session
    )
    ids = [integration.id for integration in integrations]
    oauth_clients = get_oauth_clients(db_session, ids)
    servers = list_mcp_servers_by_integration(
        [i.id for i in integrations if i.kind is IntegrationKind.MCP], db_session
    )
    views: list[AdminIntegration] = []
    for integration in integrations:
        integration_servers = servers.get(integration.id, [])
        entry = catalog_entry_of(server.server_url for server in integration_servers)
        state, reason, message = _admin_state(
            integration,
            statuses[integration.id],
            oauth_clients.get(integration.id),
            integration_servers,
        )
        can_manage = integration.id in managed
        views.append(
            AdminIntegration(
                id=integration.id,
                kind=integration.kind,
                shape=shapes[integration.id],
                name=integration.name,
                description=integration.description,
                auth_mode=integration.auth_mode,
                auth_method=integration.auth_method,
                access=access[integration.id],
                created_by_email=owner_emails.get(integration.id),
                action_count=action_counts[integration.id],
                state=state,
                setup_reason=reason,
                message=message,
                organization_status=(
                    statuses[integration.id]
                    if integration.auth_mode is IntegrationAuthMode.SHARED
                    else None
                ),
                can_manage=can_manage,
                catalog_key=entry.key if entry is not None else None,
                can_delete=can_manage,
            )
        )
    return views


def list_admin_integrations(user: User, db_session: Session) -> list[AdminIntegration]:
    """Each integration for an organization-wide manager. Another manager
    gets the ones it manages and the ones it has access to."""
    integrations = list_integrations(db_session)
    if not has_global_permission(user, Permission.MANAGE_ACTIONS):
        shown = set(_integration_states(user, db_session)) | managed_integration_ids(
            user, integrations, db_session
        )
        integrations = [
            integration for integration in integrations if integration.id in shown
        ]
    return _admin_views(user, integrations, db_session, skip_unknown=True)


def _validate_mcp_transport(transport: MCPTransport) -> None:
    if transport not in REMOTE_MCP_TRANSPORTS:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, UNSUPPORTED_TRANSPORT_MESSAGE)


def _config_view(
    integration: Integration, shape: IntegrationShape, db_session: Session
) -> IntegrationConfigView:
    if shape is IntegrationShape.MCP_SERVER:
        servers = list_mcp_servers(integration.id, db_session)
        sign_in = mcp_server_config(servers).sign_in_endpoint
        if sign_in is None:
            raise OnyxError(OnyxErrorCode.NOT_FOUND, "The MCP server is missing.")
        entry = catalog_entry_of(server.server_url for server in servers)
        client_row = get_oauth_client(db_session, integration.id)
        onyx = uses_onyx_client(
            entry, client_row.provider_mode if client_row is not None else None
        )
        loaded = listed_mcp_server_ids(integration.id, db_session)
        rows = {
            match.product.key: server
            for server in servers
            if (match := catalog_product_of(server.server_url)) is not None
        }
        products: list[CatalogProductView] = []
        for product in entry.products if entry is not None else ():
            server = rows.get(product.key)
            allowed = product_allowed(product, onyx)
            products.append(
                CatalogProductView(
                    key=product.key,
                    name=product.name,
                    url=server.server_url if server is not None else product.url,
                    enabled=server is not None and server.enabled,
                    mcp_server_id=server.id if server is not None else None,
                    allowed=allowed,
                    reason=(
                        IntegrationStateReason.NEEDS_OWN_CLIENT
                        if not allowed
                        else IntegrationStateReason.TOOLS_NOT_LOADED
                        if server is not None
                        and server.enabled
                        and server.id not in loaded
                        else None
                    ),
                )
            )
        return McpServerConfigView(
            server_url=sign_in.url,
            transport=sign_in.transport or MCPTransport.STREAMABLE_HTTP,
            sends_chat_file_ids=sign_in.sends_chat_file_ids,
            catalog_key=entry.key if entry is not None else None,
            products=products,
            uses_onyx_client=onyx,
        )
    if shape is IntegrationShape.INDEX_ONLY:
        client_row = get_oauth_client(db_session, integration.id)
        preset = index_preset_of(
            client_row.authorization_url if client_row is not None else None
        )
        return IndexOnlyConfig(source=preset.source if preset is not None else None)
    if shape is IntegrationShape.OPENAPI:
        api_app = get_api_app_for_integration(integration.id, db_session)
        if api_app is None or api_app.openapi_document is None:
            raise OnyxError(OnyxErrorCode.NOT_FOUND, "The OpenAPI schema is missing.")
        try:
            spec = parse_openapi_document(api_app.openapi_document)
        except ValueError as e:
            raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, str(e)) from e
        return _openapi_view(api_app.openapi_document, spec)
    api_app = get_api_app_for_integration(integration.id, db_session)
    if api_app is None or api_app.graphql_schema is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "The GraphQL schema is missing.")
    return GraphQLConfigInput(
        endpoint_url=api_app.base_url, graphql_schema=api_app.graphql_schema
    )


def _oauth_client_view(
    oauth_client: IntegrationOAuthClient | None, *, can_edit: bool
) -> OAuthClientView | None:
    """Only a reader that can edit the sign-in sees the client that an admin
    entered, with its secret masked."""
    if oauth_client is None:
        return None
    credentials = read_oauth_client(oauth_client)
    entered = can_edit and is_entered_client(credentials, oauth_client.provider_mode)
    return OAuthClientView(
        provider_mode=oauth_client.provider_mode,
        authorization_url=oauth_client.authorization_url or "",
        token_url=oauth_client.token_url or "",
        scopes=oauth_client.scopes,
        additional_params=oauth_client.additional_params,
        pkce=oauth_client.pkce,
        token_endpoint_auth_method=oauth_client.token_endpoint_auth_method,
        client_id=credentials.client_id if entered else None,
        client_secret=(
            mask_string(credentials.client_secret)
            if entered and credentials.client_secret
            else None
        ),
    )


def keep_masked_values(
    values: Mapping[str, str], stored: Mapping[str, str]
) -> dict[str, str]:
    """A masked value means "keep the stored one", as a client sends back
    what it read."""
    resolved: dict[str, str] = {}
    for key, value in values.items():
        if not is_masked_credential(value):
            resolved[key] = value
            continue
        kept = stored.get(key)
        if kept is None:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                f"'{key}' was sent as a masked value but has no stored value to "
                "keep. Send the actual value.",
            )
        resolved[key] = kept
    return resolved


def masked_header_template(
    header_template: Mapping[str, str] | None,
) -> dict[str, str] | None:
    """A value with no placeholder is a stored secret, so it is masked."""
    if header_template is None:
        return None
    return {
        name: value if has_placeholder(value) else mask_string(value)
        for name, value in header_template.items()
    }


def admin_detail(
    user: User,
    integration: Integration,
    db_session: Session,
    *,
    own_private: bool = False,
) -> AdminIntegrationDetail:
    """With ``own_private`` (the member routes), the caller owns the private
    integration, so it sees its header template and OAuth client as a
    manager does."""
    view = _admin_views(user, [integration], db_session)[0]
    can_edit = view.can_manage or own_private
    return AdminIntegrationDetail(
        **view.model_dump(),
        config=_config_view(integration, view.shape, db_session),
        credential_fields=_credential_fields(integration),
        header_template=(
            masked_header_template(integration.header_template) if can_edit else None
        ),
        users_can_save_always_allow=integration.users_can_save_always_allow,
        oauth_client=_oauth_client_view(
            get_oauth_client(db_session, integration.id), can_edit=can_edit
        ),
        group_settings=[
            IntegrationGroupSettingView(
                group_id=setting.group_id,
                group_name=setting.group_name,
                state=AVAILABILITY_OF_POLICY[setting.installation_policy],
            )
            for setting in load_integration_group_settings(integration.id, db_session)
        ],
        user_grants=(
            [
                IntegrationUserGrantView(user_id=grant.user_id, email=grant.email)
                for grant in load_integration_user_grants(integration.id, db_session)
            ]
            if view.can_manage
            else []
        ),
        access_scope=availability_scope(user, db_session),
        extra_server_urls=list(integration.extra_server_urls),
    )


def admin_actions(
    integration: Integration, db_session: Session
) -> IntegrationActionsResponse:
    rows = get_policy_rows(db_session, integration.id, None)
    default_row = rows.admin.get(None)
    actions = list_integration_actions(integration.id, db_session)
    return IntegrationActionsResponse(
        default_policy=(
            STORED_TO_EFFECTIVE[default_row] if default_row is not None else None
        ),
        actions=_action_views(
            integration.kind,
            actions,
            rows.admin,
            {
                action.id
                for action in safe_test_actions(integration, actions, db_session)
            },
        ),
    )


def _stored_value(
    policy: EffectivePolicy | None,
) -> IntegrationActionPolicyValue | None:
    return IntegrationActionPolicyValue(policy.value) if policy is not None else None


def save_connection_fields__no_commit(
    integration: Integration,
    user: User | None,
    fields: Mapping[str, str],
    db_session: Session,
) -> None:
    """Check the key with the server of an MCP integration, then save the
    connection of ``user``, or of the organization when ``user`` is None.
    The check runs before the save locks the integration row. The user's
    own connection turns the integration on for the user. A client
    credentials sign-in takes no fields: Onyx gets a new token."""
    if integration.auth_method is IntegrationAuthMethod.CLIENT_CREDENTIALS:
        if user is not None or fields:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "A client credentials sign-in has only the organization "
                "connection, and it takes no fields.",
            )
        connect_client_credentials__no_commit(integration, db_session)
        return
    if user is not None:
        # A user with no access saves nothing, and its key reaches no server.
        member_access_state(user.id, integration, db_session)
    fields = checked_credential_fields(integration, fields)
    check_mcp_credential_fields(
        integration, fields, user.email if user is not None else None, db_session
    )
    connect_with_fields__no_commit(integration, user, fields, db_session)
    if user is not None:
        set_member_on__no_commit(user.id, integration, True, db_session)


def set_admin_actions__no_commit(
    integration: Integration, request: IntegrationActionsUpdate, db_session: Session
) -> None:
    check_integration_action_ids(integration.id, request.actions, db_session)
    # Only the fields that the request names change, so a save from a stale
    # page does not undo a newer save of another action.
    values: dict[int | None, IntegrationActionPolicyValue | None] = {}
    if "default_policy" in request.model_fields_set:
        values[None] = _stored_value(request.default_policy)
    values.update(
        {
            action_id: _stored_value(policy)
            for action_id, policy in request.actions.items()
        }
    )
    set_policy_rows__no_commit(
        integration_id=integration.id,
        user_id=None,
        values=values,
        db_session=db_session,
    )


def refresh_actions__no_commit(
    user: User, integration: Integration, db_session: Session
) -> None:
    with _reaching(integration.name):
        _discover_and_sync(integration, user, db_session)


def load_mcp_actions_for_test__no_commit(
    user: User, integration: Integration, db_session: Session
) -> McpServerActions:
    """The live tool list of each MCP server of the integration, with the
    sign-in of ``user``. The listing adds and updates actions and removes
    none: another account can list more tools, and a removal deletes the
    policies of the action. When every server refuses the credential, the
    connection needs a reconnect, so the pages stop showing it as
    connected."""
    target = _mcp_target(integration.id, db_session)
    with _reaching(integration.name):
        listing = fetch_mcp_actions(integration, user, db_session)
    _save_mcp_listing__no_commit(
        integration, target, listing, db_session, by_admin=False
    )
    return listing


def refresh_mcp_actions_in_background(integration_id: int) -> None:
    """Load the server's tools again in a thread, at most once each
    MCP_ACTIONS_REFRESH_INTERVAL_S, so a tool change on the server reaches
    chat without an admin refresh. Onyx opens a session for each request, so
    a server cannot send ``list_changed``; this timer is the bound instead.
    The refresh updates actions and removes none, because a removal deletes
    the action's policies. Every member reads the catalog, so the refresh
    acts as no user: no member's saved values or email reach the server, and
    a server that needs them is not refreshed. Only an admin refresh changes
    the catalog of such a server. A public ``ttlMs`` hint longer than the
    interval delays the next refresh, up to MCP_ACTIONS_MAX_REFRESH_TTL_S."""
    try:
        # The key holds this refresh's own token, so only this refresh can
        # extend it, and not after an update deleted it.
        token = uuid4().hex
        if not get_cache_backend().set_if_absent(
            f"{_MCP_ACTIONS_REFRESH_KEY_PREFIX}{integration_id}",
            token,
            ex=MCP_ACTIONS_REFRESH_INTERVAL_S,
        ):
            return
        start_thread_with_context(
            _refresh_mcp_actions,
            name=f"mcp-actions-refresh-{integration_id}",
            daemon=True,
            args=(integration_id, token),
        )
    except Exception:
        logger.exception("Integration %s: could not start the refresh", integration_id)


def _refresh_mcp_actions(integration_id: int, token: str) -> None:
    try:
        # No session stays open while the server answers, which can take
        # minutes.
        with get_session_with_current_tenant() as db_session:
            integration = get_integration_by_id(integration_id, db_session)
            if (
                integration is None
                or integration.kind is not IntegrationKind.MCP
                # One member's credential can list tools, descriptions and
                # argument choices that are about that member's account, and
                # every member reads the catalog. Only an admin refresh
                # changes it.
                or integration.auth_mode is IntegrationAuthMode.INDIVIDUAL
            ):
                return
            name = integration.name
            target = _mcp_target(integration_id, db_session)
            fetch = prepare_mcp_actions_fetch(
                integration, None, db_session, reject_credentials=False
            )
        with _reaching(name, log_traceback=False):
            listing = fetch()
        with get_session_with_current_tenant() as db_session:
            integration = get_integration_by_id(integration_id, db_session)
            if integration is None:
                return
            _save_mcp_listing__no_commit(
                integration, target, listing, db_session, by_admin=False
            )
            db_session.commit()
        ttl = listing.refresh_ttl_seconds
        if ttl is not None and ttl > MCP_ACTIONS_REFRESH_INTERVAL_S:
            get_cache_backend().renew_if_value(
                f"{_MCP_ACTIONS_REFRESH_KEY_PREFIX}{integration_id}",
                token.encode(),
                min(ttl, MCP_ACTIONS_MAX_REFRESH_TTL_S),
            )
    except OnyxError as error:
        logger.warning(
            "Integration %s: action refresh failed: %s", integration_id, error.detail
        )
    except Exception:
        logger.exception("Integration %s: action refresh failed", integration_id)


def load_unloaded_mcp_actions(
    integration_id: int, user: User, db_session: Session
) -> None:
    """Load the actions of the MCP servers of an integration that have no
    available action, with the sign-in that `user` just saved, so the chat
    that asked to connect gets its tools. A server that does not answer
    keeps what it has until a refresh."""
    integration = get_integration_by_id(integration_id, db_session)
    if (
        integration is None
        or integration.kind is not IntegrationKind.MCP
        or {
            endpoint.mcp_server_id
            for endpoint in load_mcp_server_config(
                integration, db_session
            ).enabled_endpoints
        }
        <= loaded_mcp_server_ids(integration_id, db_session)
    ):
        return
    try:
        fetch_and_save_unloaded_mcp_actions(integration, user, db_session)
    except OnyxError as error:
        db_session.rollback()
        logger.info(
            "Integration %s: no actions after the sign-in: %s",
            integration_id,
            error.detail,
        )


def fetch_and_save_unloaded_mcp_actions(
    integration: Integration,
    user: User,
    db_session: Session,
    *,
    renew_token: bool = True,
) -> None:
    """Ask the MCP servers of the integration for their tools with the
    sign-in of `user`, and save the actions of each server that has no
    available action. The listing only adds: a member's server can
    list fewer tools than the admin's. Raises the error of the listing.
    `renew_token` as for `fetch_mcp_actions`. Commits `db_session`."""
    integration_id = integration.id
    target = _mcp_target(integration_id, db_session)
    with _reaching(integration.name):
        listing = fetch_mcp_actions(
            integration, user, db_session, renew_token=renew_token
        )
    # Discovery ran before the lock. Under it, another sign-in that loaded
    # the actions meanwhile, or a changed server, keeps what is stored.
    lock_integration__no_commit(integration_id, db_session)
    if _mcp_target(integration_id, db_session) == target:
        # Only the servers with no available action take this listing.
        loaded = loaded_mcp_server_ids(integration_id, db_session)
        _save_mcp_actions(
            integration,
            listing.model_copy(
                update={
                    "actions": [
                        spec
                        for spec in listing.actions
                        if spec.mcp_server_id not in loaded
                    ]
                }
            ),
            db_session,
            by_admin=False,
        )
    db_session.commit()


def _has_available_actions(integration_id: int, db_session: Session) -> bool:
    return any(
        action.available
        for action in list_integration_actions(integration_id, db_session)
    )


def check_chat_can_use(
    integration_id: int, name: str, user: User, db_session: Session
) -> None:
    """Refuse unless a chat of ``user`` gets tools from the integration: it
    is signed in (`signed_in`), and an MCP server has actions. A server that
    has none loads them first, as after a sign-in, so a load that failed then
    gets another try. Commits ``db_session`` when it loads actions."""
    integration = get_integration_by_id(integration_id, db_session)
    if integration is None or not signed_in(integration_id, user, db_session):
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, f"{name} is not connected")
    if integration.kind is not IntegrationKind.MCP:
        return
    load_unloaded_mcp_actions(integration_id, user, db_session)
    if not _has_available_actions(integration_id, db_session):
        raise OnyxError(
            OnyxErrorCode.BAD_GATEWAY,
            f"{name} is connected, but Onyx could not load its actions. Try "
            "again, or ask an admin to refresh its actions.",
        )


def _integration_states(
    user: User, db_session: Session
) -> dict[int, UserIntegrationState]:
    """Each integration the user has access to, with the user's install
    setting and choice."""
    return {
        state.integration_id: state
        for state in load_user_integration_states([user.id], db_session)
    }


def _saved_credential_values(
    user: User, integrations: Collection[Integration], db_session: Session
) -> dict[int, dict[str, str]]:
    """The masked values the user saved for each api_key integration with a
    connection for each user."""
    keyed = {
        integration.id: credential_field_keys(integration)
        for integration in integrations
        if integration.auth_mode is IntegrationAuthMode.INDIVIDUAL
        and integration.auth_method is IntegrationAuthMethod.API_KEY
    }
    connections = list_connections(db_session, list(keyed), user.id)
    values: dict[int, dict[str, str]] = {}
    for integration_id, keys in keyed.items():
        connection = connections.get((integration_id, user.id))
        if connection is None:
            continue
        fields = read_connection_secret(connection).fields
        values[integration_id] = {
            key: mask_string(fields[key]) for key in keys if key in fields
        }
    return values


def _match_urls(
    servers: Sequence[MCPServer],
) -> tuple[dict[int, str], list[str]]:
    """What plugin needs match: the ID and the URL of each server that is on,
    and the URLs of the servers that are off. A product of the integration's
    catalog entry that was never on has no server row, and is off at its
    catalog URL."""
    entry = catalog_entry_of(server.server_url for server in servers)
    keys = {
        match.product.key
        for server in servers
        if (match := catalog_product_of(server.server_url)) is not None
    }
    return (
        {server.id: server.server_url for server in servers if server.enabled},
        [server.server_url for server in servers if not server.enabled]
        + [
            product.url
            for product in (entry.products if entry is not None else ())
            if product.key not in keys
        ],
    )


def _member_views(
    user: User,
    integrations: Collection[Integration],
    states: Mapping[int, UserIntegrationState],
    db_session: Session,
    *,
    skip_unknown: bool = False,
) -> list[MemberIntegration]:
    shapes = _shapes(integrations, skip_unknown=skip_unknown)
    integrations = [i for i in integrations if i.id in shapes]
    statuses = integration_statuses(integrations, user, db_session)
    access = _access_views(
        integrations,
        states,
        statuses,
        managed_integration_ids(user, integrations, db_session),
    )
    mcp_servers = list_mcp_servers_by_integration(
        [
            integration.id
            for integration in integrations
            if integration.kind is IntegrationKind.MCP
        ],
        db_session,
    )
    saved_values = _saved_credential_values(user, integrations, db_session)
    private = own_private_integration_ids(user, integrations, db_session)
    views: list[MemberIntegration] = []
    for integration in integrations:
        servers = mcp_servers.get(integration.id, [])
        entry = catalog_entry_of(server.server_url for server in servers)
        on_servers, off_urls = _match_urls(servers)
        views.append(
            MemberIntegration(
                id=integration.id,
                kind=integration.kind,
                shape=shapes[integration.id],
                name=integration.name,
                description=integration.description,
                auth_mode=integration.auth_mode,
                auth_method=integration.auth_method,
                credential_fields=_credential_fields(integration),
                status=statuses[integration.id],
                access=access[integration.id],
                users_can_save_always_allow=integration.users_can_save_always_allow,
                credential_values=saved_values.get(integration.id, {}),
                server_url=(
                    servers[0].server_url if servers and entry is None else None
                ),
                catalog_key=entry.key if entry is not None else None,
                products=[
                    MemberProductView(key=match.product.key, name=match.product.name)
                    for server in servers
                    if entry is not None
                    and server.enabled
                    and (match := catalog_product_of(server.server_url)) is not None
                ],
                created_by_you=integration.owner_user_id == user.id,
                private_to_you=integration.id in private,
                extra_server_urls=list(integration.extra_server_urls),
                mcp_servers=on_servers,
                off_server_urls=off_urls,
            )
        )
    return views


def list_member_integrations(
    user: User, db_session: Session, *, each_integration: bool = False
) -> list[MemberIntegration]:
    """Each integration the user has access to, and each one an admin made
    available only to groups the user is not in (``no_access``). With
    ``each_integration``, a ``no_access`` row for each other integration
    too, for server-side matching only: never return these rows to the user."""
    states = _integration_states(user, db_session)
    listed = group_limited_integration_ids(user.id, db_session)
    return _member_views(
        user,
        list_integrations_by_ids(list(states), db_session),
        states,
        db_session,
        skip_unknown=True,
    ) + _no_access_views(
        user,
        list_integrations_by_ids(
            inaccessible_integration_ids(user.id, db_session)
            if each_integration
            else listed,
            db_session,
        ),
        set(listed),
        db_session,
    )


def _no_access_views(
    user: User,
    integrations: Collection[Integration],
    listed: Collection[int],
    db_session: Session,
) -> list[MemberIntegration]:
    """Only what a row shows: no configuration, connection or owner. The
    creator of an integration has access to it, so no row is the user's own.
    ``listed``: the integrations that the
    member list shows. A row is ``MemberIntegration.listed`` also when the
    user manages the integration."""
    shapes = _shapes(integrations, skip_unknown=True)
    integrations = [i for i in integrations if i.id in shapes]
    mcp_servers = list_mcp_servers_by_integration(
        [
            integration.id
            for integration in integrations
            if integration.kind is IntegrationKind.MCP
        ],
        db_session,
    )
    match_urls = {
        integration.id: _match_urls(mcp_servers.get(integration.id, []))
        for integration in integrations
    }
    status = IntegrationStatus(state=ConnectionState.NOT_CONNECTED, reason=None)
    access = _access_views(
        integrations,
        {},
        {integration.id: status for integration in integrations},
        managed_integration_ids(user, integrations, db_session),
    )
    return [
        MemberIntegration(
            id=integration.id,
            kind=integration.kind,
            shape=shapes[integration.id],
            name=integration.name,
            description=integration.description,
            auth_mode=integration.auth_mode,
            auth_method=integration.auth_method,
            credential_fields=[],
            status=status,
            access=access[integration.id],
            users_can_save_always_allow=integration.users_can_save_always_allow,
            credential_values={},
            server_url=None,
            catalog_key=(
                entry.key
                if (
                    entry := catalog_entry_of(
                        server.server_url
                        for server in mcp_servers.get(integration.id, [])
                    )
                )
                is not None
                else None
            ),
            listed=integration.id in listed or access[integration.id].can_manage,
            extra_server_urls=list(integration.extra_server_urls),
            mcp_servers=match_urls[integration.id][0],
            off_server_urls=match_urls[integration.id][1],
        )
        for integration in integrations
    ]


def member_view(
    user: User, integration: Integration, db_session: Session
) -> MemberIntegration:
    states = {
        state.integration_id: state
        for state in load_user_integration_states(
            [user.id], db_session, [integration.id]
        )
    }
    return _member_views(user, [integration], states, db_session)[0]


def get_member_integration(
    user: User, integration_id: int, db_session: Session
) -> Integration:
    integration = _integration_or_404(integration_id, db_session)
    if not user_can_use_integration(db_session, integration_id, user.id):
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Integration not found.")
    return integration


def member_actions(
    user: User, integration: Integration, db_session: Session
) -> list[MemberAction]:
    rows = get_policy_rows(db_session, integration.id, user.id)
    return [
        MemberAction(
            **view.model_dump(),
            user_policy=(
                STORED_TO_EFFECTIVE[rows.user[view.id]]
                if view.id in rows.user
                else None
            ),
        )
        for view in _action_views(
            integration.kind,
            list_integration_actions(integration.id, db_session),
            rows.admin,
        )
    ]


def member_detail(
    user: User,
    integration: Integration,
    view: MemberIntegration,
    db_session: Session,
) -> MemberIntegrationDetail:
    """The page of an integration: its member `view` and its actions."""
    return MemberIntegrationDetail(
        **view.model_dump(),
        actions=member_actions(user, integration, db_session),
    )


def action_grants(
    user: User, integration: Integration, db_session: Session
) -> ActionGrantsResponse:
    return ActionGrantsResponse(
        users_can_save_always_allow=integration.users_can_save_always_allow,
        actions=member_actions(user, integration, db_session),
    )


def set_action_grants__no_commit(
    user: User,
    integration: Integration,
    grants: Mapping[int, EffectivePolicy | None],
    db_session: Session,
) -> None:
    lock_integration__no_commit(integration.id, db_session)
    check_integration_action_ids(integration.id, grants, db_session)
    views = {
        view.id: view
        for view in _action_views(
            integration.kind,
            list_integration_actions(integration.id, db_session),
            get_policy_rows(db_session, integration.id, None).admin,
        )
    }
    # A value equal to the admin value is not saved, so it follows the admin.
    # Ask is always saved: it is the user's only way to make an agent's Allow
    # ask again. None clears the choice.
    values = {
        action_id: (
            None
            if value == views[action_id].effective_admin_policy
            and value is not EffectivePolicy.ASK
            else value
        )
        for action_id, value in grants.items()
    }
    for action_id, value in sorted(values.items()):
        if value is None or value is EffectivePolicy.BLOCKED:
            continue
        view = views[action_id]
        if view.effective_admin_policy is EffectivePolicy.BLOCKED:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                f"Your admin blocks {view.display_name}. You cannot change it.",
            )
        if value is not EffectivePolicy.ALLOW:
            continue
        if not integration.users_can_save_always_allow:
            raise OnyxError(
                OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
                f"Your admin does not let users save Always allow for {integration.name}.",
            )
        if view.always_asks:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                f"Onyx asks for approval for each {view.display_name} request. "
                "You cannot save Always allow for it.",
            )
    set_policy_rows__no_commit(
        integration_id=integration.id,
        user_id=user.id,
        values={action_id: _stored_value(value) for action_id, value in values.items()},
        db_session=db_session,
    )


def agent_catalog(user: User, db_session: Session) -> list[AgentIntegrationOption]:
    """Each integration that the user has access to, in name order."""
    listed = list_integrations_by_ids(
        list(_integration_states(user, db_session)), db_session
    )
    shapes = _shapes(listed, skip_unknown=True)
    # An index integration has no actions for an agent.
    integrations = [
        i
        for i in listed
        if i.id in shapes and shapes[i.id] is not IntegrationShape.INDEX_ONLY
    ]
    integration_ids = [integration.id for integration in integrations]
    actions = list_integration_actions_by_id(integration_ids, db_session)
    policy_rows = list_policy_rows(db_session, integration_ids, None)
    return [
        AgentIntegrationOption(
            id=integration.id,
            name=integration.name,
            description=integration.description,
            kind=integration.kind,
            shape=shapes[integration.id],
            users_can_save_always_allow=integration.users_can_save_always_allow,
            actions=_action_views(
                integration.kind,
                actions[integration.id],
                policy_rows[integration.id].admin,
            ),
        )
        for integration in sorted(
            integrations,
            key=lambda integration: (integration.name.lower(), integration.id),
        )
    ]


# Each member list and plugin check scans these, so one integration holds few.
MAX_LINKED_SERVER_URLS = 20


def link_server_url__no_commit(integration: Integration, url: str) -> list[str]:
    problem = mcp_server_url_problem(url)
    normalized = normalize_mcp_server_url(url)
    if problem is not None or normalized is None:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "Enter the MCP server URL of the plugin."
        )
    key = server_identity(normalized)
    urls = list(integration.extra_server_urls)
    if key not in {server_identity(existing) for existing in urls}:
        if len(urls) >= MAX_LINKED_SERVER_URLS:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                f"An integration can serve at most {MAX_LINKED_SERVER_URLS} "
                "linked URLs. Remove one first.",
            )
        urls.append(normalized)
    integration.extra_server_urls = urls
    return urls


def unlink_server_url__no_commit(integration: Integration, url: str) -> list[str]:
    key = server_identity(url)
    urls = [
        existing
        for existing in integration.extra_server_urls
        if server_identity(existing) != key
    ]
    integration.extra_server_urls = urls
    return urls
