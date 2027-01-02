"""An API key's agent allowlist and chat history setting.

A website widget puts its key in public HTML, so every visitor is the key's
service account. A restricted key chats only with its agents, and its turns
get the agent's search tool and nothing else. A key without chat history
cannot list or search its chats, but it still reads a chat by its ID, as the
widget does after a page reload.
"""

import re
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from onyx.chat.mention_models import AgentMention
from onyx.configs.chat_configs import CODE_MODE_ENABLED
from onyx.configs.constants import DocumentSource, MessageType
from onyx.context.search.models import BaseFilters
from onyx.db.chat_search import users_with_recent_chats
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.memory import write_memory_file
from onyx.db.models import ChatMessage
from onyx.llm.override_models import LLMOverride
from onyx.server.api_key.models import APIKeyArgs
from onyx.server.query_and_chat.models import (
    ChatSessionCreationRequest,
    SendMessageRequest,
)
from onyx.tools.constants import OPEN_URL_TOOL_ID, SEARCH_TOOL_ID
from onyx.tools.models import ToolOptions
from onyx.tools.tool_implementations.code_mode.shapes import (
    RUN_TOOL_NAMES,
    WAIT_TOOL_NAMES,
)
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.api_key import APIKeyManager
from tests.integration.common_utils.managers.cc_pair import CCPairManager
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.mock_llm import (
    MockLLMScript,
    program_call_result,
    tool_call_reply,
)
from tests.integration.common_utils.managers.persona import PersonaManager
from tests.integration.common_utils.managers.tool import ToolManager
from tests.integration.common_utils.managers.user_group import UserGroupManager
from tests.integration.common_utils.test_models import (
    DATestAPIKey,
    DATestPersona,
    DATestUser,
    StreamedResponse,
)
from tests.integration.conftest import DocumentBuilderType
from tests.integration.mock_services.mock_llm_server.models import (
    Reply,
    RequestConditions,
    ToolCall,
)

_SEARCH_TOOL_NAME = "internal_search"
_PAST_CHATS_CALL = ToolCall(
    id="call_past_chats",
    name="personal_context_search",
    arguments={"query": "hello"},
)


def _script_reply_that_reads_past_chats(mock_llm: MockLLMScript) -> None:
    """With code mode on, the past-chat tools are deferred functions that no
    offered tool names, so the reply's program calls one; the program prints
    the result or the error. Without code mode, the reply is plain text."""
    if not CODE_MODE_ENABLED:
        mock_llm.conversation("chat", Reply(text="hi"))
        return
    mock_llm.conversation(
        "chat",
        tool_call_reply(_PAST_CHATS_CALL, print_results=True),
        Reply(
            text="hi",
            conditions=RequestConditions(has_results_for=[_PAST_CHATS_CALL.id]),
        ),
    )


def _assert_turn_cannot_read_past_chats(mock_llm: MockLLMScript) -> None:
    requests = mock_llm.requests_in("chat")
    assert _PAST_CHATS_CALL.name not in requests[0].tools
    assert not any(tool.startswith("memory") for tool in requests[0].tools)
    if CODE_MODE_ENABLED:
        result = program_call_result(requests[-1], _PAST_CHATS_CALL.id)
        assert result is not None
        assert _PAST_CHATS_CALL.name in result, result


def _create_session(api_key: DATestAPIKey, persona_id: int) -> int:
    """The status of a create-chat-session call for `persona_id`."""
    response = client.post(
        f"{API_SERVER_URL}/chat/create-chat-session",
        json=ChatSessionCreationRequest(persona_id=persona_id).model_dump(),
        headers=api_key.headers,
    )
    return response.status_code


def _session_id(api_key: DATestAPIKey, persona_id: int) -> UUID:
    response = client.post(
        f"{API_SERVER_URL}/chat/create-chat-session",
        json=ChatSessionCreationRequest(persona_id=persona_id).model_dump(),
        headers=api_key.headers,
    )
    response.raise_for_status()
    return UUID(response.json()["chat_session_id"])


def _send(api_key: DATestAPIKey, request: SendMessageRequest) -> StreamedResponse:
    with client.stream(
        "POST",
        f"{API_SERVER_URL}/chat/send-chat-message",
        json=request.model_dump(mode="json"),
        headers=api_key.headers,
    ) as response:
        if response.status_code != 200:
            response.read()
            raise AssertionError(f"{response.status_code}: {response.text}")
        return ChatSessionManager.analyze_response(response)


def _tool_id(admin_user: DATestUser, in_code_tool_id: str) -> int:
    for tool in ToolManager.list_tools(user_performing_action=admin_user):
        if tool.in_code_tool_id == in_code_tool_id:
            return tool.id
    raise AssertionError(f"{in_code_tool_id} must exist for this test")


def _agent(admin_user: DATestUser, *tool_ids: int) -> DATestPersona:
    return PersonaManager.create(
        user_performing_action=admin_user, tool_ids=list(tool_ids)
    )


def test_restricted_key_chats_only_with_its_agents(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    allowed = _agent(admin_user)
    other = _agent(admin_user)
    api_key = APIKeyManager.create(
        user_performing_action=admin_user,
        group_ids=[],
        allowed_persona_ids=[allowed.id],
    )

    assert _create_session(api_key, allowed.id) == 200
    assert _create_session(api_key, other.id) == 403
    # The default agent is refused too: it is not on the list.
    assert _create_session(api_key, 0) == 403

    # A new session that the message itself creates is checked as well.
    refused = _send(
        api_key,
        SendMessageRequest(
            message="hello",
            chat_session_info=ChatSessionCreationRequest(persona_id=other.id),
        ),
    )
    assert refused.error is not None
    assert "cannot use agent" in refused.error.error


def test_restriction_applies_to_sessions_made_before_it(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    mock_llm.conversation("chat", Reply(text="hi", required=False))
    allowed = _agent(admin_user)
    other = _agent(admin_user)
    api_key = APIKeyManager.create(user_performing_action=admin_user, group_ids=[])
    session_id = _session_id(api_key, other.id)

    APIKeyManager.update(
        api_key,
        admin_user,
        APIKeyArgs(
            name=api_key.api_key_name,
            restrict_personas=True,
            allowed_persona_ids=[allowed.id],
        ),
    )

    refused = _send(
        api_key, SendMessageRequest(message="hello", chat_session_id=session_id)
    )
    assert refused.error is not None
    assert "cannot use agent" in refused.error.error


def test_restriction_applies_to_the_saved_agent_of_a_regenerated_question(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    """A regeneration takes the agent that its saved question named, which
    the key's agent list checks too."""
    mock_llm.conversation("chat", Reply(text="hi", required=False))
    allowed = _agent(admin_user)
    other = _agent(admin_user)
    api_key = APIKeyManager.create(user_performing_action=admin_user, group_ids=[])
    session_id = _session_id(api_key, allowed.id)
    answered = _send(
        api_key,
        SendMessageRequest(
            message="hello",
            chat_session_id=session_id,
            mentions=[AgentMention(persona_id=other.id)],
        ),
    )
    assert answered.error is None
    with get_session_with_current_tenant() as db_session:
        question_id = db_session.scalars(
            select(ChatMessage.id).where(
                ChatMessage.chat_session_id == session_id,
                ChatMessage.message_type == MessageType.USER,
            )
        ).one()

    APIKeyManager.update(
        api_key,
        admin_user,
        APIKeyArgs(
            name=api_key.api_key_name,
            restrict_personas=True,
            allowed_persona_ids=[allowed.id],
        ),
    )

    # The regeneration names no agent, as after the user drops the chip.
    refused = _send(
        api_key,
        SendMessageRequest(
            message="hello", chat_session_id=session_id, parent_message_id=question_id
        ),
    )
    assert refused.error is not None
    assert f"cannot use agent {other.id}" in refused.error.error


def test_restricted_key_cannot_chat_in_a_project(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    mock_llm.conversation("chat", Reply(text="hi", required=False))
    allowed = _agent(admin_user)
    # A key with no group cannot make a project; one in the Basic group can.
    basic_group = UserGroupManager.get_default(
        user_performing_action=admin_user, name="Basic"
    )
    api_key = APIKeyManager.create(
        user_performing_action=admin_user, group_ids=[basic_group.id]
    )
    # Before the restriction, the key's account makes a project and a chat in it.
    project = client.post(
        f"{API_SERVER_URL}/user/projects/create",
        params={"name": "visitor files"},
        headers=api_key.headers,
    )
    project.raise_for_status()
    project_id = project.json()["id"]
    created = client.post(
        f"{API_SERVER_URL}/chat/create-chat-session",
        json=ChatSessionCreationRequest(
            persona_id=allowed.id, project_id=project_id
        ).model_dump(),
        headers=api_key.headers,
    )
    created.raise_for_status()
    session_id = UUID(created.json()["chat_session_id"])

    APIKeyManager.update(
        api_key,
        admin_user,
        APIKeyArgs(
            name=api_key.api_key_name,
            restrict_personas=True,
            allowed_persona_ids=[allowed.id],
        ),
    )

    refused = _send(
        api_key, SendMessageRequest(message="hello", chat_session_id=session_id)
    )
    assert refused.error is not None
    assert "cannot chat in a project" in refused.error.error
    refused_create = client.post(
        f"{API_SERVER_URL}/chat/create-chat-session",
        json=ChatSessionCreationRequest(
            persona_id=allowed.id, project_id=project_id
        ).model_dump(),
        headers=api_key.headers,
    )
    assert refused_create.status_code == 403


def test_update_without_the_settings_keeps_them(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    allowed = _agent(admin_user)
    api_key = APIKeyManager.create(
        user_performing_action=admin_user,
        group_ids=[],
        allowed_persona_ids=[allowed.id],
        can_read_chat_history=False,
    )

    # A client that does not know the settings, such as an older Terraform
    # provider, renames the key.
    updated = APIKeyManager.update(
        api_key, admin_user, APIKeyArgs(name="renamed", group_ids=[])
    )

    assert updated.restrict_personas
    assert updated.allowed_persona_ids == [allowed.id]
    assert not updated.can_read_chat_history


def test_restricted_key_reaches_only_the_chat_routes(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    allowed = _agent(admin_user)
    admin_group = UserGroupManager.get_default(
        user_performing_action=admin_user, name="Admin"
    )
    # Even a key in the Admin group gets only the chat routes once restricted.
    api_key = APIKeyManager.create(
        user_performing_action=admin_user,
        group_ids=[admin_group.id],
        allowed_persona_ids=[allowed.id],
    )

    assert _create_session(api_key, allowed.id) == 200
    assert (
        client.get(
            f"{API_SERVER_URL}/admin/api-key", headers=api_key.headers
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"{API_SERVER_URL}/search",
            json={"search_query": "hello", "persona_id": allowed.id},
            headers=api_key.headers,
        ).status_code
        == 403
    )


def _search_agent(admin_user: DATestUser, *more_tool_ids: int) -> DATestPersona:
    """An agent with the search tool. The tool is offered only when a
    connector exists, so this makes one."""
    CCPairManager.create_from_scratch(
        source=DocumentSource.INGESTION_API, user_performing_action=admin_user
    )
    return _agent(admin_user, _tool_id(admin_user, SEARCH_TOOL_ID), *more_tool_ids)


def test_restricted_key_turn_offers_only_the_search_tool(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    _script_reply_that_reads_past_chats(mock_llm)
    agent = _search_agent(admin_user, _tool_id(admin_user, OPEN_URL_TOOL_ID))
    api_key = APIKeyManager.create(
        user_performing_action=admin_user,
        group_ids=[],
        allowed_persona_ids=[agent.id],
    )
    session_id = _session_id(api_key, agent.id)

    response = _send(
        api_key, SendMessageRequest(message="hello", chat_session_id=session_id)
    )

    assert response.error is None
    _assert_turn_cannot_read_past_chats(mock_llm)
    request = mock_llm.requests_in("chat")[0]
    if not CODE_MODE_ENABLED:
        assert set(request.tools) == {_SEARCH_TOOL_NAME}
        return
    # In code mode, a program calls the tools; `class tools` in the run
    # tool's description lists them.
    assert set(request.tools) <= RUN_TOOL_NAMES | WAIT_TOOL_NAMES
    [run_tool] = [
        tool["function"]
        for tool in request.body["tools"]
        if tool["function"]["name"] in RUN_TOOL_NAMES
    ]
    tool_functions = run_tool["description"].split("class tools:", 1)[1]
    assert set(re.findall(r"async def (\w+)\(", tool_functions)) == {_SEARCH_TOOL_NAME}


def test_restricted_key_cannot_override_the_model(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
) -> None:
    mock_llm.conversation("chat", Reply(text="hi", required=False))
    agent = _agent(admin_user)
    api_key = APIKeyManager.create(
        user_performing_action=admin_user,
        group_ids=[],
        allowed_persona_ids=[agent.id],
    )
    session_id = _session_id(api_key, agent.id)

    refused = _send(
        api_key,
        SendMessageRequest(
            message="hello",
            chat_session_id=session_id,
            llm_override=LLMOverride(model_version="any-model"),
        ),
    )
    assert refused.error is not None
    assert "model override" in refused.error.error


@pytest.mark.parametrize("restricted", [False, True])
def test_key_without_chat_history_reads_chats_only_by_id(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    restricted: bool,
) -> None:
    _script_reply_that_reads_past_chats(mock_llm)
    # A restricted turn with no tools at all would skip the tool-using reply.
    agent = _search_agent(admin_user)
    api_key = APIKeyManager.create(
        user_performing_action=admin_user,
        group_ids=[],
        allowed_persona_ids=[agent.id] if restricted else None,
        can_read_chat_history=False,
    )
    session_id = _session_id(api_key, agent.id)
    response = _send(
        api_key, SendMessageRequest(message="hello", chat_session_id=session_id)
    )
    assert response.error is None

    assert (
        client.get(
            f"{API_SERVER_URL}/chat/get-user-chat-sessions", headers=api_key.headers
        ).status_code
        == 403
    )
    assert (
        client.get(f"{API_SERVER_URL}/chat/search", headers=api_key.headers).status_code
        == 403
    )
    # The widget reloads its chat by the ID that it kept.
    assert (
        client.get(
            f"{API_SERVER_URL}/chat/get-chat-session/{session_id}",
            headers=api_key.headers,
        ).status_code
        == 200
    )
    # The turn could not read earlier chats or memories.
    _assert_turn_cannot_read_past_chats(mock_llm)


def test_new_key_keeps_its_chat_history(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    api_key = APIKeyManager.create(user_performing_action=admin_user, group_ids=[])
    _session_id(api_key, _agent(admin_user).id)

    response = client.get(
        f"{API_SERVER_URL}/chat/get-user-chat-sessions", headers=api_key.headers
    )

    response.raise_for_status()
    assert len(response.json()["sessions"]) == 1


def test_restriction_needs_at_least_one_agent(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    created = client.post(
        f"{API_SERVER_URL}/admin/api-key",
        json=APIKeyArgs(
            name="no-agents",
            group_ids=[],
            restrict_personas=True,
            allowed_persona_ids=[],
        ).model_dump(),
        headers=admin_user.headers,
    )
    assert created.status_code == 400

    api_key = APIKeyManager.create(user_performing_action=admin_user, group_ids=[])
    # Turning the restriction on without a list keeps the empty list.
    updated = client.patch(
        f"{API_SERVER_URL}/admin/api-key/{api_key.api_key_id}",
        json=APIKeyArgs(name=api_key.api_key_name, restrict_personas=True).model_dump(),
        headers=admin_user.headers,
    )
    assert updated.status_code == 400
    assert _create_session(api_key, _agent(admin_user).id) == 200


def test_restricted_key_search_ignores_request_filters(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    document_builder: DocumentBuilderType,
    mock_llm: MockLLMScript,
) -> None:
    # The search index keeps documents of earlier tests, so the document and
    # the query share a unique term.
    term = f"widget{uuid4().hex[:12]}"
    [document] = document_builder([f"{term} public pricing"])
    search = ToolCall(
        id="call_search", name=_SEARCH_TOOL_NAME, arguments={"queries": [term]}
    )
    mock_llm.conversation(
        "chat",
        tool_call_reply(search),
        Reply(text="done", conditions=RequestConditions(has_results_for=[search.id])),
    )
    agent = _search_agent(admin_user)
    api_key = APIKeyManager.create(
        user_performing_action=admin_user,
        group_ids=[],
        allowed_persona_ids=[agent.id],
    )
    session_id = _session_id(api_key, agent.id)

    # The request's filters would hide the document: it is not a web page.
    # The agent's knowledge is the key's only search scope, so they do not
    # apply.
    response = _send(
        api_key,
        SendMessageRequest(
            message=term,
            chat_session_id=session_id,
            tool_options=ToolOptions(
                internal_search_filters=BaseFilters(
                    source_type=[DocumentSource.WEB], document_set=[]
                )
            ),
        ),
    )

    assert response.error is None
    assert document.id in {doc.document_id for doc in response.top_documents}


@pytest.mark.parametrize(
    "body",
    [
        {"llm_override": {"model_version": "any-model"}},
        {"deep_research": True},
    ],
)
def test_restricted_key_pending_message_keeps_the_turn_basic(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    body: dict[str, object],
) -> None:
    agent = _agent(admin_user)
    api_key = APIKeyManager.create(
        user_performing_action=admin_user,
        group_ids=[],
        allowed_persona_ids=[agent.id],
    )
    session_id = _session_id(api_key, agent.id)

    response = client.post(
        f"{API_SERVER_URL}/chat/chat-session/{session_id}/pending-messages",
        json={"message": "hello", "delivery": "queue", **body},
        headers=api_key.headers,
    )

    assert response.status_code == 400, response.text


@pytest.mark.parametrize(
    ("restricted", "can_read_chat_history", "private"),
    [(False, True, False), (False, False, True), (True, True, True)],
)
def test_key_with_private_history_shows_and_saves_no_memories(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    restricted: bool,
    can_read_chat_history: bool,
    private: bool,
) -> None:
    mock_llm.conversation("chat", Reply(text="hi"))
    agent = _search_agent(admin_user)
    api_key = APIKeyManager.create(
        user_performing_action=admin_user,
        group_ids=[],
        allowed_persona_ids=[agent.id] if restricted else None,
        can_read_chat_history=can_read_chat_history,
    )
    session_id = _session_id(api_key, agent.id)
    since = datetime.now(timezone.utc) - timedelta(minutes=1)
    response = _send(
        api_key, SendMessageRequest(message="hello", chat_session_id=session_id)
    )
    assert response.error is None
    # A memory from before the key kept its history private.
    with get_session_with_current_tenant() as db_session:
        write_memory_file(
            api_key.user_id,
            "notes.md",
            "- a visitor's question",
            session_id,
            db_session,
        )

        # The daily memory job reads only the chats of users that it lists.
        listed = api_key.user_id in users_with_recent_chats(since, db_session)
    assert listed is not private

    me = client.get(f"{API_SERVER_URL}/me", headers=api_key.headers)
    me.raise_for_status()
    assert bool(me.json()["personalization"]["memories"]) is not private


def test_update_keeps_an_allowed_agent_deleted_since(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    kept = _agent(admin_user)
    deleted = _agent(admin_user)
    api_key = APIKeyManager.create(
        user_performing_action=admin_user,
        group_ids=[],
        allowed_persona_ids=[kept.id, deleted.id],
    )
    PersonaManager.delete(deleted, user_performing_action=admin_user)

    # The form resends the stored list when the admin only renames the key.
    renamed = APIKeyManager.update(
        api_key,
        admin_user,
        APIKeyArgs(
            name="renamed",
            group_ids=[],
            restrict_personas=True,
            allowed_persona_ids=[kept.id, deleted.id],
        ),
    )
    assert renamed.api_key_name == "renamed"

    # A deleted agent cannot be added.
    other_deleted = _agent(admin_user)
    PersonaManager.delete(other_deleted, user_performing_action=admin_user)
    refused = client.patch(
        f"{API_SERVER_URL}/admin/api-key/{api_key.api_key_id}",
        json=APIKeyArgs(
            name="renamed",
            group_ids=[],
            restrict_personas=True,
            allowed_persona_ids=[deleted.id, other_deleted.id],
        ).model_dump(),
        headers=admin_user.headers,
    )
    assert refused.status_code == 400, refused.text
