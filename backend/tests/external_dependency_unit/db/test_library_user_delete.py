"""delete_user_from_db__no_commit deletes the user's drive in the caller's
transaction (D4): a rollback keeps it, and the blobs and search documents
wait for the caller's commit."""

from uuid import UUID

import pytest
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.db.chat import save_chat_artifact
from onyx.db.library_folders import create_folder
from onyx.db.library_roots import get_or_create_my_files_root
from onyx.db.library_types import OnConflict
from onyx.db.models import (
    ChatArtifact,
    FileRecord,
    LibraryFolder,
    User,
)
from onyx.db.users import delete_user_from_db__no_commit
from onyx.file_store.staging import delete_files_best_effort
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactInFolder,
    PublishedFile,
)
from tests.external_dependency_unit.conftest import MakeTestUser

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")


class _Drive(BaseModel):
    root_id: UUID
    team_id: UUID
    saved: PublishedFile


def _drive(db_session: Session, owner: User) -> _Drive:
    """A committed drive with a folder and a file in that folder."""
    root = get_or_create_my_files_root(db_session, owner.id)
    team = create_folder(db_session, parent=root, name="Team", actor_id=owner.id)
    db_session.commit()
    root_id, team_id = root.id, team.id
    saved = save_chat_artifact(
        b"# Plan\n",
        name="plan.md",
        mime_type="text/markdown",
        title=None,
        thumbnail=None,
        preview_pdf=None,
        target=ArtifactInFolder(
            folder_id=team_id, name="plan.md", on_conflict=OnConflict.ASK
        ),
        actor_user_id=owner.id,
    )
    assert saved.artifact_id is not None
    return _Drive(root_id=root_id, team_id=team_id, saved=saved)


def _drive_rows(db_session: Session, drive: _Drive) -> dict[str, int]:
    db_session.expire_all()
    return {
        "folders": len(
            db_session.scalars(
                select(LibraryFolder.id).where(
                    LibraryFolder.id.in_([drive.root_id, drive.team_id])
                )
            ).all()
        ),
        "files": len(
            db_session.scalars(
                select(ChatArtifact.id).where(
                    ChatArtifact.id == drive.saved.artifact_id
                )
            ).all()
        ),
        "blobs": len(
            db_session.scalars(
                select(FileRecord.file_id).where(
                    FileRecord.file_id == drive.saved.file_id
                )
            ).all()
        ),
    }


_WHOLE_DRIVE = {"folders": 2, "files": 1, "blobs": 1}


def test_a_rolled_back_user_delete_keeps_the_drive(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    owner = make_test_user("library_user_delete_owner")
    drive = _drive(db_session, owner)
    assert _drive_rows(db_session, drive) == _WHOLE_DRIVE

    delete_user_from_db__no_commit(owner, db_session)
    # A later failure (the control plane, a flush conflict) rolls back.
    db_session.rollback()

    assert _drive_rows(db_session, drive) == _WHOLE_DRIVE
    assert db_session.get(User, owner.id) is not None


def test_a_committed_user_delete_deletes_the_drive(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    owner = make_test_user("library_user_delete_owner")
    drive = _drive(db_session, owner)

    cleanup = delete_user_from_db__no_commit(owner, db_session)
    db_session.commit()

    # The rows go with the commit; the blobs and search document wait for
    # finish_user_delete.
    assert _drive_rows(db_session, drive) == {
        "folders": 0,
        "files": 0,
        "blobs": 1,
    }
    assert cleanup.chat_artifact_ids == [drive.saved.artifact_id]
    assert drive.saved.file_id in cleanup.file_ids
    delete_files_best_effort(cleanup.file_ids, "test cleanup")
