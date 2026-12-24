"""File fields of MCP tools: the model sees file references, and the bytes
move only between Onyx and the server."""

import base64
import json
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from io import BytesIO
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from mcp.types import (
    BlobResourceContents,
    EmbeddedResource,
    ImageContent,
    TextContent,
)
from pydantic import JsonValue

from onyx.agents.tools import ToolInvocation
from onyx.integrations.models import McpToolFileFields
from onyx.llm.cancellation import AgentCancelled, CancellationSignal
from onyx.llm.models import ToolResult
from onyx.server.features.mcp.models import MCPCallResult
from onyx.tools.models import CustomToolCallSummary, ToolContext, ToolResultFile
from onyx.tools.tool_implementations.mcp import file_references, results
from onyx.tools.tool_implementations.mcp.file_references import (
    FILE_REFERENCE_SCHEMA,
    FILE_RESULT_SCHEMA,
    FileReferenceError,
    file_field_paths,
    fill_file_arguments,
    parse_field_path,
    replace_file_fields,
)
from onyx.tools.tool_implementations.mcp.mcp_tool import MCPTool
from onyx.tools.tool_implementations.mcp.models import MCPResultView
from onyx.tools.tool_implementations.mcp.results import (
    FASTMCP_WRAP_RESULT_KEY,
    result_view,
)
from tests.unit.fakes import NO_CREDENTIALS
from tests.unit.onyx.tools.code_mode.fakes import (
    CHAT_SESSION_ID,
    VM_FILES,
    fake_saves,
    read_vm_file,
)

MCP_TOOL_MODULE = "onyx.tools.tool_implementations.mcp.mcp_tool"
RESULTS_MODULE = "onyx.tools.tool_implementations.mcp.results"


@pytest.fixture(autouse=True)
def _server_is_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(f"{MCP_TOOL_MODULE}.mcp_server_problem", lambda *_args: None)


# Gmail's create_draft schema, cut down: the content field is in a $defs
# entry that the attachments array names.
GMAIL_DRAFT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "to": {"type": "array", "items": {"type": "string"}},
        "attachments": {"type": "array", "items": {"$ref": "#/$defs/Attachment"}},
    },
    "$defs": {
        "Attachment": {
            "type": "object",
            "properties": {
                "content": {
                    "description": "Required. The base64-encoded content.",
                    "format": "byte",
                    "type": "string",
                },
                "filename": {"type": "string"},
                "mimeType": {"type": "string"},
            },
            "required": ["content"],
        }
    },
}
ATTACHMENT_CONTENT = ("attachments", "[]", "content")
PDF = b"%PDF-1.4 bytes\x00\xff"


def _b64(content: bytes) -> str:
    return base64.b64encode(content).decode()


Saved = list[tuple[bytes, str, str]]


@pytest.fixture
def saved() -> Iterator[Saved]:
    """The files that result_view saves: content, name and type."""
    records: Saved = []

    def save(
        content: bytes, *, display_name: str, file_type: str, chat_session_id: UUID
    ) -> str:
        del chat_session_id
        records.append((content, display_name, file_type))
        return f"file-{len(records)}"

    with patch(f"{RESULTS_MODULE}.save_chat_output_file", side_effect=save):
        yield records


def _view(
    result: MCPCallResult,
    *paths: tuple[str, ...],
    output_schema: dict[str, JsonValue] | None = None,
) -> MCPResultView:
    return result_view(
        result,
        tool_name="files",
        chat_session_id=uuid4(),
        output_schema=output_schema,
        file_fields=set(paths),
    )


def _structured(view: MCPResultView) -> dict[str, Any]:
    return cast(dict[str, Any], view.call_result["structuredContent"])


def test_schema_marks_and_catalog_paths_find_the_same_field() -> None:
    assert file_field_paths(GMAIL_DRAFT_SCHEMA) == {ATTACHMENT_CONTENT}
    assert parse_field_path("attachments[].content") == ATTACHMENT_CONTENT
    assert file_field_paths(
        {
            "type": "object",
            "properties": {
                "blob": {"type": "string", "contentEncoding": "base64"},
                "optional": {"type": ["string", "null"], "format": "byte"},
                "number": {"type": "integer", "format": "byte"},
            },
        }
    ) == {("blob",), ("optional",)}
    # A recursive definition ends.
    recursive = {
        "type": "object",
        "properties": {"node": {"$ref": "#/$defs/Node"}},
        "$defs": {
            "Node": {
                "type": "object",
                "properties": {"child": {"$ref": "#/$defs/Node"}},
            }
        },
    }
    assert file_field_paths(recursive) == set()


def test_the_model_schema_shows_a_file_reference_and_no_content_field() -> None:
    schema, _ = replace_file_fields(
        GMAIL_DRAFT_SCHEMA, {ATTACHMENT_CONTENT}, FILE_REFERENCE_SCHEMA
    )

    attachment = schema["properties"]["attachments"]["items"]
    assert attachment["properties"]["content"] == FILE_REFERENCE_SCHEMA
    assert attachment["properties"]["filename"] == {"type": "string"}
    assert "byte" not in json.dumps(schema) and "base64" not in json.dumps(schema)
    assert "format" in json.dumps(GMAIL_DRAFT_SCHEMA)


CREATE_FILE_INPUT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "base64Content": {"type": "string", "description": "The base64 content."},
    },
}
DATA_OUTPUT: dict[str, JsonValue] = {
    "type": "object",
    "properties": {"data": {"type": "string", "format": "byte"}},
}


def _create_file_tool(chat_session_id: UUID | None) -> MCPTool:
    return MCPTool(
        integration_id=1,
        mcp_server_id=3,
        integration_name="Google Workspace",
        namespace_description=None,
        server_url="https://mcp.example",
        transport=None,
        server_name="Drive",
        action_id=7,
        tool_name="create_file",
        tool_description="Create a file",
        tool_definition=CREATE_FILE_INPUT,
        acting_user_id=None,
        credentials=NO_CREDENTIALS,
        output_schema=DATA_OUTPUT,
        file_fields=McpToolFileFields(arguments=("base64Content",)),
        chat_session_id=chat_session_id,
    )


def test_mcp_tool_rewrites_schema_fields_and_catalog_fields() -> None:
    tool = _create_file_tool(uuid4())

    properties = cast(dict[str, Any], tool.tool_definition().parameters["properties"])
    assert properties["base64Content"] == FILE_REFERENCE_SCHEMA
    assert properties["title"] == {"type": "string"}
    output_schema = cast(dict[str, Any], tool.code_mode_result.output_schema)
    assert output_schema["properties"]["data"] == FILE_RESULT_SCHEMA


def test_outside_a_chat_base64_moves_as_the_server_schema_says() -> None:
    tool = _create_file_tool(None)
    content = _b64(PDF)

    assert tool.tool_definition().parameters == CREATE_FILE_INPUT
    assert tool.code_mode_result.output_schema == DATA_OUTPUT
    with patch(
        f"{MCP_TOOL_MODULE}.call_mcp_tool",
        return_value=MCPCallResult(content=[], structured_content={"data": content}),
    ) as call:
        result = tool.run(
            ToolInvocation(
                call_id="call",
                arguments={"title": "a", "base64Content": content},
                cancellation=CancellationSignal(),
                update=lambda _: None,
            ),
            ToolContext(),
        )
    assert call.call_args.args[2] == {"title": "a", "base64Content": content}
    assert isinstance(result, ToolResult) and content in result.content


def test_arguments_get_the_content_of_each_reference() -> None:
    files = {"chat-file-1": PDF, "out/chart.png": b"png"}
    arguments = {
        "to": ["a@example.com"],
        "attachments": [
            {"content": "chat-file-1", "filename": "report.pdf"},
            {"content": "out/chart.png"},
        ],
    }

    filled = fill_file_arguments(
        arguments, {ATTACHMENT_CONTENT}, lambda reference, _max: files[reference]
    )

    assert [a["content"] for a in filled["attachments"]] == [_b64(PDF), _b64(b"png")]
    assert filled["to"] == ["a@example.com"]
    assert arguments["attachments"][0]["content"] == "chat-file-1"


def test_arguments_over_the_limit_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(file_references, "MCP_FILE_MAX_BYTES", 10)
    limits: list[int] = []

    def read(_reference: str, max_bytes: int) -> bytes:
        limits.append(max_bytes)
        if max_bytes < 6:
            raise FileReferenceError("over")
        return b"123456"

    arguments = {"attachments": [{"content": "a"}, {"content": "b"}]}
    with pytest.raises(FileReferenceError):
        fill_file_arguments(arguments, {ATTACHMENT_CONTENT}, read)
    assert limits == [10, 4]


def test_a_file_field_needs_a_reference_and_other_types_pass() -> None:
    with pytest.raises(FileReferenceError):
        fill_file_arguments({"blob": "  "}, {("blob",)}, lambda _r, _m: b"")
    assert fill_file_arguments(
        {"blob": 12, "other": None}, {("blob",), ("other",)}, lambda _r, _m: b""
    ) == {"blob": 12, "other": None}


def test_only_the_file_branches_of_a_union_become_references() -> None:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "marked": {
                "anyOf": [
                    {"type": "string", "format": "byte"},
                    {"type": "integer"},
                    {"type": "null"},
                ]
            },
            "named": {"oneOf": [{"type": "string"}, {"type": "null"}]},
            "uri_or_file": {
                "anyOf": [
                    {"type": "string", "contentEncoding": "base64"},
                    {"type": "string", "format": "uri"},
                ]
            },
            "listed": {"type": ["string", "null"], "format": "byte"},
        },
    }
    assert file_field_paths(schema) == {("marked",), ("listed",), ("uri_or_file",)}

    rewritten, _ = replace_file_fields(
        schema,
        {("marked",), ("named",), ("listed",), ("uri_or_file",)},
        FILE_REFERENCE_SCHEMA,
    )

    properties = rewritten["properties"]
    assert properties["marked"]["anyOf"] == [
        FILE_REFERENCE_SCHEMA,
        {"type": "integer"},
        {"type": "null"},
    ]
    assert properties["named"]["oneOf"] == [FILE_REFERENCE_SCHEMA, {"type": "null"}]
    assert properties["listed"] == {"anyOf": [FILE_REFERENCE_SCHEMA, {"type": "null"}]}
    # fill_file_arguments reads every string as a file reference, and one
    # reference branch keeps a oneOf satisfiable.
    assert properties["uri_or_file"]["anyOf"] == [FILE_REFERENCE_SCHEMA]
    output, _ = replace_file_fields(schema, {("listed",)}, FILE_RESULT_SCHEMA)
    assert output["properties"]["listed"]["anyOf"][0] == FILE_RESULT_SCHEMA


def test_a_mark_next_to_a_reference_makes_a_file_field() -> None:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "blob": {"$ref": "#/$defs/Text", "contentEncoding": "base64"},
            "note": {"$ref": "#/$defs/Text"},
        },
        "$defs": {"Text": {"type": "string"}},
    }

    paths = file_field_paths(schema)
    rewritten, _ = replace_file_fields(schema, paths, FILE_REFERENCE_SCHEMA)

    assert paths == {("blob",)}
    assert rewritten["properties"]["blob"] == FILE_REFERENCE_SCHEMA
    assert rewritten["properties"]["note"] == {"$ref": "#/$defs/Text"}


def test_result_fields_become_references_in_text_and_structured_content(
    saved: Saved,
) -> None:
    body = {
        "id": "f1",
        "title": "Q3 report",
        "mimeType": "application/pdf",
        "content": _b64(PDF),
    }
    result = MCPCallResult(
        content=[TextContent(type="text", text=json.dumps(body))],
        structured_content=body,
    )

    view = _view(result, ("content",))

    assert saved == [(PDF, "Q3 report.pdf", "application/pdf")]
    assert view.files == [
        ToolResultFile(
            file_id="file-1", name="Q3 report.pdf", mime_type="application/pdf"
        )
    ]
    reference = {
        "file_id": "file-1",
        "filename": "Q3 report.pdf",
        "mime_type": "application/pdf",
        "size_bytes": len(PDF),
        "error": None,
    }
    (text,) = cast(list[dict[str, Any]], view.call_result["content"])
    assert json.loads(text["text"])["content"] == reference
    assert _structured(view) == {**body, "content": reference}
    assert _b64(PDF) not in json.dumps(view.payload)
    assert _b64(PDF) not in json.dumps(view.call_result)


@pytest.mark.parametrize(
    "number", ["1e400", "-9.25E+400", "1e99999999999999999999999999999"]
)
def test_text_result_with_overflowing_number_still_saves_files(
    saved: Saved, number: str
) -> None:
    result = MCPCallResult(
        content=[
            TextContent(
                type="text",
                text=(
                    '{"file":{"content":"'
                    + _b64(PDF)
                    + '","filename":"report.pdf","mimeType":"application/pdf"},'
                    + '"nested":[{"value":'
                    + number
                    + '}],"finite":1.2345678901234567890e-10}'
                ),
            )
        ],
    )
    # Even a mistakenly configured number field must not be treated as a
    # string of file bytes.
    view = _view(result, ("file", "content"), ("nested", "[]", "value"))

    assert saved == [(PDF, "report.pdf", "application/pdf")]
    assert view.files == [
        ToolResultFile(file_id="file-1", name="report.pdf", mime_type="application/pdf")
    ]
    (text,) = cast(list[dict[str, Any]], view.call_result["content"])
    assert _b64(PDF) not in text["text"]
    assert _b64(PDF) not in json.dumps(view.payload)
    # The program still gets valid JSON, with the server's number represented
    # by its original numeric token (not Infinity or a quoted string).
    body = json.loads(text["text"], parse_float=lambda value: ("number", value))
    assert body["nested"] == [{"value": ("number", number)}]
    assert body["finite"] == ("number", "1.2345678901234567890e-10")
    assert body["file"]["content"]["file_id"] == "file-1"
    assert view.payload["tool_result"] == text["text"]
    json.dumps(view.payload, allow_nan=False)


def test_deep_overflow_json_file_reference_does_not_hit_encoder_limit(
    saved: Saved,
) -> None:
    depth = (
        600  # accepted by stdlib json.loads, above a recursive Python encoder's limit
    )
    text = (
        '{"content":"'
        + _b64(PDF)
        + '","nested":'
        + "[" * depth
        + "1e400"
        + "]" * depth
        + "}"
    )
    result = MCPCallResult(content=[TextContent(type="text", text=text)])

    view = _view(result, ("content",))

    assert [item[0] for item in saved] == [PDF]
    (block,) = cast(list[dict[str, Any]], view.call_result["content"])
    parsed = json.loads(block["text"], parse_float=lambda value: value)
    assert parsed["content"]["file_id"] == "file-1"
    nested = parsed["nested"]
    for _ in range(depth):
        (nested,) = nested
    assert nested == "1e400"
    assert view.payload["tool_result"] == block["text"]


@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity"])
def test_non_json_number_result_does_not_parse_file_fields(
    saved: Saved, number: str
) -> None:
    text = '{"content":"' + _b64(PDF) + '","value":' + number + "}"
    result = MCPCallResult(content=[TextContent(type="text", text=text)])

    view = _view(result, ("content",))

    assert saved == []
    assert view.files == []
    assert view.payload["tool_result"] == text


def test_file_fields_and_media_blocks_of_a_result_share_one_limit(
    saved: Saved, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(results, "MAX_MCP_RESULT_FILE_BYTES", len(PDF) + 2)
    result = MCPCallResult(
        content=[
            ImageContent(type="image", mime_type="image/png", data=_b64(b"png")),
            EmbeddedResource(
                type="resource",
                resource=BlobResourceContents(
                    uri="file:///exports/a.bin", mime_type=None, blob=_b64(b"b")
                ),
            ),
        ],
        structured_content={"data": _b64(PDF)},
    )

    view = _view(result, ("data",))

    assert [content for content, _, _ in saved] == [PDF, b"b"]
    assert [file.file_id for file in view.files] == ["file-1", "file-2"]
    assert view.payload["media"] == [
        "image image/png omitted: larger than the file limit",
        cast(list[JsonValue], view.payload["media"])[1],
    ]


def test_result_files_past_the_file_count_limit_are_not_saved(
    saved: Saved, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(results, "MAX_MCP_RESULT_FILES", 1)
    result = MCPCallResult(
        content=[ImageContent(type="image", mime_type="image/png", data=_b64(b"p"))],
        structured_content={
            "files": [{"content": _b64(b"a")}, {"content": _b64(b"b")}]
        },
    )

    view = _view(result, ("files", "[]", "content"))

    first, second = _structured(view)["files"]
    assert first["content"]["file_id"] == "file-1"
    assert "more files than the limit" in second["content"]["error"]
    assert view.payload["media"] == [
        "image image/png omitted: more files than the limit"
    ]
    assert [content for content, _, _ in saved] == [b"a"]


def test_in_a_chat_a_result_file_field_reaches_the_model_as_a_reference() -> None:
    """The saved file joins the call's files, which the chat keeps with the
    answer and copies into the VM's attachments/tools/."""
    chat_session_id = uuid4()
    tool = _create_file_tool(chat_session_id)
    chats: list[UUID] = []

    def save(content: bytes, *, chat_session_id: UUID, **_kwargs: Any) -> str:
        assert content == PDF
        chats.append(chat_session_id)
        return "file-1"

    with (
        patch(
            f"{MCP_TOOL_MODULE}.call_mcp_tool",
            return_value=MCPCallResult(
                content=[], structured_content={"data": _b64(PDF)}
            ),
        ),
        patch(f"{RESULTS_MODULE}.save_chat_output_file", side_effect=save),
    ):
        result = tool.run(
            ToolInvocation(
                call_id="call",
                arguments={"title": "a"},
                cancellation=CancellationSignal(),
                update=lambda _: None,
            ),
            ToolContext(),
        )

    assert isinstance(result, ToolResult)
    assert chats == [chat_session_id]
    assert isinstance(result.details, CustomToolCallSummary)
    assert [file.file_id for file in result.details.files or []] == ["file-1"]
    assert _b64(PDF) not in result.content
    assert json.loads(result.content)["structured_content"]["data"]["file_id"] == (
        "file-1"
    )


def test_result_files_over_the_limit_or_not_base64_are_not_saved(
    saved: Saved, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(results, "MCP_FILE_MAX_BYTES", 4)
    result = MCPCallResult(
        content=[],
        structured_content={
            "files": [
                {
                    "content": base64.urlsafe_b64encode(b"\xfb\xff\xfe")
                    .decode()
                    .rstrip("=")
                },
                {"content": _b64(b"defgh")},
                {"content": "@@"},
            ]
        },
    )

    view = _view(result, ("files", "[]", "content"))

    assert [content for content, _, _ in saved] == [b"\xfb\xff\xfe"]
    second, third = _structured(view)["files"][1:]
    assert "larger than the file limit" in second["content"]["error"]
    assert "invalid base64" in third["content"]["error"]


def test_a_file_that_onyx_cannot_save_gets_an_error_and_the_others_stay() -> None:
    def save(content: bytes, **_kwargs: Any) -> str:
        if content == b"bad":
            raise OSError("store down")
        return "file-1"

    result = MCPCallResult(
        content=[],
        structured_content={
            "files": [{"content": _b64(b"bad")}, {"content": _b64(b"good")}]
        },
    )

    with patch(f"{RESULTS_MODULE}.save_chat_output_file", side_effect=save):
        view = _view(result, ("files", "[]", "content"))

    first, second = _structured(view)["files"]
    assert "Onyx could not save it" in first["content"]["error"]
    assert second["content"]["file_id"] == "file-1"
    assert [file.file_id for file in view.files] == ["file-1"]


def test_content_in_the_text_and_the_structured_content_is_saved_once(
    saved: Saved,
) -> None:
    body = {"content": _b64(PDF)}
    result = MCPCallResult(
        content=[TextContent(type="text", text=json.dumps(body))],
        structured_content=body,
    )

    view = _view(result, ("content",))

    assert len(saved) == 1
    assert "text" not in view.payload


def test_a_recursive_definition_stops_and_a_shared_definition_stays() -> None:
    recursive: dict[str, Any] = {
        "type": "object",
        "properties": {"node": {"$ref": "#/$defs/Node"}},
        "$defs": {
            "Node": {
                "type": "object",
                "properties": {
                    "data": {"type": "string", "format": "byte"},
                    "child": {"$ref": "#/$defs/Node"},
                },
            }
        },
    }
    assert file_field_paths(recursive) == {("node", "data")}

    shared = {
        **GMAIL_DRAFT_SCHEMA,
        "properties": {
            **GMAIL_DRAFT_SCHEMA["properties"],
            "forwarded": {"$ref": "#/$defs/Attachment"},
        },
    }
    rewritten, _ = replace_file_fields(
        shared, {ATTACHMENT_CONTENT}, FILE_REFERENCE_SCHEMA
    )
    assert rewritten["$defs"] == GMAIL_DRAFT_SCHEMA["$defs"]
    assert rewritten["properties"]["forwarded"] == {"$ref": "#/$defs/Attachment"}


def test_a_chain_of_references_shows_the_model_a_file_reference() -> None:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {"file": {"$ref": "#/$defs/A"}},
        "$defs": {
            "A": {"$ref": "#/$defs/B"},
            "B": {
                "type": "object",
                "properties": {"blob": {"type": "string", "format": "byte"}},
            },
        },
    }
    paths = file_field_paths(schema)
    assert paths == {("file", "blob")}

    rewritten, _ = replace_file_fields(schema, paths, FILE_REFERENCE_SCHEMA)

    assert rewritten["properties"]["file"]["properties"]["blob"] == (
        FILE_REFERENCE_SCHEMA
    )
    assert "$defs" not in json.dumps(rewritten["properties"])
    assert rewritten["$defs"] == {}


def test_definitions_that_other_references_use_stay() -> None:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "upload": {"$ref": "#/$defs/A~1B"},
            "name": {"$ref": "#/$defs/A~1B/properties/name"},
        },
        "$defs": {
            "A/B": {
                "type": "object",
                "properties": {
                    "data": {"type": "string", "format": "byte"},
                    "name": {"type": "string"},
                },
            }
        },
    }

    rewritten, _ = replace_file_fields(
        schema, {("upload", "data")}, FILE_REFERENCE_SCHEMA
    )

    assert rewritten["$defs"] == schema["$defs"]
    assert rewritten["properties"]["upload"]["properties"]["data"] == (
        FILE_REFERENCE_SCHEMA
    )


def test_linked_definitions_do_not_hide_a_file_field() -> None:
    """Each definition refers to all the others, so a full walk visits
    k! paths. The search still finds the field next to them."""
    names = [f"D{i}" for i in range(8)]
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "node": {"$ref": "#/$defs/D0"},
            "attachment": {"type": "string", "format": "byte"},
        },
        "$defs": {
            name: {
                "type": "object",
                "properties": {
                    other: {"$ref": f"#/$defs/{other}"}
                    for other in names
                    if other != name
                },
            }
            for name in names
        },
    }

    assert file_field_paths(schema) == {("attachment",)}


def test_an_empty_result_file_is_saved_as_an_empty_file(saved: Saved) -> None:
    result = MCPCallResult(content=[], structured_content={"content": ""})

    view = _view(result, ("content",))

    assert [content for content, _, _ in saved] == [b""]
    reference = _structured(view)["content"]
    assert reference["file_id"] == "file-1" and reference["size_bytes"] == 0


@pytest.mark.parametrize(
    "value, path",
    [
        ([{"name": "a.pdf", "content": _b64(PDF)}], ("result", "[]", "content")),
        (_b64(PDF), ("result",)),
    ],
)
def test_a_wrapped_result_has_references_in_its_text_too(
    saved: Saved, value: JsonValue, path: tuple[str, ...]
) -> None:
    """FastMCP sends a value that is not an object as {"result": value} in
    the structured content, and the value alone in the text."""
    result = MCPCallResult(
        content=[
            TextContent(
                type="text", text=value if isinstance(value, str) else json.dumps(value)
            )
        ],
        structured_content={"result": value},
    )

    view = _view(result, path, output_schema={FASTMCP_WRAP_RESULT_KEY: True})

    assert len(saved) == 1
    assert "text" not in view.payload
    assert _b64(PDF) not in json.dumps(view.call_result)


def test_an_error_result_keeps_its_content_and_saves_no_file(saved: Saved) -> None:
    body = {"content": _b64(PDF)}
    result = MCPCallResult(content=[], structured_content=body, is_error=True)

    view = _view(result, ("content",))

    assert saved == [] and view.files == []
    assert _structured(view) == body


def test_files_with_the_same_content_and_other_names_are_saved_apart(
    saved: Saved,
) -> None:
    result = MCPCallResult(
        content=[],
        structured_content={
            "files": [
                {"name": "first.txt", "mimeType": "text/plain", "content": _b64(b"x")},
                {"name": "second.html", "mimeType": "text/html", "content": _b64(b"x")},
            ]
        },
    )

    view = _view(result, ("files", "[]", "content"))

    assert [(name, mime) for _, name, mime in saved] == [
        ("first.txt", "text/plain"),
        ("second.html", "text/html"),
    ]
    assert [file.file_id for file in view.files] == ["file-1", "file-2"]


def test_a_rewrite_through_shared_definitions_ends_and_keeps_other_branches() -> None:
    """Each level is a union of two references to the next level, so a walk
    that expands every branch visits 2^40 nodes."""
    depth = 40
    definitions: dict[str, Any] = {
        f"D{i}": {
            "anyOf": [{"$ref": f"#/$defs/D{i + 1}"}, {"$ref": f"#/$defs/D{i + 1}"}]
        }
        for i in range(depth)
    }
    definitions[f"D{depth}"] = {
        "type": "object",
        "properties": {"blob": {"type": "string", "format": "byte"}},
    }
    union: dict[str, Any] = {
        "type": "object",
        "properties": {"x": {"anyOf": [{"$ref": "#/$defs/A"}, {"$ref": "#/$defs/B"}]}},
        "$defs": {
            "A": {
                "type": "object",
                "properties": {"blob": {"type": "string", "format": "byte"}},
            },
            "B": {"type": "object", "properties": {"text": {"type": "string"}}},
        },
    }

    rewritten, _ = replace_file_fields(union, {("x", "blob")}, FILE_REFERENCE_SCHEMA)
    first, second = rewritten["properties"]["x"]["anyOf"]
    assert first["properties"]["blob"] == FILE_REFERENCE_SCHEMA
    assert second == {"$ref": "#/$defs/B"}
    assert rewritten["$defs"] == {"B": union["$defs"]["B"]}

    deep = {"$ref": "#/$defs/D0", "$defs": definitions}
    chain, chain_paths = replace_file_fields(deep, {("blob",)}, FILE_REFERENCE_SCHEMA)

    # Too large to rewrite: the schema stays and no field takes references.
    assert chain is deep and chain_paths == set()


def test_catalog_result_fields_apply_to_a_tool_without_an_output_schema() -> None:
    tool = MCPTool(
        integration_id=1,
        mcp_server_id=3,
        integration_name="Google Workspace",
        namespace_description=None,
        server_url="https://mcp.example",
        transport=None,
        server_name="Drive",
        action_id=8,
        tool_name="download_file_content",
        tool_description="Download a file",
        tool_definition={"type": "object", "properties": {}},
        acting_user_id=None,
        credentials=NO_CREDENTIALS,
        output_schema=None,
        file_fields=McpToolFileFields(result=("content",)),
        chat_session_id=uuid4(),
    )

    assert tool._file_results == {("content",)}


def test_a_union_above_a_file_field_keeps_a_branch_that_holds_no_string() -> None:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "body": {
                "oneOf": [
                    {
                        "type": "object",
                        "properties": {"data": {"type": "string", "format": "byte"}},
                    },
                    {"type": "object", "properties": {"data": {"type": "integer"}}},
                ]
            }
        },
    }
    paths = file_field_paths(schema)

    rewritten, kept = replace_file_fields(schema, paths, FILE_REFERENCE_SCHEMA)

    first, second = rewritten["properties"]["body"]["oneOf"]
    assert kept == {("body", "data")}
    assert first["properties"]["data"] == FILE_REFERENCE_SCHEMA
    assert second == schema["properties"]["body"]["oneOf"][1]


def test_a_text_that_is_the_file_itself_becomes_a_reference(saved: Saved) -> None:
    result = MCPCallResult(
        content=[TextContent(type="text", text=_b64(PDF))],
        structured_content=None,
    )

    view = _view(result, ())

    assert len(saved) == 1
    assert _b64(PDF) not in json.dumps(view.payload)
    assert _b64(PDF) not in json.dumps(view.call_result)


@pytest.mark.parametrize("replacement", [FILE_REFERENCE_SCHEMA, FILE_RESULT_SCHEMA])
@pytest.mark.parametrize(
    "field, other_branches",
    [
        (
            {"type": ["string", "integer", "null"], "format": "byte"},
            [{"type": "integer"}, {"type": "null"}],
        ),
        (
            {
                "anyOf": [{"type": "string"}, {"type": "null"}],
                "contentEncoding": "base64",
                "description": "The base64 content.",
            },
            [{"type": "null"}],
        ),
        (
            {
                "oneOf": [
                    {"type": ["string", "integer"], "format": "byte"},
                    {"type": "null"},
                ]
            },
            [{"type": "integer"}, {"type": "null"}],
        ),
    ],
    ids=["type_list", "marked_union", "union_with_a_type_list"],
)
def test_a_file_field_keeps_the_other_types_that_it_takes(
    replacement: dict[str, Any],
    field: dict[str, Any],
    other_branches: list[dict[str, Any]],
) -> None:
    schema: dict[str, Any] = {"type": "object", "properties": {"data": field}}
    paths = file_field_paths(schema)

    rewritten, kept = replace_file_fields(schema, paths, replacement)

    assert kept == {("data",)}
    union = "oneOf" if "oneOf" in field else "anyOf"
    assert rewritten["properties"]["data"] == {union: [replacement, *other_branches]}


@pytest.mark.parametrize(
    "items, path",
    [
        (
            [
                {"name": "a.pdf", "content": _b64(PDF)},
                {"name": "b.pdf", "content": _b64(b"%PDF-1.4 second")},
            ],
            ("result", "[]", "content"),
        ),
        ([_b64(PDF), _b64(b"%PDF-1.4 second")], ("result", "[]")),
        ([[_b64(PDF)], [_b64(b"%PDF-1.4 second")]], ("result", "[]", "[]")),
    ],
    ids=["objects", "strings", "lists"],
)
def test_each_item_text_of_a_wrapped_list_gets_references(
    saved: Saved, items: list[JsonValue], path: tuple[str, ...]
) -> None:
    """The Python SDKs send each item of a list result as its own text
    block (a string item as raw text), with {"result": [...]} as the
    structured content."""
    result = MCPCallResult(
        content=[
            TextContent(
                type="text", text=item if isinstance(item, str) else json.dumps(item)
            )
            for item in items
        ],
        structured_content={"result": items},
    )

    view = _view(result, path, output_schema={FASTMCP_WRAP_RESULT_KEY: True})

    assert len(saved) == 2
    for content in [_b64(PDF), _b64(b"%PDF-1.4 second")]:
        assert content not in json.dumps(view.payload)
        assert content not in json.dumps(view.call_result)


def test_a_null_item_of_a_wrapped_list_stays_null(saved: Saved) -> None:
    items: list[JsonValue] = [None, _b64(PDF)]
    result = MCPCallResult(
        content=[
            TextContent(type="text", text="null"),
            TextContent(type="text", text=_b64(PDF)),
        ],
        structured_content={"result": items},
    )

    view = _view(
        result, ("result", "[]"), output_schema={FASTMCP_WRAP_RESULT_KEY: True}
    )

    assert [content for content, _, _ in saved] == [PDF]
    assert _structured(view)["result"][0] is None


@pytest.mark.usefixtures("saved")
def test_only_the_item_texts_of_a_wrapped_list_get_references() -> None:
    """A string item that reads as JSON stays a file, and a note beside the
    items stays text."""
    items: list[JsonValue] = ["1234", _b64(PDF)]
    result = MCPCallResult(
        content=[
            TextContent(type="text", text="1234"),
            TextContent(type="text", text=_b64(PDF)),
            TextContent(type="text", text="Done"),
        ],
        structured_content={"result": items},
    )

    with_note = _view(
        result, ("result", "[]"), output_schema={FASTMCP_WRAP_RESULT_KEY: True}
    )
    without_note = _view(
        result.model_copy(update={"content": result.content[:2]}),
        ("result", "[]"),
        output_schema={FASTMCP_WRAP_RESULT_KEY: True},
    )

    assert "Done" in json.dumps(with_note.call_result)
    assert _b64(PDF) not in json.dumps(without_note.call_result)
    assert "1234" not in json.dumps(without_note.payload)


def _image_file(
    reference: str,
    *,
    reader: Callable[[str, int], bytes] | None = read_vm_file,
    cancellation: CancellationSignal | None = None,
) -> file_references.ImageFile:
    return file_references.image_file(
        CHAT_SESSION_ID, 1024, reference, reader, cancellation or CancellationSignal()
    )


def test_an_image_path_without_a_vm_names_no_file() -> None:
    with pytest.raises(FileReferenceError, match="this chat has no VM"):
        _image_file("out/chart.png", reader=None)


def test_an_image_of_the_vm_is_saved_once_it_is_read_and_checked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    saved = fake_saves(monkeypatch)

    assert _image_file("out/chart.png") == file_references.ImageFile(
        file_id="saved-1", saved_from_vm=True
    )
    with pytest.raises(FileReferenceError, match="is not an image file"):
        _image_file("out/notes.txt")
    with pytest.raises(FileReferenceError, match="is larger than"):
        _image_file("out/large.png")
    with pytest.raises(FileReferenceError, match="No file of this chat or the VM"):
        _image_file("out/missing.png")
    assert [name for _content, name, _type in saved] == ["chart.png"]


def test_a_truncated_vm_image_raises_and_saves_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    saved = fake_saves(monkeypatch)
    # The PNG header and size chunk, without all of its pixel data.
    truncated = VM_FILES["out/chart.png"][:41]

    with pytest.raises(FileReferenceError, match="is not an image file"):
        _image_file("out/chart.png", reader=lambda _path, _max: truncated)
    assert saved == []


def test_a_stopped_read_saves_no_image(monkeypatch: pytest.MonkeyPatch) -> None:
    saved = fake_saves(monkeypatch)
    cancellation = CancellationSignal()

    def read_then_stop(path: str, max_bytes: int) -> bytes:
        content = read_vm_file(path, max_bytes)
        cancellation.cancel()
        return content

    with pytest.raises(AgentCancelled):
        _image_file("out/chart.png", reader=read_then_stop, cancellation=cancellation)
    assert saved == []


OTHER_CHAT_ID = UUID(int=2)


@pytest.fixture
def chat_files(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The files of two chats, without a database or file store: `red-id`,
    `vector-id`, `sales-id`, `large-id` and `unsized-id` are files of the
    chat, `other-id` of another chat. Returns the IDs of the files read
    through a temporary file."""
    records = {
        (CHAT_SESSION_ID, "red-id"): ("image/png", 100),
        (CHAT_SESSION_ID, "vector-id"): ("image/svg+xml", 100),
        (CHAT_SESSION_ID, "sales-id"): ("text/csv", 100),
        (CHAT_SESSION_ID, "large-id"): ("image/png", 2048),
        (CHAT_SESSION_ID, "unsized-id"): ("image/png", None),
        (OTHER_CHAT_ID, "other-id"): ("image/png", 100),
    }
    contents = {
        "stored-red-id": VM_FILES["out/chart.png"],
        "stored-unsized-id": VM_FILES["out/chart.png"],
        "stored-vector-id": b'<svg xmlns="http://www.w3.org/2000/svg"/>',
    }

    def record(
        reference: str, chat_session_id: UUID, _db_session: object
    ) -> SimpleNamespace | None:
        found = records.get((chat_session_id, reference))
        return (
            None
            if found is None
            else SimpleNamespace(
                file_id=f"stored-{reference}", file_type=found[0], file_size=found[1]
            )
        )

    monkeypatch.setattr(file_references, "get_session_with_current_tenant", nullcontext)
    monkeypatch.setattr(file_references, "chat_file_record", record)
    through_tempfile: list[str] = []

    def read_file(file_id: str, mode: str, use_tempfile: bool) -> BytesIO:
        assert mode == "b"
        if use_tempfile:
            through_tempfile.append(file_id)
        return BytesIO(contents[file_id])

    monkeypatch.setattr(
        file_references,
        "get_default_file_store",
        lambda: SimpleNamespace(
            read_file=read_file, get_file_size=lambda _file_id: None
        ),
    )
    return through_tempfile


def _no_vm_read(path: str, _max_bytes: int) -> bytes:
    raise AssertionError(f"read {path} in the VM")


@pytest.mark.usefixtures("chat_files")
def test_an_image_of_the_chat_is_its_stored_file_without_a_vm_read() -> None:
    assert _image_file("red-id", reader=_no_vm_read) == file_references.ImageFile(
        file_id="stored-red-id", saved_from_vm=False
    )


@pytest.mark.usefixtures("chat_files")
def test_a_chat_file_that_is_no_image_or_too_large_raises() -> None:
    with pytest.raises(FileReferenceError, match="is a text/csv file, not an image"):
        _image_file("sales-id", reader=_no_vm_read)
    with pytest.raises(FileReferenceError, match="is larger than"):
        _image_file("large-id", reader=_no_vm_read)


@pytest.mark.usefixtures("chat_files")
def test_a_chat_image_that_pil_cannot_read_raises() -> None:
    with pytest.raises(FileReferenceError, match="is not an image file"):
        _image_file("vector-id", reader=_no_vm_read)


def test_a_chat_image_of_unknown_size_is_read_through_a_temporary_file(
    chat_files: list[str],
) -> None:
    assert _image_file("unsized-id", reader=_no_vm_read) == file_references.ImageFile(
        file_id="stored-unsized-id", saved_from_vm=False
    )
    assert chat_files == ["stored-unsized-id"]


@pytest.mark.usefixtures("chat_files")
def test_a_file_of_another_chat_is_not_found() -> None:
    with pytest.raises(FileReferenceError, match="No file of this chat has"):
        _image_file("other-id", reader=None)


@pytest.mark.usefixtures("chat_files")
def test_a_name_that_is_no_chat_file_is_read_in_the_vm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    saved = fake_saves(monkeypatch)

    found = _image_file(
        "chart.png", reader=lambda path, size: read_vm_file(f"out/{path}", size)
    )

    assert found == file_references.ImageFile(file_id="saved-1", saved_from_vm=True)
    assert [name for _content, name, _type in saved] == ["chart.png"]
