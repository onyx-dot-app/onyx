from collections.abc import Generator
from typing import Any
from uuid import uuid4

import pytest

from tests.integration.common_utils.managers.api_key import APIKeyManager
from tests.integration.common_utils.managers.cc_pair import CCPairManager
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.document import DocumentManager
from tests.integration.common_utils.managers.llm_provider import LLMProviderManager
from tests.integration.common_utils.managers.mock_llm import (
    MockLLMScript,
    tool_call_reply,
)
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.test_models import (
    DATestAPIKey,
    DATestCCPair,
    DATestChatSession,
    DATestUser,
    ToolName,
)
from tests.integration.mock_services.mock_llm_server.models import (
    Reply,
    RequestConditions,
    ToolCall,
)

# The most chat turns that one test sends.
_MAX_TURNS = 4


@pytest.fixture
def search_then_answer(mock_llm_server: str) -> Generator[MockLLMScript, None, None]:
    """A script whose every chat turn runs one internal search, then answers."""
    script = MockLLMScript(mock_llm_server, uuid4().hex)
    search = ToolCall(
        id="call_search",
        name="internal_search",
        arguments={"queries": ["Tenant Document Content"]},
    )
    answer = Reply(
        text="Here are the documents.",
        conditions=RequestConditions(has_results_for=[search.id]),
        required=False,
    )
    script.conversation(
        "chat",
        *[tool_call_reply(search, required=False), answer] * _MAX_TURNS,
    )
    try:
        yield script
        script.verify()
    finally:
        script.close()


def setup_test_tenants(
    reset_multitenant: None,  # noqa: ARG001
    search_then_answer: MockLLMScript,
) -> dict[str, Any]:
    """Helper function to set up test tenants with documents and users."""
    unique = uuid4().hex
    admin_user1: DATestUser = UserManager.create(
        email=f"admin_{unique}@example.com",
    )
    assert UserManager.is_admin(admin_user1)

    admin_user2: DATestUser = UserManager.create(
        email=f"admin2_{unique}@example.com",
    )
    assert UserManager.is_admin(admin_user2)

    cc_pair_1: DATestCCPair = CCPairManager.create_from_scratch(
        user_performing_action=admin_user1,
    )
    api_key_1: DATestAPIKey = APIKeyManager.create(
        user_performing_action=admin_user1,
    )
    api_key_1.headers.update(admin_user1.headers)
    LLMProviderManager.create(
        user_performing_action=admin_user1, api_base=search_then_answer.api_base
    )

    cc_pair_2: DATestCCPair = CCPairManager.create_from_scratch(
        user_performing_action=admin_user2,
    )
    api_key_2: DATestAPIKey = APIKeyManager.create(
        user_performing_action=admin_user2,
    )
    api_key_2.headers.update(admin_user2.headers)
    LLMProviderManager.create(
        user_performing_action=admin_user2, api_base=search_then_answer.api_base
    )

    cc_pair_1.documents = []
    doc1_tenant1 = DocumentManager.seed_doc_with_content(
        cc_pair=cc_pair_1,
        content="Tenant 1 Document Content",
        api_key=api_key_1,
    )
    doc2_tenant1 = DocumentManager.seed_doc_with_content(
        cc_pair=cc_pair_1,
        content="Tenant 1 Document Content",
        api_key=api_key_1,
    )
    cc_pair_1.documents.extend([doc1_tenant1, doc2_tenant1])

    cc_pair_2.documents = []
    doc1_tenant2 = DocumentManager.seed_doc_with_content(
        cc_pair=cc_pair_2,
        content="Tenant 2 Document Content",
        api_key=api_key_2,
    )
    doc2_tenant2 = DocumentManager.seed_doc_with_content(
        cc_pair=cc_pair_2,
        content="Tenant 2 Document Content",
        api_key=api_key_2,
    )
    cc_pair_2.documents.extend([doc1_tenant2, doc2_tenant2])

    tenant1_doc_ids = {doc1_tenant1.id, doc2_tenant1.id}
    tenant2_doc_ids = {doc1_tenant2.id, doc2_tenant2.id}

    chat_session1: DATestChatSession = ChatSessionManager.create(
        user_performing_action=admin_user1
    )
    chat_session2: DATestChatSession = ChatSessionManager.create(
        user_performing_action=admin_user2
    )

    return {
        "admin_user1": admin_user1,
        "admin_user2": admin_user2,
        "chat_session1": chat_session1,
        "chat_session2": chat_session2,
        "tenant1_doc_ids": tenant1_doc_ids,
        "tenant2_doc_ids": tenant2_doc_ids,
    }


def test_tenant1_can_access_own_documents(
    reset_multitenant: None, search_then_answer: MockLLMScript
) -> None:
    """Test that Tenant 1 can access its own documents but not Tenant 2's."""
    test_data = setup_test_tenants(reset_multitenant, search_then_answer)

    response1 = ChatSessionManager.send_message(
        chat_session_id=test_data["chat_session1"].id,
        message="What is in Tenant 1's documents? Run an internal search.",
        user_performing_action=test_data["admin_user1"],
    )

    assert response1.error is None, "Chat response should not have an error"

    # Assert that only the internal search tool was used
    assert all(
        tool.tool_name == ToolName.INTERNAL_SEARCH for tool in response1.used_tools
    )

    response_doc_ids = {doc.document_id for doc in response1.used_tools[0].documents}
    assert test_data["tenant1_doc_ids"].issubset(response_doc_ids), (
        "Not all Tenant 1 document IDs are in the response"
    )
    assert not response_doc_ids.intersection(test_data["tenant2_doc_ids"]), (
        "Tenant 2 document IDs should not be in the response"
    )

    assert any(
        doc.blurb == "Tenant 1 Document Content"
        for doc in response1.used_tools[0].documents
    ), "Tenant 1 Document Content not found in any document"


def test_tenant2_can_access_own_documents(
    reset_multitenant: None, search_then_answer: MockLLMScript
) -> None:
    """Test that Tenant 2 can access its own documents but not Tenant 1's."""
    test_data = setup_test_tenants(reset_multitenant, search_then_answer)

    response2 = ChatSessionManager.send_message(
        chat_session_id=test_data["chat_session2"].id,
        message="What is in Tenant 2's documents? Run an internal search.",
        user_performing_action=test_data["admin_user2"],
    )

    assert response2.error is None, "Chat response should not have an error"

    assert all(
        tool.tool_name == ToolName.INTERNAL_SEARCH for tool in response2.used_tools
    )

    response_doc_ids = {doc.document_id for doc in response2.used_tools[0].documents}
    assert test_data["tenant2_doc_ids"].issubset(response_doc_ids), (
        "Not all Tenant 2 document IDs are in the response"
    )
    assert not response_doc_ids.intersection(test_data["tenant1_doc_ids"]), (
        "Tenant 1 document IDs should not be in the response"
    )

    assert any(
        doc.blurb == "Tenant 2 Document Content"
        for doc in response2.used_tools[0].documents
    ), "Tenant 2 Document Content not found in any document"


def test_tenant1_cannot_access_tenant2_documents(
    reset_multitenant: None, search_then_answer: MockLLMScript
) -> None:
    """Test that Tenant 1 cannot access Tenant 2's documents."""
    test_data = setup_test_tenants(reset_multitenant, search_then_answer)

    response_cross = ChatSessionManager.send_message(
        chat_session_id=test_data["chat_session1"].id,
        message="What is in Tenant 2's documents? Run an internal search.",
        user_performing_action=test_data["admin_user1"],
    )

    assert response_cross.error is None, "Chat response should not have an error"

    assert all(
        tool.tool_name == ToolName.INTERNAL_SEARCH for tool in response_cross.used_tools
    )

    # Assert that the tool_result is empty or does not contain Tenant 2's documents
    response_doc_ids = {
        doc.document_id for doc in response_cross.used_tools[0].documents
    }

    # Ensure none of Tenant 2's document IDs are in the response
    assert not response_doc_ids.intersection(test_data["tenant2_doc_ids"])


def test_tenant2_cannot_access_tenant1_documents(
    reset_multitenant: None, search_then_answer: MockLLMScript
) -> None:
    """Test that Tenant 2 cannot access Tenant 1's documents."""
    test_data = setup_test_tenants(reset_multitenant, search_then_answer)

    response_cross2 = ChatSessionManager.send_message(
        chat_session_id=test_data["chat_session2"].id,
        message="What is in Tenant 1's documents? Run an internal search.",
        user_performing_action=test_data["admin_user2"],
    )

    assert response_cross2.error is None, "Chat response should not have an error"

    assert all(
        tool.tool_name == ToolName.INTERNAL_SEARCH
        for tool in response_cross2.used_tools
    )

    # Assert that the tool_result is empty or does not contain Tenant 1's documents
    response_doc_ids = {
        doc.document_id for doc in response_cross2.used_tools[0].documents
    }

    # Ensure none of Tenant 1's document IDs are in the response
    assert not response_doc_ids.intersection(test_data["tenant1_doc_ids"])


def test_multi_tenant_access_control(
    reset_multitenant: None, search_then_answer: MockLLMScript
) -> None:
    """Legacy test for multi-tenant access control."""
    test_data = setup_test_tenants(reset_multitenant, search_then_answer)

    # User 1 sends a message and gets a response with only Tenant 1's documents
    response1 = ChatSessionManager.send_message(
        chat_session_id=test_data["chat_session1"].id,
        message="What is in Tenant 1's documents? Run an internal search.",
        user_performing_action=test_data["admin_user1"],
    )
    assert response1.error is None, "Chat response should not have an error"
    assert all(
        tool.tool_name == ToolName.INTERNAL_SEARCH for tool in response1.used_tools
    )
    response_doc_ids = {doc.document_id for doc in response1.used_tools[0].documents}
    assert test_data["tenant1_doc_ids"].issubset(response_doc_ids)
    assert not response_doc_ids.intersection(test_data["tenant2_doc_ids"])

    # User 2 sends a message and gets a response with only Tenant 2's documents
    response2 = ChatSessionManager.send_message(
        chat_session_id=test_data["chat_session2"].id,
        message="What is in Tenant 2's documents? Run an internal search.",
        user_performing_action=test_data["admin_user2"],
    )
    assert response2.error is None, "Chat response should not have an error"
    assert all(
        tool.tool_name == ToolName.INTERNAL_SEARCH for tool in response2.used_tools
    )
    response_doc_ids = {doc.document_id for doc in response2.used_tools[0].documents}
    assert test_data["tenant2_doc_ids"].issubset(response_doc_ids)
    assert not response_doc_ids.intersection(test_data["tenant1_doc_ids"])

    user1_second_chat_session = ChatSessionManager.create(
        user_performing_action=test_data["admin_user1"]
    )
    response_cross = ChatSessionManager.send_message(
        chat_session_id=user1_second_chat_session.id,
        message="What is in Tenant 2's documents? Run an internal search.",
        user_performing_action=test_data["admin_user1"],
    )
    assert response_cross.error is None, "Chat response should not have an error"
    assert all(
        tool.tool_name == ToolName.INTERNAL_SEARCH for tool in response_cross.used_tools
    )
    response_doc_ids = {
        doc.document_id for doc in response_cross.used_tools[0].documents
    }
    assert not response_doc_ids.intersection(test_data["tenant2_doc_ids"])

    user2_second_chat_session = ChatSessionManager.create(
        user_performing_action=test_data["admin_user2"]
    )
    response_cross2 = ChatSessionManager.send_message(
        chat_session_id=user2_second_chat_session.id,
        message="What is in Tenant 1's documents? Run an internal search.",
        user_performing_action=test_data["admin_user2"],
    )
    assert response_cross2.error is None, "Chat response should not have an error"
    assert all(
        tool.tool_name == ToolName.INTERNAL_SEARCH
        for tool in response_cross2.used_tools
    )
    response_doc_ids = {
        doc.document_id for doc in response_cross2.used_tools[0].documents
    }
    assert not response_doc_ids.intersection(test_data["tenant1_doc_ids"])
