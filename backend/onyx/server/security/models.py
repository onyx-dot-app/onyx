import ipaddress
from enum import Enum
from urllib.parse import urlparse

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)
from typing_extensions import Self

from onyx.db.enums import IncognitoRecordMode
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.utils.audit import AuditEventCategory
from onyx.utils.url import (
    OutboundSSRFParams,
    SSRFException,
    is_always_blocked_hostname,
    is_cluster_api_ip,
    unmap_ipv4,
    validate_outbound_http_url,
)
from shared_configs.configs import MULTI_TENANT


class SSRFProtectionLevel(str, Enum):
    """How aggressively outbound HTTP requests are validated against private /
    internal IP ranges (SSRF protection). A single admin-facing control that
    supersedes the older per-path env vars (OPEN_URL_VALIDATE_SSRF,
    MCP_SERVER_ALLOW_PRIVATE_NETWORK, MCP_SERVER_ALLOW_LOOPBACK) and the
    web connector's former WEB_CONNECTOR_VALIDATE_URLS toggle."""

    # Default. Most restrictive: every outbound path (incl. web connectors)
    # blocks private/internal IPs, except self-hosted custom tools, which may
    # reach private ranges (accepted risk, ENG-4421).
    VALIDATE_ALL = "validate_all"
    # LLM-initiated fetches (open_url, MCP, OAuth) are validated; admin-configured
    # connectors may still reach private IPs.
    VALIDATE_LLM = "validate_llm"
    # Like VALIDATE_LLM, but admin-configured MCP/OAuth endpoints may also reach
    # RFC1918 LAN hosts. Loopback (the app host itself) and cloud-metadata stay
    # blocked; open_url and web connectors behave exactly as at VALIDATE_LLM.
    ALLOW_PRIVATE_NETWORK = "allow_private_network"
    # Allow private and loopback targets (trusted networks / local LLM
    # backends). Link-local, cloud metadata and the cluster API stay blocked.
    DISABLED = "disabled"


def outbound_ssrf_params(level: SSRFProtectionLevel) -> OutboundSSRFParams:
    """Params for ``validate_outbound_http_url`` on LLM-initiated / admin-endpoint
    paths. At the VALIDATE_* levels everything private/internal is blocked. At
    ALLOW_PRIVATE_NETWORK, RFC1918 LAN hosts become reachable but loopback and
    cloud-metadata/link-local stay blocked. When DISABLED, private + loopback
    become reachable but cloud-metadata/link-local (169.254.0.0/16) stays blocked
    as an always-on floor."""
    if level == SSRFProtectionLevel.DISABLED:
        return OutboundSSRFParams(
            allow_private_network=True,
            block_loopback_and_link_local=False,
            block_link_local_only=True,
        )
    if level == SSRFProtectionLevel.ALLOW_PRIVATE_NETWORK:
        return OutboundSSRFParams(
            allow_private_network=True,
            block_loopback_and_link_local=True,
            block_link_local_only=False,
        )
    return OutboundSSRFParams(
        allow_private_network=False,
        block_loopback_and_link_local=True,
        block_link_local_only=False,
    )


_SSRF_HINT_NEVER_ALLOWED = (
    " Cloud-metadata, cluster-internal, unspecified, and link-local addresses are "
    "never permitted; use a loopback or private-network address instead."
)
_SSRF_HINT_SET_ALLOW_PRIVATE = (
    " To reach a private-network server, set SSRF Protection to Allow Private "
    "Network (or Disabled) in the admin Security settings (loopback and "
    "cloud-metadata stay blocked at Allow Private Network)."
)
_SSRF_HINT_SET_DISABLED = (
    " To reach a loopback server, set SSRF Protection to Disabled in the admin "
    "Security settings (cloud-metadata stays blocked)."
)


def ssrf_error_hint(url: str, error: Exception) -> str:
    """Suffix steering the operator to the remedy for a blocked host. A private
    LAN target is reachable at Allow Private Network (or Disabled); loopback needs
    Disabled (it hits the app host itself), and so does the name localhost.
    Link-local/metadata, unspecified, the cluster API and the other always-blocked
    names are never reachable, so suggest a different address; scheme errors get
    no hint. Only literal IPs and those names are classified — a hostname is not
    resolved here."""
    if "scheme" in str(error).lower():
        return ""
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""
    if host.rstrip(".") == "localhost":
        return _SSRF_HINT_SET_DISABLED
    if is_always_blocked_hostname(host):
        return _SSRF_HINT_NEVER_ALLOWED
    try:
        ip = unmap_ipv4(ipaddress.ip_address(host))
    except ValueError:
        return ""
    if ip.is_unspecified or ip.is_link_local or is_cluster_api_ip(ip):
        return _SSRF_HINT_NEVER_ALLOWED
    # Loopback reaches the app host itself, so it needs the Disabled level; other
    # private/reserved targets open one notch lower, at Allow Private Network.
    if ip.is_loopback:
        return _SSRF_HINT_SET_DISABLED
    if not ip.is_global:
        return _SSRF_HINT_SET_ALLOW_PRIVATE
    return ""


def configured_server_ssrf_params(*, allow_loopback: bool) -> OutboundSSRFParams:
    """Policy for servers an admin configures by URL: custom tools and the base
    URLs of LLM, embedding, rerank, decision, image generation, voice, tracing
    and web search providers. Multi-tenant blocks every internal target.
    Self-hosted allows private hosts, allows loopback when ``allow_loopback``,
    and always blocks link-local and cloud metadata."""
    if MULTI_TENANT:
        return OutboundSSRFParams(
            allow_private_network=False,
            block_loopback_and_link_local=True,
            block_link_local_only=False,
        )
    return OutboundSSRFParams(
        allow_private_network=True,
        block_loopback_and_link_local=not allow_loopback,
        block_link_local_only=allow_loopback,
    )


def validate_provider_base_url(url: str | None, *, field: str) -> str | None:
    """Return the stripped provider base URL, or refuse one that
    ``configured_server_ssrf_params`` does not allow as a field error. For
    providers whose SDK cannot take an SSRF-guarded client, so the URL is
    checked when it is saved and tested."""
    if not url:
        return url
    try:
        return validate_outbound_http_url(
            url, **configured_server_ssrf_params(allow_loopback=True)._asdict()
        )
    except (SSRFException, ValueError) as e:
        raise OnyxError(OnyxErrorCode.VALIDATION_ERROR, f"Invalid {field}: {e}")


def outbound_allow_private_network(level: SSRFProtectionLevel) -> bool:
    """Whether LLM-initiated outbound fetches (e.g. the ``open_url`` tool) may
    resolve to private/internal IPs — only when SSRF protection is fully off."""
    return level == SSRFProtectionLevel.DISABLED


def connector_ssrf_enforced(level: SSRFProtectionLevel) -> bool:
    """The shared SSRF policy for admin-configured connector endpoints (web
    crawl targets, self-hosted server URLs, SharePoint sites). Only the most
    restrictive level guards connectors; at VALIDATE_LLM and above they may
    reach private IPs."""
    return level == SSRFProtectionLevel.VALIDATE_ALL


PASSWORD_LENGTH_CAP = 256
# 4 = one char per required character class; lower would lock out signups
# once all four require_* flags are on.
PASSWORD_MAX_LENGTH_FLOOR = 4


_OPERATOR_LOCKED_MARKER = "operator_locked"
_ENV_PINNED_MARKER = "env_pinned"


def _operator_locked() -> dict[str, bool]:
    """Field marker: operator (env) only — tenant admins can't override."""
    return {_OPERATOR_LOCKED_MARKER: True}


def _tenant_editable() -> dict[str, bool]:
    """Field marker: tenant admins may override at runtime."""
    return {_OPERATOR_LOCKED_MARKER: False}


def _env_pinned() -> dict[str, bool]:
    """Field marker: a set env var wins over any stored override, so infra can
    keep auth-gating values as reviewable config-as-code that an app-level
    admin compromise cannot flip. Also operator-locked: never tenant-editable
    in multi-tenant, and single-tenant editable only while env is unset."""
    return {_OPERATOR_LOCKED_MARKER: True, _ENV_PINNED_MARKER: True}


class IncognitoAvailability(str, Enum):
    """Who may start incognito chats. Secure default is OFF: the feature is
    invisible until an admin turns it on."""

    OFF = "off"
    EVERYONE = "everyone"
    # Only members of user groups whose incognito_enabled flag is set.
    GROUPS = "groups"


class SecuritySettingsOverrides(BaseModel):
    """Wire/storage shape. Absent / None on any field means "use env default"."""

    # hide_input_in_errors strips offending input_value from ValidationError
    # messages — they surface back through the PUT envelope and would otherwise
    # leak any sensitive value an admin sends (any future secret-shaped field).
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    user_directory_admin_only: bool | None = Field(
        default=None, json_schema_extra=_tenant_editable()
    )
    track_external_idp_expiry: bool | None = Field(
        default=None, json_schema_extra=_tenant_editable()
    )
    allow_same_provider_subject_relink: bool | None = Field(
        default=None, json_schema_extra=_tenant_editable()
    )
    # Claim window for renamed accounts after an SSO provider delete. KV-backed.
    allow_renamed_account_claim: bool | None = Field(
        default=None, json_schema_extra=_tenant_editable()
    )
    incognito_availability: IncognitoAvailability | None = Field(
        default=None, json_schema_extra=_tenant_editable()
    )
    incognito_record_mode: IncognitoRecordMode | None = Field(
        default=None, json_schema_extra=_tenant_editable()
    )
    allow_connector_group_restrictions: bool | None = Field(
        default=None, json_schema_extra=_tenant_editable()
    )
    allow_connector_check_findings: bool | None = Field(
        default=None, json_schema_extra=_tenant_editable()
    )
    # Which audit event categories Onyx writes. Enterprise only. Operator
    # locked: on multi-tenant the stream goes to Onyx's logs, not the tenant's.
    audit_event_categories: list[AuditEventCategory] | None = Field(
        default=None, json_schema_extra=_operator_locked()
    )
    # Add user-written query text to activity events. Enterprise only.
    audit_include_query_text: bool | None = Field(
        default=None, json_schema_extra=_operator_locked()
    )
    ssrf_protection_level: SSRFProtectionLevel | None = Field(
        default=None, json_schema_extra=_operator_locked()
    )
    mask_credential_prefix: bool | None = Field(
        default=None, json_schema_extra=_operator_locked()
    )
    llm_custom_config_env_injection: bool | None = Field(
        default=None, json_schema_extra=_operator_locked()
    )
    # The saved list. It applies only while email_domains_restricted is on.
    valid_email_domains: list[str] | None = Field(
        default=None, json_schema_extra=_operator_locked()
    )
    # Unset means on exactly when the list has a domain, which is the rule
    # from before this switch. KV-backed, so it needs no schema migration.
    email_domains_restricted: bool | None = Field(
        default=None, json_schema_extra=_operator_locked()
    )
    password_min_length: int | None = Field(
        default=None, json_schema_extra=_operator_locked()
    )
    password_max_length: int | None = Field(
        default=None, json_schema_extra=_operator_locked()
    )
    password_require_uppercase: bool | None = Field(
        default=None, json_schema_extra=_operator_locked()
    )
    password_require_lowercase: bool | None = Field(
        default=None, json_schema_extra=_operator_locked()
    )
    password_require_digit: bool | None = Field(
        default=None, json_schema_extra=_operator_locked()
    )
    password_require_special_char: bool | None = Field(
        default=None, json_schema_extra=_operator_locked()
    )
    # Single-tenant kill switch: off refuses password login and public signup,
    # SSO is unaffected. KV-backed (no security_settings column) so it
    # backports without a schema migration.
    password_auth_enabled: bool | None = Field(
        default=None, json_schema_extra=_operator_locked()
    )
    jwt_public_key_url: str | None = Field(
        default=None, json_schema_extra=_env_pinned()
    )
    jwt_expected_audience: str | None = Field(
        default=None, json_schema_extra=_env_pinned()
    )
    jwt_expected_issuer: str | None = Field(
        default=None, json_schema_extra=_env_pinned()
    )

    @field_validator("audit_event_categories")
    @classmethod
    def _dedupe_categories(
        cls, v: list[AuditEventCategory] | None
    ) -> list[AuditEventCategory] | None:
        return None if v is None else list(dict.fromkeys(v))

    @field_validator("valid_email_domains")
    @classmethod
    def _normalize_domains(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        # Mirror env-parse for VALID_EMAIL_DOMAINS exactly. NO dedup — env
        # parser doesn't dedupe and behavior must match byte-for-byte.
        return [d.strip().lower() for d in v if d.strip()]


def validation_error_message(error: ValidationError) -> str:
    """One sentence per problem, for an admin to read. The text of the error
    itself is for developers: it carries type names and documentation links."""
    problems: list[str] = []
    for detail in error.errors():
        message = str(detail["msg"]).removeprefix("Value error, ")
        field = ".".join(str(part) for part in detail["loc"])
        problems.append(f"{field}: {message}" if field else message)
    return "; ".join(problems)


class PasswordLoginHandoffResponse(BaseModel):
    # Users who have only a password. With password login off, each can sign
    # in only through SSO with the same email.
    stranded_user_emails: list[str]


def _derive_operator_locked_fields() -> frozenset[str]:
    """Names of fields whose ``operator_locked`` marker is True.

    Raises at module import if any field is missing the marker — forces an
    explicit yes/no at declaration rather than a silent tenant-editable default.
    """
    locked: set[str] = set()
    missing: list[str] = []
    for name, info in SecuritySettingsOverrides.model_fields.items():
        extras = info.json_schema_extra
        if not isinstance(extras, dict) or _OPERATOR_LOCKED_MARKER not in extras:
            missing.append(name)
            continue
        if extras[_OPERATOR_LOCKED_MARKER]:
            locked.add(name)
    if missing:
        raise RuntimeError(
            "SecuritySettingsOverrides fields missing operator_locked marker: "
            f"{sorted(missing)}. Use Field(..., json_schema_extra=_operator_locked()) "
            f"or _tenant_editable() to declare each field's status."
        )
    return frozenset(locked)


OPERATOR_LOCKED_FIELDS: frozenset[str] = _derive_operator_locked_fields()


def _derive_env_pinned_fields() -> frozenset[str]:
    return frozenset(
        name
        for name, info in SecuritySettingsOverrides.model_fields.items()
        if isinstance(info.json_schema_extra, dict)
        and info.json_schema_extra.get(_ENV_PINNED_MARKER)
    )


ENV_PINNED_FIELDS: frozenset[str] = _derive_env_pinned_fields()


class SecuritySettings(BaseModel):
    """Effective, env-merged, immutable security settings."""

    model_config = ConfigDict(frozen=True)

    user_directory_admin_only: bool
    track_external_idp_expiry: bool
    allow_same_provider_subject_relink: bool
    allow_renamed_account_claim: bool
    incognito_availability: IncognitoAvailability
    incognito_record_mode: IncognitoRecordMode
    allow_connector_group_restrictions: bool
    allow_connector_check_findings: bool
    audit_event_categories: tuple[AuditEventCategory, ...]
    audit_include_query_text: bool
    ssrf_protection_level: SSRFProtectionLevel
    mask_credential_prefix: bool
    llm_custom_config_env_injection: bool
    # The domains in force: empty while email_domains_restricted is off. Every
    # sign-in check reads this field.
    valid_email_domains: tuple[str, ...]
    email_domains_restricted: bool = False
    # The saved list, kept while the restriction is off. For the admin UI.
    saved_email_domains: tuple[str, ...] = ()
    password_min_length: int
    password_max_length: int
    password_require_uppercase: bool
    password_require_lowercase: bool
    password_require_digit: bool
    password_require_special_char: bool
    password_auth_enabled: bool
    jwt_public_key_url: str | None
    jwt_expected_audience: str | None
    jwt_expected_issuer: str | None

    @model_validator(mode="after")
    def _check_password_length_invariants(self) -> Self:
        if self.password_min_length < 0:
            raise ValueError("password_min_length must be >= 0")
        if self.password_max_length < PASSWORD_MAX_LENGTH_FLOOR:
            raise ValueError(
                f"password_max_length must be >= {PASSWORD_MAX_LENGTH_FLOOR}"
            )
        if self.password_max_length > PASSWORD_LENGTH_CAP:
            raise ValueError(f"password_max_length must be <= {PASSWORD_LENGTH_CAP}")
        if self.password_min_length > self.password_max_length:
            raise ValueError("password_min_length must be <= password_max_length")
        return self
