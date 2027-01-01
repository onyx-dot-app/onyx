"""A docprocessing task of an attempt that ended does no work and leaves the batch in the
store, because the next attempt takes it over and sends its own task."""

from collections.abc import Generator
from unittest.mock import patch

import pytest
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.docprocessing import tasks
from onyx.db.enums import IndexingStatus
from onyx.db.models import ConnectorCredentialPair, IndexAttempt
from onyx.db.search_settings import get_current_search_settings
from onyx.file_store.document_batch_storage import get_document_batch_storage
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair_and_attempts,
    make_cc_pair,
    make_doc,
)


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
        cleanup_cc_pair_and_attempts(db_session, pair)


@pytest.mark.parametrize(
    ("status", "processed"),
    [
        (IndexingStatus.INTERRUPTED, False),
        (IndexingStatus.FAILED, False),
        (IndexingStatus.CANCELED, False),
        (IndexingStatus.IN_PROGRESS, True),
    ],
)
def test_only_a_running_attempt_processes_its_batches(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    status: IndexingStatus,
    processed: bool,
) -> None:
    attempt = IndexAttempt(
        connector_credential_pair_id=cc_pair.id,
        search_settings_id=get_current_search_settings(db_session).id,
        from_beginning=False,
        status=status,
        completed_batches=0,
    )
    db_session.add(attempt)
    db_session.commit()
    storage = get_document_batch_storage(cc_pair.id, attempt.id, is_backfill=False)
    storage.store_batch(0, [make_doc("ended-attempt-doc")])

    with patch.object(tasks, "_docprocessing_task") as process:
        result = tasks.docprocessing_task.apply(
            kwargs={
                "index_attempt_id": attempt.id,
                "cc_pair_id": cc_pair.id,
                "tenant_id": POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
                "batch_num": 0,
            }
        )

    assert result.successful()
    assert process.called is processed
    assert storage.get_batch(0) is not None
    db_session.refresh(attempt)
    assert attempt.status == status
    assert attempt.completed_batches == 0
