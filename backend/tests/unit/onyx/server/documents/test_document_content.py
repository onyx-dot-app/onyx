"""GET /document/content reads only the chunks it needs, in index order."""

from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest

from onyx.configs.constants import DocumentSource
from onyx.context.search.models import IndexFilters, InferenceChunk
from onyx.db.models import User
from onyx.document_index.interfaces import DocumentSectionRequest
from onyx.error_handling.exceptions import OnyxError
from onyx.server.documents.document import get_document_content

_MODULE = "onyx.server.documents.document"


def _chunk(index: int) -> InferenceChunk:
    return InferenceChunk(
        document_id="doc",
        chunk_id=index,
        content=f"chunk-{index:04d}",
        source_type=DocumentSource.FILE,
        semantic_identifier="Doc",
        title="Doc",
        boost=1,
        score=None,
        hidden=False,
        metadata={},
        match_highlights=[],
        doc_summary="",
        chunk_context="",
        updated_at=None,
        image_file_id=None,
        source_links={0: "https://example.com/doc"},
        section_continuation=False,
        blurb="",
    )


class _FakeIndex:
    """A document with `chunk_count` chunks that records each requested range."""

    def __init__(self, chunk_count: int) -> None:
        self.chunk_count = chunk_count
        self.requested: list[tuple[int, int]] = []

    def id_based_retrieval(
        self,
        chunk_requests: list[DocumentSectionRequest],
        filters: IndexFilters,  # noqa: ARG002
        batch_retrieval: bool = False,  # noqa: ARG002
    ) -> list[InferenceChunk]:
        (request,) = chunk_requests
        low = request.min_chunk_ind or 0
        high = request.max_chunk_ind
        if high is None:
            high = self.chunk_count - 1
        self.requested.append((low, high))
        # Unsorted, like the index.
        return [
            _chunk(i) for i in reversed(range(low, min(high, self.chunk_count - 1) + 1))
        ]


@contextmanager
def _index(chunk_count: int) -> Iterator[_FakeIndex]:
    index = _FakeIndex(chunk_count)
    with (
        patch(f"{_MODULE}.get_current_search_settings"),
        patch(f"{_MODULE}.get_default_document_index", return_value=index),
        patch(f"{_MODULE}._user_index_filters"),
        patch(f"{_MODULE}.censor_chunks_for_user", side_effect=lambda c, _u: c),
        patch(f"{_MODULE}.emit_audit_event"),
    ):
        yield index


def _read(max_chars: int) -> tuple[str, bool]:
    result = get_document_content(
        document_id="doc",
        max_chars=max_chars,
        user=MagicMock(spec=User),
        db_session=MagicMock(),
    )
    return result.content, result.truncated


def test_short_read_of_a_long_document_fetches_one_range() -> None:
    with _index(5_000) as index:
        content, truncated = _read(max_chars=20)

    assert content == "chunk-0000\nchunk-000"
    assert truncated is True
    # The first range holds enough text, so no other chunk is fetched.
    assert len(index.requested) == 1
    low, high = index.requested[0]
    assert low == 0 and high < 100


def test_read_stops_at_the_end_of_the_document() -> None:
    with _index(40) as index:
        content, truncated = _read(max_chars=100_000)

    assert content.split("\n") == [f"chunk-{i:04d}" for i in range(40)]
    assert truncated is False
    assert index.requested[0][0] == 0
    assert len(index.requested) == 2


def test_unknown_document_is_not_found() -> None:
    with _index(0), pytest.raises(OnyxError):
        _read(max_chars=100)
