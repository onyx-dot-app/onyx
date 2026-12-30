"""The personal index re-check of the ServiceNow connector against the mock
instance over https: what a user's token can read, how each failure maps to
an access result, and the batch size."""

import time
from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.exceptions import ConnectorValidationError, CredentialExpiredError
from onyx.connectors.personal_index.build import check_template_config
from onyx.connectors.personal_index.models import (
    AccessResult,
    DocumentAccessCheck,
    IntegrationAccessToken,
)
from onyx.connectors.personal_index.token_source import IntegrationTokenSource
from onyx.connectors.servicenow.connector import ServiceNowConnector
from tests.integration.mock_services.mock_servicenow_server.mock_servicenow.launcher import (
    RunningMock,
    start_mock_servicenow,
)

IT_KB = "b" * 31 + "1"
HR_KB = "b" * 31 + "2"
OLD_KB = "b" * 31 + "3"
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
        "short_description": f"Article {n}",
        "text": f"<p>Body {n}</p>",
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
        {"sys_id": OLD_KB, "title": "Old", "active": False},
    ],
    "categories": [{"sys_id": CATEGORY, "label": "VPN", "kb_knowledge_base": IT_KB}],
    "articles": [
        _article(1),
        _article(2, kb_knowledge_base=HR_KB),
        _article(3, workflow_state="retired"),
        _article(4, valid_to="2020-01-01"),
        _article(5, active=False),
        _article(6, can_read_user_criteria=[HR_CRITERIA]),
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


_OAUTH_URLS = "onyx.connectors.servicenow.token_issuer.integration_oauth_urls"


@pytest.fixture
def connector(mock: RunningMock) -> ServiceNowConnector:
    connector = ServiceNowConnector(base_url=mock.url)
    with patch(
        _OAUTH_URLS,
        return_value=[f"{mock.url}/oauth_auth.do", f"{mock.url}/oauth_token.do"],
    ):
        connector.set_integration_token_source(_FixedTokenSource())
    return connector


@pytest.mark.parametrize(
    "oauth_urls",
    [
        # Another host: the template's base_url points away from the issuer.
        ["https://issuer.example.com/oauth_auth.do"],
        ["https://issuer.example.com/oauth_token.do"],
        # One endpoint on the instance is not enough.
        ["{base}/oauth_auth.do", "https://issuer.example.com/oauth_token.do"],
        # The same host on another port or scheme.
        ["{base_no_port}:8443/oauth_token.do"],
        ["{base_http}/oauth_token.do"],
        # No endpoint to compare with.
        [],
    ],
)
def test_a_token_goes_only_to_the_instance_that_issued_it(
    mock: RunningMock, oauth_urls: list[str]
) -> None:
    base_no_port = mock.url.rsplit(":", 1)[0]
    urls = [
        url.format(
            base=mock.url,
            base_no_port=base_no_port,
            base_http=mock.url.replace("https://", "http://"),
        )
        for url in oauth_urls
    ]
    connector = ServiceNowConnector(base_url=mock.url)
    with (
        patch(_OAUTH_URLS, return_value=urls),
        pytest.raises(ConnectorValidationError),
    ):
        connector.set_integration_token_source(_FixedTokenSource())


def _check(
    connector: ServiceNowConnector, *document_ids: str, **kwargs: Any
) -> dict[str, AccessResult]:
    return connector.check_document_access(
        [DocumentAccessCheck(document_id=d) for d in document_ids], **kwargs
    )


def _fault(mock: RunningMock, status: int, **match: str) -> None:
    mock.client.post(
        "/_mock/faults",
        json={
            "match": {"table": "kb_knowledge", **match},
            "response": {"status": status},
        },
    ).raise_for_status()


def test_access_follows_user_criteria_and_article_state(
    connector: ServiceNowConnector,
) -> None:
    ids = {n: connector.doc_id(_sys_id(n)) for n in range(1, 8)}
    results = _check(connector, *ids.values())
    assert results == {
        ids[1]: AccessResult.GRANTED,
        # Knowledge base criteria and article criteria exclude the reader.
        ids[2]: AccessResult.REVOKED,
        ids[6]: AccessResult.REVOKED,
        # Readable, but indexing would not index them.
        ids[3]: AccessResult.REVOKED,
        ids[4]: AccessResult.REVOKED,
        ids[5]: AccessResult.REVOKED,
        # Deleted.
        ids[7]: AccessResult.REVOKED,
    }


def test_a_criteria_change_shows_at_the_next_check(
    mock: RunningMock, connector: ServiceNowConnector
) -> None:
    doc_id = connector.doc_id(_sys_id(6))
    assert _check(connector, doc_id)[doc_id] is AccessResult.REVOKED
    mock.client.patch("/_mock/users/reader", json={"groups": ["HR"]}).raise_for_status()
    assert _check(connector, doc_id)[doc_id] is AccessResult.GRANTED


@pytest.mark.parametrize(
    "field, expected",
    [
        ("text", AccessResult.UNKNOWN),
        ("short_description", AccessResult.UNKNOWN),
        # `*` also blanks the state fields.
        ("*", AccessResult.REVOKED),
    ],
)
def test_a_field_acl_that_hides_an_indexed_field_is_not_granted(
    mock: RunningMock,
    connector: ServiceNowConnector,
    field: str,
    expected: AccessResult,
) -> None:
    """The content pair's copy has the field, so a user who cannot read it
    must not get the copy."""
    doc_id = connector.doc_id(_sys_id(1))
    assert _check(connector, doc_id)[doc_id] is AccessResult.GRANTED
    mock.client.post(
        "/_mock/seed",
        json={
            "field_acls": [
                {
                    "sys_id": "f" * 32,
                    "table": "kb_knowledge",
                    "field": field,
                    "roles": ["hr"],
                }
            ]
        },
    ).raise_for_status()

    assert _check(connector, doc_id)[doc_id] is expected


@pytest.mark.parametrize(
    "oauth_urls, refused",
    [
        (["https://acme.service-now.com/oauth_token.do"], False),
        (["https://issuer.example.com/oauth_token.do"], True),
        ([], True),
    ],
)
def test_template_create_and_edit_refuse_a_token_for_another_host(
    oauth_urls: list[str], refused: bool
) -> None:
    """check_template_config runs at template create and edit."""
    config = {"base_url": "https://acme.service-now.com"}
    with patch(_OAUTH_URLS, return_value=oauth_urls) as read_urls:
        if refused:
            with pytest.raises(ConnectorValidationError):
                check_template_config(DocumentSource.SERVICENOW, None, config, 5)
        else:
            check_template_config(DocumentSource.SERVICENOW, None, config, 5)
    read_urls.assert_called_once_with(5)


def test_ids_of_another_instance_or_malformed_stay_unknown(
    mock: RunningMock, connector: ServiceNowConnector
) -> None:
    foreign = f"https://other.service-now.com/api/now/table/kb_knowledge/{_sys_id(1)}"
    injected = connector.doc_id(f"{_sys_id(1)}^ORsys_id!=x")
    results = _check(connector, foreign, injected)
    assert results == {foreign: AccessResult.UNKNOWN, injected: AccessResult.UNKNOWN}
    assert mock.client.get("/_mock/stats").json()["id_batches"] == []


def test_large_sets_go_in_batches_of_100(
    mock: RunningMock, connector: ServiceNowConnector
) -> None:
    results = _check(connector, *(connector.doc_id(_sys_id(n)) for n in range(1, 151)))
    assert len(results) == 150
    batches = mock.client.get("/_mock/stats").json()["id_batches"]
    assert [batch["size"] for batch in batches] == [100, 50]
    assert {batch["user_name"] for batch in batches} == {"reader"}


@pytest.mark.parametrize("status", [403, 429, 500, 400])
def test_a_failed_batch_is_unknown(
    mock: RunningMock, connector: ServiceNowConnector, status: int
) -> None:
    _fault(mock, status)
    doc_id = connector.doc_id(_sys_id(1))
    assert _check(connector, doc_id) == {doc_id: AccessResult.UNKNOWN}
    # One try: the re-check does not retry.
    assert mock.client.get("/_mock/stats").json()["fault_hits"] == 1


def test_a_refused_token_raises(
    mock: RunningMock, connector: ServiceNowConnector
) -> None:
    mock.client.post(f"/_mock/tokens/{TOKEN}/expire").raise_for_status()
    with pytest.raises(CredentialExpiredError):
        _check(connector, connector.doc_id(_sys_id(1)))


def test_a_stalled_answer_and_a_passed_deadline_are_unknown(
    mock: RunningMock, connector: ServiceNowConnector
) -> None:
    doc_id = connector.doc_id(_sys_id(1))
    assert _check(connector, doc_id, deadline_monotonic=time.monotonic() - 1) == {
        doc_id: AccessResult.UNKNOWN
    }
    assert mock.client.get("/_mock/stats").json()["requests_by_route"] == {}
    mock.client.post(
        "/_mock/faults", json={"match": {"table": "kb_knowledge"}, "delay_s": 3}
    ).raise_for_status()
    started = time.monotonic()
    assert _check(connector, doc_id, deadline_monotonic=started + 0.5) == {
        doc_id: AccessResult.UNKNOWN
    }
    assert time.monotonic() - started < 2.5


def test_hierarchy_nodes(connector: ServiceNowConnector) -> None:
    it_kb = connector.knowledge_base_node_id(IT_KB)
    hr_kb = connector.knowledge_base_node_id(HR_KB)
    old_kb = connector.knowledge_base_node_id(OLD_KB)
    category = connector.category_node_id(CATEGORY)
    other = "https://other.service-now.com/api/now/table/kb_category/" + "d" * 32
    assert connector.check_hierarchy_node_access(
        [it_kb, hr_kb, old_kb, category, other]
    ) == {
        it_kb: AccessResult.GRANTED,
        hr_kb: AccessResult.REVOKED,
        old_kb: AccessResult.REVOKED,
        category: AccessResult.GRANTED,
        other: AccessResult.UNKNOWN,
    }


def test_token_mode_reads_as_the_user_without_a_credential(
    connector: ServiceNowConnector,
) -> None:
    """The gateway never reads the empty credential of the token mode."""
    knowledge_bases = connector.ops.list_knowledge_bases()
    assert [kb.sys_id for kb in knowledge_bases] == [IT_KB]
