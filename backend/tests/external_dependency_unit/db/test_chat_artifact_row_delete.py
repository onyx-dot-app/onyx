"""A hard chat delete and a user delete remove the artifact rows that are not
in a Library folder: their foreign keys only set the chat and user NULL."""

from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.chat import delete_chat_session, save_chat_artifact
from onyx.db.models import ChatArtifact, ChatSession, LibraryFolder, User
from onyx.db.users import delete_user_from_db__no_commit
from onyx.file_store.staging import delete_files_best_effort
from onyx.tools.tool_implementations.sandbox.models import ArtifactAtPath
from tests.external_dependency_unit.conftest import MakeTestUser

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")


def _chat_with_artifact(db_session: Session, user: User) -> tuple[UUID, UUID]:
    chat = ChatSession(id=uuid4(), user_id=user.id, persona_id=DEFAULT_PERSONA_ID)
    db_session.add(chat)
    db_session.commit()
    published = save_chat_artifact(
        b"report",
        name="report.txt",
        mime_type="text/plain",
        target=ArtifactAtPath(chat_session_id=chat.id, path="outputs/report.txt"),
        title=None,
        thumbnail=None,
        preview_pdf=None,
    )
    assert published.artifact_id is not None
    # As an old pod publishes it: not in the Library, and the user has no root.
    db_session.execute(
        update(ChatArtifact)
        .where(ChatArtifact.id == published.artifact_id)
        .values(folder_id=None, root_id=None, ancestor_ids=[], name=None)
    )
    db_session.execute(
        delete(LibraryFolder).where(LibraryFolder.owner_user_id == user.id)
    )
    db_session.commit()
    return chat.id, published.artifact_id


def _artifact_exists(db_session: Session, artifact_id: UUID) -> bool:
    db_session.expire_all()
    return (
        db_session.scalar(select(ChatArtifact.id).where(ChatArtifact.id == artifact_id))
        is not None
    )


def test_hard_chat_delete_removes_artifact_rows(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("artifact_row_delete_chat")
    chat_id, artifact_id = _chat_with_artifact(db_session, user)

    delete_chat_session(user.id, chat_id, db_session, hard_delete=True)

    assert db_session.get(ChatSession, chat_id) is None
    assert not _artifact_exists(db_session, artifact_id)


def test_user_delete_removes_artifact_rows(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("artifact_row_delete_user")
    _, artifact_id = _chat_with_artifact(db_session, user)

    cleanup = delete_user_from_db__no_commit(user, db_session)
    db_session.commit()
    delete_files_best_effort(cleanup.file_ids, "test user delete cleanup")

    assert cleanup.chat_artifact_ids == [artifact_id]
    assert not _artifact_exists(db_session, artifact_id)
