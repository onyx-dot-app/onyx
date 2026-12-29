import time
from collections.abc import Callable, Iterator
from uuid import UUID

import pytest
from sqlalchemy import delete, select, update

from onyx.db.chat import delete_chat_artifact_files, save_chat_artifact
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import ChatArtifactIndexStatus
from onyx.db.file_record import get_filerecord_by_file_id_optional
from onyx.db.models import ChatArtifact, LibraryFolder
from onyx.db.search_settings import get_current_search_settings
from onyx.document_index.factory import build_opensearch_document_index
from onyx.file_store.file_store import get_default_file_store
from onyx.indexing.chat_artifact_index import delete_chat_artifacts_from_index
from onyx.tools.tool_implementations.sandbox.models import ArtifactAtPath
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.reset import reset_all
from tests.integration.common_utils.test_models import DATestLLMProvider, DATestUser

MESSAGE = "Hi"
INDEX_TIMEOUT_SECONDS = 120


@pytest.fixture(scope="module", autouse=True)
def reset_for_module() -> None:
    """Reset all data once before running any tests in this module."""
    reset_all()


def test_soft_delete_chat_session(
    basic_user: DATestUser,
    llm_provider: DATestLLMProvider,  # noqa: ARG001
) -> None:
    """
    Test soft deletion of a chat session.
    Soft delete should mark the chat as deleted but keep it in the database.
    """
    test_chat_session = ChatSessionManager.create(
        persona_id=0,  # Use default persona
        description="Test chat session for soft deletion",
        user_performing_action=basic_user,
    )

    response = ChatSessionManager.send_message(
        chat_session_id=test_chat_session.id,
        message=MESSAGE,
        user_performing_action=basic_user,
    )

    assert response.error is None, "Chat response should not have an error"
    assert len(response.full_message) > 0, "Chat response should not be empty"

    # Verify that the chat session can be retrieved before deletion
    chat_history = ChatSessionManager.get_chat_history(
        chat_session=test_chat_session,
        user_performing_action=basic_user,
    )
    assert len(chat_history) > 0, "Chat session should have messages"

    deletion_success = ChatSessionManager.soft_delete(
        chat_session=test_chat_session,
        user_performing_action=basic_user,
    )

    assert deletion_success, "Chat session soft deletion should succeed"

    assert ChatSessionManager.verify_soft_deleted(
        chat_session=test_chat_session,
        user_performing_action=basic_user,
    ), "Chat session should be soft deleted"

    # Verify that normal access is blocked
    assert ChatSessionManager.verify_deleted(
        chat_session=test_chat_session,
        user_performing_action=basic_user,
    ), "Chat session should not be accessible normally after soft delete"


def test_hard_delete_chat_session(
    basic_user: DATestUser,
    llm_provider: DATestLLMProvider,  # noqa: ARG001
) -> None:
    """
    Test hard deletion of a chat session.
    Hard delete should completely remove the chat from the database.
    """
    test_chat_session = ChatSessionManager.create(
        persona_id=0,  # Use default persona
        description="Test chat session for hard deletion",
        user_performing_action=basic_user,
    )

    response = ChatSessionManager.send_message(
        chat_session_id=test_chat_session.id,
        message=MESSAGE,
        user_performing_action=basic_user,
    )

    assert response.error is None, "Chat response should not have an error"
    assert len(response.full_message) > 0, "Chat response should not be empty"

    # Verify that the chat session can be retrieved before deletion
    chat_history = ChatSessionManager.get_chat_history(
        chat_session=test_chat_session,
        user_performing_action=basic_user,
    )
    assert len(chat_history) > 0, "Chat session should have messages"

    deletion_success = ChatSessionManager.hard_delete(
        chat_session=test_chat_session,
        user_performing_action=basic_user,
    )

    assert deletion_success, "Chat session hard deletion should succeed"

    assert ChatSessionManager.verify_hard_deleted(
        chat_session=test_chat_session,
        user_performing_action=basic_user,
    ), "Chat session should be hard deleted"

    assert ChatSessionManager.verify_deleted(
        chat_session=test_chat_session,
        user_performing_action=basic_user,
    ), "Chat session should not be accessible after hard delete"

    # Verify it's not soft deleted (since it doesn't exist at all)
    assert not ChatSessionManager.verify_soft_deleted(
        chat_session=test_chat_session,
        user_performing_action=basic_user,
    ), "Hard deleted chat should not be found as soft deleted"


def test_multiple_soft_deletions(
    basic_user: DATestUser,
    llm_provider: DATestLLMProvider,  # noqa: ARG001
) -> None:
    """
    Test multiple chat session soft deletions to ensure proper handling
    when there are multiple related records.
    """
    chat_sessions = []

    for i in range(3):
        chat_session = ChatSessionManager.create(
            persona_id=0,
            description=f"Test chat session {i} for multi-soft-deletion",
            user_performing_action=basic_user,
        )

        ChatSessionManager.send_message(
            chat_session_id=chat_session.id,
            message=f"Tell me about topic {i} with detailed analysis",
            user_performing_action=basic_user,
        )

        chat_sessions.append(chat_session)

    # Soft delete all chat sessions
    for chat_session in chat_sessions:
        deletion_success = ChatSessionManager.soft_delete(
            chat_session=chat_session,
            user_performing_action=basic_user,
        )
        assert deletion_success, f"Failed to soft delete chat {chat_session.id}"

    for chat_session in chat_sessions:
        assert ChatSessionManager.verify_soft_deleted(
            chat_session=chat_session,
            user_performing_action=basic_user,
        ), f"Chat {chat_session.id} should be soft deleted"

        assert ChatSessionManager.verify_deleted(
            chat_session=chat_session,
            user_performing_action=basic_user,
        ), f"Chat {chat_session.id} should not be accessible normally"


def test_multiple_hard_deletions_with_agent_data(
    basic_user: DATestUser,
    llm_provider: DATestLLMProvider,  # noqa: ARG001
) -> None:
    """
    Test multiple chat session hard deletions to ensure CASCADE deletes work correctly
    when there are multiple related records.
    """
    chat_sessions = []

    for i in range(3):
        chat_session = ChatSessionManager.create(
            persona_id=0,
            description=f"Test chat session {i} for multi-hard-deletion",
            user_performing_action=basic_user,
        )

        ChatSessionManager.send_message(
            chat_session_id=chat_session.id,
            message=f"Tell me about topic {i} with detailed analysis",
            user_performing_action=basic_user,
        )

        chat_sessions.append(chat_session)

    # Hard delete all chat sessions
    for chat_session in chat_sessions:
        deletion_success = ChatSessionManager.hard_delete(
            chat_session=chat_session,
            user_performing_action=basic_user,
        )
        assert deletion_success, f"Failed to hard delete chat {chat_session.id}"

    for chat_session in chat_sessions:
        assert ChatSessionManager.verify_hard_deleted(
            chat_session=chat_session,
            user_performing_action=basic_user,
        ), f"Chat {chat_session.id} should be hard deleted"

        assert ChatSessionManager.verify_deleted(
            chat_session=chat_session,
            user_performing_action=basic_user,
        ), f"Chat {chat_session.id} should not be accessible"


def test_soft_vs_hard_delete_edge_cases(
    basic_user: DATestUser,
    llm_provider: DATestLLMProvider,  # noqa: ARG001
) -> None:
    """
    Test edge cases for both soft and hard deletion to ensure robustness.
    """
    # Test 1: Soft delete a chat session with no messages
    empty_chat_session_soft = ChatSessionManager.create(
        persona_id=0,
        description="Empty chat session for soft delete",
        user_performing_action=basic_user,
    )

    # Soft delete without sending any messages
    deletion_success = ChatSessionManager.soft_delete(
        chat_session=empty_chat_session_soft,
        user_performing_action=basic_user,
    )
    assert deletion_success, "Empty chat session should be soft deletable"
    assert ChatSessionManager.verify_soft_deleted(
        chat_session=empty_chat_session_soft,
        user_performing_action=basic_user,
    ), "Empty chat session should be confirmed as soft deleted"

    # Test 2: Hard delete a chat session with no messages
    empty_chat_session_hard = ChatSessionManager.create(
        persona_id=0,
        description="Empty chat session for hard delete",
        user_performing_action=basic_user,
    )

    # Hard delete without sending any messages
    deletion_success = ChatSessionManager.hard_delete(
        chat_session=empty_chat_session_hard,
        user_performing_action=basic_user,
    )
    assert deletion_success, "Empty chat session should be hard deletable"
    assert ChatSessionManager.verify_hard_deleted(
        chat_session=empty_chat_session_hard,
        user_performing_action=basic_user,
    ), "Empty chat session should be confirmed as hard deleted"

    # Test 3: Soft delete a chat session with multiple messages
    multi_message_chat_soft = ChatSessionManager.create(
        persona_id=0,
        description="Multi-message chat session for soft delete",
        user_performing_action=basic_user,
    )

    for i in range(3):
        ChatSessionManager.send_message(
            chat_session_id=multi_message_chat_soft.id,
            message=f"Message {i}: Tell me about different aspects of this topic",
            user_performing_action=basic_user,
        )

    chat_history = ChatSessionManager.get_chat_history(
        chat_session=multi_message_chat_soft,
        user_performing_action=basic_user,
    )
    assert len(chat_history) >= 3, "Chat should have multiple messages"

    # Soft delete the chat with multiple messages
    deletion_success = ChatSessionManager.soft_delete(
        chat_session=multi_message_chat_soft,
        user_performing_action=basic_user,
    )
    assert deletion_success, "Multi-message chat session should be soft deletable"
    assert ChatSessionManager.verify_soft_deleted(
        chat_session=multi_message_chat_soft,
        user_performing_action=basic_user,
    ), "Multi-message chat session should be confirmed as soft deleted"

    # Test 4: Hard delete a chat session with multiple messages
    multi_message_chat_hard = ChatSessionManager.create(
        persona_id=0,
        description="Multi-message chat session for hard delete",
        user_performing_action=basic_user,
    )

    for i in range(3):
        ChatSessionManager.send_message(
            chat_session_id=multi_message_chat_hard.id,
            message=f"Message {i}: Tell me about different aspects of this topic",
            user_performing_action=basic_user,
        )

    chat_history = ChatSessionManager.get_chat_history(
        chat_session=multi_message_chat_hard,
        user_performing_action=basic_user,
    )
    assert len(chat_history) >= 3, "Chat should have multiple messages"

    # Hard delete the chat with multiple messages
    deletion_success = ChatSessionManager.hard_delete(
        chat_session=multi_message_chat_hard,
        user_performing_action=basic_user,
    )
    assert deletion_success, "Multi-message chat session should be hard deletable"
    assert ChatSessionManager.verify_hard_deleted(
        chat_session=multi_message_chat_hard,
        user_performing_action=basic_user,
    ), "Multi-message chat session should be confirmed as hard deleted"


def _wait_until_indexed(artifact_id: UUID) -> None:
    """Wait for the worker to run the indexing task of the save."""
    deadline = time.monotonic() + INDEX_TIMEOUT_SECONDS
    status: ChatArtifactIndexStatus | None = None
    while time.monotonic() < deadline:
        with get_session_with_current_tenant() as db_session:
            status = db_session.scalar(
                select(ChatArtifact.index_status).where(ChatArtifact.id == artifact_id)
            )
        if status == ChatArtifactIndexStatus.INDEXED:
            return
        time.sleep(1)  # test-flakes: allow polls the indexing worker
    raise TimeoutError(f"File {artifact_id} is {status}, not indexed")


def _publish_and_index(
    chat_session_id: UUID, path: str, owner: DATestUser
) -> tuple[UUID, str]:
    """(artifact id, file id) of a file published into the chat at `path`,
    saved to the owner's Library, and indexed by its task."""
    published = save_chat_artifact(
        f"# Notes\n\nSaved at {path}.\n".encode(),
        name=path.rsplit("/", 1)[-1],
        mime_type="text/markdown",
        target=ArtifactAtPath(chat_session_id=chat_session_id, path=path),
        title=None,
        thumbnail=None,
        preview_pdf=None,
    )
    if published.artifact_id is None:
        raise RuntimeError("save_chat_artifact always sets the artifact")
    response = client.post(
        f"{API_SERVER_URL}/library/files/{published.artifact_id}/save",
        headers=owner.headers,
    )
    response.raise_for_status()
    _wait_until_indexed(published.artifact_id)
    # The check refreshes the index: a delete by query cannot see a write
    # that is not refreshed yet.
    assert _indexed([str(published.artifact_id)]) == {str(published.artifact_id)}
    return published.artifact_id, published.file_id


def _indexed(document_ids: list[str]) -> set[str]:
    with get_session_with_current_tenant() as db_session:
        search_settings = get_current_search_settings(db_session)
    return build_opensearch_document_index(
        search_settings
    ).get_documents_with_any_chunk(document_ids)


def _assert_library_file_kept(
    artifact_id: UUID, file_id: str, user: DATestUser, *, hard: bool
) -> None:
    """The row, the blob and the search document survive the chat delete,
    and the owner still downloads and opens the file."""
    with get_session_with_current_tenant() as db_session:
        artifact = db_session.get(ChatArtifact, artifact_id)
        assert artifact is not None
        assert artifact.folder_id is not None
        assert (artifact.chat_session_id is None) == hard
        assert artifact.index_status == ChatArtifactIndexStatus.INDEXED
        assert get_filerecord_by_file_id_optional(file_id, db_session) is not None
    assert get_default_file_store().read_file(file_id).read()
    assert _indexed([str(artifact_id)]) == {str(artifact_id)}

    response = client.get(f"{API_SERVER_URL}/chat/file/{file_id}", headers=user.headers)
    assert response.status_code == 200
    assert b"Saved at" in response.content
    opened = client.get(
        f"{API_SERVER_URL}/chat/artifacts/{artifact_id}", headers=user.headers
    )
    assert opened.status_code == 200
    # The deleted chat no longer opens; the file opens alone.
    assert opened.json()["access"] == "file_only"
    assert opened.json()["chat_id"] is None


@pytest.fixture
def library_cleanup() -> Iterator[list[tuple[UUID, str]]]:
    """(artifact id, file id) of files to delete after the test: a kept
    Library file has no chat left to delete it."""
    created: list[tuple[UUID, str]] = []
    yield created
    artifact_ids = [artifact_id for artifact_id, _ in created]
    delete_chat_artifacts_from_index(artifact_ids)
    for _, file_id in created:
        delete_chat_artifact_files([file_id])
    with get_session_with_current_tenant() as db_session:
        root_ids = [
            root_id
            for root_id in db_session.scalars(
                select(ChatArtifact.root_id).where(ChatArtifact.id.in_(artifact_ids))
            )
            if root_id is not None
        ]
        db_session.execute(
            delete(ChatArtifact).where(ChatArtifact.id.in_(artifact_ids))
        )
        db_session.execute(delete(LibraryFolder).where(LibraryFolder.id.in_(root_ids)))
        db_session.commit()


def test_hard_delete_keeps_library_file(
    user_factory: Callable[[], DATestUser],
    llm_provider: DATestLLMProvider,  # noqa: ARG001
    library_cleanup: list[tuple[UUID, str]],
) -> None:
    user = user_factory()
    chat = ChatSessionManager.create(user_performing_action=user)
    kept_id, kept_file_id = _publish_and_index(chat.id, "/workspace/kept.md", user)
    gone_id, gone_file_id = _publish_and_index(chat.id, "/workspace/gone.md", user)
    library_cleanup.extend([(kept_id, kept_file_id), (gone_id, gone_file_id)])
    with get_session_with_current_tenant() as db_session:
        # An old pod's file: not in the Library, so the delete removes it.
        db_session.execute(
            update(ChatArtifact)
            .where(ChatArtifact.id == gone_id)
            .values(folder_id=None, root_id=None, ancestor_ids=[])
        )
        db_session.commit()

    assert ChatSessionManager.hard_delete(chat, user)
    assert ChatSessionManager.verify_hard_deleted(chat, user)

    _assert_library_file_kept(kept_id, kept_file_id, user, hard=True)
    with get_session_with_current_tenant() as db_session:
        assert db_session.get(ChatArtifact, gone_id) is None
        assert get_filerecord_by_file_id_optional(gone_file_id, db_session) is None
    # Its search document goes with its row.
    assert _indexed([str(gone_id)]) == set()


def test_soft_delete_keeps_library_file(
    user_factory: Callable[[], DATestUser],
    llm_provider: DATestLLMProvider,  # noqa: ARG001
    library_cleanup: list[tuple[UUID, str]],
) -> None:
    user = user_factory()
    chat = ChatSessionManager.create(user_performing_action=user)
    artifact_id, file_id = _publish_and_index(chat.id, "/workspace/kept.md", user)
    library_cleanup.append((artifact_id, file_id))

    assert ChatSessionManager.soft_delete(chat, user)
    assert ChatSessionManager.verify_soft_deleted(chat, user)

    _assert_library_file_kept(artifact_id, file_id, user, hard=False)
