"""Writes to Library files: uploads, restores and the Recent view, and the
owner check that reads one file."""

from collections.abc import Collection
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import func, literal, select
from sqlalchemy.dialects.postgresql import ARRAY, array
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from onyx.db.chat import append_copied_artifact_version, save_chat_artifact
from onyx.db.chat_artifact_sql import select_newest_version
from onyx.db.library_access import owned_items, require_owned_item
from onyx.db.library_names import effective_file_name
from onyx.db.library_types import ItemKind, LibraryItemRef, OnConflict
from onyx.db.library_versions import list_versions
from onyx.db.library_views import owned_file_view, version_view
from onyx.db.models import ChatArtifact, LibraryFolder, LibraryView, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.utils import chat_output_file_type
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


def record_view(db_session: Session, user_id: UUID, artifact_id: UUID) -> None:
    """Set when the user last opened the file (Recent). Does not commit or
    check access."""
    stmt = (
        pg_insert(LibraryView)
        .values(user_id=user_id, file_id=artifact_id, last_opened_at=func.now())
        .on_conflict_do_update(
            index_elements=[LibraryView.user_id, LibraryView.file_id],
            set_={"last_opened_at": func.now()},
        )
    )
    db_session.execute(stmt)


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
        raise stale_version_error(
            db_session, user, artifact_id, conflict.current_version
        ) from conflict


def stale_version_error(
    db_session: Session, user: User, artifact_id: UUID, current_version: int
) -> OnyxError:
    """The CONFLICT of a version write that named a version that is not the
    newest ("Changed since you opened it"). Its fields: `current_version`,
    `current` (the file) and `newest` (the newest version, so the web can
    name its author)."""
    db_session.expire_all()
    current = get_owned_file_view(db_session, user, artifact_id)
    newest = next(iter(list_versions(db_session, artifact_id, limit=1)), None)
    return OnyxError(
        OnyxErrorCode.CONFLICT,
        "The file changed since you opened it",
        extra={
            "current_version": current_version,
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
    file not yet in the Library is left out."""
    refs = [LibraryItemRef(kind=ItemKind.FILE, id=item) for item in artifact_ids]
    owned = [ref.id for ref in owned_items(db_session, user, refs)]
    if not owned:
        return {}
    rows = db_session.execute(
        select(ChatArtifact.id, ChatArtifact.name).where(
            ChatArtifact.id.in_(owned),
            ChatArtifact.folder_id.is_not(None),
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
    `max_files` of the files at any depth under it."""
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
        raise stale_version_error(
            db_session, user, artifact_id, conflict.current_version
        ) from conflict
    except ArtifactNotFound as error:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, str(error)) from error
    db_session.expire_all()
    return Uploaded(file=get_owned_file_view(db_session, user, artifact_id))
