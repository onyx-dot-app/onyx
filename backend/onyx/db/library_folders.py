"""Writes to the Library tree: create, rename and move items, and set their
Searchable flag."""

from collections.abc import Sequence
from uuid import UUID, uuid4

from sqlalchemy import (
    ColumnElement,
    Text,
    func,
    literal,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY, array
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import InstrumentedAttribute, Session

from onyx.db.chat import rename_chat_artifact
from onyx.db.enums import ChatArtifactIndexStatus
from onyx.db.library_access import (
    files_in_subtree,
    hidden_from_search,
    item_not_found,
    require_owned_item,
    require_owned_items,
    under_folder,
)
from onyx.db.library_locks import (
    item_place,
    lock_folder,
    lock_folders_parent_first,
    lock_roots,
    lock_subtrees,
)
from onyx.db.library_names import (
    effective_file_name,
    lowered_names_taken,
    name_taken_error,
    raise_if_taken,
    validate_file_rename,
    validate_item_name,
)
from onyx.db.library_types import (
    ItemKind,
    LibraryItemRef,
    SearchableChange,
)
from onyx.db.models import ChatArtifact, LibraryFolder, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError

# The database CHECK ck_library_folder_depth.
MAX_FOLDER_DEPTH = 64


def _too_deep() -> OnyxError:
    return OnyxError(
        OnyxErrorCode.INVALID_INPUT,
        f"Folders can be at most {MAX_FOLDER_DEPTH} levels deep",
    )


def get_live_folder(db_session: Session, folder_id: UUID) -> LibraryFolder:
    """The folder; NOT_FOUND when it is gone."""
    folder = db_session.get(LibraryFolder, folder_id)
    if folder is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Folder not found")
    return folder


def get_owned_folder(db_session: Session, user: User, folder_id: UUID) -> LibraryFolder:
    """A folder that the user owns; NOT_FOUND for any other folder."""
    folder = get_live_folder(db_session, folder_id)
    require_owned_item(
        db_session, user, LibraryItemRef(kind=ItemKind.FOLDER, id=folder_id)
    )
    return folder


def create_folder(
    db_session: Session, *, parent: LibraryFolder, name: str, actor_id: UUID
) -> LibraryFolder:
    """A new folder `name` in `parent`. The caller checks that the user owns
    `parent` and commits. A taken name is OnyxError(CONFLICT)."""
    name = validate_item_name(name)
    # The parent lock orders the name check with other writes to `parent`.
    parent = lock_folder(db_session, parent.id)
    ancestor_ids = [*parent.ancestor_ids, parent.id]
    if len(ancestor_ids) > MAX_FOLDER_DEPTH:
        raise _too_deep()
    raise_if_taken(db_session, parent.id, name)
    folder = LibraryFolder(
        id=uuid4(),
        root_id=parent.root_id,
        parent_id=parent.id,
        ancestor_ids=ancestor_ids,
        name=name,
        created_by_user_id=actor_id,
    )
    db_session.add(folder)
    db_session.flush()
    return folder


def rename_item(db_session: Session, item: LibraryItemRef, name: str) -> None:
    """Give `item` the name `name`. The caller checks the owner,
    commits, and sends a renamed file's indexing task. A taken name is
    OnyxError(CONFLICT); an item that is gone, or a drive's
    root (its name is fixed), is NOT_FOUND."""
    if item.kind == ItemKind.FOLDER:
        _rename_folder(db_session, item, name)
    else:
        _rename_file(db_session, item, name)


def _rename_folder(db_session: Session, item: LibraryItemRef, name: str) -> None:
    name = validate_item_name(name)
    parent_id = db_session.scalar(
        select(LibraryFolder.parent_id).where(LibraryFolder.id == item.id)
    )
    if parent_id is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Folder not found")
    # Lock order: parent, then the folder.
    lock_folder(db_session, parent_id)
    folder = lock_folder(db_session, item.id)
    if folder.parent_id != parent_id:
        raise _moved_during_rename()
    raise_if_taken(db_session, parent_id, name, exclude=item)
    db_session.execute(
        update(LibraryFolder)
        .where(LibraryFolder.id == item.id)
        .values(name=name, updated_at=func.now())
        .execution_options(synchronize_session="fetch")
    )


def _rename_file(db_session: Session, item: LibraryItemRef, name: str) -> None:
    folder_id = db_session.scalar(
        select(ChatArtifact.folder_id).where(ChatArtifact.id == item.id)
    )
    if folder_id is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "File not found")
    # Lock order: folder, then the file.
    lock_folder(db_session, folder_id)
    locked = db_session.execute(
        select(ChatArtifact.folder_id)
        .where(ChatArtifact.id == item.id)
        .with_for_update()
    ).one_or_none()
    if locked is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "File not found")
    if locked.folder_id != folder_id:
        raise _moved_during_rename()
    current = effective_file_name(db_session, item.id)
    if current is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "File not found")
    name = validate_file_rename(name, current)
    raise_if_taken(db_session, folder_id, name, exclude=item)
    rename_chat_artifact(db_session, item.id, name)


def _moved_during_rename() -> OnyxError:
    # A move took the item out of the parent that the rename locked.
    return OnyxError(OnyxErrorCode.CONFLICT, "The item moved. Try the rename again.")


def move_items(
    db_session: Session,
    items: Sequence[LibraryItemRef],
    target: LibraryFolder,
) -> SearchableChange:
    """Move `items` into `target`, all or nothing. The caller checks the
    owner, commits, then calls
    `chat_artifact_index.apply_searchable_change`."""
    unique = list(dict.fromkeys(items))
    if not unique:
        return SearchableChange()
    # Lock order: root; target and moved folders, parent first; the folders
    # below the moved folders, parent first; moved files. Rename and create
    # lock parent before child too. The root lock orders all moves in one
    # drive.
    lock_roots(db_session, {target.root_id})
    folder_ids = list(dict.fromkeys(i.id for i in unique if i.kind == ItemKind.FOLDER))
    locked = lock_folders_parent_first(db_session, [target.id, *folder_ids])
    if target.id not in locked or any(id_ not in locked for id_ in folder_ids):
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Folder not found")
    target = locked[target.id]
    folders = [locked[id_] for id_ in folder_ids]

    for folder in folders:
        if folder.parent_id is None:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT, "A drive's top folder cannot move"
            )
        if folder.id == target.id or folder.id in target.ancestor_ids:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT, "A folder cannot move into itself"
            )
    moved_folder_ids = set(folder_ids)
    _raise_if_outside(target, moved_folder_ids, folders)
    folders = [folder for folder in folders if folder.parent_id != target.id]
    lock_subtrees(db_session, [folder.id for folder in folders])
    files = _lock_moved_files(
        db_session, sorted({i.id for i in unique if i.kind == ItemKind.FILE})
    )
    _raise_if_outside(target, moved_folder_ids, files)
    files = [file for file in files if file.folder_id != target.id]

    new_prefix = [*target.ancestor_ids, target.id]
    _raise_if_too_deep(db_session, folders, new_prefix)
    _raise_if_names_clash(db_session, target, folders, files)

    for folder in folders:
        _move_subtree(db_session, folder, target, new_prefix)
    if files:
        db_session.execute(
            update(ChatArtifact)
            .where(ChatArtifact.id.in_([file.id for file in files]))
            .values(
                folder_id=target.id,
                root_id=target.root_id,
                ancestor_ids=new_prefix,
            )
            .execution_options(synchronize_session="fetch")
        )
    return _reindex_moved(db_session, unique)


def _raise_if_too_deep(
    db_session: Session, folders: Sequence[LibraryFolder], new_prefix: list[UUID]
) -> None:
    if not folders:
        return
    moved = (
        func.unnest(
            literal([folder.id for folder in folders], ARRAY(PGUUID(as_uuid=True)))
        )
        .table_valued("id")
        .render_derived()
    )
    deepest = {
        row.id: row.depth
        for row in db_session.execute(
            select(
                moved.c.id,
                func.max(func.cardinality(LibraryFolder.ancestor_ids)).label("depth"),
            )
            .select_from(moved)
            .join(
                LibraryFolder, LibraryFolder.ancestor_ids.contains(array([moved.c.id]))
            )
            .group_by(moved.c.id)
        )
    }
    for folder in folders:
        depth = deepest.get(folder.id)
        below = 0 if depth is None else depth - len(folder.ancestor_ids)
        if len(new_prefix) + below > MAX_FOLDER_DEPTH:
            raise _too_deep()


def _raise_if_names_clash(
    db_session: Session,
    target: LibraryFolder,
    folders: Sequence[LibraryFolder],
    files: Sequence[ChatArtifact],
) -> None:
    """CONFLICT when two moved items, or a moved item and an item in
    `target`, have one name, ignoring case."""
    names = [
        *((LibraryItemRef(kind=ItemKind.FOLDER, id=f.id), f.name) for f in folders),
        *_file_names(db_session, [file.id for file in files]),
    ]
    lowered_names = _lower_in_db(db_session, [name for _, name in names])
    # The moved items are not in `target` yet, so no name there is theirs.
    taken = lowered_names_taken(db_session, target.id, lowered_names)
    seen: set[str] = set()
    for (_, name), lowered in zip(names, lowered_names, strict=True):
        if lowered in seen:
            raise OnyxError(
                OnyxErrorCode.CONFLICT,
                f"Two of the moved items are named {name!r}",
            )
        seen.add(lowered)
        if lowered in taken:
            raise name_taken_error(name)


def _remove_from_search(db_session: Session, *where: ColumnElement[bool]) -> list[UUID]:
    """Mark the files of `where` REMOVED, and give their ids. The reset
    pickups also stop an earlier pickup from writing
    (lock_chat_artifact_for_indexing_nowait)."""
    return _set_index_status(db_session, ChatArtifactIndexStatus.REMOVED, *where)


def _return_to_search(db_session: Session, *where: ColumnElement[bool]) -> list[UUID]:
    """Mark the REMOVED files of `where` that nothing hides PENDING, and give
    their ids."""
    return _set_index_status(
        db_session,
        ChatArtifactIndexStatus.PENDING,
        *where,
        ChatArtifact.index_status == ChatArtifactIndexStatus.REMOVED,
        ~hidden_from_search(),
    )


def requeue_files_back_in_search(
    db_session: Session, file_ids: Sequence[UUID]
) -> list[UUID]:
    """Mark the files among `file_ids` that are not REMOVED PENDING, and give
    their ids: a later change put them back in search. The update waits for a
    document write that holds the row, and the reset pickups stop one that
    did not start. Does not commit."""
    return _set_index_status(
        db_session,
        ChatArtifactIndexStatus.PENDING,
        ChatArtifact.id.in_(file_ids),
        ChatArtifact.index_status != ChatArtifactIndexStatus.REMOVED,
    )


def _set_index_status(
    db_session: Session,
    status: ChatArtifactIndexStatus,
    *where: ColumnElement[bool],
) -> list[UUID]:
    return list(
        db_session.scalars(
            update(ChatArtifact)
            .where(*where)
            .values(index_status=status, index_attempts=0)
            .returning(ChatArtifact.id)
            .execution_options(synchronize_session=False)
        )
    )


def _reindex_moved(
    db_session: Session, items: Sequence[LibraryItemRef]
) -> SearchableChange:
    """A moved file that its new path hides leaves search, and a REMOVED
    one that nothing hides comes back."""
    moved = or_(*(files_in_subtree(item) for item in items))
    return SearchableChange(
        removed_ids=_remove_from_search(
            db_session,
            moved,
            ChatArtifact.index_status != ChatArtifactIndexStatus.REMOVED,
            hidden_from_search(),
        ),
        pending_ids=_return_to_search(db_session, moved),
    )


def move_items_for_user(
    db_session: Session,
    user: User,
    items: Sequence[LibraryItemRef],
    target_id: UUID,
) -> SearchableChange:
    """`move_items` with the owner checks: the user owns each item and the
    target. The checks run under the target's root lock. Does not commit."""
    target = get_live_folder(db_session, target_id)
    lock_roots(db_session, {target.root_id})
    require_owned_items(
        db_session, user, [LibraryItemRef(kind=ItemKind.FOLDER, id=target.id), *items]
    )
    return move_items(db_session, items, target)


def _raise_if_outside(
    target: LibraryFolder,
    moved_folder_ids: set[UUID],
    items: Sequence[LibraryFolder | ChatArtifact],
) -> None:
    """INVALID_INPUT when an item is in another drive or inside a moved
    folder."""
    for item in items:
        if item.root_id != target.root_id:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "Items can move only inside their own drive",
            )
        if moved_folder_ids.intersection(item.ancestor_ids):
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "An item cannot move together with a folder that holds it",
            )


def _lower_in_db(db_session: Session, names: list[str]) -> list[str]:
    """`names` lowercased by Postgres lower(), as the name index compares
    them."""
    if not names:
        return []
    rows = (
        func.unnest(literal(names, ARRAY(Text)))
        .table_valued("name", with_ordinality="position")
        .render_derived()
    )
    return list(
        db_session.scalars(select(func.lower(rows.c.name)).order_by(rows.c.position))
    )


def _lock_moved_files(db_session: Session, file_ids: list[UUID]) -> list[ChatArtifact]:
    if not file_ids:
        return []
    files = list(
        db_session.execute(
            select(ChatArtifact)
            .where(
                ChatArtifact.id.in_(file_ids),
                ChatArtifact.folder_id.is_not(None),
            )
            .order_by(ChatArtifact.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalars()
    )
    if len(files) != len(file_ids):
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "File not found")
    return files


def _file_names(
    db_session: Session, file_ids: list[UUID]
) -> list[tuple[LibraryItemRef, str]]:
    if not file_ids:
        return []
    rows = db_session.execute(
        select(ChatArtifact.id, ChatArtifact.name).where(ChatArtifact.id.in_(file_ids))
    ).all()
    return [
        (LibraryItemRef(kind=ItemKind.FILE, id=row.id), row.name)
        for row in rows
        if row.name is not None
    ]


def _move_subtree(
    db_session: Session,
    folder: LibraryFolder,
    target: LibraryFolder,
    new_prefix: list[UUID],
) -> None:
    """Put `folder` under `target`, and rewrite the ancestor_ids of every
    folder and file below it: `new_prefix` replaces the
    part above `folder`."""
    _rebase_subtree(
        db_session,
        folder.id,
        len(folder.ancestor_ids),
        new_prefix,
        root_id=target.root_id,
    )
    db_session.execute(
        update(LibraryFolder)
        .where(LibraryFolder.id == folder.id)
        .values(
            parent_id=target.id,
            root_id=target.root_id,
            ancestor_ids=new_prefix,
            updated_at=func.now(),
        )
        .execution_options(synchronize_session="fetch")
    )


def _rebase_subtree(
    db_session: Session,
    folder_id: UUID,
    old_depth: int,
    new_prefix: list[UUID],
    *,
    root_id: UUID | None = None,
) -> None:
    """Give the folders and files below `folder_id` the
    folder's new ancestors `new_prefix` in place of its `old_depth` old
    ones. `root_id` also moves them to that drive."""
    prefix = literal(new_prefix, ARRAY(PGUUID(as_uuid=True)))
    # 1-based: the folder sits at position old_depth + 1.
    start = old_depth + 1

    def rebased(
        ancestor_ids: InstrumentedAttribute[list[UUID]],
    ) -> ColumnElement[Sequence[UUID]]:
        return func.array_cat(
            prefix,
            ancestor_ids[start : func.cardinality(ancestor_ids)],
            type_=ARRAY(PGUUID(as_uuid=True)),
        )

    moved_to_root = {} if root_id is None else {"root_id": root_id}
    db_session.execute(
        update(LibraryFolder)
        .where(under_folder(LibraryFolder.ancestor_ids, folder_id))
        .values(ancestor_ids=rebased(LibraryFolder.ancestor_ids), **moved_to_root)
        .execution_options(synchronize_session="fetch")
    )
    db_session.execute(
        update(ChatArtifact)
        .where(under_folder(ChatArtifact.ancestor_ids, folder_id))
        .values(
            ancestor_ids=rebased(ChatArtifact.ancestor_ids),
            **moved_to_root,
        )
        .execution_options(synchronize_session="fetch")
    )


def set_searchable(
    db_session: Session, item: LibraryItemRef, searchable: bool
) -> list[UUID]:
    """Set the Searchable flag on `item`. Returns the ids of the files it
    affects: the file, or every file under the folder. The caller checks the
    owner, commits and updates the index. An item that is gone or
    unplaced is NOT_FOUND.

    Lock order: root, folder, file. The root lock orders this with moves,
    so the subtree read here cannot interleave with a move."""
    if item.kind == ItemKind.FOLDER:
        # A folder never leaves its root, so an unlocked read is safe.
        root_id = db_session.scalar(
            select(LibraryFolder.root_id).where(LibraryFolder.id == item.id)
        )
        if root_id is None:
            raise OnyxError(OnyxErrorCode.NOT_FOUND, "Folder not found")
        lock_folder(db_session, root_id)
        lock_folder(db_session, item.id)
        db_session.execute(
            update(LibraryFolder)
            .where(LibraryFolder.id == item.id)
            .values(searchable=searchable)
            .execution_options(synchronize_session="fetch")
        )
    else:
        root_id = db_session.scalar(
            select(ChatArtifact.root_id).where(ChatArtifact.id == item.id)
        )
        if root_id is None:
            raise OnyxError(OnyxErrorCode.NOT_FOUND, "File not found")
        lock_folder(db_session, root_id)
        # Read again under the root lock: a move may have changed it.
        folder_id = db_session.scalar(
            select(ChatArtifact.folder_id).where(ChatArtifact.id == item.id)
        )
        if folder_id is None:
            raise OnyxError(OnyxErrorCode.NOT_FOUND, "File not found")
        lock_folder(db_session, folder_id)
        updated = db_session.scalar(
            update(ChatArtifact)
            .where(ChatArtifact.id == item.id)
            .values(searchable=searchable)
            .returning(ChatArtifact.id)
            .execution_options(synchronize_session="fetch")
        )
        if updated is None:
            raise OnyxError(OnyxErrorCode.NOT_FOUND, "File not found")
    return list(
        db_session.scalars(select(ChatArtifact.id).where(files_in_subtree(item)))
    )


def change_searchable(
    db_session: Session, item: LibraryItemRef, searchable: bool
) -> SearchableChange:
    """`set_searchable`, plus the index status of the affected files. Off:
    each affected file is REMOVED. On: each affected REMOVED file that no
    folder on its path still hides is PENDING. Does not commit; after the
    commit the caller calls `chat_artifact_index.apply_searchable_change`."""
    affected = set_searchable(db_session, item, searchable)
    if not affected:
        return SearchableChange()
    affected_ids = ChatArtifact.id.in_(affected)
    if not searchable:
        return SearchableChange(
            removed_ids=_remove_from_search(db_session, affected_ids)
        )
    return SearchableChange(pending_ids=_return_to_search(db_session, affected_ids))


def update_item(
    db_session: Session,
    user: User,
    item: LibraryItemRef,
    *,
    name: str | None,
    searchable: bool | None,
) -> SearchableChange:
    """Rename `item` and set its Searchable flag, each when given, all or
    nothing. Checks that the user owns `item`, under the root lock. Does not commit; after
    the commit the caller calls `chat_artifact_index.apply_searchable_change`
    and sends a renamed file's indexing task. A move goes through
    move_items_for_user."""
    place = item_place(db_session, item)
    if place is None:
        raise item_not_found(item)
    # Every step below locks the root first, or a lock under it, so taking
    # the root here keeps the lock order across the steps.
    lock_roots(db_session, {place.root_id})
    require_owned_item(db_session, user, item)
    if name is not None:
        rename_item(db_session, item, name)
    if searchable is None:
        return SearchableChange()
    return change_searchable(db_session, item, searchable)
