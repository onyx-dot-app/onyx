"""name_taken and next_free_name read the folders and files of a Library
folder, ignoring case."""

from collections.abc import Generator
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.configs.constants import FileOrigin
from onyx.db.library_names import name_taken, next_free_name
from onyx.db.library_types import ItemKind, LibraryItemRef
from onyx.db.models import ChatArtifact, ChatArtifactVersion, FileRecord, LibraryFolder
from tests.external_dependency_unit.conftest import MakeTestUser

pytestmark = pytest.mark.usefixtures("tenant_context")


@pytest.fixture
def root_id(
    db_session: Session, make_test_user: MakeTestUser
) -> Generator[UUID, None, None]:
    root = uuid4()
    db_session.add(
        LibraryFolder(
            id=root,
            root_id=root,
            owner_user_id=make_test_user("library_names").id,
            name="My files",
        )
    )
    db_session.flush()
    yield root
    # Nothing commits, so the rows go with the rollback.
    db_session.rollback()


def _folder(db_session: Session, root_id: UUID, name: str) -> UUID:
    folder = LibraryFolder(
        id=uuid4(),
        root_id=root_id,
        parent_id=root_id,
        ancestor_ids=[root_id],
        name=name,
    )
    db_session.add(folder)
    db_session.flush()
    return folder.id


def _file(db_session: Session, root_id: UUID, name: str) -> UUID:
    """A placed file named `name`: every writer that places a file sets
    `chat_artifact.name`."""
    artifact = ChatArtifact(
        id=uuid4(),
        folder_id=root_id,
        root_id=root_id,
        ancestor_ids=[root_id],
        name=name,
    )
    db_session.add(artifact)
    db_session.flush()
    file_id = f"library-names-{uuid4()}"
    db_session.add(
        FileRecord(
            file_id=file_id,
            display_name=name,
            file_origin=FileOrigin.CHAT_ARTIFACT,
            bucket_name="test",
            object_key=file_id,
            file_size=1,
        )
    )
    db_session.flush()
    db_session.add(
        ChatArtifactVersion(artifact_id=artifact.id, version=1, file_id=file_id)
    )
    db_session.flush()
    return artifact.id


def test_name_taken_ignores_case(db_session: Session, root_id: UUID) -> None:
    file_id = _file(db_session, root_id, "Report.pdf")
    folder_id = _folder(db_session, root_id, "Plans")

    assert name_taken(db_session, root_id, "report.PDF") == LibraryItemRef(
        kind=ItemKind.FILE, id=file_id
    )
    assert name_taken(db_session, root_id, "PLANS") == LibraryItemRef(
        kind=ItemKind.FOLDER, id=folder_id
    )
    assert (
        name_taken(
            db_session,
            root_id,
            "report.pdf",
            exclude=LibraryItemRef(kind=ItemKind.FILE, id=file_id),
        )
        is None
    )


def test_next_free_name(db_session: Session, root_id: UUID) -> None:
    assert next_free_name(db_session, root_id, "a.pdf", kind=ItemKind.FILE) == "a.pdf"
    _file(db_session, root_id, "A.pdf")
    assert (
        next_free_name(db_session, root_id, "a.pdf", kind=ItemKind.FILE) == "a (2).pdf"
    )
    _file(db_session, root_id, "a (2).PDF")
    assert (
        next_free_name(db_session, root_id, "a.pdf", kind=ItemKind.FILE) == "a (3).pdf"
    )
    # LIKE wildcards in a name match only themselves.
    _folder(db_session, root_id, "100%_done")
    assert (
        next_free_name(db_session, root_id, "100%_done", kind=ItemKind.FOLDER)
        == "100%_done (2)"
    )
    assert next_free_name(db_session, root_id, "100%", kind=ItemKind.FILE) == "100%"


def test_next_free_name_outside_ascii(db_session: Session, root_id: UUID) -> None:
    _file(db_session, root_id, "\u00c9t\u00e9.pdf")
    _file(db_session, root_id, "\u00e9t\u00e9 (2).pdf")

    assert (
        next_free_name(db_session, root_id, "\u00e9t\u00e9.pdf", kind=ItemKind.FILE)
        == "\u00e9t\u00e9 (3).pdf"
    )
