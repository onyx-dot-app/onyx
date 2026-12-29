"""The Library access gate. A Library item belongs to the owner of its
drive; nobody else can see or reach it."""

from collections.abc import Collection, Sequence
from uuid import UUID

from sqlalchemy import ColumnElement, Select, and_, any_, exists, false, or_, select
from sqlalchemy.orm import InstrumentedAttribute, Session, aliased

from onyx.configs import app_configs
from onyx.db.chat_artifact_sql import artifact_in_my_files, chat_file_of, in_drive_of
from onyx.db.library_roots import my_files_root_id
from onyx.db.library_types import ItemKind, LibraryItemRef
from onyx.db.models import ChatArtifact, ChatSession, LibraryFolder, User
from onyx.db.users import is_limited_user
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError


def item_not_found(item: LibraryItemRef) -> OnyxError:
    noun = "Folder" if item.kind == ItemKind.FOLDER else "File"
    return OnyxError(OnyxErrorCode.NOT_FOUND, f"{noun} not found")


def has_no_library_access(user: User) -> bool:
    """With the Library off, nobody reaches a Library file: search, the
    tools and the views skip them. Chat files stay reachable."""
    return not app_configs.LIBRARY_ENABLED or user.is_anonymous or is_limited_user(user)


def _select_owned(user: User, kind: ItemKind, ids: Collection[UUID]) -> Select:
    """The ids among `ids` of the items of `kind` in the user's own drive."""
    if kind == ItemKind.FILE:
        return select(ChatArtifact.id).where(
            ChatArtifact.id.in_(ids), owns_library_item(user, kind)
        )
    return select(LibraryFolder.id).where(
        LibraryFolder.id.in_(ids), owns_library_item(user, kind)
    )


def owned_items(
    db_session: Session, user: User, items: Sequence[LibraryItemRef]
) -> set[LibraryItemRef]:
    """The items that exist in the user's own drive, in one query per kind.
    A file outside the Library is not one of them."""
    if not items or has_no_library_access(user):
        return set()
    owned: set[LibraryItemRef] = set()
    for kind in ItemKind:
        ids = [item.id for item in items if item.kind == kind]
        if ids:
            owned.update(
                LibraryItemRef(kind=kind, id=id_)
                for id_ in db_session.scalars(_select_owned(user, kind, ids))
            )
    return owned


def owns_item(db_session: Session, user: User, item: LibraryItemRef) -> bool:
    return item in owned_items(db_session, user, [item])


def require_owned_item(db_session: Session, user: User, item: LibraryItemRef) -> None:
    """NOT_FOUND unless the item is in the user's own drive, so the item's
    existence does not leak to other users."""
    if not owns_item(db_session, user, item):
        raise item_not_found(item)


def require_owned_items(
    db_session: Session, user: User, items: Sequence[LibraryItemRef]
) -> None:
    """require_owned_item for many items, in one query per kind."""
    owned = owned_items(db_session, user, items)
    for item in items:
        if item not in owned:
            raise item_not_found(item)


def owns_chat_file(
    db_session: Session, user: User, file_id: UUID, chat_session_id: UUID
) -> bool:
    """`file_id` is a chat file (not in the Library) of `chat_session_id`, a
    root chat of the user that is not deleted. Only that chat reaches it."""
    if user.is_anonymous:
        return False
    return (
        db_session.scalar(
            select(ChatArtifact.id)
            .join(ChatSession, ChatSession.id == ChatArtifact.chat_session_id)
            .where(
                ChatArtifact.id == file_id,
                ChatArtifact.user_id == user.id,
                chat_file_of(chat_session_id),
                ChatSession.user_id == user.id,
                ChatSession.deleted.is_(False),
                ChatSession.spawned_by_message_id.is_(None),
            )
        )
        is not None
    )


def owns_library_item(user: User, kind: ItemKind) -> ColumnElement[bool]:
    """The outer ChatArtifact (FILE) or LibraryFolder (FOLDER) is in the
    user's own drive: the same rule as owned_items, as a SQL filter."""
    if has_no_library_access(user):
        return false()
    if kind == ItemKind.FILE:
        return artifact_in_my_files(user.id)
    return and_(
        LibraryFolder.root_id == my_files_root_id(user.id),
        in_drive_of(user.id, LibraryFolder.root_id),
    )


def under_folder(
    ancestor_ids: InstrumentedAttribute[list[UUID]], folder_id: UUID
) -> ColumnElement[bool]:
    """Rows inside `folder_id`'s subtree. `@>` uses the ancestor_ids GIN
    index; `= ANY` does not."""
    return ancestor_ids.contains([folder_id])


def files_in_subtree(item: LibraryItemRef) -> ColumnElement[bool]:
    """The ChatArtifact is `item` (a file) or under it (a folder). A file's
    ancestor_ids end with its own folder, so one containment test covers
    both levels."""
    if item.kind == ItemKind.FILE:
        return ChatArtifact.id == item.id
    return under_folder(ChatArtifact.ancestor_ids, item.id)


def hidden_from_search(kind: ItemKind = ItemKind.FILE) -> ColumnElement[bool]:
    """Search cannot find the outer ChatArtifact (FILE), or the files under
    the outer LibraryFolder (FOLDER): its own Searchable or that of a folder
    above it is off."""
    item: type[ChatArtifact] | type[LibraryFolder] = (
        ChatArtifact if kind == ItemKind.FILE else LibraryFolder
    )
    # An alias, so the EXISTS never correlates to a folder of the outer query.
    folder = aliased(LibraryFolder)
    hidden_folder = exists().where(
        folder.id == any_(item.ancestor_ids),
        folder.searchable.is_(False),
    )
    return or_(item.searchable.is_(False), hidden_folder)


def library_findable(
    db_session: Session, user: User, file_ids: Collection[UUID]
) -> set[UUID]:
    """The files the user may find in search: in the user's own drive (the
    version rule does not count), and searchable on the file and every
    ancestor folder."""
    if not file_ids or has_no_library_access(user):
        return set()

    stmt = _select_owned(user, ItemKind.FILE, file_ids).where(~hidden_from_search())
    return set(db_session.scalars(stmt).all())
