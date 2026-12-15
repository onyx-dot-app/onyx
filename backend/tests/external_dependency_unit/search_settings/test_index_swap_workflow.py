"""Workflow-level test for the INSTANT index swap.

When `check_and_perform_index_swap` runs against an `INSTANT` switchover, it
calls `delete_all_documents_for_connector_credential_pair__no_commit` for each cc_pair.
This test exercises that full workflow end-to-end and asserts that the
attached `Document.file_id`s are also reaped — not just the document rows.

Mocks the document index (`get_default_document_index`) since this is testing
the postgres + file_store side effects of the swap, not the document index
integration.
"""

from collections.abc import Generator
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.connectors.models import IndexAttemptMetadata
from onyx.context.search.models import SavedSearchSettings
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import SwitchoverType
from onyx.db.models import ConnectorCredentialPair, IndexModelStatus
from onyx.db.models import Document as DbDocument
from onyx.db.search_settings import (
    create_search_settings,
    get_secondary_search_settings,
    lock_search_settings_for_share,
)
from onyx.db.swap_index import check_and_perform_index_swap
from onyx.indexing.indexing_pipeline import index_doc_batch_prepare
from onyx.utils.threadpool_concurrency import run_in_background, wait_on_background
from tests.external_dependency_unit.conftest import wait_for_lock_waiter
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    get_doc_row,
    get_filerecord,
    make_cc_pair,
    make_doc,
    stage_file,
)


def _make_saved_search_settings(
    *,
    switchover_type: SwitchoverType = SwitchoverType.REINDEX,
) -> SavedSearchSettings:
    return SavedSearchSettings(
        model_name=f"test-embedding-model-{uuid4().hex[:8]}",
        model_dim=768,
        normalize=True,
        query_prefix="",
        passage_prefix="",
        provider_type=None,
        index_name=f"test_index_{uuid4().hex[:8]}",
        multipass_indexing=False,
        reduced_dimension=None,
        enable_contextual_rag=False,
        contextual_rag_llm_name=None,
        contextual_rag_llm_provider=None,
        switchover_type=switchover_type,
    )


@pytest.fixture
def cc_pair(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    initialize_file_store: None,  # noqa: ARG001
    full_deployment_setup: None,  # noqa: ARG001
) -> Generator[ConnectorCredentialPair, None, None]:
    pair = make_cc_pair(db_session)
    try:
        yield pair
    finally:
        cleanup_cc_pair(db_session, pair)


@pytest.fixture
def attempt_metadata(cc_pair: ConnectorCredentialPair) -> IndexAttemptMetadata:
    return IndexAttemptMetadata(
        connector_id=cc_pair.connector_id,
        credential_id=cc_pair.credential_id,
        attempt_id=None,
        request_id="test-request",
    )


class TestInstantIndexSwap:
    """`SwitchoverType.INSTANT` wipes all docs for every cc_pair as part of
    the swap. The associated raw files must be reaped too."""

    def test_instant_swap_deletes_docs_and_files(
        self,
        db_session: Session,
        attempt_metadata: IndexAttemptMetadata,
    ) -> None:
        file_id_a = stage_file(content=b"alpha")
        file_id_b = stage_file(content=b"beta")
        doc_a = make_doc(f"doc-{uuid4().hex[:8]}", file_id=file_id_a)
        doc_b = make_doc(f"doc-{uuid4().hex[:8]}", file_id=file_id_b)

        index_doc_batch_prepare(
            documents=[doc_a, doc_b],
            index_attempt_metadata=attempt_metadata,
            db_session=db_session,
            ignore_time_skip=True,
        )
        db_session.commit()

        # Sanity: docs and files exist before the swap.
        assert get_doc_row(db_session, doc_a.id) is not None
        assert get_doc_row(db_session, doc_b.id) is not None
        assert get_filerecord(db_session, file_id_a) is not None
        assert get_filerecord(db_session, file_id_b) is not None

        # Stage a FUTURE search settings with INSTANT switchover. The next
        # `check_and_perform_index_swap` call will see this and trigger the
        # bulk-delete path on every cc_pair.
        create_search_settings(
            search_settings=_make_saved_search_settings(
                switchover_type=SwitchoverType.INSTANT
            ),
            db_session=db_session,
            status=IndexModelStatus.FUTURE,
        )

        with patch("onyx.db.swap_index.get_default_document_index"):
            old_settings = check_and_perform_index_swap(db_session)

        assert old_settings is not None, "INSTANT swap should have executed"

        assert get_doc_row(db_session, doc_a.id) is None
        assert get_doc_row(db_session, doc_b.id) is None

        # Files are gone — the workflow's bulk-delete path correctly
        # propagated through to file cleanup.
        assert get_filerecord(db_session, file_id_a) is None
        assert get_filerecord(db_session, file_id_b) is None

    def test_instant_swap_with_mixed_docs_does_not_break(
        self,
        db_session: Session,
        attempt_metadata: IndexAttemptMetadata,
    ) -> None:
        """A mix of docs with and without file_ids must all be swept up
        without errors during the swap."""
        file_id = stage_file()
        doc_with = make_doc(f"doc-{uuid4().hex[:8]}", file_id=file_id)
        doc_without = make_doc(f"doc-{uuid4().hex[:8]}", file_id=None)

        index_doc_batch_prepare(
            documents=[doc_with, doc_without],
            index_attempt_metadata=attempt_metadata,
            db_session=db_session,
            ignore_time_skip=True,
        )
        db_session.commit()

        create_search_settings(
            search_settings=_make_saved_search_settings(
                switchover_type=SwitchoverType.INSTANT
            ),
            db_session=db_session,
            status=IndexModelStatus.FUTURE,
        )

        with patch("onyx.db.swap_index.get_default_document_index"):
            old_settings = check_and_perform_index_swap(db_session)

        assert old_settings is not None

        assert get_doc_row(db_session, doc_with.id) is None
        assert get_doc_row(db_session, doc_without.id) is None
        assert get_filerecord(db_session, file_id) is None

    def test_instant_swap_waits_for_a_batch_that_holds_its_documents(
        self,
        db_session: Session,
        attempt_metadata: IndexAttemptMetadata,
    ) -> None:
        """A FUTURE batch holds its document rows and then takes a share lock on
        the FUTURE settings. A swap that waits to delete those documents must not
        hold a lock that the batch's share lock waits for."""
        doc = make_doc(f"doc-{uuid4().hex[:8]}", file_id=None)
        index_doc_batch_prepare(
            documents=[doc],
            index_attempt_metadata=attempt_metadata,
            db_session=db_session,
            ignore_time_skip=True,
        )
        db_session.commit()
        create_search_settings(
            search_settings=_make_saved_search_settings(
                switchover_type=SwitchoverType.INSTANT
            ),
            db_session=db_session,
            status=IndexModelStatus.FUTURE,
        )
        future = get_secondary_search_settings(db_session)
        assert future is not None
        future_id = future.id

        def swap_in_own_session() -> bool:
            with get_session_with_current_tenant() as session:
                return check_and_perform_index_swap(session) is not None

        with patch("onyx.db.swap_index.get_default_document_index"):
            db_session.execute(
                select(DbDocument.id).where(DbDocument.id == doc.id).with_for_update()
            )
            swap = run_in_background(swap_in_own_session)
            wait_for_lock_waiter(db_session)
            assert lock_search_settings_for_share(db_session, future_id) is not None
            db_session.commit()
            assert wait_on_background(swap) is True

        assert get_doc_row(db_session, doc.id) is None
