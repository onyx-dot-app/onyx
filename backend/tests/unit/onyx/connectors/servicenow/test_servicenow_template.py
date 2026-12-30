"""The ServiceNow connector as a personal index template (SN4), against the
mock instance: a user pair's listing with the user's token, and the content
pair's check that every reader of an article sees the same content."""

import re
from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.connector_runner import CheckpointOutputWrapper
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.exceptions import ConnectorValidationError
from onyx.connectors.models import Document, HierarchyNode, SlimDocumentStub
from onyx.connectors.personal_index.build import (
    requires_content_credential,
    supports_content_credential,
)
from onyx.connectors.personal_index.models import AccessResult, IntegrationAccessToken
from onyx.connectors.personal_index.token_source import IntegrationTokenSource
from onyx.connectors.servicenow.connector import (
    ServiceNowCheckpoint,
    ServiceNowConnector,
)
from onyx.db.enums import CCPairRole
from tests.integration.mock_services.mock_servicenow_server.mock_servicenow.launcher import (
    RunningMock,
    start_mock_servicenow,
)

IT_KB = "b" * 31 + "1"
HR_KB = "b" * 31 + "2"
HR_CRITERIA = "c" * 32
CATEGORY = "d" * 32
TOKEN = "reader-token"


def _sys_id(n: int) -> str:
    return f"{n:032x}"


def _article(n: int, **fields: Any) -> dict[str, Any]:
    return {
        "sys_id": _sys_id(n),
        "number": f"KB{n:07d}",
        "kb_knowledge_base": IT_KB,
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
    "categories": [{"sys_id": CATEGORY, "label": "VPN", "kb_knowledge_base": IT_KB}],
    # An ACL that the instance shipped with: every instance has ACL rows.
    "field_acls": [
        {
            "sys_id": "f" * 31 + "0",
            "table": "sys_user",
            "field": "email",
            "oob": True,
        }
    ],
    "articles": [
        _article(1, kb_category=CATEGORY),
        _article(2, kb_knowledge_base=HR_KB),
        _article(3, workflow_state="retired"),
        _article(4, valid_to="2020-01-01"),
        _article(5, can_read_user_criteria=[HR_CRITERIA]),
        _article(6),
    ],
}


class _FixedTokenSource(IntegrationTokenSource):
    @property
    def integration_id(self) -> int:
        return 1

    def get_access_token(self) -> IntegrationAccessToken:
        return IntegrationAccessToken(access_token=TOKEN, expires_at=None)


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
    mock_instance.client.post(
        "/_mock/tokens", json={"user_name": "reader", "access_token": TOKEN}
    ).raise_for_status()
    # The mock is on loopback, which the strictest SSRF level refuses.
    with patch(
        "onyx.connectors.outbound_http.connector_ssrf_enforced", return_value=False
    ):
        yield mock_instance


def _content_connector(
    mock: RunningMock, user_name: str = "admin"
) -> ServiceNowConnector:
    connector = ServiceNowConnector(base_url=mock.url)
    connector.set_credentials_provider(
        OnyxStaticCredentialsProvider(
            None,
            DocumentSource.SERVICENOW.value,
            {"servicenow_username": user_name, "servicenow_password": "pw"},
        )
    )
    connector.set_personal_index_role(CCPairRole.CONTENT)
    return connector


def _list_all(
    connector: ServiceNowConnector,
) -> tuple[list[SlimDocumentStub], list[HierarchyNode], int]:
    """Runs the listing to the end, one call at a time, through a JSON round
    trip of each checkpoint, as docfetching does."""
    stubs: list[SlimDocumentStub] = []
    nodes: list[HierarchyNode] = []
    calls = 0
    checkpoint = connector.build_dummy_checkpoint()
    while checkpoint.has_more:
        calls += 1
        output = connector.retrieve_slim_docs_from_checkpoint(0, 0, checkpoint)
        while True:
            try:
                item = next(output)
            except StopIteration as stop:
                checkpoint = connector.validate_checkpoint_json(
                    stop.value.model_dump_json()
                )
                break
            if isinstance(item, SlimDocumentStub):
                stubs.append(item)
            elif isinstance(item, HierarchyNode):
                nodes.append(item)
    return stubs, nodes, calls


def test_servicenow_is_a_template_source_with_a_content_credential() -> None:
    assert ServiceNowConnector.same_content_for_every_reader
    assert requires_content_credential(DocumentSource.SERVICENOW)
    assert supports_content_credential(DocumentSource.SERVICENOW)


def _user_connector(mock: RunningMock) -> ServiceNowConnector:
    connector = ServiceNowConnector(base_url=mock.url)
    with patch(
        "onyx.connectors.servicenow.token_issuer.integration_oauth_urls",
        return_value=[f"{mock.url}/oauth_token.do"],
    ):
        connector.set_integration_token_source(_FixedTokenSource())
    connector.set_personal_index_role(CCPairRole.USER)
    return connector


def _documents(connector: ServiceNowConnector) -> list[Document]:
    documents: list[Document] = []
    checkpoint = connector.build_dummy_checkpoint()
    while checkpoint.has_more:
        for document, _, failure, next_checkpoint in CheckpointOutputWrapper[
            ServiceNowCheckpoint
        ]()(connector.load_from_checkpoint(0, 1_900_000_000, checkpoint)):
            assert failure is None, failure
            if document is not None:
                documents.append(document)
            if next_checkpoint is not None:
                checkpoint = next_checkpoint
    return documents


@pytest.mark.parametrize("role", [CCPairRole.CONTENT, CCPairRole.STANDARD])
def test_a_template_document_has_no_knowledge_base_or_category_name(
    mock: RunningMock, role: CCPairRole
) -> None:
    """A reader of the article may not read the knowledge base or category
    record that the admin read."""
    connector = _content_connector(mock)
    connector.set_personal_index_role(role)

    documents = _documents(connector)

    article = next(d for d in documents if d.id == connector.doc_id(_sys_id(1)))
    if role == CCPairRole.CONTENT:
        assert "knowledge_base" not in article.metadata
        assert "category" not in article.metadata
    else:
        assert article.metadata["knowledge_base"] == "IT"
        assert article.metadata["category"] == "VPN"


@pytest.mark.parametrize(
    "table, field", [("kb_knowledge_base", "title"), ("kb_category", "label")]
)
def test_a_node_whose_name_a_field_acl_hides_is_not_granted(
    mock: RunningMock, table: str, field: str
) -> None:
    connector = _user_connector(mock)
    node_id = f"{mock.url}/api/now/table/{table}/{IT_KB if table == 'kb_knowledge_base' else CATEGORY}"
    assert connector.check_hierarchy_node_access([node_id])[node_id] is (
        AccessResult.GRANTED
    )
    mock.client.post(
        "/_mock/seed",
        json={
            "field_acls": [
                {"sys_id": "f" * 32, "table": table, "field": field, "roles": ["hr"]}
            ]
        },
    ).raise_for_status()

    assert connector.check_hierarchy_node_access([node_id])[node_id] is (
        AccessResult.UNKNOWN
    )


def test_a_user_lists_only_what_the_token_reads(mock: RunningMock) -> None:
    connector = _user_connector(mock)

    stubs, nodes, calls = _list_all(connector)

    # The HR knowledge base, the HR-only article, and the retired and
    # expired articles are not listed.
    assert {stub.id for stub in stubs} == {
        connector.doc_id(_sys_id(1)),
        connector.doc_id(_sys_id(6)),
    }
    assert [node.raw_node_id for node in nodes] == [
        connector.knowledge_base_node_id(IT_KB),
        connector.category_node_id(CATEGORY),
    ]
    parents = {stub.id: stub.parent_hierarchy_raw_node_id for stub in stubs}
    assert parents[connector.doc_id(_sys_id(1))] == connector.category_node_id(CATEGORY)
    assert parents[connector.doc_id(_sys_id(6))] == connector.knowledge_base_node_id(
        IT_KB
    )
    # One knowledge base for each call.
    assert calls == 1


def test_the_admin_listing_takes_one_knowledge_base_for_each_call(
    mock: RunningMock,
) -> None:
    stubs, nodes, calls = _list_all(_content_connector(mock))

    assert calls == 2
    assert len(stubs) == 4
    assert {node.raw_node_id for node in nodes} >= {
        f"{mock.url}/api/now/table/kb_knowledge_base/{IT_KB}",
        f"{mock.url}/api/now/table/kb_knowledge_base/{HR_KB}",
    }


def test_the_content_pair_accepts_an_instance_with_reader_neutral_articles(
    mock: RunningMock,
) -> None:
    _content_connector(mock).validate_connector_settings()


def test_the_content_pair_refuses_an_instance_with_knowledge_blocks(
    mock: RunningMock,
) -> None:
    mock.client.post(
        "/_mock/seed",
        json={"blocks": [{"sys_id": "e" * 32, "text": "Block text"}]},
    ).raise_for_status()

    with pytest.raises(ConnectorValidationError, match="knowledge blocks"):
        _content_connector(mock).validate_connector_settings()


def test_the_content_pair_refuses_a_read_acl_on_an_indexed_article_field(
    mock: RunningMock,
) -> None:
    mock.client.post(
        "/_mock/seed",
        json={
            "field_acls": [
                # Indexing does not read this field: no refusal on its own.
                {
                    "sys_id": "f" * 31 + "1",
                    "table": "kb_knowledge",
                    "field": "wiki",
                    "roles": ["hr"],
                },
                # Shipped with the instance, on the body: a refusal all the same.
                {
                    "sys_id": "f" * 31 + "2",
                    "table": "kb_knowledge",
                    "field": "text",
                    "oob": True,
                },
                {
                    "sys_id": "f" * 31 + "3",
                    "table": "kb_knowledge",
                    "field": "*",
                    "roles": ["hr"],
                },
            ]
        },
    ).raise_for_status()

    with pytest.raises(ConnectorValidationError) as error:
        _content_connector(mock).validate_connector_settings()
    assert "kb_knowledge.text" in str(error.value)
    assert "kb_knowledge.*" in str(error.value)
    assert "kb_knowledge.wiki" not in str(error.value)


def test_the_content_pair_refuses_a_credential_that_cannot_read_the_acls(
    mock: RunningMock,
) -> None:
    """The reader is no admin, so the ACL table answers 403."""
    with pytest.raises(ConnectorValidationError, match="admin role"):
        _content_connector(mock, user_name="reader").validate_connector_settings()


def test_the_content_pair_refuses_a_non_admin_that_the_blocks_are_hidden_from(
    mock: RunningMock,
) -> None:
    """The reader reads the ACL table here, but the instance hides a
    restricted block from them without an error: their empty answer about
    blocks proves nothing."""
    mock.client.post(
        "/_mock/seed",
        json={
            "blocks": [
                {"sys_id": "e" * 32, "text": "HR only", "can_read": [HR_CRITERIA]}
            ],
            "settings": {"acl_table_open_to_all": True},
        },
    ).raise_for_status()

    with pytest.raises(ConnectorValidationError, match="admin role"):
        _content_connector(mock, user_name="reader").validate_connector_settings()


@pytest.mark.parametrize(
    "table, field",
    [
        ("*", "text"),
        ("*", "*"),
        ("kb_knowledge_custom", "text"),
        ("kb_knowledge_custom", "*"),
    ],
)
def test_the_content_pair_refuses_a_wildcard_or_extending_table_acl(
    mock: RunningMock, table: str, field: str
) -> None:
    mock.client.post(
        "/_mock/seed",
        json={
            "tables": [{"name": "kb_knowledge_custom", "super_class": "kb_knowledge"}],
            "field_acls": [
                {
                    "sys_id": "f" * 32,
                    "table": table,
                    "field": field,
                    "roles": ["hr"],
                }
            ],
        },
    ).raise_for_status()

    with pytest.raises(ConnectorValidationError, match=re.escape(f"{table}.{field}")):
        _content_connector(mock).validate_connector_settings()


def test_the_content_pair_refuses_when_the_table_hierarchy_is_hidden(
    mock: RunningMock,
) -> None:
    mock.client.post(
        "/_mock/seed", json={"settings": {"hide_table_hierarchy": True}}
    ).raise_for_status()

    with pytest.raises(ConnectorValidationError, match="sys_db_object"):
        _content_connector(mock).validate_connector_settings()


def test_a_standard_pair_skips_the_template_checks(mock: RunningMock) -> None:
    mock.client.post(
        "/_mock/seed",
        json={"blocks": [{"sys_id": "e" * 32, "text": "Block text"}]},
    ).raise_for_status()
    connector = _content_connector(mock)
    connector.set_personal_index_role(CCPairRole.STANDARD)

    connector.validate_connector_settings()


def test_the_content_pair_refuses_an_instance_that_shows_it_no_acl(
    mock: RunningMock,
) -> None:
    """No ACL row at all means that the credential cannot see the ACL table,
    so no field ACL in the answer proves nothing."""
    mock.client.post("/_mock/reset").raise_for_status()
    mock.client.post("/_mock/seed", json={**SEED, "field_acls": []}).raise_for_status()

    with pytest.raises(ConnectorValidationError, match="reads no access control"):
        _content_connector(mock).validate_connector_settings()
