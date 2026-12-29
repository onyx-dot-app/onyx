"""Today's Notion connector reads the mock Notion server (personal index,
N1). This pins that the mock's API shapes fit the real connector: the
content pair and the later user-token PRs test on the same server."""

import socket
import threading
from collections.abc import Iterator

import httpx
import pytest
import uvicorn

from onyx.configs.constants import DocumentSource
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.models import Document, HierarchyNode
from onyx.connectors.notion.connector import NotionConnector
from onyx.connectors.notion.models import NotionSearchObjectType
from onyx.connectors.notion.source_operations import (
    NotionApiError,
    NotionSourceOperations,
)
from tests.integration.mock_services.mock_notion_server.mock_notion.app import app
from tests.integration.mock_services.mock_notion_server.mock_notion.patch_onyx import (
    point_onyx_at_mock,
)

_ADMIN_TOKEN = "secret_admin"
_ALICE_TOKEN = "ntn_alice"


@pytest.fixture(scope="module")
def mock_url() -> Iterator[str]:
    """The server takes a socket that already listens, so a client can
    connect at once: the kernel queues the connection until the server
    accepts it."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [sock]}, daemon=True
    )
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()


@pytest.fixture
def corpus(mock_url: str) -> Iterator[dict]:
    with httpx.Client(base_url=mock_url) as client:
        client.post("/_mock/reset").raise_for_status()
        summary = client.post(
            "/_mock/corpus",
            json={
                "generate": {
                    "seed": 7,
                    "members": 1,
                    "top_pages": 2,
                    "depth": 1,
                    "children_per_page": 2,
                    "databases": 1,
                    "rows_per_database": 2,
                }
            },
        ).json()
        tops = [
            obj["id"]
            for obj in summary["objects"]
            if obj["kind"] == "page" and obj["parent_id"] is None
        ]
        client.post(
            "/_mock/connections",
            json={"kind": "internal", "shared_ids": tops, "access_token": _ADMIN_TOKEN},
        ).raise_for_status()
        client.post(
            "/_mock/connections",
            json={
                "kind": "public",
                "member_id": summary["members"][0]["id"],
                "shared_ids": tops[:1],
                "access_token": _ALICE_TOKEN,
            },
        ).raise_for_status()
        with point_onyx_at_mock(mock_url):
            yield summary


def test_admin_connector_indexes_the_mock_workspace(corpus: dict) -> None:
    connector = NotionConnector(recursive_index_enabled=False)
    connector.load_credentials({"notion_integration_token": _ADMIN_TOKEN})

    documents: list[Document] = []
    nodes: list[HierarchyNode] = []
    for batch in connector.load_from_state():
        for item in batch:
            if isinstance(item, Document):
                documents.append(item)
            elif isinstance(item, HierarchyNode):
                nodes.append(item)

    pages = {obj["id"] for obj in corpus["objects"] if obj["kind"] == "page"}
    assert {doc.id for doc in documents} == pages
    assert corpus["workspace_id"] in {node.raw_node_id for node in nodes}
    databases = {obj["id"] for obj in corpus["objects"] if obj["kind"] == "database"}
    assert databases <= {node.raw_node_id for node in nodes}
    texts = " ".join(
        section.text or "" for doc in documents for section in doc.sections
    )
    assert "Text 0 of page 0." in texts


def test_user_token_reads_only_its_shared_pages(corpus: dict) -> None:
    ops = NotionSourceOperations(
        credentials_provider=OnyxStaticCredentialsProvider(
            None,
            DocumentSource.NOTION.value,
            {"notion_integration_token": _ALICE_TOKEN},
        )
    )
    listed = {
        page["id"]
        for response in ops.iter_search(object_type=NotionSearchObjectType.PAGE)
        for page in response.results
    }
    all_pages = {obj["id"] for obj in corpus["objects"] if obj["kind"] == "page"}
    assert listed
    assert listed < all_pages

    hidden = next(iter(all_pages - listed))
    with pytest.raises(NotionApiError) as error:
        ops.get_page(page_id=hidden, fast=True)
    assert error.value.status_code == 404
    assert error.value.code == "object_not_found"

    me = ops.get_bot_user(fast=True)
    assert me["bot"]["workspace_id"] == corpus["workspace_id"]
