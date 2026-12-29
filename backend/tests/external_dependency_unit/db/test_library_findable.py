"""library_findable: files that are not searchable, files under a
non-searchable folder and files the user reaches only through the version
rule drop out."""

from collections.abc import Generator
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete
from sqlalchemy.orm import Session

from onyx.auth.users import get_anonymous_user
from onyx.configs.constants import FileOrigin
from onyx.db.access import user_can_read_chat_session
from onyx.db.chat import create_chat_session
from onyx.db.enums import ChatSessionSharedStatus
from onyx.db.library_access import library_findable
from onyx.db.library_roots import get_or_create_my_files_root
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    ChatSession,
    FileRecord,
    LibraryFolder,
    User,
)
from tests.external_dependency_unit.conftest import MakeTestUser

pytestmark = pytest.mark.usefixtures("tenant_context")


class Drive(BaseModel):
    owner: User
    reader: User
    visible: UUID
    shared: UUID
    not_searchable: UUID
    under_hidden_folder: UUID
    from_public_chat: UUID
    chat_session_id: UUID

    model_config = ConfigDict(arbitrary_types_allowed=True)


def _folder(db_session: Session, root_id: UUID, name: str, *, searchable: bool) -> UUID:
    folder_id = uuid4()
    db_session.add(
        LibraryFolder(
            id=folder_id,
            root_id=root_id,
            parent_id=root_id,
            ancestor_ids=[root_id],
            name=name,
            searchable=searchable,
        )
    )
    db_session.flush()
    return folder_id


def _file(
    db_session: Session,
    root_id: UUID,
    folder_id: UUID,
    name: str,
    *,
    searchable: bool = True,
) -> UUID:
    file_id = uuid4()
    ancestor_ids = [root_id] if folder_id == root_id else [root_id, folder_id]
    db_session.add(
        ChatArtifact(
            id=file_id,
            folder_id=folder_id,
            root_id=root_id,
            ancestor_ids=ancestor_ids,
            name=name,
            searchable=searchable,
        )
    )
    db_session.flush()
    return file_id


@pytest.fixture
def drive(
    db_session: Session, make_test_user: MakeTestUser
) -> Generator[Drive, None, None]:
    owner = make_test_user("library_findable_owner")
    reader = make_test_user("library_findable_reader")
    root = get_or_create_my_files_root(db_session, owner.id)
    root_id = root.id
    open_folder = _folder(db_session, root_id, "Open", searchable=True)
    hidden_folder = _folder(db_session, root_id, "Hidden", searchable=False)

    visible = _file(db_session, root_id, open_folder, "visible.md")
    shared = _file(db_session, root_id, open_folder, "shared.md")
    not_searchable = _file(
        db_session, root_id, open_folder, "private.md", searchable=False
    )
    under_hidden_folder = _file(db_session, root_id, hidden_folder, "hidden.md")
    from_public_chat = _file(db_session, root_id, root_id, "chart.png")

    # A public chat of the owner published the version: the version rule
    # lets the reader open it, but search must not find it.
    chat = create_chat_session(db_session, "findable", owner.id, None)
    chat.shared_status = ChatSessionSharedStatus.PUBLIC
    chat_session_id = chat.id
    record_id = f"library-findable-{uuid4()}"
    db_session.add(
        FileRecord(
            file_id=record_id,
            display_name="chart.png",
            file_origin=FileOrigin.CHAT_ARTIFACT,
            bucket_name="test",
            object_key=record_id,
            file_size=1,
        )
    )
    db_session.flush()
    db_session.add(
        ChatArtifactVersion(
            artifact_id=from_public_chat,
            version=1,
            file_id=record_id,
            chat_session_id=chat_session_id,
            created_by_user_id=owner.id,
        )
    )

    db_session.commit()

    file_ids = [
        visible,
        shared,
        not_searchable,
        under_hidden_folder,
        from_public_chat,
    ]
    try:
        yield Drive(
            owner=owner,
            reader=reader,
            visible=visible,
            shared=shared,
            not_searchable=not_searchable,
            under_hidden_folder=under_hidden_folder,
            from_public_chat=from_public_chat,
            chat_session_id=chat_session_id,
        )
    finally:
        db_session.rollback()
        # The files have no user, so the user teardown does not delete them.
        db_session.execute(delete(ChatArtifact).where(ChatArtifact.id.in_(file_ids)))
        db_session.execute(delete(FileRecord).where(FileRecord.file_id == record_id))
        db_session.execute(delete(ChatSession).where(ChatSession.id == chat_session_id))
        # Subfolders cascade; the root blocks the user delete.
        db_session.execute(delete(LibraryFolder).where(LibraryFolder.id == root_id))
        db_session.commit()


def _all_files(drive: Drive) -> list[UUID]:
    return [
        drive.visible,
        drive.shared,
        drive.not_searchable,
        drive.under_hidden_folder,
        drive.from_public_chat,
        uuid4(),
    ]


def test_owner_finds_only_live_searchable_files(
    db_session: Session, drive: Drive
) -> None:
    found = library_findable(db_session, drive.owner, _all_files(drive))

    assert found == {drive.visible, drive.shared, drive.from_public_chat}


def test_another_user_finds_no_file(db_session: Session, drive: Drive) -> None:
    # The version rule applies, but it does not make a file findable.
    assert user_can_read_chat_session(
        db_session, drive.chat_session_id, drive.reader.id
    )

    assert library_findable(db_session, drive.reader, _all_files(drive)) == set()


def test_anonymous_and_empty_input_find_nothing(
    db_session: Session, drive: Drive
) -> None:
    assert library_findable(db_session, get_anonymous_user(), _all_files(drive)) == (
        set()
    )
    assert library_findable(db_session, drive.owner, []) == set()
