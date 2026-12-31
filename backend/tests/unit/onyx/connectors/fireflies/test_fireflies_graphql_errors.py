from typing import Any
from unittest.mock import Mock, patch

import pytest

from onyx.connectors.fireflies.connector import FirefliesConnector


@pytest.mark.parametrize(
    "payload",
    [
        {"errors": [{"message": "request rejected"}]},
        {
            "data": {"transcripts": [{"id": "partial", "sentences": None}]},
            "errors": [{"message": "field failed"}],
        },
        {"data": None, "errors": [{"message": "execution failed"}]},
    ],
)
def test_poll_source_rejects_graphql_errors(payload: dict[str, Any]) -> None:
    connector = FirefliesConnector()
    connector.load_credentials({"fireflies_api_key": "test-key"})
    response = Mock(status_code=200)
    response.json.return_value = payload
    with (
        patch(
            "onyx.connectors.fireflies.connector.requests.post",
            return_value=response,
        ) as post,
        pytest.raises(RuntimeError, match="Fireflies GraphQL request returned errors"),
    ):
        list(connector.poll_source(100, 200))
    post.assert_called_once()


@pytest.mark.parametrize("errors", [False, True])
def test_poll_source_accepts_successful_empty_page(errors: bool) -> None:
    connector = FirefliesConnector()
    connector.load_credentials({"fireflies_api_key": "test-key"})
    response = Mock(status_code=200)
    payload: dict[str, Any] = {"data": {"transcripts": []}}
    if errors:
        payload["errors"] = []
    response.json.return_value = payload
    with patch(
        "onyx.connectors.fireflies.connector.requests.post",
        return_value=response,
    ) as post:
        assert list(connector.poll_source(100, 200)) == []
    post.assert_called_once()
