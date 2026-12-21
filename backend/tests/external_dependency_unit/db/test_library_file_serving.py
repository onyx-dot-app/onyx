"""File serving of Library files: READ on the file, or the version rule
(`chat_reader_can_read_version`), and the shared chat's list of the versions
it made (`get_chat_published_files`)."""

from collections.abc import Generator
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, update
from sqlalchemy.orm import Session

from onyx.access.access import user_can_access_chat_file
from onyx.auth.users import get_anonymous_user
from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.chat import (
    delete_chat_artifact_files,
    get_chat_published_files,
    save_chat_artifact,
)
from onyx.db.enums import ChatSessionSharedStatus
from onyx.db.library_files import save_chat_file_to_library
from onyx.db.library_versions import (
    chat_reader_can_read_version,
    resolve_readable_artifact_version,
)
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    ChatSession,
    User,
)
from onyx.error_handling.exceptions import OnyxError
from onyx.server.query_and_chat.chat_backend import _chat_session_file_record
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactAtPath,
    ArtifactById,
    ArtifactTarget,
    PublishedFile,
)
from tests.external_dependency_unit.conftest import MakeTestUser

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")


class Setup(BaseModel):
    owner: User
    chat_a: ChatSession
    chat_b: ChatSession
    v1: PublishedFile
    v2: PublishedFile

    model_config = ConfigDict(arbitrary_types_allowed=True)


def _chat(db_session: Session, user: User) -> ChatSession:
    chat = ChatSession(
        id=uuid4(),
        user_id=user.id,
        persona_id=DEFAULT_PERSONA_ID,
        description="A chat",
    )
    db_session.add(chat)
    db_session.commit()
    return chat


def _publish(target: ArtifactTarget, content: bytes) -> PublishedFile:
    return save_chat_artifact(
        content,
        name="report.md",
        mime_type="text/markdown",
        target=target,
        title=None,
        thumbnail=None,
        preview_pdf=None,
    )


@pytest.fixture
def setup(
    db_session: Session, make_test_user: MakeTestUser
) -> Generator[Setup, None, None]:
    """A Library file: v1 made in chat A, which saved it to the Library, and
    v2 in chat B, both chats private."""
    owner = make_test_user("library_serving_owner")
    chat_a = _chat(db_session, owner)
    chat_b = _chat(db_session, owner)
    v1 = _publish(ArtifactAtPath(chat_session_id=chat_a.id, path="/w/report.md"), b"1")
    if v1.artifact_id is None:
        raise RuntimeError("save_chat_artifact always sets the artifact")
    assert save_chat_file_to_library(db_session, owner, v1.artifact_id, None)
    v2 = _publish(ArtifactById(artifact_id=v1.artifact_id), b"2")
    db_session.execute(
        update(ChatArtifactVersion)
        .where(
            ChatArtifactVersion.artifact_id == v1.artifact_id,
            ChatArtifactVersion.version == 2,
        )
        .values(chat_session_id=chat_b.id)
    )
    db_session.commit()
    try:
        yield Setup(owner=owner, chat_a=chat_a, chat_b=chat_b, v1=v1, v2=v2)
    finally:
        db_session.rollback()
        delete_chat_artifact_files([v1.file_id, v2.file_id])
        db_session.execute(
            delete(ChatArtifact).where(ChatArtifact.id == v1.artifact_id)
        )
        db_session.commit()


def _share(db_session: Session, chat: ChatSession) -> None:
    db_session.execute(
        update(ChatSession)
        .where(ChatSession.id == chat.id)
        .values(shared_status=ChatSessionSharedStatus.PUBLIC)
    )
    db_session.commit()


def _can_get(db_session: Session, file: PublishedFile, user: User) -> bool:
    return user_can_access_chat_file(file.file_id, user, db_session)


def test_a_shared_chat_reader_gets_only_that_chats_versions(
    db_session: Session, make_test_user: MakeTestUser, setup: Setup
) -> None:
    reader = make_test_user("library_serving_reader")
    assert not _can_get(db_session, setup.v1, reader)
    _share(db_session, setup.chat_a)
    assert _can_get(db_session, setup.v1, reader)
    assert not _can_get(db_session, setup.v2, reader)
    for file in (setup.v1, setup.v2):
        assert _can_get(db_session, file, setup.owner)
    assert not chat_reader_can_read_version(
        db_session, get_anonymous_user(), setup.v1.artifact_id or uuid4(), 1
    )

    assert [
        (f.file_id, f.version)
        for f in get_chat_published_files(setup.chat_a.id, db_session)
    ] == [(setup.v1.file_id, 1)]
    assert [
        (f.file_id, f.version)
        for f in get_chat_published_files(setup.chat_b.id, db_session)
    ] == [(setup.v2.file_id, 2)]


def test_the_chat_file_route_serves_a_reader_only_that_chats_versions(
    db_session: Session, make_test_user: MakeTestUser, setup: Setup
) -> None:
    reader = make_test_user("library_serving_session_reader")
    _share(db_session, setup.chat_a)
    request = MagicMock(headers={})

    def session_file(file: PublishedFile, user: User) -> str:
        return _chat_session_file_record(
            setup.chat_a.id, file.file_id, user, request, db_session
        ).file_id

    assert session_file(setup.v1, reader) == setup.v1.file_id
    with pytest.raises(OnyxError):
        session_file(setup.v2, reader)
    for file in (setup.v1, setup.v2):
        assert session_file(file, setup.owner) == file.file_id


def test_the_artifact_route_picks_a_version_the_user_may_read(
    db_session: Session, make_test_user: MakeTestUser, setup: Setup
) -> None:
    artifact_id = setup.v1.artifact_id
    assert artifact_id is not None
    reader = make_test_user("library_serving_route_reader")
    assert resolve_readable_artifact_version(db_session, reader, artifact_id, None) is (
        None
    )
    _share(db_session, setup.chat_a)

    # For a user who does not own the file, the default is the newest
    # version that chat A made.
    found = resolve_readable_artifact_version(db_session, reader, artifact_id, None)
    assert found is not None and found.file.version == 1
    assert found.chat is not None and found.chat.id == setup.chat_a.id
    assert resolve_readable_artifact_version(db_session, reader, artifact_id, 2) is (
        None
    )
    found = resolve_readable_artifact_version(
        db_session, setup.owner, artifact_id, None
    )
    assert found is not None and found.file.version == 2 and found.owned


def test_the_artifact_route_opens_a_file_whose_chat_is_deleted(
    db_session: Session, make_test_user: MakeTestUser, setup: Setup
) -> None:
    """A Library file outlives its chats: the owner opens it alone, with no
    chat; a reader of the deleted chat does not."""
    artifact_id = setup.v1.artifact_id
    assert artifact_id is not None
    reader = make_test_user("library_serving_deleted_chat_reader")
    _share(db_session, setup.chat_a)

    def opens_alone(user: User) -> None:
        found = resolve_readable_artifact_version(db_session, user, artifact_id, None)
        assert found is not None
        assert found.chat is None and found.file.chat_id is None
        assert found.file.version == 2

    db_session.execute(
        update(ChatSession)
        .where(ChatSession.id.in_([setup.chat_a.id, setup.chat_b.id]))
        .values(deleted=True)
    )
    db_session.commit()
    opens_alone(setup.owner)
    assert resolve_readable_artifact_version(db_session, reader, artifact_id, None) is (
        None
    )

    db_session.execute(
        delete(ChatSession).where(
            ChatSession.id.in_([setup.chat_a.id, setup.chat_b.id])
        )
    )
    db_session.commit()
    opens_alone(setup.owner)
    for file in (setup.v1, setup.v2):
        assert _can_get(db_session, file, setup.owner)
    assert resolve_readable_artifact_version(db_session, reader, artifact_id, None) is (
        None
    )


def test_a_reader_lists_only_files_in_the_chat_owners_my_files(
    db_session: Session, make_test_user: MakeTestUser, setup: Setup
) -> None:
    """A version that another user's chat saved into the owner's file is not
    in that chat owner's My files, so a reader of that chat cannot open it."""
    editor = make_test_user("library_serving_editor")
    editor_chat = _chat(db_session, editor)
    db_session.execute(
        update(ChatArtifactVersion)
        .where(
            ChatArtifactVersion.artifact_id == setup.v1.artifact_id,
            ChatArtifactVersion.version == 2,
        )
        .values(chat_session_id=editor_chat.id)
    )
    db_session.commit()
    _share(db_session, editor_chat)
    reader = make_test_user("library_serving_editor_reader")

    assert [
        f.version for f in get_chat_published_files(editor_chat.id, db_session)
    ] == [2]
    assert (
        get_chat_published_files(editor_chat.id, db_session, owner_files_only=True)
        == []
    )
    assert not _can_get(db_session, setup.v2, reader)
    assert [
        f.version
        for f in get_chat_published_files(
            setup.chat_a.id, db_session, owner_files_only=True
        )
    ] == [1]


def test_a_reader_of_a_chat_gets_every_version_of_its_chat_file(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    """A chat file never leaves its chat: each of its versions is the chat's."""
    owner = make_test_user("library_serving_chat_file_owner")
    chat = _chat(db_session, owner)
    v1 = _publish(ArtifactAtPath(chat_session_id=chat.id, path="/w/report.md"), b"1")
    assert v1.artifact_id is not None
    v2 = _publish(ArtifactById(artifact_id=v1.artifact_id), b"2")
    db_session.execute(
        update(ChatArtifactVersion)
        .where(
            ChatArtifactVersion.artifact_id == v1.artifact_id,
            ChatArtifactVersion.version == 2,
        )
        .values(chat_session_id=None)
    )
    db_session.commit()
    reader = make_test_user("library_serving_chat_file_reader")
    try:
        assert not _can_get(db_session, v2, reader)
        _share(db_session, chat)
        for file in (v1, v2):
            assert _can_get(db_session, file, reader)
        found = resolve_readable_artifact_version(
            db_session, reader, v1.artifact_id, None
        )
        assert found is not None and found.file.version == 2
    finally:
        db_session.rollback()
        delete_chat_artifact_files([v1.file_id, v2.file_id])
        db_session.execute(
            delete(ChatArtifact).where(ChatArtifact.id == v1.artifact_id)
        )
        db_session.commit()
