"""Search in one tenant finds that tenant's documents and never another
tenant's. The search API runs no LLM step by default, so these tests need no
LLM provider: a multi-tenant deployment refuses an LLM API base on the
private network, such as the mock LLM server."""

from typing import Any
from uuid import uuid4

from tests.integration.common_utils.managers.api_key import APIKeyManager
from tests.integration.common_utils.managers.cc_pair import CCPairManager
from tests.integration.common_utils.managers.document import DocumentManager
from tests.integration.common_utils.managers.document_search import (
    DocumentSearchManager,
)
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.test_models import (
    DATestAPIKey,
    DATestCCPair,
    DATestUser,
)

TENANT1_CONTENTS = {"Tenant 1 Document Content A", "Tenant 1 Document Content B"}
TENANT2_CONTENTS = {"Tenant 2 Document Content A", "Tenant 2 Document Content B"}


def _seed_tenant(admin: DATestUser, contents: set[str]) -> None:
    cc_pair: DATestCCPair = CCPairManager.create_from_scratch(
        user_performing_action=admin,
    )
    api_key: DATestAPIKey = APIKeyManager.create(user_performing_action=admin)
    api_key.headers.update(admin.headers)
    cc_pair.documents = [
        DocumentManager.seed_doc_with_content(
            cc_pair=cc_pair, content=content, api_key=api_key
        )
        for content in sorted(contents)
    ]
    DocumentManager.wait_until_searchable(sorted(contents), admin)


def setup_test_tenants(reset_multitenant: None) -> dict[str, Any]:  # noqa: ARG001
    """Two tenants, each with an admin and two documents."""
    unique = uuid4().hex
    admin_user1: DATestUser = UserManager.create(
        email=f"admin_{unique}@example.com",
    )
    assert UserManager.is_admin(admin_user1)

    admin_user2: DATestUser = UserManager.create(
        email=f"admin2_{unique}@example.com",
    )
    assert UserManager.is_admin(admin_user2)

    _seed_tenant(admin_user1, TENANT1_CONTENTS)
    _seed_tenant(admin_user2, TENANT2_CONTENTS)
    return {"admin_user1": admin_user1, "admin_user2": admin_user2}


def _search(query: str, user: DATestUser) -> set[str]:
    return set(DocumentSearchManager.search_documents(query, user))


def test_tenant1_can_access_own_documents(reset_multitenant: None) -> None:
    """Test that Tenant 1 can access its own documents but not Tenant 2's."""
    test_data = setup_test_tenants(reset_multitenant)

    found = _search("Tenant 1 Document Content", test_data["admin_user1"])

    assert TENANT1_CONTENTS <= found, "Not all Tenant 1 documents were found"
    assert not found & TENANT2_CONTENTS, "Tenant 2 documents should not be found"


def test_tenant2_can_access_own_documents(reset_multitenant: None) -> None:
    """Test that Tenant 2 can access its own documents but not Tenant 1's."""
    test_data = setup_test_tenants(reset_multitenant)

    found = _search("Tenant 2 Document Content", test_data["admin_user2"])

    assert TENANT2_CONTENTS <= found, "Not all Tenant 2 documents were found"
    assert not found & TENANT1_CONTENTS, "Tenant 1 documents should not be found"


def test_tenant1_cannot_access_tenant2_documents(reset_multitenant: None) -> None:
    """Test that Tenant 1 cannot access Tenant 2's documents."""
    test_data = setup_test_tenants(reset_multitenant)

    found = _search("Tenant 2 Document Content", test_data["admin_user1"])

    assert not found & TENANT2_CONTENTS


def test_tenant2_cannot_access_tenant1_documents(reset_multitenant: None) -> None:
    """Test that Tenant 2 cannot access Tenant 1's documents."""
    test_data = setup_test_tenants(reset_multitenant)

    found = _search("Tenant 1 Document Content", test_data["admin_user2"])

    assert not found & TENANT1_CONTENTS
