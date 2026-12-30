"""The ServiceNow connector against the mock instance over https: what it
indexes and prunes, the access of its credential, paging, errors and the
OAuth client credentials token."""

from collections.abc import Iterator
from datetime import datetime, timezone
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.connector_runner import CheckpointOutputWrapper
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialInvalidError,
    InsufficientPermissionsError,
)
from onyx.connectors.models import Document, HierarchyNode, SlimDocument
from onyx.connectors.servicenow.config import ServiceNowConnectorConfig
from onyx.connectors.servicenow.connector import (
    ServiceNowCheckpoint,
    ServiceNowConnector,
    article_query,
)
from onyx.connectors.servicenow.source_operations import ServiceNowRequestError
from tests.integration.mock_services.mock_servicenow_server.mock_servicenow.launcher import (
    RunningMock,
    start_mock_servicenow,
)

IT_KB = "b" * 31 + "1"
HR_KB = "b" * 31 + "2"
HR_CRITERIA = "c" * 32
TOP_CATEGORY = "d" * 31 + "1"
SUB_CATEGORY = "d" * 31 + "2"


def _article(n: int, **fields: Any) -> dict[str, Any]:
    return {
        "sys_id": f"{n:032x}",
        "number": f"KB{n:07d}",
        "kb_knowledge_base": IT_KB,
        "short_description": f"Article {n}",
        "text": f"<p>Body <b>{n}</b></p>",
        "sys_created_on": f"2026-01-{n:02d}T00:00:00Z",
        "sys_updated_on": f"2026-02-{n:02d}T00:00:00Z",
        **fields,
    }


SEED: dict[str, Any] = {
    "users": [
        {
            "user_name": "admin",
            "sys_id": "a" * 32,
            "password": "pw",
            "roles": ["admin"],
        },
        {"user_name": "reader", "sys_id": "1" * 32, "password": "pw"},
    ],
    "criteria": [{"sys_id": HR_CRITERIA, "groups": ["HR"]}],
    "knowledge_bases": [
        {"sys_id": IT_KB, "title": "IT"},
        {"sys_id": HR_KB, "title": "HR", "can_read": [HR_CRITERIA]},
    ],
    "categories": [
        {
            "sys_id": SUB_CATEGORY,
            "label": "VPN",
            "kb_knowledge_base": IT_KB,
            "parent_id": TOP_CATEGORY,
        },
        {"sys_id": TOP_CATEGORY, "label": "Network", "kb_knowledge_base": IT_KB},
    ],
    "articles": [
        _article(1, kb_category=SUB_CATEGORY),
        _article(2),
        _article(3, workflow_state="retired"),
        _article(4, active=False),
        _article(5, valid_to="2020-01-01"),
        _article(6, kb_knowledge_base=HR_KB),
    ],
    "oauth_clients": [
        {"client_id": "client", "client_secret": "secret", "run_as_user": "admin"}
    ],
}


@pytest.fixture(scope="module")
def mock_instance(tmp_path_factory: pytest.TempPathFactory) -> Iterator[RunningMock]:
    mock = start_mock_servicenow(tmp_path_factory.mktemp("servicenow-tls"))
    yield mock
    mock.stop()


@pytest.fixture
def mock(
    mock_instance: RunningMock, monkeypatch: pytest.MonkeyPatch
) -> Iterator[RunningMock]:
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(mock_instance.ca_bundle))
    mock_instance.client.post("/_mock/reset").raise_for_status()
    mock_instance.client.post("/_mock/seed", json=SEED).raise_for_status()
    # The mock is on loopback, which the strictest SSRF level refuses.
    with patch(
        "onyx.connectors.outbound_http.connector_ssrf_enforced", return_value=False
    ):
        yield mock_instance


def _connector(
    mock: RunningMock,
    credential: dict[str, Any] | None = None,
    knowledge_base_ids: list[str] | None = None,
) -> ServiceNowConnector:
    connector = ServiceNowConnector(
        base_url=mock.url, knowledge_base_ids=knowledge_base_ids
    )
    connector.set_credentials_provider(
        OnyxStaticCredentialsProvider(
            None,
            DocumentSource.SERVICENOW.value,
            credential or {"servicenow_username": "admin", "servicenow_password": "pw"},
        )
    )
    return connector


def _index(
    connector: ServiceNowConnector, start: float = 0
) -> tuple[list[Document], list[HierarchyNode]]:
    documents: list[Document] = []
    nodes: list[HierarchyNode] = []
    end = datetime(2027, 1, 1, tzinfo=timezone.utc).timestamp()
    checkpoint = connector.build_dummy_checkpoint()
    while checkpoint.has_more:
        for document, node, failure, next_checkpoint in CheckpointOutputWrapper[
            ServiceNowCheckpoint
        ]()(connector.load_from_checkpoint(start, end, checkpoint)):
            assert failure is None, failure
            if document is not None:
                documents.append(document)
            if node is not None:
                nodes.append(node)
            if next_checkpoint is not None:
                checkpoint = next_checkpoint
    return documents, nodes


def _slim_ids(connector: ServiceNowConnector) -> set[str]:
    return {
        doc.id
        for batch in connector.retrieve_all_slim_docs()
        for doc in batch
        if isinstance(doc, SlimDocument)
    }


def _numbers(documents: list[Document]) -> list[str]:
    return sorted(str(doc.metadata["number"]) for doc in documents)


def test_indexes_published_live_articles_with_their_folders(mock: RunningMock) -> None:
    connector = _connector(mock)
    documents, nodes = _index(connector)
    assert _numbers(documents) == ["KB0000001", "KB0000002", "KB0000006"]
    first = next(doc for doc in documents if doc.metadata["number"] == "KB0000001")
    assert first.id == f"{mock.url}/api/now/table/kb_knowledge/{1:032x}"
    assert first.semantic_identifier == "Article 1"
    assert first.sections[0].text is not None
    assert "Body 1" in first.sections[0].text and "<b>" not in first.sections[0].text
    assert first.sections[0].link == f"{mock.url}/kb_view.do?sys_kb_id={1:032x}"
    assert first.metadata["category"] == "VPN"
    assert first.parent_hierarchy_raw_node_id == connector.category_node_id(
        SUB_CATEGORY
    )

    # A parent comes before its child; a top category hangs from the base.
    node_ids = [node.raw_node_id for node in nodes]
    it_kb = connector.knowledge_base_node_id(IT_KB)
    top, sub = (
        connector.category_node_id(TOP_CATEGORY),
        connector.category_node_id(SUB_CATEGORY),
    )
    assert node_ids.index(it_kb) < node_ids.index(top) < node_ids.index(sub)
    parents = {node.raw_node_id: node.raw_parent_id for node in nodes}
    assert parents[it_kb] is None
    assert parents[top] == it_kb
    assert parents[sub] == top

    # Pruning keeps exactly what indexing would index.
    assert _slim_ids(connector) == {doc.id for doc in documents}


def test_indexes_only_what_the_credential_reads(mock: RunningMock) -> None:
    connector = _connector(
        mock, {"servicenow_username": "reader", "servicenow_password": "pw"}
    )
    documents, _ = _index(connector)
    assert _numbers(documents) == ["KB0000001", "KB0000002"]


def test_scope_limits_knowledge_bases_and_names_missing_ones(mock: RunningMock) -> None:
    documents, _ = _index(_connector(mock, knowledge_base_ids=[HR_KB]))
    assert _numbers(documents) == ["KB0000006"]
    reader = _connector(
        mock,
        {"servicenow_username": "reader", "servicenow_password": "pw"},
        knowledge_base_ids=[IT_KB, HR_KB],
    )
    with pytest.raises(ConnectorValidationError, match=HR_KB):
        reader.validate_connector_settings()


def test_incremental_run_applies_exact_bounds(mock: RunningMock) -> None:
    # Article 2 was updated on 2026-02-02; the query widens by a day, the
    # exact bound drops article 1 (updated 2026-02-01).
    start = datetime(2026, 2, 1, 12, tzinfo=timezone.utc).timestamp()
    documents, _ = _index(_connector(mock), start=start)
    assert _numbers(documents) == ["KB0000002", "KB0000006"]


def test_pruning_drops_a_retired_article(mock: RunningMock) -> None:
    connector = _connector(mock)
    before = _slim_ids(connector)
    mock.client.patch(
        f"/_mock/articles/{2:032x}", json={"workflow_state": "retired"}
    ).raise_for_status()
    assert before - _slim_ids(connector) == {connector.doc_id(f"{2:032x}")}


def test_short_and_empty_pages_do_not_end_the_listing(mock: RunningMock) -> None:
    """The access filter runs after the instance cuts a page: an empty page
    with a next link must not end the walk, and overlapping pages must not
    repeat an article."""
    mock.client.post(
        "/_mock/seed", json={"articles": [_article(n) for n in range(7, 28)]}
    ).raise_for_status()
    mock.client.post(
        "/_mock/paging", json={"empty_pages_at": [0], "max_rows_per_page": 7}
    ).raise_for_status()
    connector = _connector(mock)
    ids = [
        article.sys_id
        for page in connector.ops.iterate_slim_articles(
            query=article_query([IT_KB]), page_size=10
        )
        for article in page
    ]
    assert len(ids) == len(set(ids))
    # In creation order; the empty first page hides the first 7 rows, as an
    # ACL that hides them all would.
    in_query = [1, 2, 5, *range(7, 28)]
    assert set(ids) == {f"{n:032x}" for n in in_query[7:]}


def test_client_credentials_token_is_renewed_after_a_401(mock: RunningMock) -> None:
    connector = _connector(
        mock,
        {
            "authentication_method": "oauth_client_credentials",
            "servicenow_client_id": "client",
            "servicenow_client_secret": "secret",
        },
    )
    connector.validate_connector_settings()
    token_cache = connector.ops._token_cache
    assert token_cache is not None
    mock.client.post(f"/_mock/tokens/{token_cache[0]}/expire").raise_for_status()
    documents, _ = _index(connector)
    assert _numbers(documents) == ["KB0000001", "KB0000002", "KB0000006"]
    stats = mock.client.get("/_mock/stats").json()
    assert stats["token_requests_by_grant"] == {"client_credentials": 2}


def test_wrong_secret_and_wrong_password_are_credential_errors(
    mock: RunningMock,
) -> None:
    with pytest.raises(CredentialInvalidError):
        _connector(
            mock,
            {
                "authentication_method": "oauth_client_credentials",
                "servicenow_client_id": "client",
                "servicenow_client_secret": "wrong",
            },
        ).validate_connector_settings()
    with pytest.raises(CredentialInvalidError):
        _connector(
            mock, {"servicenow_username": "admin", "servicenow_password": "wrong"}
        ).validate_connector_settings()


def test_rate_limit_is_retried(mock: RunningMock) -> None:
    mock.client.post(
        "/_mock/faults",
        json={
            "match": {"table": "kb_knowledge_base"},
            "response": {"status": 429, "headers": {"Retry-After": "0"}},
            "count": 2,
        },
    ).raise_for_status()
    _connector(mock).validate_connector_settings()
    assert mock.client.get("/_mock/stats").json()["fault_hits"] == 2


def test_forbidden_and_redirect_are_not_followed(mock: RunningMock) -> None:
    mock.client.post(
        "/_mock/faults",
        json={
            "match": {"table": "kb_knowledge_base"},
            "response": {"status": 403},
            "count": 1,
        },
    ).raise_for_status()
    with pytest.raises(InsufficientPermissionsError):
        _connector(mock).validate_connector_settings()
    mock.client.post(
        "/_mock/faults",
        json={
            "match": {"table": "kb_knowledge_base"},
            "response": {
                "status": 302,
                "headers": {"Location": "https://elsewhere.example.com/x"},
            },
            "count": 1,
        },
    ).raise_for_status()
    with pytest.raises(ConnectorValidationError, match="elsewhere.example.com"):
        _connector(mock).validate_connector_settings()


def test_server_error_after_retries_is_a_request_error(mock: RunningMock) -> None:
    mock.client.post(
        "/_mock/faults",
        json={
            "match": {"table": "kb_knowledge_base"},
            "response": {"status": 400},
            "count": 1,
        },
    ).raise_for_status()
    with pytest.raises(ServiceNowRequestError):
        _connector(mock).validate_connector_settings()


def test_strict_ssrf_level_refuses_a_loopback_instance(
    mock_instance: RunningMock,
) -> None:
    with pytest.raises(ConnectorValidationError, match="Invalid ServiceNow URL"):
        _connector(mock_instance).validate_connector_settings()


def test_http_instance_url_is_refused(mock: RunningMock) -> None:
    connector = ServiceNowConnector(base_url=mock.url.replace("https://", "http://"))
    connector.set_credentials_provider(
        OnyxStaticCredentialsProvider(
            None,
            DocumentSource.SERVICENOW.value,
            {"servicenow_username": "admin", "servicenow_password": "pw"},
        )
    )
    with pytest.raises(ConnectorValidationError):
        connector.validate_connector_settings()


def test_mock_refuses_plain_http(mock: RunningMock) -> None:
    with pytest.raises(httpx.HTTPError):
        httpx.get(mock.url.replace("https://", "http://") + "/health", timeout=5)


def test_config_normalizes_and_checks_knowledge_base_ids() -> None:
    config = ServiceNowConnectorConfig.model_validate(
        {
            "base_url": "https://x.service-now.com",
            "knowledge_base_ids": [f" {IT_KB.upper()} ", IT_KB, ""],
        }
    )
    assert config.knowledge_base_ids == [IT_KB]
    with pytest.raises(ValueError):
        ServiceNowConnectorConfig.model_validate(
            {"base_url": "https://x.service-now.com", "knowledge_base_ids": ["IT"]}
        )
