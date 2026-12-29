from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import ColumnElement, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from onyx.configs.constants import NotificationType
from onyx.db.chat import get_chat_artifact_file
from onyx.db.models import HostedPage
from onyx.db.notification import delete_notifications_by_data_value
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.tools.tool_implementations.sandbox.models import (
    PublishedFileView,
    artifact_extension,
)

# The page route reads a page's HTML into memory and returns it in one JSON body.
HOSTED_PAGE_MAX_BYTES = 5 * 1024 * 1024
_HTML_EXTENSIONS = frozenset({"html", "htm"})
# How long before an unused page is deleted its owner is warned.
HOSTED_PAGE_EXPIRY_WARNING = timedelta(days=7)
# An open is recorded at most this often, so that reading a page rarely writes.
_OPEN_RECORD_INTERVAL = timedelta(days=1)


def get_own_page_file(
    db_session: Session, artifact_id: UUID, user_id: UUID
) -> PublishedFileView:
    """The newest version of the artifact `artifact_id` of the user's own
    chat. NOT_FOUND for any other artifact, so callers cannot probe for
    artifacts of others."""
    found = get_chat_artifact_file(db_session, artifact_id, None)
    if found is None or found[0].user_id != user_id:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Page not found")
    return found[1]


def check_page_size(file: PublishedFileView) -> None:
    if file.size > HOSTED_PAGE_MAX_BYTES:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"A hosted page can have at most {HOSTED_PAGE_MAX_BYTES >> 20} MiB.",
        )


def host_own_chat_artifact__no_commit(
    db_session: Session, artifact_id: UUID, user_id: UUID, *, chat_id: UUID | None
) -> PublishedFileView:
    """Hosts the user's own artifact as a page and returns its newest
    version. With `chat_id`, only an artifact of that chat. A second call
    changes nothing. INVALID_INPUT for a file that is not HTML or is too
    large."""
    file = get_own_page_file(db_session, artifact_id, user_id)
    if chat_id is not None and file.chat_id != chat_id:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "Only a file of this chat can be hosted here."
        )
    if artifact_extension(file.name) not in _HTML_EXTENSIONS:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "Only an HTML file can be a hosted page."
        )
    check_page_size(file)
    db_session.execute(
        insert(HostedPage).values(artifact_id=artifact_id).on_conflict_do_nothing()
    )
    return file


def _withdraw_expiry_warning__no_commit(db_session: Session, artifact_id: UUID) -> None:
    """Removes the notification that the page will be deleted, which stops
    being true when its owner opens the page or stops hosting it."""
    delete_notifications_by_data_value(
        NotificationType.HOSTED_PAGE_EXPIRING,
        "artifact_id",
        str(artifact_id),
        db_session,
    )


def stop_hosting_chat_artifact__no_commit(
    db_session: Session, artifact_id: UUID
) -> None:
    db_session.execute(delete(HostedPage).where(HostedPage.artifact_id == artifact_id))
    _withdraw_expiry_warning__no_commit(db_session, artifact_id)


def is_hosted_page(db_session: Session, artifact_id: UUID) -> bool:
    return db_session.get(HostedPage, artifact_id) is not None


def record_page_open__no_commit(db_session: Session, artifact_id: UUID) -> None:
    """Records that a person opened the hosted page now, which also withdraws
    a warning that the page will be deleted. Writes nothing for a page with a
    recent record and no warning."""
    now = datetime.now(timezone.utc)
    recorded = db_session.scalar(
        update(HostedPage)
        .where(
            HostedPage.artifact_id == artifact_id,
            or_(
                HostedPage.last_opened_at.is_(None),
                HostedPage.last_opened_at < now - _OPEN_RECORD_INTERVAL,
                HostedPage.expiry_warned_at.is_not(None),
            ),
        )
        .values(last_opened_at=now, expiry_warned_at=None)
        .returning(HostedPage.artifact_id)
    )
    if recorded is not None:
        _withdraw_expiry_warning__no_commit(db_session, artifact_id)


def _last_use() -> ColumnElement[datetime]:
    return func.coalesce(HostedPage.last_opened_at, HostedPage.created_at)


def get_hosted_pages_to_warn(
    db_session: Session, *, unused_since: datetime, limit: int
) -> list[UUID]:
    """The pages that nobody has opened since `unused_since` and whose owner
    has no warning yet, longest unused first."""
    return list(
        db_session.scalars(
            select(HostedPage.artifact_id)
            .where(HostedPage.expiry_warned_at.is_(None), _last_use() < unused_since)
            .order_by(_last_use())
            .limit(limit)
        )
    )


def mark_hosted_page_warned__no_commit(
    db_session: Session, artifact_id: UUID, warned_at: datetime
) -> None:
    db_session.execute(
        update(HostedPage)
        .where(HostedPage.artifact_id == artifact_id)
        .values(expiry_warned_at=warned_at)
    )


def claim_unused_hosted_pages__no_commit(
    db_session: Session, *, unused_since: datetime, warned_before: datetime, limit: int
) -> list[UUID]:
    """Stops hosting the pages that nobody has opened since `unused_since` and
    whose owner was warned before `warned_before`, and returns them for the
    caller to delete. One statement, so a page that its owner opens meanwhile
    is either kept or already gone."""
    due = (
        select(HostedPage.artifact_id)
        .where(HostedPage.expiry_warned_at < warned_before, _last_use() < unused_since)
        .order_by(HostedPage.expiry_warned_at)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    return list(
        db_session.scalars(
            delete(HostedPage)
            .where(HostedPage.artifact_id.in_(due))
            .returning(HostedPage.artifact_id)
        )
    )
