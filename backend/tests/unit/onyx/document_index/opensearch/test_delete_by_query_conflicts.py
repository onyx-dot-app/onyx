"""delete_by_query runs again after version conflicts, within its pass and
max_docs limits."""

from typing import Any
from unittest.mock import MagicMock

import pytest

from onyx.document_index.opensearch.client import (
    _DELETE_BY_QUERY_MAX_PASSES,
    OpenSearchIndexClient,
)


def _client(results: list[dict[str, Any]]) -> OpenSearchIndexClient:
    client = OpenSearchIndexClient.__new__(OpenSearchIndexClient)
    client._index_name = "test_index"
    transport = MagicMock()
    transport.delete_by_query.side_effect = results
    client._client = transport
    return client


def test_raises_after_the_last_pass_still_conflicts() -> None:
    client = _client(
        [{"deleted": 0, "version_conflicts": 1}] * _DELETE_BY_QUERY_MAX_PASSES
    )

    with pytest.raises(RuntimeError, match="version conflicts"):
        client.delete_by_query({"query": {"match_all": {}}})

    assert client._client.delete_by_query.call_count == _DELETE_BY_QUERY_MAX_PASSES


def test_max_docs_is_a_total_across_passes() -> None:
    client = _client(
        [
            {"deleted": 3, "version_conflicts": 2},
            {"deleted": 2, "version_conflicts": 0},
        ]
    )

    assert client.delete_by_query({"query": {"match_all": {}}}, max_docs=5) == 5

    calls = client._client.delete_by_query.call_args_list
    assert [call.kwargs["max_docs"] for call in calls] == [5, 2]
    assert all(call.kwargs["conflicts"] == "proceed" for call in calls)
    client._client.indices.refresh.assert_called_once()


def test_stops_once_max_docs_are_deleted() -> None:
    client = _client([{"deleted": 5, "version_conflicts": 1}])

    assert client.delete_by_query({"query": {"match_all": {}}}, max_docs=5) == 5
    assert client._client.delete_by_query.call_count == 1


def test_last_pass_that_reaches_max_docs_does_not_raise() -> None:
    client = _client(
        [{"deleted": 0, "version_conflicts": 1}] * (_DELETE_BY_QUERY_MAX_PASSES - 1)
        + [{"deleted": 5, "version_conflicts": 1}]
    )

    assert client.delete_by_query({"query": {"match_all": {}}}, max_docs=5) == 5
