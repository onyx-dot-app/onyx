from collections.abc import Callable
from uuid import UUID

from sqlalchemy.orm import Session

from onyx.configs.constants import NotificationType
from onyx.db.admin_banner import get_admin_banner
from onyx.db.enums import NotificationSeverity
from onyx.db.models import User
from onyx.db.notification import create_notification, get_notifications
from onyx.db.pinned_personas import has_used_or_pinned_agent

# The "what's new" modals, by feature id, each with the rule for who sees it.
# The web app holds their text and images (`web/src/lib/announcements/`). An id
# must not change after shipping: a new id shows the modal to everyone again.
PRODUCT_ANNOUNCEMENTS: dict[str, Callable[[Session, UUID], bool]] = {
    "agents_in_customize_v1": has_used_or_pinned_agent,
}


def ensure_product_announcements(user: User, db_session: Session) -> None:
    """Decide one time for each announcement whether the user sees it.

    The decision is made on the user's first visit after the upgrade, so it
    depends on what the user did before. A user outside the audience gets a
    dismissed row, and later use of the feature does not bring the modal."""
    decided = {
        (row.additional_data or {}).get("feature")
        for row in get_notifications(
            user, db_session, notif_type=NotificationType.PRODUCT_ANNOUNCEMENT
        )
    }
    for feature, in_audience in PRODUCT_ANNOUNCEMENTS.items():
        if feature in decided:
            continue
        create_notification(
            user_id=user.id,
            notif_type=NotificationType.PRODUCT_ANNOUNCEMENT,
            db_session=db_session,
            title=feature,
            additional_data={"feature": feature},
            refresh_existing=False,
            dismissed=not in_audience(db_session, user.id),
        )


def ensure_permissions_migration_notification(user: User, db_session: Session) -> None:
    # Feature id "permissions_migration_v1" must not change after shipping —
    # it is the dedup key on (user_id, notif_type, additional_data).
    create_notification(
        user_id=user.id,
        notif_type=NotificationType.FEATURE_ANNOUNCEMENT,
        db_session=db_session,
        title="Permissions are changing in Onyx",
        description="Roles are moving to group-based permissions. Click for details.",
        additional_data={
            "feature": "permissions_migration_v1",
            "link": "https://docs.onyx.app/admins/permissions/whats_changing",
        },
        refresh_existing=False,
    )


def ensure_system_announcement_notification(user: User, db_session: Session) -> None:
    """Materialize the admin-authored site-wide announcement as a per-user
    notification so it flows through the bell + banner queue with the normal
    per-user dismissal. Re-show on edit is driven by the admin API clearing the
    rows, so a repeat read within one banner just returns the existing row."""
    banner = get_admin_banner()
    if banner is None:
        return
    create_notification(
        user_id=user.id,
        notif_type=NotificationType.SYSTEM_ANNOUNCEMENT,
        db_session=db_session,
        title=banner.title,
        description=banner.content,
        # The stable empty object is this announcement's deduplication key.
        additional_data={},
        refresh_existing=False,
        severity=NotificationSeverity.WARNING,
    )
