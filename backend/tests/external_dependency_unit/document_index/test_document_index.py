"""External dependency tests for the DocumentIndex interface.

These tests assume OpenSearch is running.
"""

import time
import uuid
from collections.abc import Generator, Iterator
from unittest.mock import patch

import pytest

from onyx.access.models import DocumentAccess
from onyx.access.utils import prefix_user_email
from onyx.configs.constants import PUBLIC_DOC_PAT
from onyx.context.search.models import IndexFilters, InferenceChunk
from onyx.db.enums import VectorQuantization
from onyx.document_index.interfaces import (
    DocumentIndex,
    DocumentSectionRequest,
    MetadataUpdateRequest,
    TenantState,
)
from onyx.document_index.opensearch.opensearch_document_index import (
    OpenSearchDocumentIndex,
)
from onyx.indexing.models import DocMetadataAwareIndexChunk
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.document_index.conftest import (
    EMBEDDING_DIM,
    make_chunk,
    make_indexing_metadata,
)


def _retrieve_chunks_with_expected_boost(
    document_index: DocumentIndex,
    document_id: str,
    expected_chunk_count: int,
    expected_boost: int,
    filters: IndexFilters,
    timeout_s: float = 10.0,
    poll_interval_s: float = 0.25,
) -> list[InferenceChunk]:
    """Polls id_based_retrieval until the retrieved chunks match the expected
    count and boost, or the timeout is reached.

    OpenSearch is eventually consistent after updates (~1s refresh interval).
    Polling avoids relying on a fixed sleep that races the refresh window.
    """
    deadline = time.time() + timeout_s
    retrieved: list[InferenceChunk] = []
    while time.time() < deadline:
        retrieved = document_index.id_based_retrieval(
            chunk_requests=[DocumentSectionRequest(document_id=document_id)],
            filters=filters,
        )
        if len(retrieved) == expected_chunk_count and all(
            chunk.boost == expected_boost for chunk in retrieved
        ):
            return retrieved
        time.sleep(poll_interval_s)
    actual_boosts = [chunk.boost for chunk in retrieved]
    pytest.fail(
        f"Timed out after {timeout_s}s waiting for document {document_id!r}: "
        f"expected {expected_chunk_count} chunk(s) with boost={expected_boost}, "
        f"got {len(retrieved)} chunk(s) with boosts={actual_boosts}."
    )


# ------------------------------------------------------------------------------
# Fixtures
# ------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def opensearch_document_index(
    opensearch_index: OpenSearchDocumentIndex,  # noqa: ARG001 — ensures index exists
    test_index_name: str,
) -> Generator[OpenSearchDocumentIndex, None, None]:
    yield OpenSearchDocumentIndex(
        tenant_state=TenantState(
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE, multitenant=False
        ),
        index_name=test_index_name,
        embedding_dim=EMBEDDING_DIM,
        vector_quantization=VectorQuantization.NONE,
    )


@pytest.fixture(scope="module")
def document_index(
    opensearch_document_index: OpenSearchDocumentIndex,
) -> Generator[DocumentIndex, None, None]:
    yield opensearch_document_index


# ------------------------------------------------------------------------------
# Tests
# ------------------------------------------------------------------------------


class TestDocumentIndex:
    """
    Tests the DocumentIndex interface against a real OpenSearch.
    """

    def test_index_single_new_doc(
        self,
        document_index: DocumentIndex,
        tenant_context: None,  # noqa: ARG002
    ) -> None:
        """
        Tests that indexing a single new document returns one record with
        already_existed=False.
        """
        # Precondition.
        doc_id = f"test_single_new_{uuid.uuid4().hex[:8]}"
        chunk = make_chunk(doc_id)
        metadata = make_indexing_metadata([doc_id], old_counts=[0], new_counts=[1])

        # Under test.
        results = document_index.index(chunks=[chunk], indexing_metadata=metadata)

        # Postcondition.
        assert len(results) == 1
        assert results[0].document_id == doc_id
        assert results[0].already_existed is False

    def test_index_existing_doc_already_existed_true(
        self,
        document_index: DocumentIndex,
        tenant_context: None,  # noqa: ARG002
    ) -> None:
        """
        Tests that re-indexing a doc with previous chunks returns
        already_existed=True.
        """
        # Precondition.
        doc_id = f"test_existing_{uuid.uuid4().hex[:8]}"
        chunk = make_chunk(doc_id)

        # First index — brand new document.
        metadata_first = make_indexing_metadata(
            [doc_id], old_counts=[0], new_counts=[1]
        )
        document_index.index(chunks=[chunk], indexing_metadata=metadata_first)

        # Allow OpenSearch refresh interval to settle.
        time.sleep(1)

        # Re-index — old_chunk_cnt=1 signals the document already existed.
        metadata_second = make_indexing_metadata(
            [doc_id], old_counts=[1], new_counts=[1]
        )

        # Under test.
        results = document_index.index(
            chunks=[chunk], indexing_metadata=metadata_second
        )

        # Postcondition.
        assert len(results) == 1
        assert results[0].already_existed is True

    def test_index_multiple_docs(
        self,
        document_index: DocumentIndex,
        tenant_context: None,  # noqa: ARG002
    ) -> None:
        """
        Tests that indexing multiple documents returns one record per unique
        document.
        """
        # Precondition.
        doc1 = f"test_multi_1_{uuid.uuid4().hex[:8]}"
        doc2 = f"test_multi_2_{uuid.uuid4().hex[:8]}"
        chunks = [
            make_chunk(doc1, chunk_id=0),
            make_chunk(doc1, chunk_id=1),
            make_chunk(doc2, chunk_id=0),
        ]
        metadata = make_indexing_metadata(
            [doc1, doc2], old_counts=[0, 0], new_counts=[2, 1]
        )

        # Under test.
        results = document_index.index(chunks=chunks, indexing_metadata=metadata)

        # Postcondition.
        result_map = {r.document_id: r.already_existed for r in results}
        assert len(result_map) == 2
        assert result_map[doc1] is False
        assert result_map[doc2] is False

    def test_index_deduplicates_doc_ids_in_results(
        self,
        document_index: DocumentIndex,
        tenant_context: None,  # noqa: ARG002
    ) -> None:
        """
        Tests that multiple chunks from the same document produce only one
        DocumentInsertionRecord.
        """
        # Precondition.
        doc_id = f"test_dedup_{uuid.uuid4().hex[:8]}"
        chunks = [make_chunk(doc_id, chunk_id=i) for i in range(5)]
        metadata = make_indexing_metadata([doc_id], old_counts=[0], new_counts=[5])

        # Under test.
        results = document_index.index(chunks=chunks, indexing_metadata=metadata)

        # Postcondition.
        assert len(results) == 1
        assert results[0].document_id == doc_id

    def test_index_mixed_new_and_existing_docs(
        self,
        document_index: DocumentIndex,
        tenant_context: None,  # noqa: ARG002
    ) -> None:
        """
        Tests that a batch with both new and existing documents returns the
        correct already_existed flag for each.
        """
        # Precondition.
        existing_doc = f"test_mixed_exist_{uuid.uuid4().hex[:8]}"
        new_doc = f"test_mixed_new_{uuid.uuid4().hex[:8]}"

        # Pre-index the existing document.
        pre_chunk = make_chunk(existing_doc)
        pre_metadata = make_indexing_metadata(
            [existing_doc], old_counts=[0], new_counts=[1]
        )
        document_index.index(chunks=[pre_chunk], indexing_metadata=pre_metadata)

        # Allow OpenSearch refresh interval to settle.
        time.sleep(1)

        # Now index a batch with the existing doc and a new doc.
        chunks = [
            make_chunk(existing_doc, chunk_id=0),
            make_chunk(new_doc, chunk_id=0),
        ]
        metadata = make_indexing_metadata(
            [existing_doc, new_doc], old_counts=[1, 0], new_counts=[1, 1]
        )

        # Under test.
        results = document_index.index(chunks=chunks, indexing_metadata=metadata)

        # Postcondition.
        result_map = {r.document_id: r.already_existed for r in results}
        assert len(result_map) == 2
        assert result_map[existing_doc] is True
        assert result_map[new_doc] is False

    def test_delete_removes_chunks_written_just_before(
        self,
        opensearch_document_index: OpenSearchDocumentIndex,
        tenant_context: None,  # noqa: ARG002
    ) -> None:
        """
        Tests that a delete right after a write, before the index refreshes on
        its own, still removes the new chunks.
        """
        # Precondition.
        doc_id = f"test_delete_unrefreshed_{uuid.uuid4().hex[:8]}"
        chunks = [make_chunk(doc_id, chunk_id=0), make_chunk(doc_id, chunk_id=1)]
        metadata = make_indexing_metadata([doc_id], old_counts=[0], new_counts=[2])
        opensearch_document_index.index(chunks=chunks, indexing_metadata=metadata)

        # Under test.
        opensearch_document_index.delete(doc_id)

        # Postcondition.
        assert opensearch_document_index.get_documents_with_any_chunk([doc_id]) == set()

    def test_delete_documents_removes_chunks_written_just_before(
        self,
        opensearch_document_index: OpenSearchDocumentIndex,
        tenant_context: None,  # noqa: ARG002
    ) -> None:
        """
        Tests that a batch delete right after a write, before the index
        refreshes on its own, still removes the new chunks.
        """
        # Precondition.
        doc_id = f"test_delete_documents_unrefreshed_{uuid.uuid4().hex[:8]}"
        chunks = [make_chunk(doc_id, chunk_id=0), make_chunk(doc_id, chunk_id=1)]
        metadata = make_indexing_metadata([doc_id], old_counts=[0], new_counts=[2])
        opensearch_document_index.index(chunks=chunks, indexing_metadata=metadata)

        # Under test.
        opensearch_document_index.delete_documents([doc_id])

        # Postcondition.
        assert opensearch_document_index.get_documents_with_any_chunk([doc_id]) == set()

    def test_index_accepts_generator(
        self,
        document_index: DocumentIndex,
        tenant_context: None,  # noqa: ARG002
    ) -> None:
        """
        Tests that index() accepts a generator (any iterable), not just a list.
        """
        # Precondition.
        doc_id = f"test_gen_{uuid.uuid4().hex[:8]}"
        metadata = make_indexing_metadata([doc_id], old_counts=[0], new_counts=[3])

        def chunk_gen(doc_id: str = doc_id) -> Iterator[DocMetadataAwareIndexChunk]:
            for i in range(3):
                yield make_chunk(doc_id, chunk_id=i)

        # Under test.
        results = document_index.index(chunks=chunk_gen(), indexing_metadata=metadata)

        # Postcondition.
        assert len(results) == 1
        assert results[0].document_id == doc_id
        assert results[0].already_existed is False

    def test_mt_cloud_opensearch_index_verification_only_happens_once(
        self,
        tenant_context: None,  # noqa: ARG002
    ) -> None:
        """
        Tests that for multiple instantiations of OpenSearchDocumentIndex,
        verify_and_create_index_if_necessary is only called once given the same
        index name on multi-tenant cloud.
        """
        # Precondition.
        with patch.object(
            OpenSearchDocumentIndex, "verify_and_create_index_if_necessary"
        ) as mock_verify_and_create_index_if_necessary:
            assert mock_verify_and_create_index_if_necessary.call_count == 0

            test_index_name = "test_index_name_for_mt_cloud_index_verification"
            tenant_state = TenantState(
                tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE, multitenant=True
            )
            _ = OpenSearchDocumentIndex(
                tenant_state=tenant_state,
                index_name=test_index_name,
                embedding_dim=EMBEDDING_DIM,
                vector_quantization=VectorQuantization.NONE,
            )
            assert mock_verify_and_create_index_if_necessary.call_count == 1

            # Under test.
            _ = OpenSearchDocumentIndex(
                tenant_state=tenant_state,
                index_name=test_index_name,
                embedding_dim=EMBEDDING_DIM,
                vector_quantization=VectorQuantization.NONE,
            )

            # Postcondition.
            assert mock_verify_and_create_index_if_necessary.call_count == 1

    def test_update_changes_boost_across_multiple_docs_in_single_request(
        self,
        document_index: DocumentIndex,
        tenant_context: None,  # noqa: ARG002
    ) -> None:
        """
        Tests that a single MetadataUpdateRequest covering multiple documents
        (each with multiple chunks) updates the boost on every chunk of every
        doc.
        """
        # Precondition.
        doc1 = f"test_update_boost_multi_1_{uuid.uuid4().hex[:8]}"
        doc2 = f"test_update_boost_multi_2_{uuid.uuid4().hex[:8]}"
        chunks = [
            make_chunk(doc1, chunk_id=0),
            make_chunk(doc1, chunk_id=1),
            make_chunk(doc1, chunk_id=2),
            make_chunk(doc2, chunk_id=0),
            make_chunk(doc2, chunk_id=1),
        ]
        metadata = make_indexing_metadata(
            [doc1, doc2], old_counts=[0, 0], new_counts=[3, 2]
        )
        document_index.index(chunks=chunks, indexing_metadata=metadata)

        # Allow OpenSearch refresh interval to settle.
        time.sleep(1)

        # Under test.
        update_request = MetadataUpdateRequest(
            document_ids=[doc1, doc2],
            doc_id_to_chunk_cnt={doc1: 3, doc2: 2},
            boost=7,
        )
        document_index.update([update_request])

        # Postcondition. Poll until the eventually-consistent indexes
        # reflect the updates rather than racing a fixed sleep against
        # OpenSearch's ~1s refresh window.
        filters = IndexFilters(
            access_control_list=[PUBLIC_DOC_PAT],
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
        )
        retrieved_doc1 = _retrieve_chunks_with_expected_boost(
            document_index=document_index,
            document_id=doc1,
            expected_chunk_count=3,
            expected_boost=7,
            filters=filters,
        )
        retrieved_doc2 = _retrieve_chunks_with_expected_boost(
            document_index=document_index,
            document_id=doc2,
            expected_chunk_count=2,
            expected_boost=7,
            filters=filters,
        )
        assert len(retrieved_doc1) == 3
        assert len(retrieved_doc2) == 2
        for chunk in retrieved_doc1 + retrieved_doc2:
            assert chunk.boost == 7

    def test_update_applies_each_request_independently(
        self,
        document_index: DocumentIndex,
        tenant_context: None,  # noqa: ARG002
    ) -> None:
        """
        Tests that multiple MetadataUpdateRequests in a single update() call
        each apply their own fields to their own documents.
        """
        # Precondition.
        doc1 = f"test_update_indep_1_{uuid.uuid4().hex[:8]}"
        doc2 = f"test_update_indep_2_{uuid.uuid4().hex[:8]}"
        chunks = [
            make_chunk(doc1, chunk_id=0),
            make_chunk(doc1, chunk_id=1),
            make_chunk(doc2, chunk_id=0),
        ]
        metadata = make_indexing_metadata(
            [doc1, doc2], old_counts=[0, 0], new_counts=[2, 1]
        )
        document_index.index(chunks=chunks, indexing_metadata=metadata)

        # Allow OpenSearch refresh interval to settle.
        time.sleep(1)

        # Under test - two separate requests, each updating a different doc.
        req1 = MetadataUpdateRequest(
            document_ids=[doc1],
            doc_id_to_chunk_cnt={doc1: 2},
            boost=3,
        )
        req2 = MetadataUpdateRequest(
            document_ids=[doc2],
            doc_id_to_chunk_cnt={doc2: 1},
            boost=9,
        )
        document_index.update([req1, req2])

        # Postcondition. Poll until the eventually-consistent indexes
        # reflect the updates rather than racing a fixed sleep against
        # OpenSearch's ~1s refresh window.
        filters = IndexFilters(
            access_control_list=[PUBLIC_DOC_PAT],
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
        )
        retrieved_doc1 = _retrieve_chunks_with_expected_boost(
            document_index=document_index,
            document_id=doc1,
            expected_chunk_count=2,
            expected_boost=3,
            filters=filters,
        )
        retrieved_doc2 = _retrieve_chunks_with_expected_boost(
            document_index=document_index,
            document_id=doc2,
            expected_chunk_count=1,
            expected_boost=9,
            filters=filters,
        )
        assert len(retrieved_doc1) == 2
        assert len(retrieved_doc2) == 1
        for chunk in retrieved_doc1:
            assert chunk.boost == 3
        assert retrieved_doc2[0].boost == 9

    def test_update_access_revokes_public(
        self,
        document_index: DocumentIndex,
        tenant_context: None,  # noqa: ARG002
    ) -> None:
        """
        Tests that an access update which makes a public document private
        removes it from public results. The document stays visible to the
        users in its new ACL.
        """
        # Precondition.
        doc_id = f"test_update_revoke_public_{uuid.uuid4().hex[:8]}"
        user_email = "revoke_public_user@example.com"
        chunks = [make_chunk(doc_id, chunk_id=0), make_chunk(doc_id, chunk_id=1)]
        metadata = make_indexing_metadata([doc_id], old_counts=[0], new_counts=[2])
        document_index.index(chunks=chunks, indexing_metadata=metadata)

        public_filters = IndexFilters(
            access_control_list=[PUBLIC_DOC_PAT],
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
        )
        _retrieve_chunks_with_expected_boost(
            document_index=document_index,
            document_id=doc_id,
            expected_chunk_count=2,
            expected_boost=0,
            filters=public_filters,
        )

        # Under test.
        private_access = DocumentAccess.build(
            user_emails=[user_email],
            user_groups=[],
            external_user_emails=[],
            external_user_group_ids=[],
            is_public=False,
        )
        document_index.update(
            [
                MetadataUpdateRequest(
                    document_ids=[doc_id],
                    doc_id_to_chunk_cnt={doc_id: 2},
                    access=private_access,
                )
            ]
        )

        # Postcondition.
        deadline = time.time() + 10.0
        public_retrieved: list[InferenceChunk] = []
        while time.time() < deadline:
            public_retrieved = document_index.id_based_retrieval(
                chunk_requests=[DocumentSectionRequest(document_id=doc_id)],
                filters=public_filters,
            )
            if not public_retrieved:
                break
            time.sleep(0.25)
        assert public_retrieved == []

        user_retrieved = document_index.id_based_retrieval(
            chunk_requests=[DocumentSectionRequest(document_id=doc_id)],
            filters=IndexFilters(
                access_control_list=[PUBLIC_DOC_PAT, prefix_user_email(user_email)],
                tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
            ),
        )
        assert len(user_retrieved) == 2

    def test_update_with_no_fields_does_not_modify_chunks(
        self,
        document_index: DocumentIndex,
        tenant_context: None,  # noqa: ARG002
    ) -> None:
        """
        Tests that a MetadataUpdateRequest with no update fields specified is a
        no-op and the chunks remain retrievable with their original values.
        """
        # Precondition.
        doc_id = f"test_update_noop_{uuid.uuid4().hex[:8]}"
        chunks = [make_chunk(doc_id, chunk_id=0), make_chunk(doc_id, chunk_id=1)]
        metadata = make_indexing_metadata([doc_id], old_counts=[0], new_counts=[2])
        document_index.index(chunks=chunks, indexing_metadata=metadata)

        # Allow OpenSearch refresh interval to settle.
        time.sleep(1)

        # Under test - no fields set.
        update_request = MetadataUpdateRequest(
            document_ids=[doc_id],
            doc_id_to_chunk_cnt={doc_id: 2},
        )
        document_index.update([update_request])

        # Allow OpenSearch refresh interval to settle.
        time.sleep(1)

        # Postcondition - chunks still retrievable with their default boost.
        filters = IndexFilters(
            access_control_list=[PUBLIC_DOC_PAT],
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
        )
        retrieved = document_index.id_based_retrieval(
            chunk_requests=[DocumentSectionRequest(document_id=doc_id)],
            filters=filters,
        )
        assert len(retrieved) == 2
        for chunk in retrieved:
            assert chunk.boost == 0

    def test_update_skips_doc_with_unknown_chunk_count(
        self,
        document_index: DocumentIndex,
        tenant_context: None,  # noqa: ARG002
    ) -> None:
        """
        Tests that a doc whose chunk count is unknown (the perm-synced-but-not-
        yet-indexed race) is skipped with a warning instead of raising, and that
        other docs in the same request are still updated.
        """
        # Precondition - index one real doc; pair it with a phantom doc whose
        # chunk count is unknown (absent from doc_id_to_chunk_cnt -> -1).
        real_doc = f"test_update_unknown_real_{uuid.uuid4().hex[:8]}"
        phantom_doc = f"test_update_unknown_phantom_{uuid.uuid4().hex[:8]}"
        chunks = [
            make_chunk(real_doc, chunk_id=0),
            make_chunk(real_doc, chunk_id=1),
        ]
        metadata = make_indexing_metadata([real_doc], old_counts=[0], new_counts=[2])
        document_index.index(chunks=chunks, indexing_metadata=metadata)

        # Allow OpenSearch refresh interval to settle.
        time.sleep(1)

        # Under test - phantom_doc has no entry in doc_id_to_chunk_cnt, so
        # its chunk count resolves to -1 (unknown). This must not raise.
        update_request = MetadataUpdateRequest(
            document_ids=[real_doc, phantom_doc],
            doc_id_to_chunk_cnt={real_doc: 2},
            boost=5,
        )
        document_index.update([update_request])

        # Postcondition - the real doc is still updated despite the phantom
        # doc being skipped.
        filters = IndexFilters(
            access_control_list=[PUBLIC_DOC_PAT],
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
        )
        retrieved = _retrieve_chunks_with_expected_boost(
            document_index=document_index,
            document_id=real_doc,
            expected_chunk_count=2,
            expected_boost=5,
            filters=filters,
        )
        assert len(retrieved) == 2
        for chunk in retrieved:
            assert chunk.boost == 5

    def test_update_skips_doc_with_zero_chunk_count(
        self,
        document_index: DocumentIndex,
        tenant_context: None,  # noqa: ARG002
    ) -> None:
        """
        Tests that a doc with a chunk count of 0 (e.g. concurrent delete +
        metadata sync) is skipped with a warning instead of raising, and that
        other docs in the same request are still updated.
        """
        # Precondition - index one real doc; pair it with a phantom doc whose
        # chunk count is explicitly 0.
        real_doc = f"test_update_zero_real_{uuid.uuid4().hex[:8]}"
        phantom_doc = f"test_update_zero_phantom_{uuid.uuid4().hex[:8]}"
        chunks = [
            make_chunk(real_doc, chunk_id=0),
            make_chunk(real_doc, chunk_id=1),
        ]
        metadata = make_indexing_metadata([real_doc], old_counts=[0], new_counts=[2])
        document_index.index(chunks=chunks, indexing_metadata=metadata)

        # Allow OpenSearch refresh interval to settle.
        time.sleep(1)

        # Under test - phantom_doc has a chunk count of 0. This must not
        # raise.
        update_request = MetadataUpdateRequest(
            document_ids=[real_doc, phantom_doc],
            doc_id_to_chunk_cnt={real_doc: 2, phantom_doc: 0},
            boost=6,
        )
        document_index.update([update_request])

        # Postcondition - the real doc is still updated despite the phantom
        # doc being skipped.
        filters = IndexFilters(
            access_control_list=[PUBLIC_DOC_PAT],
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
        )
        retrieved = _retrieve_chunks_with_expected_boost(
            document_index=document_index,
            document_id=real_doc,
            expected_chunk_count=2,
            expected_boost=6,
            filters=filters,
        )
        assert len(retrieved) == 2
        for chunk in retrieved:
            assert chunk.boost == 6

    def test_leading_chunks_retrieval_reads_each_documents_start_in_one_query(
        self,
        opensearch_document_index: OpenSearchDocumentIndex,
        tenant_context: None,  # noqa: ARG002
    ) -> None:
        """
        Tests that leading_chunks_retrieval returns chunks 0 to max_chunk_index
        of every requested document, a long document cannot crowd out a short
        one, and other documents stay out.
        """
        # Precondition.
        long_doc = f"test_leading_chunks_long_{uuid.uuid4().hex[:8]}"
        short_doc = f"test_leading_chunks_short_{uuid.uuid4().hex[:8]}"
        other_doc = f"test_leading_chunks_other_{uuid.uuid4().hex[:8]}"
        chunks = [make_chunk(long_doc, chunk_id=i) for i in range(20)]
        chunks += [make_chunk(short_doc, chunk_id=0), make_chunk(other_doc)]
        metadata = make_indexing_metadata(
            [long_doc, short_doc, other_doc],
            old_counts=[0, 0, 0],
            new_counts=[20, 1, 1],
        )
        opensearch_document_index.index(chunks=chunks, indexing_metadata=metadata)
        # Make the new chunks searchable now instead of waiting for the refresh.
        opensearch_document_index._client.refresh_index()
        filters = IndexFilters(
            access_control_list=None,
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
            attached_document_ids=[long_doc, short_doc],
        )

        # Under test.
        retrieved = opensearch_document_index.leading_chunks_retrieval(
            filters=filters, max_chunk_index=2
        )

        # Postcondition.
        assert sorted((chunk.document_id, chunk.chunk_id) for chunk in retrieved) == [
            (long_doc, 0),
            (long_doc, 1),
            (long_doc, 2),
            (short_doc, 0),
        ]

    @pytest.mark.parametrize(
        "filters",
        [
            IndexFilters(access_control_list=None),
            IndexFilters(
                access_control_list=None,
                attached_document_ids=["a"],
                hierarchy_node_ids=[7],
            ),
            IndexFilters(
                access_control_list=None,
                attached_document_ids=["a"],
                document_set=["set"],
            ),
        ],
        ids=["no_attached_ids", "with_hierarchy_nodes", "with_document_sets"],
    )
    def test_leading_chunks_retrieval_only_reads_attached_documents(
        self,
        document_index: DocumentIndex,
        filters: IndexFilters,
    ) -> None:
        """
        Tests that a call is refused when attached_document_ids is missing, or
        when another knowledge filter would add documents outside the list.
        """
        with pytest.raises(ValueError):
            document_index.leading_chunks_retrieval(filters=filters, max_chunk_index=2)
