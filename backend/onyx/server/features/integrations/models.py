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
    # An admin turned the integration off for each user.
    TURNED_OFF = "turned_off"
    # The user has access and the integration is off for the user.
    TURN_ON = "turn_on"
    # On for the user, with no working connection: the user must sign in,
    # or an admin must finish the setup (``status`` gives which).
    SIGN_IN = "sign_in"
    ON = "on"


class IntegrationAccess(BaseModel):
    """The access facts of one integration for the user who reads it."""

    state: MemberIntegrationState
    # The install setting for the user, with the group settings and the
    # owner and share floor. The company setting when the user has no access.
    installation_policy: PluginInstallationPolicy
    # The saved on/off choice of the user. None: the user made no choice.
    user_choice: bool | None
    # The choice under the install setting. A Required integration is on,
    # and a Default one is on until the user turns it off.
    user_enabled: bool
    owner_email: str | None
    is_owner: bool
    # The user can change the integration, its shares and its actions.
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


class MemberAction(IntegrationActionView):
    # The user's own setting; None follows the admin.
    user_policy: EffectivePolicy | None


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


class OpenApiConfigInput(BaseModel):
    """A full OpenAPI document, or a base URL and endpoint lines
    (``METHOD /path?query1&query2 Name``). With both, the lines edit the
    given document; with lines only, they edit the stored document, or a new
    one on a create."""

    shape: Literal[IntegrationShape.OPENAPI] = IntegrationShape.OPENAPI
    # JSON or YAML text.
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
    # One line per operation, read from the document.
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
    # The schema as SDL.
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
    # The company install setting.
    installation_policy: PluginInstallationPolicy
    # What the user who reads the row gets from the integration.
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
    # Plugin MCP server URLs linked to this integration.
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
    # The scopes the sign-in asks for.
    scopes: list[str]


class IntegrationCreate(BaseModel):
    for_organization: bool = False
    # None means Available.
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
    # The company install setting.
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


class MCPResourceView(BaseModel):
    uri: str
    name: str
    title: str | None
    description: str | None
    mime_type: str | None
    size: int | None


class MCPTemplateVariableView(BaseModel):
    name: str
    # A query variable ({?page}) can be left out; a path variable cannot.
    required: bool


class MCPResourceTemplateView(BaseModel):
    uri_template: str
    name: str
    title: str | None
    description: str | None
    mime_type: str | None
    # The template's variables, in order: what the user fills in.
    variables: list[MCPTemplateVariableView]


class MCPPromptArgumentView(BaseModel):
    name: str
    title: str | None
    description: str | None
    required: bool


class MCPPromptView(BaseModel):
    name: str
    title: str | None
    description: str | None
    arguments: list[MCPPromptArgumentView]


class MCPContextView(BaseModel):
    """What the user can add to a chat from one MCP server."""

    integration_id: int
    integration_name: str
    resources: list[MCPResourceView]
    resource_templates: list[MCPResourceTemplateView]
    prompts: list[MCPPromptView]
    # Whether the server suggests argument values.
    completions: bool
    # The protocol version that the session agreed on.
    protocol_version: str | None


class MCPContextRequest(BaseModel):
    # The agent of the chat: the user reaches the server only when a chat of
    # this agent can use the integration.
    persona_id: int


class MCPResourceReadRequest(MCPContextRequest):
    """A resource by its URI, or a template and the values of its variables."""

    uri: str | None = Field(default=None, max_length=8192)
    uri_template: str | None = Field(default=None, max_length=8192)
    arguments: dict[str, str] = {}

    @model_validator(mode="after")
    def _one_target(self) -> "MCPResourceReadRequest":
        if (self.uri is None) == (self.uri_template is None):
            raise ValueError("Give either uri or uri_template.")
        return self


class MCPResourceContentView(BaseModel):
    """One part of a resource: ``text``, or ``blob`` as base64."""

    uri: str
    mime_type: str | None
    # The name the chat gives the attached file, with an extension for its
    # type.
    file_name: str
    text: str | None = None
    blob: str | None = None


class MCPResourceReadView(BaseModel):
    integration_id: int
    integration_name: str
    # The URI that was read, after template expansion.
    uri: str
    contents: list[MCPResourceContentView]


class MCPPromptRequest(MCPContextRequest):
    name: str
    arguments: dict[str, str] = {}


class MCPPromptMessageView(BaseModel):
    """One content block of a prompt message. ``text`` is message text.
    ``file`` is context to attach: ``text`` or base64 ``data``. A
    ``resource_link`` names a resource to read by its ``uri``."""

    role: Literal["user", "assistant"]
    type: Literal["text", "file", "resource_link"]
    text: str | None = None
    data: str | None = None
    uri: str | None = None
    name: str | None = None
    mime_type: str | None = None
    # For a ``file``: the name of the attached file.
    file_name: str | None = None


class MCPPromptResultView(BaseModel):
    integration_id: int
    integration_name: str
    description: str | None
    messages: list[MCPPromptMessageView]


class MCPCompletionRequest(MCPContextRequest):
    """The argument of a prompt (``prompt_name``) or of a resource template
    (``uri_template``) that the user is typing."""

    prompt_name: str | None = None
    uri_template: str | None = None
    argument_name: str
    value: str = Field(default="", max_length=2048)
    # The values of the other arguments, which can narrow the suggestions.
    context_arguments: dict[str, str] = {}

    @model_validator(mode="after")
    def _one_ref(self) -> "MCPCompletionRequest":
        if (self.prompt_name is None) == (self.uri_template is None):
            raise ValueError("Give either prompt_name or uri_template.")
        return self


class MCPCompletionView(BaseModel):
    values: list[str]
    has_more: bool
