"""Which chat a published version belongs to: the files a chat lists, who may
open them, and the chats that a title search or an open may name."""

from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy import update
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID, FileOrigin, MessageType
from onyx.db import library_files
from onyx.db.chat import (
    get_chat_published_files,
    get_or_create_root_message,
    get_user_artifact_search_candidates,
    save_chat_artifact,
)
from onyx.db.enums import ChatSessionSharedStatus
from onyx.db.library_files import save_chat_file_to_library
from onyx.db.library_versions import can_read_library_version, list_versions
from onyx.db.models import ChatArtifactVersion, ChatMessage, ChatSession, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import get_default_file_store
from onyx.server.query_and_chat.chat_backend import (
    _chat_session_file_record,
    open_library_file_in_chat,
)
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactAtPath,
    LibraryListFilters,
    PublishedFile,
)
from tests.external_dependency_unit.conftest import MakeTestUser

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")


@pytest.fixture(autouse=True)
def no_index_sends(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(library_files, "send_chat_artifact_index_tasks", lambda _ids: 0)


def _chat(
    db_session: Session, user: User, title: str = "A chat", *, shared: bool = False
) -> ChatSession:
    chat = ChatSession(
        id=uuid4(),
        user_id=user.id,
        persona_id=DEFAULT_PERSONA_ID,
        description=title,
        shared_status=ChatSessionSharedStatus.PUBLIC
        if shared
        else ChatSessionSharedStatus.PRIVATE,
    )
    db_session.add(chat)
    db_session.commit()
    return chat


def _publish(chat: ChatSession) -> PublishedFile:
    return save_chat_artifact(
        b"text",
        name="a.md",
        mime_type="text/plain",
        target=ArtifactAtPath(chat_session_id=chat.id, path="/w/a.md"),
        title=None,
        thumbnail=None,
        preview_pdf=None,
    )


@pytest.mark.parametrize("in_library", [False, True])
def test_a_version_from_before_the_chat_tag_belongs_to_its_files_chat(
    db_session: Session, make_test_user: MakeTestUser, in_library: bool
) -> None:
    owner = make_test_user("version_chat_owner")
    reader = make_test_user("version_chat_reader")
    chat = _chat(db_session, owner, shared=True)
    # The file of another chat: a lookup that is not tied to its version finds it.
    _publish(_chat(db_session, make_test_user("other_file_owner")))
    file = _publish(chat)
    artifact_id = file.artifact_id
    assert artifact_id is not None
    version = update(ChatArtifactVersion).where(
        ChatArtifactVersion.file_id == file.file_id
    )
    db_session.execute(version.values(chat_session_id=None))
    db_session.commit()
    if in_library:
        assert save_chat_file_to_library(db_session, owner, artifact_id, None)

    for owner_files_only in (False, True):
        [listed] = get_chat_published_files(
            chat.id, db_session, owner_files_only=owner_files_only
        )
        assert listed.file_id == file.file_id
    assert list_versions(db_session, artifact_id)[0].chat_session_id == chat.id
    assert can_read_library_version(db_session, reader, artifact_id, 1)

    # A user's own save has no chat tag either, and stays out of the chat.
    db_session.execute(version.values(created_by_user_id=owner.id))
    db_session.commit()
    if in_library:
        assert get_chat_published_files(chat.id, db_session) == []
        assert not can_read_library_version(db_session, reader, artifact_id, 1)


def test_a_chat_reader_gets_a_listed_published_file_only_by_the_version_rule(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    owner = make_test_user("listed_file_owner")
    reader = make_test_user("listed_file_reader")
    shared = _chat(db_session, owner, shared=True)
    own = _publish(shared)
    of_private_chat = _publish(_chat(db_session, owner))
    attachment = get_default_file_store().save_file(
        content=MagicMock(read=lambda *_: b"upload"),
        display_name="upload.txt",
        file_origin=FileOrigin.CHAT_UPLOAD,
        file_type="text/plain",
    )
    listed = [own.file_id, of_private_chat.file_id, attachment]
    db_session.add(
        ChatMessage(
            chat_session_id=shared.id,
            parent_message_id=get_or_create_root_message(shared.id, db_session).id,
            message="Done",
            token_count=1,
            message_type=MessageType.ASSISTANT,
            files=[{"id": file_id, "type": "document"} for file_id in listed],
        )
    )
    db_session.commit()
    request = MagicMock(headers={})

    def opened(user: User, file_id: str) -> bool:
        try:
            _chat_session_file_record(shared.id, file_id, user, request, db_session)
        except OnyxError as e:
            assert e.error_code == OnyxErrorCode.NOT_FOUND
            return False
        return True

    assert [opened(owner, file_id) for file_id in listed] == [True, True, True]
    assert [opened(reader, file_id) for file_id in listed] == [True, False, True]


def test_a_deleted_chat_gives_no_title_match_and_takes_no_open(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    owner = make_test_user("deleted_chat_owner")
    chat = _chat(db_session, owner, "Ospreys")
    artifact_id = _publish(chat).artifact_id
    assert artifact_id is not None
    save_chat_file_to_library(db_session, owner, artifact_id, None)

    def matches() -> object:
        return get_user_artifact_search_candidates(
            db_session,
            owner.id,
            chat_session_id=None,
            in_chat=None,
            filters=LibraryListFilters(),
            artifact_ids=None,
            term_sets=[["osprey"], ["a.md"]],
            limit=5,
        )

    assert matches() == [(artifact_id, (True, True))]
    open_library_file_in_chat(chat.id, artifact_id, owner, db_session)

    chat.deleted = True
    db_session.commit()

    assert matches() == [(artifact_id, (False, True))]
    with pytest.raises(OnyxError) as refused:
        open_library_file_in_chat(chat.id, artifact_id, owner, db_session)
    assert refused.value.error_code == OnyxErrorCode.NOT_FOUND
