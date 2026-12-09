import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.models import Document, HierarchyNode
from onyx.connectors.salesforce.connector import SalesforceConnector
from onyx.connectors.salesforce.utils import ACCOUNT_OBJECT_TYPE
from tests.utils.secret_names import TestSecret

pytestmark = pytest.mark.secrets(
    TestSecret.SF_PASSWORD,
    TestSecret.SF_SECURITY_TOKEN,
)


def extract_key_value_pairs_to_set(
    list_of_unparsed_key_value_strings: list[str],
) -> set[str]:
    set_of_key_value_pairs = set()
    for string_key_value_pairs in list_of_unparsed_key_value_strings:
        list_of_parsed_key_values = string_key_value_pairs.split("\n")
        for key_value_pair in list_of_parsed_key_values:
            set_of_key_value_pairs.add(key_value_pair.strip())
    return set_of_key_value_pairs


def _load_reference_data(
    file_name: str = "test_salesforce_data.json",
) -> dict[str, str | list[str] | dict[str, Any] | list[dict[str, Any]]]:
    current_dir = Path(__file__).parent
    with open(current_dir / file_name, "r") as f:
        return json.load(f)


@pytest.fixture
def salesforce_connector(
    test_secrets: dict[TestSecret, str],
) -> SalesforceConnector:
    connector = SalesforceConnector(
        requested_objects=[ACCOUNT_OBJECT_TYPE, "Contact", "Opportunity"],
    )

    username = os.environ["SF_USERNAME"]
    password = test_secrets[TestSecret.SF_PASSWORD]
    security_token = test_secrets[TestSecret.SF_SECURITY_TOKEN]

    connector.load_credentials(
        {
            "sf_username": username,
            "sf_password": password,
            "sf_security_token": security_token,
        }
    )
    return connector


@pytest.mark.skip(
    reason=(
        "Credentials change over time, so this test will fail if run when the credentials expire."
    )
)
def test_salesforce_connector_basic(salesforce_connector: SalesforceConnector) -> None:
    test_data = _load_reference_data()
    target_test_doc: Document | None = None
    all_docs: list[Document] = []
    for doc_batch in salesforce_connector.load_from_state():
        for doc in doc_batch:
            if isinstance(doc, HierarchyNode):
                continue
            all_docs.append(doc)
            if doc.id == test_data["id"]:
                target_test_doc = doc
                break

    # The number of docs here seems to change actively so do a very loose check
    # as of 2025-03-28 it was around 32472
    assert len(all_docs) > 32000
    assert len(all_docs) < 40000

    assert target_test_doc is not None

    received_links: set[str] = set()
    received_text: list[str] = []

    for section in target_test_doc.sections:
        assert section.link
        assert section.text
        received_links.add(section.link)
        received_text.append(section.text)

    expected_links = set(test_data["expected_links"])
    assert received_links == expected_links

    expected_text = test_data["expected_text"]
    if not isinstance(expected_text, list):
        raise ValueError("Expected text is not a list")

    unparsed_expected_key_value_pairs: list[str] = cast(list[str], expected_text)
    received_key_value_pairs = extract_key_value_pairs_to_set(received_text)
    expected_key_value_pairs = extract_key_value_pairs_to_set(
        unparsed_expected_key_value_pairs
    )
    assert received_key_value_pairs == expected_key_value_pairs

    assert target_test_doc.source == DocumentSource.SALESFORCE
    assert target_test_doc.semantic_identifier == test_data["semantic_identifier"]
    assert target_test_doc.metadata == test_data["metadata"]

    assert target_test_doc.primary_owners is not None
    primary_owner = target_test_doc.primary_owners[0]
    expected_primary_owner = test_data["primary_owners"]
    assert isinstance(expected_primary_owner, dict)
    assert primary_owner.email == expected_primary_owner["email"]
    assert primary_owner.first_name == expected_primary_owner["first_name"]
    assert primary_owner.last_name == expected_primary_owner["last_name"]

    secondary_owners = (
        [owner.model_dump() for owner in target_test_doc.secondary_owners]
        if target_test_doc.secondary_owners
        else None
    )
    assert secondary_owners == test_data["secondary_owners"]
    assert target_test_doc.title == test_data["title"]


@pytest.mark.skip(
    reason=(
        "All Salesforce tests need to be re-thought + made less flakey. "
        "We need to handle credential resets + the rate limits (move to a smaller dataset)"
    )
)
def test_salesforce_connector_poll_source(
    salesforce_connector: SalesforceConnector,
) -> None:
    intermediate_time = datetime(
        2024, 6, 3, 0, 0, 0, tzinfo=timezone.utc
    )  # roughly 92 docs

    # intermediate_time = datetime(2024, 7, 1, 0, 0, 0, tzinfo=timezone.utc)  # roughly 1100 to 1200 docs

    all_docs_1: list[Document] = []
    for doc_batch in salesforce_connector.poll_source(0, intermediate_time.timestamp()):
        for doc in doc_batch:
            if isinstance(doc, HierarchyNode):
                continue
            all_docs_1.append(doc)

    len_1 = len(all_docs_1)

    assert len_1 > 85 and len_1 < 100
    print(f"all_docs_1 length: {len(all_docs_1)}")

    # leave this out for the moment because it's slow to process 30k docs
    # all_docs_2: list[Document] = []
    # for doc_batch in salesforce_connector.poll_source(
    #     intermediate_time.timestamp(), time.time()
    # ):
    #     for doc in doc_batch:
    #         all_docs_2.append(doc)


@pytest.mark.skip(
    reason=(
        "Credentials change over time, so this test will fail if run when the credentials expire."
    )
)
def test_salesforce_connector_slim(salesforce_connector: SalesforceConnector) -> None:
    all_full_doc_ids = set()
    for doc_batch in salesforce_connector.load_from_state():
        all_full_doc_ids.update(
            [doc.id for doc in doc_batch if not isinstance(doc, HierarchyNode)]
        )

    all_slim_doc_ids = set()
    for slim_doc_batch in salesforce_connector.retrieve_all_slim_docs_perm_sync():
        all_slim_doc_ids.update(
            [doc.id for doc in slim_doc_batch if not isinstance(doc, HierarchyNode)]
        )

    assert all_full_doc_ids.issubset(all_slim_doc_ids)
