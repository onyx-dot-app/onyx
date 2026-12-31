from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    Row,
    Select,
    String,
    and_,
    cast,
    delete,
    exists,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from onyx.configs.constants import NotificationType
from onyx.db.chat import (
    get_chat_artifact_file,
    select_hosted_pages,
)
from onyx.db.hierarchy import escape_like_pattern
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    ChatSession,
    HostedPage,
    Notification,
)
from onyx.db.notification import (
    create_notification,
    delete_notifications_by_data_value,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.query_and_chat.models import (
    AdminHostedPage,
    HostedPageSearchResult,
)
from onyx.server.settings.store import load_hosted_pages_enabled
from onyx.tools.tool_implementations.sandbox.models import (
    PublishedFileView,
    artifact_extension,
)

# The page route reads a page's HTML into memory and returns it in one JSON body.
HOSTED_PAGE_MAX_BYTES = 5 * 1024 * 1024
_HTML_EXTENSIONS = frozenset({"html", "htm"})
# How long before an unused page is deleted its owner is warned.
HOSTED_PAGE_EXPIRY_WARNING = timedelta(days=7)
# A warning that is this much older than its week lapses, and the page is
# warned again: no run deleted the page in time (the workers were down, the
# tenant was paused, or the delete failed), so its owner gets a new week.
_WARNING_GRACE = timedelta(days=2)
# An open is recorded at most this often, so that reading a page rarely
# writes. It is far shorter than the shortest time before a warning, a day.
_OPEN_RECORD_INTERVAL = timedelta(hours=1)
# How many versions of a hosted page Onyx keeps, counted from the newest.
HOSTED_PAGE_KEPT_VERSIONS = 20


def require_hosted_pages() -> None:
    if not load_hosted_pages_enabled():
        raise OnyxError(
            OnyxErrorCode.FEATURE_DISABLED, "Published artifacts are turned off."
        )


def get_own_page_file(
    db_session: Session, artifact_id: UUID, user_id: UUID
) -> PublishedFileView:
    """The newest version of the artifact `artifact_id` of the user's own
    chat. NOT_FOUND for any other artifact, so callers cannot probe for
    artifacts of others."""
    found = get_chat_artifact_file(db_session, artifact_id, None)
    if found is None or found[0].user_id != user_id:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Artifact not found")
    return found[1]


def check_page_size(file: PublishedFileView) -> None:
    if file.size > HOSTED_PAGE_MAX_BYTES:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"An artifact can have at most {HOSTED_PAGE_MAX_BYTES >> 20} MiB.",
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
            OnyxErrorCode.INVALID_INPUT,
            "Only a file of this chat can be published here.",
        )
    if artifact_extension(file.name) not in _HTML_EXTENSIONS:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Only an HTML file can be a published artifact.",
        )
    check_page_size(file)
    db_session.execute(
        insert(HostedPage).values(artifact_id=artifact_id).on_conflict_do_nothing()
    )
    return file


def withdraw_expiry_warning__no_commit(db_session: Session, artifact_id: UUID) -> None:
    """Removes the notification that the page will be deleted."""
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
    withdraw_expiry_warning__no_commit(db_session, artifact_id)


def is_hosted_page(db_session: Session, artifact_id: UUID) -> bool:
    return db_session.get(HostedPage, artifact_id) is not None


def lock_hosted_page__no_commit(db_session: Session, artifact_id: UUID) -> bool:
    """Whether the artifact is a hosted page. The page's row stays locked
    until the transaction ends, so a stop of the hosting waits."""
    return (
        db_session.scalar(
            select(HostedPage.artifact_id)
            .where(HostedPage.artifact_id == artifact_id)
            .with_for_update()
        )
        is not None
    )


def lock_hosted_page_for_delete__no_commit(
    db_session: Session, artifact_id: UUID
) -> bool:
    """Whether the artifact is a hosted page, for a delete of the page in
    this transaction. It locks the page's row, so a stop of the hosting
    waits, and removes the page's expiry warning."""
    if not lock_hosted_page__no_commit(db_session, artifact_id):
        return False
    withdraw_expiry_warning__no_commit(db_session, artifact_id)
    return True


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
        withdraw_expiry_warning__no_commit(db_session, artifact_id)


def _last_use() -> ColumnElement[datetime]:
    return func.coalesce(HostedPage.last_opened_at, HostedPage.created_at)


def _owner_can_open() -> ColumnElement[bool]:
    return exists().where(
        ChatArtifact.id == HostedPage.artifact_id,
        ChatSession.id == ChatArtifact.chat_session_id,
        ChatSession.deleted.is_(False),
        ChatSession.user_id.is_not(None),
    )


def _is_warning_of_page() -> ColumnElement[bool]:
    return and_(
        Notification.notif_type == NotificationType.HOSTED_PAGE_EXPIRING,
        Notification.additional_data["artifact_id"].astext
        == cast(HostedPage.artifact_id, String),
    )


def _withdraw_ended_expiry_warnings__no_commit(db_session: Session) -> None:
    """Removes each notification of a page that has no warning now: the
    warning ended, or the page is gone, whatever deleted it."""
    db_session.execute(
        delete(Notification).where(
            Notification.notif_type == NotificationType.HOSTED_PAGE_EXPIRING,
            ~exists().where(
                _is_warning_of_page(), HostedPage.expiry_warned_at.is_not(None)
            ),
        )
    )


def warn_unused_hosted_pages__no_commit(
    db_session: Session, *, unused_since: datetime, now: datetime, limit: int
) -> list[UUID]:
    """Starts the warning week of the pages that nobody has opened since
    `unused_since`, longest unused first, and returns them for the caller to
    notify their owners. It leaves out a page that its owner cannot open."""
    # First it ends each warning that lapsed, and each warning of a page that
    # is no longer due (a longer period) or that its owner cannot open now.
    db_session.execute(
        update(HostedPage)
        .where(
            or_(
                HostedPage.expiry_warned_at
                < now - HOSTED_PAGE_EXPIRY_WARNING - _WARNING_GRACE,
                and_(
                    HostedPage.expiry_warned_at.is_not(None),
                    or_(_last_use() >= unused_since, ~_owner_can_open()),
                ),
            )
        )
        .values(expiry_warned_at=None)
    )
    _withdraw_ended_expiry_warnings__no_commit(db_session)
    # The row lock makes an open that runs at the same time either come
    # first, so the page is not due, or come after and clear the warning.
    due = (
        select(HostedPage.artifact_id)
        .where(
            HostedPage.expiry_warned_at.is_(None),
            _last_use() < unused_since,
            _owner_can_open(),
        )
        .order_by(_last_use())
        .limit(limit)
        .with_for_update(skip_locked=True, of=HostedPage)
    )
    return list(
        db_session.scalars(
            update(HostedPage)
            .where(HostedPage.artifact_id.in_(due))
            .values(expiry_warned_at=now)
            .returning(HostedPage.artifact_id)
        )
    )


def notify_page_owner__no_commit(db_session: Session, artifact_id: UUID) -> bool:
    """Tells the page's owner that the page will be deleted in a week. False
    for a page that has no owner to tell or no version to name."""
    found = get_chat_artifact_file(db_session, artifact_id, None)
    if found is None:
        return False
    chat, file = found
    if chat.user_id is None:
        return False
    create_notification(
        user_id=chat.user_id,
        notif_type=NotificationType.HOSTED_PAGE_EXPIRING,
        db_session=db_session,
        title=f'Your artifact "{file.title or file.name}" will be deleted',
        description=(
            "Nobody has opened it for a while. Open the artifact within 7 days to "
            "keep it and its file."
        ),
        additional_data={
            "artifact_id": str(artifact_id),
            "link": f"/artifacts/{artifact_id}",
        },
        autocommit=False,
    )
    return True


def end_all_expiry_warnings__no_commit(db_session: Session) -> None:
    """Ends every warning week, for the time in which nobody can open a
    page."""
    db_session.execute(
        update(HostedPage)
        .where(HostedPage.expiry_warned_at.is_not(None))
        .values(expiry_warned_at=None)
    )
    _withdraw_ended_expiry_warnings__no_commit(db_session)


def _due_for_delete(unused_since: datetime, now: datetime) -> ColumnElement[bool]:
    # The notification is the proof that the owner got the warning.
    return and_(
        HostedPage.expiry_warned_at < now - HOSTED_PAGE_EXPIRY_WARNING,
        _last_use() < unused_since,
        _owner_can_open(),
        exists().where(_is_warning_of_page()),
    )


def get_hosted_pages_to_delete(
    db_session: Session, *, unused_since: datetime, now: datetime, limit: int
) -> list[UUID]:
    """The pages that nobody has opened since `unused_since`, whose owner
    got the warning and can open the page, and whose warning week has ended,
    earliest warning first."""
    return list(
        db_session.scalars(
            select(HostedPage.artifact_id)
            .where(_due_for_delete(unused_since, now))
            .order_by(HostedPage.expiry_warned_at)
            .limit(limit)
        )
    )


def lock_hosted_page_due_for_delete(
    db_session: Session, artifact_id: UUID, *, unused_since: datetime, now: datetime
) -> bool:
    """Whether the page is due for delete. The row of a due page stays locked
    until the transaction ends. An open or a stop of the hosting that came
    first makes the page not due, and one that comes after waits."""
    return (
        db_session.scalar(
            select(HostedPage.artifact_id)
            .where(
                HostedPage.artifact_id == artifact_id,
                _due_for_delete(unused_since, now),
            )
            .with_for_update(of=HostedPage)
        )
        is not None
    )


def get_old_page_version_files(db_session: Session, limit: int) -> list[str]:
    """The files of the versions of hosted pages that are older than their
    page's newest HOSTED_PAGE_KEPT_VERSIONS, page by page and oldest first."""
    ranked = (
        select(
            ChatArtifactVersion.file_id,
            ChatArtifactVersion.artifact_id,
            ChatArtifactVersion.version,
            func.row_number()
            .over(
                partition_by=ChatArtifactVersion.artifact_id,
                order_by=ChatArtifactVersion.version.desc(),
            )
            .label("newest_rank"),
        )
        .join(HostedPage, HostedPage.artifact_id == ChatArtifactVersion.artifact_id)
        .subquery()
    )
    return list(
        db_session.scalars(
            select(ranked.c.file_id)
            .where(ranked.c.newest_rank > HOSTED_PAGE_KEPT_VERSIONS)
            .order_by(ranked.c.artifact_id, ranked.c.version)
            .limit(limit)
        )
    )


def _listed_rows(
    db_session: Session, pages: Select, offset: int, limit: int
) -> tuple[Sequence[Row], int]:
    """The rows of `pages` (`select_hosted_pages`) from `offset`, latest
    change first, and how many rows `pages` has."""
    total = db_session.scalar(select(func.count()).select_from(pages.subquery()))
    rows = db_session.execute(
        pages.order_by(ChatArtifact.updated_at.desc(), ChatArtifact.id)
        .offset(offset)
        .limit(limit)
    ).all()
    return rows, total or 0


def _admin_hosted_pages(rows: Sequence[Row]) -> list[AdminHostedPage]:
    return [
        AdminHostedPage(
            artifact_id=row.id,
            name=row.name,
            title=row.title,
            version=row.version,
            owner_email=row.email,
            updated_at=row.updated_at,
            hosted_at=row.hosted_at,
            last_opened_at=row.last_opened_at,
            published_at=row.published_at,
        )
        for row in rows
    ]


def list_hosted_pages(
    db_session: Session, *, offset: int, limit: int
) -> tuple[list[AdminHostedPage], int]:
    """The hosted pages of every user (`select_hosted_pages`),
    latest change first, and how many there are. The caller checks
    that the user is an admin."""
    rows, total = _listed_rows(db_session, select_hosted_pages(), offset, limit)
    return _admin_hosted_pages(rows), total


def get_listed_hosted_page(
    db_session: Session, artifact_id: UUID
) -> AdminHostedPage | None:
    """The hosted page `artifact_id` as the admin's list has it, or None for
    an artifact that the list does not have."""
    row = db_session.execute(
        select_hosted_pages().where(ChatArtifact.id == artifact_id)
    ).one_or_none()
    return None if row is None else _admin_hosted_pages([row])[0]


def _user_can_open(user_id: UUID) -> ColumnElement[bool]:
    """The user can open the hosted page, for the ChatArtifact row of a
    statement over hosted pages: the user's own. It does not read the
    setting."""
    return ChatArtifact.user_id == user_id


def select_searched_hosted_pages(user_id: UUID, query: str | None) -> Select:
    """The hosted pages (`select_hosted_pages`) that the user's search finds.
    `query` matches a part of the title or of the file name in any case, and
    no query matches every page."""
    pages = select_hosted_pages().where(_user_can_open(user_id))
    if not query or not query.strip():
        return pages
    pattern = f"%{escape_like_pattern(query.strip())}%"
    columns = pages.selected_columns
    return pages.where(
        or_(
            columns.title.ilike(pattern, escape="\\"),
            columns.name.ilike(pattern, escape="\\"),
        )
    )


def search_hosted_pages(
    db_session: Session, user_id: UUID, *, query: str | None, offset: int, limit: int
) -> tuple[list[HostedPageSearchResult], bool]:
    """The hosted pages that the user's search finds, latest change first, and
    whether more of them come after these."""
    rows, total = _listed_rows(
        db_session, select_searched_hosted_pages(user_id, query), offset, limit
    )
    pages = [
        HostedPageSearchResult(
            artifact_id=row.id,
            title=row.title or row.name,
            name=row.name,
            published_at=row.published_at,
        )
        for row in rows
    ]
    return pages, offset + len(rows) < total
