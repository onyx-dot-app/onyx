"""Indexing published files (chat artifacts) against Postgres, the file
store and OpenSearch, with in-process embeddings and the Celery task functions
called directly: the newest version replaces the older one, the indexing state on the
artifact row, the beat, the re-flags at an embedding model swap and an
email change, and the artifact operations that change or delete an indexed
artifact."""

from collections.abc import Generator, Sequence
from datetime import timedelta
from io import BytesIO
from unittest.mock import MagicMock, PropertyMock, patch
from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue
from sqlalchemy import delete, update
from sqlalchemy.orm import Session

from onyx.access.utils import prefix_user_email
from onyx.background.celery.tasks.chat_artifact_indexing import tasks
from onyx.background.celery.tasks.chat_artifact_indexing.tasks import (
    check_for_chat_artifact_indexing,
    process_single_chat_artifact,
)
from onyx.background.celery.versioned_apps.client import app as client_app
from onyx.cache.factory import get_cache_backend
from onyx.configs import app_configs
from onyx.configs.constants import (
    CELERY_USER_FILE_PROCESSING_TASK_EXPIRES,
    CHAT_ARTIFACT_INDEX_MAX_ATTEMPTS,
    DEFAULT_PERSONA_ID,
    DocumentSource,
    FileOrigin,
    OnyxCeleryPriority,
    OnyxCeleryQueues,
    OnyxCeleryTask,
)
from onyx.context.search.models import IndexFilters, InferenceChunk
from onyx.db import chat as chat_db
from onyx.db import library_files
from onyx.db.chat import (
    delete_chat_artifact,
    delete_chat_artifact_files,
    delete_chat_session,
    delete_unpublished_chat_artifacts,
    fetch_pending_chat_artifact_ids,
    flag_chat_artifacts_for_reindex__no_commit,
    save_chat_artifact,
    start_chat_artifact_indexing,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import ChatArtifactIndexStatus
from onyx.db.library_files import save_chat_file_to_library
from onyx.db.library_folders import change_searchable, create_folder, move_items
from onyx.db.library_roots import get_or_create_my_files_root
from onyx.db.library_types import ItemKind, LibraryItemRef
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    ChatSession,
    FileRecord,
    LibraryFolder,
    User,
)
from onyx.db.search_settings import get_current_search_settings
from onyx.db.users import reconcile_user_email__no_commit
from onyx.document_index.factory import build_opensearch_document_index
from onyx.document_index.interfaces import DocumentSectionRequest
from onyx.file_store import utils as file_store_utils
from onyx.file_store.constants import ARTIFACT_TEXT_FILE_PREFIX
from onyx.file_store.file_store import (
    FILE_SIZE_MISSING_SENTINEL,
    get_default_file_store,
)
from onyx.file_store.models import ArtifactText
from onyx.indexing import chat_artifact_index
from onyx.indexing.chat_artifact_index import (
    apply_searchable_change,
    chat_artifact_queued_key,
    delete_chat_artifacts_from_index,
    send_chat_artifact_index_tasks,
)
from onyx.llm.cancellation import CancellationSignal
from onyx.tools.tool_implementations.sandbox import artifact_operations
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactAtPath,
    ManageLibraryArguments,
    PublishedFile,
    artifact_url,
)
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.conftest import MakeTestUser

pytestmark = pytest.mark.usefixtures(
    "tenant_context",
    "initialize_file_store",
    "full_deployment_setup",
    "fake_embeddings",
)

_TENANT = POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE


@pytest.fixture
def owner(make_test_user: MakeTestUser) -> User:
    return make_test_user("artifact_index_owner")


@pytest.fixture(autouse=True)
def no_save_sends(monkeypatch: pytest.MonkeyPatch) -> None:
    """A save to the Library sends no task: the tests run the beat and the
    task themselves."""
    monkeypatch.setattr(library_files, "send_chat_artifact_index_tasks", lambda _ids: 0)


@pytest.fixture
def indexed_artifacts() -> Generator[list[UUID], None, None]:
    """Artifacts whose documents the test removes from the index at the end."""
    artifact_ids: list[UUID] = []
    yield artifact_ids
    delete_chat_artifacts_from_index(artifact_ids)


def _chat(db_session: Session, user: User) -> ChatSession:
    chat = ChatSession(id=uuid4(), user_id=user.id, persona_id=DEFAULT_PERSONA_ID)
    db_session.add(chat)
    db_session.commit()
    return chat


def _publish(
    chat: ChatSession,
    content: bytes,
    name: str = "report.md",
    title: str | None = None,
    *,
    place: bool = True,
) -> PublishedFile:
    """Publish; with `place`, the owner then saves the new file to the
    Library, at the root of My files. With `place` False, it stays a chat
    file."""
    published = save_chat_artifact(
        content,
        name=name,
        mime_type="text/markdown",
        target=ArtifactAtPath(
            chat_session_id=chat.id,
            path=f"/workspace/{name}",
        ),
        title=title,
        thumbnail=None,
        preview_pdf=None,
    )
    if place:
        with get_session_with_current_tenant() as session:
            save_chat_file_to_library(
                session,
                session.get_one(User, chat.user_id),
                _artifact_id(published),
                None,
            )
    return published


def _artifact_id(file: PublishedFile) -> UUID:
    if file.artifact_id is None:
        raise RuntimeError("save_chat_artifact always sets the artifact")
    return file.artifact_id


def _run_beat(app: MagicMock) -> list[str]:
    """The artifact ids that one beat tick sends through `app`."""
    app.send_task.reset_mock()
    with (
        patch.object(
            type(check_for_chat_artifact_indexing.run.__self__),
            "app",
            new_callable=PropertyMock,
            return_value=app,
        ),
        patch.object(tasks, "celery_get_broker_client"),
        patch.object(tasks, "celery_get_queue_length", return_value=0),
        patch.object(tasks, "USER_FILE_PROCESSING_MAX_QUEUE_DEPTH", 1_000_000),
    ):
        check_for_chat_artifact_indexing.run(
            tenant_id=_TENANT  # ty: ignore[invalid-argument-type]
        )
    return [call.kwargs["kwargs"]["artifact_id"] for call in app.send_task.mock_calls]


def _index(artifact_id: UUID) -> None:
    process_single_chat_artifact.run(
        artifact_id=str(artifact_id),  # ty: ignore[invalid-argument-type]
        tenant_id=_TENANT,  # ty: ignore[invalid-argument-type]
    )


def _artifact(db_session: Session, artifact_id: UUID) -> ChatArtifact:
    db_session.expire_all()
    return db_session.get_one(ChatArtifact, artifact_id)


def _chunks(
    db_session: Session, artifact_id: UUID, *, acl_email: str | None = None
) -> list[InferenceChunk]:
    """The document's chunks in the PRESENT index, after a refresh; with
    `acl_email`, only those whose ACL holds that email."""
    document_index = build_opensearch_document_index(
        get_current_search_settings(db_session)
    )
    document_index.get_documents_with_any_chunk([str(artifact_id)])
    return document_index.id_based_retrieval(
        chunk_requests=[DocumentSectionRequest(document_id=str(artifact_id))],
        filters=IndexFilters(
            access_control_list=(
                None if acl_email is None else [prefix_user_email(acl_email)]
            )
        ),
    )


def _delete_chat(db_session: Session, chat: ChatSession) -> None:
    """Soft-delete the chat as the chat delete routes do; its artifacts have
    no document yet."""
    delete_chat_session(chat.user_id, chat.id, db_session, hard_delete=False)


def test_the_newest_version_replaces_the_older_one(
    db_session: Session, owner: User, indexed_artifacts: list[UUID]
) -> None:
    chat = _chat(db_session, owner)
    first = _publish(chat, b"# Plan\n\nThe zebrafinch budget is final.\n", title="Q3")
    artifact_id = _artifact_id(first)
    indexed_artifacts.append(artifact_id)
    assert _artifact(db_session, artifact_id).index_status == (
        ChatArtifactIndexStatus.PENDING
    )

    _index(artifact_id)

    chunks = _chunks(db_session, artifact_id)
    assert chunks
    assert {chunk.source_type for chunk in chunks} == {DocumentSource.CHAT_ARTIFACT}
    assert {chunk.semantic_identifier for chunk in chunks} == {"report.md - Q3"}
    assert all(
        artifact_url(artifact_id, 1) in (chunk.source_links or {}).values()
        for chunk in chunks
    )
    assert "zebrafinch" in " ".join(chunk.content for chunk in chunks)
    artifact = _artifact(db_session, artifact_id)
    # The ACL holds the owner's email only.
    assert _chunks(db_session, artifact_id, acl_email=owner.email)
    assert not _chunks(db_session, artifact_id, acl_email="other@example.com")
    assert (artifact.index_status, artifact.index_attempts) == (
        ChatArtifactIndexStatus.INDEXED,
        1,
    )
    # The task cached the version's text for the content tools.
    assert get_default_file_store().has_file(
        f"{ARTIFACT_TEXT_FILE_PREFIX}{first.file_id}",
        file_origin=FileOrigin.PLAINTEXT_CACHE,
        file_type="text/plain",
    )

    second = _publish(chat, b"# Plan\n\nThe kingfisher budget replaces it.\n")
    artifact = _artifact(db_session, artifact_id)
    assert (artifact.index_status, artifact.index_attempts) == (
        ChatArtifactIndexStatus.PENDING,
        0,
    )
    _index(artifact_id)

    chunks = _chunks(db_session, artifact_id)
    content = " ".join(chunk.content for chunk in chunks)
    assert "kingfisher" in content and "zebrafinch" not in content
    assert all(
        artifact_url(artifact_id, second.version or 0)
        in (chunk.source_links or {}).values()
        for chunk in chunks
    )
    assert _artifact(db_session, artifact_id).index_status == (
        ChatArtifactIndexStatus.INDEXED
    )


def test_a_file_with_no_text_is_found_by_its_name_and_links_to_its_version(
    db_session: Session, owner: User, indexed_artifacts: list[UUID]
) -> None:
    artifact_id = _artifact_id(
        _publish(_chat(db_session, owner), b"\n", name="blank.md")
    )
    indexed_artifacts.append(artifact_id)

    _index(artifact_id)

    chunks = _chunks(db_session, artifact_id)
    assert chunks
    assert all(
        (chunk.source_links or {}).get(0) == artifact_url(artifact_id, 1)
        for chunk in chunks
    )


@pytest.mark.parametrize("change", ["publish", "pickup"])
def test_a_change_after_the_pickup_skips_the_write_and_leaves_the_artifact_pending(
    db_session: Session,
    owner: User,
    indexed_artifacts: list[UUID],
    change: str,
) -> None:
    artifact_id = _artifact_id(_publish(_chat(db_session, owner), b"First draft\n"))
    indexed_artifacts.append(artifact_id)
    real_extract = file_store_utils.get_or_extract_artifact_text

    def extract_then_change(file_id: str, name: str, size: int) -> ArtifactText | None:
        # A publish, or a newer pickup of a worker that took over after this
        # one ran past its lock, lands before the write.
        db_session.execute(
            update(ChatArtifact)
            .where(ChatArtifact.id == artifact_id)
            .values(
                updated_at=ChatArtifact.updated_at + timedelta(seconds=1)
                if change == "publish"
                else ChatArtifact.updated_at,
                index_attempts=ChatArtifact.index_attempts
                + (1 if change == "pickup" else 0),
            )
        )
        db_session.commit()
        return real_extract(file_id, name, size)

    with patch.object(tasks, "get_or_extract_artifact_text", extract_then_change):
        _index(artifact_id)

    assert not _chunks(db_session, artifact_id)
    artifact = _artifact(db_session, artifact_id)
    assert artifact.index_status == ChatArtifactIndexStatus.PENDING


def test_a_swap_during_the_write_leaves_the_artifact_pending(
    db_session: Session, owner: User, indexed_artifacts: list[UUID]
) -> None:
    artifact_id = _artifact_id(_publish(_chat(db_session, owner), b"First draft\n"))
    indexed_artifacts.append(artifact_id)
    real_extract = file_store_utils.get_or_extract_artifact_text

    def extract_then_swap(file_id: str, name: str, size: int) -> ArtifactText | None:
        # A swap commits after the pickup, while the task writes the old
        # index: its statement resets the artifact.
        db_session.execute(
            update(ChatArtifact)
            .where(ChatArtifact.id == artifact_id)
            .values(index_status=ChatArtifactIndexStatus.PENDING, index_attempts=0)
        )
        db_session.commit()
        return real_extract(file_id, name, size)

    with patch.object(tasks, "get_or_extract_artifact_text", extract_then_swap):
        _index(artifact_id)

    artifact = _artifact(db_session, artifact_id)
    assert (artifact.index_status, artifact.index_attempts) == (
        ChatArtifactIndexStatus.PENDING,
        0,
    )


def test_each_pickup_counts_and_the_last_one_marks_the_artifact_failed(
    db_session: Session, owner: User
) -> None:
    artifact_id = _artifact_id(_publish(_chat(db_session, owner), b"Report\n"))

    for pickup in range(1, CHAT_ARTIFACT_INDEX_MAX_ATTEMPTS + 1):
        with (
            patch.object(tasks, "get_or_extract_artifact_text", side_effect=SystemExit),
            pytest.raises(SystemExit),
        ):
            _index(artifact_id)
        artifact = _artifact(db_session, artifact_id)
        assert (artifact.index_status, artifact.index_attempts) == (
            ChatArtifactIndexStatus.PENDING,
            pickup,
        )

    with patch.object(tasks, "get_or_extract_artifact_text") as extract:
        _index(artifact_id)

    extract.assert_not_called()
    assert _artifact(db_session, artifact_id).index_status == (
        ChatArtifactIndexStatus.FAILED
    )


@pytest.mark.parametrize("hard_delete", [False, True])
def test_a_file_whose_chat_was_deleted_reaches_indexed(
    db_session: Session,
    owner: User,
    indexed_artifacts: list[UUID],
    hard_delete: bool,
) -> None:
    """A Library file outlives its chat: its owner is its root's owner."""
    chat = _chat(db_session, owner)
    artifact_id = _artifact_id(_publish(chat, b"Report on the ospreys\n"))
    indexed_artifacts.append(artifact_id)

    delete_chat_session(owner.id, chat.id, db_session, hard_delete=hard_delete)
    artifact = _artifact(db_session, artifact_id)
    assert artifact.index_status == ChatArtifactIndexStatus.PENDING
    assert (artifact.chat_session_id is None) == hard_delete

    _index(artifact_id)

    assert _chunks(db_session, artifact_id, acl_email=owner.email)
    assert _artifact(db_session, artifact_id).index_status == (
        ChatArtifactIndexStatus.INDEXED
    )


def _upload(
    db_session: Session, owner: User, content: bytes, name: str
) -> tuple[UUID, str]:
    """An upload in the owner's root: no chat and no user_id. Returns the
    artifact and its file; the teardown finds rows by user_id, so the caller
    deletes them with _delete_upload."""
    root_id = get_or_create_my_files_root(db_session, owner.id).id
    file_id = get_default_file_store().save_file(
        content=BytesIO(content),
        display_name=name,
        file_origin=FileOrigin.CHAT_ARTIFACT,
        file_type="text/markdown",
    )
    artifact_id = uuid4()
    db_session.add(
        ChatArtifact(
            id=artifact_id,
            folder_id=root_id,
            root_id=root_id,
            ancestor_ids=[root_id],
            name=name,
        )
    )
    db_session.flush()
    db_session.add(
        ChatArtifactVersion(
            artifact_id=artifact_id,
            version=1,
            file_id=file_id,
            created_by_user_id=owner.id,
        )
    )
    db_session.commit()
    return artifact_id, file_id


def _delete_upload(db_session: Session, artifact_id: UUID, file_id: str) -> None:
    db_session.rollback()
    delete_chat_artifact_files([file_id])
    db_session.execute(delete(ChatArtifact).where(ChatArtifact.id == artifact_id))
    db_session.commit()


def test_an_uploaded_file_with_no_chat_reaches_indexed(
    db_session: Session, owner: User, indexed_artifacts: list[UUID]
) -> None:
    """An upload has no chat and no user_id; its root gives the owner."""
    artifact_id, file_id = _upload(
        db_session, owner, b"# Upload\n\nThe pelican census is attached.\n", "census.md"
    )
    indexed_artifacts.append(artifact_id)
    try:
        assert artifact_id in fetch_pending_chat_artifact_ids(
            db_session, limit=1_000_000
        )

        _index(artifact_id)

        chunks = _chunks(db_session, artifact_id, acl_email=owner.email)
        assert "pelican" in " ".join(chunk.content for chunk in chunks)
        assert _artifact(db_session, artifact_id).index_status == (
            ChatArtifactIndexStatus.INDEXED
        )
    finally:
        _delete_upload(db_session, artifact_id, file_id)


def test_a_hidden_file_is_never_sent_or_indexed(
    db_session: Session, owner: User, indexed_artifacts: list[UUID]
) -> None:
    """The beat skips a file that is not searchable and a file under a
    folder that is not searchable. A task that a publish sent before the
    change removes the file and marks it REMOVED."""
    chat = _chat(db_session, owner)
    visible, not_searchable, under_hidden = (
        _artifact_id(_publish(chat, b"Heron notes\n", name=name))
        for name in ("visible.md", "private.md", "hidden.md")
    )
    hidden = [not_searchable, under_hidden]
    indexed_artifacts.extend([visible, *hidden])
    root_id = get_or_create_my_files_root(db_session, owner.id).id
    hidden_folder = uuid4()
    db_session.add(
        LibraryFolder(
            id=hidden_folder,
            root_id=root_id,
            parent_id=root_id,
            ancestor_ids=[root_id],
            name="Hidden",
            searchable=False,
        )
    )
    db_session.flush()
    changes: list[tuple[UUID, dict[str, object]]] = [
        (not_searchable, {"searchable": False}),
        (
            under_hidden,
            {"folder_id": hidden_folder, "ancestor_ids": [root_id, hidden_folder]},
        ),
    ]
    for artifact_id, values in changes:
        db_session.execute(
            update(ChatArtifact).where(ChatArtifact.id == artifact_id).values(values)
        )
    db_session.commit()
    cache = get_cache_backend(tenant_id=_TENANT)
    sent_ids: list[str] = []
    try:
        sent_ids = _run_beat(MagicMock())
        assert str(visible) in sent_ids
        assert not {str(artifact_id) for artifact_id in hidden} & set(sent_ids)
    finally:
        for sent_id in sent_ids:
            cache.delete(chat_artifact_queued_key(UUID(sent_id)))

    for artifact_id in hidden:
        _index(artifact_id)
        assert _chunks(db_session, artifact_id) == []
        artifact = _artifact(db_session, artifact_id)
        assert (artifact.index_status, artifact.index_attempts) == (
            ChatArtifactIndexStatus.REMOVED,
            0,
        )


def test_a_chat_file_is_not_indexed_until_the_user_saves_it(
    db_session: Session, owner: User, indexed_artifacts: list[UUID]
) -> None:
    """A chat file has no document and the beat does not send it. A save to
    the Library makes it PENDING, and the next pickup indexes it."""
    artifact_id = _artifact_id(
        _publish(_chat(db_session, owner), b"Report on terns\n", place=False)
    )
    indexed_artifacts.append(artifact_id)

    artifact = _artifact(db_session, artifact_id)
    assert artifact.index_status == ChatArtifactIndexStatus.REMOVED
    assert artifact_id not in fetch_pending_chat_artifact_ids(
        db_session, limit=1_000_000
    )
    _index(artifact_id)
    assert not _chunks(db_session, artifact_id)

    assert save_chat_file_to_library(db_session, owner, artifact_id, None)
    assert artifact_id in fetch_pending_chat_artifact_ids(db_session, limit=1_000_000)
    _index(artifact_id)

    assert _chunks(db_session, artifact_id, acl_email=owner.email)
    artifact = _artifact(db_session, artifact_id)
    assert artifact.index_status == ChatArtifactIndexStatus.INDEXED


def test_a_chat_file_gets_an_indexing_task_only_after_the_save(
    db_session: Session, owner: User
) -> None:
    """A chat file has nothing to index, so a publish sends no task; the
    save to the Library sends it."""
    artifact_id = _artifact_id(
        _publish(_chat(db_session, owner), b"Report on gannets\n", place=False)
    )
    app = MagicMock()
    try:
        assert send_chat_artifact_index_tasks([artifact_id], celery_app=app) == 0
        app.send_task.assert_not_called()

        assert save_chat_file_to_library(db_session, owner, artifact_id, None)

        assert send_chat_artifact_index_tasks([artifact_id], celery_app=app) == 1
        [call] = app.send_task.mock_calls
        assert call.kwargs["kwargs"]["artifact_id"] == str(artifact_id)
    finally:
        get_cache_backend(tenant_id=_TENANT).delete(
            chat_artifact_queued_key(artifact_id)
        )


def _chat_file_from_before_the_upgrade(
    db_session: Session, owner: User, indexed_artifacts: list[UUID]
) -> UUID:
    """A chat file with the document that search gave every published file
    before the Library, as the Library migration leaves it: INDEXED."""
    artifact_id = _artifact_id(
        _publish(_chat(db_session, owner), b"Report on skuas\n", place=False)
    )
    indexed_artifacts.append(artifact_id)
    # The file as an old version indexed it.
    with get_session_with_current_tenant() as session:
        session.execute(
            update(ChatArtifact)
            .where(ChatArtifact.id == artifact_id)
            .values(
                folder_id=get_or_create_my_files_root(session, owner.id).id,
                root_id=get_or_create_my_files_root(session, owner.id).id,
                index_status=ChatArtifactIndexStatus.PENDING,
            )
        )
        session.commit()
    _index(artifact_id)
    assert _chunks(db_session, artifact_id)
    db_session.execute(
        update(ChatArtifact)
        .where(ChatArtifact.id == artifact_id)
        .values(
            folder_id=None,
            root_id=None,
            index_status=ChatArtifactIndexStatus.INDEXED,
            index_attempts=0,
        )
    )
    db_session.commit()
    return artifact_id


def _run_beat_and_index(artifact_id: UUID) -> None:
    sent_ids: list[str] = []
    try:
        sent_ids = _run_beat(MagicMock())
        assert str(artifact_id) in sent_ids
    finally:
        for sent_id in sent_ids:
            get_cache_backend(tenant_id=_TENANT).delete(
                chat_artifact_queued_key(UUID(sent_id))
            )
    _index(artifact_id)


def test_with_the_library_off_the_beat_removes_the_document_of_an_old_chat_file(
    db_session: Session, owner: User, indexed_artifacts: list[UUID]
) -> None:
    """With the Library off, a chat file stays a chat file: the beat sends
    it, and its pickup deletes the old document."""
    artifact_id = _chat_file_from_before_the_upgrade(
        db_session, owner, indexed_artifacts
    )

    with patch.object(app_configs, "LIBRARY_ENABLED", False):
        _run_beat_and_index(artifact_id)

    assert not _chunks(db_session, artifact_id)
    artifact = _artifact(db_session, artifact_id)
    assert (artifact.root_id, artifact.index_status, artifact.index_attempts) == (
        None,
        ChatArtifactIndexStatus.REMOVED,
        0,
    )


def test_with_the_library_on_the_beat_moves_an_old_chat_file_into_my_files(
    db_session: Session, owner: User, indexed_artifacts: list[UUID]
) -> None:
    """With the Library on, the beat first moves the chat file into its
    owner's My files, so its pickup indexes it again."""
    artifact_id = _chat_file_from_before_the_upgrade(
        db_session, owner, indexed_artifacts
    )

    with patch.object(app_configs, "LIBRARY_ENABLED", True):
        _run_beat_and_index(artifact_id)

    assert _chunks(db_session, artifact_id)
    artifact = _artifact(db_session, artifact_id)
    root_id = get_or_create_my_files_root(db_session, owner.id).id
    assert (artifact.root_id, artifact.index_status) == (
        root_id,
        ChatArtifactIndexStatus.INDEXED,
    )


def test_the_beat_removes_the_old_document_of_a_chat_file_of_a_deleted_chat(
    db_session: Session, owner: User, indexed_artifacts: list[UUID]
) -> None:
    """A chat file that never moves into the Library, here one of a deleted
    chat, loses its old document too: the beat sends it, and its pickup
    deletes the document."""
    artifact_id = _chat_file_from_before_the_upgrade(
        db_session, owner, indexed_artifacts
    )
    chat_id = _artifact(db_session, artifact_id).chat_session_id
    db_session.execute(
        update(ChatSession).where(ChatSession.id == chat_id).values(deleted=True)
    )
    db_session.commit()

    _run_beat_and_index(artifact_id)

    assert not _chunks(db_session, artifact_id)
    artifact = _artifact(db_session, artifact_id)
    assert (artifact.root_id, artifact.index_status) == (
        None,
        ChatArtifactIndexStatus.REMOVED,
    )


def test_a_file_with_no_root_and_no_user_is_removed(
    db_session: Session, indexed_artifacts: list[UUID]
) -> None:
    """A file with no root is not in the Library, so its pickup marks it
    REMOVED instead of counting pickups to FAILED."""
    artifact_id = uuid4()
    indexed_artifacts.append(artifact_id)
    db_session.add(ChatArtifact(id=artifact_id, name="orphan.md"))
    db_session.commit()
    try:
        assert start_chat_artifact_indexing(db_session, artifact_id) == "remove"
        artifact = _artifact(db_session, artifact_id)
        assert (artifact.index_status, artifact.index_attempts) == (
            ChatArtifactIndexStatus.REMOVED,
            0,
        )
    finally:
        db_session.rollback()
        db_session.execute(delete(ChatArtifact).where(ChatArtifact.id == artifact_id))
        db_session.commit()


def test_an_artifact_with_no_available_version_is_not_marked_indexed(
    db_session: Session, owner: User, indexed_artifacts: list[UUID]
) -> None:
    published = _publish(_chat(db_session, owner), b"Report on the plovers\n")
    artifact_id = _artifact_id(published)
    indexed_artifacts.append(artifact_id)
    _index(artifact_id)
    assert _chunks(db_session, artifact_id)

    # Its stored object is missing, so no version is available.
    db_session.execute(
        update(FileRecord)
        .where(FileRecord.file_id == published.file_id)
        .values(file_size=FILE_SIZE_MISSING_SENTINEL)
    )
    db_session.execute(
        update(ChatArtifact)
        .where(ChatArtifact.id == artifact_id)
        .values(index_status=ChatArtifactIndexStatus.PENDING, index_attempts=0)
    )
    db_session.commit()
    _index(artifact_id)

    assert _chunks(db_session, artifact_id) == []
    artifact = _artifact(db_session, artifact_id)
    assert (artifact.index_status, artifact.index_attempts) == (
        ChatArtifactIndexStatus.PENDING,
        1,
    )


def test_a_missing_artifact_removes_its_document(
    db_session: Session, owner: User, indexed_artifacts: list[UUID]
) -> None:
    published = _publish(_chat(db_session, owner), b"Report on the cranes\n")
    artifact_id = _artifact_id(published)
    indexed_artifacts.append(artifact_id)
    _index(artifact_id)
    assert _chunks(db_session, artifact_id)

    delete_chat_artifact_files([published.file_id])
    db_session.execute(delete(ChatArtifact).where(ChatArtifact.id == artifact_id))
    db_session.commit()
    _index(artifact_id)

    assert _chunks(db_session, artifact_id) == []


def test_a_publish_over_a_stopped_delete_removes_the_old_document(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    owner: User,
    indexed_artifacts: list[UUID],
) -> None:
    """A delete that removed every file but not the artifact row leaves the
    row and its document. A publish at its path replaces the row with a new
    artifact and removes the old document."""
    chat = _chat(db_session, owner)
    artifact_id = _artifact_id(_publish(chat, b"Report on the egrets\n"))
    indexed_artifacts.append(artifact_id)
    _index(artifact_id)
    assert _chunks(db_session, artifact_id)

    real_delete_files = chat_db.delete_chat_artifact_files

    def delete_then_stop(
        file_ids: Sequence[str],
    ) -> None:
        real_delete_files(file_ids)
        raise RuntimeError("The pod stopped")

    # A scope of its own, so its end keeps the patch of `no_save_sends`.
    with monkeypatch.context() as failing:
        failing.setattr(chat_db, "delete_chat_artifact_files", delete_then_stop)
        with pytest.raises(RuntimeError):
            delete_chat_artifact(artifact_id)

    new_id = _artifact_id(_publish(chat, b"Report on the ibises\n"))
    indexed_artifacts.append(new_id)

    assert new_id != artifact_id
    assert _chunks(db_session, artifact_id) == []


def test_a_failed_publish_of_a_new_version_reindexes_the_older_one(
    db_session: Session, owner: User, indexed_artifacts: list[UUID]
) -> None:
    chat = _chat(db_session, owner)
    artifact_id = _artifact_id(_publish(chat, b"The heron count is final.\n"))
    indexed_artifacts.append(artifact_id)
    _index(artifact_id)
    # The beat indexes the call's new version before the call fails.
    unpublished = _publish(chat, b"The stork count replaces it.\n")
    _index(artifact_id)
    assert "stork" in " ".join(c.content for c in _chunks(db_session, artifact_id))

    assert delete_unpublished_chat_artifacts([unpublished]) == []
    artifact = _artifact(db_session, artifact_id)
    assert (artifact.index_status, artifact.index_attempts) == (
        ChatArtifactIndexStatus.PENDING,
        0,
    )
    _index(artifact_id)

    content = " ".join(chunk.content for chunk in _chunks(db_session, artifact_id))
    assert "heron" in content and "stork" not in content


def test_the_beat_sends_each_pending_artifact_once(
    db_session: Session, owner: User
) -> None:
    chat = _chat(db_session, owner)
    pending = _artifact_id(_publish(chat, b"Pending\n", name="pending.md"))
    done = _artifact_id(_publish(chat, b"Done\n", name="done.md"))
    failed = _artifact_id(_publish(chat, b"Failed\n", name="failed.md"))
    deleted_chat = _chat(db_session, owner)
    in_deleted_chat = _artifact_id(_publish(deleted_chat, b"Kept\n"))
    _delete_chat(db_session, deleted_chat)
    for artifact_id, status in (
        (done, ChatArtifactIndexStatus.INDEXED),
        (failed, ChatArtifactIndexStatus.FAILED),
    ):
        db_session.execute(
            update(ChatArtifact)
            .where(ChatArtifact.id == artifact_id)
            .values(index_status=status)
        )
    db_session.commit()
    cache = get_cache_backend(tenant_id=_TENANT)
    app = MagicMock()
    # The beat reserves an artifact's key only when it is absent, so every
    # sent ID's key belongs to this test, also for other tests' artifacts.
    reserved: set[str] = set()

    def beat() -> list[str]:
        sent_ids = _run_beat(app)
        reserved.update(sent_ids)
        return sent_ids

    try:
        sent_ids = beat()
        assert str(pending) in sent_ids
        assert str(done) not in sent_ids and str(failed) not in sent_ids
        # A Library file outlives its chat.
        assert str(in_deleted_chat) in sent_ids
        [sent] = [
            call
            for call in app.send_task.mock_calls
            if call.kwargs["kwargs"]["artifact_id"] == str(pending)
        ]
        assert sent.args == (OnyxCeleryTask.PROCESS_SINGLE_CHAT_ARTIFACT,)
        assert sent.kwargs == {
            "kwargs": {"artifact_id": str(pending), "tenant_id": _TENANT},
            "queue": OnyxCeleryQueues.USER_FILE_PROCESSING,
            "priority": OnyxCeleryPriority.LOW,
            "expires": CELERY_USER_FILE_PROCESSING_TASK_EXPIRES,
        }
        assert str(pending) not in beat()
    finally:
        for artifact_id in reserved:
            cache.delete(chat_artifact_queued_key(UUID(artifact_id)))


def test_searchable_off_folder(
    db_session: Session, owner: User, indexed_artifacts: list[UUID]
) -> None:
    """Off on a folder deletes the documents of the files under it. On makes
    them PENDING, and one beat (its sends, then their tasks) indexes them
    again. A file that a subfolder still hides stays out."""
    chat = _chat(db_session, owner)
    in_plans, in_q1, in_private, outside = (
        _artifact_id(_publish(chat, f"Osprey {name}\n".encode(), name=name))
        for name in ("plan.md", "q1.md", "private.md", "other.md")
    )
    indexed_artifacts.extend([in_plans, in_q1, in_private, outside])
    root = get_or_create_my_files_root(db_session, owner.id)
    plans = create_folder(db_session, parent=root, name="Plans", actor_id=owner.id)
    q1 = create_folder(db_session, parent=plans, name="Q1", actor_id=owner.id)
    private = create_folder(db_session, parent=plans, name="Private", actor_id=owner.id)
    for file_id, folder in ((in_plans, plans), (in_q1, q1), (in_private, private)):
        move_items(db_session, [LibraryItemRef(kind=ItemKind.FILE, id=file_id)], folder)
    db_session.commit()
    under_plans = [in_plans, in_q1, in_private]
    for artifact_id in (*under_plans, outside):
        _index(artifact_id)
        assert _chunks(db_session, artifact_id), artifact_id

    plans_ref = LibraryItemRef(kind=ItemKind.FOLDER, id=plans.id)
    off = change_searchable(db_session, plans_ref, False)
    db_session.commit()
    apply_searchable_change(off)

    assert sorted(off.removed_ids) == sorted(under_plans)
    assert off.pending_ids == []
    for artifact_id in under_plans:
        assert _chunks(db_session, artifact_id) == [], artifact_id
        artifact = _artifact(db_session, artifact_id)
        assert (artifact.index_status, artifact.index_attempts) == (
            ChatArtifactIndexStatus.REMOVED,
            0,
        )
    assert _chunks(db_session, outside)

    # A subfolder that is off keeps its files out when Plans comes back.
    change_searchable(
        db_session, LibraryItemRef(kind=ItemKind.FOLDER, id=private.id), False
    )
    on = change_searchable(db_session, plans_ref, True)
    db_session.commit()

    assert sorted(on.pending_ids) == sorted([in_plans, in_q1])
    assert on.removed_ids == []
    cache = get_cache_backend(tenant_id=_TENANT)
    sent_ids: list[str] = []
    try:
        sent_ids = _run_beat(MagicMock())
        assert {str(in_plans), str(in_q1)} <= set(sent_ids)
        assert str(in_private) not in sent_ids
    finally:
        for sent_id in sent_ids:
            cache.delete(chat_artifact_queued_key(UUID(sent_id)))
    for artifact_id in (in_plans, in_q1):
        _index(artifact_id)
        assert _chunks(db_session, artifact_id, acl_email=owner.email), artifact_id
        assert _artifact(db_session, artifact_id).index_status == (
            ChatArtifactIndexStatus.INDEXED
        )
    assert _chunks(db_session, in_private) == []
    assert _artifact(db_session, in_private).index_status == (
        ChatArtifactIndexStatus.REMOVED
    )


def test_the_beat_fills_the_shared_queue_only_to_its_depth() -> None:
    """The user file queue holds 400 tasks of its depth of 500, so the beat
    sends 100 of the 200 PENDING artifacts."""
    pending = sorted(uuid4() for _ in range(200))
    cache = get_cache_backend(tenant_id=_TENANT)
    app = MagicMock()
    try:
        with (
            patch.object(
                type(check_for_chat_artifact_indexing.run.__self__),
                "app",
                new_callable=PropertyMock,
                return_value=app,
            ),
            patch.object(tasks, "celery_get_broker_client"),
            patch.object(tasks, "celery_get_queue_length", return_value=400),
            patch.object(tasks, "USER_FILE_PROCESSING_MAX_QUEUE_DEPTH", 500),
            patch.object(
                tasks,
                "fetch_pending_chat_artifact_ids",
                lambda _db_session, limit: pending[:limit],
            ),
            patch.object(
                chat_artifact_index,
                "pending_chat_artifact_ids",
                lambda _db_session, ids: set(ids),
            ),
        ):
            check_for_chat_artifact_indexing.run(
                tenant_id=_TENANT  # ty: ignore[invalid-argument-type]
            )
        assert [
            call.kwargs["kwargs"]["artifact_id"] for call in app.send_task.mock_calls
        ] == [str(artifact_id) for artifact_id in pending[:100]]
    finally:
        for artifact_id in pending:
            cache.delete(chat_artifact_queued_key(artifact_id))


def test_a_model_swap_makes_every_artifact_pending_again(
    db_session: Session, owner: User
) -> None:
    chat = _chat(db_session, owner)
    artifact_ids = [
        _artifact_id(_publish(chat, b"x\n", name=name))
        for name in ("indexed.md", "failed.md")
    ]
    removed = _artifact_id(_publish(chat, b"x\n", name="removed.md"))
    for artifact_id, status in zip(
        [*artifact_ids, removed],
        (
            ChatArtifactIndexStatus.INDEXED,
            ChatArtifactIndexStatus.FAILED,
            ChatArtifactIndexStatus.REMOVED,
        ),
        strict=True,
    ):
        db_session.execute(
            update(ChatArtifact)
            .where(ChatArtifact.id == artifact_id)
            .values(index_status=status, index_attempts=2)
        )
    db_session.commit()

    try:
        flag_chat_artifacts_for_reindex__no_commit(db_session)

        for artifact_id in artifact_ids:
            artifact = db_session.get_one(ChatArtifact, artifact_id)
            db_session.refresh(artifact)
            assert (artifact.index_status, artifact.index_attempts) == (
                ChatArtifactIndexStatus.PENDING,
                0,
            )
        artifact = db_session.get_one(ChatArtifact, removed)
        db_session.refresh(artifact)
        assert artifact.index_status == ChatArtifactIndexStatus.REMOVED
    finally:
        db_session.rollback()


def test_an_email_change_reindexes_the_owners_artifacts_with_the_new_email(
    db_session: Session, owner: User, indexed_artifacts: list[UUID]
) -> None:
    artifact_id = _artifact_id(_publish(_chat(db_session, owner), b"Tern notes\n"))
    indexed_artifacts.append(artifact_id)
    removed = _artifact_id(
        _publish(_chat(db_session, owner), b"Gull notes\n", name="gulls.md")
    )
    db_session.execute(
        update(ChatArtifact)
        .where(ChatArtifact.id == removed)
        .values(index_status=ChatArtifactIndexStatus.REMOVED)
    )
    db_session.commit()
    # An upload in the owner's root has no user_id; the root gives its ACL.
    upload_id, upload_file_id = _upload(
        db_session, owner, b"Plover notes\n", "plovers.md"
    )
    indexed_artifacts.append(upload_id)
    try:
        for indexed_id in (artifact_id, upload_id):
            _index(indexed_id)
            assert _artifact(db_session, indexed_id).index_status == (
                ChatArtifactIndexStatus.INDEXED
            )
        old_email = owner.email

        new_email = f"renamed-{uuid4().hex[:8]}@example.com"
        reconcile_user_email__no_commit(owner.id, new_email, db_session)
        db_session.commit()

        for indexed_id in (artifact_id, upload_id):
            artifact = _artifact(db_session, indexed_id)
            assert (artifact.index_status, artifact.index_attempts) == (
                ChatArtifactIndexStatus.PENDING,
                0,
            )
        assert _artifact(db_session, removed).index_status == (
            ChatArtifactIndexStatus.REMOVED
        )

        for indexed_id in (artifact_id, upload_id):
            _index(indexed_id)

            assert _chunks(db_session, indexed_id, acl_email=new_email)
            assert _chunks(db_session, indexed_id, acl_email=old_email) == []
            assert _artifact(db_session, indexed_id).index_status == (
                ChatArtifactIndexStatus.INDEXED
            )
    finally:
        _delete_upload(db_session, upload_id, upload_file_id)


def _manage(owner: User, chat_id: UUID, operation: dict[str, JsonValue]) -> None:
    [result] = artifact_operations.manage(
        owner.id,
        CancellationSignal(),
        ManageLibraryArguments.model_validate({"operations": [operation]}),
        conflict_message=str,
        chat_session_id=chat_id,
    ).results
    assert result.ok, result.error


@pytest.mark.parametrize("operation", ["rename", "update", "restore"])
def test_a_changed_artifact_is_indexed_again(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
    owner: User,
    indexed_artifacts: list[UUID],
    operation: str,
) -> None:
    """A rename, update or restore of an indexed artifact makes it
    PENDING and sends its indexing task after the commit, and the task
    indexes the change."""
    chat = _chat(db_session, owner)
    artifact_id = _artifact_id(_publish(chat, b"The heron count is final.\n"))
    indexed_artifacts.append(artifact_id)
    newest = _publish(chat, b"The stork count replaces it.\n")
    source = _publish(chat, b"The ibis count is final.\n", name="ibis.md")
    _index(artifact_id)
    assert _artifact(db_session, artifact_id).index_status == (
        ChatArtifactIndexStatus.INDEXED
    )
    sent: list[ChatArtifactIndexStatus] = []

    def send_task(name: str, *, kwargs: dict[str, str], **_options: object) -> None:
        assert name == OnyxCeleryTask.PROCESS_SINGLE_CHAT_ARTIFACT
        assert kwargs["artifact_id"] == str(artifact_id)
        with get_session_with_current_tenant() as session:
            sent.append(session.get_one(ChatArtifact, artifact_id).index_status)

    monkeypatch.setattr(client_app, "send_task", send_task)
    try:
        if operation == "rename":
            _manage(
                owner,
                chat.id,
                {
                    "operation": "rename",
                    "target": {"library_file_id": str(artifact_id)},
                    "new_name": "herons.md",
                },
            )
        elif operation == "update":
            _manage(
                owner,
                chat.id,
                {
                    "operation": "update",
                    "library_file_id": str(artifact_id),
                    "file_uri": {"file_id": source.file_id},
                },
            )
        else:
            _manage(
                owner,
                chat.id,
                {
                    "operation": "restore_version",
                    "library_file_id": str(artifact_id),
                    "version_number": (newest.version or 0) - 1,
                },
            )
    finally:
        get_cache_backend(tenant_id=_TENANT).delete(
            chat_artifact_queued_key(artifact_id)
        )

    assert sent == [ChatArtifactIndexStatus.PENDING]
    _index(artifact_id)
    chunks = _chunks(db_session, artifact_id)
    content = " ".join(chunk.content for chunk in chunks)
    expected = {
        "rename": "stork",
        "update": "ibis",
        "restore": "heron",
    }[operation]
    assert expected in content
    assert operation == "rename" or "stork" not in content
    assert {chunk.semantic_identifier for chunk in chunks} == {
        "herons.md" if operation == "rename" else "report.md"
    }
    assert _artifact(db_session, artifact_id).index_status == (
        ChatArtifactIndexStatus.INDEXED
    )


def test_a_deleted_artifact_leaves_the_index(
    db_session: Session, owner: User, indexed_artifacts: list[UUID]
) -> None:
    chat = _chat(db_session, owner)
    artifact_id = _artifact_id(_publish(chat, b"Crane survey\n"))
    indexed_artifacts.append(artifact_id)
    _index(artifact_id)
    assert _chunks(db_session, artifact_id)

    _manage(
        owner,
        chat.id,
        {"operation": "delete", "target": {"library_file_id": str(artifact_id)}},
    )

    assert _chunks(db_session, artifact_id) == []
