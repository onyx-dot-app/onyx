"""An integration call that fails to authenticate gives the connector ids
that the agent's connector functions take, and never waits. Saved chats
keep the connect requests and `<app>__connect` calls of earlier versions;
they still render and read."""

from datetime import datetime, timezone
from unittest.mock import patch
from uuid import uuid4

import httpx2
import pytest

from onyx.agents.tools import ToolInvocation
from onyx.chat.models import SavedToolQuestion
from onyx.chat.renderer import ToolRenderer
from onyx.chat.tool_questions import connect_target, connected, question_answer
from onyx.db.enums import IntegrationAuthMethod, QuestionAnsweredVia, QuestionOutcome
from onyx.integrations.call_credentials import CallCredentials
from onyx.integrations.connection_models import ConnectionState
from onyx.integrations.connections import ConnectionProblem
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import ToolCall, ToolResult
from onyx.server.metrics.mcp_common import MCPToolCallStatus
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.streaming_models import (
    CustomToolDelta,
    CustomToolStart,
)
from onyx.tools.models import (
    ConnectorAuthFailure,
    CustomToolCallSummary,
    CustomToolErrorInfo,
    ToolContext,
)
from onyx.tools.tool_implementations.api_app.openapi_parsing import (
    openapi_to_method_specs,
)
from onyx.tools.tool_implementations.api_app.rest_tool import RestTool
from onyx.tools.tool_implementations.connectors.connect_card import (
    with_connector_auth_note,
)
from onyx.tools.tool_implementations.http_request import ToolResponse
from onyx.tools.tool_implementations.mcp.mcp_tool import MCPTool
from onyx.tools.tool_implementations.question.models import (
    CONNECT_QUESTION_ID,
    ConnectTarget,
    ToolQuestion,
    ToolQuestionAnswer,
    ToolQuestionOption,
)

MCP_MODULE = "onyx.tools.tool_implementations.mcp.mcp_tool"
REST_MODULE = "onyx.tools.tool_implementations.api_app.rest_tool"
HTTP_MODULE = "onyx.tools.tool_implementations.http_request"
FAILURE = ToolResult(content="Not connected", is_error=True)
AUTH = ConnectorAuthFailure(
    integration_id=9, integration_name="GitHub", connection_id=7
)
QUESTION = ToolQuestion(
    id=CONNECT_QUESTION_ID,
    header="Connect",
    question="Connect GitHub to continue.",
    options=[
        ToolQuestionOption(label="Connect", description="Sign in."),
        ToolQuestionOption(label="Not now", description="Continue."),
    ],
    connect=ConnectTarget(integration_id=9, name="GitHub"),
)


@pytest.fixture(autouse=True)
def _server_is_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(f"{MCP_MODULE}.mcp_server_problem", lambda *_args: None)


def _invocation() -> ToolInvocation:
    return ToolInvocation(
        call_id="call",
        arguments={},
        cancellation=CancellationSignal(),
        update=lambda _: None,
    )


def _noted() -> ToolContext:
    return ToolContext(
        connector_auth_note=lambda failure: (
            f"connector_id integration:{failure.integration_id} "
            f"link connection:{failure.connection_id}"
        )
    )


def _mcp_tool() -> MCPTool:
    return MCPTool(
        mcp_server_id=3,
        integration_id=9,
        integration_name="GitHub",
        namespace_description=None,
        server_name="GitHub",
        server_url="https://mcp.example/mcp",
        transport=None,
        action_id=1,
        tool_name="get_me",
        tool_description="Get the user",
        tool_definition={},
        acting_user_id=uuid4(),
        credentials=CallCredentials(
            integration_id=9,
            auth_method=IntegrationAuthMethod.API_KEY,
            connection_id=7,
            connection_user_id=uuid4(),
            headers={"Authorization": "Bearer stored"},
            secret_fingerprint="stored",
            expires_at=None,
        ),
    )


def _rejected(status: int) -> httpx2.HTTPStatusError:
    return httpx2.HTTPStatusError(
        "upstream rejected the request",
        request=httpx2.Request("POST", "https://mcp.example/mcp"),
        response=httpx2.Response(status),
    )


def test_a_failure_names_the_ids_of_the_agents_connector_functions() -> None:
    noted = with_connector_auth_note(FAILURE, _noted(), AUTH)
    assert noted.text == "Not connected\nconnector_id integration:9 link connection:7"
    # An agent without connector functions gets the failure as it was.
    assert with_connector_auth_note(FAILURE, ToolContext(), AUTH) is FAILURE


def test_an_mcp_call_that_cannot_sign_in_gives_the_ids_and_does_not_wait() -> None:
    with (
        patch(f"{MCP_MODULE}.call_mcp_tool", side_effect=_rejected(401)),
        patch(f"{MCP_MODULE}.mark_credential_rejected", return_value=True),
        patch(f"{MCP_MODULE}.record_mcp_client_tool_outcome"),
    ):
        outcome = _mcp_tool().run(_invocation(), _noted())
    assert isinstance(outcome, ToolResult) and outcome.is_error
    assert outcome.text.endswith("connector_id integration:9 link connection:7")


@pytest.mark.parametrize(
    "code", [ConnectionState.NEEDS_RECONNECT, ConnectionState.NOT_SET_UP]
)
def test_a_sign_in_that_does_not_resolve_gives_the_ids(code: ConnectionState) -> None:
    tool = _mcp_tool()
    tool._awaits_reconnect = True
    problem = ConnectionProblem(code=code, reason="Sign in again.")
    with (
        patch(f"{MCP_MODULE}.resolve_fresh_call_credentials", return_value=problem),
        patch(f"{MCP_MODULE}.record_mcp_client_tool_outcome"),
    ):
        outcome = tool.run(_invocation(), _noted())
    assert isinstance(outcome, ToolResult) and outcome.is_error
    assert "connector_id integration:9" in outcome.text


def test_a_token_that_is_not_renewed_now_offers_no_connect_card() -> None:
    tool = _mcp_tool()
    tool._awaits_reconnect = True
    problem = ConnectionProblem(
        code=ConnectionState.NEEDS_RECONNECT, reason="Try again.", retry_later=True
    )
    with (
        patch(f"{MCP_MODULE}.resolve_fresh_call_credentials", return_value=problem),
        patch(f"{MCP_MODULE}.record_mcp_client_tool_outcome") as record,
    ):
        outcome = tool.run(_invocation(), _noted())
    assert isinstance(outcome, ToolResult) and outcome.is_error
    assert "connector_id" not in outcome.text
    assert isinstance(outcome.details, CustomToolCallSummary)
    assert outcome.details.error is not None
    assert not outcome.details.error.is_auth_error
    assert record.call_args.kwargs["status"] is MCPToolCallStatus.ERROR


def test_an_mcp_call_after_a_failed_sign_in_reads_the_new_sign_in() -> None:
    tool = _mcp_tool()
    renewed = tool._credentials.model_copy(
        update={"headers": {"Authorization": "Bearer renewed"}}
    )
    with (
        patch(f"{MCP_MODULE}.call_mcp_tool", side_effect=_rejected(401)),
        patch(f"{MCP_MODULE}.mark_credential_rejected", return_value=True),
        patch(f"{MCP_MODULE}.record_mcp_client_tool_outcome"),
    ):
        tool.run(_invocation(), _noted())
    with (
        patch(f"{MCP_MODULE}.resolve_fresh_call_credentials", return_value=renewed),
        patch(f"{MCP_MODULE}.call_mcp_tool", side_effect=_rejected(500)) as call,
        patch(f"{MCP_MODULE}.record_mcp_client_tool_outcome"),
    ):
        tool.run(_invocation(), _noted())
    assert call.call_args.kwargs["connection_headers"]["Authorization"] == (
        "Bearer renewed"
    )


def test_an_api_call_after_a_rejected_key_reads_the_new_sign_in() -> None:
    """The user connects again while the run keeps the tool: its next call
    sends the new key, not the one that the server rejected."""
    [method] = openapi_to_method_specs(
        {
            "openapi": "3.0.0",
            "info": {"title": "t", "description": "d", "version": "1.0.0"},
            "servers": [{"url": "https://api.example"}],
            "paths": {"/me": {"get": {"summary": "Me", "operationId": "getMe"}}},
        }
    )
    stored = _mcp_tool()._credentials
    tool = RestTool(
        integration_id=9,
        integration_name="GitHub",
        method_spec=method,
        base_url="https://api.example",
        headers={},
        approval=None,
        action_id=1,
        action_key=method.raw_name,
        credentials=stored,
        acting_user_id=uuid4(),
    )
    renewed = stored.model_copy(update={"headers": {"Authorization": "Bearer new"}})

    def respond(status: int) -> ToolResponse:
        return ToolResponse(
            status_code=status, content_type="application/json", body=b"{}"
        )

    with (
        patch(f"{REST_MODULE}.send_tool_request", return_value=respond(401)),
        patch(f"{HTTP_MODULE}.mark_credential_rejected"),
    ):
        tool.run(_invocation(), _noted())
    with (
        patch(f"{HTTP_MODULE}.resolve_fresh_call_credentials", return_value=renewed),
        patch(f"{REST_MODULE}.send_tool_request", return_value=respond(200)) as send,
    ):
        tool.run(_invocation(), _noted())
    assert send.call_args.kwargs["headers"]["Authorization"] == "Bearer new"


def _saved(
    label: str | None, via: QuestionAnsweredVia = QuestionAnsweredVia.CARD
) -> SavedToolQuestion:
    now = datetime.now(timezone.utc)
    return SavedToolQuestion(
        id=uuid4(),
        chat_message_id=1,
        tool_call_id="call",
        questions=[QUESTION],
        answers=None
        if label is None
        else [
            ToolQuestionAnswer(question_id=CONNECT_QUESTION_ID, option_labels=[label])
        ],
        message="use the docs instead" if label is None else None,
        outcome=QuestionOutcome.ANSWERED,
        answered_via=via,
        created_at=now,
        resolved_at=now,
    )


def test_a_saved_connect_request_reads_as_answered() -> None:
    saved = _saved("Connect")
    assert connect_target(saved.questions) == QUESTION.connect
    assert connected(saved.answers)
    answer = question_answer(saved.id, saved)
    assert answer.result is not None
    assert "GitHub is connected now" in answer.result.text
    declined = question_answer(saved.id, _saved("Not now"))
    assert declined.result is not None
    assert "chose not to connect GitHub" in declined.result.text


def test_a_saved_connect_call_still_renders() -> None:
    call = ToolCall(id="call", name="mcp__GitHub__connect", arguments={})
    renderer = ToolRenderer(call, Placement(turn_index=0))
    renderer.display_name = "GitHub"
    started = [packet.obj for packet in renderer.start()]
    saved = ToolResult(
        content="GitHub is not connected.",
        is_error=True,
        details=CustomToolCallSummary(
            tool_name=call.name,
            integration_id=9,
            response_type="text",
            tool_result=None,
            error=CustomToolErrorInfo(
                status_code=None,
                message="GitHub is not connected.",
                is_auth_error=True,
            ),
        ),
    )
    ended = [packet.obj for packet in renderer.complete(saved)]
    assert isinstance(started[0], CustomToolStart)
    [delta] = [obj for obj in ended if isinstance(obj, CustomToolDelta)]
    assert delta.integration_id == 9
    assert delta.error is not None and delta.error.is_auth_error
