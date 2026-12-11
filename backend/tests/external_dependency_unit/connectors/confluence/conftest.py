import os
from typing import Any

import pytest

from tests.utils.secret_names import TestSecret


@pytest.fixture
def confluence_connector_config() -> dict[str, Any]:
    url_base = os.environ.get("CONFLUENCE_TEST_SPACE_URL")
    space_key = os.environ.get("CONFLUENCE_SPACE_KEY")
    page_id = os.environ.get("CONFLUENCE_PAGE_ID")
    is_cloud = os.environ.get("CONFLUENCE_IS_CLOUD", "true").lower() == "true"

    assert url_base, "CONFLUENCE_URL environment variable is required"

    return {
        "wiki_base": url_base,
        "is_cloud": is_cloud,
        "space": space_key or "",
        "page_id": page_id or "",
    }


@pytest.fixture
def confluence_credential_json(
    test_secrets: dict[TestSecret, str],
) -> dict[str, Any]:
    username = os.environ.get("CONFLUENCE_USER_NAME")

    assert username, "CONFLUENCE_USER_NAME environment variable is required"

    return {
        "confluence_username": username,
        "confluence_access_token": test_secrets[TestSecret.CONFLUENCE_ACCESS_TOKEN],
    }
