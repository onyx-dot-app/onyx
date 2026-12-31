import re
from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field, field_validator

from onyx.configs.app_configs import (
    DEFAULT_EMBEDDING_RATE_LIMIT_PERIOD_SECONDS,
    DEFAULT_PRUNING_FREQ,
    DEFAULT_REFRESH_FREQ,
    DEFAULT_USER_FILE_MAX_UPLOAD_SIZE_MB,
    DISABLE_VECTOR_DB,
    MAX_ALLOWED_UPLOAD_SIZE_MB,
    MAX_EMBEDDING_RATE_LIMIT_PERIOD_SECONDS,
    MAX_EMBEDDING_RATE_LIMIT_REQUESTS,
)
from onyx.configs.constants import QueryHistoryType
from onyx.db.enums import (
    PluginHooksPolicy,
    PluginPublishingPolicy,
    SupportedLanguage,
)
from onyx.server.features.notifications.models import NotificationResponse
from onyx.server.playground import PlaygroundRestrictedFeature
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA

DEFAULT_FILE_TOKEN_COUNT_THRESHOLD_K_VECTOR_DB = 200
DEFAULT_FILE_TOKEN_COUNT_THRESHOLD_K_NO_VECTOR_DB = 10000


class ApplicationStatus(str, Enum):
    ACTIVE = "active"
    PAYMENT_REMINDER = "payment_reminder"
    GRACE_PERIOD = "grace_period"
    GATED_ACCESS = "gated_access"
    SEAT_LIMIT_EXCEEDED = "seat_limit_exceeded"
    # Playground only: the trial has ended and the data is not deleted yet.
    # Reads pass and writes are refused (middleware/tenant_tracking.py).
    READ_ONLY = "read_only"


class Tier(str, Enum):
    COMMUNITY = "community"
    ENTERPRISE = "enterprise"


_HEX_COLOR = re.compile(r"#[0-9a-fA-F]{6}")


class ThemeColors(BaseModel):
    """None follows the workspace theme for a user, and the stock theme for the workspace."""

    theme_base_color: str | None = None
    theme_accent_color: str | None = None
    theme_contrast: int | None = Field(default=None, ge=0, le=100)

    @field_validator("theme_base_color", "theme_accent_color")
    @classmethod
    def _validate_theme_color(cls, v: str | None) -> str | None:
        if not v:
            return None
        if not _HEX_COLOR.fullmatch(v):
            raise ValueError("Theme colors must be hex colors such as #990000")
        return v.lower()


THEME_FIELDS: set[str] = set(ThemeColors.model_fields)

# Resolved from the license on each read, so a write never stores them.
DERIVED_SETTINGS_FIELDS: set[str] = {"tier"}


class BuildInfo(BaseModel):
    """Git details of the running build, shown on the app's About page."""

    commit: str | None = None
    # ISO 8601 committer date.
    commit_date: str | None = None
    # The tag or branch the build came from.
    ref: str | None = None


class Settings(BaseModel):
    """General settings"""

    # is float to allow for fractional days for easier automated testing
    maximum_chat_retention_days: float | None = None
    company_name: str | None = None
    company_description: str | None = None
    gpu_enabled: bool | None = None
    application_status: ApplicationStatus = ApplicationStatus.ACTIVE
    anonymous_user_enabled: bool | None = None
    invite_only_enabled: bool = False
    deep_research_enabled: bool | None = None
    multi_model_chat_enabled: bool | None = True
    search_ui_enabled: bool | None = True
    auto_detect_search_filters: bool | None = True

    # Whether EE features are unlocked for use.
    # Depends on license status: True when the user has a valid license
    # (ACTIVE, GRACE_PERIOD, PAYMENT_REMINDER), False when there's no license
    # or the license is expired (GATED_ACCESS).
    # This controls UI visibility of EE features (user groups, analytics, RBAC, etc.).
    ee_features_enabled: bool = False

    # Resolved per-tenant tier for ENTERPRISE-only feature gating in the FE.
    tier: Tier = Tier.COMMUNITY

    @field_validator("tier", mode="before")
    @classmethod
    def _unknown_tier_is_community(cls, v: object) -> Tier:
        # Older versions stored the tier, and some stored values are not tiers today.
        try:
            return Tier(v)
        except ValueError:
            return Tier.COMMUNITY

    temperature_override_enabled: bool | None = True
    reasoning_override_enabled: bool | None = True
    # Model selector shows one flat list instead of per-provider groups.
    hide_provider_grouping: bool = False

    # "Auto" picker item backed by the chosen router configuration.
    model_routing_enabled: bool = False
    model_routing_model_configuration_id: int | None = None
    auto_scroll: bool | None = False
    query_history_type: QueryHistoryType | None = None

    # Visibility-only: hides the sidebar page; query-history APIs + recording stay on.
    hide_query_history_from_admin_panel: bool = False

    # Image processing settings
    image_extraction_and_analysis_enabled: bool | None = True
    # Unused. Stored and returned only so that Terraform provider releases up to
    # 0.3.0, which still send it, do not fail apply. Remove after a provider
    # release without it.
    image_analysis_max_size_mb: int | None = None

    # Global limit on indexing embedding requests: at most this many in any
    # window of `embedding_rate_limit_period_seconds`. None means no limit.
    embedding_rate_limit_requests: int | None = Field(
        default=None, gt=0, le=MAX_EMBEDDING_RATE_LIMIT_REQUESTS
    )
    embedding_rate_limit_period_seconds: int = Field(
        default=DEFAULT_EMBEDDING_RATE_LIMIT_PERIOD_SECONDS,
        gt=0,
        le=MAX_EMBEDDING_RATE_LIMIT_PERIOD_SECONDS,
    )

    # User Knowledge settings
    user_knowledge_enabled: bool | None = True
    user_file_max_upload_size_mb: int | None = Field(
        default=DEFAULT_USER_FILE_MAX_UPLOAD_SIZE_MB, ge=0
    )
    file_token_count_threshold_k: int | None = Field(
        default=None,
        ge=0,  # thousands of tokens; None = context-aware default
    )

    # Connector settings
    show_extra_connectors: bool | None = True

    # Default Assistant settings
    disable_default_assistant: bool | None = False

    # Workspace UI language for users without a stored UserPreferences.language.
    default_language: SupportedLanguage = SupportedLanguage.EN

    # Workspace-wide switch for the LLM gateway (/api/gateway — direct model
    # API access for external tools like Claude Code or Cursor). When False,
    # every gateway route rejects requests. Default on.
    llm_gateway_enabled: bool = True

    # Workspace-wide switch for the chat browser: the agent's browser tools
    # in the chat VM and the live view of its tabs. Default on.
    browser_enabled: bool = True
    # With browser_enabled, chats can also drive the user's own Chrome
    # through the Onyx extension, in the tabs that the user shares. Off until
    # an admin turns it on.
    chrome_browser_enabled: bool = False

    # Workspace-wide switch for user memory. Off, chats neither read nor
    # update memory, and no daily dream tidies it. Default on.
    memory_enabled: bool = True

    # Whether a user can host an HTML chat file as a page that runs its
    # scripts. Default on.
    hosted_pages_enabled: bool = True
    # A hosted page that no person opens for this long is deleted. Its owner
    # gets a warning a week before, so the period is longer than a week.
    hosted_page_retention_days: int = Field(default=90, ge=8, le=36500)
    # With hosted_pages_enabled, a page can read data through the integrations
    # of the user who has it open. Off, no data request is published or run.
    # Default on.
    hosted_page_data_requests_enabled: bool = True

    # Who can publish skills to the organization. Organization-wide skill
    # managers always publish at once.
    plugin_publishing: PluginPublishingPolicy = PluginPublishingPolicy.OPEN
    # Which plugins' hooks run (onyx/skills/hook_runtime.py).
    plugin_hooks: PluginHooksPolicy = PluginHooksPolicy.ALL
    # Whether members can share skills with people and groups.
    # Organization-wide skill managers always can.
    plugin_sharing: bool = True

    # Seat usage - populated by license enforcement when seat limit is exceeded
    seat_count: int | None = None
    used_seats: int | None = None

    # Deprecated: OpenSearch is the only document index, so this is always True.
    # Kept for API clients that still read it (e.g. the Terraform provider).
    opensearch_indexing_enabled: bool = True


class UserSettings(Settings):
    oauth_provider_enabled: bool = False
    notifications: list[NotificationResponse]
    needs_reindexing: bool
    tenant_id: str = POSTGRES_DEFAULT_SCHEMA
    # True when a vector database (OpenSearch) is available.
    # False when DISABLE_VECTOR_DB is set — connectors, RAG search, and
    # document sets are unavailable.
    vector_db_enabled: bool = True
    # HIDE_ONYX_BRANDING env var, honored only on the Enterprise tier.
    hide_onyx_branding: bool = False
    # True when the user's chats can use the browser: a signed-in user,
    # harness sandboxes run in this deployment and browser_enabled is on.
    chat_browser_available: bool = False
    # True when the user's chats can use the user's own Chrome: a signed-in
    # user, and browser_enabled and chrome_browser_enabled are on.
    chrome_browser_available: bool = False
    # True when hooks are available: single-tenant EE deployments only.
    hooks_enabled: bool = False
    # True on the playground deployment (IS_PLAYGROUND env var). The web app
    # reads this instead of a build-time flag, so cloud and playground share
    # one web image.
    is_playground: bool = False
    # The features the playground restricts (onyx/server/playground.py). Empty
    # elsewhere. The web app disables each page and control from this list.
    playground_restrictions: list[PlaygroundRestrictedFeature] = Field(
        default_factory=list
    )
    # The playground trial (features/playground_trial/trial_settings.py): when
    # it ends, when the tenant's data is deleted after the read-only week, the
    # cal.com booking link for "Talk to sales", and whether a lead can be
    # emailed. None and False elsewhere.
    playground_trial_end: datetime | None = None
    playground_delete_at: datetime | None = None
    playground_sales_cal_link: str | None = None
    playground_sales_email_enabled: bool = False
    # Application version, read from the ONYX_VERSION env var at startup.
    version: str | None = None
    # Git details of the server's build (server/settings/build_info.py).
    commit: str | None = None
    # ISO 8601 committer date.
    commit_date: str | None = None
    # The tag or branch the build came from.
    git_ref: str | None = None
    # Hard ceiling for user_file_max_upload_size_mb, derived from env var.
    max_allowed_upload_size_mb: int = MAX_ALLOWED_UPLOAD_SIZE_MB
    # Factory defaults so the frontend can show a "restore default" button.
    default_pruning_freq: int = DEFAULT_PRUNING_FREQ
    # A new connector's schedule as the create form fills it in, in seconds.
    default_refresh_freq: int = DEFAULT_REFRESH_FREQ
    default_user_file_max_upload_size_mb: int = DEFAULT_USER_FILE_MAX_UPLOAD_SIZE_MB
    default_file_token_count_threshold_k: int = Field(
        default_factory=lambda: (
            DEFAULT_FILE_TOKEN_COUNT_THRESHOLD_K_NO_VECTOR_DB
            if DISABLE_VECTOR_DB
            else DEFAULT_FILE_TOKEN_COUNT_THRESHOLD_K_VECTOR_DB
        )
    )
    # True when the backend is running inside a container (Docker/Podman).
    # The frontend uses this to default local-service URLs (e.g. Ollama,
    # LM Studio) to host.docker.internal instead of localhost.
    is_containerized: bool = False
    # PostHog client key + host for the web app; None = analytics off.
    posthog_key: str | None = None
    posthog_host: str | None = None
