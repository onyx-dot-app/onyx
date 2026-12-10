"""Request and response shapes of the integration API."""

from enum import Enum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationKind,
    IntegrationOAuthProviderMode,
    MCPTransport,
    PluginInstallationPolicy,
)
from onyx.integrations.connection_models import IntegrationStatus
from onyx.integrations.models import EffectivePolicy
from onyx.oauth.models import SafeOAuthReturnPath
from onyx.server.features.mcp.models import HeaderTemplate


class IntegrationShape(str, Enum):
    MCP_SERVER = "mcp_server"
    OPENAPI = "openapi"
    GRAPHQL = "graphql"
    PRESET = "preset"
    CUSTOM = "custom"


class CredentialField(BaseModel):
    key: str
    label: str
    secret: bool


class MemberIntegrationState(str, Enum):
    """What one user gets from an integration. The first that applies, in
    this order."""

    # The user has no access. Only a user who manages the integration gets
    # such a row.
    NO_ACCESS = "no_access"
    TURNED_OFF = "turned_off"
    TURN_ON = "turn_on"
    # On for the user, with no working connection: the user must sign in,
    # or an admin must finish the setup (``status`` gives which).
    SIGN_IN = "sign_in"
    ON = "on"


class IntegrationAccess(BaseModel):
    """The access facts of one integration for the user who reads it."""

    state: MemberIntegrationState
    installation_policy: PluginInstallationPolicy
    user_choice: bool | None
    # The choice under the install setting. A Required integration is on,
    # and a Default one is on until the user turns it off.
    user_enabled: bool
    owner_email: str | None
    is_owner: bool
    can_manage: bool
    # The company setting is above Not available, so each user has access.
    shared_with_everyone: bool


class IntegrationActionView(BaseModel):
    key: str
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


class MemberAction(IntegrationActionView):
    # The user's own setting; None follows the admin.
    user_policy: EffectivePolicy | None


class ChatActionPolicyView(BaseModel):
    """One action of an integration in one chat."""

    key: str
    display_name: str
    description: str | None
    # The policy of the action with no pick for this chat.
    policy: EffectivePolicy
    # The user's pick for this chat; None follows `policy`.
    chat_policy: EffectivePolicy | None
    # The policy that applies in this chat: the pick, limited as any pick is.
    effective_policy: EffectivePolicy
    # The values that the user can pick for this chat.
    choices: list[EffectivePolicy]
    # "Approve for this chat" runs the action with no question; a pick of Ask
    # or Auto does not end that grant.
    approved_for_chat: bool = False


class ChatIntegrationActionPolicies(BaseModel):
    integration_id: int
    name: str
    actions: list[ChatActionPolicyView]


class ChatActionPoliciesResponse(BaseModel):
    integrations: list[ChatIntegrationActionPolicies]


class MemberIntegration(BaseModel):
    id: int
    kind: IntegrationKind
    shape: IntegrationShape
    name: str
    description: str | None
    preset_id: str | None
    auth_mode: IntegrationAuthMode
    auth_method: IntegrationAuthMethod | None
    credential_fields: list[CredentialField]
    status: IntegrationStatus
    access: IntegrationAccess
    users_can_save_always_allow: bool
    credential_values: dict[str, str]
    external_app_id: int | None
    service_urls: list[str]
    mcp_server_id: int | None
    server_url: str | None
    # For matching plugin servers on the server only; members never see it.
    extra_server_urls: list[str] = Field(default=[], exclude=True)


class MemberIntegrationDetail(MemberIntegration):
    actions: list[MemberAction]


class OAuthClientInput(BaseModel):
    provider_mode: IntegrationOAuthProviderMode
    authorization_url: str | None = None
    token_url: str | None = None
    scopes: list[str] | None = None
    additional_params: dict[str, str] | None = None
    pkce: bool | None = None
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
    client_id: str | None
    has_client_secret: bool


class McpServerConfigInput(BaseModel):
    shape: Literal[IntegrationShape.MCP_SERVER] = IntegrationShape.MCP_SERVER
    server_url: str
    transport: MCPTransport = MCPTransport.STREAMABLE_HTTP
    # Send the chat session ID and the chat's file IDs in the MCP _meta of
    # each tool call. None keeps the stored value (off for a new server).
    sends_chat_file_ids: bool | None = None


class OpenApiConfigInput(BaseModel):
    """A full OpenAPI document, or a base URL and endpoint lines
    (``METHOD /path?query1&query2 Name``). With both, the lines edit the
    given document; with lines only, they edit the stored document, or a new
    one on a create."""

    shape: Literal[IntegrationShape.OPENAPI] = IntegrationShape.OPENAPI
    openapi_document: str | None = None
    base_url: str | None = None
    endpoints: list[str] | None = None

    @model_validator(mode="after")
    def _document_or_lines(self) -> "OpenApiConfigInput":
        if self.endpoints is None:
            if self.openapi_document is None:
                raise ValueError("Send an OpenAPI document or endpoint lines.")
        elif not (self.base_url or "").strip():
            raise ValueError("Send a base URL with the endpoint lines.")
        return self


class OpenApiConfigView(BaseModel):
    shape: Literal[IntegrationShape.OPENAPI] = IntegrationShape.OPENAPI
    openapi_document: str
    base_url: str
    endpoints: list[str]
    # On import, one "METHOD /path: reason" line for each operation that was
    # dropped because no tool can call it.
    skipped: list[str] = []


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


class PresetConfigInput(BaseModel):
    shape: Literal[IntegrationShape.PRESET] = IntegrationShape.PRESET
    preset_id: str
    organization_credentials: dict[str, str] | None = None


class CustomConfigView(BaseModel):
    shape: Literal[IntegrationShape.CUSTOM] = IntegrationShape.CUSTOM
    upstream_url_patterns: list[str]


IntegrationConfigInput = Annotated[
    McpServerConfigInput | OpenApiConfigInput | GraphQLConfigInput | PresetConfigInput,
    Field(discriminator="shape"),
]


class PresetConfigView(BaseModel):
    shape: Literal[IntegrationShape.PRESET] = IntegrationShape.PRESET
    preset_id: str


IntegrationConfigView = Annotated[
    McpServerConfigInput
    | OpenApiConfigView
    | GraphQLConfigInput
    | PresetConfigView
    | CustomConfigView,
    Field(discriminator="shape"),
]


class AdminIntegration(BaseModel):
    id: int
    kind: IntegrationKind
    shape: IntegrationShape
    name: str
    description: str | None
    preset_id: str | None
    enabled: bool
    auth_mode: IntegrationAuthMode
    auth_method: IntegrationAuthMethod | None
    installation_policy: PluginInstallationPolicy
    access: IntegrationAccess
    created_by_email: str | None
    action_count: int
    needs_setup: bool
    setup_reason: str | None
    organization_status: IntegrationStatus | None
    can_manage: bool
    # False when the user cannot manage it, or when Onyx provides the app.
    can_delete: bool


class IntegrationGroupShare(BaseModel):
    group_id: int
    group_name: str


class IntegrationGroupSettingView(BaseModel):
    group_id: int
    group_name: str
    installation_policy: PluginInstallationPolicy


class IntegrationGroupSettingChange(BaseModel):
    group_id: int
    # None removes the setting; the group then gets the company setting.
    installation_policy: PluginInstallationPolicy | None


class IntegrationGroupSettingsUpdate(BaseModel):
    """The groups to change. A group left out keeps its setting."""

    group_settings: list[IntegrationGroupSettingChange]

    @field_validator("group_settings")
    @classmethod
    def _one_change_for_each_group(
        cls, value: list[IntegrationGroupSettingChange]
    ) -> list[IntegrationGroupSettingChange]:
        group_ids = [change.group_id for change in value]
        if len(group_ids) != len(set(group_ids)):
            raise ValueError("Each group can appear only one time.")
        return value


class AdminIntegrationDetail(AdminIntegration):
    config: IntegrationConfigView
    credential_fields: list[CredentialField]
    header_template: dict[str, str] | None
    users_can_save_always_allow: bool
    oauth_client: OAuthClientView | None
    group_settings: list[IntegrationGroupSettingView]
    # The groups with a share. A shared group cannot be Not available.
    group_shares: list[IntegrationGroupShare]
    extra_server_urls: list[str]


class PresetView(BaseModel):
    id: str
    name: str
    auth_methods: list[IntegrationAuthMethod | None]
    required_org_credential_fields: list[CredentialField]
    setup_steps: list[str]
    # The vendor page where the admin creates the OAuth app.
    setup_url: str | None
    # The redirect URI to register with the service. None without OAuth.
    callback_url: str | None
    scopes: list[str]


class IntegrationCreate(BaseModel):
    for_organization: bool = False
    installation_policy: PluginInstallationPolicy | None = None
    name: str
    description: str | None = None
    auth_mode: IntegrationAuthMode
    auth_method: IntegrationAuthMethod | None = None
    credential_fields: list[CredentialField] | None = None
    header_template: HeaderTemplate | None = None
    oauth_client: OAuthClientInput | None = None
    config: IntegrationConfigInput


class IntegrationUpdate(BaseModel):
    """Each field that is not sent stays as it is."""

    name: str | None = None
    description: str | None = None
    enabled: bool | None = None
    auth_mode: IntegrationAuthMode | None = None
    auth_method: IntegrationAuthMethod | None = None
    credential_fields: list[CredentialField] | None = None
    header_template: HeaderTemplate | None = None
    users_can_save_always_allow: bool | None = None
    oauth_client: OAuthClientInput | None = None
    config: IntegrationConfigInput | None = None


class IntegrationActionsResponse(BaseModel):
    # The admin default row ("Default for new actions"); null = each action
    # uses its own default.
    default_policy: EffectivePolicy | None
    actions: list[IntegrationActionView]


class IntegrationActionsUpdate(BaseModel):
    default_policy: EffectivePolicy | None = None
    actions: dict[str, EffectivePolicy | None] = {}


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
    actions: dict[str, EffectivePolicy | None]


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


class IntegrationInstallationPolicy(BaseModel):
    installation_policy: PluginInstallationPolicy


class IntegrationSharesUpdate(BaseModel):
    """The new set of shares. A share that is not in the lists is removed.
    A share gives use of the integration only."""

    user_ids: list[UUID]
    group_ids: list[int]


class IntegrationUserShare(BaseModel):
    user_id: UUID
    email: str


class IntegrationSharesView(BaseModel):
    integration_id: int
    user_shares: list[IntegrationUserShare]
    group_shares: list[IntegrationGroupShare]


class IntegrationOAuthStartRequest(BaseModel):
    organization: bool = False
    return_path: SafeOAuthReturnPath | None = None


class IntegrationOAuthStartResponse(BaseModel):
    authorization_url: str


class IntegrationOAuthCallbackRequest(BaseModel):
    code: str
    state: str
