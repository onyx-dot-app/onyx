"""A Library file with versions and a chat, for the co-editing DB tests."""

from collections.abc import Generator
from contextlib import contextmanager
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.chat import delete_chat_artifact_files, save_chat_artifact
from onyx.db.library_changes import (
    FileChange,
    NewFileChange,
    change_values,
    version_change,
)
from onyx.db.library_on_behalf import OnBehalfSave
from onyx.db.library_roots import get_or_create_my_files_root, my_files_root_id
from onyx.db.library_types import OnConflict
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    ChatSession,
    LibraryFolder,
    User,
)
from onyx.file_store.utils import chat_output_file_type
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactById,
    ArtifactInFolder,
    PublishedFile,
)

_FILE_NAME = "notes.md"


class CoeditFile(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    owner: User
    file_id: UUID
    chat_id: UUID
    name: str = _FILE_NAME


def save_version(file: CoeditFile, content: bytes) -> int:
    """Save `content` as the next version, by the owner."""
    saved = save_chat_artifact(
        content,
        name=file.name,
        mime_type=chat_output_file_type(file.name),
        title=None,
        thumbnail=None,
        preview_pdf=None,
        target=ArtifactById(artifact_id=file.file_id),
        actor_user_id=file.owner.id,
    )
    assert saved.version is not None
    return saved.version


def save_for_user(
    file: CoeditFile,
    content: bytes,
    user: User,
    *,
    expected_version: int | None = None,
    chat_session_id: UUID | None = None,
    tag_version_with_chat: bool = False,
    change: NewFileChange | None = None,
) -> PublishedFile:
    """Save `content` as the next version, by Onyx for `user`."""
    return save_chat_artifact(
        content,
        name=file.name,
        mime_type=chat_output_file_type(file.name),
        title=None,
        thumbnail=None,
        preview_pdf=None,
        target=ArtifactById(artifact_id=file.file_id),
        expected_version=expected_version,
        on_behalf=OnBehalfSave(
            user_id=user.id,
            chat_session_id=chat_session_id,
            tag_version_with_chat=tag_version_with_chat,
            change=change,
        ),
    )


@contextmanager
def coedit_file(
    db_session: Session,
    owner: User,
    *,
    name: str = _FILE_NAME,
    content: bytes = b"version 1",
    mime_type: str | None = None,
) -> Generator[CoeditFile, None, None]:
    """A file with version 1 in the owner's My files, and a chat of the owner."""
    makes_root = db_session.get(LibraryFolder, my_files_root_id(owner.id)) is None
    root_id = get_or_create_my_files_root(db_session, owner.id).id
    chat = ChatSession(id=uuid4(), user_id=owner.id, persona_id=DEFAULT_PERSONA_ID)
    db_session.add(chat)
    db_session.commit()
    chat_id = chat.id
    saved = save_chat_artifact(
        content,
        name=name,
        mime_type=mime_type or chat_output_file_type(name),
        title=None,
        thumbnail=None,
        preview_pdf=None,
        target=ArtifactInFolder(
            folder_id=root_id, name=name, on_conflict=OnConflict.ASK
        ),
        actor_user_id=owner.id,
    )
    assert saved.artifact_id is not None
    try:
        yield CoeditFile(
            owner=owner, file_id=saved.artifact_id, chat_id=chat_id, name=name
        )
    finally:
        db_session.rollback()
        # An outer coedit_file of the owner removes the root that it made,
        # with every file in it; an inner one removes its own file.
        removed = (
            ChatArtifact.root_id == root_id
            if makes_root
            else ChatArtifact.id == saved.artifact_id
        )
        stored_file_ids = db_session.scalars(
            select(ChatArtifactVersion.file_id)
            .join(ChatArtifact, ChatArtifact.id == ChatArtifactVersion.artifact_id)
            .where(removed)
        ).all()
        if stored_file_ids:
            delete_chat_artifact_files(stored_file_ids)
        db_session.execute(delete(ChatArtifact).where(removed))
        if makes_root:
            db_session.execute(delete(LibraryFolder).where(LibraryFolder.id == root_id))
        db_session.execute(delete(ChatSession).where(ChatSession.id == chat_id))
        db_session.commit()


def get_file_change(
    db_session: Session, *, file_id: UUID, version: int
) -> FileChange | None:
    """The change of one version, or None when the version has none."""
    row = db_session.scalar(
        select(ChatArtifactVersion).where(
            ChatArtifactVersion.artifact_id == file_id,
            ChatArtifactVersion.version == version,
        )
    )
    return None if row is None else version_change(row)


def add_file_change(
    db_session: Session,
    *,
    file_id: UUID,
    version: int,
    chat_session_id: UUID | None,
    change: NewFileChange,
) -> None:
    """Give a saved version a change, as a save for a user writes it."""
    db_session.execute(
        update(ChatArtifactVersion)
        .where(
            ChatArtifactVersion.artifact_id == file_id,
            ChatArtifactVersion.version == version,
        )
        .values(**change_values(chat_session_id, change))
    )
