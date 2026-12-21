"""POST /library/files/{id}/save: only the owner of the chat that published a
chat file saves it to the Library; the same file moves in and search can
then find it. A chat delete deletes the chat files that nobody saved."""

from collections.abc import Callable, Generator
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.auth.users import current_user
from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db import library_files
from onyx.db.chat import delete_chat_session, save_chat_artifact
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import ChatArtifactIndexStatus
from onyx.db.library_folders import create_folder
from onyx.db.library_roots import get_or_create_my_files_root
from onyx.db.models import ChatArtifact, ChatArtifactVersion, ChatSession, User
from onyx.error_handling.exceptions import register_onyx_exception_handlers
from onyx.server.features.library import api as library_api
from onyx.server.features.library.models import LibraryFileView
from onyx.tools.tool_implementations.sandbox.models import ArtifactAtPath
from tests.external_dependency_unit.conftest import MakeTestUser

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")

Save = Callable[..., Response]


@pytest.fixture(autouse=True)
def sent(monkeypatch: pytest.MonkeyPatch) -> list[UUID]:
    """The files whose indexing task a save sends."""
    sent: list[UUID] = []
    monkeypatch.setattr(library_files, "send_chat_artifact_index_tasks", sent.extend)
    return sent


@pytest.fixture
def save(db_session: Session) -> Generator[Save, None, None]:
    """Call the save route as a user: `save(user, file_id, folder_id=...)`."""
    app = FastAPI()
    app.include_router(library_api.router)
    register_onyx_exception_handlers(app)

    def request_session() -> Generator[Session, None, None]:
        with Session(db_session.get_bind()) as session:
            yield session

    app.dependency_overrides[get_session] = request_session
    with TestClient(app) as client:

        def call(user: User, file_id: UUID, folder_id: UUID | None = None) -> Response:
            app.dependency_overrides[current_user] = lambda: user
            return client.post(
                f"/library/files/{file_id}/save",
                json=None if folder_id is None else {"folder_id": str(folder_id)},
            )

        yield call


def _chat(db_session: Session, user: User) -> ChatSession:
    chat = ChatSession(id=uuid4(), user_id=user.id, persona_id=DEFAULT_PERSONA_ID)
    db_session.add(chat)
    db_session.commit()
    return chat


def _publish(chat: ChatSession, name: str = "report.md") -> UUID:
    published = save_chat_artifact(
        b"# Report\n",
        name=name,
        mime_type="text/markdown",
        target=ArtifactAtPath(chat_session_id=chat.id, path=f"/w/{name}"),
        title=None,
        thumbnail=None,
        preview_pdf=None,
    )
    assert published.artifact_id is not None
    return published.artifact_id


def _artifact(db_session: Session, artifact_id: UUID) -> ChatArtifact | None:
    db_session.expire_all()
    return db_session.get(ChatArtifact, artifact_id)


def test_the_owner_saves_a_chat_file_to_the_library(
    db_session: Session, make_test_user: MakeTestUser, save: Save, sent: list[UUID]
) -> None:
    owner = make_test_user("library_save_owner")
    root = get_or_create_my_files_root(db_session, owner.id)
    folder = create_folder(db_session, parent=root, name="Plans", actor_id=owner.id)
    db_session.commit()
    folder_id, root_id = folder.id, root.id
    artifact_id = _publish(_chat(db_session, owner))
    artifact = _artifact(db_session, artifact_id)
    assert artifact is not None and artifact.root_id is None

    response = save(owner, artifact_id, folder_id)

    assert response.status_code == 200, response.text
    view = LibraryFileView.model_validate(response.json())
    assert (view.id, view.name, view.folder_id, view.newest_version) == (
        artifact_id,
        "report.md",
        folder_id,
        1,
    )
    artifact = _artifact(db_session, artifact_id)
    assert artifact is not None
    assert (artifact.folder_id, artifact.root_id) == (folder_id, root_id)
    assert artifact.ancestor_ids == [root_id, folder_id]
    assert artifact.index_status == ChatArtifactIndexStatus.PENDING
    assert sent == [artifact_id]

    # A save of a Library file changes nothing, also with another folder.
    again = save(owner, artifact_id)
    assert again.status_code == 200, again.text
    assert LibraryFileView.model_validate(again.json()).folder_id == folder_id
    assert sent == [artifact_id]


def test_a_saved_file_gets_a_free_name(
    db_session: Session, make_test_user: MakeTestUser, save: Save
) -> None:
    owner = make_test_user("library_save_names")
    chat = _chat(db_session, owner)
    first = _publish(chat, "report.md")
    second = _publish(_chat(db_session, owner), "report.md")

    names = [save(owner, file_id).json()["name"] for file_id in (first, second)]

    assert names == ["report.md", "report (2).md"]


def test_only_the_owner_of_the_chat_saves_its_file(
    db_session: Session, make_test_user: MakeTestUser, save: Save, sent: list[UUID]
) -> None:
    owner = make_test_user("library_save_chat_owner")
    other = make_test_user("library_save_other")
    other_root = get_or_create_my_files_root(db_session, other.id)
    other_root_id = other_root.id
    db_session.commit()
    chat = _chat(db_session, owner)
    artifact_id = _publish(chat)

    refused = [
        save(other, artifact_id).status_code,
        # Into a folder of another user.
        save(owner, artifact_id, other_root_id).status_code,
        save(owner, uuid4()).status_code,
    ]
    chat.deleted = True
    db_session.commit()
    refused.append(save(owner, artifact_id).status_code)

    assert refused == [404] * 4
    artifact = _artifact(db_session, artifact_id)
    assert artifact is not None
    assert (artifact.folder_id, artifact.root_id) == (None, None)
    assert artifact.index_status == ChatArtifactIndexStatus.REMOVED
    assert sent == []


def test_a_chat_delete_deletes_only_the_files_that_nobody_saved(
    db_session: Session, make_test_user: MakeTestUser, save: Save
) -> None:
    owner = make_test_user("library_save_chat_delete")
    chat = _chat(db_session, owner)
    chat_only = _publish(chat, "draft.md")
    saved = _publish(chat, "final.md")
    assert save(owner, saved).status_code == 200

    delete_chat_session(owner.id, chat.id, db_session, hard_delete=True)

    assert _artifact(db_session, chat_only) is None
    assert not db_session.scalars(
        select(ChatArtifactVersion.version).where(
            ChatArtifactVersion.artifact_id == chat_only
        )
    ).all()
    kept = _artifact(db_session, saved)
    assert kept is not None and kept.root_id is not None
