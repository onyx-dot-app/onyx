from datetime import datetime
from enum import Enum
from typing import Annotated, Any, Literal, NamedTuple
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    WithJsonSchema,
    field_validator,
    model_validator,
)

from onyx.db.enums import (
    IntegrationActionPolicyValue,
    IntegrationActionSource,
    IntegrationAuthMethod,
    LinkValue,
    MCPTransport,
)
from onyx.skills.models import PluginNeed
from onyx.tools.argument_overrides import check_override_template
from onyx.utils.url import mcp_server_match_key

# The action of a request to a REST or GraphQL app that no operation covers.
# It asks each time (``integrations/policy.py:always_asks``).
OTHER_REQUEST_ACTION_KEY = "unspecified"

# The action key prefix of built-in Onyx actions, such as `onyx:artifacts.delete`.
BUILTIN_ACTION_PREFIX = "onyx:"
SCHEDULED_TASK_CREATE_ACTION = f"{BUILTIN_ACTION_PREFIX}scheduled_tasks.create"
SCHEDULED_TASK_RESUME_ACTION = f"{BUILTIN_ACTION_PREFIX}scheduled_tasks.resume"
PAGE_HOST_ACTION = f"{BUILTIN_ACTION_PREFIX}pages.host"
PAGE_PUBLISH_VERSION_ACTION = f"{BUILTIN_ACTION_PREFIX}pages.publish_version"
# Only the card that Onyx makes for a publish of a hosted page's data
# requests has this action. A card that a hook opens on the same tool has
# the tool's own action, so its approval never publishes a list.
PAGE_REQUESTS_ACTION = f"{BUILTIN_ACTION_PREFIX}pages.data_requests"
ALWAYS_ASK_BUILTIN_ACTIONS = frozenset(
    {SCHEDULED_TASK_CREATE_ACTION, SCHEDULED_TASK_RESUME_ACTION, PAGE_REQUESTS_ACTION}
)


def default_action_policy(
    read_only: bool | None,
    stored: IntegrationActionPolicyValue | None = None,
) -> IntegrationActionPolicyValue:
    """The default policy of an action: its ``stored`` one, else a tool that
    its server marks read-only runs; each other action asks."""
    if stored is not None:
        return stored
    return (
        IntegrationActionPolicyValue.ALLOW
        if read_only
        else IntegrationActionPolicyValue.ASK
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


class MatchedIntegrationAction(BaseModel):
    """One action that a proxied request calls, with the default policy of the
    action. The caller applies the stored policies."""

    model_config = ConfigDict(frozen=True)

    integration_id: int
    action_key: str
    display_name: str
    description: str
    default_policy: IntegrationActionPolicyValue
    # The stored action; None for a request that names no stored action,
    # such as an MCP tool that no listing has returned yet.
    action_id: int | None = None


class RequestMatch(BaseModel):
    """What a kind finds in a proxied request for its integration. An empty
    ``actions`` is an MCP protocol request that calls no action."""

    model_config = ConfigDict(frozen=True)

    actions: list[MatchedIntegrationAction]
    path_prefix_length: int = 0
    # The MCP server that the request goes to; None for another kind.
    mcp_server_id: int | None = None


class McpEndpoint(BaseModel):
    """One ``mcp_server`` row of an MCP integration. All servers of an
    integration share its sign-in."""

    model_config = ConfigDict(frozen=True)

    mcp_server_id: int
    # The catalog product name, or the name that the admin gave the server.
    name: str
    url: str
    transport: MCPTransport | None
    sends_chat_file_ids: bool = False
    enabled: bool = True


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

    def route(self, mcp_server_id: int | None) -> McpEndpoint | None:
        """The server of an action. None when the server is off or gone."""
        return next(
            (
                endpoint
                for endpoint in self.enabled_endpoints
                if endpoint.mcp_server_id == mcp_server_id
            ),
            None,
        )


class McpServerActions(BaseModel):
    """The tools of the MCP servers of an integration that answered, as
    actions, their instructions, and the servers that answered."""

    actions: list[IntegrationActionSpec]
    instructions: str | None
    # How long the tool listing stays fresh, from the public `ttlMs` hint.
    refresh_ttl_seconds: int | None = None
    listed_server_ids: list[int]


class ApiShape(str, Enum):
    # A REST app: the operations of its OpenAPI spec give the actions.
    OPENAPI = "openapi"
    GRAPHQL = "graphql"


class ApiConfig(BaseModel):
    """The settings of an ``api`` integration, from its ``api_app`` row."""

    model_config = ConfigDict(frozen=True)

    shape: ApiShape
    base_url: str | None = None
    openapi_spec: dict[str, Any] | None = None
    graphql_schema: str | None = None


IntegrationConfig = McpServerConfig | ApiConfig


class EffectivePolicy(str, Enum):
    """What happens when a run calls an action. The values go from the
    least strict to the most strict."""

    ALLOW = "allow"
    # Only a run's value, never a saved one: Ask in a chat in the Auto
    # approval mode. The Auto Approve Model decides each call: a safe call
    # runs, and each other call asks.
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


def _saved_policy(policy: EffectivePolicy) -> EffectivePolicy:
    if policy is EffectivePolicy.AUTO:
        raise ValueError("Auto is an approval mode of a chat, not a policy")
    return policy


# A policy that an admin or a user saves: Allow, Ask or Blocked. Its schema
# lists only those, so the API's clients never offer Auto.
SavedPolicy = Annotated[
    EffectivePolicy,
    AfterValidator(_saved_policy),
    WithJsonSchema(
        {
            "type": "string",
            "enum": [
                EffectivePolicy.ALLOW.value,
                EffectivePolicy.ASK.value,
                EffectivePolicy.BLOCKED.value,
            ],
        }
    ),
]


class ApprovalMode(str, Enum):
    """Who can answer an Ask in a run."""

    INTERACTIVE = "interactive"
    # A Slack or Discord bot run: no person can answer, so Ask is Blocked.
    NO_APPROVER = "no_approver"
    RUN_WITHOUT_ASKING = "run_without_asking"


class ActionSettings(BaseModel):
    """The settings of an agent or task link: the link's ``default_policy``
    and its rows in ``persona__integration_action`` or
    ``scheduled_task__integration_action``, by action id. The empty
    settings inherit each action."""

    model_config = ConfigDict(frozen=True)

    default: LinkValue = LinkValue.INHERIT
    actions: dict[int, LinkValue] = {}
    # Per action id: argument name to value template
    # (onyx/tools/argument_overrides.py). The model does not see these
    # arguments.
    argument_overrides: dict[int, dict[str, str]] = {}

    @field_validator("argument_overrides")
    @classmethod
    def _check_argument_overrides(
        cls, value: dict[int, dict[str, str]]
    ) -> dict[int, dict[str, str]]:
        for arguments in value.values():
            for name, template in arguments.items():
                if not name.strip():
                    raise ValueError("An argument override needs an argument name")
                check_override_template(template)
        return {key: arguments for key, arguments in value.items() if arguments}

    def value_for(self, action_id: int | None) -> LinkValue:
        """The setting of the action; None, an action with no stored row,
        takes the default."""
        if action_id is None:
            return self.default
        return self.actions.get(action_id, self.default)


class PolicyRows(BaseModel):
    """The stored policy rows of one integration, by action id. The None key
    is the default row."""

    model_config = ConfigDict(frozen=True)

    admin: dict[int | None, IntegrationActionPolicyValue]
    user: dict[int | None, IntegrationActionPolicyValue]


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
    # The user can set the catalog entry up as their own private integration.
    can_set_up_personally: bool = False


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


class IntegrationUserGrant(BaseModel):
    model_config = ConfigDict(frozen=True)

    user_id: UUID
    email: str


class CatalogSetupStep(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str
    url: str | None = None
    # The value that the setup page shows in this step, with a copy button:
    # the redirect URI of this deployment, the scopes that the sign-in asks
    # for, or the entry's enable command. A value shows only in a step that
    # names it.
    shows: Literal["redirect_uri", "scopes", "enable_command"] | None = None


class CatalogSetup(BaseModel):
    """What an admin does in the vendor's console before the first sign-in."""

    model_config = ConfigDict(frozen=True)

    console_url: str | None = None
    steps: tuple[CatalogSetupStep, ...] = ()
    apis_to_enable: tuple[str, ...] = ()
    enable_command: str | None = None

    @model_validator(mode="after")
    def _enable_command_shown_only_when_set(self) -> "CatalogSetup":
        if self.enable_command is None and any(
            step.shows == "enable_command" for step in self.steps
        ):
            raise ValueError("A step shows the enable command, but none is set.")
        return self


class McpToolFileFields(BaseModel):
    """The fields of one tool that carry file content as base64 when the
    tool's schema does not mark them (`format: byte` or `contentEncoding:
    base64`). A field is a path of property names joined by `.`, with `[]`
    after an array: `attachments[].content`."""

    model_config = ConfigDict(frozen=True)

    arguments: tuple[str, ...] = ()
    result: tuple[str, ...] = ()


class CatalogProduct(BaseModel):
    """One MCP server of a catalog entry."""

    model_config = ConfigDict(frozen=True)

    key: str
    name: str
    url: str
    # URLs that the product had before: a server stored at one is still this
    # product. Setup and new servers use ``url``; a stored URL is never
    # changed.
    former_urls: tuple[str, ...] = ()
    default_on: bool = True
    # Onyx's own client serves the product. A curated choice: a product off
    # this list needs the organization's own client.
    onyx_client: bool = False
    # The scopes that the product's tools need. A server publishes each scope
    # that it accepts, often far more than its tools need, so a sign-in asks
    # for these instead. None: the scopes that the server asks for.
    scopes: tuple[str, ...] | None = None
    # By tool name.
    file_fields: dict[str, McpToolFileFields] = {}

    @model_validator(mode="after")
    def _onyx_client_scopes_are_declared(self) -> "CatalogProduct":
        # Onyx's own client is approved for a fixed scope list, so it never
        # asks for what a server publishes.
        if self.onyx_client and self.scopes is None:
            raise ValueError("A product that Onyx's client serves declares its scopes.")
        return self


class CatalogIntegration(BaseModel):
    model_config = ConfigDict(frozen=True)

    key: str
    name: str
    description: str
    category: str
    # Names the Onyx client of the vendor, for cloud.
    vendor: str
    # The issuer of the vendor's authorization server. Onyx's own client
    # signs in only there, so its secret never goes to another server.
    authorization_server: str | None = None
    # The vendor gives no automatic client registration, so the admin
    # creates a client in the vendor's console and enters it.
    needs_oauth_client: bool
    setup: CatalogSetup = CatalogSetup()
    products: tuple[CatalogProduct, ...]

    @field_validator("products")
    @classmethod
    def _unique_products(
        cls, products: tuple[CatalogProduct, ...]
    ) -> tuple[CatalogProduct, ...]:
        keys = [product.key for product in products]
        if not keys or len(keys) != len(set(keys)):
            raise ValueError("A catalog entry needs products with unique keys")
        return products

    def product(self, key: str | None) -> CatalogProduct | None:
        return next((product for product in self.products if product.key == key), None)


class IntegrationCatalog(BaseModel):
    integrations: tuple[CatalogIntegration, ...]

    @model_validator(mode="after")
    def _one_product_at_each_url(self) -> "IntegrationCatalog":
        urls = [
            mcp_server_match_key(url)
            for entry in self.integrations
            for product in entry.products
            for url in (product.url, *product.former_urls)
        ]
        if None in urls or len(urls) != len(set(urls)):
            raise ValueError(
                "Each catalog product needs URLs of its own, former URLs included"
            )
        return self


class CatalogMatch(NamedTuple):
    entry: CatalogIntegration
    product: CatalogProduct


class McpServerPlan(BaseModel):
    """What one ``mcp_server`` row of an integration becomes: a row to make
    when ``server_id`` is None."""

    server_id: int | None
    # The catalog product's name; for a custom server at a new URL the name it
    # gives itself in initialize (else the integration's), else the stored one.
    name: str
    url: str
    enabled: bool


# The id of a connector directory entry: `integration:<id>`.
INTEGRATION_ENTRY_ID_PREFIX = "integration:"


class DirectoryState(str, Enum):
    """The state of a directory entry for the user who reads it: the member
    state of its integration (``MemberIntegrationState``)."""

    CONNECTED = "connected"
    NOT_CONNECTED = "not_connected"
    NOT_AVAILABLE = "not_available"


class ChatApps(BaseModel):
    """The integrations that a chat can use (`chat_tools.py:chat_apps`).
    ``loaded``: the chat's turns load their tools while they work for the
    user. For the default agent, a connect card can also connect one that the
    user never turned on or off (``unchosen``), and on request one that the
    user turned off (``turned_off``); Connect turns it on."""

    model_config = ConfigDict(frozen=True)

    loaded: frozenset[int] = frozenset()
    unchosen: frozenset[int] = frozenset()
    turned_off: frozenset[int] = frozenset()

    @property
    def connectable(self) -> frozenset[int]:
        """The integrations that a connect card of the chat can connect."""
        return self.loaded | self.unchosen | self.turned_off


class DirectoryEntry(BaseModel):
    """One app of the connector directory (integrations/directory.py)."""

    model_config = ConfigDict(frozen=True)

    # `integration:<id>`.
    id: str
    name: str
    description: str
    # The names of its stored actions; empty when none are known.
    sample_tools: list[str]
    state: DirectoryState
    # It is connected and this chat loads its tools.
    enabled_in_chat: bool
    # This chat loads its tools once it works for the user: the agent's
    # links, the chat's tool options and the user's own choice allow it, or
    # for a task's chat the task links it. Connect on a card needs it.
    available_in_chat: bool
    # The user can act alone, the chat does not load it now but can, and
    # the agent did not offer it unprompted before in the chat.
    may_suggest_unprompted: bool
    integration_id: int
