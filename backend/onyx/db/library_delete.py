"""Deletes of Library items for good, and of a deleted user's drives."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from onyx.db.chat import delete_chat_artifact
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.library_access import (
    files_in_subtree,
    item_not_found,
    require_owned_items,
    under_folder,
)
from onyx.db.library_locks import (
    PARENT_FIRST,
    item_place,
    lock_roots,
    lock_subtrees,
)
from onyx.db.library_types import ItemKind, LibraryItemRef
from onyx.db.models import ChatArtifact, LibraryFolder, User
from onyx.indexing import chat_artifact_index
from onyx.utils.logger import setup_logger

logger = setup_logger()


def _lock_item_roots(db_session: Session, items: Sequence[LibraryItemRef]) -> None:
    """Lock the drive roots of `items`, so owner checks made next stay true
    until the commit. An item outside the Library or a drive's root is
    NOT_FOUND."""
    root_ids: set[UUID] = set()
    for item in items:
        place = item_place(db_session, item)
        if place is None or (item.kind == ItemKind.FOLDER and place.parent_id is None):
            raise item_not_found(item)
        root_ids.add(place.root_id)
    lock_roots(db_session, root_ids)


def require_deletable_items(
    db_session: Session, user: User, items: Sequence[LibraryItemRef]
) -> None:
    """NOT_FOUND unless the user owns each of `items`, checked under the
    roots' locks. A drive's root or an item that is gone is NOT_FOUND too.
    Does not commit: the caller ends its session, then calls `purge_items`."""
    _lock_item_roots(db_session, items)
    require_owned_items(db_session, user, items)


# A save can add a file to a folder while a purge deletes its files.
_PURGE_ROUNDS = 3


def _existing_items(
    db_session: Session, items: Sequence[LibraryItemRef]
) -> list[LibraryItemRef]:
    folder_ids = [item.id for item in items if item.kind == ItemKind.FOLDER]
    file_ids = [item.id for item in items if item.kind == ItemKind.FILE]
    found = {
        *(
            LibraryItemRef(kind=ItemKind.FOLDER, id=folder_id)
            for folder_id in db_session.scalars(
                select(LibraryFolder.id).where(LibraryFolder.id.in_(folder_ids))
            )
        ),
        *(
            LibraryItemRef(kind=ItemKind.FILE, id=file_id)
            for file_id in db_session.scalars(
                select(ChatArtifact.id).where(ChatArtifact.id.in_(file_ids))
            )
        ),
    }
    return [item for item in items if item in found]


def _subtree_folder_ids(
    db_session: Session, items: Sequence[LibraryItemRef]
) -> list[UUID]:
    folder_ids = [item.id for item in items if item.kind == ItemKind.FOLDER]
    if not folder_ids:
        return []
    return list(
        db_session.scalars(
            select(LibraryFolder.id).where(
                or_(
                    LibraryFolder.id.in_(folder_ids),
                    *(
                        under_folder(LibraryFolder.ancestor_ids, folder_id)
                        for folder_id in folder_ids
                    ),
                )
            )
        )
    )


def _subtree_file_ids(
    db_session: Session, items: Sequence[LibraryItemRef]
) -> list[UUID]:
    if not items:
        return []
    return list(
        db_session.scalars(
            select(ChatArtifact.id).where(
                or_(*(files_in_subtree(item) for item in items))
            )
        )
    )


def _delete_folders_if_empty(
    db_session: Session, items: Sequence[LibraryItemRef]
) -> bool:
    """Lock the folders (root, then parent first, then the folders that
    appeared while this waited) and delete them bottom-up;
    False, with nothing deleted, when a file is still in them."""
    folder_items = [item for item in items if item.kind == ItemKind.FOLDER]
    root_ids = set(
        db_session.scalars(
            select(LibraryFolder.root_id).where(
                LibraryFolder.id.in_([item.id for item in folder_items])
            )
        )
    )
    lock_roots(db_session, root_ids)
    folder_items = _existing_items(db_session, folder_items)
    folder_ids = _subtree_folder_ids(db_session, folder_items)
    if not folder_ids:
        db_session.rollback()
        return True
    db_session.execute(
        select(LibraryFolder.id)
        .where(LibraryFolder.id.in_(folder_ids))
        .order_by(*PARENT_FIRST)
        .with_for_update()
    ).all()
    # A create_folder that held a lock above can commit a folder that the
    # read above did not see. Lock it too, so a file save into it waits.
    lock_subtrees(db_session, [item.id for item in folder_items])
    depths = db_session.execute(
        select(LibraryFolder.id, func.cardinality(LibraryFolder.ancestor_ids)).where(
            LibraryFolder.id.in_(_subtree_folder_ids(db_session, folder_items))
        )
    ).tuples()
    ids_by_depth: dict[int, list[UUID]] = {}
    for folder_id, depth in depths:
        ids_by_depth.setdefault(depth, []).append(folder_id)
    if _subtree_file_ids(db_session, folder_items):
        db_session.rollback()
        return False
    for depth in sorted(ids_by_depth, reverse=True):
        db_session.execute(
            delete(LibraryFolder)
            .where(LibraryFolder.id.in_(ids_by_depth[depth]))
            .execution_options(synchronize_session=False)
        )
    db_session.commit()
    return True


def _delete_files(file_ids: list[UUID]) -> tuple[list[UUID], list[Exception]]:
    """Delete each file as delete_chat_artifact does. Gives the ids of the
    files that are gone, and the failures."""
    failures: list[Exception] = []
    for file_id in file_ids:
        try:
            delete_chat_artifact(file_id)
        except Exception as e:
            logger.warning("Could not delete library file %s", file_id, exc_info=True)
            failures.append(e)
    with get_session_with_current_tenant() as db_session:
        kept = set(
            db_session.scalars(
                select(ChatArtifact.id).where(ChatArtifact.id.in_(file_ids))
            )
        )
    return [file_id for file_id in file_ids if file_id not in kept], failures


def purge_items(items: Sequence[LibraryItemRef]) -> list[UUID]:
    """Hard-delete `items` with everything inside them, in its own sessions:
    the files (as delete_chat_artifact), the folders bottom-up, then the
    search documents. The caller checks the owner
    (`require_deletable_items`). A failed file delete keeps that file and its
    folders and is raised after the rest, so a later delete finishes them.
    Gives the ids of the files that this call deleted."""
    remaining = list(dict.fromkeys(items))
    purged_file_ids: list[UUID] = []
    try:
        for _ in range(_PURGE_ROUNDS):
            with get_session_with_current_tenant() as db_session:
                remaining = _existing_items(db_session, remaining)
                if not remaining:
                    return purged_file_ids
                file_ids = _subtree_file_ids(db_session, remaining)
            purged, failures = _delete_files(file_ids)
            purged_file_ids.extend(purged)
            if failures:
                raise failures[0]
            if not any(item.kind == ItemKind.FOLDER for item in remaining):
                return purged_file_ids
            with get_session_with_current_tenant() as db_session:
                if _delete_folders_if_empty(db_session, remaining):
                    return purged_file_ids
        raise RuntimeError("Files kept arriving in the folders being deleted")
    finally:
        chat_artifact_index.delete_chat_artifacts_from_index(purged_file_ids)


def lock_user_drives(db_session: Session, user_id: UUID) -> list[UUID]:
    """Lock the drives `user_id` owns, and return their root ids: the roots
    in id order, then every folder below them, parent first. A save into a
    folder holds that folder's lock, so the drives' files stay still until
    the transaction ends."""
    root_ids = list(
        db_session.scalars(
            select(LibraryFolder.id)
            .where(LibraryFolder.owner_user_id == user_id)
            .order_by(LibraryFolder.id)
            .with_for_update()
        )
    )
    lock_subtrees(db_session, root_ids)
    return root_ids


def delete_user_drives__no_commit(db_session: Session, root_ids: list[UUID]) -> None:
    """Delete the drives `root_ids` with their files (views cascade) and
    folders. The caller locks them (`lock_user_drives`), then the files and
    their versions, and deletes the blobs and search documents after the
    commit."""
    if not root_ids:
        return
    # A file's folder_id is SET NULL on a folder delete, so the files go
    # first. The roots' delete cascades to the folders below.
    db_session.execute(
        delete(ChatArtifact)
        .where(ChatArtifact.root_id.in_(root_ids))
        .execution_options(synchronize_session=False)
    )
    db_session.execute(
        delete(LibraryFolder)
        .where(LibraryFolder.id.in_(root_ids))
        .execution_options(synchronize_session=False)
    )
