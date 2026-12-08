"""Request and response shapes of the /library routes. The frontend builds
against these; plans/library-research/api-contract.md names them."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from onyx.db.enums import LibraryItemKind
from onyx.db.library import LIBRARY_NAME_MAX_CHARS

# The most items one trash, restore or delete request names.
LIBRARY_ITEMS_MAX = 200
# The most items of one page of a folder, the Trash or the recent files.
LIBRARY_PAGE_MAX = 100
LIBRARY_PAGE_DEFAULT = 50

LibrarySort = Literal["recent", "name"]


class LibraryBreadcrumbItem(BaseModel):
    id: UUID
    name: str


class LibraryFolderSnapshot(BaseModel):
    id: UUID
    name: str
    parent_id: UUID | None
    searchable: bool
    is_root: bool
    created_at: datetime
    updated_at: datetime
    trashed_at: datetime | None


class LibraryFileSnapshot(BaseModel):
    id: UUID
    name: str
    folder_id: UUID
    mime_type: str | None
    size: int | None
    updated_at: datetime
    # The newest available version.
    version: int
    file_id: str
    thumbnail_file_id: str | None
    # The chat that made the file; None for an upload, or once that chat is
    # deleted.
    chat_id: UUID | None
    # The user uploaded it; it gets no new version.
    uploaded: bool
    searchable: bool
    trashed_at: datetime | None


class LibraryFileVersionSnapshot(BaseModel):
    version: int
    file_id: str
    title: str | None
    version_reason: str | None
    mime_type: str | None
    size: int | None
    thumbnail_file_id: str | None
    # The chat that wrote the version; None for a restore by a person.
    chat_id: UUID | None
    created_at: datetime


class LibraryRootResponse(BaseModel):
    folder: LibraryFolderSnapshot
    folder_count: int
    file_count: int


class LibraryFolderContents(BaseModel):
    """One page of a folder: its child folders first, then its files, each
    in the page's sort."""

    folder: LibraryFolderSnapshot
    breadcrumb: list[LibraryBreadcrumbItem]
    folders: list[LibraryFolderSnapshot]
    files: list[LibraryFileSnapshot]
    # None: no more items.
    next_cursor: str | None


class LibraryFilePage(BaseModel):
    items: list[LibraryFileSnapshot]
    next_cursor: str | None


class LibraryFileDetail(BaseModel):
    file: LibraryFileSnapshot
    # The folders that hold the file, root first.
    breadcrumb: list[LibraryBreadcrumbItem]
    versions: list[LibraryFileVersionSnapshot]


class LibraryTrash(BaseModel):
    """One page of the Trash: folders first, then files, each newest trash
    first."""

    folders: list[LibraryFolderSnapshot]
    files: list[LibraryFileSnapshot]
    # None: no more items.
    next_cursor: str | None


class LibraryItemReference(BaseModel):
    kind: LibraryItemKind
    id: UUID


class LibraryItemsRequest(BaseModel):
    items: list[LibraryItemReference] = Field(
        min_length=1, max_length=LIBRARY_ITEMS_MAX
    )


class LibraryOkResponse(BaseModel):
    pass


class LibraryRestoredItemSnapshot(LibraryItemReference):
    # The name it came back under: " (n)" when a live sibling took it.
    name: str


class LibraryRestoreResponse(BaseModel):
    # In request order.
    items: list[LibraryRestoredItemSnapshot]


class CreateLibraryFolderRequest(BaseModel):
    # None: the user's My Library root.
    parent_id: UUID | None = None
    name: str = Field(min_length=1, max_length=LIBRARY_NAME_MAX_CHARS)


class UpdateLibraryFolderRequest(BaseModel):
    name: str | None = Field(
        default=None, min_length=1, max_length=LIBRARY_NAME_MAX_CHARS
    )
    parent_id: UUID | None = None
    searchable: bool | None = None


class UpdateLibraryFileRequest(BaseModel):
    name: str | None = Field(
        default=None, min_length=1, max_length=LIBRARY_NAME_MAX_CHARS
    )
    folder_id: UUID | None = None
    searchable: bool | None = None


class RestoreLibraryVersionRequest(BaseModel):
    # The newest version the page showed; a newer one makes the restore 409.
    expected_version: int | None = None
