from datetime import datetime
from enum import Enum
from typing import Annotated, Any
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    InstanceOf,
    field_validator,
)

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


class McpServerConfig(BaseModel):
    """The settings of an ``mcp_server`` integration, from its ``mcp_server`` row."""

    model_config = ConfigDict(frozen=True)

    mcp_server_id: int
    server_url: str
    transport: MCPTransport | None
    sends_chat_file_ids: bool = False


class McpServerActions(BaseModel):
    """An MCP server's tools as actions, and its instructions."""

    actions: list[IntegrationActionSpec]
    instructions: str | None
    # How long the tool listing stays fresh, from the public `ttlMs` hint.
    refresh_ttl_seconds: int | None = None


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
    ASK = "ask"
    BLOCKED = "blocked"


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


# A policy that an admin or a user saves: Allow, Ask or Blocked.
SavedPolicy = Annotated[EffectivePolicy, AfterValidator(_saved_policy)]


class ApprovalMode(str, Enum):
    """Who can answer an Ask in a run."""

    INTERACTIVE = "interactive"
    # A Slack or Discord bot run: no person can answer, so Ask is Blocked.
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


class PluginNeedState(str, Enum):
    ON = "on"
    TURN_ON = "turn_on"
    SIGN_IN = "sign_in"
    NO_ACCESS = "no_access"
    NOT_ADDED = "not_added"
    NOT_SUPPORTED = "not_supported"


class PluginNeedView(PluginNeed):
    model_config = ConfigDict(frozen=True)

    state: PluginNeedState
    integration_id: int | None


class RequestedPlugin(BaseModel):
    id: UUID
    name: str


class RequestedServer(BaseModel):
    name: str
    url: str
    transport: str | None
    plugins: list[RequestedPlugin]


class NeedCounts(BaseModel):
    model_config = ConfigDict(frozen=True)

    available_count: int
    needed_count: int
    integration_ids: list[int] = []
