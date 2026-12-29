"""Unit tests for the missing-doc (404) conversion paths.

Pure-Python seams:
- `OpenSearchDocumentIndex.update` sends one bulk update and reports only the docs
  that were actually missing (chunk -> doc mapping).
- `OpenSearchIndexPair.update` lets PRESENT (primary) write, then converts a
  secondary `OpenSearchDocumentMissingError` into a typed
  `SecondaryIndexDocumentMissingError` carrying those doc ids.
- With `primary_backfill_in_progress` (INSTANT reindex-port post-swap), the pair
  also surfaces a doc missing from the *primary* as that same typed signal, so the
  caller defers instead of clearing needs_sync and letting the create-only port
  reinstall a stale ACL.
The underlying 404/409 behavior is covered for real against a live cluster in
tests/external_dependency_unit/opensearch/test_opensearch_client.py.
"""

from unittest.mock import MagicMock, patch

import pytest

from onyx.document_index.interfaces import (
    DocumentUpdateFailedError,
    MetadataUpdateRequest,
    SecondaryIndexDocumentMissingError,
    TenantState,
)
from onyx.document_index.opensearch import opensearch_document_index as index_module
from onyx.document_index.opensearch.client import (
    OpenSearchDocumentMissingError,
    OpenSearchUpdateError,
)
from onyx.document_index.opensearch.opensearch_document_index import (
    OpenSearchDocumentIndex,
    OpenSearchIndexPair,
)
from onyx.document_index.opensearch.schema import get_opensearch_doc_chunk_id
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA


def _make_pair(
    secondary: object, primary_backfill_in_progress: bool = False
) -> tuple[OpenSearchIndexPair, MagicMock]:
    """Returns the pair plus the primary mock (asserting through the typed
    `_primary` attribute would confuse the type checker)."""
    pair = OpenSearchIndexPair.__new__(OpenSearchIndexPair)
    primary = MagicMock()
    pair._primary = primary
    pair._secondary = secondary
    pair._primary_backfill_in_progress = primary_backfill_in_progress
    return pair, primary


def _update_request(doc_id: str = "doc-1") -> MetadataUpdateRequest:
    return MetadataUpdateRequest(
        document_ids=[doc_id], doc_id_to_chunk_cnt={doc_id: 1}, boost=1
    )


def _make_index() -> tuple[OpenSearchDocumentIndex, TenantState, MagicMock]:
    """Returns the index, its tenant state, and the client mock (asserting
    through the typed `_client` attribute would confuse the type checker)."""
    ts = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
    idx = OpenSearchDocumentIndex.__new__(OpenSearchDocumentIndex)
    client = MagicMock()
    idx._client = client
    idx._tenant_state = ts
    idx._index_name = "test-index"
    return idx, ts, client


def test_update_sends_one_bulk_and_names_the_missing_documents() -> None:
    idx, ts, client = _make_index()
    missing_chunk = get_opensearch_doc_chunk_id(
        tenant_state=ts, document_id="doc-missing", chunk_index=0
    )
    client.bulk_update_documents.side_effect = OpenSearchDocumentMissingError(
        [missing_chunk]
    )

    with pytest.raises(OpenSearchDocumentMissingError) as exc:
        idx.update(
            [_update_request("doc-missing"), _update_request("doc-present")],
            surface_document_missing=True,
        )

    assert exc.value.missing_document_ids == ["doc-missing"]
    assert exc.value.missing_chunk_ids == [missing_chunk]
    client.bulk_update_documents.assert_called_once()
    assert len(client.bulk_update_documents.call_args.args[0]) == 2


@pytest.mark.parametrize("missing", [False, True])
def test_a_shared_chunk_id_names_every_document_that_has_it(missing: bool) -> None:
    """Chunk ids drop some characters, so "a/b" and "ab" write the same chunk. A
    document left out here would be stamped as synced with its old access."""
    idx, ts, client = _make_index()
    chunk_id, other_chunk_id = (
        get_opensearch_doc_chunk_id(tenant_state=ts, document_id=doc_id, chunk_index=0)
        for doc_id in ("a/b", "ab")
    )
    assert chunk_id == other_chunk_id
    client.bulk_update_documents.side_effect = (
        OpenSearchDocumentMissingError([chunk_id])
        if missing
        else OpenSearchUpdateError("boom", failed_chunk_ids=[chunk_id])
    )
    requests = [
        _update_request("a/b").model_copy(update={"hidden": True}),
        _update_request("ab").model_copy(update={"boost": 2}),
        _update_request("other"),
    ]

    if missing:
        with pytest.raises(OpenSearchDocumentMissingError) as missing_exc:
            idx.update(requests, surface_document_missing=True)
        assert missing_exc.value.missing_document_ids == ["a/b", "ab"]
    else:
        with pytest.raises(DocumentUpdateFailedError) as failed_exc:
            idx.update(requests)
        assert failed_exc.value.failed_document_ids == ["a/b", "ab"]
    # One write for the shared chunk, so a retry cannot change which one is last.
    sent = client.bulk_update_documents.call_args.args[0]
    assert len(sent) == 2
    assert dict(sent)[chunk_id] == {"global_boost": 2, "hidden": True}


def test_update_holds_a_bounded_number_of_chunks_at_one_time() -> None:
    """Connector cleanup passes up to 500 documents of any length. Errors of one
    group do not stop the next group, and all of them are reported."""
    idx, ts, client = _make_index()

    def _chunk_id(doc_id: str) -> str:
        return get_opensearch_doc_chunk_id(
            tenant_state=ts, document_id=doc_id, chunk_index=0
        )

    client.bulk_update_documents.side_effect = [
        OpenSearchUpdateError("boom", failed_chunk_ids=[_chunk_id("doc-1")]),
        OpenSearchDocumentMissingError([_chunk_id("doc-long")]),
        None,
    ]
    requests = [
        MetadataUpdateRequest(
            document_ids=[doc_id], doc_id_to_chunk_cnt={doc_id: chunks}, boost=1
        )
        for doc_id, chunks in (
            ("doc-1", 4),
            ("doc-2", 6),
            ("doc-long", 25),
            ("doc-3", 1),
            ("doc-unknown", -1),
        )
    ]

    with (
        patch.object(index_module, "_MAX_CHUNKS_PER_UPDATE_GROUP", 10),
        pytest.raises(DocumentUpdateFailedError) as exc,
    ):
        idx.update(requests, surface_document_missing=True)

    calls = client.bulk_update_documents.call_args_list
    assert [len(call.args[0]) for call in calls] == [10, 25, 1]
    assert exc.value.failed_document_ids == ["doc-1"]
    assert exc.value.missing_document_ids == ["doc-long"]


def test_pair_reports_failed_and_missing_documents_of_both_indices() -> None:
    """A document that fails in PRESENT must not stop the FUTURE write of the
    others, and a failed document is not also reported as missing."""
    secondary = MagicMock()
    secondary.update.side_effect = OpenSearchDocumentMissingError(
        ["chunk-1", "chunk-2"], ["doc-failed", "doc-missing"]
    )
    pair, primary = _make_pair(secondary)
    primary.update.side_effect = DocumentUpdateFailedError(["doc-failed"], [])

    with pytest.raises(DocumentUpdateFailedError) as exc:
        pair.update([_update_request("doc-failed"), _update_request("doc-missing")])

    assert exc.value.failed_document_ids == ["doc-failed"]
    assert exc.value.missing_document_ids == ["doc-missing"]


def test_pair_converts_secondary_missing_to_typed_signal() -> None:
    secondary = MagicMock()
    secondary.update.side_effect = OpenSearchDocumentMissingError(
        ["chunk-1"], ["doc-1"]
    )
    pair, primary = _make_pair(secondary)

    with pytest.raises(SecondaryIndexDocumentMissingError) as exc:
        pair.update([_update_request()])

    assert exc.value.document_ids == ["doc-1"]
    primary.update.assert_called_once()  # PRESENT written before FUTURE
    assert secondary.update.call_args.kwargs.get("surface_document_missing") is True


def test_pair_propagates_other_secondary_errors() -> None:
    secondary = MagicMock()
    secondary.update.side_effect = OpenSearchUpdateError("boom")
    pair, _primary = _make_pair(secondary)
    with pytest.raises(OpenSearchUpdateError):
        pair.update([_update_request()])


def test_pair_no_secondary_just_primary() -> None:
    pair, primary = _make_pair(None)
    pair.update([_update_request()])
    primary.update.assert_called_once()
    # Not a backfill target: primary write must NOT surface missing docs.
    assert primary.update.call_args.kwargs.get("surface_document_missing") is not True


def test_pair_surfaces_primary_missing_during_instant_backfill() -> None:
    """INSTANT post-swap: the now-live primary is still being backfilled by the port.
    A not-yet-copied doc is missing from primary; the pair must surface it as the same
    typed signal so the caller defers instead of clearing needs_sync (which would let
    the create-only port reinstall a stale ACL)."""
    pair, primary = _make_pair(None, primary_backfill_in_progress=True)
    primary.update.side_effect = OpenSearchDocumentMissingError(["chunk-1"], ["doc-1"])

    with pytest.raises(SecondaryIndexDocumentMissingError) as exc:
        pair.update([_update_request()])

    assert exc.value.document_ids == ["doc-1"]
    assert primary.update.call_args.kwargs.get("surface_document_missing") is True


def test_pair_backfill_flag_off_does_not_surface_primary_missing() -> None:
    """With the backfill flag off, primary writes the legacy way (missing docs are
    silently ignored, no typed signal) — steady-state behavior is unchanged."""
    pair, primary = _make_pair(None, primary_backfill_in_progress=False)
    pair.update([_update_request()])
    primary.update.assert_called_once()
    assert primary.update.call_args.kwargs.get("surface_document_missing") is not True
