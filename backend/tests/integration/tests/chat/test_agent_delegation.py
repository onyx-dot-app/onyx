"""Onyx calls an agent as a subagent only when the agent turns on
delegation. The child runs with its own agent's prompt, model and knowledge,
searches with the user's permissions, and stops with a clear message when the
user can no longer use the agent."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx2 import HTTPStatusError

from onyx.chat.mention_models import AgentMention
from onyx.configs.constants import DocumentSource, MessageType
from onyx.db.enums import AccessType
from onyx.tools.constants import SEARCH_TOOL_ID
from tests.integration.common_utils.managers.api_key import APIKeyManager
from tests.integration.common_utils.managers.cc_pair import CCPairManager
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.document import DocumentManager
from tests.integration.common_utils.managers.document_set import DocumentSetManager
from tests.integration.common_utils.managers.llm_provider import LLMProviderManager
from tests.integration.common_utils.managers.mock_llm import MockLLMScript
from tests.integration.common_utils.managers.persona import PersonaManager
from tests.integration.common_utils.managers.project import ProjectManager
from tests.integration.common_utils.managers.tool import ToolManager
from tests.integration.common_utils.managers.user_group import UserGroupManager
from tests.integration.common_utils.test_models import DATestPersona, DATestUser
from tests.integration.mock_services.mock_llm_server.models import (
    RecordedRequest,
    Reply,
    RequestConditions,
    ToolCall,
)
from tests.integration.tests.chat.test_agent_handoff import AGENT_MODEL_NAME
from tests.integration.tests.chat.test_pending_messages_and_subagents import (
    WAIT_TIMEOUT_S,
    _agents,
    _detail,
    _texts,
    _wait_until,
)

UNAVAILABLE = "is not available"


def _agent(
    admin_user: DATestUser, *, allow_delegation: bool = True, **options: Any
) -> DATestPersona:
    name = f"delegate-{uuid4().hex[:8]}"
    return PersonaManager.create(
        user_performing_action=admin_user,
        name=name,
        description=f"Answers questions about {name}.",
        system_prompt=f"You are {name}. Answer as {name}.",
        allow_delegation=allow_delegation,
        **options,
    )


def _spawn_description(request: RecordedRequest) -> str:
    return next(
        tool["function"]["description"]
        for tool in request.body["tools"]
        if tool["function"]["name"] == "spawn_agent"
    )


def _spawn(agent: DATestPersona, task: str) -> ToolCall:
    arguments = {
        "task_name": "helper",
        "message": task,
        "agent_type": f"agent:{agent.id}",
    }
    return ToolCall(id="spawn-helper", name="spawn_agent", arguments=arguments)


def _send(
    user: DATestUser, session_id: UUID, message: str, agent: DATestPersona | None = None
) -> None:
    response = ChatSessionManager.send_message(
        session_id,
        message,
        user,
        accepts_follow_ups=True,
        mentions=[AgentMention(persona_id=agent.id)] if agent else None,
    )
    assert response.error is None, response.error


def _answered(session_id: UUID, user: DATestUser, text: str) -> bool:
    detail = _detail(session_id, user)
    return not detail.is_processing and text in _texts(detail, MessageType.ASSISTANT)


def test_onyx_is_offered_only_the_agents_that_turn_on_delegation(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    basic_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    offered = _agent(admin_user)
    hidden = [
        _agent(admin_user, allow_delegation=False),
        _agent(admin_user, is_public=False),
    ]
    nonce = uuid4().hex
    mock_llm.conversation(
        nonce,
        *(Reply(text=f"Answer {index}.") for index in range(3)),
        conditions=RequestConditions(prompt_contains=[nonce]),
    )
    chat = ChatSessionManager.create(user_performing_action=basic_user)
    _send(basic_user, chat.id, f"Onyx turn {nonce}")
    # After an @ handoff, the agent answers and does not delegate.
    _send(basic_user, chat.id, f"Agent turn {nonce}", offered)
    project = ProjectManager.create(
        name="Delegation", user_performing_action=basic_user
    )
    project_chat = ChatSessionManager.create(
        user_performing_action=basic_user, project_id=project.id
    )
    _send(basic_user, project_chat.id, f"Project turn {nonce}")

    onyx, *others = (_spawn_description(r) for r in mock_llm.requests_in(nonce))
    expected = f"agent:{offered.id}: {offered.description} (The {offered.name} agent.)"
    assert expected in onyx
    assert all(f"agent:{agent.id}" not in onyx for agent in hidden)
    assert all("agent:" not in description for description in others)

    with pytest.raises(HTTPStatusError) as refused:
        PersonaManager.create(admin_user, description=" ", allow_delegation=True)
    assert refused.value.response.status_code == 400


def test_a_delegated_child_runs_with_its_agents_model_prompt_and_knowledge(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    basic_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    term = f"delegation{uuid4().hex[:12]}"
    api_key = APIKeyManager.create(user_performing_action=admin_user)
    admins_only = UserGroupManager.create(
        user_performing_action=admin_user, user_ids=[admin_user.id]
    )
    UserGroupManager.wait_for_sync(
        user_performing_action=admin_user, user_groups_to_check=[admins_only]
    )
    pair = partial(
        CCPairManager.create_from_scratch,
        source=DocumentSource.INGESTION_API,
        user_performing_action=admin_user,
    )
    pairs = [
        pair(),
        pair(access_type=AccessType.PRIVATE, data_access=[admins_only.id]),
        pair(),
    ]
    docs = [
        DocumentManager.seed_doc_with_content(pair, f"{term} knowledge", api_key).id
        for pair in pairs
    ]
    # The agent's set holds a public and a private document, not the third.
    document_set = DocumentSetManager.create(
        user_performing_action=admin_user, cc_pair_ids=[pairs[0].id, pairs[1].id]
    )
    DocumentSetManager.wait_for_sync(admin_user, [document_set])
    search_tool_id = next(
        tool.id
        for tool in ToolManager.list_tools(user_performing_action=admin_user)
        if tool.in_code_tool_id == SEARCH_TOOL_ID
    )
    agent = _agent(
        admin_user,
        default_model_configuration_id=LLMProviderManager.create(
            admin_user,
            api_base=mock_llm.api_base,
            default_model_name=AGENT_MODEL_NAME,
            set_as_default=False,
        ).model_configuration_ids[0],
        tool_ids=[search_tool_id],
        document_set_ids=[document_set.id],
    )
    nonce, task = uuid4().hex, f"Find {term}. {uuid4().hex}"
    spawn = _spawn(agent, task)
    search = ToolCall(
        id="search-1", name="internal_search", arguments={"queries": [term]}
    )
    mock_llm.conversation(
        nonce,
        Reply(tool_calls=[spawn]),
        Reply(text="Asked.", conditions=RequestConditions(has_results_for=[spawn.id])),
        Reply(
            text="Done.", conditions=RequestConditions(prompt_contains=["Found it."])
        ),
        conditions=RequestConditions(prompt_contains=[nonce]),
    )
    mock_llm.conversation(
        task,
        Reply(tool_calls=[search]),
        Reply(
            text="Found it.", conditions=RequestConditions(has_results_for=[search.id])
        ),
        conditions=RequestConditions(prompt_contains=[task]),
    )
    chat = ChatSessionManager.create(user_performing_action=basic_user)
    _send(basic_user, chat.id, f"Ask the agent. {nonce}")
    _wait_until(lambda: _answered(chat.id, basic_user, "Done."), "Onyx answers")

    child_requests = mock_llm.requests_in(task)
    for request in child_requests:
        assert request.body["model"] == AGENT_MODEL_NAME
        assert f"Answer as {agent.name}." in request.prompt_text
    assert all(
        f"Answer as {agent.name}." not in request.prompt_text
        for request in mock_llm.requests_in(nonce)
    )
    result = child_requests[-1].tool_result(search.id) or ""
    # The agent's knowledge narrows search. It does not grant access.
    assert [doc in result for doc in docs] == [True, False, False]
    (child,) = _agents(chat.id, basic_user)
    assert (child.persona_id, child.model) == (agent.id, AGENT_MODEL_NAME)


@pytest.mark.parametrize("how", ["deleted", "access lost", "lost at start"])
def test_a_delegated_child_stops_once_the_user_cannot_use_its_agent(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    basic_user: DATestUser,
    mock_llm: MockLLMScript,
    how: str,
) -> None:
    agent = _agent(admin_user)
    nonce, task = uuid4().hex, f"Help out. {uuid4().hex}"
    spawn = _spawn(agent, task)
    follow_up = ToolCall(
        id="send-helper",
        name="send_message",
        arguments={"target": "/root/helper", "message": f"More work. {task}"},
    )
    at_start = how == "lost at start"
    replies = [
        Reply(tool_calls=[spawn], pause_after_first_chunk=nonce if at_start else None),
        Reply(
            text="Started.", conditions=RequestConditions(has_results_for=[spawn.id])
        ),
    ]
    if not at_start:
        replies += [
            Reply(
                text="Finished.",
                conditions=RequestConditions(prompt_contains=["Result."]),
            ),
            Reply(tool_calls=[follow_up]),
            Reply(
                text="Asked.",
                conditions=RequestConditions(has_results_for=[follow_up.id]),
            ),
            Reply(
                text="Gone.",
                conditions=RequestConditions(prompt_contains=[UNAVAILABLE]),
            ),
        ]
    mock_llm.conversation(
        nonce, *replies, conditions=RequestConditions(prompt_contains=[nonce])
    )
    mock_llm.conversation(
        task,
        Reply(text="Result.", required=not at_start),
        conditions=RequestConditions(prompt_contains=[task]),
    )
    chat = ChatSessionManager.create(user_performing_action=basic_user)

    if at_start:
        # The turn listed the agent; the check runs again when the child starts.
        with ThreadPoolExecutor(max_workers=1) as pool:
            sent = pool.submit(_send, basic_user, chat.id, f"Start. {nonce}")
            mock_llm.wait_for_requests(
                nonce, 1, timeout=WAIT_TIMEOUT_S, failure_message="No root call"
            )
            PersonaManager.edit(agent, admin_user, is_public=False)
            mock_llm.release_gate(nonce)
            sent.result()
        result = mock_llm.requests_in(nonce)[-1].tool_result(spawn.id) or ""
        assert f"The agent {agent.name!r} {UNAVAILABLE}" in result
        assert _agents(chat.id, basic_user) == []
        return

    _send(basic_user, chat.id, f"Start. {nonce}")
    _wait_until(lambda: _answered(chat.id, basic_user, "Finished."), "it finishes")
    if how == "deleted":
        assert PersonaManager.delete(agent, admin_user)
    else:
        PersonaManager.edit(agent, admin_user, is_public=False)
    # The queued message fails to restore the child; its failure message
    # reaches Onyx as the child's result.
    _send(basic_user, chat.id, f"Again. {nonce}")
    _wait_until(lambda: _answered(chat.id, basic_user, "Gone."), "Onyx sees it")
    prompt = mock_llm.requests_in(nonce)[-1].prompt_text
    assert f"The agent {agent.name!r} {UNAVAILABLE}" in prompt
    assert len(mock_llm.requests_in(task)) == 1
