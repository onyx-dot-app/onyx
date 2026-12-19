"""Where a save of db/chat.py:save_chat_artifact puts a file in the Library,
and the owner and folder locks it takes first. db/chat.py imports this
module, so it must not import onyx.db.chat."""

from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.db.chat_artifact_sql import artifact_has_version, in_drive_of
from onyx.db.library_access import require_owned_item
from onyx.db.library_locks import lock_folder
from onyx.db.library_names import (
    name_taken,
    next_free_name,
    raise_if_taken,
    validate_item_name,
)
from onyx.db.library_roots import ensure_my_files_root
from onyx.db.library_types import ItemKind, LibraryItemRef, OnConflict
from onyx.db.models import ChatArtifact, ChatSession, LibraryFolder, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactAtPath,
    ArtifactInFolder,
    NameTaken,
)


class FolderPlacement(BaseModel):
    """Where an ArtifactInFolder save goes: the locked folder, and either the
    file that a replace adds a version to or the new file's name."""

    folder_id: UUID
    root_id: UUID
    ancestor_ids: list[UUID]
    searchable: bool
    existing_file_id: UUID | None
    name: str


def place_in_folder(
    db_session: Session, actor: User, target: ArtifactInFolder
) -> FolderPlacement:
    """Check that `actor` owns the folder; lock it, and resolve a name clash
    by `target.on_conflict`."""
    folder = lock_folder(db_session, target.folder_id)
    require_owned_item(
        db_session, actor, LibraryItemRef(kind=ItemKind.FOLDER, id=target.folder_id)
    )
    name = validate_item_name(target.name)
    existing_file_id: UUID | None = None
    taken = name_taken(db_session, folder.id, name)
    if taken is not None:
        if target.on_conflict == OnConflict.KEEP_BOTH:
            name = next_free_name(db_session, folder.id, name, kind=ItemKind.FILE)
        elif taken.kind == ItemKind.FOLDER:
            raise OnyxError(
                OnyxErrorCode.CONFLICT, f"A folder named {name!r} is in this folder"
            )
        elif target.on_conflict == OnConflict.ASK:
            raise NameTaken(taken.id)
        else:
            existing_file_id = taken.id
    return FolderPlacement(
        folder_id=folder.id,
        root_id=folder.root_id,
        ancestor_ids=list(folder.ancestor_ids),
        searchable=folder.searchable,
        existing_file_id=existing_file_id,
        name=name,
    )


class RootPlacement(BaseModel):
    """The locked My files root that a new chat file goes in."""

    folder_id: UUID
    searchable: bool


def lock_root_for_new_chat_file(
    db_session: Session, target: ArtifactAtPath
) -> RootPlacement | None:
    """For a publish that makes a new file at `target`, the chat owner's My
    files root, locked. None: a file is already at the path, or the chat has
    no owner."""
    owner_id = db_session.scalar(
        select(ChatSession.user_id).where(ChatSession.id == target.chat_session_id)
    )

    def file_at_path() -> bool:
        return (
            chat_file_at_path(
                db_session, chat_session_id=target.chat_session_id, path=target.path
            )
            is not None
        )

    # Most publishes add a version to a file, and need no root lock.
    if owner_id is None or file_at_path():
        return None
    root = lock_folder(db_session, ensure_my_files_root(db_session, owner_id))
    # A concurrent publish at the path can commit while this one waits.
    if file_at_path():
        return None
    return RootPlacement(folder_id=root.id, searchable=root.searchable)


def chat_file_at_path(
    db_session: Session, *, chat_session_id: UUID, path: str
) -> UUID | None:
    """The file that a publish of the chat at `path` (absolute and
    normalized) adds a version to: the chat's file there that has a
    version. None: the publish makes a new file."""
    return db_session.scalar(
        select(ChatArtifact.id).where(
            ChatArtifact.chat_session_id == chat_session_id,
            ChatArtifact.path == path,
            artifact_has_version(),
        )
    )


def chat_publish_file_in_folder(
    db_session: Session, *, user_id: UUID, folder_id: UUID, name: str
) -> UUID | None:
    """The file that a chat publish of `name` into `folder_id` with
    OnConflict.REPLACE adds a version to: the file of that name, in a folder
    of the user's My files. None: the save decides (`place_in_folder`)."""
    owned = db_session.scalar(
        select(LibraryFolder.id).where(
            LibraryFolder.id == folder_id, in_drive_of(user_id, LibraryFolder.root_id)
        )
    )
    if owned is None:
        return None
    try:
        taken = name_taken(db_session, folder_id, validate_item_name(name))
    except OnyxError:
        return None
    return taken.id if taken is not None and taken.kind == ItemKind.FILE else None


def lock_folder_for_rename(
    db_session: Session, artifact_id: UUID, name: str, *, rename: bool
) -> UUID | None:
    """Before a rename: lock the file's folder (the lock order is folder,
    then file) and check the name. None without a rename or a folder."""
    if not rename:
        return None
    folder_id = db_session.scalar(
        select(ChatArtifact.folder_id).where(ChatArtifact.id == artifact_id)
    )
    if folder_id is None:
        return None
    db_session.execute(
        select(LibraryFolder.id).where(LibraryFolder.id == folder_id).with_for_update()
    )
    raise_if_taken(
        db_session,
        folder_id,
        name,
        exclude=LibraryItemRef(kind=ItemKind.FILE, id=artifact_id),
    )
    return folder_id


def require_owner_under_lock(
    db_session: Session, user: User, artifact_id: UUID, *, for_model: bool
) -> None:
    """Lock the file's row, then check that `user` owns the file.
    `for_model`: Onyx saves for the user, so a deactivated user is
    refused."""
    db_session.execute(
        select(ChatArtifact.id).where(ChatArtifact.id == artifact_id).with_for_update()
    )
    if for_model and not user.is_active:
        raise OnyxError(OnyxErrorCode.INSUFFICIENT_PERMISSIONS, "You need access")
    require_owned_item(
        db_session, user, LibraryItemRef(kind=ItemKind.FILE, id=artifact_id)
    )
