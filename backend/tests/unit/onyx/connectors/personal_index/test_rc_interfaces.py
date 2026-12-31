"""The personal index connector interfaces: defaults, eligibility, the
instantiate_connector wiring, the budget key, and the MockConnector against
the mock connector server's per-token endpoints."""

from collections.abc import Generator
from datetime import datetime, timezone
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from onyx.configs.constants import DocumentSource
from onyx.connectors import factory as connector_factory
from onyx.connectors import source_api_limiter
from onyx.connectors.exceptions import ConnectorValidationError, CredentialExpiredError
from onyx.connectors.factory import _connector_cache, instantiate_connector
from onyx.connectors.interfaces import PermissionRecheckConnector
from onyx.connectors.mock_connector.config import MockConnectorConfig
from onyx.connectors.mock_connector.connector import (
    MockConnector,
    MockConnectorCheckpoint,
)
from onyx.connectors.models import Document, InputType, TextSection
from onyx.connectors.personal_index import token_source
from onyx.connectors.personal_index.build import (
    build_recheck_connector,
    is_personal_index_eligible,
)
from onyx.connectors.personal_index.models import AccessResult, DocumentAccessCheck
from onyx.connectors.personal_index.token_source import ConnectionTokenSource
from onyx.connectors.registry import CONNECTOR_CLASS_MAP, ConnectorMapping
from onyx.db.enums import CCPairRole
from onyx.db.models import Connector, Credential
from tests.external_dependency_unit.personal_index.pi_fixtures import (
    StaticTokenSource,
)
from tests.integration.mock_services.mock_connector_server import main as mock_server

MOCK_HOST = "mock"
MOCK_PORT = 8001
MOCK_CONFIG: dict[str, Any] = {
    "mock_server_host": MOCK_HOST,
    "mock_server_port": MOCK_PORT,
}


@pytest.fixture(autouse=True)
def mock_connector_registered() -> Generator[None, None, None]:
    """The registry holds the mock connector only in integration test mode."""
    with patch.dict(
        CONNECTOR_CLASS_MAP,
        {
            DocumentSource.MOCK_CONNECTOR: ConnectorMapping(
                module_path="onyx.connectors.mock_connector.connector",
                class_name="MockConnector",
                config_class=MockConnectorConfig,
            )
        },
    ):
        _connector_cache.pop(DocumentSource.MOCK_CONNECTOR, None)
        yield
        _connector_cache.pop(DocumentSource.MOCK_CONNECTOR, None)


def _template(source: DocumentSource = DocumentSource.MOCK_CONNECTOR) -> Connector:
    return Connector(
        name="pi-template",
        source=source,
        input_type=InputType.POLL,
        connector_specific_config=MOCK_CONFIG,
    )


def test_defaults() -> None:
    assert not PermissionRecheckConnector.same_content_for_every_reader
    assert PermissionRecheckConnector.recheck_batch_size == 100
    connector = MockConnector(mock_server_host=MOCK_HOST, mock_server_port=MOCK_PORT)
    assert connector.source_api_budget_key(StaticTokenSource(7, "t")) == "integration:7"


def test_eligibility() -> None:
    assert is_personal_index_eligible(DocumentSource.MOCK_CONNECTOR)
    # No re-check yet (D1 adds it).
    assert not is_personal_index_eligible(DocumentSource.GOOGLE_DRIVE)
    # No connector class.
    assert not is_personal_index_eligible(DocumentSource.INGESTION_API)
    # EVENT selects the event inbox class, which reads no user token.
    assert is_personal_index_eligible(DocumentSource.MOCK_CONNECTOR, InputType.POLL)
    assert not is_personal_index_eligible(
        DocumentSource.MOCK_CONNECTOR, InputType.EVENT
    )


def test_build_recheck_connector() -> None:
    token_source = StaticTokenSource(7, "t")
    connector = build_recheck_connector(_template(), token_source)
    assert isinstance(connector, MockConnector)
    assert connector.token_source is token_source
    with pytest.raises(ValueError):
        build_recheck_connector(_template(DocumentSource.WEB), token_source)


@pytest.fixture
def no_limiter() -> Generator[MagicMock, None, None]:
    with patch.object(
        connector_factory, "build_source_api_limiter", return_value=None
    ) as build:
        yield build


def test_instantiate_connector_uses_the_token_source(no_limiter: MagicMock) -> None:
    credential = Credential(
        id=11,
        source=DocumentSource.MOCK_CONNECTOR,
        credential_json=None,
        integration_connection_id=5,
    )
    with (
        patch.object(
            MockConnector,
            "load_credentials",
            side_effect=AssertionError("load_credentials must not run"),
        ),
        patch.object(token_source, "_tenant_session"),
        patch.object(
            token_source, "get_credential_integration_id", return_value=42
        ) as integration_lookup,
    ):
        connector = instantiate_connector(
            MagicMock(),
            DocumentSource.MOCK_CONNECTOR,
            InputType.POLL,
            MOCK_CONFIG,
            credential,
        )

    assert isinstance(connector, MockConnector)
    assert isinstance(connector.token_source, ConnectionTokenSource)
    assert integration_lookup.call_args.args[1] == 11
    assert no_limiter.call_args.kwargs["budget_key"] == "integration:42"


def test_instantiate_connector_keeps_ordinary_credentials(
    no_limiter: MagicMock,
) -> None:
    credential = Credential(
        id=12,
        source=DocumentSource.MOCK_CONNECTOR,
        credential_json={},
        integration_connection_id=None,
    )
    with patch.object(MockConnector, "load_credentials", return_value=None) as load:
        connector = instantiate_connector(
            MagicMock(),
            DocumentSource.MOCK_CONNECTOR,
            InputType.POLL,
            MOCK_CONFIG,
            credential,
        )

    assert load.call_count == 1
    assert isinstance(connector, MockConnector)
    assert connector.token_source is None
    assert no_limiter.call_args.kwargs["budget_key"] is None


@pytest.mark.parametrize(
    "role, told",
    [
        (CCPairRole.CONTENT, CCPairRole.CONTENT),
        (CCPairRole.USER, CCPairRole.USER),
        (CCPairRole.STANDARD, None),
        (None, None),
    ],
)
def test_instantiate_connector_tells_a_template_pair_its_role(
    no_limiter: MagicMock,  # noqa: ARG001
    role: CCPairRole | None,
    told: CCPairRole | None,
) -> None:
    """The content pair runs on an admin credential, so only the role tells
    the connector that it indexes for a template."""
    credential = Credential(
        id=14,
        source=DocumentSource.MOCK_CONNECTOR,
        credential_json={},
        integration_connection_id=None,
    )
    with (
        patch.object(MockConnector, "load_credentials", return_value=None),
        patch.object(connector_factory, "fetch_cc_pair_role", return_value=role),
        patch.object(MockConnector, "set_personal_index_role") as set_role,
    ):
        instantiate_connector(
            MagicMock(),
            DocumentSource.MOCK_CONNECTOR,
            InputType.POLL,
            MOCK_CONFIG,
            credential,
            cc_pair_id=3,
        )

    if told is None:
        set_role.assert_not_called()
    else:
        set_role.assert_called_once_with(told)


def test_instantiate_connector_refuses_a_source_without_the_mixin(
    no_limiter: MagicMock,  # noqa: ARG001
) -> None:
    credential = Credential(
        id=13,
        source=DocumentSource.WEB,
        credential_json=None,
        integration_connection_id=5,
    )
    with pytest.raises(ConnectorValidationError):
        instantiate_connector(
            MagicMock(),
            DocumentSource.WEB,
            InputType.LOAD_STATE,
            {"base_url": "https://example.com"},
            credential,
        )


@pytest.mark.parametrize(
    "source, expected_key",
    [
        (DocumentSource.GOOGLE_DRIVE, "integration:3"),
        (DocumentSource.SHAREPOINT, "integration:3"),
    ],
)
def test_limiter_uses_the_budget_key(source: DocumentSource, expected_key: str) -> None:
    with (
        patch.object(source_api_limiter, "SOURCE_API_LIMITER_ENABLED", True),
        patch.object(source_api_limiter, "RedisSourceApiLimiter") as limiter,
        patch.object(source_api_limiter, "get_current_tenant_id", return_value="t"),
    ):
        source_api_limiter.build_source_api_limiter(
            source,
            credential_id=99,
            load_credential_json=dict,
            budget_key="integration:3",
        )

    assert limiter.call_args.kwargs["credential_key"] == expected_key


def _document(doc_id: str) -> dict[str, Any]:
    return Document(
        id=doc_id,
        sections=[TextSection(text="text", link="https://example.com")],
        source=DocumentSource.MOCK_CONNECTOR,
        semantic_identifier=doc_id,
        doc_updated_at=datetime.now(timezone.utc),
        metadata={},
    ).model_dump(mode="json")


@pytest.fixture
def server() -> Generator[TestClient, None, None]:
    client = TestClient(mock_server.app)
    client.post("/personal-index/reset").raise_for_status()
    try:
        yield client
    finally:
        client.post("/personal-index/reset").raise_for_status()


def _mock_connector(client: TestClient, token: str) -> MockConnector:
    connector = MockConnector(mock_server_host=MOCK_HOST, mock_server_port=MOCK_PORT)
    connector.set_integration_token_source(StaticTokenSource(1, token))
    # The connector's URLs name the mock host; the test client serves any host.
    connector.client = client  # ty: ignore[invalid-assignment]
    return connector


def _set_documents(client: TestClient, token: str, doc_ids: list[str]) -> None:
    client.post(
        "/personal-index/set-documents",
        json={
            "token": token,
            "connector_yields": [
                {
                    "documents": [_document(doc_id) for doc_id in doc_ids],
                    "checkpoint": MockConnectorCheckpoint(has_more=False).model_dump(
                        mode="json"
                    ),
                    "failures": [],
                }
            ],
        },
    ).raise_for_status()


def _run(connector: MockConnector) -> list[str]:
    output = connector.load_from_checkpoint(0, 1, connector.build_dummy_checkpoint())
    return [item.id for item in output if isinstance(item, Document)]


def test_mock_connector_indexes_per_token(server: TestClient) -> None:
    _set_documents(server, "alice", ["a-1", "shared"])
    _set_documents(server, "bob", ["b-1", "shared"])

    assert _run(_mock_connector(server, "alice")) == ["a-1", "shared"]
    assert _run(_mock_connector(server, "bob")) == ["b-1", "shared"]
    # Not cleared on read: the next attempt gets the same documents.
    assert _run(_mock_connector(server, "alice")) == ["a-1", "shared"]


def test_mock_connector_recheck(server: TestClient) -> None:
    server.post(
        "/personal-index/set-access",
        json={
            "token": "alice",
            "results": {"d-2": "REVOKED", "d-3": "UNKNOWN"},
            "default": "GRANTED",
        },
    ).raise_for_status()
    server.post(
        "/personal-index/set-access",
        json={"token": "alice", "results": {"C1": "REVOKED"}, "kind": "node"},
    ).raise_for_status()
    connector = _mock_connector(server, "alice")

    documents = connector.check_document_access(
        [DocumentAccessCheck(document_id=doc_id) for doc_id in ["d-1", "d-2", "d-3"]]
    )
    nodes = connector.check_hierarchy_node_access(["C1", "C2"])
    # Another user's answers are separate.
    bob = _mock_connector(server, "bob").check_document_access(
        [DocumentAccessCheck(document_id="d-2")]
    )

    assert documents == {
        "d-1": AccessResult.GRANTED,
        "d-2": AccessResult.REVOKED,
        "d-3": AccessResult.UNKNOWN,
    }
    assert nodes == {"C1": AccessResult.REVOKED, "C2": AccessResult.GRANTED}
    assert bob == {"d-2": AccessResult.GRANTED}
    calls = server.get("/personal-index/calls", params={"token": "alice"}).json()
    assert calls == [["d-1", "d-2", "d-3"]]
    node_calls = server.get(
        "/personal-index/calls", params={"token": "alice", "kind": "node"}
    ).json()
    assert node_calls == [["C1", "C2"]]


def test_mock_connector_auth_error(server: TestClient) -> None:
    _set_documents(server, "alice", ["a-1"])
    server.post(
        "/personal-index/set-access", json={"token": "alice", "auth_error": True}
    ).raise_for_status()
    connector = _mock_connector(server, "alice")

    with pytest.raises(CredentialExpiredError):
        connector.check_document_access([DocumentAccessCheck(document_id="a-1")])
    with pytest.raises(CredentialExpiredError):
        _run(connector)
