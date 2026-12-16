"""OPENSEARCH_INDEX_PREFIX starts every index name and search pipeline ID that
Onyx sends to the cluster, and Onyx code sees the names without it."""

from collections.abc import Iterator
from unittest.mock import MagicMock

import pytest

from onyx.document_index.opensearch import client as client_module
from onyx.document_index.opensearch.client import (
    OpenSearchClient,
    OpenSearchIndexClient,
)
from onyx.document_index.opensearch.constants import OpenSearchSearchType

PREFIX = "data-feature-x-"


@pytest.fixture
def raw_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[MagicMock]:
    monkeypatch.setattr(client_module, "OPENSEARCH_INDEX_PREFIX", PREFIX)
    raw = MagicMock()
    monkeypatch.setattr(client_module, "OpenSearch", MagicMock(return_value=raw))
    yield raw


def test_index_client_uses_the_prefixed_name(raw_client: MagicMock) -> None:
    client = OpenSearchIndexClient(index_name="danswer_chunk_model")
    raw_client.indices.exists.return_value = True

    assert client.index_exists()

    raw_client.indices.exists.assert_called_once_with(
        index=PREFIX + "danswer_chunk_model"
    )


def test_cluster_health_of_an_index_uses_the_prefixed_name(
    raw_client: MagicMock,
) -> None:
    OpenSearchClient().cluster_health(index="danswer_chunk_model", level="indices")
    OpenSearchClient().cluster_health()

    assert [c.kwargs["index"] for c in raw_client.cluster.health.call_args_list] == [
        PREFIX + "danswer_chunk_model",
        None,
    ]


def test_list_index_names_sees_only_this_prefix_without_it(
    raw_client: MagicMock,
) -> None:
    raw_client.cat.indices.return_value = [
        {"index": PREFIX + "danswer_chunk_b"},
        {"index": PREFIX + "danswer_chunk_a"},
    ]

    names = OpenSearchClient().list_index_names("danswer_chunk*")

    assert names == ["danswer_chunk_a", "danswer_chunk_b"]
    assert raw_client.cat.indices.call_args.kwargs["index"] == (
        PREFIX + "danswer_chunk*"
    )


def test_index_summaries_skip_other_prefixes_and_drop_this_one(
    raw_client: MagicMock,
) -> None:
    raw_client.cat.indices.return_value = [
        {"index": PREFIX + "danswer_chunk_a", "health": "green"},
        {"index": "danswer_chunk_a", "health": "red"},
        {"index": "data-other-danswer_chunk_a", "health": "red"},
    ]

    summaries = OpenSearchClient().get_index_summaries(["danswer_chunk_a"])

    assert summaries == {
        "danswer_chunk_a": {"index": PREFIX + "danswer_chunk_a", "health": "green"}
    }


def test_search_pipelines_use_the_prefixed_id(raw_client: MagicMock) -> None:
    raw_client.search_pipeline.put.return_value = {"acknowledged": True}
    OpenSearchClient().create_search_pipeline("normalization_pipeline", {})
    raw_client.search.return_value = {"hits": {"hits": []}, "took": 1}

    OpenSearchIndexClient(index_name="danswer_chunk_model")._run_search_request(
        body={},
        search_pipeline_id="normalization_pipeline",
        search_type=OpenSearchSearchType.HYBRID,
    )

    assert raw_client.search_pipeline.put.call_args.kwargs["id"] == (
        PREFIX + "normalization_pipeline"
    )
    assert raw_client.search.call_args.kwargs["search_pipeline"] == (
        PREFIX + "normalization_pipeline"
    )


def test_index_listing_sees_only_this_prefix_without_it(
    raw_client: MagicMock,
) -> None:
    raw_client.cat.indices.return_value = [{"index": PREFIX + "danswer_chunk_a"}]

    indices = OpenSearchClient().list_indices_with_info()

    assert [index.name for index in indices] == ["danswer_chunk_a"]
    assert raw_client.cat.indices.call_args.kwargs["index"] == PREFIX + "*"
