"""Shared fixtures for the /library integration tests."""

from collections.abc import Callable, Iterator
from uuid import UUID

import pytest
from pydantic import BaseModel, Field
from sqlalchemy import delete

from onyx.db.chat import delete_chat_artifact_files, save_chat_artifact
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.library_folders import create_folder, get_live_folder
from onyx.db.library_types import ItemKind, LibraryItemRef, OnConflict
from onyx.db.models import ChatArtifact, LibraryFolder
from onyx.indexing.chat_artifact_index import delete_chat_artifacts_from_index
from onyx.server.features.library.models import LibraryFileView, Uploaded
from onyx.tools.tool_implementations.sandbox.models import ArtifactInFolder
from tests.integration.common_utils.managers.library import LibraryManager
from tests.integration.common_utils.test_models import DATestUser


def file_ref(file_id: UUID) -> LibraryItemRef:
    return LibraryItemRef(kind=ItemKind.FILE, id=file_id)


def folder_ref(folder_id: UUID) -> LibraryItemRef:
    return LibraryItemRef(kind=ItemKind.FOLDER, id=folder_id)


class LibraryDrive(BaseModel):
    owner: DATestUser
    root_id: UUID
    file_ids: list[str] = Field(default_factory=list)
    artifact_ids: list[UUID] = Field(default_factory=list)

    def add_folder(self, parent_id: UUID, name: str) -> UUID:
        with get_session_with_current_tenant() as db_session:
            parent = get_live_folder(db_session, parent_id)
            folder = create_folder(
                db_session, parent=parent, name=name, actor_id=UUID(self.owner.id)
            )
            folder_id = folder.id
            db_session.commit()
        return folder_id

    def add_file(self, folder_id: UUID, name: str) -> UUID:
        saved = save_chat_artifact(
            b"content",
            name=name,
            mime_type="text/markdown",
            title=None,
            thumbnail=None,
            preview_pdf=None,
            target=ArtifactInFolder(
                folder_id=folder_id, name=name, on_conflict=OnConflict.ASK
            ),
            actor_user_id=UUID(self.owner.id),
        )
        if saved.artifact_id is None:
            raise RuntimeError("save_chat_artifact always sets the artifact")
        self.artifact_ids.append(saved.artifact_id)
        self.file_ids.append(saved.file_id)
        return saved.artifact_id

    def upload(
        self,
        name: str,
        content: bytes,
        *,
        on_conflict: OnConflict = OnConflict.ASK,
    ) -> LibraryFileView:
        """Upload into the root through the API; the fixture deletes it."""
        outcome = LibraryManager.upload_file(
            self.root_id, name, content, self.owner, on_conflict=on_conflict
        )
        assert isinstance(outcome, Uploaded), outcome
        # REPLACE adds a version to an existing file.
        if outcome.file.id not in self.artifact_ids:
            self.artifact_ids.append(outcome.file.id)
        self.file_ids.append(outcome.file.file_id)
        return outcome.file


@pytest.fixture
def drive(
    admin_user: DATestUser,  # noqa: ARG001
    user_factory: Callable[[], DATestUser],
) -> Iterator[LibraryDrive]:
    """A new user's My files, made by the drives route. The admin is made
    first: the first user of a deployment becomes its admin."""
    owner = user_factory()
    assert LibraryManager.get_drives(owner) == []
    drives = LibraryManager.create_drives(owner)
    assert len(drives) == 1
    assert drives[0].is_root
    created = LibraryDrive(owner=owner, root_id=drives[0].id)
    try:
        yield created
    finally:
        delete_chat_artifacts_from_index(created.artifact_ids)
        delete_chat_artifact_files(created.file_ids)
        with get_session_with_current_tenant() as db_session:
            db_session.execute(
                delete(ChatArtifact).where(ChatArtifact.id.in_(created.artifact_ids))
            )
            # Subfolders cascade; the user delete of user_factory needs the root gone.
            db_session.execute(
                delete(LibraryFolder).where(LibraryFolder.id == created.root_id)
            )
            db_session.commit()
