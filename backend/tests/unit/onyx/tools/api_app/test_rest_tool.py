import json
import re
import threading
import unittest.mock
import uuid
from copy import deepcopy
from typing import Any
from unittest.mock import patch

import pytest
import requests
from pydantic import JsonValue

from onyx.agents.tools import ToolInvocation
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.service import validate_openapi_definition
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import ToolResult
from onyx.server.features.tool.api import ValidateToolRequest, validate_tool
from onyx.server.security import models as security_models
from onyx.server.security.models import SSRFProtectionLevel
from onyx.tools.models import CustomToolCallSummary, DynamicSchemaInfo, ToolContext
from onyx.tools.tool_implementations import http_request
from onyx.tools.tool_implementations.api_app.graphql_tool import (
    GraphQLTool,
    graphql_action_parameters,
    graphql_root_fields,
    parse_graphql_schema,
)
from onyx.tools.tool_implementations.api_app.openapi_parsing import (
    _MAX_INLINED_NODES,
    openapi_to_method_specs,
    validate_openapi_schema,
)
from onyx.tools.tool_implementations.api_app.rest_tool import (
    build_rest_tools,
    validate_api_app_url,
)
from onyx.tools.tool_implementations.http_request import (
    TOOL_REQUEST_TIMEOUT,
    ToolRequestError,
    ToolRequestFailure,
    ToolResponse,
)
from onyx.tools.tool_name import sanitize_tool_name
from onyx.utils.url import SSRFException
from tests.unit.fakes import NO_CREDENTIALS

_REQUEST_KWARGS: dict[str, Any] = {
    "timeout": TOOL_REQUEST_TIMEOUT,
    "trust_env": True,
    "allow_private_network": True,
    "block_loopback_and_link_local": True,
    "block_link_local_only": False,
    "stream": True,
}

_NO_PLACEHOLDERS = DynamicSchemaInfo(chat_session_id=None, message_id=None)


def _set_ssrf_level(
    monkeypatch: pytest.MonkeyPatch,
    level: SSRFProtectionLevel,
    multi_tenant: bool = False,
) -> None:
    settings = unittest.mock.MagicMock()
    settings.ssrf_protection_level = level
    monkeypatch.setattr(http_request, "get_security_settings", lambda: settings)
    monkeypatch.setattr(http_request, "MULTI_TENANT", multi_tenant)
    monkeypatch.setattr(security_models, "MULTI_TENANT", multi_tenant)


@pytest.fixture(autouse=True)
def _self_hosted_default_level(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_ssrf_level(monkeypatch, SSRFProtectionLevel.VALIDATE_ALL)


def _response(
    body: JsonValue | bytes,
    status: int = 200,
    content_type: str = "application/json",
) -> unittest.mock.MagicMock:
    """A mocked HTTP response; a non-bytes body is sent as JSON."""
    response = unittest.mock.MagicMock()
    response.is_redirect = False
    response.status_code = status
    response.headers = {"Content-Type": content_type}
    response.raw.read1.side_effect = [
        body if isinstance(body, bytes) else json.dumps(body).encode(),
        b"",
    ]
    return response


class TestCustomTool(unittest.TestCase):
    """
    Test suite for RestTool functionality.
    This class tests the creation, running, and result handling of custom tools
    based on OpenAPI schemas.
    """

    def setUp(self) -> None:
        """
        Set up the test environment before each test method.
        Initializes an OpenAPI schema and DynamicSchemaInfo for testing.
        """
        self.openapi_schema: dict[str, Any] = {
            "openapi": "3.0.0",
            "info": {
                "version": "1.0.0",
                "title": "Assistants API",
                "description": "An API for managing assistants",
            },
            "servers": [
                {"url": "http://localhost:8080/CHAT_SESSION_ID/test/MESSAGE_ID"},
            ],
            "paths": {
                "/assistant/{assistant_id}": {
                    "GET": {
                        "summary": "Get a specific Assistant",
                        "operationId": "getAssistant",
                        "parameters": [
                            {
                                "name": "assistant_id",
                                "in": "path",
                                "required": True,
                                "schema": {"type": "string"},
                            }
                        ],
                    },
                    "POST": {
                        "summary": "Create a new Assistant",
                        "operationId": "createAssistant",
                        "parameters": [
                            {
                                "name": "assistant_id",
                                "in": "path",
                                "required": True,
                                "schema": {"type": "string"},
                            }
                        ],
                        "requestBody": {
                            "required": True,
                            "content": {
                                "application/json": {"schema": {"type": "object"}}
                            },
                        },
                    },
                }
            },
        }
        validate_openapi_schema(self.openapi_schema)
        self.dynamic_schema_info: DynamicSchemaInfo = DynamicSchemaInfo(
            chat_session_id=uuid.uuid4(), message_id=20
        )

    @patch("onyx.tools.tool_implementations.http_request.ssrf_safe_request")
    def test_custom_tool_run_get(self, mock_request: unittest.mock.MagicMock) -> None:
        """
        Test the GET method of a custom tool.
        Verifies that the tool correctly constructs the URL and makes the GET request.
        """
        mock_request.return_value = _response({"id": "123", "name": "Test Assistant"})

        tools = build_rest_tools(
            integration_id=-1,
            action_ids={"getAssistant": 1, "createAssistant": 2},
            integration_name="Shop",
            openapi_schema=self.openapi_schema,
            dynamic_schema_info=self.dynamic_schema_info,
            headers={},
            credentials=NO_CREDENTIALS,
        )

        result = tools[0].run(
            invocation=ToolInvocation(
                call_id="test",
                arguments={"assistant_id": "123"},
                cancellation=CancellationSignal(),
                update=lambda _progress: None,
            ),
            context=ToolContext(),
        )
        assert isinstance(result, ToolResult)
        expected_url = f"http://localhost:8080/{self.dynamic_schema_info.chat_session_id}/test/{self.dynamic_schema_info.message_id}/assistant/123"
        mock_request.assert_called_once_with(
            expected_url, method="GET", headers={}, **_REQUEST_KWARGS
        )

        self.assertIsNotNone(result, "Expected a result from the tool run")
        self.assertIsNotNone(
            result.details,
            "Expected details to be set",
        )
        assert isinstance(result.details, CustomToolCallSummary)
        self.assertEqual(
            result.details.tool_name,
            "mcp__Shop__getAssistant",
            "Tool name in response does not match expected value",
        )

    @patch("onyx.tools.tool_implementations.http_request.ssrf_safe_request")
    def test_custom_tool_run_post(self, mock_request: unittest.mock.MagicMock) -> None:
        """
        Test the POST method of a custom tool.
        Verifies that the tool correctly constructs the URL and makes the POST request with the given body.
        """
        mock_request.return_value = _response(
            {"id": "456", "name": "Created Assistant"}
        )

        tools = build_rest_tools(
            integration_id=-1,
            action_ids={"getAssistant": 1, "createAssistant": 2},
            integration_name="Shop",
            openapi_schema=self.openapi_schema,
            dynamic_schema_info=self.dynamic_schema_info,
            headers={},
            credentials=NO_CREDENTIALS,
        )

        result = tools[1].run(
            invocation=ToolInvocation(
                call_id="test",
                arguments={"assistant_id": "456"},
                cancellation=CancellationSignal(),
                update=lambda _progress: None,
            ),
            context=ToolContext(),
        )
        assert isinstance(result, ToolResult)
        expected_url = f"http://localhost:8080/{self.dynamic_schema_info.chat_session_id}/test/{self.dynamic_schema_info.message_id}/assistant/456"
        mock_request.assert_called_once_with(
            expected_url, method="POST", headers={}, **_REQUEST_KWARGS
        )

        self.assertIsNotNone(result, "Expected a result from the tool run")
        self.assertIsNotNone(
            result.details,
            "Expected details to be set",
        )
        assert isinstance(result.details, CustomToolCallSummary)
        self.assertEqual(
            result.details.tool_name,
            "mcp__Shop__createAssistant",
            "Tool name in response does not match expected value",
        )

    @patch("onyx.tools.tool_implementations.http_request.ssrf_safe_request")
    def test_custom_tool_with_headers(
        self, mock_request: unittest.mock.MagicMock
    ) -> None:
        """
        Test the custom tool with custom headers.
        Verifies that the tool correctly includes the custom headers in the request.
        """
        mock_request.return_value = _response({"id": "123"})

        tools = build_rest_tools(
            integration_id=-1,
            action_ids={"getAssistant": 1, "createAssistant": 2},
            integration_name="Shop",
            openapi_schema=self.openapi_schema,
            headers={
                "Authorization": "Bearer token123",
                "Custom-Header": "CustomValue",
            },
            dynamic_schema_info=self.dynamic_schema_info,
            credentials=NO_CREDENTIALS,
        )

        tools[0].run(
            invocation=ToolInvocation(
                call_id="test",
                arguments={"assistant_id": "123"},
                cancellation=CancellationSignal(),
                update=lambda _progress: None,
            ),
            context=ToolContext(),
        )
        expected_url = f"http://localhost:8080/{self.dynamic_schema_info.chat_session_id}/test/{self.dynamic_schema_info.message_id}/assistant/123"
        expected_headers = {
            "Authorization": "Bearer token123",
            "Custom-Header": "CustomValue",
        }
        mock_request.assert_called_once_with(
            expected_url,
            method="GET",
            headers=expected_headers,
            **_REQUEST_KWARGS,
        )

    def test_invalid_openapi_schema(self) -> None:
        """
        Test that an invalid OpenAPI schema raises a ValueError.
        """
        invalid_schema: dict[str, Any] = {
            "openapi": "3.0.0",
            "info": {
                "version": "1.0.0",
                "title": "Invalid API",
            },
        }

        with self.assertRaises(ValueError) as _:
            validate_openapi_schema(invalid_schema)

    @patch("onyx.tools.tool_implementations.http_request.ssrf_safe_request")
    def test_custom_tool_user_placeholders(
        self, mock_request: unittest.mock.MagicMock
    ) -> None:
        """USER_ID and USER_EMAIL placeholders are substituted across the
        OpenAPI schema (server URL, paths, headers) at tool-build time."""
        mock_request.return_value = _response({"ok": True})

        user_id = uuid.uuid4()
        user_email = "alice@example.com"

        schema: dict[str, Any] = {
            "openapi": "3.0.0",
            "info": {
                "version": "1.0.0",
                "title": "User-aware API",
                "description": "Schema with USER_ID/USER_EMAIL placeholders",
            },
            "servers": [{"url": "http://localhost:8080/users/USER_ID"}],
            "paths": {
                "/by-email/{email}": {
                    "GET": {
                        "summary": "Lookup by email",
                        "operationId": "lookupByEmail",
                        "parameters": [
                            {
                                "name": "email",
                                "in": "path",
                                "required": True,
                                "schema": {
                                    "type": "string",
                                    "default": "USER_EMAIL",
                                },
                            }
                        ],
                    }
                }
            },
        }
        validate_openapi_schema(schema)

        tools = build_rest_tools(
            integration_id=-1,
            action_ids={"lookupByEmail": 1},
            integration_name="Shop",
            openapi_schema=schema,
            headers={
                "X-Onyx-User-Id": "USER_ID",
                "X-Onyx-User-Email": "USER_EMAIL",  # pragma: allowlist secret
            },
            dynamic_schema_info=DynamicSchemaInfo(
                chat_session_id=None,
                message_id=None,
                user_id=user_id,
                user_email=user_email,
            ),
            credentials=NO_CREDENTIALS,
        )

        tools[0].run(
            invocation=ToolInvocation(
                call_id="test",
                arguments={"email": user_email},
                cancellation=CancellationSignal(),
                update=lambda _progress: None,
            ),
            context=ToolContext(),
        )

        expected_url = (
            f"http://localhost:8080/users/{user_id}/by-email/alice%40example.com"
        )
        # Custom headers do NOT receive placeholder substitution today;
        # only the OpenAPI schema string is templated.
        expected_headers = {
            "X-Onyx-User-Id": "USER_ID",
            "X-Onyx-User-Email": "USER_EMAIL",
        }
        mock_request.assert_called_once_with(
            expected_url,
            method="GET",
            headers=expected_headers,
            **_REQUEST_KWARGS,
        )

    @patch("onyx.tools.tool_implementations.http_request.ssrf_safe_request")
    def test_custom_tool_user_placeholders_unset_are_left_alone(
        self, mock_request: unittest.mock.MagicMock
    ) -> None:
        """When user_id/user_email aren't provided (e.g. anonymous user),
        the literal placeholders remain in the schema rather than being
        replaced with empty strings."""
        mock_request.return_value = _response({"ok": True})

        schema: dict[str, Any] = {
            "openapi": "3.0.0",
            "info": {
                "version": "1.0.0",
                "title": "User-aware API",
                "description": "Schema with USER_ID placeholder but no user",
            },
            "servers": [{"url": "http://localhost:8080/users/USER_ID"}],
            "paths": {
                "/ping": {
                    "GET": {
                        "summary": "Ping",
                        "operationId": "ping",
                    }
                }
            },
        }
        validate_openapi_schema(schema)

        tools = build_rest_tools(
            integration_id=-1,
            action_ids={"ping": 1},
            integration_name="Shop",
            openapi_schema=schema,
            dynamic_schema_info=DynamicSchemaInfo(
                chat_session_id=None,
                message_id=None,
                user_id=None,
                user_email=None,
            ),
            headers={},
            credentials=NO_CREDENTIALS,
        )

        tools[0].run(
            invocation=ToolInvocation(
                call_id="test",
                arguments={},
                cancellation=CancellationSignal(),
                update=lambda _progress: None,
            ),
            context=ToolContext(),
        )

        mock_request.assert_called_once_with(
            "http://localhost:8080/users/USER_ID/ping",
            method="GET",
            headers={},
            **_REQUEST_KWARGS,
        )

    def test_custom_tool_final_result(self) -> None:
        """
        Test extracting the final result from a custom tool response.
        Verifies that the tool result can be correctly extracted from the ToolResult.
        """
        mock_response = ToolResult(
            details=CustomToolCallSummary(
                response_type="json",
                tool_name="getAssistant",
                tool_result={"id": "789", "name": "Final Assistant"},
            ),
            content='{"id": "789", "name": "Final Assistant"}',
        )

        assert isinstance(mock_response.details, CustomToolCallSummary)
        final_result = mock_response.details.tool_result
        self.assertEqual(
            final_result,
            {"id": "789", "name": "Final Assistant"},
            "Final result does not match expected output",
        )


class TestSanitizeToolName(unittest.TestCase):
    """Tool names sent to Bedrock as toolUse.name must match [a-zA-Z0-9_-]+.
    User-supplied Tool.name and OpenAPI operationId can contain spaces or dots,
    so anything outside that set must be replaced with an underscore before the
    name reaches the LLM (in tool definitions or in message-history replay)."""

    def test_replaces_dots_and_spaces(self) -> None:
        self.assertEqual(
            sanitize_tool_name("ServiceNow.GetIncident"),
            "ServiceNow_GetIncident",
        )
        self.assertEqual(
            sanitize_tool_name("ServiceNow API"),
            "ServiceNow_API",
        )

    def test_preserves_valid_characters(self) -> None:
        self.assertEqual(
            sanitize_tool_name("get_assistant-v2"),
            "get_assistant-v2",
        )

    def test_operation_id_with_invalid_chars_is_sanitized(self) -> None:
        schema: dict[str, Any] = {
            "openapi": "3.0.0",
            "info": {"title": "t", "description": "d", "version": "1.0.0"},
            "servers": [{"url": "http://x"}],
            "paths": {
                "/incidents": {
                    "get": {
                        "summary": "get incidents",
                        "operationId": "ServiceNow.list incidents",
                    }
                }
            },
        }
        specs = openapi_to_method_specs(schema)
        self.assertEqual(specs[0].name, "ServiceNow_list_incidents")
        # raw_name preserves the original operationId so the UI keeps showing
        # what the user wrote, even though the LLM sees the sanitized form.
        self.assertEqual(specs[0].raw_name, "ServiceNow.list incidents")
        self.assertEqual(
            specs[0].to_tool_definition().name,
            "ServiceNow_list_incidents",
        )

    def test_colliding_sanitized_names_raise(self) -> None:
        # Two distinct operationIds that sanitize to the same value would
        # silently overwrite each other in tools_by_name; surface a clear error.
        schema: dict[str, Any] = {
            "openapi": "3.0.0",
            "info": {"title": "t", "description": "d", "version": "1.0.0"},
            "servers": [{"url": "http://x"}],
            "paths": {
                "/a": {
                    "get": {"summary": "a", "operationId": "foo.bar"},
                },
                "/b": {
                    "get": {"summary": "b", "operationId": "foo_bar"},
                },
            },
        }
        with pytest.raises(ValueError, match="sanitize to 'foo_bar'"):
            openapi_to_method_specs(schema)

    def test_duplicate_operation_id_raises(self) -> None:
        # The OpenAPI spec requires operationIds to be unique; a repeated
        # operationId would also collide in tools_by_name.
        schema: dict[str, Any] = {
            "openapi": "3.0.0",
            "info": {"title": "t", "description": "d", "version": "1.0.0"},
            "servers": [{"url": "http://x"}],
            "paths": {
                "/a": {
                    "get": {"summary": "a", "operationId": "doThing"},
                },
                "/b": {
                    "get": {"summary": "b", "operationId": "doThing"},
                },
            },
        }
        with pytest.raises(ValueError, match="Duplicate operation ID 'doThing'"):
            openapi_to_method_specs(schema)


if __name__ == "__main__":
    pytest.main([__file__])


@pytest.mark.parametrize("status_code", [200, 401, 403, 500])
def test_custom_tool_http_outcome_sets_shared_error_flag(status_code: int) -> None:
    tools = build_rest_tools(
        integration_id=1,
        action_ids={"status": 1},
        integration_name="Shop",
        dynamic_schema_info=_NO_PLACEHOLDERS,
        openapi_schema={
            "openapi": "3.0.0",
            "info": {"title": "Status", "version": "1.0.0"},
            "servers": [{"url": "https://example.com"}],
            "paths": {
                "/status": {
                    "get": {
                        "operationId": "status",
                        "summary": "Get status",
                        "responses": {},
                    }
                }
            },
        },
        headers={},
        credentials=NO_CREDENTIALS,
    )
    response = _response({"message": "upstream response"}, status=status_code)
    with patch(
        "onyx.tools.tool_implementations.http_request.ssrf_safe_request",
        return_value=response,
    ):
        result = tools[0].run(
            ToolInvocation(
                call_id="status",
                arguments={},
                cancellation=CancellationSignal(),
                update=lambda _progress: None,
            ),
            ToolContext(),
        )
        assert isinstance(result, ToolResult)
    assert result.is_error is (status_code >= 400)
    assert "upstream response" in result.text
    assert isinstance(result.details, CustomToolCallSummary)
    assert result.details.integration_id == 1


@pytest.mark.parametrize(
    ("body", "is_error"),
    [
        ({"data": {"close": {"id": "7"}}}, False),
        ({"data": {"close": None}, "errors": [{"message": "not allowed"}]}, True),
    ],
)
def test_a_graphql_response_with_errors_is_an_error(
    body: dict[str, Any], is_error: bool
) -> None:
    schema = parse_graphql_schema(
        "type T { id: ID! }\ntype Query { t: T }\ntype Mutation { close(id: ID!): T }"
    )
    tool = GraphQLTool(
        integration_id=1,
        action_id=1,
        integration_name="Shop",
        action_key="mutation.close",
        schema=schema,
        field=dict(graphql_root_fields(schema))["mutation.close"],
        parameters=graphql_action_parameters(schema)["mutation.close"],
        endpoint_url="https://example.com/graphql",
        headers={},
        approval=None,
        credentials=NO_CREDENTIALS,
    )
    response = _response(body)
    with patch(
        "onyx.tools.tool_implementations.http_request.ssrf_safe_request",
        return_value=response,
    ):
        result = tool.run(
            ToolInvocation(
                call_id="close",
                arguments={"id": "7"},
                cancellation=CancellationSignal(),
                update=lambda _progress: None,
            ),
            ToolContext(),
        )
    assert isinstance(result, ToolResult)
    assert result.is_error is is_error
    assert json.loads(result.text) == body


@pytest.mark.parametrize(
    ("content_type", "response_type"),
    [("text/csv", "csv"), ("image/png", "image")],
)
def test_custom_tool_file_response_is_serialized_for_llm(
    content_type: str, response_type: str
) -> None:
    tools = build_rest_tools(
        integration_id=1,
        action_ids={"getFile": 1},
        integration_name="Shop",
        dynamic_schema_info=_NO_PLACEHOLDERS,
        openapi_schema={
            "openapi": "3.0.0",
            "info": {"title": "Files", "version": "1.0.0"},
            "servers": [{"url": "https://example.com"}],
            "paths": {
                "/file": {
                    "get": {
                        "operationId": "getFile",
                        "summary": "Get a file",
                        "responses": {},
                    }
                }
            },
        },
        headers={},
        credentials=NO_CREDENTIALS,
    )
    mock_response = _response(b"file-bytes", content_type=content_type)
    with (
        patch(
            "onyx.tools.tool_implementations.http_request.ssrf_safe_request",
            return_value=mock_response,
        ),
        patch.object(
            type(tools[0]),
            "_save_and_get_file_references",
            return_value=["file-1"],
        ),
    ):
        result = tools[0].run(
            ToolInvocation(
                call_id="file",
                arguments={},
                cancellation=CancellationSignal(),
                update=lambda _progress: None,
            ),
            ToolContext(),
        )
        assert isinstance(result, ToolResult)

    assert isinstance(result.details, CustomToolCallSummary)
    assert result.details.response_type == response_type
    assert result.text == '{"file_ids":["file-1"]}'


def _schema(server_url: str) -> dict[str, Any]:
    return {
        "openapi": "3.0.0",
        "info": {"title": "Ping", "description": "Ping API", "version": "1.0.0"},
        "servers": [{"url": server_url}],
        "paths": {
            "/ping": {
                "post": {
                    "operationId": "ping",
                    "summary": "Ping",
                    "requestBody": {
                        "content": {"application/json": {"schema": {"type": "object"}}}
                    },
                }
            }
        },
    }


def _addr_info(ip: str) -> list[tuple[Any, ...]]:
    return [(None, None, None, "", (ip, 0))]


# In BLOCKED_HOSTNAMES, so the shared floor in utils/url.py blocks them even
# when custom-tool checks are off.
_METADATA_URLS = [
    "http://169.254.169.254/latest/meta-data",
    "http://[fd00:ec2::254]/",
    "http://metadata.google.internal/",
]
_PRIVATE_URLS = ["http://10.0.0.5", "http://192.168.1.10"]
_LOOPBACK_URL = "http://127.0.0.1:8080"
_BELOW_DISABLED_LEVELS = [
    SSRFProtectionLevel.VALIDATE_ALL,
    SSRFProtectionLevel.VALIDATE_LLM,
    SSRFProtectionLevel.ALLOW_PRIVATE_NETWORK,
]


@pytest.mark.parametrize("multi_tenant", [False, True])
@pytest.mark.parametrize("level", list(SSRFProtectionLevel))
@pytest.mark.parametrize("url", _METADATA_URLS)
def test_metadata_url_blocked_at_every_level(
    monkeypatch: pytest.MonkeyPatch,
    url: str,
    level: SSRFProtectionLevel,
    multi_tenant: bool,
) -> None:
    _set_ssrf_level(monkeypatch, level, multi_tenant)
    with pytest.raises(SSRFException):
        validate_api_app_url(url, resolve_dns=False)


@pytest.mark.parametrize("level", list(SSRFProtectionLevel))
@pytest.mark.parametrize("url", _PRIVATE_URLS)
def test_private_url_allowed_on_self_hosted(
    monkeypatch: pytest.MonkeyPatch, url: str, level: SSRFProtectionLevel
) -> None:
    _set_ssrf_level(monkeypatch, level)
    validate_api_app_url(url, resolve_dns=False)


@pytest.mark.parametrize("level", _BELOW_DISABLED_LEVELS)
def test_loopback_blocked_on_self_hosted_below_disabled(
    monkeypatch: pytest.MonkeyPatch, level: SSRFProtectionLevel
) -> None:
    _set_ssrf_level(monkeypatch, level)
    with pytest.raises(SSRFException):
        validate_api_app_url(_LOOPBACK_URL, resolve_dns=False)


def test_loopback_allowed_on_self_hosted_when_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_ssrf_level(monkeypatch, SSRFProtectionLevel.DISABLED)
    validate_api_app_url(_LOOPBACK_URL, resolve_dns=False)


_LINK_LOCAL_URLS = [
    "http://[fe80::1]/",
    "http://169.254.10.10/",
    "http://[::ffff:169.254.169.254]/latest/meta-data",
    "http://[::ffff:a9fe:a9fe]/",
]


@pytest.mark.parametrize("multi_tenant", [False, True])
@pytest.mark.parametrize("level", list(SSRFProtectionLevel))
@pytest.mark.parametrize("url", _LINK_LOCAL_URLS)
def test_link_local_blocked_at_every_level(
    monkeypatch: pytest.MonkeyPatch,
    url: str,
    level: SSRFProtectionLevel,
    multi_tenant: bool,
) -> None:
    _set_ssrf_level(monkeypatch, level, multi_tenant)
    with pytest.raises(SSRFException):
        validate_api_app_url(url, resolve_dns=False)
    with patch("onyx.utils.url._pinned_request") as pinned:
        _assert_failed(_run_ping(url), status_code=None)
        pinned.assert_not_called()


@pytest.mark.parametrize("level", list(SSRFProtectionLevel))
@pytest.mark.parametrize("url", [*_PRIVATE_URLS, _LOOPBACK_URL])
def test_private_and_loopback_blocked_on_cloud(
    monkeypatch: pytest.MonkeyPatch, url: str, level: SSRFProtectionLevel
) -> None:
    _set_ssrf_level(monkeypatch, level, multi_tenant=True)
    with pytest.raises(SSRFException):
        validate_api_app_url(url, resolve_dns=False)


@pytest.mark.parametrize(
    "level", [SSRFProtectionLevel.VALIDATE_ALL, SSRFProtectionLevel.VALIDATE_LLM]
)
@pytest.mark.parametrize("url", _PRIVATE_URLS)
def test_member_private_integration_cannot_reach_private_hosts(
    monkeypatch: pytest.MonkeyPatch, url: str, level: SSRFProtectionLevel
) -> None:
    """No admin checked the URL of a member's private integration, so it gets
    the admin SSRF level and not the private-network allowance of admins."""
    _set_ssrf_level(monkeypatch, level)
    with pytest.raises(SSRFException):
        validate_api_app_url(url, resolve_dns=False, member_private=True)
    with patch("onyx.utils.url._pinned_request") as pinned:
        _assert_failed(_run_ping(url, member_private=True), status_code=None)
        pinned.assert_not_called()


@pytest.mark.parametrize("url", _PRIVATE_URLS)
def test_member_private_integration_follows_allow_private_network(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    _set_ssrf_level(monkeypatch, SSRFProtectionLevel.ALLOW_PRIVATE_NETWORK)
    validate_api_app_url(url, resolve_dns=False, member_private=True)
    with pytest.raises(SSRFException):
        validate_api_app_url(_LOOPBACK_URL, resolve_dns=False, member_private=True)


def test_save_rejects_metadata_server_url() -> None:
    for blocked_url in ("http://169.254.169.254", _LOOPBACK_URL):
        with pytest.raises(OnyxError) as exc_info:
            validate_openapi_definition(_schema(blocked_url))
        assert exc_info.value.status_code == 400
    validate_openapi_definition(_schema("http://10.0.0.5"))


@pytest.mark.parametrize(
    "servers",
    [
        [{"url": 123}],
        [{"url": "   "}],
        [{}],
        None,
        [{"url": "https://[api.example.com"}],
    ],
)
def test_save_rejects_invalid_server_url(servers: list[dict[str, Any]] | None) -> None:
    schema = _schema("https://api.example.com")
    if servers is None:
        del schema["servers"]
    else:
        schema["servers"] = servers
    with pytest.raises(OnyxError) as exc_info:
        validate_openapi_definition(schema)
    assert exc_info.value.status_code == 400


def test_custom_tool_route_rejects_a_spec_with_no_operations() -> None:
    """A REST integration may have no endpoints; a custom tool may not."""
    schema = {**_schema("https://api.example.com"), "paths": {}}
    validate_openapi_definition(schema)
    with pytest.raises(OnyxError) as exc_info:
        validate_tool(ValidateToolRequest(definition=schema), unittest.mock.MagicMock())
    assert "No methods found" in exc_info.value.detail


def _run_ping(server_url: str, member_private: bool = False) -> ToolResult:
    tool = build_rest_tools(
        integration_id=1,
        action_ids={"ping": 1},
        integration_name="Shop",
        openapi_schema=_schema(server_url),
        dynamic_schema_info=_NO_PLACEHOLDERS,
        headers={},
        credentials=NO_CREDENTIALS,
        member_private=member_private,
    )[0]
    response = tool.run(
        ToolInvocation(
            call_id="ping",
            arguments={"requestBody": {"q": 1}},
            cancellation=CancellationSignal(),
            update=lambda _: None,
        ),
        ToolContext(),
    )
    assert isinstance(response, ToolResult)
    from onyx.chat.renderer import ToolRenderer
    from onyx.llm.models import ToolCall
    from onyx.server.query_and_chat.placement import Placement
    from onyx.server.query_and_chat.streaming_models import CustomToolDelta

    packets = ToolRenderer(
        ToolCall(id="ping", name=tool.name, arguments={}),
        Placement(turn_index=0),
        tool_id=1,
    ).complete(response)
    deltas = [
        packet.obj for packet in packets if isinstance(packet.obj, CustomToolDelta)
    ]
    assert len(deltas) == 1
    assert isinstance(response.details, CustomToolCallSummary)
    error = deltas[0].error
    expected = response.details.error
    assert (error.model_dump() if error else None) == (
        expected.model_dump() if expected else None
    )
    return response


def _assert_failed(
    response: ToolResult, status_code: int | None, is_unreachable: bool = False
) -> None:
    assert isinstance(response.details, CustomToolCallSummary)
    assert response.is_error
    assert response.details.integration_id == 1
    error = response.details.error
    assert error is not None
    assert not error.is_auth_error
    assert error.status_code == status_code
    assert error.is_unreachable == is_unreachable
    assert response.text == error.message


@pytest.mark.parametrize(
    ("level", "multi_tenant", "resolved_ip"),
    [
        (SSRFProtectionLevel.DISABLED, False, "169.254.169.254"),
        (SSRFProtectionLevel.VALIDATE_ALL, False, "127.0.0.1"),
        (SSRFProtectionLevel.DISABLED, True, "10.0.0.5"),
    ],
)
def test_call_blocks_host_resolving_to_blocked_ip(
    monkeypatch: pytest.MonkeyPatch,
    level: SSRFProtectionLevel,
    multi_tenant: bool,
    resolved_ip: str,
) -> None:
    _set_ssrf_level(monkeypatch, level, multi_tenant)
    with (
        patch(
            "onyx.utils.url.socket.getaddrinfo", return_value=_addr_info(resolved_ip)
        ),
        patch("onyx.utils.url._pinned_request") as pinned,
    ):
        _assert_failed(_run_ping("https://api.example.com"), status_code=None)
        pinned.assert_not_called()


def test_call_pins_private_ip_on_self_hosted() -> None:
    response = _response({"ok": True})
    with (
        patch("onyx.utils.url.socket.getaddrinfo", return_value=_addr_info("10.0.0.5")),
        patch("onyx.utils.url._pinned_request", return_value=response) as pinned,
    ):
        _run_ping("http://internal.corp:8080")
    pinned.assert_called_once()
    args, kwargs = pinned.call_args
    assert args[:5] == (
        "post",
        "http://internal.corp:8080/ping",
        "10.0.0.5",
        "internal.corp",
        8080,
    )
    assert args[6] == TOOL_REQUEST_TIMEOUT
    assert kwargs == {"json": {"q": 1}, "stream": True, "trust_env": True}


def test_call_refuses_redirect(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_ssrf_level(monkeypatch, SSRFProtectionLevel.DISABLED)
    redirect = unittest.mock.MagicMock()
    redirect.is_redirect = True
    redirect.status_code = 302
    redirect.headers = {"Location": "http://169.254.169.254/latest/meta-data"}
    with (
        patch("onyx.utils.url.socket.getaddrinfo", return_value=_addr_info("8.8.8.8")),
        patch("onyx.utils.url._pinned_request", return_value=redirect) as pinned,
    ):
        _assert_failed(_run_ping("https://api.example.com"), status_code=302)
    pinned.assert_called_once()


def test_validate_all_allows_private_network_on_self_hosted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Accepted risk (ENG-4421): self-hosted custom tools reach RFC1918 hosts
    even at VALIDATE_ALL. Change this test only with a deliberate policy change."""
    _set_ssrf_level(monkeypatch, SSRFProtectionLevel.VALIDATE_ALL)
    validate_openapi_definition(_schema("http://10.0.0.1"))
    response = _response({"ok": True})
    with patch("onyx.utils.url._pinned_request", return_value=response) as pinned:
        result = _run_ping("http://10.0.0.1")
    pinned.assert_called_once()
    assert isinstance(result.details, CustomToolCallSummary)
    assert result.details.error is None


_RAW_URLLIB3_MESSAGE = (
    "HTTPConnectionPool(host='10.255.255.1', port=80): Max retries exceeded "
    "with url: /ping (Caused by ConnectTimeoutError("
    "<urllib3.connection.HTTPConnection object at 0x1>, "
    "'Connection to 10.255.255.1 timed out. (connect timeout=10)'))"
)


@pytest.mark.parametrize(
    ("error", "expected_reason"),
    [
        (
            requests.exceptions.ConnectTimeout(_RAW_URLLIB3_MESSAGE),
            "The server did not answer in time.",
        ),
        (
            requests.exceptions.ReadTimeout(_RAW_URLLIB3_MESSAGE),
            "The server did not answer in time.",
        ),
        (
            requests.exceptions.ConnectionError(_RAW_URLLIB3_MESSAGE),
            "The connection to the server failed.",
        ),
    ],
)
def test_call_network_error_returns_clean_message(
    error: requests.exceptions.RequestException, expected_reason: str
) -> None:
    with patch("onyx.utils.url._pinned_request", side_effect=error):
        response = _run_ping("http://10.255.255.1")
    _assert_failed(response, status_code=None, is_unreachable=True)
    assert response.text == expected_reason
    for internal_detail in ("urllib3", "HTTPConnectionPool", "Max retries", "10.255"):
        assert internal_detail not in response.text


@pytest.mark.parametrize(
    ("content_type", "text"),
    [
        ("text/plain; charset=iso-8859-1", "café"),
        ("text/plain", "caf�"),
        ("text/plain; charset=no-such-charset", "caf�"),
    ],
)
def test_response_text_follows_the_charset(content_type: str, text: str) -> None:
    response = ToolResponse(
        status_code=200, content_type=content_type, body="café".encode("latin-1")
    )
    assert response.text == text


def _items_tool(path: str) -> Any:
    parameters = [
        {"name": name, "in": "path", "required": True, "schema": {"type": "string"}}
        for name in ("a", "b")
        if f"{{{name}}}" in path
    ]
    schema = {
        "openapi": "3.0.0",
        "info": {"title": "Items", "description": "Items", "version": "1.0.0"},
        "servers": [{"url": "https://api.example.com/v1/team"}],
        "paths": {
            path: {
                "get": {
                    "operationId": "getItem",
                    "summary": "Get",
                    "parameters": parameters,
                }
            }
        },
    }
    return build_rest_tools(
        integration_id=1,
        action_ids={"getItem": 1},
        integration_name="Shop",
        openapi_schema=schema,
        dynamic_schema_info=_NO_PLACEHOLDERS,
        headers={"Authorization": "Bearer secret"},
        credentials=NO_CREDENTIALS,
    )[0]


@pytest.mark.parametrize(
    ("path", "arguments"),
    [
        ("/items/{a}", {"a": ".."}),
        ("/{a}/{b}", {"a": "..", "b": ".."}),
        ("/{a}{b}", {"a": ".", "b": "."}),
    ],
)
def test_a_path_parameter_cannot_leave_the_server_url(
    path: str, arguments: dict[str, Any]
) -> None:
    """A client removes '.' and '..' segments, so a value that the model
    chooses must not move the credential to a path outside the server URL."""
    tool = _items_tool(path)
    with (
        patch("onyx.utils.url.socket.getaddrinfo", return_value=_addr_info("8.8.8.8")),
        patch("onyx.utils.url._pinned_request") as pinned,
    ):
        response = tool.run(
            ToolInvocation(
                call_id="get",
                arguments=arguments,
                cancellation=CancellationSignal(),
                update=lambda _: None,
            ),
            ToolContext(),
        )
    assert isinstance(response, ToolResult)
    assert response.is_error
    pinned.assert_not_called()


def test_graphql_parameters_count_enum_values_and_default_selections() -> None:
    """A large enum or return type used by many fields is copied into each
    field's parameters, so the shared budget counts what is copied."""
    names = [f"v{i}" for i in range(1000)]
    fields = "\n".join(f"f{i}(e: Big): Wide" for i in range(300))
    schema = parse_graphql_schema(
        f"enum Big {{ {' '.join(names)} }}\n"
        f"type Wide {{ {' '.join(f'{name}: Int' for name in names)} }}\n"
        f"type Query {{ {fields} }}"
    )

    text = json.dumps(graphql_action_parameters(schema))

    copies = len(re.findall(r'[" ]v\d+\b', text))
    assert copies <= _MAX_INLINED_NODES
    small = parse_graphql_schema(
        "enum E { A B }\ntype T { a: Int }\ntype Query { f(e: E): T }"
    )
    assert graphql_action_parameters(small)["query.f"]["properties"] == {
        "e": {"type": "string", "enum": ["A", "B"]},
        "selection": {
            "type": "string",
            "description": "The fields to return, as a GraphQL selection set. Default: { a }",
        },
    }


@pytest.mark.parametrize("url", ["http://169.254.169.254/graphql", _LOOPBACK_URL])
def test_graphql_and_spec_fetches_refuse_blocked_hosts(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    """The GraphQL endpoint save, the introspection call and the spec URL
    import refuse a metadata or loopback host and open no connection. The two
    setup fetches answer BAD_GATEWAY with the SSRF Protection hint."""
    from onyx.error_handling.error_codes import OnyxErrorCode
    from onyx.integrations import service
    from onyx.server.features.integrations.models import (
        GraphQLConfigInput,
        GraphQLIntrospectRequest,
        OpenApiEndpointsRequest,
    )

    settings = unittest.mock.MagicMock()
    settings.ssrf_protection_level = SSRFProtectionLevel.VALIDATE_ALL
    monkeypatch.setattr(service, "get_security_settings", lambda: settings)
    hint = "SSRF Protection to Disabled" if url == _LOOPBACK_URL else "never permitted"
    with patch("onyx.utils.url._pinned_request") as pinned:
        with pytest.raises(OnyxError):
            service._graphql_endpoint_url(
                GraphQLConfigInput(
                    endpoint_url=url, graphql_schema="type Query { a: Int }"
                )
            )
        with pytest.raises(OnyxError) as introspection:
            service.introspect_graphql_endpoint(
                GraphQLIntrospectRequest(endpoint_url=url)
            )
        with pytest.raises(OnyxError) as spec_fetch:
            service.import_openapi_document(OpenApiEndpointsRequest(spec_url=url))
    pinned.assert_not_called()
    for error in (introspection.value, spec_fetch.value):
        assert error.error_code is OnyxErrorCode.BAD_GATEWAY
        assert hint in error.detail


@pytest.mark.parametrize("status", [404, 405, 500])
def test_a_setup_fetch_that_answers_an_error(status: int) -> None:
    """An endpoint that answers introspection with an error is no GraphQL one.
    A spec URL that answers an error is reachable but is not a spec, so it is
    INVALID_INPUT, and the client goes on to try GraphQL."""
    from onyx.error_handling.error_codes import OnyxErrorCode
    from onyx.integrations import service
    from onyx.server.features.integrations.models import (
        GraphQLIntrospectRequest,
        OpenApiEndpointsRequest,
    )

    response = _response({"error": "no"}, status=status)
    response.__enter__.return_value = response
    with (
        patch.object(service, "get_security_settings"),
        patch(
            "onyx.utils.url._validate_and_resolve_url",
            return_value=("1.2.3.4", "api.example.com", 443),
        ),
        patch("onyx.utils.url._pinned_request", return_value=response),
    ):
        with pytest.raises(OnyxError) as introspection:
            service.introspect_graphql_endpoint(
                GraphQLIntrospectRequest(endpoint_url="https://api.example.com/graphql")
            )
        with pytest.raises(OnyxError) as spec_fetch:
            service.import_openapi_document(
                OpenApiEndpointsRequest(spec_url="https://api.example.com/spec.json")
            )
    assert introspection.value.error_code is OnyxErrorCode.INVALID_INPUT
    assert spec_fetch.value.error_code is OnyxErrorCode.INVALID_INPUT


@pytest.mark.parametrize(
    ("url", "status", "body", "key", "detail", "needs_key"),
    [
        (
            "https://api.example.com/graphql",
            405,
            b"",
            None,
            "Could not load the schema. This URL is not a GraphQL endpoint.",
            False,
        ),
        # GitHub's GraphQL endpoint refuses a call with no sign-in.
        (
            "https://api.example.com/graphql",
            401,
            b'{"message": "Requires authentication"}',
            None,
            "This looks like a GraphQL API that needs a key. "
            "Add the key, or upload the schema.",
            True,
        ),
        (
            "https://api.example.com/q",
            403,
            b'{"errors": [{"message": "Sign in."}]}',
            None,
            "This looks like a GraphQL API that needs a key. "
            "Add the key, or upload the schema.",
            True,
        ),
        (
            "https://api.example.com/v1",
            401,
            b"no",
            None,
            "Could not load the schema. This URL is not a GraphQL endpoint.",
            False,
        ),
        (
            "https://api.example.com/graphql",
            401,
            b"",
            "bad",
            "The endpoint refused the key. Check the key.",
            False,
        ),
    ],
)
def test_a_refused_introspection_says_why(
    url: str,
    status: int,
    body: bytes,
    key: str | None,
    detail: str,
    needs_key: bool,
) -> None:
    """A refused introspection says in plain words what to do. An endpoint
    that looks like GraphQL and needs a key gets ``needs_key``, so the add
    flow does not take it for a REST API; with a key, the key is sent, and a
    refused key is a credential error that the add flow shows under the key
    field."""
    from onyx.error_handling.error_codes import OnyxErrorCode
    from onyx.integrations import service
    from onyx.server.features.integrations.models import GraphQLIntrospectRequest

    response = _response(body, status=status)
    with (
        patch.object(service, "get_security_settings"),
        patch(
            "onyx.utils.url._validate_and_resolve_url",
            return_value=("1.2.3.4", "api.example.com", 443),
        ),
        patch("onyx.utils.url._pinned_request", return_value=response) as pinned,
        pytest.raises(OnyxError) as error,
    ):
        service.introspect_graphql_endpoint(
            GraphQLIntrospectRequest(
                endpoint_url=url,
                header_template={"Authorization": "Bearer {api_key}"} if key else None,
                fields={"api_key": key} if key else {},
            )
        )
    assert error.value.error_code is (
        OnyxErrorCode.CREDENTIAL_INVALID if key else OnyxErrorCode.INVALID_INPUT
    )
    assert error.value.detail == detail
    assert bool((error.value.extra or {}).get("needs_key")) is needs_key
    sent = pinned.call_args.args[5] or {}
    assert sent.get("Authorization") == (f"Bearer {key}" if key else None)


@pytest.mark.parametrize(
    ("level", "reaches"),
    [
        (SSRFProtectionLevel.VALIDATE_ALL, False),
        (SSRFProtectionLevel.ALLOW_PRIVATE_NETWORK, True),
    ],
)
def test_introspection_follows_the_admin_ssrf_level(
    monkeypatch: pytest.MonkeyPatch, level: SSRFProtectionLevel, reaches: bool
) -> None:
    """Introspection is an admin setup fetch, like the spec URL import and an
    MCP server: a private host needs the Allow private network level. Chat
    tool calls keep their own policy (ENG-4421)."""
    from onyx.integrations import service
    from onyx.server.features.integrations.models import GraphQLIntrospectRequest

    settings = unittest.mock.MagicMock()
    settings.ssrf_protection_level = level
    monkeypatch.setattr(service, "get_security_settings", lambda: settings)
    response = _response({"data": None})
    with patch("onyx.utils.url._pinned_request", return_value=response) as pinned:
        with pytest.raises(OnyxError):
            service.introspect_graphql_endpoint(
                GraphQLIntrospectRequest(endpoint_url="http://10.0.0.1/graphql")
            )
    assert pinned.called is reaches


def test_introspection_uses_the_http_rules_of_the_spec_fetch() -> None:
    """Introspection is a setup fetch: the spec fetch timeout, no proxy or
    netrc from the environment, and no redirect."""
    from onyx.integrations import service
    from onyx.server.features.integrations.models import GraphQLIntrospectRequest

    response = _response({"data": None})
    with (
        patch.object(service, "get_security_settings"),
        patch(
            "onyx.utils.url._validate_and_resolve_url",
            return_value=("1.2.3.4", "api.example.com", 443),
        ),
        patch("onyx.utils.url._pinned_request", return_value=response) as pinned,
        pytest.raises(OnyxError),
    ):
        service.introspect_graphql_endpoint(
            GraphQLIntrospectRequest(endpoint_url="https://api.example.com/graphql")
        )
    args, kwargs = pinned.call_args
    assert args[6] == service._SPEC_FETCH_TIMEOUT_SECONDS
    assert kwargs["trust_env"] is False


@pytest.mark.parametrize(
    "data",
    [None, {"__schema": {"queryType": {"name": "Query"}}}],
)
def test_a_bad_introspection_result_is_an_invalid_input(data: object) -> None:
    from onyx.error_handling.error_codes import OnyxErrorCode
    from onyx.integrations import service
    from onyx.server.features.integrations.models import GraphQLIntrospectRequest

    response = http_request.ToolResponse(
        status_code=200,
        content_type="application/json",
        body=json.dumps({"data": data}).encode(),
    )
    with patch.object(service, "send_tool_request", return_value=response):
        with pytest.raises(OnyxError) as error:
            service.introspect_graphql_endpoint(
                GraphQLIntrospectRequest(endpoint_url="https://api.example.com/graphql")
            )
    assert error.value.error_code is OnyxErrorCode.INVALID_INPUT


@pytest.mark.parametrize(
    ("body", "detail", "graphql_error"),
    [
        (
            {"errors": [{"message": "Ticket service unavailable"}]},
            "The API answered with an error: Ticket service unavailable.",
            True,
        ),
        (
            {"data": None, "errors": [{"message": "Introspection is off."}]},
            "The API answered with an error: Introspection is off.",
            True,
        ),
        (
            {
                "data": {"__schema": None},
                "errors": [{"message": "Introspection disabled"}],
            },
            "The API answered with an error: Introspection disabled.",
            True,
        ),
        (
            {"status": "ok"},
            "Could not load the schema. This URL is not a GraphQL endpoint.",
            False,
        ),
        (
            "<html></html>",
            "Could not load the schema. This URL is not a GraphQL endpoint.",
            False,
        ),
    ],
)
def test_an_introspection_answer_with_no_schema_says_why(
    body: object, detail: str, graphql_error: bool
) -> None:
    """A 2xx answer with no schema gives the GraphQL error of the API, or
    says that the URL is not a GraphQL endpoint (C-D3, C-D4, C-D5)."""
    from onyx.error_handling.error_codes import OnyxErrorCode
    from onyx.integrations import service
    from onyx.server.features.integrations.models import GraphQLIntrospectRequest

    response = http_request.ToolResponse(
        status_code=200,
        content_type="application/json",
        body=(body if isinstance(body, str) else json.dumps(body)).encode(),
    )
    with patch.object(service, "send_tool_request", return_value=response):
        with pytest.raises(OnyxError) as error:
            service.introspect_graphql_endpoint(
                GraphQLIntrospectRequest(endpoint_url="https://api.example.com/q")
            )
    assert error.value.error_code is OnyxErrorCode.INVALID_INPUT
    assert error.value.detail == detail
    assert bool((error.value.extra or {}).get("graphql_error")) is graphql_error


class _DripStream:
    """A server that sends one byte every 10 ms for one second. Closing the
    read side ends the stream at once."""

    def __init__(self) -> None:
        self._left = 100
        self._shut = threading.Event()

    def _next(self) -> bytes:
        if self._left == 0 or self._shut.wait(0.01):
            return b""
        self._left -= 1
        return b"x"

    def read1(self, _amt: int = -1, decode_content: bool = True) -> bytes:  # noqa: ARG002
        return self._next()

    def read(self, _amt: int | None = None, decode_content: bool = True) -> bytes:  # noqa: ARG002
        return self._next()

    def shutdown(self) -> None:
        self._shut.set()

    def close(self) -> None:
        self._shut.set()


def _drip_response() -> requests.Response:
    response = requests.Response()
    response.status_code = 200
    response.headers["Content-Type"] = "application/json"
    response.raw = _DripStream()
    return response


def test_a_slow_tool_response_body_is_a_timeout() -> None:
    """The read timeout bounds the whole body, not only each read."""
    with patch.object(http_request, "ssrf_safe_request", return_value=_drip_response()):
        with pytest.raises(ToolRequestError) as error:
            http_request.send_tool_request(
                "GET",
                "https://api.example.com/slow",
                headers={},
                ssrf=http_request.tool_request_ssrf_params(),
                timeout=(1, 0.2),
            )
    assert error.value.failure is ToolRequestFailure.TIMEOUT


def test_a_slow_spec_body_is_a_bad_gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    from onyx.error_handling.error_codes import OnyxErrorCode
    from onyx.integrations import service
    from onyx.server.features.integrations.models import OpenApiEndpointsRequest

    monkeypatch.setattr(service, "_SPEC_FETCH_TIMEOUT_SECONDS", 0.2)
    with (
        patch.object(service, "get_security_settings"),
        patch.object(service, "ssrf_safe_get", return_value=_drip_response()),
        pytest.raises(OnyxError) as error,
    ):
        service.import_openapi_document(
            OpenApiEndpointsRequest(spec_url="https://api.example.com/spec.json")
        )
    assert error.value.error_code is OnyxErrorCode.BAD_GATEWAY


@pytest.mark.parametrize(
    ("options", "values", "expected"),
    [
        ({}, ["blue", "black"], "color=blue&color=black"),
        ({"style": "form", "explode": True}, ["a,b", "x&y"], "color=a%2Cb&color=x%26y"),
        ({"style": "form", "explode": False}, ["a,b", "x&y"], "color=a%2Cb,x%26y"),
        ({}, [""], "color="),
        (
            {"schema": {"type": "array", "items": {"type": "integer"}}},
            [1, 2],
            "color=1&color=2",
        ),
        (
            {
                "schema": {"type": "array", "items": {"type": "boolean"}},
                "explode": False,
            },
            [True, False],
            "color=true,false",
        ),
        ({}, [], ""),
        ({"style": "form", "explode": False}, [], ""),
        ({}, None, ""),
        ({"required": True}, [], None),
        ({"required": True, "explode": False}, [], None),
        ({"required": True}, ["blue", "black"], "color=blue&color=black"),
        ({"required": True, "explode": False}, ["blue", "black"], "color=blue,black"),
    ],
)
def test_rest_tool_serializes_form_query_arrays(
    options: dict[str, Any], values: list[JsonValue] | None, expected: str | None
) -> None:
    schema: dict[str, Any] = {
        "openapi": "3.0.3",
        "info": {"title": "Items", "version": "1"},
        "servers": [{"url": "https://example.com"}],
        "paths": {
            "/items/{collection}": {
                "get": {
                    "operationId": "listItems",
                    "summary": "List items",
                    "parameters": [
                        {
                            "name": "collection",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "string"},
                        },
                        {
                            "name": "color",
                            "in": "query",
                            "schema": {
                                "type": "array",
                                "items": {"type": "string"},
                            },
                            **options,
                        },
                        {
                            "name": "q",
                            "in": "query",
                            "schema": {"type": "string"},
                        },
                    ],
                }
            }
        },
    }
    (tool,) = build_rest_tools(
        integration_id=-1,
        action_ids={"listItems": 1},
        integration_name="Shop",
        openapi_schema=schema,
        dynamic_schema_info=_NO_PLACEHOLDERS,
        headers={},
        credentials=NO_CREDENTIALS,
    )
    arguments: dict[str, JsonValue] = {"collection": "a/b", "q": "one & two"}
    if values is not None:
        arguments["color"] = values
    query = f"{expected}&" if expected else ""
    with patch(
        "onyx.tools.tool_implementations.http_request.ssrf_safe_request"
    ) as mock_request:
        mock_request.return_value = _response({"ok": True})
        result = tool.run(
            invocation=ToolInvocation(
                call_id="test",
                arguments=arguments,
                cancellation=CancellationSignal(),
                update=lambda _progress: None,
            ),
            context=ToolContext(),
        )
        assert isinstance(result, ToolResult)
        if expected is None:
            assert result.is_error
            assert "requires at least one value" in result.content
            mock_request.assert_not_called()
            return
        assert not result.is_error
        mock_request.assert_called_once_with(
            f"https://example.com/items/a%2Fb?{query}q=one+%26+two",
            method="get",
            headers={},
            **_REQUEST_KWARGS,
        )


def _query_array_schema(
    options: dict[str, Any], array: dict[str, Any]
) -> dict[str, Any]:
    return {
        "openapi": "3.0.3",
        "info": {"title": "Items", "version": "1"},
        "servers": [{"url": "https://example.com"}],
        "paths": {
            "/items": {
                "get": {
                    "operationId": "listItems",
                    "summary": "List items",
                    "parameters": [
                        {
                            "name": "color",
                            "in": "query",
                            "schema": array,
                            **options,
                        }
                    ],
                }
            }
        },
    }


@pytest.mark.parametrize(
    ("options", "initial_min", "expected_min"),
    [
        ({"required": True}, None, 1),
        ({"required": True, "style": "form", "explode": False}, 0, 1),
        ({"required": True}, 3, 3),
        ({}, None, None),
        ({"required": True, "style": "pipeDelimited"}, None, None),
    ],
)
def test_form_query_array_advertised_min_items(
    options: dict[str, Any], initial_min: int | None, expected_min: int | None
) -> None:
    array: dict[str, Any] = {"type": "array", "items": {"type": "string"}}
    if initial_min is not None:
        array["minItems"] = initial_min
    schema = _query_array_schema({**options, "description": "Color choices"}, array)
    (method,) = openapi_to_method_specs(schema)
    properties = method.to_tool_definition().parameters["properties"]
    assert isinstance(properties, dict)
    color = properties["color"]
    assert isinstance(color, dict)
    assert color.get("minItems") == expected_min
    assert color["description"] == "Color choices"
    assert array.get("minItems") == initial_min


@pytest.mark.parametrize(
    ("options", "should_reject"),
    [
        ({"required": True}, True),
        ({"required": True, "style": "form", "explode": False}, True),
        ({}, False),
        ({"required": True, "style": "pipeDelimited"}, False),
    ],
)
def test_import_empty_only_form_query_array(
    options: dict[str, Any], should_reject: bool
) -> None:
    schema = _query_array_schema(
        options, {"type": "array", "items": {"type": "string"}, "maxItems": 0}
    )
    if should_reject:
        with pytest.raises(ValueError, match="requires at least one item"):
            validate_openapi_schema(schema, check_server_url=False)
    else:
        validate_openapi_schema(schema, check_server_url=False)


@pytest.mark.parametrize(
    ("options", "schema_type", "initial_min", "expected_min"),
    [
        ({"required": True}, "array", 0.0, 1),
        ({"required": True}, "array", 3.0, 3.0),
        ({"required": True}, "array", False, False),
        ({"required": True}, "array", 0.5, 0.5),
        ({"required": True}, ["array"], None, 1),
        ({"required": True}, ["array", "string"], 0, 1),
        ({"required": True}, ["null", "array"], 0.0, 1),
        ({"required": True}, ["array", "string"], 3.0, 3.0),
        ({}, ["array", "string"], 0.0, 0.0),
        ({"required": True, "style": "pipeDelimited"}, ["array"], 0.0, 0.0),
        ({"required": True}, ["string", "null"], None, None),
    ],
)
def test_required_form_query_array_schema_openapi_31(
    options: dict[str, Any],
    schema_type: str | list[str],
    initial_min: int | float | bool | None,
    expected_min: int | float | bool | None,
) -> None:
    array: dict[str, Any] = {"type": schema_type, "items": {"type": "string"}}
    if initial_min is not None:
        array["minItems"] = initial_min
    original = deepcopy(array)
    schema = _query_array_schema({**options, "description": "Color choices"}, array)
    schema["openapi"] = "3.1.0"
    (method,) = openapi_to_method_specs(schema)
    properties = method.to_tool_definition().parameters["properties"]
    assert isinstance(properties, dict)
    color = properties["color"]
    assert isinstance(color, dict)
    assert color.get("minItems") == expected_min
    assert type(color.get("minItems")) is type(expected_min)
    assert color["type"] == schema_type
    assert color["description"] == "Color choices"
    assert array == original
    assert type(array.get("minItems")) is type(initial_min)


@pytest.mark.parametrize(
    ("options", "schema_type", "max_items", "should_reject"),
    [
        ({"required": True}, "array", 0.0, True),
        ({"required": True}, ["array"], 0, True),
        ({"required": True}, ["array"], 0.0, True),
        ({"required": True}, ["array", "string"], 0, False),
        ({"required": True}, ["null", "array"], 0.0, False),
        ({"required": True}, "array", False, False),
        ({}, ["array"], 0.0, False),
        ({"required": True, "style": "pipeDelimited"}, ["array"], 0.0, False),
        ({"required": True}, ["array"], 1.0, False),
    ],
)
def test_import_required_form_query_array_openapi_31(
    options: dict[str, Any],
    schema_type: str | list[str],
    max_items: int | float | bool,
    should_reject: bool,
) -> None:
    schema = _query_array_schema(
        options,
        {"type": schema_type, "items": {"type": "string"}, "maxItems": max_items},
    )
    schema["openapi"] = "3.1.0"
    if should_reject:
        with pytest.raises(ValueError, match="requires at least one item"):
            validate_openapi_schema(schema, check_server_url=False)
    else:
        validate_openapi_schema(schema, check_server_url=False)
