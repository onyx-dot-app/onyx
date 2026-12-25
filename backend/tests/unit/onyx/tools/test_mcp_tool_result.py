"""MCPTool results: a server's JSON text is encoded once, not as an escaped string
inside another JSON object (onyx-dot-app/onyx#16016), and a failure that the server
reports is a tool error."""

import base64
import json
import logging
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
from onyx.tools.tool_implementations.mcp.models import MCPResultView
from onyx.tools.tool_implementations.mcp.results import (
    IMAGE_NOTE,
    _repeats,
    program_call_result,
    result_view,
)


@pytest.fixture(autouse=True)
def _server_is_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "onyx.tools.tool_implementations.mcp.mcp_tool.mcp_server_problem",
        lambda *_args: None,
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
        mcp_server_id=3,
        integration_id=1,
        integration_name="GitHub",
        namespace_description=None,
        server_name="GitHub",
        server_url="https://mcp.example",
        transport=None,
        action_id=1,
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
            '{"value":1e400}', '{"value":1e400}', id="positive-overflow-stays-text"
        ),
        pytest.param(
            '[{"value":-1e400}]',
            '[{"value":-1e400}]',
            id="nested-negative-overflow-stays-text",
        ),
        pytest.param(
            '{"large":1e300,"small":-1e-300}',
            {"large": 1e300, "small": -1e-300},
            id="finite-exponents-still-parsed",
        ),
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
    assert (
        program_call_result(result, {})["structuredContent"] == raw["structuredContent"]
    )


def test_absent_structured_content_differs_from_null() -> None:
    result = MCPCallResult.model_validate({"content": []})

    response, _ = _run_with_server_result(result)

    assert json.loads(response.text) == {"tool_result": ""}
    assert "structuredContent" not in program_call_result(result, {})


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

    call_result = program_call_result(result, {})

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


def _saved_image(name: str) -> dict[str, JsonValue]:
    return {
        "file_id": "file-1",
        "name": name,
        "mime_type": "image/png",
        "note": IMAGE_NOTE,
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
        _saved_image("chart-1.png"),
        _saved_image("chart-2.png"),
        "image image/png omitted: larger than the file limit",
    ]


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
        _saved_image("chart-1.png"),
        _saved_image("chart-2.png"),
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


def test_text_that_repeats_a_wrapped_object_is_left_out() -> None:
    result = MCPCallResult(
        content=[TextContent(type="text", text='{"ok":true}')],
        structured_content={"result": {"ok": True}},
    )

    view = result_view(result, tool_name="check", chat_session_id=None)

    assert view.payload == {"structured_content": {"result": {"ok": True}}}


def _blob(mime_type: str, data: bytes, uri: str = "file:///out") -> EmbeddedResource:
    return EmbeddedResource(
        type="resource",
        resource=BlobResourceContents(
            uri=uri, mime_type=mime_type, blob=base64.b64encode(data).decode()
        ),
    )


def _media(view: MCPResultView) -> list[JsonValue]:
    media = view.payload["media"]
    assert isinstance(media, list)
    return media


def test_a_program_gets_the_id_of_each_saved_file() -> None:
    result = MCPCallResult(
        content=[
            TextContent(type="text", text="Two files."),
            ImageContent(type="image", mime_type="image/png", data="aGVsbG8="),
            _blob("text/csv", b"a,b"),
        ]
    )
    with patch(
        f"{RESULTS}.save_chat_output_file", side_effect=["file-png", "file-csv"]
    ):
        view = result_view(result, tool_name="files", chat_session_id=uuid4())

    content = view.call_result["content"]
    assert isinstance(content, list)
    assert [
        block.get("fileId") if isinstance(block, dict) else None for block in content
    ] == [None, "file-png", "file-csv"]


def test_a_program_gets_the_reason_a_file_was_not_saved() -> None:
    result = MCPCallResult(
        content=[
            EmbeddedResource(
                type="resource",
                resource=BlobResourceContents(
                    uri="file:///out.bin", mime_type="image/png", blob="not base64!"
                ),
            ),
        ]
    )
    view = result_view(result, tool_name="files", chat_session_id=uuid4())

    assert view.call_result["content"] == [
        {
            "type": "resource",
            "resource": {"uri": "file:///out.bin", "mimeType": "image/png"},
            "note": "resource image/png omitted: the server sent invalid base64",
        },
    ]


@pytest.mark.parametrize(
    "mime_type",
    [
        "text/csv",
        "text/plain; charset=utf-8",
        "application/json",
        "application/ld+json",
    ],
)
def test_the_text_of_a_text_file_reaches_the_model_with_its_id(
    mime_type: str,
) -> None:
    result = MCPCallResult(content=[_blob(mime_type, b"region,sales\nnorth,7")])
    with patch(f"{RESULTS}.save_chat_output_file", return_value="file-1"):
        view = result_view(result, tool_name="report", chat_session_id=uuid4())

    [entry] = _media(view)
    assert isinstance(entry, dict)
    assert entry["file_id"] == "file-1"
    assert entry["mime_type"] == mime_type
    assert entry["text"] == "region,sales\nnorth,7"
    assert "cut" not in str(entry["note"])


def test_text_past_the_inline_limit_is_cut_and_says_how_to_read_the_rest() -> None:
    result = MCPCallResult(
        content=[_blob("text/plain", b"x" * 30), _blob("text/plain", b"y" * 30)]
    )
    with (
        patch(f"{RESULTS}.MAX_MCP_INLINE_TEXT_CHARS", 40),
        patch(f"{RESULTS}.save_chat_output_file", side_effect=["first", "second"]),
    ):
        view = result_view(result, tool_name="logs", chat_session_id=uuid4())

    first, second = _media(view)
    assert isinstance(first, dict) and isinstance(second, dict)
    # The limit is for all the text files of one result.
    assert first["text"] == "x" * 30
    assert second["text"] == "y" * 10
    assert "cut after 10 of 30 characters" in str(second["note"])
    assert "call read_file with this file_id and start_char=10" in str(second["note"])
    assert [file.file_id for file in view.files] == ["first", "second"]


@pytest.mark.parametrize(
    "block",
    [
        AudioContent(type="audio", mime_type="audio/wav", data="aGVsbG8="),
        _blob("application/octet-stream", b"hello"),
        _blob("application/x-unknown-type", b"hello"),
        _blob("application/pdf", b"%PDF-1.4"),
    ],
)
def test_a_file_that_is_not_text_gives_no_content(
    block: AudioContent | EmbeddedResource | ImageContent,
) -> None:
    with patch(f"{RESULTS}.save_chat_output_file", return_value="file-1"):
        view = result_view(
            MCPCallResult(content=[block]), tool_name="t", chat_session_id=uuid4()
        )

    [entry] = _media(view)
    assert isinstance(entry, dict)
    assert entry["file_id"] == "file-1"
    assert "text" not in entry
    assert "not shown to you" in str(entry["note"])


def test_an_image_gives_no_text_and_a_note_for_any_model() -> None:
    # An image is not text, also when its type is XML.
    block = ImageContent(type="image", mime_type="image/svg+xml", data="PHN2Zy8+")
    with patch(f"{RESULTS}.save_chat_output_file", return_value="file-1"):
        view = result_view(
            MCPCallResult(content=[block]), tool_name="t", chat_session_id=uuid4()
        )

    [entry] = _media(view)
    assert isinstance(entry, dict)
    assert "text" not in entry
    assert entry["note"] == IMAGE_NOTE


def test_overflow_text_is_not_equated_to_nonfinite_structured_content() -> None:
    # A raw decimal exponent is not the Infinity value produced by float().
    assert not _repeats('{"value":1e400}', {"value": float("inf")})


def test_finite_exponent_text_still_repeats_structured_content() -> None:
    result = MCPCallResult(
        content=[TextContent(type="text", text='{"value":1e300}')],
        structured_content={"value": 1e300},
    )
    response, delta = _run_with_server_result(result)
    expected = {"structured_content": {"value": 1e300}}
    assert json.loads(response.text) == expected
    assert delta.data == expected
