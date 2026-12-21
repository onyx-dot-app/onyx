"""GET /library/files/{id} and its versions: the view, the origin chat rule
and the not-found answer to another user. POST /library/files/{id}/view
records the open."""

from collections.abc import Generator
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.chat import delete_chat_artifact_files, save_chat_artifact
from onyx.db.enums import ChatSessionSharedStatus
from onyx.db.library_roots import get_or_create_my_files_root
from onyx.db.library_types import ItemKind, LibraryItemRef, OnConflict
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    ChatSession,
    LibraryFolder,
    LibraryView,
    User,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError, onyx_error_to_json_response
from onyx.server.features.library.api import (
    delete_library_items,
    get_library_file,
    get_library_file_versions,
    post_library_file_view,
)
from onyx.server.features.library.models import ItemsRequest
from onyx.tools.tool_implementations.sandbox.models import ArtifactInFolder
from tests.external_dependency_unit.conftest import MakeTestUser

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")

_FILE_NAME = "quarterly-secret-plan.md"


class Drive(BaseModel):
    owner: User
    root_id: UUID
    file_id: UUID
    chat_id: UUID

    model_config = ConfigDict(arbitrary_types_allowed=True)


@pytest.fixture
def drive(
    db_session: Session, make_test_user: MakeTestUser
) -> Generator[Drive, None, None]:
    """The owner's root with one file whose origin is the owner's private chat."""
    owner = make_test_user("library_file_view_owner")
    root_id = get_or_create_my_files_root(db_session, owner.id).id
    db_session.commit()
    saved = save_chat_artifact(
        b"content",
        name=_FILE_NAME,
        mime_type="text/markdown",
        title=None,
        thumbnail=None,
        preview_pdf=None,
        target=ArtifactInFolder(
            folder_id=root_id, name=_FILE_NAME, on_conflict=OnConflict.ASK
        ),
        actor_user_id=owner.id,
    )
    assert saved.artifact_id is not None
    chat = ChatSession(id=uuid4(), user_id=owner.id, persona_id=DEFAULT_PERSONA_ID)
    db_session.add(chat)
    db_session.flush()
    db_session.execute(
        update(ChatArtifact)
        .where(ChatArtifact.id == saved.artifact_id)
        .values(chat_session_id=chat.id)
    )
    db_session.commit()
    try:
        yield Drive(
            owner=owner, root_id=root_id, file_id=saved.artifact_id, chat_id=chat.id
        )
    finally:
        db_session.rollback()
        file_ids = db_session.scalars(
            select(ChatArtifactVersion.file_id)
            .join(ChatArtifact, ChatArtifact.id == ChatArtifactVersion.artifact_id)
            .where(ChatArtifact.root_id == root_id)
        ).all()
        if file_ids:
            delete_chat_artifact_files(file_ids)
        db_session.execute(delete(ChatArtifact).where(ChatArtifact.root_id == root_id))
        db_session.execute(delete(LibraryFolder).where(LibraryFolder.id == root_id))
        db_session.commit()


def test_the_owner_sees_the_origin_chat_and_records_an_open(
    db_session: Session, drive: Drive
) -> None:
    view = get_library_file(drive.file_id, user=drive.owner, db_session=db_session)
    assert view.origin_chat_id == drive.chat_id
    assert view.name == _FILE_NAME
    assert [crumb.id for crumb in view.breadcrumb] == [drive.root_id]

    # A read records no view; the open does (Recent).
    opened = select(LibraryView.last_opened_at).where(
        LibraryView.user_id == drive.owner.id, LibraryView.file_id == drive.file_id
    )
    assert db_session.scalar(opened) is None
    post_library_file_view(drive.file_id, user=drive.owner, db_session=db_session)
    assert db_session.scalar(opened)

    versions = get_library_file_versions(
        drive.file_id, user=drive.owner, db_session=db_session
    )
    assert [version.version for version in versions] == [1]
    assert versions[0].created_by is not None
    assert versions[0].created_by.id == drive.owner.id
    assert not versions[0].made_by_onyx


def test_ask_onyx_goes_back_only_to_an_existing_chat_of_the_viewer(
    db_session: Session, drive: Drive
) -> None:
    def view() -> tuple[UUID | None, bool]:
        file = get_library_file(drive.file_id, user=drive.owner, db_session=db_session)
        return file.origin_chat_id, file.origin_chat_owned

    assert view() == (drive.chat_id, True)

    # Another person's public chat is readable, but it is not the viewer's.
    db_session.execute(
        update(ChatSession)
        .where(ChatSession.id == drive.chat_id)
        .values(user_id=None, shared_status=ChatSessionSharedStatus.PUBLIC)
    )
    db_session.commit()
    assert view() == (drive.chat_id, False)

    db_session.execute(
        update(ChatSession)
        .where(ChatSession.id == drive.chat_id)
        .values(user_id=drive.owner.id, deleted=True)
    )
    db_session.commit()
    assert view() == (None, False)


def test_a_version_names_its_chat_only_while_the_chat_exists(
    db_session: Session, drive: Drive
) -> None:
    db_session.execute(
        update(ChatArtifactVersion)
        .where(ChatArtifactVersion.artifact_id == drive.file_id)
        .values(chat_session_id=drive.chat_id)
    )
    db_session.commit()

    owner_versions = get_library_file_versions(
        drive.file_id, user=drive.owner, db_session=db_session
    )
    assert [version.chat_id for version in owner_versions] == [drive.chat_id]

    db_session.execute(
        update(ChatSession).where(ChatSession.id == drive.chat_id).values(deleted=True)
    )
    db_session.commit()
    deleted_chat = get_library_file_versions(
        drive.file_id, user=drive.owner, db_session=db_session
    )
    assert [version.chat_id for version in deleted_chat] == [None]


def test_another_user_gets_not_found_as_for_an_unknown_file(
    db_session: Session, make_test_user: MakeTestUser, drive: Drive
) -> None:
    other = make_test_user("library_file_view_other")

    for route in (get_library_file, get_library_file_versions, post_library_file_view):
        with pytest.raises(OnyxError) as error:
            route(drive.file_id, user=other, db_session=db_session)
        assert error.value.error_code == OnyxErrorCode.NOT_FOUND
        raw = bytes(onyx_error_to_json_response(error.value).body).decode()
        assert _FILE_NAME not in raw
        with pytest.raises(OnyxError) as missing:
            route(uuid4(), user=other, db_session=db_session)
        assert bytes(onyx_error_to_json_response(missing.value).body).decode() == raw


def test_only_the_owner_deletes_and_a_deleted_file_is_not_found(
    db_session: Session, make_test_user: MakeTestUser, drive: Drive
) -> None:
    other = make_test_user("library_file_view_delete_other")
    request = ItemsRequest(items=[LibraryItemRef(kind=ItemKind.FILE, id=drive.file_id)])

    with pytest.raises(OnyxError) as refused:
        delete_library_items(request, user=other, db_session=db_session)
    assert refused.value.error_code == OnyxErrorCode.NOT_FOUND
    db_session.rollback()
    assert db_session.get(ChatArtifact, drive.file_id) is not None

    deleted = delete_library_items(request, user=drive.owner, db_session=db_session)

    assert deleted.file_ids == [drive.file_id]
    db_session.expire_all()
    assert db_session.get(ChatArtifact, drive.file_id) is None
    with pytest.raises(OnyxError) as error:
        get_library_file(drive.file_id, user=drive.owner, db_session=db_session)
    assert error.value.error_code == OnyxErrorCode.NOT_FOUND
    db_session.rollback()
    with pytest.raises(OnyxError) as error:
        delete_library_items(request, user=drive.owner, db_session=db_session)
    assert error.value.error_code == OnyxErrorCode.NOT_FOUND
    db_session.rollback()


def test_an_onyx_version_from_a_chat_names_the_chat_user(
    db_session: Session, make_test_user: MakeTestUser, drive: Drive
) -> None:
    """A version that Onyx published from a chat, with no on-behalf person,
    names the chat's user, not the file's owner."""
    chat_user = make_test_user("library_file_version_chat_user")
    chat = ChatSession(id=uuid4(), user_id=chat_user.id, persona_id=DEFAULT_PERSONA_ID)
    db_session.add(chat)
    db_session.flush()
    db_session.execute(
        update(ChatArtifactVersion)
        .where(ChatArtifactVersion.artifact_id == drive.file_id)
        .values(
            chat_session_id=chat.id, created_by_user_id=None, on_behalf_of_user_id=None
        )
    )
    db_session.commit()
    try:
        [version] = get_library_file_versions(
            drive.file_id, user=drive.owner, db_session=db_session
        )
        assert version.made_by_onyx
        assert version.on_behalf_of is not None
        assert version.on_behalf_of.id == chat_user.id
    finally:
        db_session.execute(delete(ChatSession).where(ChatSession.id == chat.id))
        db_session.commit()
