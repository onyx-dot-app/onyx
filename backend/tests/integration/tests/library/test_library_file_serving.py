"""GET /chat/file/{id} and GET /chat/artifacts/{id} serve a Library file to
its owner, and serve a shared chat's reader only the versions that chat made
(the version rule)."""

from collections.abc import Callable, Iterator
from uuid import UUID

import httpx
import pytest
from pydantic import BaseModel
from sqlalchemy import delete, update

from onyx.db.chat import delete_chat_artifact_files, save_chat_artifact
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    LibraryFolder,
)
from onyx.indexing.chat_artifact_index import delete_chat_artifacts_from_index
from onyx.server.features.library.models import PatchItemRequest
from onyx.server.query_and_chat.models import ChatArtifactFile
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactAtPath,
    ArtifactById,
    ArtifactTarget,
)
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.library import LibraryManager
from tests.integration.common_utils.test_models import (
    DATestLLMProvider,
    DATestUser,
)


class _LibraryFile(BaseModel):
    artifact_id: UUID
    v1_file_id: str
    v2_file_id: str


def _publish(target: ArtifactTarget, content: bytes) -> tuple[UUID, str]:
    published = save_chat_artifact(
        content,
        name="report.md",
        mime_type="text/markdown",
        target=target,
        title=None,
        thumbnail=None,
        preview_pdf=None,
    )
    if published.artifact_id is None:
        raise RuntimeError("save_chat_artifact always sets the artifact")
    return published.artifact_id, published.file_id


def _get_file(file_id: str, user: DATestUser) -> httpx.Response:
    return client.get(f"{API_SERVER_URL}/chat/file/{file_id}", headers=user.headers)


def _get_artifact(
    artifact_id: UUID, version: int | None, user: DATestUser
) -> httpx.Response:
    params = {} if version is None else {"version": str(version)}
    return client.get(
        f"{API_SERVER_URL}/chat/artifacts/{artifact_id}",
        params=params,
        headers=user.headers,
    )


def _share_chat(chat_session_id: UUID, user: DATestUser) -> None:
    client.patch(
        f"{API_SERVER_URL}/chat/chat-session/{chat_session_id}",
        json={"sharing_status": "public"},
        headers=user.headers,
    ).raise_for_status()


@pytest.fixture
def owner(user_factory: Callable[[], DATestUser]) -> DATestUser:
    return user_factory()


@pytest.fixture
def library_file(
    owner: DATestUser,
    llm_provider: DATestLLMProvider,  # noqa: ARG001
) -> Iterator[tuple[_LibraryFile, UUID]]:
    """A file in the owner's My files with v1 made in chat A and v2 in chat
    B, and chat A's id. Both chats are private."""
    chat_a = ChatSessionManager.create(user_performing_action=owner)
    chat_b = ChatSessionManager.create(user_performing_action=owner)
    artifact_id, v1_file_id = _publish(
        ArtifactAtPath(chat_session_id=chat_a.id, path="/workspace/report.md"), b"v1"
    )
    client.post(
        f"{API_SERVER_URL}/library/files/{artifact_id}/save", headers=owner.headers
    ).raise_for_status()
    _, v2_file_id = _publish(ArtifactById(artifact_id=artifact_id), b"v2")
    with get_session_with_current_tenant() as db_session:
        db_session.execute(
            update(ChatArtifactVersion)
            .where(
                ChatArtifactVersion.artifact_id == artifact_id,
                ChatArtifactVersion.version == 2,
            )
            .values(chat_session_id=chat_b.id)
        )
        db_session.commit()
    try:
        yield (
            _LibraryFile(
                artifact_id=artifact_id, v1_file_id=v1_file_id, v2_file_id=v2_file_id
            ),
            chat_a.id,
        )
    finally:
        delete_chat_artifacts_from_index([artifact_id])
        delete_chat_artifact_files([v1_file_id, v2_file_id])
        with get_session_with_current_tenant() as db_session:
            db_session.execute(
                delete(ChatArtifact).where(ChatArtifact.id == artifact_id)
            )
            # The user delete of user_factory needs the root gone.
            db_session.execute(
                delete(LibraryFolder).where(
                    LibraryFolder.owner_user_id == UUID(owner.id)
                )
            )
            db_session.commit()


def test_the_owner_gets_the_file_and_another_user_gets_404(
    owner: DATestUser,
    user_factory: Callable[[], DATestUser],
    library_file: tuple[_LibraryFile, UUID],
) -> None:
    file, _ = library_file
    stranger = user_factory()

    for file_id in (file.v1_file_id, file.v2_file_id):
        assert _get_file(file_id, owner).status_code == 200
        assert _get_file(file_id, stranger).status_code == 404

    response = _get_artifact(file.artifact_id, None, owner)
    assert response.status_code == 200
    assert response.json()["version"] == 2
    assert _get_artifact(file.artifact_id, None, stranger).status_code == 404
    assert _get_artifact(file.artifact_id, 1, stranger).status_code == 404


def test_shared_chat_reader_gets_only_that_chats_versions(
    owner: DATestUser,
    user_factory: Callable[[], DATestUser],
    library_file: tuple[_LibraryFile, UUID],
) -> None:
    file, chat_a_id = library_file
    reader = user_factory()
    assert _get_file(file.v1_file_id, reader).status_code == 404
    _share_chat(chat_a_id, owner)

    response = _get_file(file.v1_file_id, reader)
    assert response.status_code == 200
    assert response.content == b"v1"
    assert _get_file(file.v2_file_id, reader).status_code == 404

    v1 = _get_artifact(file.artifact_id, 1, reader)
    assert v1.status_code == 200
    assert v1.json()["access"] == "chat_reader"
    assert _get_artifact(file.artifact_id, 2, reader).status_code == 404
    # Without a version, the reader gets the newest version chat A made.
    newest = _get_artifact(file.artifact_id, None, reader)
    assert newest.status_code == 200
    assert newest.json()["version"] == 1

    # The shared view lists chat A's version only.
    shared = client.get(
        f"{API_SERVER_URL}/chat/get-chat-session/{chat_a_id}",
        params={"is_shared": "true"},
        headers=reader.headers,
    )
    shared.raise_for_status()
    assert [
        (listed["artifact_id"], listed["version"])
        for listed in shared.json()["published_files"]
    ] == [(str(file.artifact_id), 1)]


def test_artifact_carries_the_library_file_only_for_its_owner(
    owner: DATestUser,
    user_factory: Callable[[], DATestUser],
    library_file: tuple[_LibraryFile, UUID],
) -> None:
    file, chat_a_id = library_file
    LibraryManager.patch_file(
        file.artifact_id, PatchItemRequest(name="renamed.md"), owner
    )

    response = _get_artifact(file.artifact_id, None, owner)
    response.raise_for_status()
    opened = ChatArtifactFile.model_validate(response.json())
    assert opened.library is not None
    assert opened.library.id == file.artifact_id
    assert opened.library.name == "renamed.md"

    # A reader of the shared chat does not own the Library file.
    reader = user_factory()
    _share_chat(chat_a_id, owner)
    response = _get_artifact(file.artifact_id, None, reader)
    response.raise_for_status()
    as_reader = ChatArtifactFile.model_validate(response.json())
    assert as_reader.access == "chat_reader"
    assert as_reader.library is None
