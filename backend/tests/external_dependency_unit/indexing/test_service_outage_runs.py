"""A service outage must not lose documents (real Postgres, Redis and file store).

A batch that counts moves the cursor past its documents. So a run whose batch failed
because the index or the embedder was away must fail and keep the batch, and the next
run must index it. Each run goes through the real scheduler check, docfetching,
docprocessing and completion check. Only the source, the embedder's request and the
index write are replaced.
"""

import contextvars
from collections.abc import Callable, Generator, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
import requests
from opensearchpy.exceptions import ConnectionError as OpenSearchConnectionError
from opensearchpy.exceptions import TransportError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from urllib3.connection import HTTPConnection
from urllib3.exceptions import NewConnectionError

from onyx.background.celery.tasks.docprocessing import tasks as docprocessing_tasks
from onyx.background.celery.tasks.docprocessing.utils import (
    NUM_REPEAT_ERRORS_BEFORE_REPEATED_ERROR_STATE,
    SERVICE_OUTAGE_RETRY_SECONDS,
    is_in_repeated_error_state,
    should_index,
)
from onyx.background.indexing import run_docfetching
from onyx.configs.constants import DocumentSource, OnyxCeleryTask
from onyx.connectors import factory as connector_factory
from onyx.connectors.interfaces import (
    BaseConnector,
    CheckpointedConnector,
    CheckpointOutput,
    GenerateDocumentsOutput,
    LoadConnector,
    PollConnector,
    SecondsSinceUnixEpoch,
)
from onyx.connectors.models import (
    ConnectorCheckpoint,
    Document,
    InputType,
    TextSection,
)
from onyx.db.constants import SERVICE_OUTAGE_ERROR_MESSAGE_PREFIX
from onyx.db.enums import ConnectorCredentialPairStatus, IndexingStatus
from onyx.db.index_attempt import count_error_rows_for_index_attempt
from onyx.db.indexing_coordination import IndexingCoordination
from onyx.db.models import (
    ConnectorCredentialPair,
    IndexAttempt,
    IndexAttemptError,
    SearchSettings,
)
from onyx.db.search_settings import get_current_search_settings
from onyx.document_index.interfaces import (
    DocumentInsertionRecord,
    IndexingMetadata,
)
from onyx.document_index.opensearch.client import OpenSearchIndexWriteBlockedError
from onyx.file_store.document_batch_storage import get_document_batch_storage
from onyx.indexing.models import DocMetadataAwareIndexChunk
from onyx.indexing.service_outage import ServiceOutage, get_service_outage
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair_and_attempts,
    make_cc_pair,
    make_future_search_settings,
)

_WRITE_BLOCK = OpenSearchIndexWriteBlockedError("index is read-only")
_REFUSED = OpenSearchConnectionError(
    "N/A", "refused", NewConnectionError(HTTPConnection("opensearch"), "refused")
)
_UNAVAILABLE = TransportError(503, "unavailable", {})


class _Source:
    """Pages of documents, each with its update time. Counts the reads of each page."""

    def __init__(self) -> None:
        self.pages: list[tuple[float, list[str]]] = []
        self.reads: list[int] = []

    def put(self, *document_ids: str) -> None:
        self.pages.append((datetime.now(timezone.utc).timestamp(), list(document_ids)))

    def read(self, page: int) -> list[Document]:
        self.reads.append(page)
        return [
            Document(
                id=document_id,
                source=DocumentSource.MOCK_CONNECTOR,
                semantic_identifier=document_id,
                sections=[TextSection(text=f"text of {document_id}", link=None)],
                metadata={},
            )
            for document_id in self.pages[page][1]
        ]

    def pages_between(self, start: float, end: float) -> list[int]:
        return [i for i, (at, _) in enumerate(self.pages) if start <= at <= end]


_SOURCE = _Source()


class _Checkpoint(ConnectorCheckpoint):
    next_page: int = 0


class _NoCredentials(BaseConnector[Any]):
    def load_credentials(
        self,
        credentials: dict[str, Any],  # noqa: ARG002
    ) -> dict[str, Any] | None:
        return None


class _CheckpointedSource(_NoCredentials, CheckpointedConnector[_Checkpoint]):
    def load_from_checkpoint(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: _Checkpoint,
    ) -> CheckpointOutput[_Checkpoint]:
        pages = _SOURCE.pages_between(start, end)
        if checkpoint.next_page < len(pages):
            yield from _SOURCE.read(pages[checkpoint.next_page])
        next_page = checkpoint.next_page + 1
        return _Checkpoint(has_more=next_page < len(pages), next_page=next_page)

    def build_dummy_checkpoint(self) -> _Checkpoint:
        return _Checkpoint(has_more=True)

    def validate_checkpoint_json(self, checkpoint_json: str) -> _Checkpoint:
        return _Checkpoint.model_validate_json(checkpoint_json)


class _PollSource(_NoCredentials, PollConnector):
    def poll_source(
        self, start: SecondsSinceUnixEpoch, end: SecondsSinceUnixEpoch
    ) -> GenerateDocumentsOutput:
        for page in _SOURCE.pages_between(start, end):
            yield list(_SOURCE.read(page))


class _LoadSource(_NoCredentials, LoadConnector):
    def load_from_state(self) -> GenerateDocumentsOutput:
        for page in range(len(_SOURCE.pages)):
            yield list(_SOURCE.read(page))


class _Index:
    """The documents that the index holds, and the errors that it raises."""

    def __init__(self) -> None:
        self.documents: list[str] = []
        self.outage: Exception | None = None
        self.bad_documents: dict[str, Exception] = {}
        self.before_write: dict[str, Callable[[], None]] = {}

    def index(
        self,
        chunks: Iterator[DocMetadataAwareIndexChunk],
        indexing_metadata: IndexingMetadata,  # noqa: ARG002
    ) -> list[DocumentInsertionRecord]:
        document_ids = list(dict.fromkeys(c.source_document.id for c in chunks))
        for document_id in document_ids:
            if hook := self.before_write.pop(document_id, None):
                hook()
            if error := self.bad_documents.get(document_id):
                raise error
        if self.outage is not None:
            raise self.outage
        self.documents.extend(document_ids)
        return [
            DocumentInsertionRecord(document_id=document_id, already_existed=False)
            for document_id in document_ids
        ]


class _Runs:
    """Starts runs of one pair the way the workers do."""

    def __init__(
        self,
        db_session: Session,
        cc_pair: ConnectorCredentialPair,
        search_settings: SearchSettings,
    ) -> None:
        self._db_session = db_session
        self.cc_pair = cc_pair
        self.search_settings = search_settings
        self.tasks: list[dict[str, Any]] = []
        self.task_errors: list[BaseException] = []
        self.attempt: IndexAttempt | None = None

    def is_due(self) -> bool:
        # A new transaction, because its start is the time that should_index reads.
        self._db_session.rollback()
        return should_index(
            cc_pair=self.cc_pair,
            search_settings_instance=self.search_settings,
            secondary_index_building=False,
            db_session=self._db_session,
        )

    def run_batch(self, batch: dict[str, Any]) -> None:
        result = docprocessing_tasks.docprocessing_task.apply(kwargs=batch)
        if isinstance(result.result, BaseException):
            self.task_errors.append(result.result)

    def fetch(self, *, from_beginning: bool = False) -> None:
        attempt_id = IndexingCoordination.try_create_index_attempt(
            db_session=self._db_session,
            cc_pair_id=self.cc_pair.id,
            search_settings_id=self.search_settings.id,
            celery_task_id=f"outage-{uuid4().hex[:8]}",
            from_beginning=from_beginning,
        )
        assert attempt_id is not None
        app = MagicMock()
        run_docfetching.run_docfetching_entrypoint(
            app, attempt_id, get_current_tenant_id(), self.cc_pair.id
        )
        self.attempt = self._db_session.get(IndexAttempt, attempt_id)
        self.task_errors = []
        self.tasks = [
            call.kwargs["kwargs"]
            for call in app.send_task.call_args_list
            if call.args[0] == OnyxCeleryTask.DOCPROCESSING_TASK
        ]

    def finish(self) -> IndexAttempt:
        """What check_for_indexing does for an active attempt."""
        assert self.attempt is not None
        self._db_session.expire_all()
        if not self.attempt.status.is_terminal():
            docprocessing_tasks.monitor_indexing_attempt_progress(
                self.attempt, get_current_tenant_id(), self._db_session
            )
            self._db_session.expire_all()
        return self.attempt

    def run(self, *, from_beginning: bool = False) -> IndexingStatus:
        assert from_beginning or self.is_due()
        self.fetch(from_beginning=from_beginning)
        for task in self.tasks:
            self.run_batch(task)
        return self.finish().status


@pytest.fixture
def source(monkeypatch: pytest.MonkeyPatch) -> _Source:
    _SOURCE.__init__()
    monkeypatch.setitem(
        connector_factory._connector_cache,
        DocumentSource.MOCK_CONNECTOR,
        _CheckpointedSource,
    )
    return _SOURCE


@pytest.fixture
def index(
    fake_embeddings: None,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> _Index:
    fake = _Index()
    monkeypatch.setattr(
        "onyx.document_index.factory.get_default_document_index", lambda *_: fake
    )
    monkeypatch.setattr("onyx.indexing.vector_db_insertion.time.sleep", lambda _: None)
    monkeypatch.setattr(docprocessing_tasks, "PERSISTENT_INDEXING", False)
    # A changed document would get a second chance from the overlap of two windows.
    monkeypatch.setattr(run_docfetching, "POLL_CONNECTOR_OFFSET", 0)
    return fake


@pytest.fixture
def cc_pair(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    initialize_file_store: None,  # noqa: ARG001
) -> Generator[ConnectorCredentialPair, None, None]:
    pair = make_cc_pair(db_session)
    pair.connector.input_type = InputType.POLL
    pair.connector.refresh_freq = 0
    db_session.commit()
    try:
        yield pair
    finally:
        db_session.rollback()
        get_document_batch_storage(pair.id, 0, is_backfill=False).cleanup_all_batches()
        db_session.query(IndexAttemptError).filter(
            IndexAttemptError.connector_credential_pair_id == pair.id
        ).delete(synchronize_session="fetch")
        db_session.commit()
        cleanup_cc_pair_and_attempts(db_session, pair)


@pytest.fixture
def runs(db_session: Session, cc_pair: ConnectorCredentialPair) -> _Runs:
    return _Runs(db_session, cc_pair, get_current_search_settings(db_session))


@pytest.fixture
def prefix() -> str:
    return f"outage-{uuid4().hex[:8]}"


@pytest.mark.parametrize("outage", [_WRITE_BLOCK, _REFUSED, _UNAVAILABLE])
@pytest.mark.parametrize(
    "connector, input_type",
    [
        (_CheckpointedSource, InputType.POLL),
        (_PollSource, InputType.POLL),
        (_LoadSource, InputType.LOAD_STATE),
    ],
)
def test_the_next_run_indexes_the_documents_of_an_outage(
    connector: type[BaseConnector],
    input_type: InputType,
    outage: Exception,
    source: _Source,
    index: _Index,
    runs: _Runs,
    prefix: str,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        connector_factory._connector_cache, DocumentSource.MOCK_CONNECTOR, connector
    )
    runs.cc_pair.connector.input_type = input_type
    db_session.commit()
    source.put(f"{prefix}-first")
    assert runs.run() == IndexingStatus.SUCCESS

    changed = [f"{prefix}-{i}" for i in range(3)]
    for document_id in changed:
        source.put(document_id)
    source.reads.clear()
    index.outage = outage
    assert runs.run() == IndexingStatus.FAILED
    failed = runs.finish()
    assert (failed.error_msg or "").startswith(SERVICE_OUTAGE_ERROR_MESSAGE_PREFIX)
    # Only a load source reads the unchanged page too, and that batch counts.
    assert failed.completed_batches == len(source.reads) - len(changed)
    assert count_error_rows_for_index_attempt(failed.id, db_session) == 0

    index.outage = None
    assert runs.run() == IndexingStatus.SUCCESS
    assert sorted(index.documents) == sorted([f"{prefix}-first", *changed])
    # The fetch had ended, so the next run only sends the stored batches.
    assert len(source.reads) == len(set(source.reads))

    # The cursor is past the documents now, and nothing is left to index.
    assert runs.run() == IndexingStatus.SUCCESS
    assert len(index.documents) == 4


def test_an_embedder_that_is_away_fails_the_run(
    source: _Source, index: _Index, runs: _Runs, prefix: str
) -> None:
    source.put(f"{prefix}-a", f"{prefix}-b")
    with (
        patch(
            "onyx.natural_language_processing.search_nlp_models.EmbeddingModel"
            "._make_model_server_request",
            side_effect=requests.ConnectTimeout("model server"),
        ),
        patch("onyx.indexing.embedder.time.sleep"),
    ):
        assert runs.run() == IndexingStatus.FAILED
    assert index.documents == []

    assert runs.run() == IndexingStatus.SUCCESS
    assert sorted(index.documents) == [f"{prefix}-a", f"{prefix}-b"]


def test_a_document_that_keeps_a_service_busy_does_not_stop_the_connector(
    source: _Source,
    index: _Index,
    runs: _Runs,
    prefix: str,
    db_session: Session,
) -> None:
    bad = f"{prefix}-bad"
    index.bad_documents[bad] = _UNAVAILABLE
    source.put(f"{prefix}-a", bad, f"{prefix}-b")

    for _ in range(NUM_REPEAT_ERRORS_BEFORE_REPEATED_ERROR_STATE):
        assert not is_in_repeated_error_state(
            runs.cc_pair, runs.search_settings.id, db_session
        )
        assert runs.run() == IndexingStatus.FAILED
        # The other documents of the batch do not wait for it.
        assert sorted(index.documents) == [f"{prefix}-a", f"{prefix}-b"]
    assert is_in_repeated_error_state(runs.cc_pair, runs.search_settings.id, db_session)

    assert runs.run() == IndexingStatus.COMPLETED_WITH_ERRORS
    assert count_error_rows_for_index_attempt(runs.finish().id, db_session) == 1

    source.put(f"{prefix}-later")
    assert runs.run() == IndexingStatus.SUCCESS
    assert f"{prefix}-later" in index.documents


def test_an_outage_that_no_document_causes_has_no_limit(
    source: _Source, index: _Index, runs: _Runs, prefix: str
) -> None:
    source.put(f"{prefix}-a")
    index.outage = _WRITE_BLOCK
    for _ in range(NUM_REPEAT_ERRORS_BEFORE_REPEATED_ERROR_STATE + 2):
        assert runs.run() == IndexingStatus.FAILED

    index.outage = None
    assert runs.run() == IndexingStatus.SUCCESS
    assert index.documents == [f"{prefix}-a"]


def test_an_error_of_one_document_is_recorded_as_before(
    source: _Source, index: _Index, runs: _Runs, prefix: str
) -> None:
    index.bad_documents[f"{prefix}-bad"] = TransportError(400, "mapping", {})
    source.put(f"{prefix}-a", f"{prefix}-bad")

    assert runs.run() == IndexingStatus.COMPLETED_WITH_ERRORS
    assert index.documents == [f"{prefix}-a"]


@pytest.mark.parametrize("case", ["no_refresh", "from_beginning", "persistent"])
def test_a_run_that_nothing_repeats_records_the_errors(
    case: str,
    source: _Source,
    index: _Index,
    runs: _Runs,
    prefix: str,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """These runs would lose the rest of their documents if they stopped."""
    if case == "no_refresh":
        runs.cc_pair.connector.refresh_freq = None
        db_session.commit()
    monkeypatch.setattr(
        docprocessing_tasks, "PERSISTENT_INDEXING", case == "persistent"
    )
    source.put(f"{prefix}-a")
    index.outage = _WRITE_BLOCK

    status = runs.run(from_beginning=case == "from_beginning")

    assert status == IndexingStatus.COMPLETED_WITH_ERRORS
    assert count_error_rows_for_index_attempt(runs.finish().id, db_session) == 1


def _end_wait(db_session: Session, runs: _Runs) -> None:
    attempt = runs.finish()
    attempt.time_updated -= timedelta(seconds=SERVICE_OUTAGE_RETRY_SECONDS)
    db_session.commit()


def test_a_first_index_waits_between_its_tries(
    source: _Source, index: _Index, runs: _Runs, prefix: str, db_session: Session
) -> None:
    """A first index starts again at once after any other error. In an outage that would
    flag the pair, and on cloud pause it, in about a minute."""
    runs.cc_pair.status = ConnectorCredentialPairStatus.INITIAL_INDEXING
    runs.cc_pair.connector.refresh_freq = 24 * 60 * 60
    db_session.commit()
    source.put(f"{prefix}-a")
    index.outage = _REFUSED
    assert runs.run() == IndexingStatus.FAILED
    assert not runs.is_due()

    _end_wait(db_session, runs)
    index.outage = None
    assert runs.run() == IndexingStatus.SUCCESS
    assert index.documents == [f"{prefix}-a"]


def test_a_run_for_a_new_embedding_model_is_repeated(
    source: _Source,
    index: _Index,
    cc_pair: ConnectorCredentialPair,
    prefix: str,
    db_session: Session,
) -> None:
    """Such a run is repeated until one succeeds, also without a refresh_freq."""
    cc_pair.connector.refresh_freq = None
    db_session.commit()
    future = make_future_search_settings(db_session)
    try:
        runs = _Runs(db_session, cc_pair, future)
        source.put(f"{prefix}-a")
        index.outage = _REFUSED
        assert runs.run() == IndexingStatus.FAILED
        assert not runs.is_due()
        _end_wait(db_session, runs)
        index.outage = None
        assert runs.run() == IndexingStatus.SUCCESS
        assert index.documents == [f"{prefix}-a"]
        assert not runs.is_due()
    finally:
        db_session.rollback()
        db_session.query(IndexAttempt).filter(
            IndexAttempt.search_settings_id == future.id
        ).delete(synchronize_session="fetch")
        db_session.delete(future)
        db_session.commit()


def test_a_batch_in_work_ends_normally_when_another_one_fails_the_run(
    source: _Source, index: _Index, runs: _Runs, prefix: str
) -> None:
    bad, in_work, waiting = (f"{prefix}-{name}" for name in ("bad", "work", "wait"))
    for document_id in (bad, in_work, waiting):
        source.put(document_id)
    index.bad_documents[bad] = _UNAVAILABLE
    runs.fetch()
    tasks = {task["batch_num"]: task for task in runs.tasks}

    def _fail_the_run() -> None:
        with ThreadPoolExecutor(1) as pool:
            pool.submit(
                contextvars.copy_context().run, runs.run_batch, tasks[0]
            ).result(60)

    index.before_write[in_work] = _fail_the_run
    runs.run_batch(tasks[1])
    assert runs.task_errors == []
    assert runs.finish().status == IndexingStatus.FAILED
    assert index.documents == [in_work]
    runs.run_batch(tasks[2])
    assert [type(error) for error in runs.task_errors] == [RuntimeError]
    failed = runs.finish()
    assert (failed.status, failed.completed_batches) == (IndexingStatus.FAILED, 1)

    index.bad_documents.clear()
    source.reads.clear()
    assert runs.run() == IndexingStatus.SUCCESS
    # Only the two stored batches ran again, and the source was not read.
    assert len(runs.tasks) == 2
    assert source.reads == []
    assert sorted(index.documents) == sorted([bad, in_work, waiting])


@pytest.mark.parametrize(
    "sqlstate, expected",
    [
        ("08006", ServiceOutage.BUSY),  # connection failure
        ("25006", ServiceOutage.BUSY),  # read-only after a failover
        ("53100", ServiceOutage.BUSY),  # disk full
        ("53300", ServiceOutage.BUSY),  # too many connections
        ("57P01", ServiceOutage.BUSY),  # shutdown
        ("40P01", None),  # deadlock
        ("55P03", None),  # lock timeout
        ("57014", None),  # statement timeout
        ("23505", None),  # unique violation
    ],
)
def test_which_database_errors_are_an_outage(
    sqlstate: str, expected: ServiceOutage | None, db_session: Session
) -> None:
    with pytest.raises(DBAPIError) as error:
        db_session.execute(
            text(
                "DO $$ BEGIN RAISE EXCEPTION 'test' "
                f"USING ERRCODE = '{sqlstate}'; END $$"
            )
        )
    db_session.rollback()
    assert get_service_outage(error.value) == expected
