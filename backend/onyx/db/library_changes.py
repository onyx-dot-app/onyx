"""The change log of co-editing: the change row that a save for a user
(db/chat.py:save_chat_artifact) writes with its version, what a saved
version of a Library file changed, and the feed of new versions that a
viewer polls. db/chat.py imports this module, so it must not import
onyx.db.chat."""

from datetime import datetime
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, field_validator, model_validator
from sqlalchemy import and_, func, literal, true
from sqlalchemy.orm import Session

from onyx.db.chat_artifact_sql import (
    available_versions,
    library_version,
    select_newest_version,
)
from onyx.db.enums import LibraryChangeStatus
from onyx.db.library_types import LibraryVersion
from onyx.db.models import ChatArtifactVersion, LibraryFileChange
from onyx.library.collab.formats.base import CappedChanges, UnitChange
from onyx.tools.tool_implementations.sandbox.models import VERSION_REASON_MAX_CHARS
from onyx.utils.postgres_sanitization import sanitize_string

PURPOSE_MAX_CHARS = VERSION_REASON_MAX_CHARS

MAX_FEED_LIMIT = 50
DEFAULT_FEED_LIMIT = 20


class NewFileChange(BaseModel):
    """The change row to save with a new version. `format_name` and `purpose`
    lose the characters that Postgres cannot store."""

    model_config = ConfigDict(frozen=True)

    # The version the writer started from.
    base_version: int | None
    # The newest version at save time, when the save merged over it.
    merged_over_version: int | None
    status: LibraryChangeStatus
    format_name: str
    # Clipped to PURPOSE_MAX_CHARS.
    purpose: str | None
    changes: CappedChanges

    @field_validator("format_name")
    @classmethod
    def _storable_format_name(cls, format_name: str) -> str:
        return sanitize_string(format_name)

    @field_validator("purpose")
    @classmethod
    def _storable_clipped_purpose(cls, purpose: str | None) -> str | None:
        if purpose is None:
            return None
        return sanitize_string(purpose)[:PURPOSE_MAX_CHARS]

    @model_validator(mode="after")
    def _merged_names_the_version_it_merged_over(self) -> Self:
        merged = self.status == LibraryChangeStatus.MERGED
        if merged != (self.merged_over_version is not None):
            raise ValueError(
                "merged_over_version is set for the status MERGED and for no other"
            )
        return self


class FileChange(BaseModel):
    """A stored change row."""

    model_config = ConfigDict(frozen=True)

    base_version: int | None
    merged_over_version: int | None
    status: LibraryChangeStatus
    format_name: str
    chat_session_id: UUID | None
    purpose: str | None
    changes: tuple[UnitChange, ...]
    # Number of changes before the cap.
    changes_total: int
    created_at: datetime


class FeedEntry(LibraryVersion):
    # None: the save recorded no change row (an upload, a restore).
    change: FileChange | None


class FileFeed(BaseModel):
    model_config = ConfigDict(frozen=True)

    # None: the file has no available version, or does not exist.
    newest_version: int | None
    # Oldest first.
    entries: tuple[FeedEntry, ...]
    # Available versions after `after_version` that are older than `entries`
    # and left out by the limit.
    skipped: int


def _file_change(row: LibraryFileChange) -> FileChange:
    return FileChange(
        base_version=row.base_version,
        merged_over_version=row.merged_over_version,
        status=row.status,
        format_name=row.format_name,
        chat_session_id=row.chat_session_id,
        purpose=row.purpose,
        changes=tuple(row.changes),
        changes_total=row.changes_total,
        created_at=row.created_at,
    )


def list_file_feed(
    db_session: Session, *, file_id: UUID, after_version: int | None, limit: int
) -> FileFeed:
    """The file's newest available version, and its available versions after
    `after_version`, oldest first, each with its change row. Without
    `after_version`, the one entry is the newest version. At most `limit`
    entries: when more versions exist, the entries are the newest ones and
    `skipped` counts the rest. Does not check access."""
    # One statement gives the entries, the newest version and the count, so
    # a save or a delete in between cannot make them disagree.
    rows = db_session.execute(
        available_versions(file_id)
        .add_columns(
            LibraryFileChange,
            (literal(1) if after_version is None else func.count().over()).label(
                "versions_after"
            ),
        )
        .outerjoin(
            LibraryFileChange,
            and_(
                LibraryFileChange.file_id == ChatArtifactVersion.artifact_id,
                LibraryFileChange.version == ChatArtifactVersion.version,
            ),
        )
        .where(
            true()
            if after_version is None
            else ChatArtifactVersion.version > after_version
        )
        .limit(1 if after_version is None else limit)
    ).all()
    if not rows:
        newest_version = (
            None
            if after_version is None
            else db_session.scalar(select_newest_version(file_id, "version"))
        )
        return FileFeed(newest_version=newest_version, entries=(), skipped=0)
    entries = tuple(
        FeedEntry(
            **library_version(row).model_dump(),
            change=(
                None
                if row.LibraryFileChange is None
                else _file_change(row.LibraryFileChange)
            ),
        )
        for row in reversed(rows)
    )
    return FileFeed(
        newest_version=entries[-1].version,
        entries=entries,
        skipped=rows[0].versions_after - len(rows),
    )


def _storable(text: str | None) -> str | None:
    return None if text is None else sanitize_string(text)


def _storable_change(change: UnitChange) -> UnitChange:
    """The change without the characters that Postgres cannot store. They
    make the flush fail, which breaks the save of the version."""
    return change.model_copy(
        update={
            "key": sanitize_string(change.key),
            "label": _storable(change.label),
            "before": _storable(change.before),
            "after": _storable(change.after),
        }
    )


def add_file_change(
    db_session: Session,
    *,
    file_id: UUID,
    version: int,
    chat_session_id: UUID | None,
    change: NewFileChange,
) -> None:
    """Add the change row of the version `version` of the file, submitted
    by the chat `chat_session_id`. Does not flush. Only save_chat_artifact
    calls it.

    The caller must flush the chat_artifact_version row first: the row has a
    foreign key to it."""
    db_session.add(
        LibraryFileChange(
            file_id=file_id,
            version=version,
            base_version=change.base_version,
            merged_over_version=change.merged_over_version,
            status=change.status,
            format_name=change.format_name,
            chat_session_id=chat_session_id,
            purpose=change.purpose,
            changes=[_storable_change(unit) for unit in change.changes.changes],
            changes_total=change.changes.total,
        )
    )
