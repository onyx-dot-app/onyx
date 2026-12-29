"""The versions of a Library file: the list of available versions, and the
version rule (which versions a user may read, as the file's owner or through
the chat that made the version).

Kept apart from library_access because it needs onyx.db.chat, which imports
library_access."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from onyx.db.access import user_can_read_chat_session
from onyx.db.chat import get_chat_artifact_file
from onyx.db.chat_artifact_sql import (
    artifact_in_my_files,
    available_versions,
    library_version,
    select_newest_version,
    version_chat_id,
)
from onyx.db.library_access import owns_item
from onyx.db.library_types import ItemKind, LibraryItemRef, LibraryVersion
from onyx.db.models import ChatArtifact, ChatArtifactVersion, ChatSession, User
from onyx.tools.tool_implementations.sandbox.models import PublishedFileView


def list_versions(
    db_session: Session, artifact_id: UUID, limit: int | None = None
) -> list[LibraryVersion]:
    """The file's available versions, newest first (at most `limit`). Does
    not check access."""
    return [
        library_version(row)
        for row in db_session.execute(available_versions(artifact_id).limit(limit))
    ]


def newest_version_number(db_session: Session, file_id: UUID) -> int | None:
    """The newest available version of the file. Does not check access."""
    return db_session.scalar(select_newest_version(file_id, "version"))


def chat_reader_can_read_version(
    db_session: Session, user: User, artifact_id: UUID, version: int
) -> bool:
    """The version rule: a user who is not anonymous can read one version
    when they can read the chat that made it, and the file is in that chat
    owner's My files. Each version of a chat file (not in the Library) is
    readable to whoever can read the file's chat."""
    if user.is_anonymous:
        return False
    version_chat = or_(
        and_(
            ChatSession.id == version_chat_id(),
            artifact_in_my_files(ChatSession.user_id),
        ),
        and_(
            ChatSession.id == ChatArtifact.chat_session_id,
            ChatArtifact.root_id.is_(None),
        ),
    )
    chat_id = db_session.scalar(
        select(ChatSession.id)
        .select_from(ChatArtifactVersion)
        .join(ChatArtifact, ChatArtifact.id == ChatArtifactVersion.artifact_id)
        .join(ChatSession, version_chat)
        .where(
            ChatArtifactVersion.artifact_id == artifact_id,
            ChatArtifactVersion.version == version,
        )
        .limit(1)
    )
    return chat_id is not None and user_can_read_chat_session(
        db_session, chat_id, user.id
    )


def can_read_library_version(
    db_session: Session,
    user: User,
    artifact_id: UUID,
    version: int,
    *,
    owned: bool | None = None,
) -> bool:
    """The user owns the file, or the version rule lets them read the
    version. `owned`: whether the user owns the file, when known."""
    if owned is None:
        owned = owns_item(
            db_session, user, LibraryItemRef(kind=ItemKind.FILE, id=artifact_id)
        )
    return owned or chat_reader_can_read_version(db_session, user, artifact_id, version)


class ReadableArtifactVersion(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    # The chat that owns the file; None when it has none or it is deleted.
    chat: ChatSession | None
    file: PublishedFileView
    owned: bool


def resolve_readable_artifact_version(
    db_session: Session, user: User, artifact_id: UUID, version: int | None
) -> ReadableArtifactVersion | None:
    """The version of the file that the user may read
    (`can_read_library_version`); None when there is none. Without
    `version`, the newest version, or for a user who does not own the
    Library file the newest that the owning chat made. Every version of a
    chat file is its chat's."""
    owned = owns_item(
        db_session, user, LibraryItemRef(kind=ItemKind.FILE, id=artifact_id)
    )
    chat_file = bool(
        db_session.scalar(
            select(ChatArtifact.root_id.is_(None)).where(ChatArtifact.id == artifact_id)
        )
    )
    found = get_chat_artifact_file(db_session, artifact_id, version)
    if (
        found is not None
        and found[0] is not None
        and version is None
        and not owned
        and not chat_file
    ):
        found = get_chat_artifact_file(
            db_session, artifact_id, None, made_in_chat=found[0].id
        )
    if found is None:
        return None
    chat, file = found
    if file.version is None or not can_read_library_version(
        db_session, user, artifact_id, file.version, owned=owned
    ):
        return None
    return ReadableArtifactVersion(chat=chat, file=file, owned=owned)
