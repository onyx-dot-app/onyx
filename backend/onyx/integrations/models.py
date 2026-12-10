from datetime import datetime
from enum import Enum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, InstanceOf, field_validator

from onyx.db.enums import (
    ExternalAppType,
    IntegrationActionPolicyValue,
    IntegrationActionSource,
    IntegrationAuthMethod,
    MCPTransport,
)
from onyx.external_apps.providers.base import ExternalAppProvider
from onyx.skills.models import PluginNeed
from onyx.tools.argument_overrides import check_override_template

# The action key prefix of built-in Onyx actions, such as `onyx:artifacts.delete`.
BUILTIN_ACTION_PREFIX = "onyx:"
SCHEDULED_TASK_CREATE_ACTION = f"{BUILTIN_ACTION_PREFIX}scheduled_tasks.create"
SCHEDULED_TASK_RESUME_ACTION = f"{BUILTIN_ACTION_PREFIX}scheduled_tasks.resume"
ALWAYS_ASK_BUILTIN_ACTIONS = frozenset(
    {SCHEDULED_TASK_CREATE_ACTION, SCHEDULED_TASK_RESUME_ACTION}
)


class IntegrationActionSpec(BaseModel):
    """One action as its kind finds it. The action sync writes it to
    ``integration_action``, keyed by ``key``."""

    model_config = ConfigDict(frozen=True)

    key: str
    source: IntegrationActionSource
    display_name: str
    description: str | None
    read_only: bool | None
    default_policy: IntegrationActionPolicyValue
    input_schema: dict[str, Any] | None = None
    output_schema: dict[str, Any] | None = None
    http_method: str | None = None
    path_template: str | None = None
    # The server of an MCP tool.
    mcp_server_id: int | None = None

    @field_validator("key")
    @classmethod
    def key_is_not_builtin(cls, key: str) -> str:
        # A deleted integration's approval rows keep their action key, so an
        # integration key with the built-in prefix could match built-in grants.
        if key.startswith(BUILTIN_ACTION_PREFIX):
            raise ValueError(
                f"The action name {key!r} starts with {BUILTIN_ACTION_PREFIX!r}, "
                "which is reserved for Onyx's built-in actions. Rename it."
            )
        return key


class MatchedIntegrationAction(BaseModel):
    """One action that a proxied request calls, with the default policy of the
    action. The caller applies the stored policies."""

    model_config = ConfigDict(frozen=True)

    integration_id: int
    action_key: str
    display_name: str
    description: str
    default_policy: IntegrationActionPolicyValue


class RequestMatch(BaseModel):
    """What a kind finds in a proxied request for its integration. An empty
    ``actions`` is an MCP protocol request that calls no action."""

    model_config = ConfigDict(frozen=True)

    actions: list[MatchedIntegrationAction]
    path_prefix_length: int = 0


# Joins the product and the tool name in the action key of a catalog
# product, such as ``gmail__search_threads``. Every LLM provider allows it in
# a tool name, so a chat tool name needs no hash, and no product key holds it.
MCP_PRODUCT_SEPARATOR = "__"


class McpEndpoint(BaseModel):
    """One ``mcp_server`` row of an MCP integration. All servers of an
    integration share its sign-in."""

    model_config = ConfigDict(frozen=True)

    mcp_server_id: int
    url: str
    transport: MCPTransport | None
    sends_chat_file_ids: bool = False
    enabled: bool = True
    # The catalog product of the server, which starts the action keys of its
    # tools. None for a server that an admin added by URL: an action key is
    # then the tool name.
    product: str | None = None
    # The catalog's name of the product, which the user's form cards show.
    product_name: str | None = None
    # The catalog product asks the user to confirm actions with its own forms.
    confirms_actions: bool = False

    def action_key(self, tool_name: str) -> str:
        if self.product is None:
            return tool_name
        return f"{self.product}{MCP_PRODUCT_SEPARATOR}{tool_name}"


class McpServerConfig(BaseModel):
    """The settings of an MCP integration: its ``mcp_server`` rows, oldest
    first, whether on or off."""

    model_config = ConfigDict(frozen=True)

    endpoints: tuple[McpEndpoint, ...]

    @property
    def enabled_endpoints(self) -> tuple[McpEndpoint, ...]:
        return tuple(endpoint for endpoint in self.endpoints if endpoint.enabled)

    @property
    def sign_in_endpoint(self) -> McpEndpoint | None:
        """The server whose metadata a sign-in discovers OAuth from: the
        oldest server that is on, else the oldest server."""
        return next(iter(self.enabled_endpoints), next(iter(self.endpoints), None))

    def route(
        self, action_key: str, mcp_server_id: int | None
    ) -> tuple[McpEndpoint, str] | None:
        """The server of an action and the tool name to call there. None when
        the server is off or gone."""
        for endpoint in self.enabled_endpoints:
            if endpoint.mcp_server_id != mcp_server_id:
                continue
            prefix = endpoint.action_key("")
            if not action_key.startswith(prefix):
                return None
            return endpoint, action_key[len(prefix) :]
        return None


class McpServerActions(BaseModel):
    """The tools of the MCP servers of an integration that answered, as
    actions, their instructions, and the servers that did not answer."""

    actions: list[IntegrationActionSpec]
    instructions: str | None
    # How long the tool listing stays fresh, from the public `ttlMs` hint.
    refresh_ttl_seconds: int | None = None
    failed_server_ids: list[int] = []


class ApiShape(str, Enum):
    # A REST app: the operations of its OpenAPI spec give the actions.
    OPENAPI = "openapi"
    GRAPHQL = "graphql"
    PRESET = "preset"
    URL_PATTERN = "custom"

    @classmethod
    def of_external_app(cls, app_type: ExternalAppType) -> "ApiShape":
        return cls.URL_PATTERN if app_type == ExternalAppType.CUSTOM else cls.PRESET

    @property
    def has_chat_tools(self) -> bool:
        """A URL-pattern app has no chat tools: the sandbox VM reaches it
        only with proxied requests."""
        return self is not ApiShape.URL_PATTERN


class ApiConfig(BaseModel):
    """The settings of an ``api`` integration, from its ``api_app`` row or its
    ``external_app`` row."""

    model_config = ConfigDict(frozen=True)

    shape: ApiShape
    base_url: str | None = None
    openapi_spec: dict[str, Any] | None = None
    graphql_schema: str | None = None
    app_type: ExternalAppType | None = None
    url_regexes: tuple[str, ...] = ()


IntegrationConfig = McpServerConfig | ApiConfig


class Preset(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    app_type: ExternalAppType
    name: str
    provider: InstanceOf[ExternalAppProvider]


class LinkValue(str, Enum):
    """The setting of one action on an agent or a task link."""

    INHERIT = "inherit"
    ALLOW = "allow"
    AUTO = "auto"
    ASK = "ask"
    BLOCKED = "blocked"


class EffectivePolicy(str, Enum):
    """What happens when a run calls an action. The values go from the
    least strict to the most strict."""

    ALLOW = "allow"
    # The Auto Approve Model decides each call: a safe call runs, and each
    # other call asks.
    AUTO = "auto"
    ASK = "ask"
    BLOCKED = "blocked"

    def stricter(self, other: "EffectivePolicy") -> "EffectivePolicy":
        order = list(EffectivePolicy)
        return self if order.index(self) >= order.index(other) else other

    @property
    def needs_approval(self) -> bool:
        """The call can wait for a person: Ask, or Auto when the model does
        not find the call safe."""
        return self in (EffectivePolicy.AUTO, EffectivePolicy.ASK)


class ApprovalMode(str, Enum):
    """Who can answer an Ask in a run."""

    INTERACTIVE = "interactive"
    # A Slack or Discord bot run: no person can answer, so Ask is Blocked.
    # Auto runs a call that the model finds safe and refuses each other call.
    NO_APPROVER = "no_approver"
    RUN_WITHOUT_ASKING = "run_without_asking"


class ActionSettings(BaseModel):
    """The ``action_settings`` of a ``persona__integration`` or
    ``scheduled_task__integration`` row. ``{}`` inherits each action."""

    model_config = ConfigDict(frozen=True)

    default: LinkValue = LinkValue.INHERIT
    actions: dict[str, LinkValue] = {}
    # Per action key: argument name to value template
    # (onyx/tools/argument_overrides.py). The model does not see these
    # arguments.
    argument_overrides: dict[str, dict[str, str]] = {}

    @field_validator("argument_overrides")
    @classmethod
    def _check_argument_overrides(
        cls, value: dict[str, dict[str, str]]
    ) -> dict[str, dict[str, str]]:
        for arguments in value.values():
            for name, template in arguments.items():
                if not name.strip():
                    raise ValueError("An argument override needs an argument name")
                check_override_template(template)
        return {key: arguments for key, arguments in value.items() if arguments}

    def value_for(self, action_key: str) -> LinkValue:
        return self.actions.get(action_key, self.default)


class PolicyRows(BaseModel):
    """The stored policy rows of one integration, by action key. The empty
    key is the default row."""

    model_config = ConfigDict(frozen=True)

    admin: dict[str, IntegrationActionPolicyValue]
    user: dict[str, IntegrationActionPolicyValue]


class CallCredentials(BaseModel):
    """What one call of an integration action sends."""

    model_config = ConfigDict(frozen=True)

    integration_id: int
    auth_method: IntegrationAuthMethod | None
    connection_id: int | None
    # The user of that connection; None for the organization connection.
    connection_user_id: UUID | None
    headers: dict[str, str]
    # The fingerprint of the stored secret of that connection, so a late
    # rejection does not mark a key that replaced it.
    secret_fingerprint: str | None = None
    # When the bearer token of a token method expires; None when unknown.
    expires_at: datetime | None = None
    # ``sign_in_host`` of a token method, so a token resolved again after an
    # endpoint change does not go to the old endpoint.
    sign_in_host: str | None = None


class UsableIntegrationIds(BaseModel):
    """The integrations that an admin did not turn off, of one user."""

    model_config = ConfigDict(frozen=True)

    on: frozenset[int]
    accessible: frozenset[int]


class PersonaIntegrationLink(BaseModel):
    """An integration on an agent (``persona__integration``)."""

    integration_id: int
    action_settings: ActionSettings = ActionSettings()


class PersonaIntegrationSnapshot(PersonaIntegrationLink):
    integration_name: str


class IntegrationStateReason(str, Enum):
    """Why a member state, an admin state or a product is not fully usable.
    ``message`` next to it may give the service's own words."""

    # Member: not_available.
    NO_ACCESS = "no_access"
    # Member not_available, and the admin's setup_reason.
    NOT_SET_UP = "not_set_up"
    MISSING_CLIENT = "missing_client"
    MISSING_HEADER_TEMPLATE = "missing_header_template"
    ORGANIZATION_NOT_CONNECTED = "organization_not_connected"
    # Member: not_connected.
    TURNED_OFF = "turned_off"
    NEVER_CONNECTED = "never_connected"
    SIGN_IN_EXPIRED = "sign_in_expired"
    SIGN_IN_REVOKED = "sign_in_revoked"
    SIGN_IN_SETTINGS_CHANGED = "sign_in_settings_changed"
    NEEDS_MORE_ACCESS = "needs_more_access"
    # An Onyx login integration has no token that works: the user signs in to
    # Onyx with single sign-on to fix it.
    ONYX_LOGIN_UNAVAILABLE = "onyx_login_unavailable"
    # The admin's setup_reason, and a product that is not allowed: Onyx's own
    # client cannot serve the product.
    NEEDS_OWN_CLIENT = "needs_own_client"
    # A product that is on, whose tools did not load: they load after a
    # sign-in.
    TOOLS_NOT_LOADED = "tools_not_loaded"
    # A product that the catalog no longer has. The admin can turn it off.
    REMOVED_FROM_CATALOG = "removed_from_catalog"
    # A plugin need: Onyx cannot run the server (a local server, or a URL
    # that Onyx refuses).
    NOT_SUPPORTED = "not_supported"
    # A plugin need: a product that the plugin uses is off in the
    # integration.
    PRODUCT_OFF = "product_off"


class PluginNeedState(str, Enum):
    """The member state of the matching integration, or why none matches."""

    CONNECTED = "connected"
    NOT_CONNECTED = "not_connected"
    NOT_AVAILABLE = "not_available"
    NOT_ADDED = "not_added"
    NOT_SUPPORTED = "not_supported"


class PluginNeedView(PluginNeed):
    model_config = ConfigDict(frozen=True)

    state: PluginNeedState
    integration_id: int | None
    # The catalog entry that serves the need, when no integration does.
    catalog_key: str | None = None
    # Why the state is not connected; set on the views that users see.
    reason: IntegrationStateReason | None = None
    # The user can set the need up: the catalog entry, the integration or the
    # server.
    can_set_up: bool = False


class RequestedPlugin(BaseModel):
    id: UUID
    name: str


class RequestedServer(BaseModel):
    """A server that plugins need and no integration serves, or a catalog
    entry (``catalog_key``) for all the servers of the entry that they need."""

    name: str
    url: str
    transport: str | None
    catalog_key: str | None = None
    plugins: list[RequestedPlugin]


class NeedCounts(BaseModel):
    model_config = ConfigDict(frozen=True)

    available_count: int
    needed_count: int
    integration_ids: list[int] = []
