"""The models of a Library save: its target, the saved file, its errors, and
the results of a commit (commit.py:commit_version). The database layer and
the tool layer both import them, so this module imports only models."""

from enum import Enum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from onyx.library.merge import ConflictRegion


class PublishedFile(BaseModel):
    """A file that a publish (library_create_library_file, library_replace_library_file
    or the artifact tool) copied from the VM to the file store."""

    file_id: str
    # The chat's artifact at this path and this file's version of it, from 1.
    # Details saved without them have neither; such a file is an artifact of
    # its own.
    artifact_id: UUID | None = None
    version: int | None = None
    # The root chat that owns the artifact, which can be another chat than
    # the one that published this version. Details saved without it have none.
    chat_id: UUID | None = None
    # The file name, which the download keeps.
    name: str
    title: str | None = None
    # Absolute and normalized.
    path: str
    size: int
    mime_type: str
    # A JPEG of the file's first page, for a PDF, PowerPoint or Word file
    # that rendered; it downloads from /chat/file/{thumbnail_file_id}.
    thumbnail_file_id: str | None = None


class ArtifactAtPath(BaseModel):
    """The root chat's artifact of a VM path, which the first publish of the
    path creates."""

    model_config = ConfigDict(frozen=True)

    chat_session_id: UUID
    path: str


class ArtifactById(BaseModel):
    """An artifact that exists; its path stays."""

    model_config = ConfigDict(frozen=True)

    artifact_id: UUID


class ArtifactUpload(BaseModel):
    """A new file that `owner_id` uploads: version 1 of a file with no chat,
    whose source is UPLOAD."""

    model_config = ConfigDict(frozen=True)

    owner_id: UUID


# The artifact that a save adds a version to.
ArtifactTarget = ArtifactAtPath | ArtifactById | ArtifactUpload


class KeptTitle(Enum):
    """The title of a new version that keeps the artifact's: its newest
    available version's when the save holds the artifact's row lock."""

    NEWEST = "newest"


class ArtifactVersionConflict(Exception):
    """A new version named a current version that is no longer the
    artifact's newest available one; nothing was saved."""

    def __init__(self, current_version: int) -> None:
        super().__init__(f"The artifact's current version is {current_version}")
        self.current_version = current_version


class ArtifactNotFound(Exception):
    """The artifact is gone, or its chat is deleted; nothing was saved."""

    def __init__(self, artifact_id: UUID) -> None:
        super().__init__(f"No published file {artifact_id} in your chats")


# --- Commit results -----------------------------------------------------------
# `write_back` is the text that the agent's VM copy gets after the commit,
# None when the copy keeps its bytes.


class Saved(BaseModel):
    """The copy is the new version, with nothing to merge."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["saved"] = "saved"
    file: PublishedFile
    write_back: None = None


class Merged(BaseModel):
    """Newer versions merged cleanly into the copy; `write_back`, the merged
    text, is the new version."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["merged"] = "merged"
    file: PublishedFile
    base_version: int
    # The versions that came in after the base: base + 1 to the last head.
    merged_with: list[int]
    # The titles of the other chats that wrote them ("" for an untitled
    # chat), and whether the submitting chat wrote some of them.
    writers: list[str]
    by_this_chat: bool = False
    write_back: str
    # base → the last head, the changes that came in.
    incoming_diff: str


class Unchanged(BaseModel):
    """Nothing to save. `based_on` is the version that the copy now matches
    or still is based on. `write_back` is set when the copy differs from
    the head that holds its changes."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["unchanged"] = "unchanged"
    head_version: int
    head_file_id: str
    based_on: int
    write_back: str | None = None
    # The title of the other chat that wrote the head; None for no chat.
    head_writer: str | None = None
    # The submitting chat wrote the head.
    head_by_this_chat: bool = False


class Conflict(BaseModel):
    """Not saved: the copy and newer versions changed the same lines.
    `write_back` holds both sides between markers."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["conflict"] = "conflict"
    head_version: int
    head_file_id: str
    # As in Merged.
    writers: list[str]
    by_this_chat: bool = False
    write_back: str
    regions: list[ConflictRegion]


class Stale(BaseModel):
    """Not saved: a file that does not merge (binary, or text over the merge
    limits) has a newer version than the copy's base."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["stale"] = "stale"
    head_version: int
    head_file_id: str
    base_version: int
    write_back: None = None


class Refused(BaseModel):
    """Not saved: the user can no longer edit the file or its folder, or
    the folder has readers that the user did not approve (forbidden), or it
    was deleted during the publish (deleted). `file_id`
    is None for a new file."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["forbidden", "deleted"]
    file_id: UUID | None
    widened: bool = False
    write_back: None = None


CommitResult = Annotated[
    Saved | Merged | Unchanged | Conflict | Stale, Field(discriminator="kind")
]
