from collections.abc import Collection, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import (
    ColumnElement,
    CompoundSelect,
    Row,
    Select,
    String,
    and_,
    case,
    cast,
    delete,
    exists,
    false,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import Insert, insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import KeyedColumnElement, SQLColumnExpression

from onyx.configs.constants import DEFAULT_PERSONA_ID, NotificationType
from onyx.db.chat import (
    append_copied_artifact_version,
    create_chat_session__no_commit,
    delete_chat_session,
    find_chat_artifact_file_messages,
    get_chat_artifact_file,
    move_chat_artifact__no_commit,
    save_chat_artifact,
    select_available_versions,
    select_hosted_pages,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import HostedPageRole, HostedPageShareRole
from onyx.db.hierarchy import escape_like_pattern
from onyx.db.hosted_page_request import (
    copy_page_requests__no_commit,
    delete_page_requests__no_commit,
    get_page_integration_names,
    list_page_requests,
)
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    ChatSession,
    HostedPage,
    HostedPage__User,
    HostedPage__UserGroup,
    HostedPageComment,
    Notification,
    User,
    User__PinnedHostedPage,
    User__UserGroup,
    UserGroup,
)
from onyx.db.notification import (
    create_notification,
    delete_notifications_by_data_value,
)
from onyx.db.utils import is_fk_violation
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.indexing.chat_artifact_index import delete_chat_artifacts_from_index
from onyx.server.query_and_chat.models import (
    AdminHostedPage,
    EditableHostedPage,
    HostedPageCommentList,
    HostedPageCommentView,
    HostedPageGroupShare,
    HostedPageSearchResult,
    HostedPageShares,
    HostedPageUserShare,
    HostedPageVersion,
    PinnedHostedPage,
    SharedHostedPage,
)
from onyx.server.settings.store import load_hosted_pages_enabled
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactAtPath,
    ArtifactNotFound,
    ArtifactVersionConflict,
    PublishedFileView,
    artifact_extension,
    published_path,
)
from onyx.utils.variable_functionality import fetch_versioned_implementation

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
# The roles that publish a version of a page.
_EDIT_ROLES = [role for role in HostedPageRole if role >= HostedPageRole.EDITOR]
# A limit on what one page stores. A few adds at the same time can pass it.
HOSTED_PAGE_MAX_COMMENTS = 5000
_COMMENT_PAGE_FOREIGN_KEY = "hosted_page_comment_artifact_id_fkey"
GROUP_SHARES_NEED_ENTERPRISE = (
    "Sharing an artifact with a group requires the Enterprise plan."
)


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
    """Ends the hosting and deletes the page's data requests, so a page that
    is hosted again has none until a person approves a new list."""
    # First the page's row: its delete waits for a publish of data requests
    # that holds the row, and the next delete then removes what it stored.
    db_session.execute(delete(HostedPage).where(HostedPage.artifact_id == artifact_id))
    delete_page_requests__no_commit(db_session, artifact_id)
    withdraw_expiry_warning__no_commit(db_session, artifact_id)


def is_hosted_page(db_session: Session, artifact_id: UUID) -> bool:
    return db_session.get(HostedPage, artifact_id) is not None


def page_has_shares(db_session: Session, artifact_id: UUID) -> bool:
    user_share = exists().where(HostedPage__User.artifact_id == artifact_id)
    group_share = exists().where(HostedPage__UserGroup.artifact_id == artifact_id)
    return bool(db_session.scalar(select(user_share | group_share)))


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


def lock_page_and_owner__no_commit(
    db_session: Session, artifact_id: UUID
) -> UUID | None:
    """The owner of the hosted page, or None for an artifact that is no page.
    It locks the artifact's row, then the page's, as a delete of the page
    does. Both stay locked until the transaction ends."""
    owner_id = db_session.scalar(
        select(ChatArtifact.user_id)
        .where(ChatArtifact.id == artifact_id)
        .with_for_update()
    )
    if owner_id is None or not lock_hosted_page__no_commit(db_session, artifact_id):
        return None
    return owner_id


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


def _listed_requests(
    db_session: Session, artifact_id: UUID, version: int
) -> dict[str, tuple[int | None, dict[str, JsonValue]]]:
    return {
        request.name: (request.integration_action_id, request.arguments)
        for request in list_page_requests(db_session, artifact_id, version)
    }


def notify_owner_of_changed_requests__no_commit(
    db_session: Session,
    artifact_id: UUID,
    publisher_id: UUID,
    old_version: int,
    new_version: int,
) -> bool:
    """Tells the page's owner that another user published `new_version` with
    other data requests than `old_version` has. False: the owner published
    it, or the requests are the same."""
    found = get_chat_artifact_file(db_session, artifact_id, None)
    if found is None:
        return False
    chat, file = found
    if chat.user_id is None or chat.user_id == publisher_id:
        return False
    if _listed_requests(db_session, artifact_id, old_version) == _listed_requests(
        db_session, artifact_id, new_version
    ):
        return False
    publisher = (
        get_page_publisher_email(db_session, artifact_id, new_version) or "An editor"
    )
    create_notification(
        user_id=chat.user_id,
        notif_type=NotificationType.HOSTED_PAGE_REQUESTS_CHANGED,
        db_session=db_session,
        title=f'The data requests of your artifact "{file.title or file.name}" changed',
        description=(
            f"{publisher} published version {new_version} with other data "
            "requests. Each person who opens the artifact is asked to allow "
            "them. Open the artifact to check it."
        ),
        additional_data={
            "artifact_id": str(artifact_id),
            "link": f"/artifacts/{artifact_id}",
            "version": new_version,
        },
        autocommit=False,
    )
    return True


def note_page_version_published(
    artifact_id: UUID, publisher_id: UUID, old_version: int, new_version: int
) -> None:
    """Runs after each publish of a page version, by the owner or an editor.
    `old_version` is the version that the publish named."""
    with get_session_with_current_tenant() as db_session:
        if notify_owner_of_changed_requests__no_commit(
            db_session, artifact_id, publisher_id, old_version, new_version
        ):
            db_session.commit()


def get_page_publisher_id(
    db_session: Session, artifact_id: UUID, version: int
) -> UUID | None:
    """The user who published `version` of the page. None for a version of
    an earlier release."""
    return db_session.scalar(
        select(ChatArtifactVersion.published_by).where(
            ChatArtifactVersion.artifact_id == artifact_id,
            ChatArtifactVersion.version == version,
        )
    )


def get_page_publisher_email(
    db_session: Session, artifact_id: UUID, version: int
) -> str | None:
    """The email of the user who published `version` of the page. None for a
    version of an earlier release and for a deleted account."""
    email: KeyedColumnElement[str] = User.__table__.c.email
    return db_session.scalar(
        select(email)
        .join(
            ChatArtifactVersion,
            ChatArtifactVersion.published_by == User.__table__.c.id,
        )
        .where(
            ChatArtifactVersion.artifact_id == artifact_id,
            ChatArtifactVersion.version == version,
        )
    )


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


def group_shares_apply() -> bool:
    """Community has no user groups, so a share with one gives no role.

    NOTE: EE version in ee.onyx.db.hosted_page."""
    return False


def _group_shares_apply() -> bool:
    # A license can go without the downgrade that removes the group shares.
    return fetch_versioned_implementation("onyx.db.hosted_page", "group_shares_apply")()


def _shared_roles(user_id: UUID) -> CompoundSelect:
    """One row for each share that gives the user a role on a page: the
    user's own shares, and the shares of the groups that the user is in."""
    group_shares = (
        select(HostedPage__UserGroup.artifact_id, HostedPage__UserGroup.role)
        .join(
            User__UserGroup,
            User__UserGroup.user_group_id == HostedPage__UserGroup.user_group_id,
        )
        .where(User__UserGroup.user_id == user_id)
    )
    if not _group_shares_apply():
        group_shares = group_shares.where(false())
    return (
        select(HostedPage__User.artifact_id, HostedPage__User.role)
        .where(HostedPage__User.user_id == user_id)
        .union_all(group_shares)
    )


def get_shared_page_ids(db_session: Session, user_id: UUID) -> list[UUID]:
    """The hosted pages that a share gives the user a role on now
    (`_shared_roles`). Empty while hosted pages are off."""
    if not load_hosted_pages_enabled():
        return []
    shared = _shared_roles(user_id).subquery()
    return list(db_session.scalars(select(shared.c.artifact_id).distinct()))


def get_hosted_page_role(
    db_session: Session, artifact_id: UUID, user: User
) -> HostedPageRole | None:
    """OWNER for the page's owner, else the highest role of the user's shares
    (`_shared_roles`), else None. Also None for a file that is not hosted, for
    a deleted chat and while hosted pages are off."""
    return _hosted_page_role(db_session, artifact_id, user.id)


def _open_page_owner_id(db_session: Session, artifact_id: UUID) -> UUID | None:
    """The owner of a hosted page that a role opens now. None for a file that
    is not hosted, for a deleted chat and while hosted pages are off."""
    if not load_hosted_pages_enabled():
        return None
    return db_session.scalar(
        select(ChatArtifact.user_id)
        .join(HostedPage, HostedPage.artifact_id == ChatArtifact.id)
        .join(ChatSession, ChatSession.id == ChatArtifact.chat_session_id)
        .where(ChatArtifact.id == artifact_id, ChatSession.deleted.is_(False))
    )


def hosted_page_opens(db_session: Session, artifact_id: UUID) -> bool:
    """Whether the artifact is a hosted page that a role opens now."""
    return _open_page_owner_id(db_session, artifact_id) is not None


def _hosted_page_role(
    db_session: Session, artifact_id: UUID, user_id: UUID
) -> HostedPageRole | None:
    owner_id = _open_page_owner_id(db_session, artifact_id)
    if owner_id is None:
        return None
    if owner_id == user_id:
        return HostedPageRole.OWNER
    shared = _shared_roles(user_id).subquery()
    return max(
        db_session.scalars(
            select(shared.c.role).where(shared.c.artifact_id == artifact_id)
        ),
        default=None,
    )


def user_can_edit_hosted_page(
    db_session: Session, artifact_id: UUID, user: User
) -> bool:
    """Whether `user` may publish a version of the hosted page and write its
    saved data: its owner or an editor. Every check of who may edit one page
    goes through here. False while hosted pages are off, as the role is."""
    return user_id_can_edit_hosted_page(db_session, artifact_id, user.id)


def user_id_can_edit_hosted_page(
    db_session: Session, artifact_id: UUID, user_id: UUID
) -> bool:
    """`user_can_edit_hosted_page` for a caller that has no User row."""
    role = _hosted_page_role(db_session, artifact_id, user_id)
    return role is not None and role in _EDIT_ROLES


def _user_can_edit(
    user_id: UUID | SQLColumnExpression[UUID], *, group_shares: bool
) -> ColumnElement[bool]:
    """`user_can_edit_hosted_page` for the ChatArtifact row of a statement
    over hosted pages, with the group shares or without them. It does not
    read the setting."""
    can_edit = [
        ChatArtifact.user_id == user_id,
        exists().where(
            HostedPage__User.artifact_id == ChatArtifact.id,
            HostedPage__User.user_id == user_id,
            HostedPage__User.role.in_(_EDIT_ROLES),
        ),
    ]
    if group_shares:
        can_edit.append(
            exists().where(
                HostedPage__UserGroup.artifact_id == ChatArtifact.id,
                HostedPage__UserGroup.role.in_(_EDIT_ROLES),
                User__UserGroup.user_group_id == HostedPage__UserGroup.user_group_id,
                User__UserGroup.user_id == user_id,
            )
        )
    return or_(*can_edit)


def select_editable_hosted_pages(user_id: UUID) -> Select:
    """`select_hosted_pages` for the pages that `user_can_edit_hosted_page`
    accepts while hosted pages are on. It does not read the setting. A change
    of who may edit a page changes both."""
    return select_hosted_pages().where(
        _user_can_edit(user_id, group_shares=_group_shares_apply())
    )


def select_pages_kept_by_automations(
    user_id: UUID | SQLColumnExpression[UUID],
) -> Select:
    """The pages that an automation of the user keeps: the editable pages,
    with each group share as its row has it, whatever the tier. A tier that
    reads wrong for a time must pause no automation, as nothing resumes one."""
    return select_hosted_pages().where(_user_can_edit(user_id, group_shares=True))


@contextmanager
def _missing_row_is_not_found(
    db_session: Session, missing: str, constraint: str | None = None
) -> Iterator[None]:
    """A savepoint for one write. A foreign key violation in it is NOT_FOUND
    with `missing`, only of `constraint` when one is given. The session
    stays usable."""
    try:
        with db_session.begin_nested():
            yield
    except IntegrityError as exc:
        if is_fk_violation(exc, constraint):
            raise OnyxError(OnyxErrorCode.NOT_FOUND, missing) from exc
        raise


def upsert_page_share__no_commit(
    db_session: Session, share: Insert, missing: str
) -> None:
    """Adds the share row of `share`, or changes the role of the row that is
    there. NOT_FOUND with `missing` for a row whose page, user or group does
    not exist."""
    with _missing_row_is_not_found(db_session, missing):
        db_session.execute(
            share.on_conflict_do_update(
                index_elements=list(share.table.primary_key),
                set_={"role": share.excluded.role},
            )
        )


def set_page_user_share__no_commit(
    db_session: Session, artifact_id: UUID, user_id: UUID, role: HostedPageShareRole
) -> None:
    """Shares the hosted page with the user as `role`, or changes the role
    of the user's share. The caller checks that the user is not the page's
    owner, who needs no share."""
    upsert_page_share__no_commit(
        db_session,
        insert(HostedPage__User).values(
            artifact_id=artifact_id, user_id=user_id, role=role
        ),
        "The artifact or the user does not exist.",
    )


def set_page_group_share__no_commit(
    db_session: Session,  # noqa: ARG001
    artifact_id: UUID,  # noqa: ARG001
    group_id: int,  # noqa: ARG001
    role: HostedPageShareRole,  # noqa: ARG001
    shared_by: User,  # noqa: ARG001
) -> None:
    """Community has no user groups, so a page cannot be shared with one.

    NOTE: EE version in ee.onyx.db.hosted_page."""
    raise OnyxError(OnyxErrorCode.FEATURE_NOT_AVAILABLE, GROUP_SHARES_NEED_ENTERPRISE)


def remove_page_user_share__no_commit(
    db_session: Session, artifact_id: UUID, user_id: UUID
) -> bool:
    """Whether the page had a share with the user, which is removed."""
    removed = db_session.scalar(
        delete(HostedPage__User)
        .where(
            HostedPage__User.artifact_id == artifact_id,
            HostedPage__User.user_id == user_id,
        )
        .returning(HostedPage__User.user_id)
    )
    return removed is not None


def remove_page_group_share__no_commit(
    db_session: Session, artifact_id: UUID, group_id: int
) -> bool:
    """Whether the page had a share with the group, which is removed."""
    removed = db_session.scalar(
        delete(HostedPage__UserGroup)
        .where(
            HostedPage__UserGroup.artifact_id == artifact_id,
            HostedPage__UserGroup.user_group_id == group_id,
        )
        .returning(HostedPage__UserGroup.user_group_id)
    )
    return removed is not None


def get_page_shares(
    db_session: Session, artifact_ids: Collection[UUID]
) -> dict[UUID, HostedPageShares]:
    """The shares of each page of `artifact_ids`: its users by email and its
    groups by name. It reads no group's members."""
    shares = {
        artifact_id: HostedPageShares(users=[], groups=[])
        for artifact_id in artifact_ids
    }
    if not shares:
        return shares
    email: KeyedColumnElement[str] = User.__table__.c.email
    for artifact_id, user_id, user_email, role in db_session.execute(
        select(
            HostedPage__User.artifact_id,
            HostedPage__User.user_id,
            email,
            HostedPage__User.role,
        )
        .join(User.__table__, User.__table__.c.id == HostedPage__User.user_id)
        .where(HostedPage__User.artifact_id.in_(list(shares)))
        .order_by(email)
    ):
        shares[artifact_id].users.append(
            HostedPageUserShare(user_id=user_id, email=user_email, role=role)
        )
    for artifact_id, group_id, name, role in db_session.execute(
        select(
            HostedPage__UserGroup.artifact_id,
            HostedPage__UserGroup.user_group_id,
            UserGroup.name,
            HostedPage__UserGroup.role,
        )
        .join(UserGroup, UserGroup.id == HostedPage__UserGroup.user_group_id)
        .where(HostedPage__UserGroup.artifact_id.in_(list(shares)))
        .order_by(UserGroup.name)
    ):
        shares[artifact_id].groups.append(
            HostedPageGroupShare(group_id=group_id, name=name, role=role)
        )
    return shares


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


def list_pages_shared_with_user(
    db_session: Session, user_id: UUID, *, offset: int, limit: int
) -> tuple[list[SharedHostedPage], int]:
    """The hosted pages of other users that are shared with the user
    (`select_hosted_pages`, `_shared_roles`), each with the highest role of
    the user's shares, latest change first, and how many there are."""
    shared = _shared_roles(user_id).subquery()
    rank = case({role: role.rank for role in HostedPageRole}, value=shared.c.role)
    highest = (
        select(shared.c.artifact_id, func.max(rank).label("rank"))
        .group_by(shared.c.artifact_id)
        .subquery()
    )
    rows, total = _listed_rows(
        db_session,
        select_hosted_pages()
        .add_columns(highest.c.rank)
        .join(highest, highest.c.artifact_id == ChatArtifact.id)
        .where(ChatArtifact.user_id != user_id),
        offset,
        limit,
    )
    roles = list(HostedPageRole)
    return [
        SharedHostedPage(
            artifact_id=row.id,
            name=row.name,
            title=row.title,
            owner_email=row.email,
            role=roles[row.rank],
            updated_at=row.updated_at,
        )
        for row in rows
    ], total


def list_pages_editable_by_user(
    db_session: Session, user_id: UUID, *, offset: int, limit: int
) -> tuple[list[EditableHostedPage], int]:
    """The hosted pages that the user can edit
    (`select_editable_hosted_pages`), their own and those of other users,
    latest change first, and how many there are."""
    rows, total = _listed_rows(
        db_session,
        select_editable_hosted_pages(user_id).add_columns(
            ChatArtifact.user_id.label("owner_id")
        ),
        offset,
        limit,
    )
    return [
        EditableHostedPage(
            artifact_id=row.id,
            name=row.name,
            title=row.title,
            owner_email=row.email,
            role=HostedPageRole.OWNER
            if row.owner_id == user_id
            else HostedPageRole.EDITOR,
        )
        for row in rows
    ], total


def pin_hosted_page__no_commit(
    db_session: Session, artifact_id: UUID, user_id: UUID
) -> None:
    """Pins the hosted page to the user's sidebar. A second call changes
    nothing. NOT_FOUND for a page that is gone. The caller checks that the
    user can open the page."""
    with _missing_row_is_not_found(db_session, "Artifact not found"):
        db_session.execute(
            insert(User__PinnedHostedPage)
            .values(user_id=user_id, artifact_id=artifact_id)
            .on_conflict_do_nothing()
        )


def unpin_hosted_page__no_commit(
    db_session: Session, artifact_id: UUID, user_id: UUID
) -> None:
    db_session.execute(
        delete(User__PinnedHostedPage).where(
            User__PinnedHostedPage.user_id == user_id,
            User__PinnedHostedPage.artifact_id == artifact_id,
        )
    )


def is_hosted_page_pinned(
    db_session: Session, artifact_id: UUID, user_id: UUID
) -> bool:
    return (
        db_session.scalar(
            select(User__PinnedHostedPage.artifact_id).where(
                User__PinnedHostedPage.user_id == user_id,
                User__PinnedHostedPage.artifact_id == artifact_id,
            )
        )
        is not None
    )


def list_pinned_hosted_pages(
    db_session: Session, user_id: UUID, *, opens_every_page: bool
) -> list[PinnedHostedPage]:
    """The hosted pages that the user pinned and can open now
    (`_user_can_open`, or every page with `opens_every_page`), earliest pin
    first. A pin of a page that the user lost access to stays, and shows
    again when the access comes back."""
    pinned = (
        select_hosted_pages()
        .add_columns(User__PinnedHostedPage.created_at.label("pinned_at"))
        .join(
            User__PinnedHostedPage,
            User__PinnedHostedPage.artifact_id == ChatArtifact.id,
        )
        .where(User__PinnedHostedPage.user_id == user_id)
        .order_by(User__PinnedHostedPage.created_at, ChatArtifact.id)
    )
    if not opens_every_page:
        pinned = pinned.where(_user_can_open(user_id))
    rows = db_session.execute(pinned)
    return [
        PinnedHostedPage(
            artifact_id=row.id,
            name=row.name,
            title=row.title,
            pinned_at=row.pinned_at,
        )
        for row in rows
    ]


def list_page_versions(
    db_session: Session,
    artifact_id: UUID,
    current_version: int | None,
    *,
    offset: int,
    limit: int,
) -> tuple[list[HostedPageVersion], int]:
    """The versions that the hosted page can show
    (`select_available_versions`) from `offset`, newest first, and how many
    there are. `current_version` is the one that the page serves. The caller
    checks that the user owns the page."""
    versions = select_available_versions(artifact_id).subquery()
    total = db_session.scalar(select(func.count()).select_from(versions))
    publisher = User.__table__.alias("publisher")
    rows = db_session.execute(
        select(versions.c.version, versions.c.created_at, publisher.c.email)
        .outerjoin(publisher, publisher.c.id == versions.c.published_by)
        .order_by(versions.c.version.desc())
        .offset(offset)
        .limit(limit)
    )
    return [
        HostedPageVersion(
            version=row.version,
            created_at=row.created_at,
            published_by_email=row.email,
            current=row.version == current_version,
        )
        for row in rows
    ], total or 0


def restore_page_version(
    artifact_id: UUID, user_id: UUID, version: int, *, expected_version: int
) -> int:
    """Publishes the content of `version` of the hosted page as its next
    version, by the user `user_id`, and returns the new version's number. It
    is the save of a page version that the user publishes from a chat
    (`artifact_operations.py:publish_page`), with a stored file in place of
    a file of the VM: the size limit and the `expected_version` check. The
    save gives the new version the data requests of the version before it,
    so a restore changes no list. The caller checks that the user owns the
    page first, and the save checks it again, so a hand-over meanwhile
    restores nothing. The caller runs `note_page_version_published` after."""
    if version == expected_version:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, f"Version {version} is the current version."
        )
    with get_session_with_current_tenant() as db_session:
        found = get_chat_artifact_file(db_session, artifact_id, version)
    if found is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Version not found")
    source = found[1]
    check_page_size(source)

    def still_owner(db_session: Session) -> None:
        owner_id = db_session.scalar(
            select(ChatArtifact.user_id).where(ChatArtifact.id == artifact_id)
        )
        if owner_id != user_id:
            raise OnyxError(
                OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
                "Only the owner of an artifact restores a version.",
            )

    try:
        restored = append_copied_artifact_version(
            source,
            artifact_id=artifact_id,
            name=source.name,
            rename=False,
            title=source.title,
            expected_version=expected_version,
            version_reason=f"Restored version {version}",
            published_by=user_id,
            check=still_owner,
        )
    except ArtifactVersionConflict as error:
        raise OnyxError(
            OnyxErrorCode.CONFLICT,
            f"The current version is {error.current_version}, not "
            f"{expected_version}. Nothing changed.",
        ) from error
    except ArtifactNotFound as error:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Artifact not found") from error
    if restored.version is None:
        raise RuntimeError("Bug: a published page version has no number")
    return restored.version


def get_automation_page_names(
    db_session: Session, user_id: UUID, artifact_ids: Collection[UUID]
) -> dict[UUID, str]:
    """The name of each page of `artifact_ids` that an automation of the user
    keeps (`select_pages_kept_by_automations`): its newest version's title,
    else its file name. A page that is gone has no entry."""
    if not artifact_ids:
        return {}
    return {
        row.id: row.title or row.name
        for row in db_session.execute(
            select_pages_kept_by_automations(user_id).where(
                ChatArtifact.id.in_(list(artifact_ids))
            )
        )
    }


def _admin_hosted_pages(
    db_session: Session, rows: Sequence[Row]
) -> list[AdminHostedPage]:
    shares = get_page_shares(db_session, [row.id for row in rows])
    integrations = get_page_integration_names(
        db_session, {row.id: row.version for row in rows}
    )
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
            integrations=integrations[row.id],
            shares=shares[row.id],
        )
        for row in rows
    ]


def list_hosted_pages(
    db_session: Session, *, offset: int, limit: int
) -> tuple[list[AdminHostedPage], int]:
    """The hosted pages of every user (`select_hosted_pages`) with their
    shares, latest change first, and how many there are. The caller checks
    that the user is an admin."""
    rows, total = _listed_rows(db_session, select_hosted_pages(), offset, limit)
    return _admin_hosted_pages(db_session, rows), total


def get_listed_hosted_page(
    db_session: Session, artifact_id: UUID
) -> AdminHostedPage | None:
    """The hosted page `artifact_id` as the admin's list has it, or None for
    an artifact that the list does not have."""
    row = db_session.execute(
        select_hosted_pages().where(ChatArtifact.id == artifact_id)
    ).one_or_none()
    return None if row is None else _admin_hosted_pages(db_session, [row])[0]


def _user_can_open(user_id: UUID) -> ColumnElement[bool]:
    """`get_hosted_page_role` gives a role, for the ChatArtifact row of a
    statement over hosted pages. It does not read the setting."""
    shared = _shared_roles(user_id).subquery()
    return or_(
        ChatArtifact.user_id == user_id,
        ChatArtifact.id.in_(select(shared.c.artifact_id)),
    )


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


def hand_over_hosted_page__no_commit(
    db_session: Session, artifact_id: UUID, new_owner: User, name: str
) -> UUID:
    """Moves the hosted page to a new, empty chat of `new_owner` and returns
    the old owner. The link, versions, shares and saved data stay. The caller
    checks the new owner and renews the page's search document."""
    # Before the locks: this scans the messages of every chat.
    found = find_chat_artifact_file_messages(db_session, artifact_id)
    old_owner_id = lock_page_and_owner__no_commit(db_session, artifact_id)
    if old_owner_id is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Artifact not found")
    if old_owner_id == new_owner.id:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "This user owns the artifact already."
        )
    chat = create_chat_session__no_commit(
        db_session,
        description=name,
        user_id=new_owner.id,
        persona_id=DEFAULT_PERSONA_ID,
    )
    move_chat_artifact__no_commit(
        db_session, artifact_id, chat.id, new_owner.id, found=found
    )
    remove_page_user_share__no_commit(db_session, artifact_id, new_owner.id)
    db_session.execute(
        update(HostedPage)
        .where(HostedPage.artifact_id == artifact_id)
        .values(expiry_warned_at=None)
    )
    withdraw_expiry_warning__no_commit(db_session, artifact_id)
    create_notification(
        user_id=new_owner.id,
        notif_type=NotificationType.HOSTED_PAGE_HANDED_OVER,
        db_session=db_session,
        title=f'You now own the artifact "{name}"',
        description=(
            "An admin handed the artifact to you. Open it to see who it is shared with."
        ),
        additional_data={
            "artifact_id": str(artifact_id),
            "link": f"/artifacts/{artifact_id}",
        },
        autocommit=False,
    )
    return old_owner_id


def duplicate_page_for_user(
    source: PublishedFileView,
    content: bytes,
    thumbnail: bytes | None,
    user_id: UUID,
) -> UUID:
    """Hosts `content`, the file of the page version `source`, as version 1
    of a new page in a new, empty chat of the user, and returns the new page.
    The copy has its own file and the data requests of `source`, and no
    shares, comments, pins, saved data or approvals. The caller checks that
    the user can open `source`. The file store commits the file with its
    version, so the chat,
    the file and the hosting are three commits: a failure deletes the chat
    with what it has, and a process that stops between them leaves the user
    a chat that is empty or has the file, not hosted."""
    if source.artifact_id is None or source.version is None:
        raise RuntimeError("Bug: a hosted page has no artifact or version number")
    title = f"{source.title or source.name} (copy)"
    with get_session_with_current_tenant() as db_session:
        chat_id = create_chat_session__no_commit(
            db_session,
            description=title,
            user_id=user_id,
            persona_id=DEFAULT_PERSONA_ID,
        ).id
        db_session.commit()
    try:
        copy = save_chat_artifact(
            content,
            name=source.name,
            mime_type=source.mime_type,
            title=title,
            thumbnail=thumbnail,
            preview_pdf=None,
            target=ArtifactAtPath(
                chat_session_id=chat_id,
                path=published_path(chat_id, source.display_path),
            ),
            published_by=user_id,
        )
        if copy.artifact_id is None or copy.version is None:
            raise RuntimeError("Bug: a saved artifact has no ID or version number")
        with get_session_with_current_tenant() as db_session:
            host_own_chat_artifact__no_commit(
                db_session, copy.artifact_id, user_id, chat_id=chat_id
            )
            copy_page_requests__no_commit(
                db_session,
                from_artifact_id=source.artifact_id,
                from_version=source.version,
                to_artifact_id=copy.artifact_id,
                to_version=copy.version,
            )
            db_session.commit()
    except BaseException:
        with get_session_with_current_tenant() as db_session:
            artifact_ids = delete_chat_session(
                user_id, chat_id, db_session, hard_delete=True
            )
        delete_chat_artifacts_from_index(artifact_ids)
        raise
    return copy.artifact_id


def _may_delete_comment(
    role: HostedPageRole, author_id: UUID | None, user_id: UUID
) -> bool:
    return role is HostedPageRole.OWNER or author_id == user_id


def list_page_comments(
    db_session: Session,
    artifact_id: UUID,
    reader_id: UUID,
    role: HostedPageRole,
    *,
    include_resolved: bool,
    offset: int,
    limit: int,
) -> HostedPageCommentList:
    """The comments on the hosted page from `offset`, newest first: the open
    ones, and the resolved ones too with `include_resolved`. `role` is the
    role on the page of the user `reader_id` who reads them, which the caller
    checks."""
    of_page = HostedPageComment.artifact_id == artifact_id
    total, resolved = db_session.execute(
        select(func.count(), func.count(HostedPageComment.resolved_at))
        .select_from(HostedPageComment)
        .where(of_page)
    ).one()
    listed = (
        of_page
        if include_resolved
        else and_(of_page, HostedPageComment.resolved_at.is_(None))
    )
    author = User.__table__.alias("author")
    resolver = User.__table__.alias("resolver")
    rows = db_session.execute(
        select(
            HostedPageComment.id,
            HostedPageComment.author_user_id,
            author.c.email.label("author_email"),
            HostedPageComment.content,
            HostedPageComment.created_at,
            HostedPageComment.resolved_at,
            resolver.c.email.label("resolved_by_email"),
        )
        .outerjoin(author, author.c.id == HostedPageComment.author_user_id)
        .outerjoin(resolver, resolver.c.id == HostedPageComment.resolved_by_user_id)
        .where(listed)
        .order_by(HostedPageComment.created_at.desc(), HostedPageComment.id.desc())
        .offset(offset)
        .limit(limit)
    )
    return HostedPageCommentList(
        items=[
            HostedPageCommentView(
                id=row.id,
                author_email=row.author_email,
                content=row.content,
                created_at=row.created_at,
                resolved_at=row.resolved_at,
                resolved_by_email=row.resolved_by_email,
                can_delete=_may_delete_comment(role, row.author_user_id, reader_id),
            )
            for row in rows
        ],
        total_items=total if include_resolved else total - resolved,
        resolved_items=resolved,
    )


def add_page_comment__no_commit(
    db_session: Session, artifact_id: UUID, author: User, content: str
) -> HostedPageCommentView:
    """Adds the author's comment to the hosted page and returns it. NOT_FOUND
    for a page that is gone, CONFLICT for a page that has
    HOSTED_PAGE_MAX_COMMENTS. The caller checks that the author may comment."""
    count = db_session.scalar(
        select(func.count())
        .select_from(HostedPageComment)
        .where(HostedPageComment.artifact_id == artifact_id)
    )
    if count is not None and count >= HOSTED_PAGE_MAX_COMMENTS:
        raise OnyxError(
            OnyxErrorCode.CONFLICT,
            f"An artifact can have at most {HOSTED_PAGE_MAX_COMMENTS} comments. "
            "Delete a comment to add one.",
        )
    with _missing_row_is_not_found(
        db_session, "Artifact not found", _COMMENT_PAGE_FOREIGN_KEY
    ):
        comment_id, created_at = db_session.execute(
            insert(HostedPageComment)
            .values(artifact_id=artifact_id, author_user_id=author.id, content=content)
            .returning(HostedPageComment.id, HostedPageComment.created_at)
        ).one()
    return HostedPageCommentView(
        id=comment_id,
        author_email=author.email,
        content=content,
        created_at=created_at,
        resolved_at=None,
        resolved_by_email=None,
        can_delete=True,
    )


def _is_page_comment(artifact_id: UUID, comment_id: UUID) -> ColumnElement[bool]:
    """The comment `comment_id`, only as a comment on the page."""
    return and_(
        HostedPageComment.id == comment_id,
        HostedPageComment.artifact_id == artifact_id,
    )


def resolve_page_comment__no_commit(
    db_session: Session, artifact_id: UUID, comment_id: UUID, resolved_by: UUID
) -> bool:
    """Whether the page has the comment, which is resolved after the call. A
    comment that was resolved before keeps who resolved it and when. The
    caller checks that the user `resolved_by` may resolve comments."""
    was_open = HostedPageComment.resolved_at.is_(None)
    resolved = db_session.scalar(
        update(HostedPageComment)
        .where(_is_page_comment(artifact_id, comment_id))
        .values(
            resolved_at=func.coalesce(HostedPageComment.resolved_at, func.now()),
            resolved_by_user_id=case(
                (was_open, resolved_by), else_=HostedPageComment.resolved_by_user_id
            ),
        )
        .returning(HostedPageComment.id)
    )
    return resolved is not None


def reopen_page_comment__no_commit(
    db_session: Session, artifact_id: UUID, comment_id: UUID
) -> bool:
    """Whether the page has the comment, which is open after the call. The
    caller checks that the user may resolve comments."""
    reopened = db_session.scalar(
        update(HostedPageComment)
        .where(_is_page_comment(artifact_id, comment_id))
        .values(resolved_at=None, resolved_by_user_id=None)
        .returning(HostedPageComment.id)
    )
    return reopened is not None


def delete_page_comment__no_commit(
    db_session: Session,
    artifact_id: UUID,
    comment_id: UUID,
    user_id: UUID,
    role: HostedPageRole,
) -> bool:
    """Whether the page had the comment, which is deleted.
    INSUFFICIENT_PERMISSIONS for a user who is neither its author nor the
    page's owner. The caller checks `role`, the user's role on the page."""
    is_comment = _is_page_comment(artifact_id, comment_id)
    comment = db_session.execute(
        select(HostedPageComment.author_user_id).where(is_comment)
    ).one_or_none()
    if comment is None:
        return False
    if not _may_delete_comment(role, comment.author_user_id, user_id):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "Only the author of a comment and the owner of the artifact can delete it.",
        )
    db_session.execute(delete(HostedPageComment).where(is_comment))
    return True
