"""The wait and seed helpers return when the index shows their writes to a
search, also when the index does not refresh on its own."""

from collections.abc import Generator
from uuid import uuid4

import pytest

from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.document_index import DocumentIndexClient
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.cc_pair import CCPairManager
from tests.integration.common_utils.managers.document import DocumentManager
from tests.integration.common_utils.managers.document_set import DocumentSetManager
from tests.integration.common_utils.test_models import (
    DATestAPIKey,
    DATestLLMProvider,
    DATestUser,
)


@pytest.fixture
def no_automatic_refresh(
    document_index_client: DocumentIndexClient,
    llm_provider: DATestLLMProvider,  # noqa: ARG001
) -> Generator[None, None, None]:
    indices = document_index_client.opensearch.indices
    index_name = document_index_client.index_name
    previous = (
        indices.get_settings(index=index_name, name="index.refresh_interval")
        .get(index_name, {})
        .get("settings", {})
        .get("index", {})
        .get("refresh_interval")
    )
    indices.put_settings(index=index_name, body={"index": {"refresh_interval": "-1"}})
    try:
        yield
    finally:
        indices.put_settings(
            index=index_name, body={"index": {"refresh_interval": previous}}
        )


def _found(content: str, user: DATestUser, **filters: object) -> bool:
    response = client.post(
        f"{API_SERVER_URL}/search",
        json={"query": content, "skip_query_expansion": True, **filters},
        headers=user.headers,
    )
    response.raise_for_status()
    return any(content in result["content"] for result in response.json()["results"])


def test_a_seeded_document_is_searchable_when_the_seed_returns(
    admin_user: DATestUser,
    api_key: DATestAPIKey,
    no_automatic_refresh: None,  # noqa: ARG001
) -> None:
    cc_pair = CCPairManager.create_from_scratch(user_performing_action=admin_user)
    content = f"seeded index visibility {uuid4().hex}"

    DocumentManager.seed_doc_with_content(cc_pair, content, api_key)

    assert _found(content, admin_user)


def test_a_document_set_is_searchable_when_its_sync_returns(
    admin_user: DATestUser,
    api_key: DATestAPIKey,
    no_automatic_refresh: None,  # noqa: ARG001
) -> None:
    cc_pair = CCPairManager.create_from_scratch(user_performing_action=admin_user)
    content = f"document set index visibility {uuid4().hex}"
    DocumentManager.seed_doc_with_content(cc_pair, content, api_key)
    document_set = DocumentSetManager.create(
        cc_pair_ids=[cc_pair.id], user_performing_action=admin_user
    )

    DocumentSetManager.wait_for_sync(
        user_performing_action=admin_user, document_sets_to_check=[document_set]
    )

    assert _found(content, admin_user, document_sets=[document_set.name])
