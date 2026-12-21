from datetime import datetime
from enum import Enum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ItemKind(str, Enum):
    FILE = "file"
    FOLDER = "folder"


class LibraryItemRef(BaseModel):
    # Frozen so it is hashable and can be a dict key.
    model_config = ConfigDict(frozen=True)

    kind: ItemKind
    id: UUID


class OnConflict(str, Enum):
    ASK = "ask"
    REPLACE = "replace"
    KEEP_BOTH = "keep_both"


class LibraryVersion(BaseModel):
    """One available version of a Library file (library_versions.list_versions)."""

    version: int
    file_id: str
    mime_type: str
    size: int
    title: str | None
    reason: str | None
    created_at: datetime
    created_by_user_id: UUID | None
    created_by_email: str | None
    created_by_name: str | None = None
    restored_from_version: int | None = None
    # No user saved it: Onyx published it from a chat.
    made_by_onyx: bool
    # The user that Onyx saved it for (the save mode "Onyx for a user").
    on_behalf_of_user_id: UUID | None = None
    on_behalf_of_email: str | None = None
    on_behalf_of_name: str | None = None
    # The chat that published it; None for an upload or a deleted chat.
    chat_session_id: UUID | None = None


class SearchableChange(BaseModel):
    """The index work of a move or a Searchable change, to do after its
    commit (chat_artifact_index.apply_searchable_change)."""

    # Files that left search: delete their documents.
    removed_ids: list[UUID] = Field(default_factory=list)
    # Files that search can find again: send their indexing tasks.
    pending_ids: list[UUID] = Field(default_factory=list)
