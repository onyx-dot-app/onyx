"""The page search URL keeps the CQL query that the admin typed."""

from urllib.parse import parse_qs, urlparse

import pytest

from onyx.connectors.confluence.connector import build_page_retrieval_url


@pytest.mark.parametrize(
    "cql",
    [
        'type=page and text ~ "R&D"',
        'type=page and title ~ "C++"',
        'type=page and title ~ "#1"',
        "type=page and space='KB'",
    ],
)
def test_page_retrieval_url_keeps_the_cql(cql: str) -> None:
    url = build_page_retrieval_url(cql, 50)

    query = parse_qs(urlparse(url).query)
    assert query["cql"] == [cql]
    assert query["limit"] == ["50"]
