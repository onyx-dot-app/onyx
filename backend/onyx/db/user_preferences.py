import copy
from collections.abc import Sequence
from typing import Any, TypedDict, Unpack
from uuid import UUID

from sqlalchemy import Column, desc, inspect, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session
from sqlalchemy.sql.schema import ScalarElementColumnDefault

from onyx.configs.constants import ANONYMOUS_USER_UUID
from onyx.db.enums import (
    AccountType,
    DefaultAppMode,
    DefaultBrowser,
    InterfaceFont,
    MotionPreference,
    PopupDismissal,
    ResponseFont,
    ThemePreference,
)
from onyx.db.integration_connection import delete_connections_for_user__no_commit
from onyx.db.models import (
    AccessToken,
    Assistant__UserSpecificConfig,
    User,
    UserPreferences,
)
from onyx.db.users import (
    assign_user_to_default_groups__no_commit,
    is_limited_user,
    lock_user_row,
    release_personas_owned_by_user__no_commit,
    user_is_admin,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.models import ReasoningEffort
from onyx.server.manage.models import UserSpecificAssistantPreference
from onyx.utils.logger import setup_logger
from onyx.utils.variable_functionality import fetch_ee_implementation_or_noop

logger = setup_logger()


def deactivate_user__no_commit(user: User, db_session: Session) -> None:
    """The deprovisioning of a deactivation, for every deactivate path (the
    admin route and SCIM): mark the user inactive, release the personas they
    own, delete their personal index pairs and their integration
    connections. Locks the user row first and writes is_active=False before
    it lists anything, so a connect or sign-in that waits on the row then
    sees an inactive user (``lock_user_row``)."""
    lock_user_row(db_session, user.id)
    user.is_active = False
    db_session.flush()
    release_personas_owned_by_user__no_commit(db_session, user.id)
    # By user, not by connection: a pair may have lost its connection
    # already (SET NULL).
    fetch_ee_implementation_or_noop(
        "onyx.personal_index.connect", "on_user_deactivating__no_commit"
    )(db_session, user.id)
    delete_connections_for_user__no_commit(db_session, user.id)
    db_session.add(user)


def deactivate_user(
    user: User,
    db_session: Session,
) -> None:
    """Deactivate a user (``deactivate_user__no_commit``) and commit."""
    deactivate_user__no_commit(user, db_session)
    db_session.commit()


def activate_user(
    user: User,
    db_session: Session,
) -> None:
    """Activate a user by setting is_active to True.

    Also reconciles default-group membership — the user may have been
    created while inactive or deactivated before the backfill migration.
    """
    user.is_active = True
    # Take the row before the membership lock below, the order of a sign-up that
    # upgrades the user, so the two cannot deadlock.
    db_session.flush()
    # That reconciliation is for STANDARD users only. A service account's groups
    # are chosen at API-key creation, and is_limited_user won't exclude one that
    # holds the derived write:chat, so reactivating a chat-only key would drop it
    # into Basic and hand it the whole basic bundle.
    # assign_user_to_default_groups__no_commit itself skips ANONYMOUS/BOT/EXT_PERM.
    if not is_limited_user(user) and user.account_type != AccountType.SERVICE_ACCOUNT:
        assign_user_to_default_groups__no_commit(
            db_session, user, is_admin=user_is_admin(user)
        )
    db_session.add(user)
    db_session.commit()


def get_latest_access_token_for_user(
    user_id: UUID,
    db_session: Session,
) -> AccessToken | None:
    """Get the most recent access token for a user."""
    try:
        result = db_session.execute(
            select(AccessToken)
            .where(AccessToken.user_id == user_id)  # ty: ignore[invalid-argument-type]
            .order_by(desc(Column("created_at")))
            .limit(1)
        )
        return result.scalar_one_or_none()
    except Exception as e:
        logger.error("Error fetching AccessToken: %s", e)
        return None


class UserPreferenceValues(TypedDict, total=False):
    """Values to save to a user's `UserPreferences` row. A missing key keeps
    the saved value; None clears a nullable column."""

    default_model: str | None
    temperature_override_enabled: bool
    temperature_default: float | None
    reasoning_effort_default: ReasoningEffort | None
    auto_scroll: bool | None
    theme_preference: ThemePreference
    language: str | None
    chat_background: str | None
    theme_base_color: str | None
    theme_accent_color: str | None
    theme_contrast: int | None
    default_app_mode: DefaultAppMode
    default_browser: DefaultBrowser
    interface_font: InterfaceFont
    response_font: ResponseFont
    motion: MotionPreference
    popup_dismissal: PopupDismissal
    dynamic_conversations: bool
    use_memories: bool
    enable_memory_tool: bool
    search_past_chats: bool
    instructions: str | None
    chosen_assistants: list[int] | None
    visible_assistants: list[int]
    hidden_assistants: list[int]
    paste_as_tile: bool
    interrupt_on_send: bool
    voice_auto_send: bool
    voice_auto_playback: bool
    voice_playback_speed: float


def fetch_user_preferences(user: User, db_session: Session) -> UserPreferences:
    """The user's saved preferences. A user who has saved none gets an unsaved
    row that holds the column defaults. The shared anonymous account never
    saves preferences and never uses memories."""
    if not user.is_anonymous:
        saved = db_session.get(UserPreferences, user.id)
        if saved is not None:
            return saved
    defaults: dict[str, Any] = {
        column.key: copy.deepcopy(column.default.arg)
        for column in inspect(UserPreferences).columns
        if isinstance(column.default, ScalarElementColumnDefault)
    }
    if user.is_anonymous:
        defaults.update(
            use_memories=False, enable_memory_tool=False, search_past_chats=False
        )
    return UserPreferences(user_id=user.id, **defaults)


def upsert_user_preferences__no_commit(
    db_session: Session, user_id: UUID, **values: Unpack[UserPreferenceValues]
) -> None:
    """Save the given values. The first save creates the user's row; columns
    not given get their defaults. The shared anonymous account cannot save
    preferences."""
    if user_id == UUID(ANONYMOUS_USER_UUID):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS, "Sign in to save settings."
        )
    if not values:
        return
    db_session.execute(
        pg_insert(UserPreferences)
        .values(user_id=user_id, **values)
        .on_conflict_do_update(index_elements=[UserPreferences.user_id], set_=values)
    )


def get_all_user_assistant_specific_configs(
    user_id: UUID,
    db_session: Session,
) -> Sequence[Assistant__UserSpecificConfig]:
    """Get the full user assistant specific config for a specific assistant and user."""
    return db_session.scalars(
        select(Assistant__UserSpecificConfig).where(
            Assistant__UserSpecificConfig.user_id == user_id
        )
    ).all()


def update_assistant_preferences(
    assistant_id: int,
    user_id: UUID,
    new_assistant_preference: UserSpecificAssistantPreference,
    db_session: Session,
) -> None:
    result = db_session.execute(
        select(Assistant__UserSpecificConfig)
        .where(Assistant__UserSpecificConfig.assistant_id == assistant_id)
        .where(Assistant__UserSpecificConfig.user_id == user_id)
    )
    config = result.scalar_one_or_none()

    if config:
        if new_assistant_preference.disabled_tool_ids is not None:
            config.disabled_tool_ids = new_assistant_preference.disabled_tool_ids
        if new_assistant_preference.disabled_integration_ids is not None:
            config.disabled_integration_ids = (
                new_assistant_preference.disabled_integration_ids
            )
    else:
        config = Assistant__UserSpecificConfig(
            assistant_id=assistant_id,
            user_id=user_id,
            disabled_tool_ids=new_assistant_preference.disabled_tool_ids or [],
            disabled_integration_ids=(
                new_assistant_preference.disabled_integration_ids or []
            ),
        )
        db_session.add(config)

    db_session.commit()
