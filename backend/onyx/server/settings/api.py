from typing import cast

from fastapi import APIRouter, Depends
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from onyx import __version__ as onyx_version
from onyx.auth.permissions import require_permission
from onyx.auth.users import is_user_admin
from onyx.configs.app_configs import (
    DEFAULT_USER_FILE_MAX_UPLOAD_SIZE_MB,
    DISABLE_VECTOR_DB,
    HIDE_ONYX_BRANDING,
    MAX_ALLOWED_UPLOAD_SIZE_MB,
    POSTHOG_API_KEY,
    POSTHOG_HOST,
)
from onyx.configs.constants import KV_REINDEX_KEY, NotificationType
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import Permission
from onyx.db.llm import (
    mark_model_configuration_visible,
    require_router_model_configuration,
)
from onyx.db.models import User
from onyx.db.notification import (
    dismiss_all_notifications,
    get_notifications,
    update_notification_last_shown,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.key_value_store.factory import get_kv_store
from onyx.key_value_store.interface import KvKeyNotFoundError
from onyx.microvm.configs import HARNESS_SANDBOX_ENABLED
from onyx.oauth_provider.config import OAUTH_PROVIDER_SETTINGS
from onyx.server.features.build.utils import (
    is_craft_available_for_deployment,
    is_craft_enabled_for_user,
    is_craft_locked_by_tier,
)
from onyx.server.features.notifications.models import NotificationResponse
from onyx.server.features.onyx_plugin.export import PLUGIN_DIR
from onyx.server.manage.llm.provider_cache import invalidate_provider_listing_cache
from onyx.server.playground import (
    PLAYGROUND_RESTRICTED_MESSAGE,
    PlaygroundRestrictedFeature,
    is_restricted_in_playground,
    playground_restrictions,
)
from onyx.server.settings.build_info import get_build_info
from onyx.server.settings.models import (
    DEFAULT_FILE_TOKEN_COUNT_THRESHOLD_K_NO_VECTOR_DB,
    DEFAULT_FILE_TOKEN_COUNT_THRESHOLD_K_VECTOR_DB,
    Settings,
    Tier,
    UserSettings,
)
from onyx.server.settings.store import (
    load_settings,
    settings_write_lock,
    store_settings,
)
from onyx.server.settings.tier_order import get_current_tier, tier_at_least
from onyx.utils.audit import (
    AuditAction,
    AuditOutcome,
    actor_from_user,
    emit_audit_event,
)
from onyx.utils.logger import setup_logger
from onyx.utils.platform_utils import is_running_in_container
from onyx.utils.variable_functionality import (
    fetch_versioned_implementation_with_fallback,
    global_version,
)
from shared_configs.configs import IS_PLAYGROUND, MULTI_TENANT

logger = setup_logger()

admin_router = APIRouter(prefix="/admin/settings")
basic_router = APIRouter(prefix="/settings")


@admin_router.patch("")
def admin_patch_settings(
    settings: Settings,
    current_user: User = Depends(
        require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)
    ),
    db_session: Session = Depends(get_session),
) -> Settings:
    current_tier = get_current_tier()

    # Serialize the read-modify-write so two concurrent partial patches cannot
    # each merge onto a stale snapshot and drop the other's field.
    with settings_write_lock():
        # Fail closed: a settings-read error must not fall back to defaults and
        # silently disable an access-control field like invite_only_enabled.
        existing = load_settings(raise_on_error=True)
        # Merge only the fields the caller sent so omitted fields keep their
        # stored value. Access-control fields rely on this: a partial write
        # must not silently reset them to pydantic defaults.
        merged = existing.model_copy(
            update={
                field: getattr(settings, field)  # ods: ignore[getattr]
                for field in settings.model_fields_set
            }
        )

        if (
            merged.user_file_max_upload_size_mb is not None
            and merged.user_file_max_upload_size_mb > 0
            and merged.user_file_max_upload_size_mb > MAX_ALLOWED_UPLOAD_SIZE_MB
        ):
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                f"File upload size limit cannot exceed {MAX_ALLOWED_UPLOAD_SIZE_MB} MB",
            )

        # A restricted switch reads as off from load_settings, so any True here
        # is an attempt to turn it on. Checked before the tier gates, so the
        # playground answers with its own code whatever the tier.
        if (
            is_restricted_in_playground(PlaygroundRestrictedFeature.ANONYMOUS_ACCESS)
            and merged.anonymous_user_enabled
        ):
            raise OnyxError(
                OnyxErrorCode.PLAYGROUND_RESTRICTED,
                "Anonymous access is off on the playground. "
                + PLAYGROUND_RESTRICTED_MESSAGE,
            )
        if (
            is_restricted_in_playground(PlaygroundRestrictedFeature.LLM_GATEWAY)
            and merged.llm_gateway_enabled
        ):
            raise OnyxError(
                OnyxErrorCode.PLAYGROUND_RESTRICTED,
                "The LLM gateway is off on the playground. "
                + PLAYGROUND_RESTRICTED_MESSAGE,
            )

        # Search Mode is Business+, Chat Retention is Enterprise-only. Same error
        # code (FEATURE_NOT_AVAILABLE / 402) the tier_gate middleware uses, so the
        # FE has one shape to handle for tier-rejected writes.
        if merged.search_ui_enabled != existing.search_ui_enabled and not tier_at_least(
            current_tier, Tier.BUSINESS
        ):
            raise OnyxError(
                OnyxErrorCode.FEATURE_NOT_AVAILABLE,
                "Search Mode requires the Business or Enterprise plan.",
            )
        if (
            merged.maximum_chat_retention_days != existing.maximum_chat_retention_days
            and not tier_at_least(current_tier, Tier.ENTERPRISE)
        ):
            raise OnyxError(
                OnyxErrorCode.FEATURE_NOT_AVAILABLE,
                "Chat history retention requires the Enterprise plan.",
            )
        # The LLM gateway is Business+; keep the write gate aligned with the
        # tier_gate middleware that rejects /api/gateway calls below it.
        if merged.llm_gateway_enabled != existing.llm_gateway_enabled and (
            not tier_at_least(current_tier, Tier.BUSINESS)
        ):
            raise OnyxError(
                OnyxErrorCode.FEATURE_NOT_AVAILABLE,
                "The LLM gateway requires the Business or Enterprise plan.",
            )

        routing_id = merged.model_routing_model_configuration_id
        if (
            "model_routing_model_configuration_id" in settings.model_fields_set
            and routing_id is not None
        ):
            routing_model = require_router_model_configuration(db_session, routing_id)
            # Hidden routers don't reach the picker's provider payload.
            if mark_model_configuration_visible(db_session, routing_model):
                invalidate_provider_listing_cache()

        store_settings(merged)

        if merged.craft_default_enabled != existing.craft_default_enabled:
            emit_audit_event(
                AuditAction.CRAFT_DEFAULT_CHANGE,
                AuditOutcome.SUCCESS,
                actor=actor_from_user(current_user),
                resource_type="settings",
                extra={"craft_default_enabled": merged.craft_default_enabled},
            )

        if merged.default_language != existing.default_language:
            emit_audit_event(
                AuditAction.DEFAULT_LANGUAGE_CHANGE,
                AuditOutcome.SUCCESS,
                actor=actor_from_user(current_user),
                resource_type="settings",
                extra={"default_language": merged.default_language.value},
            )

        if merged.llm_gateway_enabled != existing.llm_gateway_enabled:
            emit_audit_event(
                AuditAction.LLM_GATEWAY_ENABLED_CHANGE,
                AuditOutcome.SUCCESS,
                actor=actor_from_user(current_user),
                resource_type="settings",
                extra={"llm_gateway_enabled": merged.llm_gateway_enabled},
            )

        # Read back rather than returning `merged`, so the response matches what
        # the next GET reports: the store clamps some values and env vars
        # override others. Saves every caller a second round trip.
        return load_settings(raise_on_error=True)


def apply_license_status_to_settings(settings: Settings) -> Settings:
    """MIT version: no-op, returns settings unchanged."""
    return settings


@basic_router.get("")
def fetch_settings(
    user: User = Depends(
        require_permission(Permission.BASIC_ACCESS, allow_anonymous=True)
    ),
    db_session: Session = Depends(get_session),
) -> UserSettings:
    """Settings and notifications are stuffed into this single endpoint to reduce number of
    Postgres calls"""
    general_settings = load_settings()
    settings_notifications = get_settings_notifications(user, db_session)

    try:
        kv_store = get_kv_store()
        needs_reindexing = cast(bool, kv_store.load(KV_REINDEX_KEY))
    except KvKeyNotFoundError:
        needs_reindexing = False

    apply_fn = fetch_versioned_implementation_with_fallback(
        "onyx.server.settings.api",
        "apply_license_status_to_settings",
        apply_license_status_to_settings,
    )
    general_settings = apply_fn(general_settings)
    # The EE apply_fn resolves tier on every path. On CE the stored value is
    # client-writable, so it never counts.
    resolved_tier = (
        general_settings.tier if global_version.is_ee_version() else Tier.COMMUNITY
    )

    # Craft workspace instructions are visible to authenticated users (they
    # appear in sandbox AGENTS.md anyway) but not to anonymous visitors.
    if user is None:
        general_settings.craft_instructions = None

    # Check if Onyx Craft is enabled for this user (used for server-side
    # redirects). The deployment gate and already-loaded settings are shared.
    onyx_craft_available = is_craft_available_for_deployment(user) if user else False
    onyx_craft_enabled_for_user = (
        is_craft_enabled_for_user(
            user,
            deployment_available=onyx_craft_available,
            workspace_default=general_settings.craft_default_enabled,
        )
        if user
        else False
    )
    onyx_craft_requires_upgrade = (
        user is not None and not onyx_craft_available and is_craft_locked_by_tier(user)
    )

    # Dev/debug flag: tail-the-pod-logs button gated by an env var. Same
    # check happens on the SSE endpoint so flipping the env var off
    # immediately closes the surface, not just the UI.
    from onyx.server.features.build.configs import ENABLE_OPENCODE_DEBUGGING

    build_info = get_build_info()
    return UserSettings(
        **general_settings.model_dump(),
        oauth_provider_enabled=OAUTH_PROVIDER_SETTINGS is not None,
        # The exported plugin signs in through the OAuth provider.
        onyx_plugin_export_enabled=(
            OAUTH_PROVIDER_SETTINGS is not None and PLUGIN_DIR is not None
        ),
        onyx_mcp_url=(
            OAUTH_PROVIDER_SETTINGS.mcp_resource_url
            if OAUTH_PROVIDER_SETTINGS is not None
            else None
        ),
        notifications=settings_notifications,
        needs_reindexing=needs_reindexing,
        onyx_craft_enabled=onyx_craft_enabled_for_user,
        onyx_craft_available=onyx_craft_available,
        onyx_craft_requires_upgrade=onyx_craft_requires_upgrade,
        opencode_debugging_enabled=ENABLE_OPENCODE_DEBUGGING,
        vector_db_enabled=not DISABLE_VECTOR_DB,
        hide_onyx_branding=HIDE_ONYX_BRANDING
        and tier_at_least(resolved_tier, Tier.ENTERPRISE),
        # The browser routes refuse the anonymous user.
        chat_browser_available=HARNESS_SANDBOX_ENABLED
        and general_settings.browser_enabled
        and user is not None
        and not user.is_anonymous,
        hooks_enabled=not MULTI_TENANT,
        is_playground=IS_PLAYGROUND,
        playground_restrictions=playground_restrictions(),
        version=onyx_version,
        commit=build_info.commit,
        commit_date=build_info.commit_date,
        git_ref=build_info.ref,
        max_allowed_upload_size_mb=MAX_ALLOWED_UPLOAD_SIZE_MB,
        default_user_file_max_upload_size_mb=min(
            DEFAULT_USER_FILE_MAX_UPLOAD_SIZE_MB,
            MAX_ALLOWED_UPLOAD_SIZE_MB,
        ),
        default_file_token_count_threshold_k=(
            DEFAULT_FILE_TOKEN_COUNT_THRESHOLD_K_NO_VECTOR_DB
            if DISABLE_VECTOR_DB
            else DEFAULT_FILE_TOKEN_COUNT_THRESHOLD_K_VECTOR_DB
        ),
        is_containerized=is_running_in_container(),
        posthog_key=POSTHOG_API_KEY,
        posthog_host=POSTHOG_HOST,
    )


def get_settings_notifications(
    user: User, db_session: Session
) -> list[NotificationResponse]:
    """Get notifications for settings page, including product gating and reindex notifications"""
    # Check for product gating notification
    product_notif = get_notifications(
        user=None,
        notif_type=NotificationType.TRIAL_ENDS_TWO_DAYS,
        db_session=db_session,
    )
    notifications = (
        [NotificationResponse.model_validate(product_notif[0])] if product_notif else []
    )

    # Only show reindex notifications to admins
    if not is_user_admin(user):
        return notifications

    # Check if reindexing is needed
    kv_store = get_kv_store()
    try:
        needs_index = cast(bool, kv_store.load(KV_REINDEX_KEY))
        if not needs_index:
            dismiss_all_notifications(
                notif_type=NotificationType.REINDEX, db_session=db_session
            )
            return notifications
    except KvKeyNotFoundError:
        # If something goes wrong and the flag is gone, better to not start a reindexing
        # it's a heavyweight long running job and maybe this flag is cleaned up later
        logger.warning("Could not find reindex flag")
        return notifications

    try:
        # Need a transaction in order to prevent under-counting current notifications
        reindex_notifs = get_notifications(
            user=user, notif_type=NotificationType.REINDEX, db_session=db_session
        )

        if len(reindex_notifs) > 1:
            logger.error("User has multiple reindex notifications")
        elif not reindex_notifs:
            return notifications

        reindex_notif = reindex_notifs[0]
        update_notification_last_shown(
            notification=reindex_notif, db_session=db_session
        )

        db_session.commit()
        notifications.append(NotificationResponse.model_validate(reindex_notif))
        return notifications
    except SQLAlchemyError:
        logger.exception("Error while processing notifications")
        db_session.rollback()
        return notifications
