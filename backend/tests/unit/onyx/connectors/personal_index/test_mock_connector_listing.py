"""The MockConnector's slim listing with a user's token, and the mock
connector server's listing controls and content-fetch counter, which the
personal index end-to-end tests of the content pair use."""

import threading
from collections.abc import Generator

import httpx
import httpx2
import pytest
from fastapi.testclient import TestClient

from onyx.connectors.exceptions import CredentialExpiredError
from onyx.connectors.interfaces import CheckpointedSlimConnector
from onyx.connectors.mock_connector.connector import (
    MockConnector,
    MockConnectorCheckpoint,
)
from onyx.connectors.models import SlimDocumentStub
from tests.external_dependency_unit.personal_index.pi_fixtures import (
    StaticTokenSource,
)
from tests.integration.mock_services.mock_connector_server import main as mock_server


@pytest.fixture
def server() -> Generator[TestClient, None, None]:
    with TestClient(mock_server.app) as client:
        client.post("/personal-index/reset").raise_for_status()
        yield client
        client.post("/personal-index/reset").raise_for_status()


def _connector(client: TestClient, token: str) -> MockConnector:
    connector = MockConnector("mock", 8001)
    connector.set_integration_token_source(StaticTokenSource(1, token))
    # The connector's URLs name the mock host; the test client serves any host.
    connector.client = client  # ty: ignore[invalid-assignment]
    return connector


def _list(connector: MockConnector) -> tuple[list[str], MockConnectorCheckpoint]:
    output = connector.retrieve_slim_docs_from_checkpoint(
        0, 0, connector.build_dummy_checkpoint()
    )
    ids: list[str] = []
    while True:
        try:
            item = next(output)
        except StopIteration as stop:
            return ids, stop.value
        assert isinstance(item, SlimDocumentStub)
        ids.append(item.id)


def test_listing_is_per_token(server: TestClient) -> None:
    assert MockConnector.supports_listing_only
    assert issubclass(MockConnector, CheckpointedSlimConnector)
    server.post(
        "/personal-index/set-listing", json={"token": "a", "ids": ["d1", "d2"]}
    ).raise_for_status()
    server.post(
        "/personal-index/set-listing", json={"token": "b", "ids": ["d3"]}
    ).raise_for_status()

    ids, checkpoint = _list(_connector(server, "a"))
    assert ids == ["d1", "d2"]
    assert not checkpoint.has_more
    assert _list(_connector(server, "b"))[0] == ["d3"]
    assert (
        server.get("/personal-index/listing-calls", params={"token": "a"}).json() == 1
    )


def test_failed_and_refused_listings(server: TestClient) -> None:
    server.post(
        "/personal-index/set-listing", json={"token": "a", "ids": ["d1"], "fail": True}
    ).raise_for_status()
    # The test client is an httpx2 client; the connector's own is httpx.
    with pytest.raises((httpx.HTTPStatusError, httpx2.HTTPStatusError)):
        _list(_connector(server, "a"))

    server.post(
        "/personal-index/set-access", json={"token": "a", "auth_error": True}
    ).raise_for_status()
    with pytest.raises(CredentialExpiredError):
        _list(_connector(server, "a"))


def test_held_listing_answers_after_release(server: TestClient) -> None:
    server.post(
        "/personal-index/set-listing", json={"token": "a", "ids": ["d1"], "hold": True}
    ).raise_for_status()
    result: list[list[str]] = []
    listing = threading.Thread(
        target=lambda: result.append(_list(_connector(server, "a"))[0])
    )
    listing.start()
    listing.join(timeout=0.5)
    assert listing.is_alive()

    server.post("/personal-index/release", json={"token": "a"}).raise_for_status()
    listing.join(timeout=10)
    assert result == [["d1"]]


def test_content_fetches_are_counted_per_token(server: TestClient) -> None:
    connector_yield = {
        "documents": [{"id": "d1"}, {"id": "d2"}],
        "checkpoint": {"has_more": False},
        "failures": [],
    }
    server.post("/set-behavior", json=[connector_yield]).raise_for_status()
    server.get("/get-documents").raise_for_status()
    server.post(
        "/personal-index/set-documents",
        json={"token": "a", "connector_yields": [connector_yield]},
    ).raise_for_status()
    server.post("/personal-index/get-documents", json={"token": "a"}).raise_for_status()

    assert server.get("/personal-index/content-fetches").json() == {"d1": 1, "d2": 1}
    assert server.get(
        "/personal-index/content-fetches", params={"token": "a"}
    ).json() == {"d1": 1, "d2": 1}
    assert (
        server.get("/personal-index/content-fetches", params={"token": "b"}).json()
        == {}
    )
