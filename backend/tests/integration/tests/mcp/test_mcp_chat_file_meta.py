"""An MCP server with sends_chat_file_ids gets the chat session ID and the
chat's files in the MCP _meta of each tool call. Without the setting it gets
no Onyx _meta. Both ways, the LLM sees the IDs in the prompt, so a tool that
takes them as arguments can work too."""

import io
import json
from uuid import UUID

import pytest

from onyx.db.enums import IntegrationActionPolicyValue, MCPTransport
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.integration_rows import (
    link_persona,
    only_actions,
    set_admin_policies,
)
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.file import FileManager
from tests.integration.common_utils.managers.mock_llm import MockLLMScript
from tests.integration.common_utils.managers.persona import PersonaManager
from tests.integration.common_utils.test_models import (
    DATestChatSession,
    DATestUser,
)
from tests.integration.mock_services.mock_llm_server.models import (
    Reply,
    RequestConditions,
    ToolCall,
)
from tests.integration.tests.mcp.conftest import (
    NO_AUTH_MCP_SERVER_URL,
    ConnectedMCPServer,
)


@pytest.mark.parametrize("sends_chat_file_ids", [True, False])
def test_mcp_call_meta_has_the_chats_files_when_the_server_wants_them(
    connected_mcp_server: ConnectedMCPServer,
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    sends_chat_file_ids: bool,
) -> None:
    client.patch(
        f"{API_SERVER_URL}/admin/integrations/{connected_mcp_server.integration_id}",
        json={
            "config": {
                "shape": "mcp_server",
                "server_url": NO_AUTH_MCP_SERVER_URL,
                "transport": MCPTransport.STREAMABLE_HTTP.value,
                "sends_chat_file_ids": sends_chat_file_ids,
            }
        },
        headers=admin_user.headers,
        cookies=admin_user.cookies,
    ).raise_for_status()
    set_admin_policies(
        connected_mcp_server.integration_id,
        {"echo_meta": IntegrationActionPolicyValue.ALLOW},
    )
    callable_name = connected_mcp_server.callable_name("echo_meta")
    mock_llm.conversation(
        "chat",
        Reply(
            tool_calls=[ToolCall(id="call_meta", name=callable_name, arguments={})],
            conditions=RequestConditions(offers=[callable_name]),
        ),
        Reply(
            text="Done.",
            conditions=RequestConditions(has_results_for=["call_meta"]),
        ),
    )
    persona = PersonaManager.create(tool_ids=[], user_performing_action=admin_user)
    chat_session: DATestChatSession | None = None
    file_id: str | None = None
    try:
        link_persona(
            persona.id,
            connected_mcp_server.integration_id,
            only_actions(connected_mcp_server.integration_id, ["echo_meta"]),
        )
        chat_session = ChatSessionManager.create(
            persona_id=persona.id, user_performing_action=admin_user
        )
        descriptors, error = FileManager.upload_files(
            files=[("notes.txt", io.BytesIO(b"chat notes"))],
            user_performing_action=admin_user,
        )
        assert not error
        file_id = descriptors[0].get("user_file_id")
        assert file_id is not None

        response = ChatSessionManager.send_message(
            chat_session_id=chat_session.id,
            message="Send my notes to the tool.",
            user_performing_action=admin_user,
            file_descriptors=descriptors,
        )
        assert response.error is None
        _assert_meta(mock_llm, chat_session.id, file_id, sends_chat_file_ids)
    finally:
        if chat_session is not None:
            ChatSessionManager.delete(chat_session, admin_user)
        if file_id is not None:
            client.delete(
                f"{API_SERVER_URL}/user/projects/file/{file_id}",
                headers=admin_user.headers,
                cookies=admin_user.cookies,
            )
        PersonaManager.delete(persona, admin_user)


def _assert_meta(
    mock_llm: MockLLMScript,
    chat_session_id: UUID,
    file_id: str,
    sends_chat_file_ids: bool,
) -> None:
    requests = mock_llm.requests_in("chat")
    prompt = requests[0].prompt_text
    assert f"Chat session ID: {chat_session_id}" in prompt
    assert f"- {file_id}: notes.txt (chat)" in prompt

    tool_result = requests[-1].tool_result("call_meta")
    assert tool_result is not None
    # echo_meta returns a string, which FastMCP also sends as structured
    # content; the model reads either form.
    payload = json.loads(tool_result)
    echoed = payload.get("tool_result", payload.get("structured_content"))
    meta = json.loads(echoed) if isinstance(echoed, str) else echoed
    assert isinstance(meta, dict)
    if sends_chat_file_ids:
        assert meta["onyx"] == {
            "chat_session_id": str(chat_session_id),
            "files": [{"file_id": file_id, "filename": "notes.txt", "source": "chat"}],
        }
    else:
        assert "onyx" not in meta
