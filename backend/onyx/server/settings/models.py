from enum import Enum

from pydantic import BaseModel, Field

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
from onyx.db.enums import PluginPublishingPolicy, SupportedLanguage
from onyx.server.features.notifications.models import NotificationResponse
from onyx.server.playground import PlaygroundRestrictedFeature
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA

DEFAULT_FILE_TOKEN_COUNT_THRESHOLD_K_VECTOR_DB = 200
DEFAULT_FILE_TOKEN_COUNT_THRESHOLD_K_NO_VECTOR_DB = 10000


class PageType(str, Enum):
    CHAT = "chat"
    SEARCH = "search"


class ApplicationStatus(str, Enum):
    ACTIVE = "active"
    PAYMENT_REMINDER = "payment_reminder"
    GRACE_PERIOD = "grace_period"
    GATED_ACCESS = "gated_access"
    SEAT_LIMIT_EXCEEDED = "seat_limit_exceeded"


class Tier(str, Enum):
    COMMUNITY = "community"
    BUSINESS = "business"
    ENTERPRISE = "enterprise"


class BuildInfo(BaseModel):
    """Git details of the running build, shown on the app's About page."""

    commit: str | None = None
    commit_date: str | None = None
    ref: str | None = None


class Settings(BaseModel):
    """General settings"""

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

    ee_features_enabled: bool = False

    tier: Tier = Tier.COMMUNITY

    temperature_override_enabled: bool | None = True
    reasoning_override_enabled: bool | None = True
    hide_provider_grouping: bool = False

    model_routing_enabled: bool = False
    model_routing_model_configuration_id: int | None = None
    auto_scroll: bool | None = False
    query_history_type: QueryHistoryType | None = None

    hide_query_history_from_admin_panel: bool = False

    image_extraction_and_analysis_enabled: bool | None = True
    image_analysis_max_size_mb: int | None = None

    embedding_rate_limit_requests: int | None = Field(
        default=None, gt=0, le=MAX_EMBEDDING_RATE_LIMIT_REQUESTS
    )
    embedding_rate_limit_period_seconds: int = Field(
        default=DEFAULT_EMBEDDING_RATE_LIMIT_PERIOD_SECONDS,
        gt=0,
        le=MAX_EMBEDDING_RATE_LIMIT_PERIOD_SECONDS,
    )

    user_knowledge_enabled: bool | None = True
    user_file_max_upload_size_mb: int | None = Field(
        default=DEFAULT_USER_FILE_MAX_UPLOAD_SIZE_MB, ge=0
    )
    file_token_count_threshold_k: int | None = Field(
        default=None,
        ge=0,
    )

    show_extra_connectors: bool | None = True

    disable_default_assistant: bool | None = False

    default_language: SupportedLanguage = SupportedLanguage.EN

    llm_gateway_enabled: bool = True

    # Workspace-wide switch for the chat browser: the agent's browser tools
    # in the chat VM and the live view of its tabs. Default on.
    browser_enabled: bool = True

    plugin_publishing: PluginPublishingPolicy = PluginPublishingPolicy.OPEN
    plugin_sharing: bool = True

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
    vector_db_enabled: bool = True
    hide_onyx_branding: bool = False
    # True when the user's chats can use the browser: a signed-in user,
    # harness sandboxes run in this deployment and browser_enabled is on.
    chat_browser_available: bool = False
    hooks_enabled: bool = False
    is_playground: bool = False
    playground_restrictions: list[PlaygroundRestrictedFeature] = Field(
        default_factory=list
    )
    version: str | None = None
    commit: str | None = None
    commit_date: str | None = None
    git_ref: str | None = None
    max_allowed_upload_size_mb: int = MAX_ALLOWED_UPLOAD_SIZE_MB
    default_pruning_freq: int = DEFAULT_PRUNING_FREQ
    default_refresh_freq: int = DEFAULT_REFRESH_FREQ
    default_user_file_max_upload_size_mb: int = DEFAULT_USER_FILE_MAX_UPLOAD_SIZE_MB
    default_file_token_count_threshold_k: int = Field(
        default_factory=lambda: (
            DEFAULT_FILE_TOKEN_COUNT_THRESHOLD_K_NO_VECTOR_DB
            if DISABLE_VECTOR_DB
            else DEFAULT_FILE_TOKEN_COUNT_THRESHOLD_K_VECTOR_DB
        )
    )
    is_containerized: bool = False
    posthog_key: str | None = None
    posthog_host: str | None = None
