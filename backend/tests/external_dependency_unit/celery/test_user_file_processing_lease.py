"""Two workers on one user file of many chunks (real Postgres, Redis, OpenSearch).

A worker that is frozen for longer than its leases wakes up in the middle of its
index write, after another worker took the file over.
"""

import contextlib
import contextvars
import threading
from collections.abc import Callable, Generator
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.user_file_processing import tasks as user_file_tasks
from onyx.background.celery.tasks.user_file_processing.tasks import (
    _user_file_lock_key,
    delete_user_file_impl,
    process_user_file_impl,
    project_sync_user_file_impl,
)
from onyx.cache.factory import get_cache_backend
from onyx.configs.constants import DocumentSource
from onyx.connectors.models import Document, TextSection
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import UserFileStatus, VectorQuantization
from onyx.db.models import Project__UserFile, UserFile, UserProject
from onyx.db.search_settings import get_current_search_settings
from onyx.document_index.interfaces import TenantState
from onyx.document_index.opensearch import opensearch_document_index
from onyx.document_index.opensearch.client import wait_for_opensearch_with_timeout
from onyx.document_index.opensearch.opensearch_document_index import (
    OpenSearchDocumentIndex,
)
from onyx.indexing.document_write_lock import document_write_lock
from onyx.natural_language_processing.search_nlp_models import EmbeddingModel
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR
from shared_configs.model_server_models import EmbedRequest, EmbedResponse
from tests.external_dependency_unit.conftest import (
    create_processing_user_file,
    create_test_user,
    delete_test_users_and_owned_rows,
)

_TENANT = POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
_CHUNKS_PER_REQUEST = 2


@pytest.fixture
def index(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[OpenSearchDocumentIndex, None, None]:
    if not wait_for_opensearch_with_timeout():
        pytest.fail("OpenSearch is not available.")
    dim = get_current_search_settings(db_session).final_embedding_dim
    db_session.rollback()
    own_index = OpenSearchDocumentIndex(
        tenant_state=TenantState(tenant_id=_TENANT, multitenant=False),
        index_name=f"test_user_file_lease_{uuid4().hex[:8]}",
        embedding_dim=dim,
        vector_quantization=VectorQuantization.NONE,
    )
    own_index.verify_and_create_index_if_necessary(embedding_dim=dim)

    def _embed(
        _self: EmbeddingModel, request: EmbedRequest, *_: Any, **__: Any
    ) -> EmbedResponse:
        return EmbedResponse(
            embeddings=[[1.0] + [0.0] * (dim - 1)] * len(request.texts)
        )

    def _load(user_file_id: str, *_: Any) -> tuple[list[Document], list[str]]:
        text = " ".join(f"Sentence {i} is about topic {i}." for i in range(600))
        document = Document(
            id=user_file_id,
            source=DocumentSource.USER_FILE,
            semantic_identifier="long.txt",
            sections=[TextSection(text=text, link=None)],
            metadata={},
        )
        return [document], []

    with (
        patch.object(EmbeddingModel, "_make_model_server_request", _embed),
        patch.object(user_file_tasks, "_load_user_file_documents", _load),
        patch.object(
            user_file_tasks, "get_default_document_index", lambda *_, **__: own_index
        ),
        patch.object(
            opensearch_document_index, "MAX_CHUNKS_PER_DOC_BATCH", _CHUNKS_PER_REQUEST
        ),
    ):
        try:
            yield own_index
        finally:
            own_index._client.delete_index()


@pytest.fixture
def user_file(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[UserFile, None, None]:
    user = create_test_user(db_session, "uf_lease")
    try:
        yield create_processing_user_file(db_session, user.id)
    finally:
        db_session.rollback()
        delete_test_users_and_owned_rows(db_session, [user.id], [user.email])


def _process(user_file_id: UUID) -> None:
    process_user_file_impl(
        user_file_id=str(user_file_id), tenant_id=_TENANT, redis_locking=True
    )


def _freeze(
    index: OpenSearchDocumentIndex,
    user_file_id: UUID,
    while_frozen: Callable[[], None],
    errors: list[BaseException],
) -> None:
    """The worker that calls this is frozen: its leases end, and `while_frozen` runs
    as other processes would run it. The caller runs inside the code under test,
    which can swallow an assertion, so `errors` is for a check after it."""

    def other_processes() -> None:
        try:
            while_frozen()
        except BaseException as error:
            errors.append(error)

    cache = get_cache_backend(tenant_id=_TENANT)
    cache.delete(_user_file_lock_key(user_file_id))
    cache.delete(f"document_index_write_lock:{user_file_id}")
    index._client.refresh_index()
    # A context of its own: the others do not hold the write locks of this worker.
    context = contextvars.Context()
    context.run(CURRENT_TENANT_ID_CONTEXTVAR.set, _TENANT)
    thread = threading.Thread(target=context.run, args=(other_processes,))
    thread.start()
    thread.join(timeout=60)
    if thread.is_alive():
        errors.append(TimeoutError("the other processes did not end"))
    index._client.refresh_index()


def _process_frozen_during_write(
    index: OpenSearchDocumentIndex, user_file_id: UUID, while_frozen: Callable[[], None]
) -> None:
    """Process the file, frozen before the second request of its index write."""
    client = index._client
    write = client.bulk_index_documents
    worker = threading.get_ident()
    requests = 0
    errors: list[BaseException] = []

    def write_or_freeze(*args: Any, **kwargs: Any) -> None:
        nonlocal requests
        if threading.get_ident() == worker:
            requests += 1
            if requests == 2:
                _freeze(index, user_file_id, while_frozen, errors)
        write(*args, **kwargs)

    with patch.object(client, "bulk_index_documents", write_or_freeze):
        _process(user_file_id)
    assert errors == []
    # The request that was on its way lands. The check stops the next one.
    assert requests == 2


def _chunks(
    index: OpenSearchDocumentIndex, user_file_id: UUID
) -> dict[int, tuple[str, tuple[int, ...]]]:
    """The content and the project ids of each chunk in the index."""
    index._client.refresh_index()
    chunks = [
        chunk
        for page in index._client.iter_chunks_for_doc_ids(
            [str(user_file_id)], tenant_state=index._tenant_state
        )
        for chunk in page
    ]
    by_index = {
        chunk.chunk_index: (chunk.content, tuple(chunk.user_projects or []))
        for chunk in chunks
    }
    assert len(by_index) == len(chunks)
    return by_index


def _locks_left(user_file_id: UUID) -> list[str]:
    cache = get_cache_backend(tenant_id=_TENANT)
    keys = [
        _user_file_lock_key(user_file_id),
        f"document_index_write_lock:{user_file_id}",
    ]
    return [key for key in keys if cache.exists(key)]


def _link_new_project(user_file_id: UUID) -> int:
    with get_session_with_current_tenant() as session:
        row = session.get(UserFile, user_file_id)
        assert row is not None
        project = UserProject(user_id=row.user_id, name="late", instructions="")
        session.add(project)
        session.flush()
        session.add(Project__UserFile(project_id=project.id, user_file_id=user_file_id))
        row.needs_project_sync = True
        project_id = project.id
        session.commit()
    return project_id


def _sync(user_file_id: UUID) -> None:
    project_sync_user_file_impl(
        user_file_id=str(user_file_id), tenant_id=_TENANT, redis_locking=True
    )


def test_thawed_worker_keeps_the_file_of_its_successor(
    db_session: Session, index: OpenSearchDocumentIndex, user_file: UserFile
) -> None:
    file_id = user_file.id
    written: dict[int, tuple[str, tuple[int, ...]]] = {}

    def successor() -> None:
        _process(file_id)
        written.update(_chunks(index, file_id))

    _process_frozen_during_write(index, file_id, successor)

    db_session.refresh(user_file)
    assert user_file.status == UserFileStatus.COMPLETED
    assert user_file.processing_attempts == 2
    assert user_file.chunk_count == len(written) > 2 * _CHUNKS_PER_REQUEST
    assert sorted(written) == list(range(len(written)))
    assert _chunks(index, file_id) == written
    assert _locks_left(file_id) == []


@pytest.mark.parametrize("fails", [False, True])
def test_a_worker_that_thaws_before_its_write_leaves_the_file_alone(
    db_session: Session,
    index: OpenSearchDocumentIndex,
    user_file: UserFile,
    fails: bool,
) -> None:
    """Its connections can be dead after the freeze, so it often ends in an error."""
    file_id = user_file.id
    embed = EmbeddingModel._make_model_server_request
    frozen = threading.Event()

    def _embed_or_freeze(*args: Any, **kwargs: Any) -> EmbedResponse:
        if not frozen.is_set():
            frozen.set()
            get_cache_backend(tenant_id=_TENANT).delete(_user_file_lock_key(file_id))
            _process(file_id)
            if fails:
                raise ValueError("connection lost during the freeze")
        return embed(*args, **kwargs)

    with (
        patch.object(EmbeddingModel, "_make_model_server_request", _embed_or_freeze),
        patch.object(index, "index", wraps=index.index) as write,
    ):
        _process(file_id)

    db_session.refresh(user_file)
    assert user_file.status == UserFileStatus.COMPLETED
    assert user_file.processing_attempts == 2
    assert user_file.chunk_count == len(_chunks(index, file_id))
    # Only the successor deleted and wrote chunks.
    assert write.call_count == 1
    assert _locks_left(file_id) == []


@pytest.mark.parametrize("dies", [False, True])
@pytest.mark.parametrize("frozen", ["before the delete", "after the delete"])
def test_a_worker_that_wakes_at_its_delete_leaves_every_chunk(
    db_session: Session,
    index: OpenSearchDocumentIndex,
    user_file: UserFile,
    frozen: str,
    dies: bool,
) -> None:
    """The write first deletes the chunks of the file. A worker that wakes up there
    and then stops, or cannot write, must not leave the file without chunks."""
    file_id = user_file.id
    client = index._client
    delete, write = client.delete_by_query, client.bulk_index_documents
    start_write = index.index
    worker = threading.get_ident()
    froze = False
    errors: list[BaseException] = []

    def freeze_once() -> None:
        nonlocal froze
        if threading.get_ident() == worker and not froze:
            froze = True
            _freeze(index, file_id, lambda: _process(file_id), errors)

    def start_write_or_freeze(*args: Any, **kwargs: Any) -> Any:
        if frozen == "before the delete":
            freeze_once()
        return start_write(*args, **kwargs)

    def delete_or_freeze(*args: Any, **kwargs: Any) -> int:
        deleted = delete(*args, **kwargs)
        freeze_once()
        return deleted

    def write_or_stop(*args: Any, **kwargs: Any) -> None:
        if threading.get_ident() == worker:
            # SystemExit passes each `except Exception`, as a kill would.
            raise SystemExit if dies else ConnectionError("dead after the freeze")
        write(*args, **kwargs)

    with (
        patch.object(index, "index", start_write_or_freeze),
        patch.object(client, "delete_by_query", delete_or_freeze),
        patch.object(client, "bulk_index_documents", write_or_stop),
        contextlib.suppress(SystemExit),
    ):
        _process(file_id)

    assert froze
    assert errors == []
    db_session.refresh(user_file)
    assert user_file.status == UserFileStatus.COMPLETED
    chunks = _chunks(index, file_id)
    assert user_file.chunk_count == len(chunks) > 0


def test_a_worker_that_wakes_between_two_groups_writes_no_more(
    db_session: Session, index: OpenSearchDocumentIndex, user_file: UserFile
) -> None:
    """The second group of a long file has nothing to delete, and its write would
    replace the chunks of the successor. Killed then, the worker repairs nothing."""
    file_id = user_file.id
    client = index._client
    write = client.bulk_index_documents
    worker = threading.get_ident()
    requests = 0
    project_ids: list[int] = []
    errors: list[BaseException] = []

    def successor() -> None:
        _process(file_id)
        project_ids.append(_link_new_project(file_id))
        _sync(file_id)

    def write_then_freeze(*args: Any, **kwargs: Any) -> None:
        nonlocal requests
        write(*args, **kwargs)
        if threading.get_ident() == worker:
            requests += 1
            if requests == 1:
                _freeze(index, file_id, successor, errors)

    with patch.object(client, "bulk_index_documents", write_then_freeze):
        _process(file_id)

    assert errors == []
    assert requests == 1
    db_session.refresh(user_file)
    assert user_file.status == UserFileStatus.COMPLETED
    chunks = _chunks(index, file_id)
    assert user_file.chunk_count == len(chunks) > 2 * _CHUNKS_PER_REQUEST
    assert {projects for _, projects in chunks.values()} == {tuple(project_ids)}


def test_a_project_sync_that_lost_its_lock_supplies_no_chunks(
    db_session: Session,  # noqa: ARG001
    index: OpenSearchDocumentIndex,
    user_file: UserFile,
) -> None:
    """The sync indexes a file that the secondary index lacks. The writer in it reuses
    the lock of the sync, and must see that it is gone."""
    file_id = user_file.id
    load = user_file_tasks._load_user_file_documents

    def load_while_the_lock_ends(*args: Any) -> tuple[list[Document], list[str]]:
        get_cache_backend(tenant_id=_TENANT).delete(
            f"document_index_write_lock:{file_id}"
        )
        return load(*args)

    client = index._client
    with (
        patch.object(
            user_file_tasks, "_load_user_file_documents", load_while_the_lock_ends
        ),
        patch.object(
            user_file_tasks, "active_secondary_port_target", get_current_search_settings
        ),
        patch.object(client, "delete_by_query") as delete,
        patch.object(client, "bulk_index_documents") as write,
        document_write_lock(_TENANT, [str(file_id)]),
    ):
        supplied = user_file_tasks._supply_user_file_to_secondary(str(file_id), _TENANT)

    # The reconcile flag stays, so a later sync supplies the file.
    assert not supplied
    delete.assert_not_called()
    write.assert_not_called()


def test_a_worker_without_an_index_leaves_the_file_of_a_later_pickup(
    db_session: Session, user_file: UserFile
) -> None:
    """Incognito files and deployments without a vector database."""
    file_id = user_file.id
    user_file.incognito = True
    db_session.commit()

    def load(*_: Any) -> tuple[list[Document], list[str]]:
        # Frozen here. The later pickup still works on the file.
        with get_session_with_current_tenant() as session:
            row = session.get(UserFile, file_id)
            assert row is not None
            row.processing_attempts = 2
            session.commit()
        return [], []

    with (
        patch.object(user_file_tasks, "_load_user_file_documents", load),
        patch.object(user_file_tasks, "store_user_file_plaintext"),
    ):
        _process(file_id)

    db_session.refresh(user_file)
    assert user_file.status == UserFileStatus.PROCESSING
    assert user_file.processing_attempts == 2


def test_project_change_during_the_freeze_reaches_every_chunk(
    db_session: Session, index: OpenSearchDocumentIndex, user_file: UserFile
) -> None:
    file_id = user_file.id
    project_ids: list[int] = []

    def successor() -> None:
        _process(file_id)
        project_ids.append(_link_new_project(file_id))
        _sync(file_id)

    _process_frozen_during_write(index, file_id, successor)
    # The request that was on its way did not replace the chunks of the successor.
    assert {projects for _, projects in _chunks(index, file_id).values()} == {
        tuple(project_ids)
    }

    # It can land before the successor writes the same chunks, so a sync follows.
    db_session.refresh(user_file)
    assert user_file.needs_project_sync
    _sync(file_id)
    assert {projects for _, projects in _chunks(index, file_id).values()} == {
        tuple(project_ids)
    }
    db_session.refresh(user_file)
    assert not user_file.needs_project_sync


def test_delete_during_the_freeze_leaves_no_chunks(
    db_session: Session, index: OpenSearchDocumentIndex, user_file: UserFile
) -> None:
    file_id = user_file.id

    def delete() -> None:
        with get_session_with_current_tenant() as session:
            row = session.get(UserFile, file_id)
            assert row is not None
            row.status = UserFileStatus.DELETING
            session.commit()
        delete_user_file_impl(
            user_file_id=str(file_id), tenant_id=_TENANT, redis_locking=True
        )

    with patch.object(user_file_tasks, "get_default_file_store"):
        _process_frozen_during_write(index, file_id, delete)

    db_session.expire_all()
    assert db_session.get(UserFile, file_id) is None
    assert _chunks(index, file_id) == {}
    assert _locks_left(file_id) == []


def test_lost_write_lock_without_a_successor_leaves_the_file_for_a_pickup(
    db_session: Session, index: OpenSearchDocumentIndex, user_file: UserFile
) -> None:
    _process_frozen_during_write(index, user_file.id, lambda: None)
    db_session.refresh(user_file)
    assert user_file.status == UserFileStatus.PROCESSING

    _process(user_file.id)
    db_session.refresh(user_file)
    assert user_file.status == UserFileStatus.COMPLETED
    assert user_file.chunk_count == len(_chunks(index, user_file.id))
