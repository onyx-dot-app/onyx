"""Writes to Library files: saves of chat files to the Library, uploads,
restores and the Recent view, and the owner check that reads one file."""

from collections.abc import Collection
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import func, literal, select, update
from sqlalchemy.dialects.postgresql import ARRAY, array
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from onyx.db.chat import append_copied_artifact_version, save_chat_artifact
from onyx.db.chat_artifact_sql import (
    ARTIFACT_CHANGED_AT,
    artifact_has_available_version,
    artifact_has_version,
    select_newest_version,
)
from onyx.db.enums import ChatArtifactIndexStatus
from onyx.db.library_access import (
    has_no_library_access,
    owned_items,
    owns_chat_file,
    owns_item,
    require_owned_item,
)
from onyx.db.library_locks import lock_folder, lock_roots
from onyx.db.library_names import effective_file_name, next_free_name
from onyx.db.library_roots import ensure_my_files_root
from onyx.db.library_types import ItemKind, LibraryItemRef, OnConflict
from onyx.db.library_versions import list_versions
from onyx.db.library_views import owned_file_view, version_view
from onyx.db.models import ChatArtifact, LibraryFolder, LibraryView, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.utils import chat_output_file_type
from onyx.indexing.chat_artifact_index import send_chat_artifact_index_tasks
from onyx.server.features.library.models import (
    LibraryFileView,
    NameTakenOutcome,
    Rejected,
    Uploaded,
)
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactById,
    ArtifactInFolder,
    ArtifactNotFound,
    ArtifactVersionConflict,
    NameTaken,
    PublishedFile,
    artifact_extension,
)


def save_chat_file_to_library(
    db_session: Session, user: User, artifact_id: UUID, folder_id: UUID | None
) -> bool:
    """Put the user's chat file into the Library: into `folder_id`, a folder
    of the user's My files, or else the My files root, under its name, with
    " (2)" on a clash. The same row moves in, with its chat, path and
    versions. Commits, then sends the file's indexing task. False, with
    nothing changed: the file is in the user's Library already. NOT_FOUND:
    the file is not a chat file of a live root chat of the user, or the
    folder is not the user's."""
    not_found = OnyxError(OnyxErrorCode.NOT_FOUND, "File not found")
    if has_no_library_access(user):
        raise not_found
    # Lock order: the root, the folder, then the file.
    root_id = ensure_my_files_root(db_session, user.id)
    lock_roots(db_session, {root_id})
    folder = lock_folder(db_session, root_id if folder_id is None else folder_id)
    require_owned_item(
        db_session, user, LibraryItemRef(kind=ItemKind.FOLDER, id=folder.id)
    )
    file = db_session.execute(
        select(ChatArtifact.root_id, ChatArtifact.chat_session_id, ChatArtifact.path)
        .where(ChatArtifact.id == artifact_id, artifact_has_version())
        .with_for_update()
    ).one_or_none()
    if file is not None and file.root_id is not None:
        if not owns_item(
            db_session, user, LibraryItemRef(kind=ItemKind.FILE, id=artifact_id)
        ):
            raise not_found
        db_session.rollback()
        return False
    if (
        file is None
        or file.chat_session_id is None
        or file.path is None
        or not owns_chat_file(db_session, user, artifact_id, file.chat_session_id)
    ):
        raise not_found
    name = effective_file_name(db_session, artifact_id)
    if name is None:
        raise not_found
    db_session.execute(
        update(ChatArtifact)
        .where(ChatArtifact.id == artifact_id)
        .values(
            folder_id=folder.id,
            root_id=folder.root_id,
            ancestor_ids=[*folder.ancestor_ids, folder.id],
            name=next_free_name(db_session, folder.id, name, kind=ItemKind.FILE),
            updated_at=ARTIFACT_CHANGED_AT,
            index_status=ChatArtifactIndexStatus.PENDING,
            index_attempts=0,
        )
    )
    db_session.commit()
    send_chat_artifact_index_tasks([artifact_id])
    return True


def record_view(db_session: Session, user_id: UUID, artifact_id: UUID) -> None:
    """Set when the user last opened the file (Recent). Does not commit or
    check access."""
    # Not now(): a transaction that started earlier must not move the time back.
    stmt = pg_insert(LibraryView).values(
        user_id=user_id, file_id=artifact_id, last_opened_at=func.clock_timestamp()
    )
    db_session.execute(
        stmt.on_conflict_do_update(
            index_elements=[LibraryView.user_id, LibraryView.file_id],
            set_={
                "last_opened_at": func.greatest(
                    LibraryView.last_opened_at, stmt.excluded.last_opened_at
                )
            },
        )
    )


def restore_version(
    db_session: Session,
    user: User,
    artifact_id: UUID,
    version: int,
    *,
    expected_version: int,
) -> PublishedFile:
    """Copy `version` as the file's newest version, saved by `user`, who must
    own the file. The name stays; the title is the restored version's.
    Commits in its own session. CONFLICT (`stale_version_error`) when
    `expected_version` is not the newest. The caller sends the file's
    indexing task."""
    require_owned_item(
        db_session, user, LibraryItemRef(kind=ItemKind.FILE, id=artifact_id)
    )
    source = next(
        (
            candidate
            for candidate in list_versions(db_session, artifact_id)
            if candidate.version == version
        ),
        None,
    )
    if source is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Version not found")
    name = db_session.scalar(select_newest_version(artifact_id, "name"))
    if name is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "File not found")
    try:
        return append_copied_artifact_version(
            source,
            artifact_id=artifact_id,
            name=name,
            rename=False,
            title=source.title,
            expected_version=expected_version,
            version_reason=None,
            actor_user_id=user.id,
            restored_from_version=version,
        )
    except ArtifactVersionConflict as conflict:
        raise stale_version_error(db_session, user, artifact_id) from conflict


def stale_version_error(
    db_session: Session, user: User, artifact_id: UUID
) -> OnyxError:
    """The CONFLICT of a version write that named a version that is not the
    newest ("Changed since you opened it"). Its fields: `current_version`,
    `current` (the file) and `newest` (the newest version, so the web can
    name its author). All three describe one version, also when a save or a
    delete runs meanwhile."""
    db_session.expire_all()
    current = get_owned_file_view(db_session, user, artifact_id)
    newest = next(
        (
            version
            for version in list_versions(db_session, artifact_id)
            if version.version == current.newest_version
        ),
        None,
    )
    return OnyxError(
        OnyxErrorCode.CONFLICT,
        "The file changed since you opened it",
        extra={
            "current_version": current.newest_version,
            "current": current.model_dump(mode="json"),
            "newest": None
            if newest is None
            else version_view(newest).model_dump(mode="json"),
        },
    )


def get_owned_file_view(
    db_session: Session, user: User, artifact_id: UUID
) -> LibraryFileView:
    """`owned_file_view`; NOT_FOUND for a file that the user does not own."""
    view = owned_file_view(db_session, user, artifact_id)
    if view is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "File not found")
    return view


def attachable_files(
    db_session: Session, user: User, artifact_ids: Collection[UUID]
) -> dict[UUID, str]:
    """The name of each of these Library files that the user owns, by id. A
    file not yet in the Library, or with no available version, is left out."""
    refs = [LibraryItemRef(kind=ItemKind.FILE, id=item) for item in artifact_ids]
    owned = [ref.id for ref in owned_items(db_session, user, refs)]
    if not owned:
        return {}
    rows = db_session.execute(
        select(ChatArtifact.id, ChatArtifact.name).where(
            ChatArtifact.id.in_(owned),
            ChatArtifact.folder_id.is_not(None),
            artifact_has_available_version(),
        )
    )
    return {row.id: row.name for row in rows}


class AttachableFolder(BaseModel):
    name: str
    # (id, name) of the files under the folder, newest first.
    files: list[tuple[UUID, str]]
    more: int


def attachable_folders(
    db_session: Session, user: User, folder_ids: Collection[UUID], max_files: int
) -> dict[UUID, AttachableFolder]:
    """Each of these folders that the user owns, by id, with up to
    `max_files` of the files at any depth under it that have an available
    version."""
    refs = [LibraryItemRef(kind=ItemKind.FOLDER, id=item) for item in folder_ids]
    owned = [ref.id for ref in owned_items(db_session, user, refs)]
    if not owned:
        return {}
    folders = {
        row.id: AttachableFolder(name=row.name, files=[], more=0)
        for row in db_session.execute(
            select(LibraryFolder.id, LibraryFolder.name).where(
                LibraryFolder.id.in_(owned)
            )
        )
    }
    # One query for all folders: a file's ancestor_ids end with its folder.
    folder = (
        func.unnest(literal(list(folders), ARRAY(PGUUID(as_uuid=True))))
        .table_valued("id")
        .render_derived()
    )
    ranked = (
        select(
            folder.c.id.label("folder_id"),
            ChatArtifact.id,
            ChatArtifact.name,
            func.row_number()
            .over(
                partition_by=folder.c.id,
                order_by=(ChatArtifact.updated_at.desc(), ChatArtifact.id),
            )
            .label("rank"),
            func.count().over(partition_by=folder.c.id).label("total"),
        )
        .select_from(folder)
        .join(
            ChatArtifact,
            ChatArtifact.ancestor_ids.contains(array([folder.c.id])),
        )
        .where(artifact_has_available_version())
        .subquery("ranked")
    )
    for row in db_session.execute(
        select(ranked)
        .where(ranked.c.rank <= max_files)
        .order_by(ranked.c.folder_id, ranked.c.rank)
    ):
        found = folders[row.folder_id]
        found.files.append((row.id, row.name))
        found.more = row.total - len(found.files)
    return folders


def upload_file(
    db_session: Session,
    user: User,
    folder_id: UUID,
    content: bytes,
    *,
    name: str,
    on_conflict: OnConflict,
) -> Uploaded | NameTakenOutcome:
    """Save an upload as a file named `name` in a folder that the user owns
    (save_chat_artifact checks it under the folder lock). On a taken name,
    ASK gives NameTakenOutcome, REPLACE adds a version to that file and
    KEEP_BOTH adds " (2)". Commits in its own session; the caller sends the
    file's indexing task."""
    # The folder stores the trimmed name, and its suffix gives the type.
    name = name.strip()
    try:
        saved = save_chat_artifact(
            content,
            name=name,
            mime_type=chat_output_file_type(name),
            title=None,
            thumbnail=None,
            preview_pdf=None,
            target=ArtifactInFolder(
                folder_id=folder_id, name=name, on_conflict=on_conflict
            ),
            actor_user_id=user.id,
        )
    except NameTaken as taken:
        return NameTakenOutcome(
            existing=get_owned_file_view(db_session, user, taken.existing_file_id)
        )
    except ArtifactNotFound as error:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, str(error)) from error
    if saved.artifact_id is None:
        raise RuntimeError("A save into a folder always sets the artifact")
    # The save committed in its own session.
    db_session.expire_all()
    return Uploaded(file=get_owned_file_view(db_session, user, saved.artifact_id))


def upload_version(
    db_session: Session,
    user: User,
    artifact_id: UUID,
    content: bytes,
    *,
    upload_name: str,
    expected_version: int,
) -> Uploaded | Rejected:
    """Save an upload as the newest version of a file that the user owns
    (save_chat_artifact checks it under the file lock). The name stays, so
    an upload with another extension is Rejected. CONFLICT
    (`stale_version_error`) when `expected_version` is not the newest.
    Commits in its own session; the caller sends the file's indexing task."""
    # First, as the refusals below give the file's name.
    require_owned_item(
        db_session, user, LibraryItemRef(kind=ItemKind.FILE, id=artifact_id)
    )
    name = effective_file_name(db_session, artifact_id)
    if name is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "File not found")
    extension = artifact_extension(name)
    if artifact_extension(upload_name) != extension:
        return Rejected(
            reason=f"A new version of {name} must "
            + (
                "have no extension"
                if extension is None
                else f"be a {'.' + extension} file"
            )
        )
    try:
        save_chat_artifact(
            content,
            name=name,
            mime_type=chat_output_file_type(name),
            title=None,
            thumbnail=None,
            preview_pdf=None,
            target=ArtifactById(artifact_id=artifact_id),
            expected_version=expected_version,
            actor_user_id=user.id,
        )
    except ArtifactVersionConflict as conflict:
        raise stale_version_error(db_session, user, artifact_id) from conflict
    except ArtifactNotFound as error:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, str(error)) from error
    db_session.expire_all()
    return Uploaded(file=get_owned_file_view(db_session, user, artifact_id))
