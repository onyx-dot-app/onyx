import re
from collections import Counter
from datetime import datetime
from enum import Enum
from typing import TYPE_CHECKING, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from onyx.auth.permissions import SCOPED_MANAGER_PERMISSIONS_EXPANDED
from onyx.configs.constants import FASTAPI_USERS_AUTH_COOKIE_NAME
from onyx.context.search.models import CCPairAccessMode, SavedSearchSettings
from onyx.db.enums import (
    AccountType,
    DefaultAppMode,
    FileRevisionSource,
    InterfaceFont,
    MotionPreference,
    PopupDismissal,
    ResponseFont,
    SSOProviderType,
    SupportedLanguage,
    ThemePreference,
    VectorQuantization,
)
from onyx.db.models import AllowedAnswerFilters, ChannelConfig, User
from onyx.db.models import SlackBot as SlackAppModel
from onyx.db.models import SlackChannelConfig as SlackChannelConfigModel
from onyx.db.models import StandardAnswer as StandardAnswerModel
from onyx.db.models import StandardAnswerCategory as StandardAnswerCategoryModel
from onyx.db.models import UserPreferences as UserPreferencesModel
from onyx.db.port_attempt import ReindexProgressCounts
from onyx.db.skill_models import PluginRename
from onyx.llm.models import ReasoningEffort
from onyx.onyxbot.slack.config import VALID_SLACK_FILTERS
from onyx.server.features.persona.models import FullPersonaSnapshot, PersonaSnapshot
from onyx.server.models import FullUserSnapshot, InvitedUserSnapshot

if TYPE_CHECKING:
    pass


class EmailInviteStatus(str, Enum):
    SENT = "SENT"
    NOT_CONFIGURED = "NOT_CONFIGURED"
    SEND_FAILED = "SEND_FAILED"
    DISABLED = "DISABLED"


class BulkInviteResponse(BaseModel):
    invited_count: int
    email_invite_status: EmailInviteStatus


class UserPermissionsResponse(BaseModel):
    # The user's global effective permissions (implication-expanded).
    permissions: list[str]
    # Whether the user manages any group, plus the ids of those groups — lets the
    # frontend reveal manager nav. Not a security boundary (backend GATE 2 enforces).
    is_manager: bool
    managed_group_ids: list[int]


class VersionResponse(BaseModel):
    backend_version: str


class SSOProviderOption(BaseModel):
    # No sensitive config. Allowed domains stay server-side so the public login
    # page does not enumerate the participating companies' domains.
    name: str
    display_name: str
    provider_type: SSOProviderType
    authorize_url: str
    # The authorize URL takes the native-app SSO parameters (desktop, mobile), so
    # an app can sign in through the system browser. SAML cannot yet.
    native_app_sso: bool


class AuthConfigResponse(BaseModel):
    # Cloud (multi-tenant) signup provisions a tenant and offers Google login.
    multi_tenant: bool
    # specifies whether the current auth setup requires
    # users to have verified emails
    requires_verification: bool
    anonymous_user_enabled: bool | None = None
    password_min_length: int
    password_max_length: int
    password_require_uppercase: bool = False
    password_require_lowercase: bool = False
    password_require_digit: bool = False
    password_require_special_char: bool = False
    # whether there are any users in the system
    has_users: bool = True
    oauth_enabled: bool = False
    # Kill switch (single-tenant). UI hint only, the backend guards enforce.
    password_auth_enabled: bool = True
    # "Get a link by email" is on, an email sender is configured, and the
    # admin has not made SSO the only way in, so the sign-in page can offer it.
    magic_link_enabled: bool = False
    # Enabled DB-backed SSO providers, one login button each. Empty on cloud and
    # on instances with no provider rows, so the page falls back to the built-in
    # password (and Google when oauth_enabled) login.
    sso_providers: list[SSOProviderOption] = []
    # The session cookie's name (AUTH_COOKIE_NAME). Native apps sign in with a
    # bearer token and hand it to their embedded web UI under this name.
    auth_cookie_name: str = FASTAPI_USERS_AUTH_COOKIE_NAME
    # Workspace UI language for signed-out pages, which cannot read GET /settings
    # unless anonymous access is on. None on cloud, which has no tenant yet.
    default_language: SupportedLanguage | None = None


class UserSpecificAssistantPreference(BaseModel):
    # The built-in tools and the integrations that the user turned off for
    # the agent. None on a write keeps the saved list.
    disabled_tool_ids: list[int] | None = None
    disabled_integration_ids: list[int] | None = None
    # The integration ids as text, for the released mobile app. A write
    # reads it when disabled_integration_ids is not sent and each value is
    # an integration id.
    disabled_plugin_ids: list[str] | None = None

    @model_validator(mode="after")
    def _one_list_of_integrations(self) -> "UserSpecificAssistantPreference":
        # A plugin id from before the upgrade (a UUID) maps to no integration.
        # Then the write keeps the saved list rather than replace it in part.
        if (
            self.disabled_integration_ids is None
            and self.disabled_plugin_ids is not None
            and all(value.isdecimal() for value in self.disabled_plugin_ids)
        ):
            self.disabled_integration_ids = [
                int(value) for value in self.disabled_plugin_ids
            ]
        if self.disabled_integration_ids is not None:
            self.disabled_plugin_ids = [
                str(value) for value in self.disabled_integration_ids
            ]
        return self


UserSpecificAssistantPreferences = dict[int, UserSpecificAssistantPreference]


class UserPreferences(BaseModel):
    chosen_assistants: list[int] | None = None
    hidden_assistants: list[int] = []
    visible_assistants: list[int] = []
    default_model: str | None = None
    # Always a list. A user with no pins has an empty one; there is no
    # meaningful null here, and the frontend used to branch on it.
    pinned_assistants: list[int] = []
    shortcut_enabled: bool | None = None

    # These will default to workspace settings on the frontend if not set
    auto_scroll: bool | None = None
    temperature_override_enabled: bool | None = None
    temperature_default: float | None = None
    reasoning_effort_default: ReasoningEffort | None = None
    theme_preference: ThemePreference | None = None
    language: str | None = None
    chat_background: str | None = None
    default_app_mode: DefaultAppMode
    interface_font: InterfaceFont
    response_font: ResponseFont
    motion: MotionPreference
    popup_dismissal: PopupDismissal
    dynamic_conversations: bool

    # Input preferences
    paste_as_tile: bool | None = None
    interrupt_on_send: bool

    # Voice preferences
    voice_auto_send: bool | None = None
    voice_auto_playback: bool | None = None
    voice_playback_speed: float | None = None

    # controls which tools are enabled for the user for a specific assistant
    assistant_specific_configs: UserSpecificAssistantPreferences | None = None

    @classmethod
    def from_model(
        cls,
        preferences: UserPreferencesModel,
        *,
        pinned_assistants: list[int],
        assistant_specific_configs: UserSpecificAssistantPreferences | None = None,
    ) -> "UserPreferences":
        """The response for saved preferences, or for the column defaults that
        `fetch_user_preferences` returns when none are saved."""
        return cls(
            shortcut_enabled=preferences.shortcut_enabled,
            chosen_assistants=preferences.chosen_assistants,
            default_model=preferences.default_model,
            hidden_assistants=preferences.hidden_assistants,
            pinned_assistants=pinned_assistants,
            visible_assistants=preferences.visible_assistants,
            auto_scroll=preferences.auto_scroll,
            temperature_override_enabled=preferences.temperature_override_enabled,
            temperature_default=preferences.temperature_default,
            reasoning_effort_default=preferences.reasoning_effort_default,
            theme_preference=preferences.theme_preference,
            language=preferences.language,
            chat_background=preferences.chat_background,
            default_app_mode=preferences.default_app_mode,
            interface_font=preferences.interface_font,
            response_font=preferences.response_font,
            motion=preferences.motion,
            popup_dismissal=preferences.popup_dismissal,
            dynamic_conversations=preferences.dynamic_conversations,
            paste_as_tile=preferences.paste_as_tile,
            interrupt_on_send=preferences.interrupt_on_send,
            voice_auto_send=preferences.voice_auto_send,
            voice_auto_playback=preferences.voice_auto_playback,
            voice_playback_speed=preferences.voice_playback_speed,
            assistant_specific_configs=assistant_specific_configs,
        )


class MemoryFile(BaseModel):
    path: str
    content: str
    updated_at: datetime


def _lines_not_in(lines: list[str], other: list[str]) -> list[str]:
    """The lines of `lines` that `other` lacks, counting repeats, in order."""
    left = Counter(other)
    kept: list[str] = []
    for line in lines:
        if left[line]:
            left[line] -= 1
        else:
            kept.append(line)
    return kept


class MemoryRevisionChange(BaseModel):
    path: str
    removed: list[str]
    added: list[str]

    @classmethod
    def from_texts(
        cls, path: str, before: str | None, after: str | None
    ) -> "MemoryRevisionChange":
        old = [line for line in (before or "").splitlines() if line.strip()]
        new = [line for line in (after or "").splitlines() if line.strip()]
        # Counted, so adding or removing a copy of a repeated line shows.
        return cls(
            path=path,
            removed=_lines_not_in(old, new),
            added=_lines_not_in(new, old),
        )


class MemoryRevisionView(BaseModel):
    id: int
    created_at: datetime
    source: FileRevisionSource
    chat_session_id: UUID | None
    undone_at: datetime | None
    changes: list[MemoryRevisionChange]


class UserPersonalization(BaseModel):
    # Full name.
    name: str = ""
    # The name Onyx calls the user; empty means it uses the full name.
    preferred_name: str = ""
    role: str = ""
    use_memories: bool = True
    enable_memory_tool: bool = True
    search_past_chats: bool = True
    memories: list[MemoryFile] = Field(default_factory=list)
    user_preferences: str = ""


class TenantSnapshot(BaseModel):
    tenant_id: str
    number_of_users: int


class TenantInfo(BaseModel):
    invitation: TenantSnapshot | None = None
    new_tenant: TenantSnapshot | None = None


def _admin_capabilities(
    effective_permissions: list[str], is_group_manager: bool
) -> list[str]:
    """Admin-area reach = effective tokens plus the scoped manager bundle when the user
    manages any group. ``effective_permissions`` itself stays global-only, so org-wide
    gates that read it still exclude managers. Affordance hint, never an authz input."""
    caps = set(effective_permissions)
    if is_group_manager:
        caps |= SCOPED_MANAGER_PERMISSIONS_EXPANDED
    return sorted(caps)


class UserInfo(BaseModel):
    id: str
    email: str
    is_active: bool
    is_superuser: bool
    is_verified: bool
    account_type: AccountType = AccountType.STANDARD
    preferences: UserPreferences
    personalization: UserPersonalization = Field(default_factory=UserPersonalization)
    token_expires_at: datetime | None = None
    is_cloud_superuser: bool = False
    team_name: str | None = None
    # The workspace of this request. Set only on multi-tenant deployments.
    tenant_id: str | None = None
    # Build the photo URL from this; None means the user has no photo.
    profile_image_file_id: str | None = None
    is_anonymous_user: bool | None = None
    password_configured: bool | None = None
    tenant_info: TenantInfo | None = None
    effective_permissions: list[str] = Field(default_factory=list)
    # True if the user manages any group — lets the client reveal manager nav.
    # Not a security boundary (backend GATE 2 enforces scope).
    is_group_manager: bool = False
    # effective tokens plus the scoped bundle for a manager; drives admin-nav reveal
    admin_capabilities: list[str] = Field(default_factory=list)

    @classmethod
    def from_model(
        cls,
        user: User,
        preferences: UserPreferencesModel,
        *,
        token_expires_at: datetime | None = None,
        is_cloud_superuser: bool = False,
        team_name: str | None = None,
        tenant_id: str | None = None,
        is_anonymous_user: bool | None = None,
        tenant_info: TenantInfo | None = None,
        assistant_specific_configs: UserSpecificAssistantPreferences | None = None,
        memories: list[MemoryFile] | None = None,
        effective_permissions: list[str] | None = None,
    ) -> "UserInfo":
        return cls(
            id=str(user.id),
            email=user.email,
            is_active=user.is_active,
            is_superuser=user.is_superuser,
            is_verified=user.is_verified,
            account_type=user.account_type,
            password_configured=user.password_configured,
            preferences=UserPreferences.from_model(
                preferences,
                pinned_assistants=[
                    pinned.persona_id for pinned in user.pinned_personas
                ],
                assistant_specific_configs=assistant_specific_configs,
            ),
            team_name=team_name,
            tenant_id=tenant_id,
            profile_image_file_id=user.profile_image_file_id,
            token_expires_at=token_expires_at,
            is_cloud_superuser=is_cloud_superuser,
            is_anonymous_user=is_anonymous_user,
            tenant_info=tenant_info,
            effective_permissions=effective_permissions or [],
            is_group_manager=user.is_group_manager,
            admin_capabilities=_admin_capabilities(
                effective_permissions or [], user.is_group_manager
            ),
            personalization=UserPersonalization(
                name=user.personal_name or "",
                preferred_name=user.preferred_name or "",
                role=user.personal_role or "",
                use_memories=preferences.use_memories,
                enable_memory_tool=preferences.enable_memory_tool,
                search_past_chats=preferences.search_past_chats,
                memories=memories or [],
                user_preferences=preferences.instructions or "",
            ),
        )


class UserByEmail(BaseModel):
    user_email: str


class TransferPrivatePluginsRequest(BaseModel):
    user_email: str
    new_owner_user_id: UUID


class TransferPrivatePluginsResponse(BaseModel):
    plugin_ids: list[UUID]
    renames: list[PluginRename]


class UserAdminAccessUpdateRequest(BaseModel):
    user_email: str
    is_admin: bool


class BoostDoc(BaseModel):
    document_id: str
    semantic_id: str
    link: str
    boost: int
    hidden: bool


class BoostUpdateRequest(BaseModel):
    document_id: str
    boost: int


class HiddenUpdateRequest(BaseModel):
    document_id: str
    hidden: bool


class AutoScrollRequest(BaseModel):
    auto_scroll: bool | None


class ThemePreferenceRequest(BaseModel):
    theme_preference: ThemePreference


class LanguageRequest(BaseModel):
    # None clears the preference so the user follows the workspace default.
    language: SupportedLanguage | None


class AppearanceRequest(BaseModel):
    """Appearance values to save. A missing or null field keeps the saved value."""

    interface_font: InterfaceFont | None = None
    response_font: ResponseFont | None = None
    motion: MotionPreference | None = None
    popup_dismissal: PopupDismissal | None = None
    dynamic_conversations: bool | None = None


class DefaultAppModeRequest(BaseModel):
    default_app_mode: DefaultAppMode


class ChatBackgroundRequest(BaseModel):
    chat_background: str | None


class VoiceSettingsUpdateRequest(BaseModel):
    """None keeps the saved value. Serialization aliases name the
    `UserPreferences` columns."""

    auto_send: bool | None = Field(default=None, serialization_alias="voice_auto_send")
    auto_playback: bool | None = Field(
        default=None, serialization_alias="voice_auto_playback"
    )
    playback_speed: float | None = Field(
        default=None, ge=0.5, le=2.0, serialization_alias="voice_playback_speed"
    )


MAX_PREFERRED_NAME_LENGTH = 100


class PersonalizationUpdateRequest(BaseModel):
    """None keeps the saved value. Serialization aliases name the `User` and
    `UserPreferences` columns."""

    name: str | None = Field(default=None, serialization_alias="personal_name")
    # An empty string clears the preferred name.
    preferred_name: str | None = Field(
        default=None, max_length=MAX_PREFERRED_NAME_LENGTH
    )
    role: str | None = Field(default=None, serialization_alias="personal_role")
    use_memories: bool | None = None
    enable_memory_tool: bool | None = None
    search_past_chats: bool | None = None
    user_preferences: str | None = Field(
        default=None, max_length=500, serialization_alias="instructions"
    )


class UserProfileImageResponse(BaseModel):
    profile_image_file_id: str


class SlackBotCreationRequest(BaseModel):
    name: str
    enabled: bool

    bot_token: str
    app_token: str
    user_token: str | None = None


class SlackBotTokens(BaseModel):
    bot_token: str
    app_token: str
    user_token: str | None = None
    model_config = ConfigDict(frozen=True)


# TODO No longer in use, remove later
class SlackBotResponseType(str, Enum):
    QUOTES = "quotes"
    CITATIONS = "citations"


class SlackChannelConfigCreationRequest(BaseModel):
    slack_bot_id: int
    # currently, a persona is created for each Slack channel config
    # in the future, `document_sets` will probably be replaced
    # by an optional `PersonaSnapshot` object. Keeping it like this
    # for now for simplicity / speed of development
    document_sets: list[int] | None = None

    # NOTE: only one of `document_sets` / `persona_id` should be set
    persona_id: int | None = None

    channel_name: str
    respond_tag_only: bool = False
    respond_to_bots: bool = False
    is_ephemeral: bool = False
    show_continue_in_web_ui: bool = False
    enable_auto_filters: bool = False
    # If no team members, assume respond in the channel to everyone
    respond_member_group_list: list[str] = Field(default_factory=list)
    answer_filters: list[AllowedAnswerFilters] = Field(default_factory=list)
    # list of user emails
    follow_up_tags: list[str] | None = None
    response_type: SlackBotResponseType
    # XXX this is going away soon
    standard_answer_categories: list[int] = Field(default_factory=list)
    disabled: bool = False

    @field_validator("answer_filters", mode="before")
    @classmethod
    def validate_filters(cls, value: list[str]) -> list[str]:
        if any(test not in VALID_SLACK_FILTERS for test in value):
            raise ValueError(
                f"Slack Answer filters must be one of {VALID_SLACK_FILTERS}"
            )
        return value

    @model_validator(mode="after")
    def validate_document_sets_and_persona_id(
        self,
    ) -> "SlackChannelConfigCreationRequest":
        if self.document_sets and self.persona_id:
            raise ValueError("Only one of `document_sets` / `persona_id` should be set")

        return self


class SlackChannelConfig(BaseModel):
    slack_bot_id: int
    id: int
    persona: PersonaSnapshot | None
    channel_config: ChannelConfig
    # XXX this is going away soon
    standard_answer_categories: list["StandardAnswerCategory"]
    enable_auto_filters: bool
    is_default: bool

    @classmethod
    def from_model(
        cls, slack_channel_config_model: SlackChannelConfigModel
    ) -> "SlackChannelConfig":
        return cls(
            id=slack_channel_config_model.id,
            slack_bot_id=slack_channel_config_model.slack_bot_id,
            persona=(
                FullPersonaSnapshot.from_model(
                    slack_channel_config_model.persona, allow_deleted=True
                )
                if slack_channel_config_model.persona
                else None
            ),
            channel_config=slack_channel_config_model.channel_config,
            # XXX this is going away soon
            standard_answer_categories=[
                StandardAnswerCategory.from_model(standard_answer_category_model)
                for standard_answer_category_model in slack_channel_config_model.standard_answer_categories
            ],
            enable_auto_filters=slack_channel_config_model.enable_auto_filters,
            is_default=slack_channel_config_model.is_default,
        )


class SlackBot(BaseModel):
    """
    This model is identical to the SlackAppModel, but it contains
    a `configs_count` field to make it easier to fetch the number
    of SlackChannelConfigs associated with a SlackBot.
    """

    id: int
    name: str
    enabled: bool
    configs_count: int

    bot_token: str
    app_token: str
    user_token: str | None = None

    @classmethod
    def from_model(cls, slack_bot_model: SlackAppModel) -> "SlackBot":
        return cls(
            id=slack_bot_model.id,
            name=slack_bot_model.name,
            enabled=slack_bot_model.enabled,
            configs_count=len(slack_bot_model.slack_channel_configs),
            bot_token=(
                slack_bot_model.bot_token.get_value(apply_mask=True)
                if slack_bot_model.bot_token
                else ""
            ),
            app_token=(
                slack_bot_model.app_token.get_value(apply_mask=True)
                if slack_bot_model.app_token
                else ""
            ),
            user_token=(
                slack_bot_model.user_token.get_value(apply_mask=True)
                if slack_bot_model.user_token
                else None
            ),
        )


class FullModelVersionResponse(BaseModel):
    current_settings: SavedSearchSettings
    secondary_settings: SavedSearchSettings | None


class AllUsersResponse(BaseModel):
    accepted: list[FullUserSnapshot]
    invited: list[InvitedUserSnapshot]
    slack_users: list[FullUserSnapshot]
    accepted_pages: int
    invited_pages: int
    slack_users_pages: int


class SlackChannel(BaseModel):
    id: str
    name: str


"""
Standard Answer Models

ee only, but needs to be here since it's imported by non-ee models.
"""


class StandardAnswerCategoryCreationRequest(BaseModel):
    name: str


class StandardAnswerCategory(BaseModel):
    id: int
    name: str

    @classmethod
    def from_model(
        cls, standard_answer_category: StandardAnswerCategoryModel
    ) -> "StandardAnswerCategory":
        return cls(
            id=standard_answer_category.id,
            name=standard_answer_category.name,
        )


class StandardAnswer(BaseModel):
    id: int
    keyword: str
    answer: str
    categories: list[StandardAnswerCategory]
    match_regex: bool
    match_any_keywords: bool

    @classmethod
    def from_model(cls, standard_answer_model: StandardAnswerModel) -> "StandardAnswer":
        return cls(
            id=standard_answer_model.id,
            keyword=standard_answer_model.keyword,
            answer=standard_answer_model.answer,
            match_regex=standard_answer_model.match_regex,
            match_any_keywords=standard_answer_model.match_any_keywords,
            categories=[
                StandardAnswerCategory.from_model(standard_answer_category_model)
                for standard_answer_category_model in standard_answer_model.categories
            ],
        )


class StandardAnswerCreationRequest(BaseModel):
    keyword: str
    answer: str
    categories: list[int]
    match_regex: bool
    match_any_keywords: bool

    @field_validator("categories", mode="before")
    @classmethod
    def validate_categories(cls, value: list[int]) -> list[int]:
        if len(value) < 1:
            raise ValueError(
                "At least one category must be attached to a standard answer"
            )
        return value

    @model_validator(mode="after")
    def validate_only_match_any_if_not_regex(self) -> Any:
        if self.match_regex and self.match_any_keywords:
            raise ValueError(
                "Can only match any keywords in keyword mode, not regex mode"
            )

        return self

    @model_validator(mode="after")
    def validate_keyword_if_regex(self) -> Any:
        if not self.match_regex:
            # no validation for keywords
            return self

        try:
            re.compile(self.keyword)
            return self
        except re.error as err:
            if isinstance(err.pattern, bytes):
                raise ValueError(
                    f'invalid regex pattern r"{err.pattern.decode()}" in `keyword`: {err.msg}'
                )
            else:
                pattern = f'r"{err.pattern}"' if err.pattern is not None else ""
                raise ValueError(
                    " ".join(
                        ["invalid regex pattern", pattern, f"in `keyword`: {err.msg}"]
                    )
                )


class ContainerVersions(BaseModel):
    onyx: str
    relational_db: str
    index: str
    nginx: str


class AllVersions(BaseModel):
    stable: ContainerVersions
    dev: ContainerVersions
    migration: ContainerVersions


class UnstructuredApiKeyRequest(BaseModel):
    unstructured_api_key: str = Field(min_length=1, pattern=r"\S")


class ReindexProgress(ReindexProgressCounts):
    """Port progress, and whether the port re-embeds chunks or copies their
    stored vectors."""

    reembeds: bool


class CCPairIdsBackfillStatus(BaseModel):
    """Progress of the backfill that sets cc_pair_ids on the chunks of the
    current index, and the search access mode that the backfill gates.
    Document counts are current counts, so they can move while the backfill
    runs. They are None when the backfill has not started or is complete."""

    index_name: str
    started: bool
    completed: bool
    # None when the stored progress has no snapshot (stored before it existed).
    total_cc_pairs: int | None
    pending_cc_pairs: int | None
    total_documents: int | None
    completed_documents: int | None
    remaining_documents: int | None
    current_cc_pair_name: str | None
    access_mode: CCPairAccessMode
    filter_enabled: bool
    enforce_requested: bool
    # False in multi-tenant deployments, where operators own the mode.
    mode_editable: bool


class CCPairAccessModeUpdateRequest(BaseModel):
    mode: CCPairAccessMode


class VectorQuantizationLevelSupport(BaseModel):
    """Whether the OpenSearch cluster can index one vector quantization level."""

    vector_quantization: VectorQuantization
    supported: bool
    # "major.minor" of the oldest OpenSearch that can index this level, or None
    # when any version can.
    min_opensearch_version: str | None


class VectorQuantizationSupport(BaseModel):
    """The cluster's OpenSearch version and the quantization levels it supports.
    A null version means the cluster does not report one, so nothing is
    restricted."""

    opensearch_version: str | None
    levels: list[VectorQuantizationLevelSupport]
