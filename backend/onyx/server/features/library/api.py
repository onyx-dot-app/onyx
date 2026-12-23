from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile
from sqlalchemy.orm import Session

from onyx.auth.permissions import require_permission
from onyx.configs import app_configs
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import Permission
from onyx.db.library_access import require_owned_item
from onyx.db.library_changes import (
    DEFAULT_FEED_LIMIT,
    MAX_FEED_LIMIT,
    list_file_feed,
)
from onyx.db.library_delete import purge_items, require_deletable_items
from onyx.db.library_files import (
    get_owned_file_view,
    record_view,
    restore_version,
    save_chat_file_to_library,
    upload_file,
    upload_version,
)
from onyx.db.library_folders import (
    create_folder,
    get_owned_folder,
    move_items_for_user,
    update_item,
)
from onyx.db.library_listing import (
    library_children,
    list_children,
    list_recent,
    list_suggested,
    search_names,
)
from onyx.db.library_names import MAX_NAME_CHARS
from onyx.db.library_types import ItemKind, LibraryItemRef, OnConflict
from onyx.db.library_versions import list_versions
from onyx.db.library_views import (
    create_drives,
    feed_view,
    folder_view,
    list_drives,
    version_views,
)
from onyx.db.models import User
from onyx.db.utils import SortOrder
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.indexing.chat_artifact_index import (
    apply_searchable_change,
    send_chat_artifact_index_tasks,
)
from onyx.server.documents.models import PaginatedReturn
from onyx.server.features.library.models import (
    LIBRARY_MAX_PAGE,
    LIBRARY_MAX_PAGE_SIZE,
    MAX_VERSION_NUMBER,
    CreateFolderRequest,
    DeletedItems,
    ItemsRequest,
    LibraryChild,
    LibraryFileFeedView,
    LibraryFileView,
    LibraryFolderView,
    LibrarySort,
    LibraryVersionView,
    MoveRequest,
    PatchItemRequest,
    Rejected,
    RestoreRequest,
    SaveToLibraryRequest,
    Uploaded,
    UploadOutcome,
)
from onyx.server.features.projects.projects_file_utils import (
    categorize_uploaded_files,
)


def require_library_enabled() -> None:
    """NOT_FOUND for every route when the Library is off, the answer for a
    route that does not exist."""
    if not app_configs.LIBRARY_ENABLED:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Not found")


router = APIRouter(prefix="/library", dependencies=[Depends(require_library_enabled)])


@router.get("/drives")
def get_drives(
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[LibraryFolderView]:
    """The user's drives (My files). Empty until `POST /drives` makes My
    files."""
    return list_drives(db_session, user)


@router.post("/drives")
def post_drives(
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[LibraryFolderView]:
    """Create the user's My files if it does not exist, then return the
    drives. A repeated call changes nothing."""
    drives = create_drives(db_session, user)
    db_session.commit()
    return drives


@router.get("/folders/{folder_id}")
def get_library_folder(
    folder_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> LibraryFolderView:
    folder = get_owned_folder(db_session, user, folder_id)
    return folder_view(db_session, user, folder)


@router.get("/folders/{folder_id}/children")
def get_library_folder_children(
    folder_id: UUID,
    page: int = Query(0, ge=0, le=LIBRARY_MAX_PAGE),
    page_size: int = Query(50, ge=1, le=LIBRARY_MAX_PAGE_SIZE),
    sort: LibrarySort = Query(LibrarySort.NAME),
    order: SortOrder = Query(SortOrder.ASC),
    kind: ItemKind | None = Query(None),
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> PaginatedReturn[LibraryChild]:
    """One page (0-based) of the folder's live items, folders first. `kind`
    keeps only that kind."""
    # list_children checks that the user owns the folder.
    items, total = list_children(
        db_session,
        user,
        folder_id,
        page=page,
        page_size=page_size,
        sort=sort,
        order=order,
        kind=kind,
    )
    return PaginatedReturn(items=items, total_items=total)


@router.get("/files/{file_id}")
def get_library_file(
    file_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> LibraryFileView:
    """The file. It records no view: `POST /files/{file_id}/view` does."""
    return get_owned_file_view(db_session, user, file_id)


@router.post("/files/{file_id}/view", status_code=204)
def post_library_file_view(
    file_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    """Record that the user opened the file (Recent). The
    file page calls it; a chat card that only shows the file does not."""
    require_owned_item(db_session, user, LibraryItemRef(kind=ItemKind.FILE, id=file_id))
    record_view(db_session, user.id, file_id)
    db_session.commit()


@router.post("/files/{file_id}/save")
def save_file_to_library(
    file_id: UUID,
    request: SaveToLibraryRequest | None = None,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> LibraryFileView:
    """Save a chat file to the Library: the same file, with its versions,
    goes into `folder_id`, or the top of My files, and search can find it.
    The user must own the chat that published the file. A file that is in
    the user's Library already stays where it is. 404 for a file that is not
    the user's, and for a folder that is not the user's."""
    save_chat_file_to_library(
        db_session, user, file_id, None if request is None else request.folder_id
    )
    db_session.expire_all()
    return get_owned_file_view(db_session, user, file_id)


@router.get("/files/{file_id}/versions")
def get_library_file_versions(
    file_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[LibraryVersionView]:
    """The file's available versions, newest first."""
    require_owned_item(db_session, user, LibraryItemRef(kind=ItemKind.FILE, id=file_id))
    return version_views(db_session, user, list_versions(db_session, file_id))


@router.get("/files/{file_id}/feed")
def get_library_file_feed(
    file_id: UUID,
    response: Response,
    after: int | None = Query(None, ge=0, le=MAX_VERSION_NUMBER),
    limit: int = Query(DEFAULT_FEED_LIMIT, ge=1, le=MAX_FEED_LIMIT),
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> LibraryFileFeedView:
    """The file's newest version and its versions after `after`, oldest
    first, each with what it changed. A viewer polls it: it records no view.
    Without `after`, the one entry is the newest version."""
    require_owned_item(db_session, user, LibraryItemRef(kind=ItemKind.FILE, id=file_id))
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Vary"] = "Cookie"
    return feed_view(
        list_file_feed(db_session, file_id=file_id, after_version=after, limit=limit)
    )


@router.get("/recent")
def get_library_recent(
    page: int = Query(0, ge=0, le=LIBRARY_MAX_PAGE),
    page_size: int = Query(50, ge=1, le=LIBRARY_MAX_PAGE_SIZE),
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> PaginatedReturn[LibraryChild]:
    """Files the user opened or saved and still own, newest first."""
    items, total = list_recent(db_session, user, page=page, page_size=page_size)
    return PaginatedReturn(items=items, total_items=total)


@router.get("/suggested")
def get_library_suggested(
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[LibraryChild]:
    """Files Onyx changed lately, filled with the user's own."""
    return list_suggested(db_session, user)


@router.get("/search")
def search_library(
    q: str = Query(..., max_length=MAX_NAME_CHARS),
    page: int = Query(0, ge=0, le=LIBRARY_MAX_PAGE),
    page_size: int = Query(50, ge=1, le=LIBRARY_MAX_PAGE_SIZE),
    sort: Literal["name", "relevance"] = "name",
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> PaginatedReturn[LibraryChild]:
    """The user's items whose name holds each word of `q`: folders first,
    then by name; or, with `sort=relevance` (the chat's `@` menu), names
    that start with `q` first, then the newest."""
    items, total = search_names(
        db_session,
        user,
        q,
        page=page,
        page_size=page_size,
        by_relevance=sort == "relevance",
    )
    return PaginatedReturn(items=items, total_items=total)


@router.post("/folders")
def create_library_folder(
    request: CreateFolderRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> LibraryFolderView:
    """Create a folder in a folder that the user owns."""
    parent = get_owned_folder(db_session, user, request.parent_id)
    folder = create_folder(
        db_session, parent=parent, name=request.name, actor_id=user.id
    )
    db_session.commit()
    return folder_view(db_session, user, folder)


def _apply_patch(
    db_session: Session, user: User, item: LibraryItemRef, request: PatchItemRequest
) -> None:
    change = update_item(
        db_session,
        user,
        item,
        name=request.name,
        searchable=request.searchable,
    )
    db_session.commit()
    db_session.expire_all()
    apply_searchable_change(
        change,
        renamed_file_id=item.id
        if item.kind == ItemKind.FILE and request.name is not None
        else None,
    )


@router.patch("/folders/{folder_id}")
def patch_library_folder(
    folder_id: UUID,
    request: PatchItemRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> LibraryFolderView:
    """Rename or set Searchable on a folder."""
    _apply_patch(
        db_session, user, LibraryItemRef(kind=ItemKind.FOLDER, id=folder_id), request
    )
    folder = get_owned_folder(db_session, user, folder_id)
    return folder_view(db_session, user, folder)


@router.patch("/files/{file_id}")
def patch_library_file(
    file_id: UUID,
    request: PatchItemRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> LibraryFileView:
    """Rename or set Searchable on a file."""
    _apply_patch(
        db_session, user, LibraryItemRef(kind=ItemKind.FILE, id=file_id), request
    )
    return get_owned_file_view(db_session, user, file_id)


@router.post("/move")
def move_library_items(
    request: MoveRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[LibraryChild]:
    """Move the items into the target folder, all or nothing. The user must
    own each item and the target."""
    items = list(dict.fromkeys(request.items))
    change = move_items_for_user(db_session, user, items, request.target_folder_id)
    db_session.commit()
    apply_searchable_change(change)
    return library_children(db_session, user, items)


def _read_upload(
    db_session: Session, upload: UploadFile
) -> tuple[str, bytes] | Rejected:
    """The upload's name and content, or why its type or size is not allowed
    (the project upload rules, without the token limit)."""
    categorized = categorize_uploaded_files(
        [upload], db_session, check_token_limit=False
    )
    if categorized.rejected:
        return Rejected(reason=categorized.rejected[0].reason)
    if upload.filename is None:
        raise RuntimeError("categorize_uploaded_files rejects a file with no name")
    upload.file.seek(0)
    return upload.filename, upload.file.read()


@router.post("/files")
def upload_library_file(
    folder_id: UUID = Form(...),
    on_conflict: OnConflict = Form(OnConflict.ASK),
    file: UploadFile = File(...),
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> UploadOutcome:
    """Upload one file into a folder that the user owns."""
    require_owned_item(
        db_session, user, LibraryItemRef(kind=ItemKind.FOLDER, id=folder_id)
    )
    read = _read_upload(db_session, file)
    if isinstance(read, Rejected):
        return read
    name, content = read
    outcome = upload_file(
        db_session, user, folder_id, content, name=name, on_conflict=on_conflict
    )
    if isinstance(outcome, Uploaded):
        send_chat_artifact_index_tasks([outcome.file.id])
    return outcome


@router.post("/files/{file_id}/versions")
def upload_library_file_version(
    file_id: UUID,
    expected_version: int = Form(...),
    file: UploadFile = File(...),
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> UploadOutcome:
    """Upload a new version of a file that the user owns. 409 with
    `current_version`, `current` (the file) and `newest` (its newest
    version) when `expected_version` is not the file's newest version."""
    require_owned_item(db_session, user, LibraryItemRef(kind=ItemKind.FILE, id=file_id))
    read = _read_upload(db_session, file)
    if isinstance(read, Rejected):
        return read
    name, content = read
    outcome = upload_version(
        db_session,
        user,
        file_id,
        content,
        upload_name=name,
        expected_version=expected_version,
    )
    if isinstance(outcome, Uploaded):
        send_chat_artifact_index_tasks([file_id])
    return outcome


@router.post("/files/{file_id}/versions/{version}/restore")
def restore_library_file_version(
    file_id: UUID,
    version: int,
    request: RestoreRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> LibraryFileView:
    """Copy the version as the file's newest version. 409 with
    `current_version`, `current` (the file) and `newest` (its newest
    version) when `expected_version` is not the newest."""
    restore_version(
        db_session,
        user,
        file_id,
        version,
        expected_version=request.expected_version,
    )
    send_chat_artifact_index_tasks([file_id])
    db_session.expire_all()
    return get_owned_file_view(db_session, user, file_id)


@router.post("/delete")
def delete_library_items(
    request: ItemsRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> DeletedItems:
    """Delete the items with everything inside them for good. The user must
    own each item; the check is all or nothing. Gives the deleted files, so
    the web closes their tabs."""
    items = list(dict.fromkeys(request.items))
    require_deletable_items(db_session, user, items)
    # purge_items uses its own sessions; end this read first.
    db_session.commit()
    return DeletedItems(file_ids=purge_items(items))
