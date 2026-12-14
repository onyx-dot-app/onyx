import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient
from fastmcp.exceptions import ToolError
from mcp.types import TextContent

from onyx.agents.tools import ToolInvocation, ToolResult, ToolUpdate
from onyx.db.enums import IntegrationAuthMethod
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.call_credentials import CallCredentials
from onyx.integrations.connection_models import ConnectionState
from onyx.integrations.connections import ConnectionProblem
from onyx.llm.cancellation import CancellationSignal
from onyx.mcp_server.api import create_mcp_fastapi_app
from onyx.mcp_server.auth import OnyxTokenVerifier
from onyx.mcp_server.tools import search
from onyx.server.features.mcp.models import MCPCallResult
from onyx.server.features.mcp.oauth import MCPReauthenticationRequired
from onyx.server.metrics import mcp_client, metrics_auth
from onyx.server.metrics.mcp_common import MCPToolCallStatus
from onyx.server.metrics.mcp_server import MCPAuthResult, MCPServerToolName
from onyx.tools.models import ToolContext
from onyx.tools.tool_implementations.mcp.mcp_tool import MCPTool
from tests.unit.onyx.mcp_server.tool_result import error_payload, tool_payload

_MODULE = "onyx.tools.tool_implementations.mcp.mcp_tool"


_NO_AUTH = CallCredentials(
    integration_id=1,
    auth_method=None,
    connection_id=None,
    connection_user_id=None,
    headers={},
)


@pytest.fixture(autouse=True)
def _server_is_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "onyx.tools.tool_implementations.mcp.mcp_tool.mcp_server_problem",
        lambda *_args: None,
    )


def _mcp_tool(credentials: CallCredentials = _NO_AUTH) -> MCPTool:
    return MCPTool(
        mcp_server_id=3,
        integration_id=1,
        integration_name="Customer MCP",
        namespace_description=None,
        server_name="Customer MCP",
        server_url="https://mcp.example",
        transport=None,
        action_id=1,
        tool_name="lookup",
        tool_description="Lookup",
        tool_definition={"type": "object", "properties": {}},
        acting_user_id=None,
        credentials=credentials,
    )


def _invocation(update: ToolUpdate = lambda _progress: None) -> ToolInvocation:
    return ToolInvocation(
        call_id="lookup",
        arguments={},
        cancellation=CancellationSignal(),
        update=update,
    )


def test_client_records_success_once() -> None:
    tool = _mcp_tool()
    with (
        patch(
            "onyx.tools.tool_implementations.mcp.mcp_tool.call_mcp_tool",
            return_value=MCPCallResult(
                content=[TextContent(type="text", text='{"ok": true}')]
            ),
        ),
        patch(
            "onyx.tools.tool_implementations.mcp.mcp_tool."
            "record_mcp_client_tool_outcome"
        ) as record,
    ):
        response = tool.run(_invocation(), ToolContext())

    record.assert_called_once()
    assert record.call_args.kwargs["status"] == MCPToolCallStatus.SUCCESS
    assert isinstance(response, ToolResult)
    assert not response.is_error


def test_client_records_missing_credentials_as_auth_error() -> None:
    tool = _mcp_tool(
        CallCredentials(
            integration_id=1,
            auth_method=IntegrationAuthMethod.OAUTH2,
            connection_id=7,
            connection_user_id=None,
            headers={},
            expires_at=datetime.now(timezone.utc),
        )
    )
    with (
        patch(
            f"{_MODULE}.resolve_fresh_call_credentials",
            return_value=ConnectionProblem(
                code=ConnectionState.NOT_CONNECTED, reason="Connect it."
            ),
        ),
        patch(f"{_MODULE}.record_mcp_client_tool_outcome") as record,
    ):
        response = tool.run(_invocation(), ToolContext())

    record.assert_called_once()
    assert record.call_args.kwargs["status"] == MCPToolCallStatus.AUTH_ERROR
    assert isinstance(response, ToolResult)
    assert response.is_error


def test_client_records_reauthentication_required_as_auth_error() -> None:
    tool = _mcp_tool()
    with (
        patch(
            "onyx.tools.tool_implementations.mcp.mcp_tool.call_mcp_tool",
            side_effect=MCPReauthenticationRequired(),
        ),
        patch(
            "onyx.tools.tool_implementations.mcp.mcp_tool."
            "record_mcp_client_tool_outcome"
        ) as record,
    ):
        response = tool.run(_invocation(), ToolContext())

    assert isinstance(response, ToolResult)
    assert "in Customize > Integrations" in response.text
    record.assert_called_once()
    assert record.call_args.kwargs["status"] == MCPToolCallStatus.AUTH_ERROR
    assert response.is_error


def test_client_records_execution_failure_once() -> None:
    tool = _mcp_tool()
    with (
        patch(
            "onyx.tools.tool_implementations.mcp.mcp_tool.call_mcp_tool",
            side_effect=RuntimeError("tool execution failed"),
        ),
        patch(
            "onyx.tools.tool_implementations.mcp.mcp_tool."
            "record_mcp_client_tool_outcome"
        ) as record,
    ):
        response = tool.run(_invocation(), ToolContext())

    assert isinstance(response, ToolResult)
    assert "tool execution failed" in response.text
    record.assert_called_once()
    assert record.call_args.kwargs["status"] == MCPToolCallStatus.ERROR
    assert response.is_error


def test_client_metric_failure_does_not_raise() -> None:
    with patch.object(
        mcp_client.MCP_CLIENT_TOOL_LATENCY,
        "labels",
        side_effect=RuntimeError("metric failed"),
    ):
        mcp_client.record_mcp_client_tool_outcome(
            server_name="Customer MCP",
            tool_name="lookup",
            start_time=0.0,
            status=MCPToolCallStatus.SUCCESS,
        )


def test_server_empty_state_is_success() -> None:
    with (
        patch.object(search, "require_access_token", return_value=MagicMock()),
        patch.object(search, "get_indexed_sources", new=AsyncMock(return_value=[])),
        patch.object(search, "record_mcp_server_tool_outcome") as outcome,
        patch.object(search, "record_mcp_search_results") as results,
    ):
        response = tool_payload(asyncio.run(search.search_indexed_documents("query")))

    assert response["results"] == []
    outcome.assert_called_once()
    assert outcome.call_args.args[2] == MCPToolCallStatus.SUCCESS
    results.assert_called_once_with(MCPServerToolName.SEARCH_INDEXED_DOCUMENTS, 0)


def test_server_upstream_failure_is_recorded_once() -> None:
    failed_response = httpx.Response(
        503,
        json={"detail": "unavailable"},
        request=httpx.Request("POST", "https://api.example/search"),
    )
    with (
        patch.object(search, "require_access_token", return_value=MagicMock()),
        patch.object(
            search,
            "_post_model",
            new=AsyncMock(return_value=failed_response),
        ),
        patch.object(search, "record_mcp_server_tool_outcome") as outcome,
    ):
        with pytest.raises(ToolError) as exc:
            asyncio.run(search.search_web("query"))

    assert error_payload(exc.value)["error"] == "unavailable"
    outcome.assert_called_once()
    assert outcome.call_args.args[2] == MCPToolCallStatus.ERROR


def test_server_deduplicates_requested_sources() -> None:
    with patch.object(search, "record_mcp_search_source") as record:
        search._record_requested_sources(["github", "GITHUB", "invalid", "other"])

    assert {call.args[0] for call in record.call_args_list} == {
        "github",
        "unknown",
    }


def test_auth_verifier_records_success() -> None:
    client = MagicMock()
    client.get = AsyncMock(return_value=MagicMock(status_code=200))
    with (
        patch("onyx.mcp_server.auth.get_http_client", return_value=client),
        patch("onyx.mcp_server.auth.record_mcp_auth_result") as record,
    ):
        token = asyncio.run(OnyxTokenVerifier().verify_token("token"))

    assert token is not None
    record.assert_called_once_with(MCPAuthResult.SUCCESS)


def test_auth_verifier_records_rejection() -> None:
    client = MagicMock()
    client.get = AsyncMock(return_value=MagicMock(status_code=401))
    with (
        patch("onyx.mcp_server.auth.get_http_client", return_value=client),
        patch("onyx.mcp_server.auth.record_mcp_auth_result") as record,
    ):
        assert asyncio.run(OnyxTokenVerifier().verify_token("token")) is None
    record.assert_called_once_with(MCPAuthResult.REJECTED)


@pytest.mark.parametrize(
    "outage",
    [
        AsyncMock(side_effect=httpx.ConnectError("offline")),
        AsyncMock(return_value=MagicMock(status_code=503)),
    ],
)
def test_auth_verifier_raises_unavailable_for_api_outage(outage: AsyncMock) -> None:
    client = MagicMock()
    client.get = outage
    with (
        patch("onyx.mcp_server.auth.get_http_client", return_value=client),
        patch("onyx.mcp_server.auth.record_mcp_auth_result") as record,
        pytest.raises(OnyxError) as exc,
    ):
        asyncio.run(OnyxTokenVerifier().verify_token("token"))

    assert exc.value.error_code == OnyxErrorCode.SERVICE_UNAVAILABLE
    record.assert_called_once_with(MCPAuthResult.ERROR)


def test_mcp_metrics_endpoint_uses_shared_bearer_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(metrics_auth, "DISABLE_METRICS_AUTH", False)
    monkeypatch.setattr(metrics_auth, "METRICS_AUTH_TOKEN", "metrics-token")
    client = TestClient(create_mcp_fastapi_app(), raise_server_exceptions=False)

    assert client.get("/metrics").status_code == 401
    response = client.get(
        "/metrics",
        headers={"Authorization": "Bearer metrics-token"},
    )

    assert response.status_code == 200
    assert "onyx_mcp_server_auth_total" in response.text
