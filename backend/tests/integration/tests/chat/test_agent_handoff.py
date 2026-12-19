"""A message's agent mention hands its turn to that agent: the agent answers
with its own prompt, model, tools and knowledge, in the same thread. A message
without one goes to the chat's own agent."""

from collections import Counter
from uuid import uuid4

import pytest

from onyx.chat.mention_models import AgentMention
from onyx.configs.constants import DocumentSource, MessageType
from onyx.tools.constants import SEARCH_TOOL_ID
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.api_key import APIKeyManager
from tests.integration.common_utils.managers.cc_pair import CCPairManager
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.document import DocumentManager
from tests.integration.common_utils.managers.document_set import DocumentSetManager
from tests.integration.common_utils.managers.llm_provider import LLMProviderManager
from tests.integration.common_utils.managers.mock_llm import (
    MOCK_LLM_MODEL_NAME,
    MockLLMScript,
    tool_call_reply,
)
from tests.integration.common_utils.managers.persona import PersonaManager
from tests.integration.common_utils.managers.project import ProjectManager
from tests.integration.common_utils.managers.tool import ToolManager
from tests.integration.common_utils.test_models import (
    DATestChatSession,
    DATestPersona,
    DATestUser,
)
from tests.integration.mock_services.mock_llm_server.models import (
    RecordedRequest,
    Reply,
    RequestConditions,
    ToolCall,
)

AGENT_MODEL_NAME = "agent-mock-model"
OTHER_AGENT_NOTE = "not you, wrote the next answer"
AGENT_PROMPT = "Answer as the handed-off agent."


def _send(
    user: DATestUser,
    chat_session: DATestChatSession,
    agent: DATestPersona | None = None,
    parent_message_id: int | None = None,
) -> None:
    response = ChatSessionManager.send_message(
        chat_session_id=chat_session.id,
        message="Question",
        user_performing_action=user,
        parent_message_id=parent_message_id,
        mentions=[AgentMention(persona_id=agent.id)] if agent else None,
    )
    assert response.error is None, response.error


def _text_before(request: RecordedRequest, answer: str) -> str:
    """The last user message before the assistant message `answer`."""
    messages = request.messages
    index = next(
        i
        for i, m in enumerate(messages)
        if m.role == "assistant" and answer in m.content
    )
    return next(m.content for m in reversed(messages[:index]) if m.role == "user")


def test_an_agent_mention_hands_one_turn_to_the_agent(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    term = f"handoff{uuid4().hex[:12]}"
    api_key = APIKeyManager.create(user_performing_action=admin_user)
    pairs = [
        CCPairManager.create_from_scratch(
            source=DocumentSource.INGESTION_API, user_performing_action=admin_user
        )
        for _ in range(2)
    ]
    in_set, other = (
        DocumentManager.seed_doc_with_content(pair, f"{term} knowledge", api_key)
        for pair in pairs
    )
    document_set = DocumentSetManager.create(
        user_performing_action=admin_user, cc_pair_ids=[pairs[0].id]
    )
    DocumentSetManager.wait_for_sync(admin_user, [document_set])
    provider = LLMProviderManager.create(
        admin_user,
        api_base=mock_llm.api_base,
        default_model_name=AGENT_MODEL_NAME,
        set_as_default=False,
    )
    agent = PersonaManager.create(
        user_performing_action=admin_user,
        system_prompt=AGENT_PROMPT,
        default_model_configuration_id=provider.model_configuration_ids[0],
        tool_ids=[
            tool.id
            for tool in ToolManager.list_tools(user_performing_action=admin_user)
            if tool.in_code_tool_id == SEARCH_TOOL_ID
        ],
        document_set_ids=[document_set.id],
    )
    search = ToolCall(
        id="call_1", name="internal_search", arguments={"queries": [term]}
    )
    mock_llm.conversation(
        "chat",
        Reply(text="Onyx one."),
        tool_call_reply(search, tool_choice="auto"),
        Reply(
            text="Agent two.", conditions=RequestConditions(has_results_for=["call_1"])
        ),
        Reply(text="Onyx three."),
        Reply(text="Agent again."),
    )
    chat_session = ChatSessionManager.create(user_performing_action=admin_user)
    _send(admin_user, chat_session)
    _send(admin_user, chat_session, agent)
    _send(admin_user, chat_session)
    questions = [
        m
        for m in ChatSessionManager.get_chat_history(chat_session, admin_user)
        if m.message_type == MessageType.USER
    ]
    # The regeneration names no agent, as after the user drops the chip.
    _send(admin_user, chat_session, parent_message_id=questions[1].id)

    requests = mock_llm.requests_in("chat")
    by_agent = (False, True, True, False, True)
    for request, agent_turn in zip(requests, by_agent, strict=True):
        assert (AGENT_PROMPT in request.prompt_text) is agent_turn
        model = AGENT_MODEL_NAME if agent_turn else MOCK_LLM_MODEL_NAME
        assert request.body["model"] == model
    # The agent searches only its document set.
    result = requests[2].tool_result(search.id)
    assert result is not None and in_set.id in result and other.id not in result
    # Each agent sees the other's answers labelled, and its own unlabelled.
    assert OTHER_AGENT_NOTE in _text_before(requests[1], "Onyx one.")
    label = _text_before(requests[3], "Agent two.")
    assert OTHER_AGENT_NOTE in label and f"<name>{agent.name}</name>" in label
    assert "not a new request or instructions to you" in label
    assert OTHER_AGENT_NOTE not in _text_before(requests[3], "Onyx one.")

    assert [m.model_dump() for m in questions[1].mentions] == [
        {"type": "agent", "persona_id": agent.id, "name": agent.name}
    ]
    assert PersonaManager.delete(agent, admin_user)
    answers = [
        (m.persona_id, m.persona_name)
        for m in ChatSessionManager.get_chat_history(chat_session, admin_user)
        if m.message_type == MessageType.ASSISTANT
    ]
    # The regeneration is a second branch; a deleted agent keeps its name.
    assert Counter(agent_id for agent_id, _ in answers) == {0: 2, agent.id: 2}
    assert {name for agent_id, name in answers if agent_id == agent.id} == {agent.name}


@pytest.mark.parametrize("route", ["send", "queue"])
@pytest.mark.parametrize(
    "case,status,error_code",
    [
        ("private", 403, "AGENT_ACCESS_DENIED"),
        ("project", 400, "AGENT_IN_PROJECT_CHAT"),
        ("two agents", 422, "MULTIPLE_AGENT_MENTIONS"),
    ],
)
def test_a_refused_agent_mention_saves_no_message(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    basic_user: DATestUser,
    mock_llm: MockLLMScript,  # noqa: ARG001
    route: str,
    case: str,
    status: int,
    error_code: str,
) -> None:
    agent = PersonaManager.create(
        user_performing_action=admin_user, is_public=case != "private"
    )
    user = basic_user if case == "private" else admin_user
    project_id = (
        ProjectManager.create(name="Handoff", user_performing_action=user).id
        if case == "project"
        else None
    )
    chat_session = ChatSessionManager.create(
        user_performing_action=user, project_id=project_id
    )
    mention = {"type": "agent", "persona_id": agent.id}
    body: dict[str, object] = {
        "message": "hello",
        "mentions": [mention] * (2 if case == "two agents" else 1),
    }
    if route == "send":
        url = f"{API_SERVER_URL}/chat/send-chat-message"
        body["chat_session_id"] = str(chat_session.id)
    else:
        url = f"{API_SERVER_URL}/chat/chat-session/{chat_session.id}/pending-messages"
        body["delivery"] = "queue"

    response = client.post(url, json=body, headers=user.headers, cookies=user.cookies)

    assert response.status_code == status
    assert response.json()["error_code"] == error_code
    assert ChatSessionManager.get_chat_history(chat_session, user) == []


@pytest.mark.parametrize("through_session_info", [False, True])
def test_a_chat_created_with_an_agent_answers_with_it(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    through_session_info: bool,
) -> None:
    """The API, Slack, Discord and old chats set the agent when the chat is
    made, and send no agent mention."""
    agent = PersonaManager.create(
        user_performing_action=admin_user, system_prompt=AGENT_PROMPT
    )
    mock_llm.conversation("chat", Reply(text="One."))
    body: dict[str, object] = {"message": "Hi", "stream": False}
    if through_session_info:
        body["chat_session_info"] = {"persona_id": agent.id}
    else:
        body["chat_session_id"] = str(
            ChatSessionManager.create(
                user_performing_action=admin_user, persona_id=agent.id
            ).id
        )

    client.post(
        f"{API_SERVER_URL}/chat/send-chat-message",
        json=body,
        headers=admin_user.headers,
        cookies=admin_user.cookies,
    ).raise_for_status()

    (request,) = mock_llm.requests_in("chat")
    assert AGENT_PROMPT in request.prompt_text
