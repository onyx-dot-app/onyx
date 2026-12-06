"""A resumed attempt re-issues the batches a failed attempt left in storage.
Those batches reference the files the failed attempt staged, such as a
sheet's CSV. The start-of-run sweep must not delete those files: the
re-issued batch would fail at chunk time with FileRecordNotFoundError.
Files of a failed attempt that left no batch are still reaped, and a backfill,
whose batch storage is separate, leaves the files of normal attempts alone."""

from collections.abc import Callable, Generator
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from io import BytesIO
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.background.indexing.run_docfetching import connector_document_extraction
from onyx.configs.constants import DocumentSource, FileOrigin
from onyx.connectors.interfaces import CheckpointedConnector
from onyx.connectors.models import ConnectorCheckpoint, Document, TabularSection
from onyx.db.enums import IndexingStatus
from onyx.db.file_record import retag_staged_files_to_attempt__no_commit
from onyx.db.models import ConnectorCredentialPair, FileRecord, IndexAttempt
from onyx.db.search_settings import get_current_search_settings
from onyx.file_store.document_batch_storage import get_document_batch_storage
from onyx.file_store.file_store import get_default_file_store
from onyx.file_store.staging import build_raw_file_callback
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)

_RUN_DOCFETCHING = "onyx.background.indexing.run_docfetching"
_TENANT = POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
_FAILED_CREATED = datetime(2026, 1, 2, tzinfo=timezone.utc)


@pytest.fixture
def cc_pair(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    initialize_file_store: None,  # noqa: ARG001
) -> Generator[ConnectorCredentialPair, None, None]:
    pair = make_cc_pair(db_session)
    try:
        yield pair
    finally:
        db_session.rollback()
        get_document_batch_storage(pair.id, 0, is_backfill=False).cleanup_all_batches()
        db_session.query(IndexAttempt).filter(
            IndexAttempt.connector_credential_pair_id == pair.id
        ).delete(synchronize_session="fetch")
        db_session.commit()
        cleanup_cc_pair(db_session, pair)


@pytest.fixture
def staged_files() -> Generator[list[str], None, None]:
    created: list[str] = []
    yield created
    store = get_default_file_store()
    for file_id in created:
        store.delete_file(file_id, error_on_missing=False)


def _failed_attempt(
    db_session: Session, cc_pair_id: int, search_settings_id: int, created: datetime
) -> IndexAttempt:
    attempt = IndexAttempt(
        connector_credential_pair_id=cc_pair_id,
        search_settings_id=search_settings_id,
        from_beginning=False,
        status=IndexingStatus.FAILED,
        poll_range_start=datetime.fromtimestamp(0, tz=timezone.utc),
        poll_range_end=created,
        checkpoint_pointer=f"checkpoint_test_{uuid4().hex[:8]}.json",
        completed_batches=0,
        total_batches=None,
        time_created=created,
    )
    db_session.add(attempt)
    db_session.commit()
    return attempt


def _stage(attempt_id: int, cc_pair_id: int, staged_files: list[str]) -> str:
    stage = build_raw_file_callback(
        index_attempt_id=attempt_id, cc_pair_id=cc_pair_id, tenant_id=_TENANT
    )
    file_id = stage(BytesIO(b"a,b\n1,2\n"), "text/csv")
    staged_files.append(file_id)
    return file_id


def _staged_attempt_id(db_session: Session, file_id: str) -> int | None:
    """The attempt a STAGING file is tagged with, None when it is gone."""
    db_session.expire_all()
    tag = db_session.execute(
        select(FileRecord.file_metadata["index_attempt_id"].as_string()).where(
            FileRecord.file_id == file_id,
            FileRecord.file_origin == FileOrigin.INDEXING_STAGING,
        )
    ).scalar_one_or_none()
    return int(tag) if tag is not None else None


@pytest.fixture
def run_extraction() -> Generator[
    tuple[MagicMock, Callable[[IndexAttempt], None]], None, None
]:
    """Patches docfetching around the batch handling, and returns the Celery
    app mock and a function that runs one attempt's extraction."""
    with ExitStack() as stack:
        mocks = {
            name: stack.enter_context(patch(target))
            for name, target in {
                "tracer": f"{_RUN_DOCFETCHING}.MemoryTracer",
                "runner": f"{_RUN_DOCFETCHING}._get_connector_runner",
                "poll_end": f"{_RUN_DOCFETCHING}.get_last_successful_attempt_poll_range_end",
                "save": f"{_RUN_DOCFETCHING}.save_checkpoint",
                "load": "onyx.background.indexing.checkpointing_utils.load_checkpoint",
                "redis": f"{_RUN_DOCFETCHING}.get_redis_client",
                "source_node": f"{_RUN_DOCFETCHING}.ensure_source_node_exists",
                "source_node_cache": f"{_RUN_DOCFETCHING}.get_source_node_id_from_cache",
                "parents": f"{_RUN_DOCFETCHING}.resolve_parent_node_ids",
                "cache_nodes": f"{_RUN_DOCFETCHING}.cache_hierarchy_nodes_batch",
            }.items()
        }
        mocks["redis"].return_value = MagicMock()
        mocks["source_node"].return_value = 1
        mocks["source_node_cache"].return_value = 1
        mocks["parents"].return_value = {}
        mocks["poll_end"].return_value = 0
        mocks["load"].return_value = ConnectorCheckpoint(has_more=True)
        app = MagicMock()

        def run(attempt: IndexAttempt) -> None:
            connector_runner = MagicMock()
            connector_runner.connector = MagicMock(spec=CheckpointedConnector)
            connector_runner.connector.build_dummy_checkpoint.return_value = (
                ConnectorCheckpoint(has_more=True)
            )
            connector_runner.run.return_value = iter(
                [([], None, None, ConnectorCheckpoint(has_more=False))]
            )
            mocks["runner"].return_value = connector_runner
            connector_document_extraction(
                app=app,
                index_attempt_id=attempt.id,
                cc_pair_id=attempt.connector_credential_pair_id,
                search_settings_id=attempt.search_settings_id,
                tenant_id=_TENANT,
                callback=None,
            )

        yield app, run


def _failed_attempt_with_sheet_batch(
    db_session: Session,
    cc_pair_id: int,
    search_settings_id: int,
    created: datetime,
    staged_files: list[str],
) -> str:
    """A failed attempt that left one stored batch, whose document holds a
    sheet CSV. Returns the CSV's file id."""
    failed = _failed_attempt(db_session, cc_pair_id, search_settings_id, created)
    csv_id = _stage(failed.id, cc_pair_id, staged_files)
    get_document_batch_storage(cc_pair_id, failed.id, is_backfill=False).store_batch(
        0,
        [
            Document(
                id=f"sheet-{uuid4().hex[:8]}",
                source=DocumentSource.MOCK_CONNECTOR,
                semantic_identifier="sheet",
                sections=[TabularSection(csv_file_id=csv_id, link="sheet")],
                metadata={},
            )
        ],
    )
    return csv_id


def _new_attempt(
    db_session: Session,
    cc_pair_id: int,
    search_settings_id: int,
    created: datetime,
    is_backfill: bool = False,
) -> IndexAttempt:
    attempt = IndexAttempt(
        connector_credential_pair_id=cc_pair_id,
        search_settings_id=search_settings_id,
        from_beginning=False,
        status=IndexingStatus.IN_PROGRESS,
        celery_task_id=f"test_celery_task_{uuid4().hex[:8]}",
        time_created=created,
        is_backfill=is_backfill,
        # A backfill runs exactly its requested window.
        poll_range_start=(
            datetime.fromtimestamp(0, tz=timezone.utc) if is_backfill else None
        ),
        poll_range_end=_FAILED_CREATED if is_backfill else None,
    )
    db_session.add(attempt)
    db_session.commit()
    return attempt


def test_resume_keeps_the_files_of_reissued_batches(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    staged_files: list[str],
    run_extraction: tuple[MagicMock, Callable[[IndexAttempt], None]],
) -> None:
    app, run = run_extraction
    search_settings_id = get_current_search_settings(db_session).id
    # An earlier failed attempt whose batches were all processed: its leftover
    # staged file is an orphan.
    finished = _failed_attempt(
        db_session, cc_pair.id, search_settings_id, _FAILED_CREATED
    )
    orphan_id = _stage(finished.id, cc_pair.id, staged_files)
    csv_id = _failed_attempt_with_sheet_batch(
        db_session,
        cc_pair.id,
        search_settings_id,
        _FAILED_CREATED + timedelta(seconds=5),
        staged_files,
    )
    attempt = _new_attempt(
        db_session,
        cc_pair.id,
        search_settings_id,
        _FAILED_CREATED + timedelta(seconds=10),
    )

    run(attempt)

    # The failed attempt's batch was re-issued to this attempt.
    assert app.send_task.called
    # Its CSV survived the sweep and now belongs to this attempt, whose end
    # cleanup reaps it.
    assert _staged_attempt_id(db_session, csv_id) == attempt.id
    # The orphan of the attempt that left no batch is still reaped.
    assert _staged_attempt_id(db_session, orphan_id) is None


def test_backfill_leaves_the_files_of_stored_batches(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    staged_files: list[str],
    run_extraction: tuple[MagicMock, Callable[[IndexAttempt], None]],
) -> None:
    """A backfill's batch storage is separate, so the batches a failed normal
    attempt left stay for the next resume. So must the files they reference."""
    _, run = run_extraction
    search_settings_id = get_current_search_settings(db_session).id
    failed_created = _FAILED_CREATED + timedelta(seconds=5)
    csv_id = _failed_attempt_with_sheet_batch(
        db_session, cc_pair.id, search_settings_id, failed_created, staged_files
    )
    failed_id = _staged_attempt_id(db_session, csv_id)
    backfill = _new_attempt(
        db_session,
        cc_pair.id,
        search_settings_id,
        _FAILED_CREATED + timedelta(seconds=10),
        is_backfill=True,
    )

    run(backfill)

    assert failed_id is not None
    assert _staged_attempt_id(db_session, csv_id) == failed_id


def test_retag_leaves_the_files_of_a_running_attempt(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    staged_files: list[str],
) -> None:
    """A running attempt may still write batches that need its files."""
    search_settings_id = get_current_search_settings(db_session).id
    failed = _failed_attempt(
        db_session, cc_pair.id, search_settings_id, _FAILED_CREATED
    )
    running = _new_attempt(
        db_session,
        cc_pair.id,
        search_settings_id,
        _FAILED_CREATED + timedelta(seconds=5),
    )
    failed_file = _stage(failed.id, cc_pair.id, staged_files)
    running_file = _stage(running.id, cc_pair.id, staged_files)

    retagged = retag_staged_files_to_attempt__no_commit(
        db_session,
        cc_pair_id=cc_pair.id,
        tenant_id=_TENANT,
        from_attempt_ids={failed.id, running.id},
        to_attempt_id=999_999,
    )
    db_session.commit()

    assert retagged == 1
    assert _staged_attempt_id(db_session, failed_file) == 999_999
    assert _staged_attempt_id(db_session, running_file) == running.id
