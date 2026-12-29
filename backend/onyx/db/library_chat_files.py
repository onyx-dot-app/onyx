"""The Library files that a chat works with, and the newest version of each
that the chat's model read or wrote: the default base of its next change."""

from collections.abc import Collection, Iterable
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from onyx.db.models import LibraryChatFile

# The prompt names at most this many working files, the latest first.
MAX_LISTED_CHAT_FILES = 20


class ChatFile(BaseModel):
    model_config = ConfigDict(frozen=True, from_attributes=True)

    file_id: UUID
    seen_version: int | None


def note_chat_files(
    db_session: Session,
    chat_session_id: UUID,
    files: Iterable[tuple[UUID, int | None]],
) -> None:
    """Records that the chat works with each `(file, version)`. A version is
    one the model read or wrote; None only adds the file. A recorded version
    never goes down. The caller commits."""
    rows: dict[UUID, int | None] = {}
    for file_id, version in files:
        known = rows.get(file_id)
        rows[file_id] = version if known is None else max(known, version or 0)
    if not rows:
        return
    statement = pg_insert(LibraryChatFile).values(
        [
            {
                "chat_session_id": chat_session_id,
                "file_id": file_id,
                "seen_version": version,
            }
            for file_id, version in sorted(rows.items())
        ]
    )
    db_session.execute(
        statement.on_conflict_do_update(
            index_elements=[LibraryChatFile.chat_session_id, LibraryChatFile.file_id],
            set_={
                "seen_version": func.greatest(
                    LibraryChatFile.seen_version, statement.excluded.seen_version
                ),
                "updated_at": func.now(),
            },
        )
    )


def list_chat_files(db_session: Session, chat_session_id: UUID) -> list[ChatFile]:
    """The chat's working files, the latest noted first."""
    rows = db_session.scalars(
        select(LibraryChatFile)
        .where(LibraryChatFile.chat_session_id == chat_session_id)
        .order_by(LibraryChatFile.updated_at.desc(), LibraryChatFile.file_id)
        .limit(MAX_LISTED_CHAT_FILES)
    ).all()
    return [ChatFile.model_validate(row) for row in rows]


def seen_versions(
    db_session: Session, chat_session_id: UUID, file_ids: Collection[UUID]
) -> dict[UUID, int | None]:
    return {
        row.file_id: row.seen_version
        for row in db_session.execute(
            select(LibraryChatFile.file_id, LibraryChatFile.seen_version).where(
                LibraryChatFile.chat_session_id == chat_session_id,
                LibraryChatFile.file_id.in_(file_ids),
            )
        )
    }


def seen_version(
    db_session: Session, chat_session_id: UUID, file_id: UUID
) -> int | None:
    return db_session.scalar(
        select(LibraryChatFile.seen_version).where(
            LibraryChatFile.chat_session_id == chat_session_id,
            LibraryChatFile.file_id == file_id,
        )
    )
