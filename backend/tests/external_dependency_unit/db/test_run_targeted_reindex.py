"""External dependency unit tests for the per-cc-pair processor.

The processor `process_targets_for_cc_pair` owns the path between
target rows and the indexing pipeline: instantiate connector → check
Resolver capability → convert targets to ConnectorFailure inputs →
stream Documents → run pipeline once per (cc_pair × search_settings)
synthetic IndexAttempt.

`instantiate_connector` and the pipeline call are mocked here so the
test stays focused on the processor's own decisions (capability gate,
ConnectorFailure rehydration, landed/failed bucketing). The full
end-to-end path lands when the integration test suite covers a real
Drive connector reindex run.
"""

from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.orm import Session

from onyx.background.indexing.run_targeted_reindex import process_targets_for_cc_pair
from onyx.configs.app_configs import INDEX_BATCH_SIZE
from onyx.connectors.interfaces import Resolver
from onyx.connectors.models import (
    ConnectorFailure,
    Document,
    DocumentFailure,
    DocumentSource,
    HierarchyNode,
    TextSection,
)
from onyx.db.enums import IndexingStatus
from onyx.db.index_attempt import create_index_attempt_error
from onyx.db.models import (
    ConnectorCredentialPair,
    DocumentByConnectorCredentialPair,
    IndexAttempt,
    IndexAttemptError,
    TargetedReindexJob,
    TargetedReindexJobTarget,
)
from onyx.db.models import Document as DbDocument
from onyx.db.search_settings import get_current_search_settings
from onyx.db.targeted_reindex import (
    TargetSpec,
    create_targeted_reindex_job,
    resolve_error_ids_to_targets,
    targets_to_connector_failures,
)
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)


@pytest.fixture
def cc_pair(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[ConnectorCredentialPair, None, None]:
    pair = make_cc_pair(db_session)
    try:
        yield pair
    finally:
        db_session.query(TargetedReindexJobTarget).delete(synchronize_session="fetch")
        db_session.query(IndexAttemptError).delete(synchronize_session="fetch")
        db_session.query(IndexAttempt).filter(
            IndexAttempt.connector_credential_pair_id == pair.id
        ).delete(synchronize_session="fetch")
        db_session.query(TargetedReindexJob).delete(synchronize_session="fetch")
        db_session.commit()
        cleanup_cc_pair(db_session, pair)


def _doc(doc_id: str) -> Document:
    return Document(
        id=doc_id,
        sections=[TextSection(text="content for %s" % doc_id, link=None)],
        source=DocumentSource.NOT_APPLICABLE,
        semantic_identifier=doc_id,
        metadata={},
    )


class _StubResolver(Resolver):
    """Minimal Resolver used in tests. Yields whatever the test setup hands it."""

    def __init__(self, yields: list[Document | ConnectorFailure]) -> None:
        self._yields = yields

    def reindex(
        self,
        errors: list[ConnectorFailure],
        include_permissions: bool = False,
    ) -> Generator[Document | ConnectorFailure | HierarchyNode, None, None]:
        del errors, include_permissions
        yield from self._yields

    # Required by BaseConnector but not exercised by the processor.
    def load_credentials(self, credentials: dict[str, Any]) -> dict[str, Any] | None:
        del credentials
        return None

    def validate_connector_settings(self) -> None:
        return None


class _RaisingResolver(_StubResolver):
    """Yields its documents, then fails the way a connector read can."""

    def reindex(
        self,
        errors: list[ConnectorFailure],
        include_permissions: bool = False,
    ) -> Generator[Document | ConnectorFailure | HierarchyNode, None, None]:
        yield from super().reindex(errors, include_permissions)
        raise RuntimeError("Drive went away")


class _SlowResolver(_StubResolver):
    """Yields its first document, reports progress as a long read would, then
    yields the rest. Records how many pipeline batches ran at the report."""

    def __init__(self, yields: list[Document | ConnectorFailure]) -> None:
        super().__init__(yields)
        self.pipeline_calls_at_report: int | None = None
        self.pipeline_calls: list[int] = []

    def reindex(
        self,
        errors: list[ConnectorFailure],
        include_permissions: bool = False,
    ) -> Generator[Document | ConnectorFailure | HierarchyNode, None, None]:
        del errors, include_permissions
        first, *rest = self._yields
        yield first
        self.report_reindex_progress()
        self.pipeline_calls_at_report = len(self.pipeline_calls)
        yield from rest


class _StubBaseConnector:
    """Stand-in for a connector that does NOT implement Resolver, used to
    test the unsupported-source short-circuit."""

    def load_credentials(self, credentials: dict[str, Any]) -> dict[str, Any] | None:
        del credentials
        return None


def _job_with_targets(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,  # noqa: ARG001  # documents test wiring
    targets: list[TargetSpec],
) -> tuple[list[TargetedReindexJobTarget], list[IndexAttempt]]:
    result = create_targeted_reindex_job(
        db_session=db_session, requested_by_user_id=None, targets=targets
    )
    target_rows = (
        db_session.query(TargetedReindexJobTarget)
        .filter(
            TargetedReindexJobTarget.targeted_reindex_job_id
            == result.targeted_reindex_job_id
        )
        .all()
    )
    attempts = (
        db_session.query(IndexAttempt)
        .filter(IndexAttempt.targeted_reindex_job_id == result.targeted_reindex_job_id)
        .all()
    )
    return target_rows, attempts


def test_unsupported_connector_marks_all_targets_failed(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> None:
    target_rows, attempts = _job_with_targets(
        db_session,
        cc_pair,
        [
            TargetSpec(cc_pair_id=cc_pair.id, document_id="d1"),
            TargetSpec(cc_pair_id=cc_pair.id, document_id="d2"),
        ],
    )

    with patch(
        "onyx.background.indexing.run_targeted_reindex.instantiate_connector",
        return_value=_StubBaseConnector(),
    ):
        result = process_targets_for_cc_pair(
            cc_pair_id=cc_pair.id,
            targets=target_rows,
            attempts=attempts,
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
            db_session=db_session,
        )

    assert result.unsupported is True
    assert result.landed_doc_ids == set()
    assert result.failed_doc_ids == {"d1", "d2"}


def test_resolver_yields_all_docs_lands_them_all(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> None:
    target_rows, attempts = _job_with_targets(
        db_session,
        cc_pair,
        [
            TargetSpec(cc_pair_id=cc_pair.id, document_id="d1"),
            TargetSpec(cc_pair_id=cc_pair.id, document_id="d2"),
        ],
    )
    stub = _StubResolver(yields=[_doc("d1"), _doc("d2")])

    fake_pipeline_result = MagicMock(
        failures=[], total_docs=2, new_docs=2, total_chunks=2
    )

    with (
        patch(
            "onyx.background.indexing.run_targeted_reindex.instantiate_connector",
            return_value=stub,
        ),
        patch(
            "onyx.background.indexing.run_targeted_reindex.run_indexing_pipeline",
            return_value=fake_pipeline_result,
        ),
    ):
        result = process_targets_for_cc_pair(
            cc_pair_id=cc_pair.id,
            targets=target_rows,
            attempts=attempts,
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
            db_session=db_session,
        )

    assert result.unsupported is False
    assert result.landed_doc_ids == {"d1", "d2"}
    assert result.failed_doc_ids == set()


def test_connector_failure_yields_route_to_failed_doc_ids(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> None:
    target_rows, attempts = _job_with_targets(
        db_session,
        cc_pair,
        [
            TargetSpec(cc_pair_id=cc_pair.id, document_id="d1"),
            TargetSpec(cc_pair_id=cc_pair.id, document_id="d2"),
        ],
    )
    stub = _StubResolver(
        yields=[
            _doc("d1"),
            ConnectorFailure(
                failed_document=DocumentFailure(document_id="d2"),
                failure_message="still 403",
            ),
        ],
    )
    fake_pipeline_result = MagicMock(
        failures=[], total_docs=1, new_docs=1, total_chunks=1
    )

    with (
        patch(
            "onyx.background.indexing.run_targeted_reindex.instantiate_connector",
            return_value=stub,
        ),
        patch(
            "onyx.background.indexing.run_targeted_reindex.run_indexing_pipeline",
            return_value=fake_pipeline_result,
        ),
    ):
        result = process_targets_for_cc_pair(
            cc_pair_id=cc_pair.id,
            targets=target_rows,
            attempts=attempts,
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
            db_session=db_session,
        )

    assert result.landed_doc_ids == {"d1"}
    assert result.failed_doc_ids == {"d2"}


def test_doc_never_yielded_is_marked_failed(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> None:
    """If the connector silently drops a doc (yields neither Document
    nor ConnectorFailure for it), the processor must still treat it as
    failed so still_failing_count reflects reality."""
    target_rows, attempts = _job_with_targets(
        db_session,
        cc_pair,
        [
            TargetSpec(cc_pair_id=cc_pair.id, document_id="d1"),
            TargetSpec(cc_pair_id=cc_pair.id, document_id="d2"),
        ],
    )
    # Stub yields only d1.
    stub = _StubResolver(yields=[_doc("d1")])
    fake_pipeline_result = MagicMock(
        failures=[], total_docs=1, new_docs=1, total_chunks=1
    )

    with (
        patch(
            "onyx.background.indexing.run_targeted_reindex.instantiate_connector",
            return_value=stub,
        ),
        patch(
            "onyx.background.indexing.run_targeted_reindex.run_indexing_pipeline",
            return_value=fake_pipeline_result,
        ),
    ):
        result = process_targets_for_cc_pair(
            cc_pair_id=cc_pair.id,
            targets=target_rows,
            attempts=attempts,
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
            db_session=db_session,
        )

    assert result.landed_doc_ids == {"d1"}
    assert result.failed_doc_ids == {"d2"}


def test_targets_to_connector_failures_rehydrates_error_context(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> None:
    settings = get_current_search_settings(db_session)
    parent = IndexAttempt(
        connector_credential_pair_id=cc_pair.id,
        search_settings_id=settings.id,
        from_beginning=False,
        status=IndexingStatus.FAILED,
    )
    db_session.add(parent)
    db_session.commit()
    db_session.refresh(parent)

    err = IndexAttemptError(
        index_attempt_id=parent.id,
        connector_credential_pair_id=cc_pair.id,
        document_id="from-error",
        document_link="https://example/x",
        failure_message="403 forbidden",
        is_resolved=False,
    )
    db_session.add(err)
    db_session.commit()
    db_session.refresh(err)

    derived, _ = resolve_error_ids_to_targets(db_session, [err.id])
    arbitrary = [TargetSpec(cc_pair_id=cc_pair.id, document_id="arbitrary")]
    target_rows, _ = _job_with_targets(db_session, cc_pair, [*derived, *arbitrary])

    failures = targets_to_connector_failures(target_rows, db_session)

    by_doc = {
        f.failed_document.document_id: f
        for f in failures
        if f.failed_document is not None
    }
    # Failure-derived target carries the original error's link + message.
    rehydrated = by_doc["from-error"]
    assert rehydrated.failure_message == "403 forbidden"
    assert (
        rehydrated.failed_document is not None
        and rehydrated.failed_document.document_link == "https://example/x"
    )
    # Arbitrary target gets a synthesized message; no link.
    synth = by_doc["arbitrary"]
    assert "Targeted reindex requested by admin" in synth.failure_message
    assert (
        synth.failed_document is not None
        and synth.failed_document.document_link is None
    )


def test_targets_to_connector_failures_hints_the_stored_readers(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> None:
    """A target the cc-pair owns gets the readers its document row names. A
    document the cc-pair does not link gets none, so a retry cannot read an
    arbitrary file as its readers."""
    readers = ["owner@example.com", "viewer@example.com"]
    db_session.add_all(
        [
            DbDocument(id="owned", semantic_id="", external_user_emails=readers),
            DbDocument(id="owned-no-readers", semantic_id=""),
            DbDocument(id="not-owned", semantic_id="", external_user_emails=readers),
        ]
    )
    db_session.flush()
    db_session.add_all(
        [
            DocumentByConnectorCredentialPair(
                id=doc_id,
                connector_id=cc_pair.connector_id,
                credential_id=cc_pair.credential_id,
                has_been_indexed=False,
            )
            for doc_id in ("owned", "owned-no-readers")
        ]
    )
    db_session.commit()
    doc_ids = ("owned", "owned-no-readers", "not-owned", "no-row")
    try:
        target_rows, _ = _job_with_targets(
            db_session,
            cc_pair,
            [TargetSpec(cc_pair_id=cc_pair.id, document_id=d) for d in doc_ids],
        )

        failures = targets_to_connector_failures(target_rows, db_session)

        hints = {
            f.failed_document.document_id: (
                f.failed_document.in_connector_scope,
                f.failed_document.reader_hints,
            )
            for f in failures
            if f.failed_document is not None
        }
        assert hints == {
            "owned": (True, readers),
            "owned-no-readers": (True, None),
            "not-owned": (False, None),
            "no-row": (False, None),
        }
    finally:
        db_session.query(DocumentByConnectorCredentialPair).filter(
            DocumentByConnectorCredentialPair.id.in_(doc_ids)
        ).delete(synchronize_session="fetch")
        db_session.query(DbDocument).filter(DbDocument.id.in_(doc_ids)).delete(
            synchronize_session="fetch"
        )
        db_session.commit()


def test_only_normal_run_errors_put_a_target_in_scope(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> None:
    """An error from a normal run of the cc-pair proves the connector found the
    document. An error a targeted reindex left does not: a retry can name any
    document id, so it would let a later retry read any file as any user."""
    settings = get_current_search_settings(db_session)
    normal = IndexAttempt(
        connector_credential_pair_id=cc_pair.id,
        search_settings_id=settings.id,
        from_beginning=False,
        status=IndexingStatus.FAILED,
    )
    db_session.add(normal)
    db_session.commit()
    db_session.add(
        IndexAttemptError(
            index_attempt_id=normal.id,
            connector_credential_pair_id=cc_pair.id,
            document_id="listed",
            failure_message="conversion failed",
        )
    )
    db_session.commit()
    _, earlier_retry = _job_with_targets(
        db_session,
        cc_pair,
        [TargetSpec(cc_pair_id=cc_pair.id, document_id="typed-in")],
    )
    db_session.add(
        IndexAttemptError(
            index_attempt_id=earlier_retry[0].id,
            connector_credential_pair_id=cc_pair.id,
            document_id="typed-in",
            failure_message="404",
        )
    )
    db_session.commit()

    target_rows, _ = _job_with_targets(
        db_session,
        cc_pair,
        [
            TargetSpec(cc_pair_id=cc_pair.id, document_id=doc_id)
            for doc_id in ("listed", "typed-in")
        ],
    )
    failures = targets_to_connector_failures(target_rows, db_session)

    assert {
        f.failed_document.document_id: f.failed_document.in_connector_scope
        for f in failures
        if f.failed_document is not None
    } == {"listed": True, "typed-in": False}


def test_targets_to_connector_failures_hints_the_error_readers_first(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> None:
    """The readers a failure recorded come first, then the stored ones."""
    settings = get_current_search_settings(db_session)
    parent = IndexAttempt(
        connector_credential_pair_id=cc_pair.id,
        search_settings_id=settings.id,
        from_beginning=False,
        status=IndexingStatus.FAILED,
    )
    db_session.add(parent)
    db_session.commit()
    error_id = create_index_attempt_error(
        parent.id,
        cc_pair.id,
        ConnectorFailure(
            failed_document=DocumentFailure(
                document_id="hinted",
                reader_hints=["lister@example.com", "viewer@example.com"],
            ),
            failure_message="download failed",
        ),
        db_session,
    )
    db_session.add(
        DbDocument(
            id="hinted",
            semantic_id="",
            external_user_emails=["viewer@example.com", "owner@example.com"],
        )
    )
    db_session.commit()
    try:
        derived, _ = resolve_error_ids_to_targets(db_session, [error_id])
        target_rows, _ = _job_with_targets(db_session, cc_pair, derived)

        hinted = targets_to_connector_failures(target_rows, db_session)
        unhinted = targets_to_connector_failures(
            target_rows, db_session, with_reader_hints=False
        )

        assert [
            f.failed_document.reader_hints for f in hinted if f.failed_document
        ] == [["lister@example.com", "viewer@example.com", "owner@example.com"]]
        # A failure filed from these keeps the saved readers.
        assert [
            f.failed_document.reader_hints for f in unhinted if f.failed_document
        ] == [["lister@example.com", "viewer@example.com"]]
    finally:
        db_session.query(DbDocument).filter(DbDocument.id == "hinted").delete(
            synchronize_session="fetch"
        )
        db_session.commit()


def test_documents_before_a_connector_error_still_land(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> None:
    """Documents are indexed as the connector yields them, so a connector that
    raises partway keeps what it already returned."""
    target_rows, attempts = _job_with_targets(
        db_session,
        cc_pair,
        [
            TargetSpec(cc_pair_id=cc_pair.id, document_id="d1"),
            TargetSpec(cc_pair_id=cc_pair.id, document_id="d2"),
        ],
    )
    stub = _RaisingResolver(yields=[_doc("d1")])
    indexed: list[list[str]] = []

    def pipeline(**kwargs: Any) -> MagicMock:
        indexed.append([d.id for d in kwargs["document_batch"]])
        return MagicMock(failures=[], total_docs=1, new_docs=1, total_chunks=1)

    with (
        patch(
            "onyx.background.indexing.run_targeted_reindex.instantiate_connector",
            return_value=stub,
        ),
        patch(
            "onyx.background.indexing.run_targeted_reindex.run_indexing_pipeline",
            side_effect=pipeline,
        ),
    ):
        result = process_targets_for_cc_pair(
            cc_pair_id=cc_pair.id,
            targets=target_rows,
            attempts=attempts,
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
            db_session=db_session,
        )

    assert indexed == [["d1"]] * len(attempts)
    assert result.landed_doc_ids == {"d1"}
    assert result.failed_doc_ids == {"d2"}
    assert "Drive went away" in result.failures["d2"].failure_message


def _patched_run(
    stub: Resolver,
    pipeline: Any,
    target_rows: list[TargetedReindexJobTarget],
    attempts: list[IndexAttempt],
    cc_pair: ConnectorCredentialPair,
    db_session: Session,
) -> None:
    with (
        patch(
            "onyx.background.indexing.run_targeted_reindex.instantiate_connector",
            return_value=stub,
        ),
        patch(
            "onyx.background.indexing.run_targeted_reindex.run_indexing_pipeline",
            side_effect=pipeline,
        ),
    ):
        process_targets_for_cc_pair(
            cc_pair_id=cc_pair.id,
            targets=target_rows,
            attempts=attempts,
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
            db_session=db_session,
        )


def test_a_connector_error_before_any_document_fails_the_pair(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> None:
    """Nothing to keep, so the pair fails with the full trace."""
    target_rows, attempts = _job_with_targets(
        db_session, cc_pair, [TargetSpec(cc_pair_id=cc_pair.id, document_id="d1")]
    )

    with pytest.raises(RuntimeError, match="Drive went away"):
        _patched_run(
            _RaisingResolver(yields=[]),
            None,
            target_rows,
            attempts,
            cc_pair,
            db_session,
        )


def test_a_pipeline_error_is_not_taken_for_a_connector_error(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> None:
    """A full batch fails to index while the connector still reads. The error
    raises: it is not recorded as the connector's, and the batch is not
    indexed again."""
    target_rows, attempts = _job_with_targets(
        db_session, cc_pair, [TargetSpec(cc_pair_id=cc_pair.id, document_id="d0")]
    )
    docs = [_doc(f"d{i}") for i in range(INDEX_BATCH_SIZE)]
    calls: list[int] = []

    def pipeline(**kwargs: Any) -> MagicMock:
        calls.append(len(kwargs["document_batch"]))
        if len(calls) == 1:
            raise RuntimeError("index write failed")
        return MagicMock(failures=[], total_docs=1, new_docs=1, total_chunks=1)

    with pytest.raises(RuntimeError, match="index write failed"):
        _patched_run(
            _StubResolver(yields=list(docs)),
            pipeline,
            target_rows,
            attempts,
            cc_pair,
            db_session,
        )
    assert calls == [INDEX_BATCH_SIZE]


def test_progress_indexes_the_documents_found_so_far(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> None:
    """A connector that reads for a long time reports progress. The documents
    it yielded before land then, not when it finishes, so a job that fails
    later keeps them."""
    target_rows, attempts = _job_with_targets(
        db_session,
        cc_pair,
        [
            TargetSpec(cc_pair_id=cc_pair.id, document_id="d1"),
            TargetSpec(cc_pair_id=cc_pair.id, document_id="d2"),
        ],
    )
    stub = _SlowResolver(yields=[_doc("d1"), _doc("d2")])

    def pipeline(**kwargs: Any) -> MagicMock:
        stub.pipeline_calls.append(len(kwargs["document_batch"]))
        return MagicMock(failures=[], total_docs=1, new_docs=1, total_chunks=1)

    _patched_run(stub, pipeline, target_rows, attempts, cc_pair, db_session)

    assert stub.pipeline_calls_at_report == len(attempts)
    assert stub.pipeline_calls == [1] * (2 * len(attempts))


def test_progress_with_nothing_found_records_progress(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> None:
    """With no document waiting, a progress report stamps the attempts, so the
    stale-job validator sees the pair as alive."""
    target_rows, attempts = _job_with_targets(
        db_session, cc_pair, [TargetSpec(cc_pair_id=cc_pair.id, document_id="d1")]
    )
    failure = ConnectorFailure(
        failed_document=DocumentFailure(document_id="d1"),
        failure_message="still unreadable",
    )
    stub = _SlowResolver(yields=[failure])

    _patched_run(stub, None, target_rows, attempts, cc_pair, db_session)

    db_session.expire_all()
    for attempt in attempts:
        refreshed = db_session.get(IndexAttempt, attempt.id)
        assert refreshed is not None
        assert refreshed.last_progress_time is not None


def test_a_pipeline_error_during_progress_fails_the_pair(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> None:
    """The error of a batch indexed during a progress report is a pipeline
    error. It must not be taken for the connector's."""
    target_rows, attempts = _job_with_targets(
        db_session,
        cc_pair,
        [
            TargetSpec(cc_pair_id=cc_pair.id, document_id="d1"),
            TargetSpec(cc_pair_id=cc_pair.id, document_id="d2"),
        ],
    )
    stub = _SlowResolver(yields=[_doc("d1"), _doc("d2")])

    def pipeline(**kwargs: Any) -> MagicMock:
        stub.pipeline_calls.append(len(kwargs["document_batch"]))
        if len(stub.pipeline_calls) == 1:
            raise RuntimeError("index write failed")
        return MagicMock(failures=[], total_docs=1, new_docs=1, total_chunks=1)

    # Only the progress report's batch fails, so only that error can fail
    # the pair.
    with pytest.raises(RuntimeError, match="index write failed"):
        _patched_run(stub, pipeline, target_rows, attempts, cc_pair, db_session)
