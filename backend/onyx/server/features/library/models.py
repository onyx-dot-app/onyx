from datetime import datetime
from enum import Enum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from onyx.db.enums import LibraryChangeStatus
from onyx.db.library_types import ItemKind, LibraryItemRef
from onyx.library.collab.formats.base import UnitChange

LIBRARY_MAX_PAGE_SIZE = 200
# The highest 0-based page a list route takes. page * page_size is the SQL
# OFFSET, a bigint: an unbounded page made Postgres raise out of range.
LIBRARY_MAX_PAGE = 1_000_000
# The version column is a 32-bit integer.
MAX_VERSION_NUMBER = 2**31 - 1
# The most items one write request (move, delete) takes.
LIBRARY_MAX_BATCH_ITEMS = 200
# Suggested files on the Library home.
LIBRARY_SUGGESTED_COUNT = 3
LIBRARY_SUGGESTED_DAYS = 14


class LibrarySort(str, Enum):
    NAME = "name"
    UPDATED = "updated"
    SIZE = "size"


class LibraryCrumb(BaseModel):
    id: UUID
    name: str


class LibraryOwner(BaseModel):
    id: UUID
    email: str
    # Preferred name, else full name; None when the user has neither.
    name: str | None = None


class LibraryChild(BaseModel):
    kind: ItemKind
    id: UUID
    name: str
    updated_at: datetime
    size: int | None
    mime_type: str | None
    # The newest version's stored file, for a download link; None for a folder.
    file_id: str | None
    # Search finds it: its own flag and every folder above it are on.
    searchable: bool
    # The nearest folder above it whose Searchable is off; None when none is.
    searchable_off_by_folder: LibraryCrumb | None = None
    # The path to the parent (same rule as the breadcrumb).
    location: list[LibraryCrumb] = Field(default_factory=list)
    # The newest version's thumbnail, served by /chat/file; None for a folder.
    thumbnail_file_id: str | None = None
    # The newest version; None for a folder.
    newest_version: int | None = None
    newest_made_by_onyx: bool = False
    newest_author: LibraryOwner | None = None


class LibraryFolderView(BaseModel):
    id: UUID
    name: str
    is_root: bool
    parent_id: UUID | None
    # Search finds it: its own flag and every folder above it are on.
    searchable: bool
    # The nearest folder above it whose Searchable is off; None when none is.
    searchable_off_by_folder: LibraryCrumb | None = None
    breadcrumb: list[LibraryCrumb]


class LibraryFileView(BaseModel):
    id: UUID
    name: str
    folder_id: UUID
    newest_version: int
    file_id: str
    size: int
    mime_type: str
    updated_at: datetime
    # Search finds it: its own flag and every folder above it are on.
    searchable: bool
    # The nearest folder above it whose Searchable is off; None when none is.
    searchable_off_by_folder: LibraryCrumb | None = None
    breadcrumb: list[LibraryCrumb]
    # Set only when the viewer can read the chat.
    origin_chat_id: UUID | None
    # The origin chat is the viewer's own, so Ask Onyx goes back to it.
    origin_chat_owned: bool = False


class _VersionFields(BaseModel):
    version: int
    file_id: str
    size: int
    created_at: datetime
    created_by: LibraryOwner | None
    made_by_onyx: bool
    # The user that Onyx saved the version for; None for any other save.
    on_behalf_of: LibraryOwner | None
    restored_from_version: int | None


class LibraryVersionView(_VersionFields):
    title: str | None
    reason: str | None
    # The chat that published the version; set only when the viewer can read it.
    chat_id: UUID | None = None


class LibraryFileChangeView(BaseModel):
    """What a co-editing save changed. It does not name the chat of the save."""

    status: LibraryChangeStatus
    base_version: int | None
    merged_over_version: int | None
    format_name: str
    # Text that the agent wrote; the owner sees it in the feed.
    purpose: str | None
    changes: list[UnitChange]
    # Number of changes before the cap.
    changes_total: int


class LibraryFeedEntryView(_VersionFields):
    # None: the save recorded no change (an upload, a restore).
    change: LibraryFileChangeView | None


class LibraryFileFeedView(BaseModel):
    # None: the file has no available version.
    newest_version: int | None
    # Versions after `after` that are older than `entries` (left out by `limit`).
    skipped: int
    # Oldest first.
    entries: list[LibraryFeedEntryView]


class CreateFolderRequest(BaseModel):
    parent_id: UUID
    name: str


class PatchItemRequest(BaseModel):
    # Forbid: an old client that sends parent_id must get 422, not a silent
    # no-move. POST /move moves items.
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    searchable: bool | None = None


class MoveRequest(BaseModel):
    items: list[LibraryItemRef] = Field(max_length=LIBRARY_MAX_BATCH_ITEMS)
    target_folder_id: UUID


class ItemsRequest(BaseModel):
    items: list[LibraryItemRef] = Field(max_length=LIBRARY_MAX_BATCH_ITEMS)


class DeletedItems(BaseModel):
    # The files that the delete took, also those inside deleted folders.
    file_ids: list[UUID]


class RestoreRequest(BaseModel):
    expected_version: int


class SaveToLibraryRequest(BaseModel):
    # None: the top of the user's My files.
    folder_id: UUID | None = None


class Uploaded(BaseModel):
    status: Literal["uploaded"] = "uploaded"
    file: LibraryFileView


class NameTakenOutcome(BaseModel):
    status: Literal["name_taken"] = "name_taken"
    existing: LibraryFileView


class Rejected(BaseModel):
    """The file type or size is not allowed."""

    status: Literal["rejected"] = "rejected"
    reason: str


UploadOutcome = Annotated[
    Uploaded | NameTakenOutcome | Rejected,
    Field(discriminator="status"),
]
