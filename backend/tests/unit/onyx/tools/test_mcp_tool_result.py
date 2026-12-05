"""MCPTool results: a server's JSON text is encoded once, not as an escaped string
inside another JSON object (onyx-dot-app/onyx#16016), and a failure that the server
reports is a tool error."""

import json
import logging
import time
from unittest.mock import patch
from uuid import uuid4

import httpx2
import pytest
from mcp.types import (
    AudioContent,
    BlobResourceContents,
    EmbeddedResource,
    ImageContent,
    TextContent,
)
from pydantic import JsonValue

from onyx.agents.tools import ToolInvocation
from onyx.chat.renderer import ToolRenderer
from onyx.db.enums import IntegrationAuthMethod
from onyx.integrations.call_credentials import CallCredentials
from onyx.llm.cancellation import AgentCancelled, CancellationSignal
from onyx.llm.models import ToolCall, ToolResult, ToolResultMessage
from onyx.server.features.mcp.models import MCPCallResult
from onyx.server.metrics.mcp_common import MCPToolCallStatus
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.streaming_models import CustomToolDelta
from onyx.tools.models import CustomToolCallSummary, ToolContext
from onyx.tools.tool_implementations.mcp.mcp_tool import MCPTool
from onyx.tools.tool_implementations.mcp.results import (
    base64_size,
    output_schema_error,
    program_call_result,
    result_view,
)


def _reject_non_finite_number(constant: str) -> float:
    raise ValueError(f"Non-finite JSON number: {constant}")


MODULE = "onyx.tools.tool_implementations.mcp.mcp_tool"
RESULTS = "onyx.tools.tool_implementations.mcp.results"


_CREDENTIALS = CallCredentials(
    integration_id=1,
    auth_method=IntegrationAuthMethod.API_KEY,
    connection_id=7,
    connection_user_id=None,
    headers={"Authorization": "Bearer valid"},
)


def _github_tool() -> MCPTool:
    return MCPTool(
        integration_id=1,
        integration_name="GitHub",
        namespace_description=None,
        server_url="https://mcp.example",
        transport=None,
        tool_name="list_issues",
        tool_description="List issues",
        tool_definition={"type": "object", "properties": {}},
        acting_user_id=None,
        credentials=_CREDENTIALS,
    )


def _run(tool: MCPTool) -> ToolResult:
    response = tool.run(
        ToolInvocation(
            call_id="call",
            arguments={},
            cancellation=CancellationSignal(),
            update=lambda _: None,
        ),
        ToolContext(),
    )
    assert isinstance(response, ToolResult)
    return response


def _text_result(text: str) -> MCPCallResult:
    return MCPCallResult(content=[TextContent(type="text", text=text)])


def _run_with_server_result(
    result: MCPCallResult,
) -> tuple[ToolResult, CustomToolDelta]:
    tool = _github_tool()
    with patch(f"{MODULE}.call_mcp_tool", return_value=result):
        response = _run(tool)
    renderer = ToolRenderer(
        ToolCall(id="call", name=tool.name, arguments={}),
        Placement(turn_index=0),
        tool_id=1,
    )
    packets = renderer.complete(
        ToolResultMessage(
            tool_call_id="call",
            tool_name=tool.name,
            content=response.content,
            details=response.details,
            is_error=response.is_error,
        )
    )
    delta = next(
        packet.obj for packet in packets if isinstance(packet.obj, CustomToolDelta)
    )
    return response, delta


@pytest.mark.parametrize(
    ("server_text", "expected_tool_result"),
    [
        pytest.param(
            '{"number": 12, "title": "Fix the \\"widget\\" parser"}',
            {"number": 12, "title": 'Fix the "widget" parser'},
            id="json-object",
        ),
        pytest.param('[{"id": 1}, {"id": 2}]', [{"id": 1}, {"id": 2}], id="json-array"),
        pytest.param(
            'Fix the "widget" parser', 'Fix the "widget" parser', id="plain-text"
        ),
        pytest.param("42", "42", id="json-number-stays-text"),
        pytest.param('"quoted"', '"quoted"', id="json-string-stays-text"),
        pytest.param('{"value": NaN}', '{"value": NaN}', id="non-finite-stays-text"),
        pytest.param(
            'Found 1 issue\n\n{"id": 1}',
            'Found 1 issue\n\n{"id": 1}',
            id="several-content-blocks-stay-text",
        ),
    ],
)
def test_tool_result_is_encoded_once(
    server_text: str, expected_tool_result: JsonValue
) -> None:
    response, delta = _run_with_server_result(_text_result(server_text))
    expected = {"tool_result": expected_tool_result}

    llm_facing = json.loads(response.text, parse_constant=_reject_non_finite_number)
    assert llm_facing == expected
    assert isinstance(response.details, CustomToolCallSummary)
    assert response.details.tool_result == expected
    assert delta.data == expected


def test_json_object_reaches_the_model_without_extra_escaping() -> None:
    server_text = '{"number":12,"title":"Fix the \\"widget\\" parser"}'

    response, _ = _run_with_server_result(_text_result(server_text))

    assert response.text == (
        '{"tool_result": {"number": 12, "title": "Fix the \\"widget\\" parser"}}'
    )
    old_response = json.dumps({"tool_result": server_text})
    assert len(response.text) < len(old_response)


def test_text_and_structured_content_both_reach_the_model() -> None:
    result = MCPCallResult(
        content=[TextContent(type="text", text="2 open issues")],
        structured_content={"open": 2},
    )
    response, delta = _run_with_server_result(result)
    expected = {"structured_content": {"open": 2}, "text": "2 open issues"}
    assert json.loads(response.text) == expected
    assert delta.data == expected


def test_text_that_repeats_the_structured_content_is_sent_once() -> None:
    result = MCPCallResult(
        content=[TextContent(type="text", text='{"open": 2}')],
        structured_content={"open": 2},
    )

    response, _ = _run_with_server_result(result)

    assert response.text == '{"structured_content": {"open": 2}}'


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param({"structuredContent": [1, 2]}, id="array"),
        pytest.param({"structuredContent": "done"}, id="string"),
        pytest.param({"structuredContent": 3}, id="number"),
        pytest.param({"structuredContent": None}, id="explicit-null"),
    ],
)
def test_structured_content_can_be_any_json_value(raw: dict[str, JsonValue]) -> None:
    result = MCPCallResult.model_validate({"content": [], **raw})

    response, _ = _run_with_server_result(result)

    assert json.loads(response.text) == {"structured_content": raw["structuredContent"]}
    assert program_call_result(result)["structuredContent"] == raw["structuredContent"]


def test_absent_structured_content_differs_from_null() -> None:
    result = MCPCallResult.model_validate({"content": []})

    response, _ = _run_with_server_result(result)

    assert json.loads(response.text) == {"tool_result": ""}
    assert "structuredContent" not in program_call_result(result)


def test_empty_result_does_not_invent_none_text() -> None:
    response, _ = _run_with_server_result(MCPCallResult(content=[]))
    assert json.loads(response.text) == {"tool_result": ""}


def test_server_reported_error_is_a_tool_error_not_an_auth_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    message = "403 Forbidden: repo access denied; private request data"
    with (
        patch(
            f"{MODULE}.call_mcp_tool",
            return_value=MCPCallResult(
                content=[TextContent(type="text", text=message)], is_error=True
            ),
        ),
        patch(f"{MODULE}.mark_credential_rejected") as mark,
        patch(f"{MODULE}.record_mcp_client_tool_outcome") as record_outcome,
        caplog.at_level(logging.INFO),
    ):
        response = _run(_github_tool())

    assert response.is_error
    assert json.loads(response.content) == {"error": message}
    assert record_outcome.call_args.kwargs["status"] == MCPToolCallStatus.ERROR
    mark.assert_not_called()
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]
    assert message not in caplog.text
    assert "reported an error" in caplog.text


def test_rejected_user_credentials_still_require_reauthentication() -> None:
    error = httpx2.HTTPStatusError(
        "upstream rejected request",
        request=httpx2.Request("POST", "https://mcp.example"),
        response=httpx2.Response(401),
    )
    with (
        patch(f"{MODULE}.call_mcp_tool", side_effect=error),
        patch(f"{MODULE}.mark_credential_rejected") as mark,
    ):
        response = _run(_github_tool())

    assert response.is_error
    assert "Authentication failed" in response.text
    mark.assert_called_once_with(_CREDENTIALS, rejected_token_fingerprint=None)


def _status_error(status: int) -> httpx2.HTTPStatusError:
    return httpx2.HTTPStatusError(
        f"status {status}",
        request=httpx2.Request("POST", "https://mcp.example"),
        response=httpx2.Response(status),
    )


def test_a_401_anywhere_in_the_error_group_requires_reauthentication() -> None:
    error = ExceptionGroup("task group", [_status_error(401), _status_error(500)])
    with (
        patch(f"{MODULE}.call_mcp_tool", side_effect=error),
        patch(f"{MODULE}.mark_credential_rejected") as mark,
    ):
        response = _run(_github_tool())

    assert "Authentication failed" in response.text
    mark.assert_called_once_with(_CREDENTIALS, rejected_token_fingerprint=None)


def test_unreachable_server_with_auth_words_in_the_error_is_not_an_auth_error() -> None:
    error = httpx2.ConnectError("could not connect to auth.example: unauthorized")
    with (
        patch(f"{MODULE}.call_mcp_tool", side_effect=error),
        patch(f"{MODULE}.mark_credential_rejected") as mark,
    ):
        response = _run(_github_tool())

    assert response.is_error
    assert "Authentication failed" not in response.text
    mark.assert_not_called()


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        pytest.param(
            MCPCallResult(
                content=[], structured_content={"code": "not_found"}, is_error=True
            ),
            {"structured_content": {"code": "not_found"}},
            id="structured-only",
        ),
        pytest.param(
            MCPCallResult(
                content=[TextContent(type="text", text='[{"code": "not_found"}]')],
                is_error=True,
            ),
            [{"code": "not_found"}],
            id="json-text-array",
        ),
        pytest.param(
            MCPCallResult(
                content=[TextContent(type="text", text="Failure details")],
                structured_content={"code": "not_found"},
                is_error=True,
            ),
            {"structured_content": {"code": "not_found"}, "text": "Failure details"},
            id="text-and-structured",
        ),
    ],
)
def test_server_error_details_are_encoded_once(
    result: MCPCallResult, expected: JsonValue
) -> None:
    response, delta = _run_with_server_result(result)
    assert response.is_error
    assert json.loads(response.text) == {"error": expected}
    assert delta.data == {"error": expected}


def test_cancelled_call_has_separate_metric_and_propagates() -> None:
    with (
        patch(f"{MODULE}.call_mcp_tool", side_effect=AgentCancelled),
        patch(f"{MODULE}.record_mcp_client_tool_outcome") as record,
    ):
        with pytest.raises(AgentCancelled):
            _run(_github_tool())
    assert record.call_args.kwargs["status"] == MCPToolCallStatus.CANCELLED


@pytest.mark.parametrize(
    "media",
    [
        ImageContent(type="image", mime_type="image/png", data="aGVsbG8="),
        AudioContent(type="audio", mime_type="audio/wav", data="aGVsbG8="),
    ],
)
@pytest.mark.parametrize("structured", [False, True])
def test_media_does_not_change_json_tool_result(
    media: ImageContent | AudioContent, structured: bool
) -> None:
    payload = {"answer": 42}
    result = MCPCallResult(content=[media])
    if structured:
        result.structured_content = payload
    else:
        result.content.append(TextContent(type="text", text=json.dumps(payload)))
    response, delta = _run_with_server_result(result)
    expected = {
        "structured_content" if structured else "tool_result": payload,
        # The test tool has no chat session to keep the file in.
        "media": [
            f"{media.type} {media.mime_type} omitted: this chat cannot keep files"
        ],
    }
    assert json.loads(response.text) == expected
    assert delta.data == expected


def test_a_program_gets_the_call_result_without_media_bytes() -> None:
    result = MCPCallResult(
        content=[
            TextContent(type="text", text="Chart attached."),
            ImageContent(type="image", mime_type="image/png", data="aGVsbG8="),
            EmbeddedResource(
                type="resource",
                resource=BlobResourceContents(
                    uri="file:///chart.png", mime_type="image/png", blob="aGVsbG8="
                ),
            ),
        ],
        structured_content={"rows": 3},
    )

    call_result = program_call_result(result)

    assert call_result == {
        "content": [
            {"type": "text", "text": "Chart attached."},
            {"type": "image", "mimeType": "image/png"},
            {
                "type": "resource",
                "resource": {"uri": "file:///chart.png", "mimeType": "image/png"},
            },
        ],
        "structuredContent": {"rows": 3},
        "isError": False,
    }


@pytest.mark.parametrize(
    "schema",
    [
        pytest.param({"$ref": "#"}, id="self-reference"),
        pytest.param({"$schema": ["not", "a", "uri"]}, id="bad-dialect"),
        pytest.param({"$schema": 42}, id="number-dialect"),
    ],
)
def test_a_schema_that_cannot_be_checked_does_not_fail_the_call(
    schema: dict[str, JsonValue],
) -> None:
    result = MCPCallResult(content=[], structured_content={"open": 2})

    assert output_schema_error(result, schema) is None


def _png_result() -> MCPCallResult:
    return MCPCallResult(
        content=[
            TextContent(type="text", text="Chart attached."),
            # Wrapped as a MIME base64 encoder does.
            ImageContent(type="image", mime_type="image/png", data="aGVs\nbG8="),
        ]
    )


def test_wrapped_base64_is_saved() -> None:
    with patch(f"{RESULTS}.save_chat_output_file", return_value="file-1") as save:
        view = result_view(_png_result(), tool_name="chart", chat_session_id=uuid4())

    assert save.call_args.args[0] == b"hello"
    assert [file.file_id for file in view.files] == ["file-1"]


def test_a_file_store_failure_keeps_the_result() -> None:
    with patch(f"{RESULTS}.save_chat_output_file", side_effect=OSError("down")):
        view = result_view(_png_result(), tool_name="chart", chat_session_id=uuid4())

    assert view.files == []
    assert view.payload == {
        "tool_result": "Chart attached.",
        "media": ["image image/png omitted: Onyx could not save it"],
    }


def test_media_past_the_result_total_are_not_saved() -> None:
    block = ImageContent(type="image", mime_type="image/png", data="aGVsbG8=")
    result = MCPCallResult(content=[block, block, block])
    with (
        patch(f"{RESULTS}.MAX_MCP_RESULT_FILE_BYTES", 10),
        patch(f"{RESULTS}.save_chat_output_file", return_value="file-1") as save,
    ):
        view = result_view(result, tool_name="chart", chat_session_id=uuid4())

    # Each image is 5 bytes: two fit in 10.
    assert save.call_count == 2
    assert view.payload["media"] == [
        "image image/png saved as the file 'chart-1.png', which the user can open",
        "image image/png saved as the file 'chart-2.png', which the user can open",
        "image image/png omitted: larger than the file limit",
    ]


@pytest.mark.parametrize(
    ("value", "valid"),
    [(0.29, True), (1.1, True), (5, True), (0.295, False)],
)
def test_multiple_of_uses_decimal_arithmetic(value: float, valid: bool) -> None:
    result = MCPCallResult(content=[], structured_content={"price": value})
    schema: dict[str, JsonValue] = {
        "type": "object",
        "properties": {"price": {"type": "number", "multipleOf": 0.01}},
    }

    error = output_schema_error(result, schema)

    assert (error is None) is valid
    if not valid:
        assert "is not a multiple of 0.01" in (error or "")


@pytest.mark.parametrize(
    "schema",
    [
        pytest.param(
            {"type": "object", "properties": {"id": {"pattern": "^(a+)+$"}}},
            id="pattern",
        ),
        pytest.param(
            {
                "type": "object",
                "patternProperties": {"^(a+)+$": {"type": "integer"}},
                "additionalProperties": False,
            },
            id="pattern-properties",
        ),
        pytest.param(
            {"type": "object", "propertyNames": {"pattern": "^(a+)+$"}},
            id="property-names",
        ),
    ],
)
def test_a_catastrophic_pattern_is_not_run(schema: dict[str, JsonValue]) -> None:
    evil = "a" * 40 + "!"
    result = MCPCallResult(content=[], structured_content={"id": evil, evil: 1})

    started = time.monotonic()
    error = output_schema_error(result, schema)

    assert time.monotonic() - started < 1
    assert error is None


def test_a_schema_with_a_pattern_is_not_checked() -> None:
    # Treating a skipped pattern as satisfied would make both branches of
    # oneOf match and reject this valid value.
    result = MCPCallResult(content=[], structured_content="apple")
    schema: dict[str, JsonValue] = {
        "oneOf": [
            {"type": "string", "pattern": "^a"},
            {"type": "string", "pattern": "^b"},
        ]
    }

    assert output_schema_error(result, schema) is None


def test_a_schema_without_a_pattern_is_checked() -> None:
    result = MCPCallResult(content=[], structured_content={"id": "x", "n": "two"})
    schema: dict[str, JsonValue] = {
        "type": "object",
        "properties": {"id": {"format": "uuid"}, "n": {"type": "integer"}},
        "additionalProperties": False,
    }

    # format is an annotation, so only n fails.
    assert output_schema_error(result, schema) == (
        "The structured content does not match the tool's output schema at n: "
        "'two' is not of type 'integer'"
    )


def test_media_past_the_file_count_are_not_saved() -> None:
    block = ImageContent(type="image", mime_type="image/png", data="aGVsbG8=")
    result = MCPCallResult(content=[block, block, block])
    with (
        patch(f"{RESULTS}.MAX_MCP_RESULT_FILES", 2),
        patch(f"{RESULTS}.save_chat_output_file", return_value="file-1") as save,
    ):
        view = result_view(result, tool_name="chart", chat_session_id=uuid4())

    assert save.call_count == 2
    assert view.payload["media"] == [
        "image image/png saved as the file 'chart-1.png', which the user can open",
        "image image/png saved as the file 'chart-2.png', which the user can open",
        "image image/png omitted: more files than the limit",
    ]


def test_text_with_other_data_than_the_structured_content_stays() -> None:
    # As Python values True == 1, but they are different JSON.
    result = MCPCallResult(
        content=[TextContent(type="text", text='{"count": 1}')],
        structured_content={"count": True},
    )

    response, _ = _run_with_server_result(result)

    assert json.loads(response.text) == {
        "structured_content": {"count": True},
        "text": '{"count": 1}',
    }


@pytest.mark.parametrize("name", ["pattern", "if", "not"])
def test_a_property_named_like_a_keyword_is_still_checked(name: str) -> None:
    """A property name is not a keyword: the schema is checked. (A property
    named ``patternProperties`` skips the check, a rare false positive of
    the whole-document regex scan.)"""
    result = MCPCallResult(content=[], structured_content={name: "seven"})
    schema: dict[str, JsonValue] = {
        "type": "object",
        "properties": {name: {"type": "integer"}},
    }

    error = output_schema_error(result, schema)

    assert error is not None
    assert "is not of type 'integer'" in error


def test_a_regex_behind_a_local_ref_is_not_run() -> None:
    """A regex at a place that is not a keyword position still counts: a
    local $ref can reach it."""
    evil = "a" * 40 + "!"
    result = MCPCallResult(content=[], structured_content=evil)
    schema: dict[str, JsonValue] = {
        "custom": {"pattern": "^(a+)+$"},
        "$ref": "#/custom",
    }

    started = time.monotonic()
    error = output_schema_error(result, schema)

    assert time.monotonic() - started < 1
    assert error is None


@pytest.mark.parametrize(
    ("value", "valid"),
    [(10**28, True), (10**28 + 1, False)],
)
def test_multiple_of_is_exact_for_large_numbers(value: int, valid: bool) -> None:
    result = MCPCallResult(content=[], structured_content=value)

    error = output_schema_error(result, {"type": "integer", "multipleOf": 2})

    assert (error is None) is valid


def test_text_that_repeats_a_wrapped_object_is_left_out() -> None:
    result = MCPCallResult(
        content=[TextContent(type="text", text='{"ok":true}')],
        structured_content={"result": {"ok": True}},
    )

    view = result_view(result, tool_name="check", chat_session_id=None)

    assert view.payload == {"structured_content": {"result": {"ok": True}}}


def test_base64_size_does_not_go_below_the_data() -> None:
    assert base64_size("AAE=") == 2
    # Valid base64 has at most two padding characters.
    assert base64_size("=" * 100) == 73
