"""The /library routes behind the Library page: the signed-in user's My
Library. Every route is owner only: another user's item, or one that does
not exist, is the same 404."""

import base64
import binascii
import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from sqlalchemy import Row
from sqlalchemy.orm import Session

from onyx.auth.permissions import require_permission
from onyx.db.chat import (
    append_copied_artifact_version,
    get_user_published_file,
    save_chat_artifact,
)
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import LibraryFileSource, LibraryItemKind, Permission
from onyx.db.library import (
    LibraryError,
    LibraryIndexChanges,
    LibraryInvalidOperation,
    LibraryItemRef,
    LibraryNameTaken,
    LibraryNotFound,
    LibraryPagePosition,
    collect_library_purge_targets__no_commit,
    count_library_items,
    create_library_folder__no_commit,
    get_library_file_row,
    get_library_root,
    get_owned_library_file,
    get_owned_library_folder,
    library_breadcrumb,
    library_root_id,
    list_library_child_folders,
    list_library_file_versions,
    list_library_folder_files,
    list_library_trash_files,
    list_library_trash_folders,
    list_recent_library_files,
    move_library_file__no_commit,
    move_library_folder__no_commit,
    purge_library_targets,
    rename_library_file__no_commit,
    rename_library_folder__no_commit,
    restore_library_items__no_commit,
    set_library_searchable__no_commit,
    trash_library_items__no_commit,
)
from onyx.db.models import ChatArtifact, LibraryFolder, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_processing.file_types import guess_mime_type
from onyx.indexing.chat_artifact_index import (
    delete_chat_artifacts_from_index,
    send_chat_artifact_index_tasks,
)
from onyx.library.models import (
    ArtifactNotFound,
    ArtifactUpload,
    ArtifactVersionConflict,
)
from onyx.server.features.library.models import (
    LIBRARY_PAGE_DEFAULT,
    LIBRARY_PAGE_MAX,
    CreateLibraryFolderRequest,
    LibraryBreadcrumbItem,
    LibraryFileDetail,
    LibraryFilePage,
    LibraryFileSnapshot,
    LibraryFileVersionSnapshot,
    LibraryFolderContents,
    LibraryFolderSnapshot,
    LibraryItemsRequest,
    LibraryOkResponse,
    LibraryRestoredItemSnapshot,
    LibraryRestoreResponse,
    LibraryRootResponse,
    LibrarySort,
    LibraryTrash,
    RestoreLibraryVersionRequest,
    UpdateLibraryFileRequest,
    UpdateLibraryFolderRequest,
)
from onyx.server.settings.store import load_settings

router = APIRouter(prefix="/library")


@contextmanager
def _library_errors() -> Iterator[None]:
    try:
        yield
    except LibraryNotFound as error:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, str(error)) from error
    except ArtifactNotFound as error:
        # The file was trashed or purged while the request ran.
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "File not found") from error
    except LibraryNameTaken as error:
        raise OnyxError(OnyxErrorCode.DUPLICATE_RESOURCE, str(error)) from error
    except LibraryError as error:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(error)) from error


def _apply_index_changes(changes: LibraryIndexChanges) -> None:
    """The search index work of a Library change, after its commit."""
    delete_chat_artifacts_from_index(changes.remove_ids)
    send_chat_artifact_index_tasks(changes.index_ids)


def _folder_snapshot(folder: LibraryFolder) -> LibraryFolderSnapshot:
    return LibraryFolderSnapshot(
        id=folder.id,
        name=folder.name,
        parent_id=folder.parent_id,
        searchable=folder.searchable,
        is_root=folder.parent_id is None,
        created_at=folder.created_at,
        updated_at=folder.updated_at,
        trashed_at=folder.trashed_at,
    )


def _file_snapshot(row: Row) -> LibraryFileSnapshot:
    return LibraryFileSnapshot(
        id=row.id,
        name=row.name,
        folder_id=row.folder_id,
        mime_type=row.file_type,
        size=row.file_size,
        updated_at=row.updated_at,
        version=row.version,
        file_id=row.file_id,
        thumbnail_file_id=row.thumbnail_file_id,
        chat_id=row.chat_session_id,
        uploaded=row.source == LibraryFileSource.UPLOAD,
        searchable=row.searchable,
        trashed_at=row.trashed_at,
    )


def _breadcrumb(folders: list[LibraryFolder]) -> list[LibraryBreadcrumbItem]:
    return [LibraryBreadcrumbItem(id=folder.id, name=folder.name) for folder in folders]


def _file_detail(
    db_session: Session, user_id: UUID, file: ChatArtifact
) -> LibraryFileDetail:
    row = get_library_file_row(db_session, file.id)
    if row is None or file.folder_id is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "File not found")
    with _library_errors():
        folder = get_owned_library_folder(db_session, user_id, file.folder_id)
    return LibraryFileDetail(
        file=_file_snapshot(row),
        breadcrumb=_breadcrumb(library_breadcrumb(db_session, folder)),
        versions=[
            LibraryFileVersionSnapshot(
                version=version.version,
                file_id=version.file_id,
                title=version.title,
                version_reason=version.version_reason,
                mime_type=version.file_type,
                size=version.file_size,
                thumbnail_file_id=version.thumbnail_file_id,
                chat_id=version.chat_session_id,
                created_at=version.created_at,
            )
            for version in list_library_file_versions(db_session, file.id)
        ],
    )


def _item_refs(request: LibraryItemsRequest) -> list[LibraryItemRef]:
    return [LibraryItemRef(kind=item.kind, id=item.id) for item in request.items]


@router.get("/root")
def get_library_root_folder(
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> LibraryRootResponse:
    root = get_library_root(db_session, user.id)
    folder_count, file_count = count_library_items(db_session, root.id)
    return LibraryRootResponse(
        folder=_folder_snapshot(root), folder_count=folder_count, file_count=file_count
    )


def _encode_cursor(parts: list[str | None]) -> str:
    return base64.urlsafe_b64encode(json.dumps(parts).encode()).decode()


def _decode_cursor(cursor: str, size: int) -> list[str | None]:
    try:
        parts = json.loads(base64.urlsafe_b64decode(cursor.encode()))
    except (ValueError, binascii.Error) as error:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Invalid cursor") from error
    if (
        not isinstance(parts, list)
        or len(parts) != size
        or not all(part is None or isinstance(part, str) for part in parts)
    ):
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Invalid cursor")
    return parts


def _sort_key_text(key: str | datetime) -> str:
    return key.isoformat() if isinstance(key, datetime) else key


def _position(
    key: str | None, item_id: str | None, by_name: bool
) -> LibraryPagePosition | None:
    """The page position that a cursor's key and id name; None for the
    start."""
    if key is None or item_id is None:
        return None
    try:
        return (key if by_name else datetime.fromisoformat(key), UUID(item_id))
    except ValueError as error:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Invalid cursor") from error


_Phase = Literal["folders", "files"]
_Lister = Callable[[LibraryPagePosition | None, int], list[Row]]


def _folders_then_files(
    cursor: str | None,
    limit: int,
    *,
    by_name: bool,
    list_folders: _Lister,
    list_files: _Lister,
) -> tuple[list[LibraryFolder], list[Row], str | None]:
    """One page of folders, then files, from the cursor `[phase, key, id]`:
    the folders after the position, and when they run out, the files from
    the start. Returns the folders, the file rows and the next cursor."""
    phase: _Phase = "folders"
    after: LibraryPagePosition | None = None
    if cursor is not None:
        raw_phase, key, item_id = _decode_cursor(cursor, 3)
        if raw_phase not in ("folders", "files"):
            raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Invalid cursor")
        phase = "files" if raw_phase == "files" else "folders"
        after = _position(key, item_id, by_name)
    folders: list[LibraryFolder] = []
    if phase == "folders":
        rows = list_folders(after, limit + 1)
        folders = [row[0] for row in rows[:limit]]
        if len(rows) > limit:
            last = rows[limit - 1]
            return (
                folders,
                [],
                _encode_cursor(
                    ["folders", _sort_key_text(last.sort_key), str(last[0].id)]
                ),
            )
        after = None
    room = limit - len(folders)
    files = list_files(after, room + 1)
    if len(files) <= room:
        return folders, files, None
    files = files[:room]
    last_file = files[-1] if files else None
    return (
        folders,
        files,
        _encode_cursor(
            [
                "files",
                None if last_file is None else _sort_key_text(last_file.sort_key),
                None if last_file is None else str(last_file.id),
            ]
        ),
    )


@router.get("/folders/{folder_id}")
def get_library_folder(
    folder_id: UUID,
    sort: LibrarySort = Query("recent"),
    cursor: str | None = Query(None, max_length=1000),
    limit: int = Query(LIBRARY_PAGE_DEFAULT, ge=1, le=LIBRARY_PAGE_MAX),
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> LibraryFolderContents:
    """One page of the folder's live child folders, then its live files,
    newest change first (`recent`) or by name. A trashed folder lists
    nothing: everything in it is trashed too, and the page shows it read
    only with its `trashed_at`."""
    with _library_errors():
        folder = get_owned_library_folder(db_session, user.id, folder_id)
    if folder.trashed_at is not None:
        return LibraryFolderContents(
            folder=_folder_snapshot(folder),
            breadcrumb=_breadcrumb(library_breadcrumb(db_session, folder)),
            folders=[],
            files=[],
            next_cursor=None,
        )
    by_name = sort == "name"
    folders, files, next_cursor = _folders_then_files(
        cursor,
        limit,
        by_name=by_name,
        list_folders=lambda after, most: list_library_child_folders(
            db_session, folder.id, sort_by_name=by_name, after=after, limit=most
        ),
        list_files=lambda after, most: list_library_folder_files(
            db_session, folder.id, sort_by_name=by_name, after=after, limit=most
        ),
    )
    return LibraryFolderContents(
        folder=_folder_snapshot(folder),
        breadcrumb=_breadcrumb(library_breadcrumb(db_session, folder)),
        folders=[_folder_snapshot(child) for child in folders],
        files=[_file_snapshot(row) for row in files],
        next_cursor=next_cursor,
    )


@router.get("/recent")
def get_recent_library_files(
    q: str | None = Query(None, max_length=200),
    sort: LibrarySort = Query("recent"),
    cursor: str | None = Query(None, max_length=1000),
    limit: int = Query(LIBRARY_PAGE_DEFAULT, ge=1, le=LIBRARY_PAGE_MAX),
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> LibraryFilePage:
    """The live files of the whole drive whose name holds `q`, newest change
    first (`recent`) or by name, a page at a time."""
    by_name = sort == "name"
    after = None
    if cursor is not None:
        key, item_id = _decode_cursor(cursor, 2)
        after = _position(key, item_id, by_name)
    rows = list_recent_library_files(
        db_session,
        library_root_id(user.id),
        query=q.strip() if q else None,
        sort_by_name=by_name,
        after=after,
        limit=limit + 1,
    )
    page = rows[:limit]
    return LibraryFilePage(
        items=[_file_snapshot(row) for row in page],
        next_cursor=_encode_cursor(
            [_sort_key_text(page[-1].sort_key), str(page[-1].id)]
        )
        if len(rows) > limit
        else None,
    )


@router.get("/files/{file_id}")
def get_library_file(
    file_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> LibraryFileDetail:
    with _library_errors():
        file = get_owned_library_file(db_session, user.id, file_id)
    return _file_detail(db_session, user.id, file)


@router.get("/trash")
def get_library_trash(
    cursor: str | None = Query(None, max_length=1000),
    limit: int = Query(LIBRARY_PAGE_DEFAULT, ge=1, le=LIBRARY_PAGE_MAX),
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> LibraryTrash:
    """One page of the items that the user moved to the Trash: folders,
    then files, newest trash first."""
    root_id = library_root_id(user.id)
    folders, files, next_cursor = _folders_then_files(
        cursor,
        limit,
        by_name=False,
        list_folders=lambda after, most: list_library_trash_folders(
            db_session, root_id, after=after, limit=most
        ),
        list_files=lambda after, most: list_library_trash_files(
            db_session, root_id, after=after, limit=most
        ),
    )
    return LibraryTrash(
        folders=[_folder_snapshot(folder) for folder in folders],
        files=[_file_snapshot(row) for row in files],
        next_cursor=next_cursor,
    )


@router.post("/folders")
def create_library_folder(
    request: CreateLibraryFolderRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> LibraryFolderSnapshot:
    with _library_errors():
        folder = create_library_folder__no_commit(
            db_session, user.id, request.parent_id, request.name
        )
        db_session.commit()
    return _folder_snapshot(folder)


def _upload_mime_type(name: str, sent: str | None) -> str:
    """The type the browser sent, else the type of the name's extension. A
    browser sends application/octet-stream for a type it does not know, such
    as .md or .docx on some systems."""
    if sent and sent != "application/octet-stream":
        return sent
    return guess_mime_type(name) or "application/octet-stream"


@router.post("/files")
def upload_library_file(
    file: UploadFile = File(...),
    folder_id: UUID | None = Form(None),
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> LibraryFileSnapshot:
    """Upload a file into `folder_id`, by default My Library, as a new file.
    A name that the folder has already gets a free one ("name (2)")."""
    name = (file.filename or "").strip().rsplit("/", 1)[-1]
    if not name:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "The file has no name")
    max_mb = load_settings().user_file_max_upload_size_mb
    max_bytes = max_mb * 1024 * 1024 if max_mb else None
    content = file.file.read(max_bytes + 1) if max_bytes else file.file.read()
    if max_bytes is not None and len(content) > max_bytes:
        raise OnyxError(
            OnyxErrorCode.PAYLOAD_TOO_LARGE,
            f"{name} is larger than the {max_mb} MB limit",
        )
    with _library_errors():
        saved = save_chat_artifact(
            content,
            name=name,
            mime_type=_upload_mime_type(name, file.content_type),
            title=None,
            thumbnail=None,
            preview_pdf=None,
            target=ArtifactUpload(owner_id=user.id),
            folder_id=folder_id,
            writer_user_id=user.id,
        )
    if saved.artifact_id is None:
        raise RuntimeError("Bug: an upload saved no file")
    send_chat_artifact_index_tasks([saved.artifact_id])
    row = get_library_file_row(db_session, saved.artifact_id)
    if row is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "File not found")
    return _file_snapshot(row)


@router.patch("/folders/{folder_id}")
def update_library_folder(
    folder_id: UUID,
    request: UpdateLibraryFolderRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> LibraryFolderSnapshot:
    changes = LibraryIndexChanges()
    with _library_errors():
        if request.name is not None:
            rename_library_folder__no_commit(
                db_session, user.id, folder_id, request.name
            )
        if request.parent_id is not None:
            moved = move_library_folder__no_commit(
                db_session, user.id, folder_id, request.parent_id
            )
            changes.remove_ids += moved.remove_ids
            changes.index_ids += moved.index_ids
        if request.searchable is not None:
            toggled = set_library_searchable__no_commit(
                db_session,
                user.id,
                LibraryItemRef(kind=LibraryItemKind.FOLDER, id=folder_id),
                request.searchable,
            )
            changes.remove_ids += toggled.remove_ids
            changes.index_ids += toggled.index_ids
        db_session.commit()
        folder = get_owned_library_folder(db_session, user.id, folder_id)
    _apply_index_changes(changes)
    return _folder_snapshot(folder)


@router.patch("/files/{file_id}")
def update_library_file(
    file_id: UUID,
    request: UpdateLibraryFileRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> LibraryFileSnapshot:
    changes = LibraryIndexChanges()
    with _library_errors():
        file = get_owned_library_file(db_session, user.id, file_id)
        if file.trashed_at is not None:
            raise LibraryInvalidOperation("A file in the Trash cannot be changed")
        if request.name is not None:
            rename_library_file__no_commit(db_session, user.id, file_id, request.name)
            changes.index_ids.append(file_id)
        if request.folder_id is not None:
            moved = move_library_file__no_commit(
                db_session, user.id, file_id, request.folder_id
            )
            changes.remove_ids += moved.remove_ids
            changes.index_ids += moved.index_ids
        if request.searchable is not None:
            toggled = set_library_searchable__no_commit(
                db_session,
                user.id,
                LibraryItemRef(kind=LibraryItemKind.FILE, id=file_id),
                request.searchable,
            )
            changes.remove_ids += toggled.remove_ids
            changes.index_ids += toggled.index_ids
        db_session.commit()
    _apply_index_changes(changes)
    row = get_library_file_row(db_session, file_id)
    if row is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "File not found")
    return _file_snapshot(row)


@router.post("/files/{file_id}/versions/{version}/restore")
def restore_library_file_version(
    file_id: UUID,
    version: int,
    request: RestoreLibraryVersionRequest | None = None,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> LibraryFileDetail:
    """Copy an older version as the file's newest version. With
    `expected_version`, a newer version saved meanwhile makes this a 409."""
    with _library_errors():
        file = get_owned_library_file(db_session, user.id, file_id)
    source = get_user_published_file(
        db_session, user.id, artifact_id=file_id, version=version
    )
    if source is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Version not found")
    db_session.commit()
    try:
        with _library_errors():
            append_copied_artifact_version(
                source,
                artifact_id=file_id,
                name=file.name or source.file_name,
                rename=False,
                title=source.title,
                expected_version=None if request is None else request.expected_version,
                version_reason=f"Restored v{version}",
                writer_user_id=user.id,
            )
    except ArtifactVersionConflict as error:
        raise OnyxError(
            OnyxErrorCode.CONFLICT,
            f"The file changed; its newest version is v{error.current_version}",
        ) from error
    send_chat_artifact_index_tasks([file_id])
    db_session.expire_all()
    with _library_errors():
        file = get_owned_library_file(db_session, user.id, file_id)
    return _file_detail(db_session, user.id, file)


@router.post("/trash")
def trash_library_items(
    request: LibraryItemsRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> LibraryOkResponse:
    with _library_errors():
        changes = trash_library_items__no_commit(
            db_session, user.id, _item_refs(request)
        )
        db_session.commit()
    _apply_index_changes(changes)
    return LibraryOkResponse()


@router.post("/trash/restore")
def restore_library_items(
    request: LibraryItemsRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> LibraryRestoreResponse:
    """Restore trashed items; a name that a live sibling took gets " (n)",
    so the response has each item's final name."""
    with _library_errors():
        result = restore_library_items__no_commit(
            db_session, user.id, _item_refs(request)
        )
        db_session.commit()
    _apply_index_changes(result)
    return LibraryRestoreResponse(
        items=[
            LibraryRestoredItemSnapshot(kind=item.kind, id=item.id, name=item.name)
            for item in result.restored
        ]
    )


@router.delete("/trash")
def delete_library_items_forever(
    request: LibraryItemsRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> LibraryOkResponse:
    """Delete items in the Trash for good, with every version and stored
    file. The file store deletes hold no lock and no transaction."""
    with _library_errors():
        targets = collect_library_purge_targets__no_commit(
            db_session, user.id, _item_refs(request)
        )
    db_session.commit()
    result = purge_library_targets(targets)
    delete_chat_artifacts_from_index(result.purged_ids)
    if result.failed_ids:
        raise OnyxError(
            OnyxErrorCode.SERVICE_UNAVAILABLE,
            "Some files could not be deleted yet. Try again shortly.",
        )
    return LibraryOkResponse()
