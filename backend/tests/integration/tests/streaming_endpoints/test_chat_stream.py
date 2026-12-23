import time

from onyx.configs.constants import MessageType
from onyx.context.search.models import BaseFilters, Tag
from onyx.tools.models import ToolOptions
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.llm_provider import LLMProviderManager
from tests.integration.common_utils.managers.mock_llm import (
    MockLLMScript,
    tool_call_reply,
)
from tests.integration.common_utils.test_models import DATestUser, SimpleTestDocument
from tests.integration.conftest import DocumentBuilderType
from tests.integration.mock_services.mock_llm_server.models import (
    Reply,
    RequestConditions,
    ToolCall,
)

TERMINATED_RESPONSE_MESSAGE = (
    "Response was terminated prior to completion, try regenerating."
)

LOADING_RESPONSE_MESSAGE = "Message is loading... Please refresh the page soon."


def test_send_two_messages(admin_user: DATestUser, basic_user: DATestUser) -> None:
    # The test makes its own default model: pytest-split can run it before any
    # other test in its job has made one.
    LLMProviderManager.create(user_performing_action=admin_user)

    test_chat_session = ChatSessionManager.create(
        persona_id=0,  # Use default persona
        description="Test chat session for multiple messages",
        user_performing_action=basic_user,
    )

    response = ChatSessionManager.send_message(
        chat_session_id=test_chat_session.id,
        message="hello",
        user_performing_action=basic_user,
    )
    assert response.error is None, "Chat response should not have an error"
    assert len(response.full_message) > 0, "Chat response should not be empty"

    # Verify that the chat session can be retrieved before deletion
    chat_history = ChatSessionManager.get_chat_history(
        chat_session=test_chat_session,
        user_performing_action=basic_user,
    )
    assert len(chat_history) == 3, (
        "Chat session should have 1 system message, 1 user message, and 1 assistant message"
    )

    response2 = ChatSessionManager.send_message(
        chat_session_id=test_chat_session.id,
        message="hello again",
        user_performing_action=basic_user,
        parent_message_id=response.assistant_message_id,
    )

    assert response2.error is None, "Chat response should not have an error"
    assert len(response2.full_message) > 0, "Chat response should not be empty"

    # Verify that the chat session can be retrieved before deletion
    chat_history2 = ChatSessionManager.get_chat_history(
        chat_session=test_chat_session,
        user_performing_action=basic_user,
    )
    assert len(chat_history2) == 5, (
        "Chat session should have 1 system message, 2 user messages, and 2 assistant messages"
    )


def test_send_message_simple_with_history(
    admin_user: DATestUser,
) -> None:
    LLMProviderManager.create(user_performing_action=admin_user)

    test_chat_session = ChatSessionManager.create(user_performing_action=admin_user)

    response = ChatSessionManager.send_message(
        chat_session_id=test_chat_session.id,
        message="this is a test message",
        user_performing_action=admin_user,
    )

    assert response.error is None, "Chat response should not have an error"
    assert len(response.full_message) > 0


def test_send_message__basic_searches(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    document_builder: DocumentBuilderType,
    mock_llm: MockLLMScript,
) -> None:
    # Every seeded document has the title "Test Document <random id>", which is
    # part of the embedded text. The query needs words that only the short
    # document has: with "test", the random ids decide the ranking.
    SEARCH_QUERY = "parental leave policy"
    MESSAGE = f"run a search for '{SEARCH_QUERY}'. Use the internal search tool."
    SHORT_DOC_CONTENT = "The parental leave policy gives sixteen weeks."
    LONG_DOC_CONTENT = "blah blah blah blah" * 100

    # OpenSearch is not reset between tests, so search only the documents that
    # this test seeds.
    def only(*docs: SimpleTestDocument) -> ToolOptions:
        return ToolOptions(
            internal_search_filters=BaseFilters(
                tags=[Tag(tag_key="document_id", tag_value=doc.id) for doc in docs]
            )
        )

    searches = [
        ToolCall(
            id=f"call_search_{n}",
            name="internal_search",
            arguments={"queries": [SEARCH_QUERY]},
        )
        for n in (1, 2)
    ]
    mock_llm.conversation(
        "chat",
        *(
            reply
            for search in searches
            for reply in (
                tool_call_reply(search),
                Reply(
                    text="Search done.",
                    conditions=RequestConditions(has_results_for=[search.id]),
                ),
            )
        ),
    )
    # Query expansion and the other search steps without tools get the query
    # back, so they add no other words to the ranking.
    mock_llm.conversation(
        "search steps",
        *[Reply(text=SEARCH_QUERY, required=False)] * 20,
        conditions=RequestConditions(has_tools=False),
    )

    short_doc = document_builder([SHORT_DOC_CONTENT])[0]

    test_chat_session = ChatSessionManager.create(user_performing_action=admin_user)
    response = ChatSessionManager.send_message(
        chat_session_id=test_chat_session.id,
        message=MESSAGE,
        user_performing_action=admin_user,
        tool_options=only(short_doc),
    )
    assert response.error is None, "Chat response should not have an error"
    assert response.top_documents is not None
    assert [d.document_id for d in response.top_documents] == [short_doc.id]

    # make sure this doc is really long so that it will be split into multiple chunks
    long_doc = document_builder([LONG_DOC_CONTENT])[0]

    test_chat_session = ChatSessionManager.create(user_performing_action=admin_user)
    response = ChatSessionManager.send_message(
        chat_session_id=test_chat_session.id,
        message=MESSAGE,
        user_performing_action=admin_user,
        tool_options=only(short_doc, long_doc),
    )
    assert response.error is None, "Chat response should not have an error"
    assert response.top_documents is not None
    assert [d.document_id for d in response.top_documents] == [
        short_doc.id,
        long_doc.id,
    ]


def test_send_message_disconnect_and_cleanup(
    admin_user: DATestUser,
) -> None:
    """
    Test that when a client disconnects mid-stream:
    1. Client sends a message and disconnects after receiving just 1 packet
    2. Client checks to see that their message ends up completed

    Note: There is an interim period (between disconnect and checkup) where we expect
    to see some sort of 'loading' message.
    """
    LLMProviderManager.create(user_performing_action=admin_user)

    test_chat_session = ChatSessionManager.create(user_performing_action=admin_user)

    # Send a message and disconnect after receiving just 1 packet
    ChatSessionManager.send_message_with_disconnect(
        chat_session_id=test_chat_session.id,
        message="What are some important events that happened today?",
        user_performing_action=admin_user,
        disconnect_after_packets=1,
    )

    increment_seconds = 1
    max_seconds = 60
    msg = TERMINATED_RESPONSE_MESSAGE

    for _ in range(max_seconds // increment_seconds):
        time.sleep(increment_seconds)

        chat_history = ChatSessionManager.get_chat_history(
            chat_session=test_chat_session,
            user_performing_action=admin_user,
        )

        assistant_message = None
        for chat_obj in chat_history:
            if chat_obj.message_type == MessageType.ASSISTANT:
                assistant_message = chat_obj
                break

        assert assistant_message is not None, "Assistant message should exist"
        msg = assistant_message.message

        if msg != TERMINATED_RESPONSE_MESSAGE and msg != LOADING_RESPONSE_MESSAGE:
            break

    assert msg != TERMINATED_RESPONSE_MESSAGE and msg != LOADING_RESPONSE_MESSAGE, (
        f"Assistant message should no longer be the terminated response message after cleanup, got: {msg}"
    )
