import json
import time
from pathlib import Path
from typing import cast

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.models import Document, HierarchyNode
from onyx.connectors.zendesk.connector import ZendeskConnector
from tests.daily.connectors.utils import load_all_from_connector
from tests.utils.secret_names import TestSecret

pytestmark = pytest.mark.secrets(
    TestSecret.ZENDESK_SUBDOMAIN,
    TestSecret.ZENDESK_EMAIL,
    TestSecret.ZENDESK_TOKEN,
    TestSecret.ZENDESK_CLIENT_ID,
    TestSecret.ZENDESK_CLIENT_SECRET,
)


def load_test_data(file_name: str = "test_zendesk_data.json") -> dict[str, dict]:
    current_dir = Path(__file__).parent
    with open(current_dir / file_name, "r") as f:
        return json.load(f)


@pytest.fixture(params=["oauth_client", "api_token"])
def auth_method(request: pytest.FixtureRequest) -> str:
    return cast(str, request.param)


@pytest.fixture
def zendesk_article_connector(
    test_secrets: dict[TestSecret, str], auth_method: str
) -> ZendeskConnector:
    connector = ZendeskConnector(content_type="articles")
    connector.load_credentials(get_credentials(test_secrets, auth_method))
    return connector


def get_credentials(
    test_secrets: dict[TestSecret, str], auth_method: str
) -> dict[str, str]:
    if auth_method == "oauth_client":
        return {
            "authentication_method": auth_method,
            "zendesk_subdomain": test_secrets[TestSecret.ZENDESK_SUBDOMAIN],
            "zendesk_client_id": test_secrets[TestSecret.ZENDESK_CLIENT_ID],
            "zendesk_client_secret": test_secrets[TestSecret.ZENDESK_CLIENT_SECRET],
        }
    return {
        "authentication_method": auth_method,
        "zendesk_subdomain": test_secrets[TestSecret.ZENDESK_SUBDOMAIN],
        "zendesk_email": test_secrets[TestSecret.ZENDESK_EMAIL],
        "zendesk_token": test_secrets[TestSecret.ZENDESK_TOKEN],
    }


@pytest.mark.xfail(
    reason=(
        "Cannot get Zendesk developer account to ensure zendesk account does not expire after 2 weeks"
    )
)
@pytest.mark.parametrize("content_type", ["articles", "tickets"])
def test_zendesk_connector_basic(
    test_secrets: dict[TestSecret, str], auth_method: str, content_type: str
) -> None:
    connector = ZendeskConnector(content_type=content_type)
    connector.load_credentials(get_credentials(test_secrets, auth_method))
    test_data = load_test_data()
    all_docs: list[Document] = []
    target_test_doc_id: str
    if connector.content_type == "articles":
        target_test_doc_id = f"article:{test_data['article']['id']}"
    else:
        target_test_doc_id = f"zendesk_ticket_{test_data['ticket']['id']}"

    target_doc: Document | None = None

    for doc in load_all_from_connector(connector, 0, time.time()).documents:
        all_docs.append(doc)
        if doc.id == target_test_doc_id:
            target_doc = doc
            print(f"target_doc {target_doc}")

    assert len(all_docs) > 0, "No documents were retrieved from the connector"
    assert target_doc is not None, (
        "Target document was not found in the retrieved documents"
    )
    assert target_doc.source == DocumentSource.ZENDESK, "Document source is not ZENDESK"

    if connector.content_type == "articles":
        test_article = test_data["article"]
        assert target_doc.semantic_identifier == test_article["semantic_identifier"]
        assert target_doc.sections[0].link == test_article["sections"][0]["link"]
        assert target_doc.source == test_article["source"]
        assert target_doc.primary_owners is not None
        assert len(target_doc.primary_owners) == 1
        assert (
            target_doc.primary_owners[0].display_name
            == test_article["primary_owners"][0]["display_name"]
        )
        assert (
            target_doc.primary_owners[0].email
            == test_article["primary_owners"][0]["email"]
        )
    else:
        test_ticket = test_data["ticket"]
        assert target_doc.semantic_identifier == test_ticket["semantic_identifier"]
        assert target_doc.sections[0].link == test_ticket["sections"][0]["link"]
        assert target_doc.source == test_ticket["source"]
        assert target_doc.metadata["status"] == test_ticket["metadata"]["status"]
        assert target_doc.metadata["priority"] == test_ticket["metadata"]["priority"]
        assert target_doc.metadata["tags"] == test_ticket["metadata"]["tags"]
        assert (
            target_doc.metadata["ticket_type"] == test_ticket["metadata"]["ticket_type"]
        )


@pytest.mark.xfail(
    reason=(
        "Cannot get Zendesk developer account to ensure zendesk account does not expire after 2 weeks"
    )
)
def test_zendesk_connector_slim(zendesk_article_connector: ZendeskConnector) -> None:
    all_full_doc_ids = set()
    for doc in load_all_from_connector(
        zendesk_article_connector, 0, time.time()
    ).documents:
        all_full_doc_ids.add(doc.id)

    all_slim_doc_ids = set()
    for slim_doc_batch in zendesk_article_connector.retrieve_all_slim_docs_perm_sync():
        all_slim_doc_ids.update(
            [doc.id for doc in slim_doc_batch if not isinstance(doc, HierarchyNode)]
        )

    assert all_full_doc_ids.issubset(all_slim_doc_ids), (
        f"Full doc IDs {all_full_doc_ids} not subset of slim doc IDs {all_slim_doc_ids}"
    )
