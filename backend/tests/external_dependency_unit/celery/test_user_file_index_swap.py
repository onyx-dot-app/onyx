"""A user file that is being indexed while an index swap runs (real Postgres and Redis).

The task reads the index settings when it starts. If the swap promotes the new index before
the task ends, the file must still reach the new index. OpenSearch is a dict here: the
number of chunks of each file in each index.
"""

from collections import defaultdict
from collections.abc import Callable, Generator, Iterable
from typing import Any
from unittest.mock import patch
from uuid import UUID

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.user_file_processing import tasks as user_file_tasks
from onyx.background.celery.tasks.user_file_processing.tasks import (
    process_user_file_impl,
    project_sync_user_file_impl,
)
from onyx.db.engine.sql_engine import (
    get_session_with_current_tenant,
    get_sqlalchemy_engine,
)
from onyx.db.enums import IndexModelStatus, UserFileStatus
from onyx.db.models import SearchSettings, UserFile
from onyx.db.search_settings import (
    get_active_search_settings,
    get_current_search_settings,
    get_search_settings_without_write,
)
from onyx.db.user_file import (
    any_user_file_reconcile_pending_for_users,
    fetch_user_file_ids_needing_sync,
)
from onyx.document_index.interfaces import (
    DocumentInsertionRecord,
    IndexingMetadata,
    MetadataUpdateRequest,
)
from onyx.document_index.opensearch.client import OpenSearchDocumentMissingError
from onyx.document_index.opensearch.opensearch_document_index import (
    OpenSearchDocumentIndex,
)
from onyx.indexing.chunker import Chunker
from onyx.indexing.models import DocAwareChunk, DocMetadataAwareIndexChunk
from onyx.natural_language_processing.search_nlp_models import EmbeddingModel
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from shared_configs.model_server_models import EmbedRequest, EmbedResponse
from tests.external_dependency_unit.conftest import (
    create_processing_user_file,
    create_test_user,
    delete_test_users_and_owned_rows,
)
from tests.external_dependency_unit.indexing_helpers import (
    make_doc,
    make_future_search_settings,
)


class _Indexes:
    """The chunk counts by index name and file id, and a hook before each write."""

    def __init__(self) -> None:
        self.files: dict[str, dict[str, int]] = defaultdict(dict)
        self.updated: list[tuple[str, MetadataUpdateRequest]] = []
        self.before_write: Callable[[str], None] = lambda _index_name: None

    def index(
        self,
        index: OpenSearchDocumentIndex,
        chunks: Iterable[DocMetadataAwareIndexChunk],
        _metadata: IndexingMetadata,
    ) -> list[DocumentInsertionRecord]:
        self.before_write(index._index_name)
        counts: dict[str, int] = defaultdict(int)
        for chunk in chunks:
            counts[chunk.source_document.id] += 1
        self.files[index._index_name].update(counts)
        return [
            DocumentInsertionRecord(document_id=file_id, already_existed=False)
            for file_id in counts
        ]

    def update(
        self,
        index: OpenSearchDocumentIndex,
        update_requests: list[MetadataUpdateRequest],
        surface_document_missing: bool = False,
    ) -> None:
        missing = [
            file_id
            for request in update_requests
            for file_id in request.document_ids
            if request.doc_id_to_chunk_cnt[file_id]
            > self.files[index._index_name].get(file_id, 0)
        ]
        self.updated.append((index._index_name, update_requests[0]))
        if missing and surface_document_missing:
            raise OpenSearchDocumentMissingError(missing, missing)


@pytest.fixture
def only_present(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[None, None, None]:
    """Without the FUTURE row that the migrations leave in a new database."""
    future_ids = db_session.scalars(
        select(SearchSettings.id).where(
            SearchSettings.status == IndexModelStatus.FUTURE
        )
    ).all()
    db_session.rollback()
    for settings_id in future_ids:
        _set_status(settings_id, IndexModelStatus.PAST)
    yield
    for settings_id in future_ids:
        _set_status(settings_id, IndexModelStatus.FUTURE)


@pytest.fixture
def indexes(
    db_session: Session,
    only_present: None,  # noqa: ARG001
) -> Generator[_Indexes, None, None]:
    fake = _Indexes()
    dim = get_current_search_settings(db_session).final_embedding_dim

    def _embed(
        _self: EmbeddingModel, request: EmbedRequest, *_: Any, **__: Any
    ) -> EmbedResponse:
        return EmbedResponse(
            embeddings=[[1.0] + [0.0] * (dim - 1)] * len(request.texts)
        )

    with (
        patch.object(EmbeddingModel, "_make_model_server_request", _embed),
        patch.object(OpenSearchDocumentIndex, "index", lambda i, *a: fake.index(i, *a)),
        patch.object(
            OpenSearchDocumentIndex,
            "update",
            lambda i, *a, **k: fake.update(i, *a, **k),
        ),
        patch.object(
            user_file_tasks,
            "_load_user_file_documents",
            lambda file_id, *_: ([make_doc(file_id)], []),
        ),
        patch(
            "onyx.indexing.adapters.user_file_indexing_adapter.store_user_file_plaintext"
        ),
    ):
        yield fake


@pytest.fixture
def user_file(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[UserFile, None, None]:
    user = create_test_user(db_session, "uf_swap")
    try:
        yield create_processing_user_file(db_session, user.id)
    finally:
        db_session.rollback()
        delete_test_users_and_owned_rows(db_session, [user.id], [user.email])


@pytest.fixture
def settings_ids(
    db_session: Session,
    only_present: None,  # noqa: ARG001
) -> Generator[tuple[int, int], None, None]:
    """The ids of PRESENT and of the FUTURE that a reindex port fills."""
    present_id = get_current_search_settings(db_session).id
    future = make_future_search_settings(db_session, use_port_flow=True)
    future.use_port_flow = True
    db_session.commit()
    future_id = future.id
    try:
        yield present_id, future_id
    finally:
        db_session.rollback()
        _set_status(future_id, IndexModelStatus.PAST)
        _set_status(present_id, IndexModelStatus.PRESENT)
        db_session.query(SearchSettings).filter(SearchSettings.id == future_id).delete()
        db_session.commit()


def _set_status(settings_id: int, status: IndexModelStatus) -> None:
    with get_session_with_current_tenant() as session:
        settings = session.get(SearchSettings, settings_id)
        assert settings is not None
        settings.status = status
        session.commit()


def _swap(settings_ids: tuple[int, int]) -> None:
    present_id, future_id = settings_ids
    with get_session_with_current_tenant() as session:
        present = session.get(SearchSettings, present_id)
        future = session.get(SearchSettings, future_id)
        assert present is not None and future is not None
        present.status = IndexModelStatus.PAST
        session.flush()
        future.status = IndexModelStatus.PRESENT
        session.commit()


def _index_name(db_session: Session, settings_id: int) -> str:
    settings = db_session.get(SearchSettings, settings_id)
    assert settings is not None
    return settings.index_name


def _process(user_file_id: UUID) -> None:
    process_user_file_impl(
        user_file_id=str(user_file_id),
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
        redis_locking=False,
    )


def _project_sync(user_file_id: UUID) -> None:
    project_sync_user_file_impl(
        user_file_id=str(user_file_id),
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
        redis_locking=False,
    )


def test_a_file_written_during_the_swap_reaches_the_new_index(
    db_session: Session,
    indexes: _Indexes,
    user_file: UserFile,
    settings_ids: tuple[int, int],
) -> None:
    old_index, new_index = (_index_name(db_session, i) for i in settings_ids)

    def _swap_during_the_first_write(index_name: str) -> None:
        if index_name == old_index:
            _swap(settings_ids)

    indexes.before_write = _swap_during_the_first_write
    _process(user_file.id)

    assert str(user_file.id) in indexes.files[new_index]
    db_session.refresh(user_file)
    assert user_file.status == UserFileStatus.COMPLETED
    assert user_file.secondary_reconcile_pending is False
    assert user_file.chunk_count == indexes.files[new_index][str(user_file.id)]


def test_a_stop_before_the_second_write_is_repaired_after_the_swap(
    db_session: Session,
    indexes: _Indexes,
    user_file: UserFile,
    settings_ids: tuple[int, int],
) -> None:
    """The file is COMPLETED and only in the old index. The commit that completed it set
    the flag, so the swap waits, and the project sync finds the file also after a swap."""
    new_index = _index_name(db_session, settings_ids[1])
    user_id = user_file.user_id
    assert user_id is not None

    class _WorkerStopped(BaseException):
        pass

    def _stop(index_name: str) -> None:
        if index_name == new_index:
            raise _WorkerStopped

    indexes.before_write = _stop
    with pytest.raises(_WorkerStopped):
        _process(user_file.id)
    db_session.refresh(user_file)
    assert user_file.status == UserFileStatus.COMPLETED
    assert any_user_file_reconcile_pending_for_users(db_session, [user_id])
    db_session.rollback()

    # The swap gate had already passed.
    _swap(settings_ids)
    indexes.before_write = lambda _index_name: None
    assert user_file.id in fetch_user_file_ids_needing_sync(db_session)
    db_session.rollback()
    _project_sync(user_file.id)

    assert str(user_file.id) in indexes.files[new_index]
    db_session.refresh(user_file)
    assert user_file.secondary_reconcile_pending is False


def test_a_flag_that_outlives_the_swap_keeps_until_the_file_is_written(
    db_session: Session,
    indexes: _Indexes,
    user_file: UserFile,
    settings_ids: tuple[int, int],
) -> None:
    """Also how an admin repairs a file that an earlier swap lost: set the flag."""
    new_index = _index_name(db_session, settings_ids[1])
    user_file.status = UserFileStatus.COMPLETED
    user_file.chunk_count = 1
    user_file.secondary_reconcile_pending = True
    db_session.commit()
    _swap(settings_ids)

    def _fail(_index_name: str) -> None:
        raise RuntimeError("index down")

    indexes.before_write = _fail
    _project_sync(user_file.id)
    db_session.refresh(user_file)
    assert user_file.secondary_reconcile_pending is True
    db_session.rollback()

    indexes.before_write = lambda _index_name: None
    _project_sync(user_file.id)
    db_session.refresh(user_file)
    assert user_file.secondary_reconcile_pending is False
    assert str(user_file.id) in indexes.files[new_index]


def test_a_failed_write_for_a_change_that_just_started_flags_the_file(
    db_session: Session,
    indexes: _Indexes,
    user_file: UserFile,
    settings_ids: tuple[int, int],
) -> None:
    """The model change starts after the commit that completes the file, so that commit
    did not set the flag."""
    _set_status(settings_ids[1], IndexModelStatus.PAST)
    new_index = _index_name(db_session, settings_ids[1])

    def _start_the_change(session: Session, written_id: int) -> list[SearchSettings]:
        _set_status(settings_ids[1], IndexModelStatus.FUTURE)
        return get_search_settings_without_write(session, written_id)

    def _fail(index_name: str) -> None:
        if index_name == new_index:
            raise ConnectionError("embedder is down")

    indexes.before_write = _fail
    with patch.object(
        user_file_tasks, "get_search_settings_without_write", _start_the_change
    ):
        _process(user_file.id)

    db_session.refresh(user_file)
    assert user_file.status == UserFileStatus.COMPLETED
    assert user_file.secondary_reconcile_pending is True


def test_a_flagged_file_that_is_in_the_index_is_not_written_again(
    db_session: Session, indexes: _Indexes, user_file: UserFile
) -> None:
    """An admin can flag every file: only the lost ones cost an embedding."""
    _process(user_file.id)
    user_file.secondary_reconcile_pending = True
    db_session.commit()

    def _unexpected(index_name: str) -> None:
        raise AssertionError(f"second write into {index_name}")

    indexes.before_write = _unexpected
    _project_sync(user_file.id)

    db_session.refresh(user_file)
    assert user_file.secondary_reconcile_pending is False


def test_a_file_is_written_once_without_a_reindex(
    db_session: Session, indexes: _Indexes, user_file: UserFile
) -> None:
    writes: list[str] = []
    indexes.before_write = writes.append
    _process(user_file.id)

    assert writes == [get_current_search_settings(db_session).index_name]
    db_session.refresh(user_file)
    assert user_file.secondary_reconcile_pending is False


def test_the_chunk_count_covers_the_index_with_more_chunks(
    db_session: Session,
    indexes: _Indexes,
    user_file: UserFile,
    settings_ids: tuple[int, int],
) -> None:
    """The new model cuts the file into more chunks. The count must cover them before they
    are in the index: a stop after the write leaves no other chance to store it."""
    new_index = _index_name(db_session, settings_ids[1])
    counts_at_write: list[int | None] = []

    def _read_count(index_name: str) -> None:
        if index_name == new_index:
            with get_session_with_current_tenant() as session:
                row = session.get(UserFile, user_file.id)
                assert row is not None
                counts_at_write.append(row.chunk_count)

    indexes.before_write = _read_count
    real_chunk = Chunker.chunk

    def _more_chunks(chunker: Chunker, documents: list[Any]) -> list[DocAwareChunk]:
        chunks = real_chunk(chunker, documents)
        if indexes.files:  # the second write
            chunks = [
                chunk.model_copy(update={"chunk_id": i})
                for i, chunk in enumerate(chunks * 3)
            ]
        return chunks

    with patch.object(Chunker, "chunk", _more_chunks):
        _process(user_file.id)

    assert counts_at_write == [3]
    db_session.refresh(user_file)
    assert user_file.chunk_count == 3


def test_a_flagged_file_without_a_chunk_count_is_written(
    db_session: Session, indexes: _Indexes, user_file: UserFile
) -> None:
    """An old file can have no count. An update skips it, which proves nothing."""
    user_file.status = UserFileStatus.COMPLETED
    user_file.chunk_count = None
    user_file.secondary_reconcile_pending = True
    db_session.commit()

    _project_sync(user_file.id)

    current = get_current_search_settings(db_session).index_name
    assert str(user_file.id) in indexes.files[current]
    db_session.refresh(user_file)
    assert user_file.chunk_count == 1
    assert user_file.secondary_reconcile_pending is False


def test_a_failure_after_both_writes_keeps_the_file_completed(
    db_session: Session,
    indexes: _Indexes,
    user_file: UserFile,
    settings_ids: tuple[int, int],
) -> None:
    with patch.object(
        user_file_tasks,
        "clear_user_file_reconcile_pending",
        side_effect=RuntimeError("database down"),
    ):
        _process(user_file.id)

    assert len(indexes.files) == len(settings_ids)
    db_session.refresh(user_file)
    assert user_file.status == UserFileStatus.COMPLETED
    assert user_file.secondary_reconcile_pending is True


def test_a_swap_never_hides_the_new_index_from_a_reader(
    db_session: Session, settings_ids: tuple[int, int]
) -> None:
    """A metadata sync or a delete that reads only the retired settings misses the new
    index. The swap commits after the first statement of the reader."""
    present_id, future_id = settings_ids
    statements: list[str] = []

    def _swap_after_the_first_read(*args: Any) -> None:
        statement = args[2]
        if "FROM search_settings" in statement and not statements:
            statements.append(statement)
            _swap(settings_ids)

    engine = get_sqlalchemy_engine()
    event.listen(engine, "after_cursor_execute", _swap_after_the_first_read)
    try:
        active = get_active_search_settings(db_session)
    finally:
        event.remove(engine, "after_cursor_execute", _swap_after_the_first_read)

    assert statements
    assert active.primary.id == present_id
    assert active.secondary is not None and active.secondary.id == future_id
