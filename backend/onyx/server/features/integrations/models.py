"""Request and response shapes of the integration API."""

from enum import Enum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from onyx.configs.constants import DocumentSource
from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationKind,
    IntegrationOAuthProviderMode,
    MCPTransport,
    OAuthTokenEndpointAuthMethod,
    PluginInstallationPolicy,
)
from onyx.integrations.connection_models import IntegrationStatus
from onyx.integrations.models import (
    CatalogSetupStep,
    EffectivePolicy,
    IntegrationStateReason,
    SavedPolicy,
)
from onyx.oauth.models import SafeOAuthReturnPath
from onyx.server.features.mcp.models import HeaderTemplate


class IntegrationShape(str, Enum):
    MCP_SERVER = "mcp_server"
    OPENAPI = "openapi"
    GRAPHQL = "graphql"
    INDEX_ONLY = "index_only"


class CredentialField(BaseModel):
    key: str
    label: str
    secret: bool


class MemberIntegrationState(str, Enum):
    """What one user gets from an integration. ``IntegrationAccess.reason``
    says why it is not connected."""

    # Only an admin can change it: the user has no access, its setup is not
    # done, or it is broken for everyone.
    NOT_AVAILABLE = "not_available"
    # The user can connect it: the user never connected or turned it off,
    # or the sign-in expired, was revoked or needs more access.
    NOT_CONNECTED = "not_connected"
    # Chat uses it for the user. An integration with no sign-in of its own
    # (none, or one organization account) needs only access and the user's
    # choice.
    CONNECTED = "connected"


class IntegrationAvailability(str, Enum):
    """The admin's choice of who gets an integration, for the company or for
    one group. Off: only the users and the groups whose own
    setting is not off keep it. Available: each member with access can
    connect it. Required: it is on for each member with access."""

    OFF = "off"
    AVAILABLE = "available"
    REQUIRED = "required"


POLICY_OF_AVAILABILITY: dict[IntegrationAvailability, PluginInstallationPolicy] = {
    IntegrationAvailability.OFF: PluginInstallationPolicy.NOT_AVAILABLE,
    IntegrationAvailability.AVAILABLE: PluginInstallationPolicy.AVAILABLE,
    IntegrationAvailability.REQUIRED: PluginInstallationPolicy.REQUIRED,
}
AVAILABILITY_OF_POLICY = {
    policy: availability for availability, policy in POLICY_OF_AVAILABILITY.items()
}


class IntegrationAccess(BaseModel):
    """The access facts of one integration for the user who reads it."""

    state: MemberIntegrationState
    # Why the state is not connected.
    reason: IntegrationStateReason | None = None
    # The service's own words, when it gave some.
    message: str | None = None
    # On for the user whatever the user's choice.
    required: bool = False
    installation_policy: PluginInstallationPolicy
    user_choice: bool | None
    # On for the user: Required, or the user connected it.
    user_enabled: bool
    can_manage: bool


class IntegrationActionView(BaseModel):
    # The identity that every reference to the action uses.
    id: int
    # The action's name: the MCP tool name, the OpenAPI operationId, the
    # GraphQL root field. A label, not an identity.
    key: str
    # False: no listing has confirmed the action since its server changed or
    # stopped answering. Chat does not offer it; its settings stay.
    available: bool
    display_name: str
    description: str | None
    read_only: bool | None
    default_policy: EffectivePolicy
    admin_policy: EffectivePolicy | None
    effective_admin_policy: EffectivePolicy
    # Onyx asks before each call, whatever the policy is, unless Blocked.
    always_asks: bool
    # The top-level arguments of the action, which an agent can override.
    argument_names: list[str] = []
    # The MCP server of an MCP tool; None for another action.
    mcp_server_id: int | None = None
    # A safe call that an admin can run as a test of the sign-in.
    can_test: bool = False


class MemberAction(IntegrationActionView):
    # The user's own setting; None follows the admin.
    user_policy: EffectivePolicy | None


class MemberProductView(BaseModel):
    """A product of a catalog integration that is on."""

    key: str
    name: str


class MemberIntegration(BaseModel):
    id: int
    kind: IntegrationKind
    shape: IntegrationShape
    name: str
    description: str | None
    auth_mode: IntegrationAuthMode
    auth_method: IntegrationAuthMethod | None
    credential_fields: list[CredentialField]
    status: IntegrationStatus
    access: IntegrationAccess
    users_can_save_always_allow: bool
    credential_values: dict[str, str]
    # The URL of an MCP server added by URL. None for a catalog integration:
    # its products are its servers.
    server_url: str | None
    # The catalog entry whose products all servers of the integration are,
    # also when an admin added them by URL. None for another integration.
    catalog_key: str | None
    # The products of a catalog integration that are on. Empty for an
    # integration that is not from the Onyx catalog.
    products: list[MemberProductView] = []
    # The user added this integration.
    created_by_you: bool = False
    # The user changes it on the member routes: the user added it, it is Off
    # and given to nobody else, and the user has create:integrations.
    private_to_you: bool = False
    # The names of the user's installed plugins that need this integration.
    # Only the member list and page fill it (plugin_needs.with_plugin_users).
    used_by_plugins: list[str] = []
    # False for a no_access row that only matches plugin servers and that the
    # user does not manage: the user cannot see it, so the user may not learn
    # its name or ID.
    listed: bool = Field(default=True, exclude=True)
    # For matching plugin servers on the server only; members never see it.
    extra_server_urls: list[str] = Field(default=[], exclude=True)
    # The ID and the URL of each MCP server that is on, for matching only.
    mcp_servers: dict[int, str] = Field(default={}, exclude=True)
    # The server URLs of the products that are off, for matching only.
    off_server_urls: list[str] = Field(default=[], exclude=True)


class MemberIntegrationDetail(MemberIntegration):
    actions: list[MemberAction]


class OAuthClientInput(BaseModel):
    # onyx picks Onyx's own client, for a catalog integration where
    # onyx_client_available is true; it takes no client ID or secret.
    provider_mode: IntegrationOAuthProviderMode
    authorization_url: str | None = None
    token_url: str | None = None
    scopes: list[str] | None = None
    additional_params: dict[str, str] | None = None
    pkce: bool | None = None
    # How an entered client authenticates at the token endpoint. Null:
    # automatic, from the methods that the server lists.
    token_endpoint_auth_method: OAuthTokenEndpointAuthMethod | None = None
    client_id: str | None = None
    # On an update, null keeps the stored secret.
    client_secret: str | None = None


class OAuthClientView(BaseModel):
    provider_mode: IntegrationOAuthProviderMode
    authorization_url: str
    token_url: str
    scopes: list[str] | None
    additional_params: dict[str, str] | None
    pkce: bool | None
    token_endpoint_auth_method: OAuthTokenEndpointAuthMethod | None
    client_id: str | None
    # Masked: the first and last characters at most, never the full secret.
    client_secret: str | None


class CatalogProductInput(BaseModel):
    """One product of a catalog integration: its MCP server, at the URL that
    the catalog gives."""

    key: str
    enabled: bool = True


class McpServerConfigInput(BaseModel):
    """An MCP server at ``server_url``, or an integration from the Onyx
    catalog (``catalog_key``), which has one MCP server for each product."""

    shape: Literal[IntegrationShape.MCP_SERVER] = IntegrationShape.MCP_SERVER
    server_url: str | None = None
    transport: MCPTransport = MCPTransport.STREAMABLE_HTTP
    # Send the chat session ID and the chat's file IDs in the MCP _meta of
    # each tool call. None keeps the stored value (off for a new server).
    sends_chat_file_ids: bool | None = None
    # The key of an entry in GET /integrations/catalog, to set up or change
    # its products. A server URL of a catalog product is that product.
    catalog_key: str | None = None
    # The products to change. A product left out keeps its setting. On a
    # create, each product that is on by default and that the OAuth client
    # can use is on.
    products: list[CatalogProductInput] | None = None

    @model_validator(mode="after")
    def _server_url_or_catalog_key(self) -> "McpServerConfigInput":
        if (self.server_url is None) == (self.catalog_key is None):
            raise ValueError("Send a server URL or a catalog key.")
        if self.products is not None and self.catalog_key is None:
            raise ValueError("Only a catalog integration has products.")
        return self


class CatalogProductView(BaseModel):
    key: str
    name: str
    url: str
    enabled: bool
    # The server row of the product; None for a product with no row yet.
    mcp_server_id: int | None = None
    # False: the sign-in client of the integration cannot serve the product
    # (reason needs_own_client).
    allowed: bool
    # needs_own_client, or tools_not_loaded for a product that is on.
    reason: IntegrationStateReason | None = None


class McpServerConfigView(BaseModel):
    shape: Literal[IntegrationShape.MCP_SERVER] = IntegrationShape.MCP_SERVER
    # The URL of the server that a sign-in discovers OAuth from.
    server_url: str
    transport: MCPTransport
    sends_chat_file_ids: bool
    # The catalog entry whose products its servers are.
    catalog_key: str | None = None
    products: list[CatalogProductView] = []
    # The admin picked Onyx's own OAuth client (the onyx provider mode), and
    # this deployment has one for the catalog entry.
    uses_onyx_client: bool = False


class OpenApiConfigInput(BaseModel):
    """A full OpenAPI document, or a base URL and endpoint lines
    (``METHOD /path?query1&query2 Name``). With both, the lines edit the
    given document; with lines only, they edit the stored document, or a new
    one on a create."""

    shape: Literal[IntegrationShape.OPENAPI] = IntegrationShape.OPENAPI
    openapi_document: str | None = None
    base_url: str | None = None
    endpoints: list[str] | None = None
    # "METHOD /path" of each operation to keep; None keeps each one.
    operations: list[str] | None = None

    @model_validator(mode="after")
    def _document_or_lines(self) -> "OpenApiConfigInput":
        if self.endpoints is None:
            if self.openapi_document is None:
                raise ValueError("Send an OpenAPI document or endpoint lines.")
        elif not (self.base_url or "").strip():
            raise ValueError("Send a base URL with the endpoint lines.")
        return self


class DetectedSignIn(BaseModel):
    auth_method: Literal["api_key", "oauth2"]
    header_template: dict[str, str] | None = None
    authorization_url: str | None = None
    token_url: str | None = None
    scopes: list[str] = []


class OpenApiConfigView(BaseModel):
    shape: Literal[IntegrationShape.OPENAPI] = IntegrationShape.OPENAPI
    openapi_document: str
    base_url: str
    endpoints: list[str]
    # On import, one "METHOD /path: reason" line for each operation that was
    # dropped because no tool can call it.
    skipped: list[str] = []
    # Set on import only. spec_url is where Onyx found the spec. title is
    # the spec's ``info.title``, which names the new integration.
    spec_url: str | None = None
    # "METHOD /path" of each endpoint line, in the same order.
    operation_keys: list[str] = []
    title: str | None = None
    description: str | None = None
    detected_sign_in: DetectedSignIn | None = None


class OpenApiEndpointsRequest(BaseModel):
    """A spec to import: its text, or a URL that Onyx fetches."""

    openapi_document: str | None = None
    spec_url: str | None = None

    @model_validator(mode="after")
    def _one_source(self) -> "OpenApiEndpointsRequest":
        if (self.openapi_document is None) == (self.spec_url is None):
            raise ValueError("Send the spec text or a spec URL.")
        return self


class GraphQLConfigInput(BaseModel):
    shape: Literal[IntegrationShape.GRAPHQL] = IntegrationShape.GRAPHQL
    endpoint_url: str
    graphql_schema: str


class GraphQLIntrospectRequest(BaseModel):
    endpoint_url: str
    # The sign-in of an endpoint that refuses introspection with none: the
    # header template and the values of its placeholders.
    header_template: dict[str, str] | None = None
    fields: dict[str, str] = Field(default_factory=dict)


class IndexOnlyConfig(BaseModel):
    """An integration that only signs users in, with a manual OAuth client,
    for a personal index template (kind ``index``). It has no actions."""

    shape: Literal[IntegrationShape.INDEX_ONLY] = IntegrationShape.INDEX_ONLY
    # The source whose Onyx sign-in settings (GET
    # /admin/integrations/index-presets) fill the OAuth client fields that
    # the create leaves out. In a view: the source whose settings the
    # client uses, if any.
    source: DocumentSource | None = None


class IndexPresetView(BaseModel):
    """The OAuth settings that Onyx knows for a source's index-only
    integration, and the steps in the vendor's console."""

    source: DocumentSource
    name: str
    authorization_url: str
    token_url: str
    redirect_uri: str
    console_url: str | None
    setup_steps: list[CatalogSetupStep]


IntegrationConfigInput = Annotated[
    McpServerConfigInput | OpenApiConfigInput | GraphQLConfigInput | IndexOnlyConfig,
    Field(discriminator="shape"),
]


IntegrationConfigView = Annotated[
    McpServerConfigView | OpenApiConfigView | GraphQLConfigInput | IndexOnlyConfig,
    Field(discriminator="shape"),
]


class AdminIntegration(BaseModel):
    id: int
    kind: IntegrationKind
    shape: IntegrationShape
    name: str
    description: str | None
    auth_mode: IntegrationAuthMode
    auth_method: IntegrationAuthMethod | None
    access: IntegrationAccess
    created_by_email: str | None
    action_count: int
    # The company setting. It applies when the setup is done.
    state: IntegrationAvailability
    # What the setup needs. None when the setup is done.
    setup_reason: IntegrationStateReason | None
    message: str | None
    organization_status: IntegrationStatus | None
    can_manage: bool
    # The catalog entry whose products all servers of the integration are,
    # also when an admin added them by URL. None for another integration.
    catalog_key: str | None
    # The user can delete it: the same as `can_manage`.
    can_delete: bool


class IntegrationUserGrantView(BaseModel):
    user_id: UUID
    email: str


class IntegrationAccessScope(BaseModel):
    """What the caller may change of who gets an integration, so that a
    client does not derive it."""

    # The company setting (off, available or required).
    can_set_company_access: bool
    # None: each group and each user. Else only the settings of these groups
    # and the grants of their members.
    group_ids: list[int] | None


class IntegrationGroupSettingView(BaseModel):
    group_id: int
    group_name: str
    state: IntegrationAvailability


class IntegrationGroupSettingChange(BaseModel):
    group_id: int
    # None removes the setting; the group then gets the company setting.
    state: IntegrationAvailability | None


class IntegrationAccessGrants(BaseModel):
    """The groups to change (a group left out keeps its setting) and the
    users that an admin gives an integration to. A scoped manager changes
    only what ``IntegrationAccessScope`` allows."""

    group_settings: list[IntegrationGroupSettingChange] = Field(default_factory=list)
    # The users to give the integration to, as Available whatever the company
    # setting. Each other grant stays.
    added_user_ids: list[UUID] = Field(default_factory=list)

    @field_validator("group_settings")
    @classmethod
    def _one_change_for_each_group(
        cls, value: list[IntegrationGroupSettingChange]
    ) -> list[IntegrationGroupSettingChange]:
        group_ids = [change.group_id for change in value]
        if len(group_ids) != len(set(group_ids)):
            raise ValueError("Each group can appear only one time.")
        return value


class IntegrationAvailabilityUpdate(IntegrationAccessGrants):
    """Who gets an integration, in one write: the company setting
    (``state``), the group settings, and the user grants to add and to
    remove."""

    # None keeps the company setting.
    state: IntegrationAvailability | None = None
    removed_user_ids: list[UUID] = []

    @model_validator(mode="after")
    def _a_user_is_added_or_removed(self) -> "IntegrationAvailabilityUpdate":
        if set(self.added_user_ids) & set(self.removed_user_ids):
            raise ValueError("A user can be added or removed, not both.")
        return self


class AdminIntegrationDetail(AdminIntegration):
    config: IntegrationConfigView
    credential_fields: list[CredentialField]
    header_template: dict[str, str] | None
    users_can_save_always_allow: bool
    oauth_client: OAuthClientView | None
    group_settings: list[IntegrationGroupSettingView]
    # The users that an admin gave the integration to, as Available.
    user_grants: list[IntegrationUserGrantView]
    access_scope: IntegrationAccessScope
    extra_server_urls: list[str]


class CatalogEntryProduct(BaseModel):
    key: str
    name: str
    url: str
    default_on: bool
    # False: the default client of this deployment (Onyx's own, on cloud)
    # cannot serve the product (reason needs_own_client). The
    # organization's own client can.
    allowed: bool
    reason: IntegrationStateReason | None = None


class CatalogIntegrationView(BaseModel):
    """One entry of the Onyx integration catalog, for the setup page. An
    entry is a suggestion: an organization can set it up many times."""

    key: str
    name: str
    description: str
    category: str
    # The admin creates an OAuth client in the vendor's console and enters
    # its ID and secret (``oauth_client`` with provider_mode "discovery").
    # Otherwise the sign-in registers a client by itself.
    needs_oauth_client: bool
    # Onyx's own client can sign in, so the admin can leave the client out.
    onyx_client_available: bool
    # The caller can set up the entry for the organization or as their own.
    can_set_up: bool
    # The caller can set up the entry as their own, through POST /integrations.
    can_set_up_personally: bool
    # The redirect URI to register with the vendor's OAuth client.
    redirect_uri: str
    console_url: str | None
    setup_steps: list[CatalogSetupStep]
    apis_to_enable: list[str]
    enable_command: str | None
    products: list[CatalogEntryProduct]


class IntegrationCreate(IntegrationAccessGrants):
    """A new integration, with the group settings and the user grants that it
    starts with. A personal integration takes none."""

    # The company setting; available when left out. A scoped manager adds an
    # integration that is off, given to the manager.
    state: IntegrationAvailability | None = None
    name: str
    description: str | None = None
    auth_mode: IntegrationAuthMode
    auth_method: IntegrationAuthMethod | None = None
    credential_fields: list[CredentialField] | None = None
    header_template: HeaderTemplate | None = None
    oauth_client: OAuthClientInput | None = None
    config: IntegrationConfigInput
    # The shared credential, saved with the integration in one request.
    organization_fields: dict[str, str] | None = None
    # The creator's own credential, saved as the creator's connection in the
    # same request, so a personal integration needs no second Connect.
    user_fields: dict[str, str] | None = None


class IntegrationUpdate(BaseModel):
    """Each field that is not sent stays as it is."""

    name: str | None = None
    description: str | None = None
    auth_mode: IntegrationAuthMode | None = None
    auth_method: IntegrationAuthMethod | None = None
    credential_fields: list[CredentialField] | None = None
    header_template: HeaderTemplate | None = None
    users_can_save_always_allow: bool | None = None
    oauth_client: OAuthClientInput | None = None
    config: IntegrationConfigInput | None = None
    # The shared credential, checked and saved with the sign-in change in one
    # request, so a refused key leaves the sign-in as it was.
    organization_fields: dict[str, str] | None = None


class ConnectionTestResult(BaseModel):
    # Onyx made no call when the caller has no sign-in or no safe action.
    outcome: Literal["passed", "failed", "not_connected", "no_safe_call"]
    status_code: int | None = None
    # The start of the answer, or the reason, when the test did not pass.
    detail: str | None = None
    action_count: int = 0


class IntegrationActionsResponse(BaseModel):
    # The admin default row ("Default for new actions"); null = each action
    # uses its own default.
    default_policy: EffectivePolicy | None
    actions: list[IntegrationActionView]


class IntegrationActionsUpdate(BaseModel):
    default_policy: SavedPolicy | None = None
    # By action id.
    actions: dict[int, SavedPolicy | None] = {}


# A linked server URL is a plain URL; this caps what one row stores.
MAX_SERVER_URL_LENGTH = 2048


class ServerUrlRequest(BaseModel):
    url: str = Field(max_length=MAX_SERVER_URL_LENGTH)


class ConnectionFieldsRequest(BaseModel):
    fields: dict[str, str]


class ActionGrantsResponse(BaseModel):
    users_can_save_always_allow: bool
    actions: list[MemberAction]


class ActionGrantsUpdate(BaseModel):
    # By action id.
    actions: dict[int, SavedPolicy | None]


class AgentIntegrationOption(BaseModel):
    id: int
    name: str
    description: str | None
    kind: IntegrationKind
    shape: IntegrationShape
    # False: the agent cannot set Allow over an Ask of the admin.
    users_can_save_always_allow: bool
    actions: list[IntegrationActionView]


class IntegrationEnableRequest(BaseModel):
    enabled: bool


class IntegrationOAuthStartRequest(BaseModel):
    organization: bool = False
    return_path: SafeOAuthReturnPath | None = None


class IntegrationOAuthStartResponse(BaseModel):
    authorization_url: str


class IntegrationOAuthCallbackRequest(BaseModel):
    """The query parameters of the authorization response, as received."""

    state: str
    code: str | None = None
    # RFC 9207 issuer identification, also sent with error responses.
    iss: str | None = None
    error: str | None = None
    error_description: str | None = None
