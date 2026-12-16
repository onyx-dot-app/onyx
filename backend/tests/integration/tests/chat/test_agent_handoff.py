"""A message's agent mention hands its turn to that agent: the agent answers
with its own prompt, model, tools and knowledge, in the same thread. A message
without one goes to the chat's own agent."""

from uuid import UUID, uuid4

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
    DATestChatMessage,
    DATestChatSession,
    DATestPersona,
    DATestUser,
)
from tests.integration.mock_services.mock_llm_server.models import (
    Reply,
    RequestConditions,
    ToolCall,
)

AGENT_MODEL_NAME = "agent-mock-model"
OTHER_AGENT_NOTE = "not you, wrote the next answer"


def _agent(
    admin_user: DATestUser,
    *,
    model_configuration_id: int | None = None,
    is_public: bool = True,
    tool_ids: list[int] | None = None,
    document_set_ids: list[int] | None = None,
) -> DATestPersona:
    name = f"agent-{uuid4().hex[:8]}"
    return PersonaManager.create(
        user_performing_action=admin_user,
        name=name,
        system_prompt=f"You are {name}. Answer as {name}.",
        is_public=is_public,
        default_model_configuration_id=model_configuration_id,
        tool_ids=tool_ids,
        document_set_ids=document_set_ids,
    )


def _agent_model_configuration_id(
    admin_user: DATestUser, mock_llm: MockLLMScript
) -> int:
    provider = LLMProviderManager.create(
        admin_user,
        api_base=mock_llm.api_base,
        default_model_name=AGENT_MODEL_NAME,
        set_as_default=False,
    )
    return provider.model_configuration_ids[0]


def _send(
    user: DATestUser,
    chat_session: DATestChatSession,
    message: str,
    agent: DATestPersona | None = None,
    parent_message_id: int | None = None,
) -> None:
    response = ChatSessionManager.send_message(
        chat_session_id=chat_session.id,
        message=message,
        user_performing_action=user,
        parent_message_id=parent_message_id,
        mentions=[AgentMention(persona_id=agent.id)] if agent else None,
    )
    assert response.error is None, response.error


def _history(
    user: DATestUser, chat_session: DATestChatSession
) -> list[DATestChatMessage]:
    return ChatSessionManager.get_chat_history(chat_session, user)


def _answers(messages: list[DATestChatMessage]) -> list[DATestChatMessage]:
    return [m for m in messages if m.message_type == MessageType.ASSISTANT]


def _agent_prompt(agent: DATestPersona) -> str:
    return f"Answer as {agent.name}."


def test_an_agent_mention_answers_with_the_agents_prompt_and_model(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    agent = _agent(
        admin_user,
        model_configuration_id=_agent_model_configuration_id(admin_user, mock_llm),
    )
    mock_llm.conversation(
        "chat", Reply(text="Agent answer."), Reply(text="Onyx answer.")
    )
    chat_session = ChatSessionManager.create(user_performing_action=admin_user)

    _send(admin_user, chat_session, "First question", agent)
    _send(admin_user, chat_session, "Second question")

    agent_request, onyx_request = mock_llm.requests_in("chat")
    assert _agent_prompt(agent) in agent_request.prompt_text
    assert agent_request.body["model"] == AGENT_MODEL_NAME
    # The follow-up names no agent, so the chat's agent, Onyx, answers.
    assert _agent_prompt(agent) not in onyx_request.prompt_text
    assert onyx_request.body["model"] == MOCK_LLM_MODEL_NAME

    messages = _history(admin_user, chat_session)
    agent_answer, onyx_answer = _answers(messages)
    assert agent_answer.persona_id == agent.id
    assert onyx_answer.persona_id == 0
    question = next(m for m in messages if m.message_type == MessageType.USER)
    assert [mention.model_dump() for mention in question.mentions] == [
        {"type": "agent", "persona_id": agent.id, "name": agent.name}
    ]


def test_an_answer_keeps_its_agents_name_after_the_agent_is_deleted(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    agent = _agent(admin_user)
    mock_llm.conversation("chat", Reply(text="Agent answer."))
    chat_session = ChatSessionManager.create(user_performing_action=admin_user)
    _send(admin_user, chat_session, "Question", agent)

    assert PersonaManager.delete(agent, admin_user)

    (answer,) = _answers(_history(admin_user, chat_session))
    assert answer.persona_id == agent.id
    assert answer.persona_name == agent.name


def test_an_agent_mention_searches_the_agents_knowledge(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    term = f"handoff{uuid4().hex[:12]}"
    api_key = APIKeyManager.create(user_performing_action=admin_user)
    in_set_pair, other_pair = (
        CCPairManager.create_from_scratch(
            source=DocumentSource.INGESTION_API, user_performing_action=admin_user
        )
        for _ in range(2)
    )
    in_set = DocumentManager.seed_doc_with_content(
        in_set_pair, f"{term} agent knowledge", api_key
    )
    other = DocumentManager.seed_doc_with_content(
        other_pair, f"{term} other knowledge", api_key
    )
    document_set = DocumentSetManager.create(
        user_performing_action=admin_user, cc_pair_ids=[in_set_pair.id]
    )
    DocumentSetManager.wait_for_sync(admin_user, [document_set])
    search_tool_id = next(
        tool.id
        for tool in ToolManager.list_tools(user_performing_action=admin_user)
        if tool.in_code_tool_id == SEARCH_TOOL_ID
    )
    agent = _agent(
        admin_user, tool_ids=[search_tool_id], document_set_ids=[document_set.id]
    )
    search = ToolCall(
        id="call_search_1", name="internal_search", arguments={"queries": [term]}
    )
    mock_llm.conversation(
        "chat",
        tool_call_reply(search, tool_choice="auto"),
        Reply(
            text="Found it.",
            conditions=RequestConditions(has_results_for=[search.id]),
        ),
    )
    chat_session = ChatSessionManager.create(user_performing_action=admin_user)

    _send(admin_user, chat_session, f"What is {term}?", agent)

    result = mock_llm.requests_in("chat")[-1].tool_result(search.id)
    assert result is not None
    assert in_set.id in result
    assert other.id not in result


def test_a_mention_of_an_agent_the_user_cannot_use_is_refused(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    basic_user: DATestUser,
    mock_llm: MockLLMScript,  # noqa: ARG001
) -> None:
    private_agent = _agent(admin_user, is_public=False)
    chat_session = ChatSessionManager.create(user_performing_action=basic_user)

    response = client.post(
        f"{API_SERVER_URL}/chat/send-chat-message",
        json={
            "message": "hello",
            "chat_session_id": str(chat_session.id),
            "mentions": [{"type": "agent", "persona_id": private_agent.id}],
        },
        headers=basic_user.headers,
        cookies=basic_user.cookies,
    )
    assert response.status_code == 403
    assert response.json()["error_code"] == "AGENT_ACCESS_DENIED"
    pending = client.post(
        f"{API_SERVER_URL}/chat/chat-session/{chat_session.id}/pending-messages",
        json={
            "message": "hello",
            "delivery": "queue",
            "mentions": [{"type": "agent", "persona_id": private_agent.id}],
        },
        headers=basic_user.headers,
        cookies=basic_user.cookies,
    )
    assert pending.status_code == 403
    assert pending.json()["error_code"] == "AGENT_ACCESS_DENIED"
    assert _history(basic_user, chat_session) == []


def test_a_mention_in_a_project_chat_is_refused(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,  # noqa: ARG001
) -> None:
    agent = _agent(admin_user)
    project = ProjectManager.create(name="Handoff", user_performing_action=admin_user)
    chat_session = ChatSessionManager.create(
        user_performing_action=admin_user, project_id=project.id
    )

    response = client.post(
        f"{API_SERVER_URL}/chat/send-chat-message",
        json={
            "message": "hello",
            "chat_session_id": str(chat_session.id),
            "mentions": [{"type": "agent", "persona_id": agent.id}],
        },
        headers=admin_user.headers,
        cookies=admin_user.cookies,
    )
    assert response.status_code == 400
    assert response.json()["error_code"] == "AGENT_IN_PROJECT_CHAT"
    assert _history(admin_user, chat_session) == []


def test_a_message_names_at_most_one_agent(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    first, second = _agent(admin_user), _agent(admin_user)
    chat_session = ChatSessionManager.create(user_performing_action=admin_user)

    response = client.post(
        f"{API_SERVER_URL}/chat/send-chat-message",
        json={
            "message": "hello",
            "chat_session_id": str(chat_session.id),
            "mentions": [
                {"type": "agent", "persona_id": first.id},
                {"type": "agent", "persona_id": second.id},
            ],
        },
        headers=admin_user.headers,
        cookies=admin_user.cookies,
    )
    assert response.status_code == 422
    assert response.json()["error_code"] == "MULTIPLE_AGENT_MENTIONS"
    pending = client.post(
        f"{API_SERVER_URL}/chat/chat-session/{chat_session.id}/pending-messages",
        json={
            "message": "hello",
            "delivery": "queue",
            "mentions": [
                {"type": "agent", "persona_id": first.id},
                {"type": "agent", "persona_id": second.id},
            ],
        },
        headers=admin_user.headers,
        cookies=admin_user.cookies,
    )
    assert pending.status_code == 422
    assert pending.json()["error_code"] == "MULTIPLE_AGENT_MENTIONS"


def test_regenerating_an_agent_answer_uses_the_same_agent(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    agent = _agent(admin_user)
    mock_llm.conversation(
        "chat", Reply(text="First agent answer."), Reply(text="Second agent answer.")
    )
    chat_session = ChatSessionManager.create(user_performing_action=admin_user)
    _send(admin_user, chat_session, "Question", agent)
    question = next(
        m
        for m in _history(admin_user, chat_session)
        if m.message_type == MessageType.USER
    )

    # The regeneration names no agent, as after the user drops the chip.
    _send(admin_user, chat_session, "Question", parent_message_id=question.id)

    _, regenerated = mock_llm.requests_in("chat")
    assert _agent_prompt(agent) in regenerated.prompt_text
    response = client.get(
        f"{API_SERVER_URL}/chat/get-chat-session/{chat_session.id}",
        headers=admin_user.headers,
    )
    response.raise_for_status()
    answers = [
        message["persona_id"]
        for message in response.json()["messages"]
        if message["message_type"] == MessageType.ASSISTANT
    ]
    # The first answer and its regeneration, on two branches.
    assert answers == [agent.id, agent.id]


def test_a_handed_off_agent_sees_the_thread_with_other_agents_labelled(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    agent = _agent(admin_user)
    mock_llm.conversation(
        "chat",
        Reply(text="Onyx answer one."),
        Reply(text="Agent answer two."),
        Reply(text="Onyx answer three."),
    )
    chat_session = ChatSessionManager.create(user_performing_action=admin_user)

    _send(admin_user, chat_session, "Question one")
    _send(admin_user, chat_session, "Question two", agent)
    _send(admin_user, chat_session, "Question three")

    _, agent_request, onyx_request = mock_llm.requests_in("chat")
    # The agent sees Onyx's answer, with a label that another agent wrote it.
    roles = [(m.role, m.content) for m in agent_request.messages]
    onyx_answer = next(
        i
        for i, (role, text) in enumerate(roles)
        if role == "assistant" and "Onyx answer one." in text
    )
    assert OTHER_AGENT_NOTE in roles[onyx_answer - 1][1]
    # Onyx sees the agent's answer, labelled with the agent's name.
    roles = [(m.role, m.content) for m in onyx_request.messages]
    agent_answer = next(
        i
        for i, (role, text) in enumerate(roles)
        if role == "assistant" and "Agent answer two." in text
    )
    label = roles[agent_answer - 1][1]
    assert OTHER_AGENT_NOTE in label and f"<name>{agent.name}</name>" in label
    # Onyx's own earlier answer has no label.
    onyx_answer = next(
        i
        for i, (role, text) in enumerate(roles)
        if role == "assistant" and "Onyx answer one." in text
    )
    assert OTHER_AGENT_NOTE not in roles[onyx_answer - 1][1]


@pytest.mark.parametrize("through_session_info", [False, True])
def test_a_chat_created_with_an_agent_still_answers_with_it(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    through_session_info: bool,
) -> None:
    """The API, Slack, Discord and old chats set the agent when the chat is
    made, and send no agent mention."""
    agent = _agent(admin_user)
    mock_llm.conversation("chat", Reply(text="One."), Reply(text="Two."))
    if through_session_info:
        response = client.post(
            f"{API_SERVER_URL}/chat/send-chat-message",
            json={
                "message": "First",
                "stream": False,
                "chat_session_info": {"persona_id": agent.id},
            },
            headers=admin_user.headers,
            cookies=admin_user.cookies,
        )
        response.raise_for_status()
        chat_session = DATestChatSession(
            id=UUID(response.json()["chat_session_id"]),
            persona_id=agent.id,
            description="",
        )
    else:
        chat_session = ChatSessionManager.create(
            user_performing_action=admin_user, persona_id=agent.id
        )
        _send(admin_user, chat_session, "First")
    _send(admin_user, chat_session, "Second")

    for request in mock_llm.requests_in("chat"):
        assert _agent_prompt(agent) in request.prompt_text
    assert [
        answer.persona_id for answer in _answers(_history(admin_user, chat_session))
    ] == [agent.id, agent.id]
