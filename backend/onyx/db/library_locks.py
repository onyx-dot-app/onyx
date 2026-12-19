"""The Library tree lock order (design rule 7): drive roots in id order, then
folders parent first, then the items. Library writes take their tree locks
through these helpers, so the order lives in one place."""

from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from onyx.db.library_types import ItemKind, LibraryItemRef
from onyx.db.models import ChatArtifact, LibraryFolder
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError

PARENT_FIRST = (func.cardinality(LibraryFolder.ancestor_ids), LibraryFolder.id)


def lock_roots(db_session: Session, root_ids: set[UUID]) -> None:
    """Lock the drive roots in id order: the first lock of a tree write, so
    the tree stays still."""
    db_session.execute(
        select(LibraryFolder.id)
        .where(LibraryFolder.id.in_(root_ids))
        .order_by(LibraryFolder.id)
        .with_for_update()
    ).all()


def lock_folder(db_session: Session, folder_id: UUID) -> LibraryFolder:
    """The folder `folder_id`, read again under a row lock; NOT_FOUND when
    it is gone. A write into a folder holds this lock, so a name check
    sees the names that the other writes committed."""
    folder = db_session.execute(
        select(LibraryFolder)
        .where(LibraryFolder.id == folder_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if folder is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Folder not found")
    return folder


def lock_folders_parent_first(
    db_session: Session, folder_ids: list[UUID]
) -> dict[UUID, LibraryFolder]:
    """The folders of `folder_ids` that exist, locked parent first."""
    return {
        folder.id: folder
        for folder in db_session.execute(
            select(LibraryFolder)
            .where(LibraryFolder.id.in_(folder_ids))
            .order_by(*PARENT_FIRST)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalars()
    }


def lock_subtrees(db_session: Session, folder_ids: list[UUID]) -> None:
    """Lock every folder below `folder_ids`, parent first. A write into a
    folder holds that folder's lock, so a pass waits for the writers in the
    folders it finds, and the next pass sees their rows. The loop ends when
    a pass finds no new folder."""
    if not folder_ids:
        return
    below = or_(
        *(LibraryFolder.ancestor_ids.contains([folder_id]) for folder_id in folder_ids)
    )
    seen: set[UUID] = set()
    while True:
        found = set(
            db_session.scalars(
                select(LibraryFolder.id)
                .where(below)
                .order_by(*PARENT_FIRST)
                .with_for_update()
            )
        )
        if found <= seen:
            return
        seen |= found


class ItemPlace(BaseModel):
    root_id: UUID
    # The folder of a file, or the parent of a folder; None for a drive root
    # or a file whose folder was deleted.
    parent_id: UUID | None
    # The folders above the item, root first; a file's end with its folder.
    ancestor_ids: list[UUID]


def item_place(db_session: Session, item: LibraryItemRef) -> ItemPlace | None:
    """None for an item that is gone or outside the Library."""
    table: type[ChatArtifact] | type[LibraryFolder] = (
        LibraryFolder if item.kind == ItemKind.FOLDER else ChatArtifact
    )
    parent_id = (
        LibraryFolder.parent_id
        if item.kind == ItemKind.FOLDER
        else ChatArtifact.folder_id
    )
    stmt = select(
        table.root_id,
        parent_id.label("parent_id"),
        table.ancestor_ids,
    ).where(table.id == item.id)
    row = db_session.execute(stmt).one_or_none()
    if row is None or row.root_id is None:
        return None
    return ItemPlace(
        root_id=row.root_id,
        parent_id=row.parent_id,
        ancestor_ids=list(row.ancestor_ids),
    )
