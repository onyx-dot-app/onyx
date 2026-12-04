"""User-file indexing holds no Postgres connection during its slow calls.

The image summary (the vision LLM call), the embedding call, the
document-index write, the tokenizer lookup and the plaintext file-store write
each record how many pool connections are checked out. Real PostgreSQL backs
everything else, so the row locks and status writes run for real. A delete or
a project link that lands while the index write is in flight must not leave
stale chunks behind.
"""

import contextvars
import threading
from collections.abc import Callable, Generator, Iterable
from io import BytesIO
from typing import cast
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool

from onyx.background.celery.tasks.user_file_processing import (
    tasks as user_file_tasks,
)
from onyx.background.celery.tasks.user_file_processing.tasks import (
    _process_user_file_with_indexing,
    delete_user_file_impl,
    project_sync_user_file_impl,
)
from onyx.cache.factory import get_cache_backend
from onyx.configs.constants import DocumentSource
from onyx.connectors.models import Document, ImageSection, TextSection
from onyx.db.engine.sql_engine import SqlEngine, get_session_with_current_tenant
from onyx.db.enums import UserFileStatus
from onyx.db.models import Project__UserFile, UserFile, UserProject
from onyx.db.search_settings import get_current_search_settings
from onyx.document_index.interfaces import DocumentInsertionRecord, IndexingMetadata
from onyx.document_index.opensearch.opensearch_document_index import (
    OpenSearchIndexPair,
)
from onyx.file_store.utils import user_file_id_to_plaintext_file_name
from onyx.indexing import document_write_lock, indexing_pipeline
from onyx.indexing.models import DocMetadataAwareIndexChunk
from onyx.llm.interfaces import LLM
from onyx.natural_language_processing.search_nlp_models import EmbeddingModel
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from shared_configs.model_server_models import EmbedRequest, EmbedResponse
from tests.external_dependency_unit.conftest import (
    create_processing_user_file,
    create_test_user,
    delete_test_users_and_owned_rows,
)

_STORE_PLAINTEXT = (
    "onyx.indexing.adapters.user_file_indexing_adapter.store_user_file_plaintext"
)
_DEFAULT_LLM = "onyx.indexing.adapters.user_file_indexing_adapter.get_default_llm"
_TASK_DOCUMENT_INDEX = (
    "onyx.background.celery.tasks.user_file_processing.tasks.get_default_document_index"
)
_TASK_FILE_STORE = (
    "onyx.background.celery.tasks.user_file_processing.tasks.get_default_file_store"
)
_WAIT_S = 30


@pytest.fixture
def indexing_user_file(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[UserFile, None, None]:
    user = create_test_user(db_session, "uf_slow_io")
    user_file = create_processing_user_file(db_session, user.id)
    user_file.status = UserFileStatus.INDEXING
    db_session.commit()
    try:
        yield user_file
    finally:
        delete_test_users_and_owned_rows(db_session, [user.id], [user.email])


def _document(user_file_id: UUID) -> Document:
    return Document(
        id=str(user_file_id),
        source=DocumentSource.USER_FILE,
        semantic_identifier="notes.pdf",
        sections=[
            TextSection(text="quarterly planning notes", link=None),
            ImageSection(image_file_id="chart-image", link=None),
        ],
        metadata={},
    )


def _concurrent_write(
    user_file_id: UUID, change: Callable[[Session, UserFile], None]
) -> Callable[[], None]:
    """A change that commits in its own transaction while the index write runs."""

    def _commit_change() -> None:
        with get_session_with_current_tenant() as session:
            # A row lock held across the write would block this forever.
            session.execute(text("SET LOCAL lock_timeout = '5s'"))
            row = session.get(UserFile, user_file_id)
            assert row is not None
            change(session, row)
            session.commit()

    return _commit_change


def _run_with_recorded_pool(
    db_session: Session,
    user_file_id: UUID,
    on_index_write: Callable[[], None] = lambda: None,
    plaintext_error: Exception | None = None,
    on_index_delete: Callable[..., None] | None = None,
    after_task: Callable[[], None] = lambda: None,
) -> tuple[dict[str, list[int]], MagicMock, MagicMock]:
    """Index the file. Returns the checked-out connection counts seen in each
    slow call, the index delete mock and the task's file-store mock."""
    dim = get_current_search_settings(db_session).final_embedding_dim
    pool = cast(QueuePool, SqlEngine.get_engine().pool)
    baseline = pool.checkedout()
    seen: dict[str, list[int]] = {
        "image_summary": [],
        "embedding": [],
        "index_write": [],
        "tokenizer_lookup": [],
        "plaintext": [],
    }

    def _summarize_image(
        llm: LLM,  # noqa: ARG001
        image_data: bytes,  # noqa: ARG001
        context_name: str,  # noqa: ARG001
    ) -> str:
        seen["image_summary"].append(pool.checkedout() - baseline)
        return "a bar chart of quarterly revenue"

    def _embed(
        self: EmbeddingModel,  # noqa: ARG001
        embed_request: EmbedRequest,
        *args: object,  # noqa: ARG001
        **kwargs: object,  # noqa: ARG001
    ) -> EmbedResponse:
        seen["embedding"].append(pool.checkedout() - baseline)
        return EmbedResponse(
            embeddings=[[1.0] + [0.0] * (dim - 1)] * len(embed_request.texts)
        )

    def _index(
        self: OpenSearchIndexPair,  # noqa: ARG001
        chunks: Iterable[DocMetadataAwareIndexChunk],
        indexing_metadata: IndexingMetadata,  # noqa: ARG001
    ) -> list[DocumentInsertionRecord]:
        seen["index_write"].append(pool.checkedout() - baseline)
        document_ids = {chunk.source_document.id for chunk in chunks}
        on_index_write()
        return [
            DocumentInsertionRecord(document_id=document_id, already_existed=False)
            for document_id in document_ids
        ]

    def _no_default_llm() -> None:
        seen["tokenizer_lookup"].append(pool.checkedout() - baseline)
        raise RuntimeError("no default LLM in this test")

    def _store_plaintext(
        user_file_id: UUID,  # noqa: ARG001
        plaintext_content: str,  # noqa: ARG001
    ) -> bool:
        seen["plaintext"].append(pool.checkedout() - baseline)
        if plaintext_error is not None:
            raise plaintext_error
        return True

    image_store = MagicMock()
    image_store.read_file_record.return_value.display_name = "chart.png"
    image_store.read_file.return_value = BytesIO(b"png bytes")
    with (
        patch.object(
            indexing_pipeline, "_get_image_summarization_llm", return_value=MagicMock()
        ),
        patch.object(
            indexing_pipeline, "get_default_file_store", return_value=image_store
        ),
        patch.object(
            indexing_pipeline,
            "summarize_image_with_error_handling",
            side_effect=_summarize_image,
        ),
        patch.object(EmbeddingModel, "_make_model_server_request", _embed),
        patch.object(OpenSearchIndexPair, "index", _index),
        patch.object(
            OpenSearchIndexPair, "delete", side_effect=on_index_delete
        ) as index_delete,
        patch(_DEFAULT_LLM, side_effect=_no_default_llm),
        patch(_STORE_PLAINTEXT, side_effect=_store_plaintext),
        patch(_TASK_FILE_STORE) as task_file_store,
    ):
        try:
            _process_user_file_with_indexing(
                user_file_id=str(user_file_id),
                documents=[_document(user_file_id)],
                tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
            )
        finally:
            # Still patched: work that the write started finishes here.
            after_task()
    return seen, index_delete, task_file_store


def test_no_connection_held_during_slow_calls(
    db_session: Session, indexing_user_file: UserFile
) -> None:
    seen, index_delete, _ = _run_with_recorded_pool(db_session, indexing_user_file.id)

    # Each slow call ran at least once, and never with a connection out.
    assert all(seen.values()), seen
    assert all(count == 0 for counts in seen.values() for count in counts), seen
    index_delete.assert_not_called()
    db_session.refresh(indexing_user_file)
    assert indexing_user_file.status == UserFileStatus.COMPLETED
    # One chunk for the text and one for the image summary.
    assert indexing_user_file.chunk_count == 2
    assert indexing_user_file.needs_project_sync is False


@pytest.mark.parametrize(
    ("delete_row", "plaintext_error"),
    [
        (False, None),
        (True, None),
        (True, RuntimeError("file store unavailable")),
    ],
    ids=["deleting", "row_gone", "row_gone_then_post_write_error"],
)
def test_delete_during_index_write_removes_written_chunks(
    db_session: Session,
    indexing_user_file: UserFile,
    delete_row: bool,
    plaintext_error: Exception | None,
) -> None:
    """A delete can remove the chunks and the row while the write is in
    flight. The task re-reads the file after the pipeline, also when a later
    step fails, and removes what the write added."""
    user_file_id = indexing_user_file.id

    def _delete(session: Session, row: UserFile) -> None:
        if delete_row:
            session.delete(row)
        else:
            row.status = UserFileStatus.DELETING

    seen, index_delete, task_file_store = _run_with_recorded_pool(
        db_session,
        user_file_id,
        on_index_write=_concurrent_write(user_file_id, _delete),
        plaintext_error=plaintext_error,
    )

    assert seen["index_write"] == [0]
    index_delete.assert_called_once_with(str(user_file_id))
    task_file_store.return_value.delete_file.assert_called_once_with(
        user_file_id_to_plaintext_file_name(user_file_id), error_on_missing=False
    )
    db_session.expire_all()
    row = db_session.get(UserFile, user_file_id)
    if delete_row:
        assert row is None
    else:
        assert row is not None
        assert row.status == UserFileStatus.DELETING


def _run_while_indexing(
    db_session: Session,
    indexing_user_file: UserFile,
    concurrent_task: Callable[[], None],
    concurrent_moved: threading.Event,
    events: list[str],
    on_index_delete: Callable[..., None] | None = None,
) -> None:
    """Indexes the file and starts `concurrent_task` in a thread during the
    index write. The write lasts until `concurrent_moved` is set, and then
    adds "write end" to `events`."""
    errors: list[BaseException] = []

    def run() -> None:
        try:
            concurrent_task()
        except BaseException as error:
            errors.append(error)

    worker = threading.Thread(target=contextvars.copy_context().run, args=(run,))

    def write_while_task_starts() -> None:
        worker.start()
        concurrent_moved.wait(_WAIT_S)
        events.append("write end")

    def join_worker() -> None:
        if worker.ident is not None:
            worker.join(timeout=_WAIT_S)
            assert not worker.is_alive()

    _run_with_recorded_pool(
        db_session,
        indexing_user_file.id,
        on_index_write=write_while_task_starts,
        on_index_delete=on_index_delete,
        after_task=join_worker,
    )
    assert errors == []


class _LockEvents:
    def __init__(self) -> None:
        # Set when a document write lock is refused.
        self.refused = threading.Event()
        # Set on a refusal, and by a test when its other writer moves.
        self.moved = threading.Event()


@pytest.fixture
def lock_events(
    tenant_context: None,  # noqa: ARG001
) -> Generator[_LockEvents, None, None]:
    events = _LockEvents()
    cache = get_cache_backend()

    def set_if_absent(key: str, value: bytes, ex: int | None = None) -> bool:
        stored = cache.set_if_absent(key, value, ex=ex)
        if not stored:
            events.refused.set()
            events.moved.set()
        return stored

    observed = MagicMock(wraps=cache)
    observed.set_if_absent.side_effect = set_if_absent
    with patch.object(document_write_lock, "get_cache_backend", return_value=observed):
        yield events


def test_project_sync_waits_for_the_index_write(
    db_session: Session, indexing_user_file: UserFile, lock_events: _LockEvents
) -> None:
    """The write carries the projects read before it. A project sync that
    starts during the write waits for it, so the sync's update lands last."""
    user_file_id = indexing_user_file.id
    events: list[str] = []

    def record_update(*_args: object, **_kwargs: object) -> None:
        events.append("sync update")
        lock_events.moved.set()

    with patch.object(OpenSearchIndexPair, "update", side_effect=record_update):
        _run_while_indexing(
            db_session,
            indexing_user_file,
            lambda: project_sync_user_file_impl(
                user_file_id=str(user_file_id),
                tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
                redis_locking=False,
            ),
            lock_events.moved,
            events,
        )

    assert events == ["write end", "sync update"]
    assert lock_events.refused.is_set()
    db_session.refresh(indexing_user_file)
    assert indexing_user_file.status == UserFileStatus.COMPLETED


def test_delete_waits_for_the_index_write(
    db_session: Session, indexing_user_file: UserFile, lock_events: _LockEvents
) -> None:
    """A delete task that starts during the write waits for it, so its index
    delete removes the chunks the write added."""
    user_file_id = indexing_user_file.id
    events: list[str] = []

    def record_delete(*_args: object, **_kwargs: object) -> None:
        events.append("delete")
        lock_events.moved.set()

    _run_while_indexing(
        db_session,
        indexing_user_file,
        lambda: delete_user_file_impl(
            user_file_id=str(user_file_id),
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
            redis_locking=False,
        ),
        lock_events.moved,
        events,
        on_index_delete=record_delete,
    )

    # The task's own re-read can also delete after the write; the first
    # delete must still follow the write.
    assert events[:2] == ["write end", "delete"]
    assert lock_events.refused.is_set()
    db_session.expire_all()
    assert db_session.get(UserFile, user_file_id) is None


@pytest.mark.parametrize("task", ["delete", "project_sync"])
def test_a_file_being_indexed_is_left_for_the_next_run(
    db_session: Session, indexing_user_file: UserFile, task: str
) -> None:
    """A delete or a project sync that cannot take the write lock in time
    returns quietly and leaves its state for the beat to send it again."""
    user_file_id = indexing_user_file.id
    indexing_user_file.status = (
        UserFileStatus.DELETING if task == "delete" else UserFileStatus.COMPLETED
    )
    indexing_user_file.needs_project_sync = True
    db_session.commit()
    lock_key = f"document_index_write_lock:{user_file_id}"
    cache = get_cache_backend()
    cache.set(lock_key, b"an-indexing-write", ex=60)
    run = delete_user_file_impl if task == "delete" else project_sync_user_file_impl
    try:
        with (
            patch.object(user_file_tasks, "_USER_FILE_WRITE_LOCK_WAIT_S", 0.3),
            patch(_TASK_DOCUMENT_INDEX) as document_index,
        ):
            run(
                user_file_id=str(user_file_id),
                tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
                redis_locking=False,
            )
    finally:
        cache.delete(lock_key)

    document_index.return_value.delete.assert_not_called()
    document_index.return_value.update.assert_not_called()
    db_session.expire_all()
    row = db_session.get(UserFile, user_file_id)
    assert row is not None and row.needs_project_sync is True


def test_project_link_during_sync_keeps_the_sync_flag(
    db_session: Session, indexing_user_file: UserFile
) -> None:
    """The project sync writes the projects it read before its index update. A
    link that commits during that update is not in the index, so the sync
    leaves the flag up for the next run."""
    user_file_id = indexing_user_file.id
    indexing_user_file.status = UserFileStatus.COMPLETED
    indexing_user_file.needs_project_sync = True
    project = UserProject(
        user_id=indexing_user_file.user_id,
        name=f"project-{uuid4().hex[:8]}",
        instructions="",
    )
    db_session.add(project)
    db_session.commit()
    project_id = project.id

    def _link(session: Session, row: UserFile) -> None:
        session.add(Project__UserFile(project_id=project_id, user_file_id=row.id))
        row.needs_project_sync = True

    document_index = MagicMock()
    document_index.update.side_effect = lambda _requests: _concurrent_write(
        user_file_id, _link
    )()
    with patch(_TASK_DOCUMENT_INDEX, return_value=document_index):
        project_sync_user_file_impl(
            user_file_id=str(user_file_id),
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
            redis_locking=False,
        )

    document_index.update.assert_called_once()
    db_session.refresh(indexing_user_file)
    assert indexing_user_file.needs_project_sync is True
