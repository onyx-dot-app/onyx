import datetime
import re
from enum import Enum
from typing import Annotated, Any, Literal, NotRequired, TypedDict
from uuid import UUID

from mcp.types import (
    CallToolResult,
    ElicitRequestFormParams,
    ElicitRequestParams,
    Prompt,
    Resource,
    ResourceTemplate,
)
from mcp.types import Tool as MCPLibTool
from pydantic import (
    AfterValidator,
    AnyUrl,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    model_validator,
)

from onyx.db.enums import (
    MCPAuthenticationPerformer,
    MCPAuthenticationType,
    MCPOAuthProviderMode,
    MCPServerStatus,
    MCPTransport,
)
from onyx.oauth.models import (
    PKCECodeVerifier,
)

# Onyx connects to remote servers only. The STDIO enum value stays so stored
# rows still load.
REMOTE_MCP_TRANSPORTS = frozenset({MCPTransport.STREAMABLE_HTTP, MCPTransport.SSE})
UNSUPPORTED_TRANSPORT_MESSAGE = (
    "Onyx connects to remote MCP servers over Streamable HTTP or SSE. "
    "STDIO is not supported."
)

# Headers that must never be sourced from stored MCP credentials or request
# templates. Host is particularly critical — it can be used for Host Header
# Injection attacks to route requests to unintended internal servers.
DENYLISTED_MCP_HEADERS = {
    "host",
}
_HTTP_FIELD_NAME_RE = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")


def _check_header_names(headers: dict[str, str]) -> dict[str, str]:
    seen: set[str] = set()
    for name in headers:
        lowered = name.lower()
        if _HTTP_FIELD_NAME_RE.fullmatch(name) is None:
            raise ValueError(f"Invalid header name: {name!r}")
        if lowered in DENYLISTED_MCP_HEADERS:
            raise ValueError(f"Header {name!r} is not allowed")
        if lowered in seen:
            raise ValueError(f"Duplicate header name: {name!r}")
        seen.add(lowered)
    return headers


# A header template that an admin saves.
HeaderTemplate = Annotated[dict[str, str], AfterValidator(_check_header_names)]


def merge_mcp_headers(*sources: dict[str, str]) -> dict[str, str]:
    """Merge HTTP headers case-insensitively; later sources win."""
    merged: dict[str, str] = {}
    names_by_lower: dict[str, str] = {}
    for source in sources:
        for name, value in source.items():
            lowered = name.lower()
            if previous_name := names_by_lower.get(lowered):
                merged.pop(previous_name, None)
            merged[name] = value
            names_by_lower[lowered] = name
    return merged


# This should be updated along with MCPConnectionData
class MCPOAuthKeys(str, Enum):
    """MCP OAuth keys types"""

    CLIENT_INFO = "client_info"
    TOKENS = "tokens"
    METADATA = "metadata"
    # Absolute unix expiry for the stored token. `OAuthToken` only carries the
    # relative `expires_in`, which is meaningless once reloaded from storage.
    TOKEN_EXPIRES_AT = "token_expires_at"


class MCPConnectionData(TypedDict):
    """TypedDict to allow use as a type hint for a JSONB column
    in Postgres"""

    headers: dict[str, str]
    # Admin-authored source template. User configs store its rendered result in
    # `headers`; admin-managed configs may render it at request time.
    header_template: NotRequired[dict[str, str]]
    # Stored in the encrypted connection config so an admin can edit the
    # header template without re-entering the masked API token.
    api_token: NotRequired[str]
    header_substitutions: NotRequired[dict[str, str]]
    # Names of fields the user must supply for header substitution. Persisted
    # only on the per-user template config (the admin's connection config that
    # serves as the template); empty/absent on regular per-user configs and on
    # admin-credential configs.
    required_fields: NotRequired[list[str]]

    # Confirmed credential rejection persists until credentials are replaced.
    reauth_required: NotRequired[bool]

    # For OAuth only
    # Note: Update MCPOAuthKeys if necessary when modifying these
    # Unfortunately we can't use the actual models here because basemodels aren't compatible
    # with SQLAlchemy
    oauth_setup_mode: NotRequired[Literal["automatic", "own_client"]]
    client_info: NotRequired[dict[str, Any]]  # OAuthClientInformationFull
    tokens: NotRequired[dict[str, Any]]  # OAuthToken
    metadata: NotRequired[dict[str, Any]]  # OAuthClientMetadata
    token_expires_at: NotRequired[float]  # absolute unix expiry for `tokens`

    # the actual models are defined in mcp.shared.auth
    # from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthToken


class MCPOAuthDiscoveryRequest(BaseModel):
    server_id: int


class MCPOAuthDiscoveryResponse(BaseModel):
    status: Literal["metadata_found", "metadata_missing", "unreachable"]
    supports_automatic_registration: bool | None = None
    supports_client_metadata: bool | None = None
    authorization_endpoint: str | None = None
    token_endpoint: str | None = None


class MCPSetupProbeRequest(BaseModel):
    server_url: str


class MCPPublicProbeResult(BaseModel):
    kind: Literal["public"] = "public"
    transport: Literal[MCPTransport.STREAMABLE_HTTP, MCPTransport.SSE]
    tool_count: int
    server_name: str


class MCPOAuthProbeResult(BaseModel):
    kind: Literal["oauth"] = "oauth"
    transport: Literal[MCPTransport.STREAMABLE_HTTP, MCPTransport.SSE] | None = None
    discovery: MCPOAuthDiscoveryResponse


class MCPUnknownAuthProbeResult(BaseModel):
    kind: Literal["auth_unknown"] = "auth_unknown"
    transport: Literal[MCPTransport.STREAMABLE_HTTP, MCPTransport.SSE] | None = None


class MCPUnreachableProbeResult(BaseModel):
    kind: Literal["unreachable"] = "unreachable"
    reason: Literal["blocked", "connection_failed"] = "connection_failed"


MCPSetupProbeResult = Annotated[
    MCPPublicProbeResult
    | MCPOAuthProbeResult
    | MCPUnknownAuthProbeResult
    | MCPUnreachableProbeResult,
    Field(discriminator="kind"),
]


class MCPPendingOAuthAuthorization(BaseModel):
    authorization_url: str
    state: str
    code_verifier: PKCECodeVerifier


class MCPServerConnection(BaseModel):
    """Server settings needed for tool calls and token refresh."""

    model_config = ConfigDict(from_attributes=True, frozen=True)

    id: int
    name: str
    server_url: str
    transport: MCPTransport | None
    oauth_provider_mode: MCPOAuthProviderMode
    oauth_cimd_enabled: bool
    oauth_authorization_endpoint: str | None
    oauth_token_endpoint: str | None


class MCPOAuthClientMetadataDocument(BaseModel):
    client_id: AnyUrl
    client_name: str
    redirect_uris: list[AnyUrl]
    grant_types: list[Literal["authorization_code", "refresh_token"]]
    response_types: list[Literal["code"]]
    token_endpoint_auth_method: Literal["none"]


# The admin MCP server routes of the public API (the Terraform provider uses
# them). They keep the shapes of the release before integrations.


class MCPAuthTemplate(BaseModel):
    headers: HeaderTemplate = Field(default_factory=dict)
    # Derived from the placeholders of ``headers``.
    required_fields: list[str] = Field(default_factory=list)


class MCPToolCreateRequest(BaseModel):
    name: str
    description: str | None = None
    server_url: str
    auth_type: MCPAuthenticationType
    auth_performer: MCPAuthenticationPerformer
    api_token: str | None = None
    # False on an update keeps the stored token.
    api_token_changed: bool = False
    transport: MCPTransport | None = None
    # Omitted on an update keeps the stored template.
    auth_template: MCPAuthTemplate | None = None
    admin_credentials: dict[str, str] | None = None
    # False for a key on an update keeps the stored value.
    admin_credentials_changed: dict[str, bool] = Field(default_factory=dict)
    existing_server_id: int | None = None
    # None keeps the stored access.
    is_public: bool | None = None
    groups: list[int] | None = None
    users: list[UUID] | None = None


class MCPServerCreateResponse(BaseModel):
    server_id: int
    server_name: str
    server_url: str
    auth_type: str
    auth_performer: str | None
    no_user_authentication_required: bool


class MCPServerSimpleUpdateRequest(BaseModel):
    """Each field that is None stays as it is."""

    name: str | None = None
    description: str | None = None
    server_url: str | None = None
    is_public: bool | None = None
    groups: list[int] | None = None
    users: list[UUID] | None = None
    available_in_craft: bool | None = None


class MCPServerAdminView(BaseModel):
    id: int
    name: str
    description: str | None
    server_url: str
    owner: str
    transport: MCPTransport | None
    auth_type: MCPAuthenticationType
    auth_performer: MCPAuthenticationPerformer
    status: MCPServerStatus
    is_public: bool
    groups: list[int]
    users: list[UUID]
    available_in_craft: bool
    integration_id: int
    last_refreshed_at: datetime.datetime | None
    tool_count: int
    auth_template: MCPAuthTemplate | None


class MCPServerDeleteResponse(BaseModel):
    success: bool


class MCPToolListing(BaseModel):
    tools: list[MCPLibTool]
    # The server's instructions, from `initialize` or `server/discover`.
    instructions: str | None
    # The public `ttlMs` cache hint of `tools/list`, in seconds.
    refresh_ttl_seconds: int | None = None


# Where the client keeps a structuredContent that is not an object while the
# SDK checks the result against a pre-2026 schema (see MCPCallResult).
STASHED_STRUCTURED_CONTENT_KEY = "onyxStashedStructuredContent"


class MCPCallResult(CallToolResult):
    """A ``tools/call`` result. The current protocol lets ``structuredContent``
    be any JSON value, also an array, a scalar or null, and a null differs
    from no value: ``has_structured_content`` tells them apart."""

    structured_content: JsonValue = None

    @model_validator(mode="before")
    @classmethod
    def _restore_stashed_structured_content(cls, data: Any) -> Any:
        if isinstance(data, dict) and STASHED_STRUCTURED_CONTENT_KEY in data:
            data = dict(data)
            data["structuredContent"] = data.pop(STASHED_STRUCTURED_CONTENT_KEY)
        return data

    @property
    def has_structured_content(self) -> bool:
        return "structured_content" in self.model_fields_set


class MCPContextListing(BaseModel):
    """What a user can add to a chat from an MCP server."""

    resources: list[Resource]
    resource_templates: list[ResourceTemplate]
    prompts: list[Prompt]
    # Whether the server suggests values for prompt and template arguments.
    completions: bool
    protocol_version: str | None


class MCPElicitation(BaseModel):
    """What a server asks the user during a tool call (2026-07-28
    elicitation): a form to fill in, or a URL to open."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["form", "url"]
    message: str
    # The form's restricted JSON Schema: an object of primitive properties.
    requested_schema: dict[str, JsonValue] | None = None
    # The form's fields in the server's order; a saved schema (JSONB) does
    # not keep the order of its properties.
    field_order: list[str] | None = None
    url: str | None = None
    elicitation_id: str | None = None

    @classmethod
    def from_params(cls, params: ElicitRequestParams) -> "MCPElicitation":
        if isinstance(params, ElicitRequestFormParams):
            return cls(
                mode="form",
                message=params.message,
                requested_schema=params.requested_schema,
                field_order=[str(name) for name in properties]
                if isinstance(
                    properties := params.requested_schema.get("properties"), dict
                )
                else None,
            )
        return cls(
            mode="url",
            message=params.message,
            url=params.url,
            elicitation_id=params.elicitation_id,
        )


class MCPInputRequired(BaseModel):
    """A tool call that waits for the user: the server's elicitations by
    their keys, and the state that continues the call."""

    elicitations: dict[str, MCPElicitation]
    request_state: str | None = None


class MCPCallProgress(BaseModel):
    """A progress notification of a running tool call."""

    type: Literal["mcp_call_progress"] = "mcp_call_progress"
    progress: float
    total: float | None = None
    message: str | None = None
