"""Where a save of db/chat.py:save_chat_artifact puts a file, and the owner
and folder locks it takes first. db/chat.py imports this module, so it must
not import onyx.db.chat."""

from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.db.chat_artifact_sql import artifact_has_version
from onyx.db.library_access import owns_chat_file, require_owned_item
from onyx.db.library_locks import lock_folder
from onyx.db.library_names import (
    name_taken,
    next_free_name,
    raise_if_taken,
    validate_item_name,
)
from onyx.db.library_types import ItemKind, LibraryItemRef, OnConflict
from onyx.db.models import ChatArtifact, LibraryFolder, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactInFolder,
    NameTaken,
)


class FolderPlacement(BaseModel):
    """Where an ArtifactInFolder save goes: the locked folder, and either the
    file that a replace adds a version to or the new file's name."""

    folder_id: UUID
    root_id: UUID
    ancestor_ids: list[UUID]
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
        existing_file_id=existing_file_id,
        name=name,
    )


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
    db_session: Session,
    user: User,
    artifact_id: UUID,
    *,
    for_model: bool,
    chat_session_id: UUID | None = None,
) -> None:
    """Lock the file's row, then check that `user` owns the file: a Library
    file of the user, or a chat file of `chat_session_id`, the user's chat
    that saves. `for_model`: Onyx saves for the user, so a deactivated user
    is refused."""
    db_session.execute(
        select(ChatArtifact.id).where(ChatArtifact.id == artifact_id).with_for_update()
    )
    if for_model and not user.is_active:
        raise OnyxError(OnyxErrorCode.INSUFFICIENT_PERMISSIONS, "You need access")
    if chat_session_id is not None and owns_chat_file(
        db_session, user, artifact_id, chat_session_id
    ):
        return
    require_owned_item(
        db_session, user, LibraryItemRef(kind=ItemKind.FILE, id=artifact_id)
    )
