"""File fields of MCP tools: the model sees file references, and the bytes
move only between Onyx and the server."""

import base64
import json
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
from onyx.integrations.integration_catalog import McpToolFileFields
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import ToolResult
from onyx.server.features.mcp.models import MCPCallResult
from onyx.tools.models import CustomToolCallSummary, ToolContext, ToolResultFile
from onyx.tools.tool_implementations.mcp import file_references
from onyx.tools.tool_implementations.mcp.file_references import (
    FILE_REFERENCE_SCHEMA,
    FILE_RESULT_SCHEMA,
    FileReferenceError,
    file_field_paths,
    fill_file_arguments,
    parse_field_path,
    replace_file_fields,
    save_result_files,
)
from onyx.tools.tool_implementations.mcp.mcp_tool import MCPTool
from tests.unit.fakes import NO_CREDENTIALS

MCP_TOOL_MODULE = "onyx.tools.tool_implementations.mcp.mcp_tool"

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


def _saver() -> tuple[list[tuple[bytes, str, str]], file_references.FileSaver]:
    saved: list[tuple[bytes, str, str]] = []

    def save(content: bytes, filename: str, mime_type: str) -> str:
        saved.append((content, filename, mime_type))
        return f"file-{len(saved)}"

    return saved, save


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
    schema = replace_file_fields(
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
        integration_name="Google Workspace",
        namespace_description=None,
        server_url="https://mcp.example",
        transport=None,
        action_key="drive__create_file",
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


def test_a_file_field_needs_a_string_reference() -> None:
    with pytest.raises(FileReferenceError):
        fill_file_arguments({"blob": 12}, {("blob",)}, lambda _r, _m: b"")


def test_result_fields_become_references_in_text_and_structured_content() -> None:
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
    saved, save = _saver()

    changed, files = save_result_files(result, {("content",)}, save)

    assert saved == [(PDF, "Q3 report.pdf", "application/pdf")]
    assert files == [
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
    (text,) = changed.content
    assert isinstance(text, TextContent)
    assert json.loads(text.text)["content"] == reference
    assert changed.structured_content == {**body, "content": reference}
    assert _b64(PDF) not in changed.model_dump_json()


def test_media_and_blob_blocks_stay_for_the_result_view() -> None:
    """Image, audio and blob blocks become files in results.py:result_view,
    so only the file fields are saved here."""
    media = [
        ImageContent(type="image", mime_type="image/png", data=_b64(b"png")),
        EmbeddedResource(
            type="resource",
            resource=BlobResourceContents(
                uri="file:///exports/deck%20v2.pptx",
                mime_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
                blob=_b64(b"pptx"),
            ),
        ),
    ]
    result = MCPCallResult(
        content=[TextContent(type="text", text="Here is the file."), *media]
    )
    saved, save = _saver()

    changed, files = save_result_files(result, {("content",)}, save)

    assert saved == [] and files == []
    assert changed.content[1:] == media


def test_in_a_chat_a_result_file_field_reaches_the_model_as_a_reference() -> None:
    """The saved file joins the call's files, which the chat keeps with the
    answer and copies into the VM's attachments/tools/."""
    chat_session_id = uuid4()
    tool = _create_file_tool(chat_session_id)
    saved: list[tuple[bytes, str, str, UUID]] = []

    def save(
        content: bytes, *, display_name: str, file_type: str, chat_session_id: UUID
    ) -> str:
        saved.append((content, display_name, file_type, chat_session_id))
        return "file-1"

    with (
        patch(
            f"{MCP_TOOL_MODULE}.call_mcp_tool",
            return_value=MCPCallResult(
                content=[], structured_content={"data": _b64(PDF)}
            ),
        ),
        patch(f"{MCP_TOOL_MODULE}.save_chat_output_file", side_effect=save),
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
    assert [(content, chat) for content, _, _, chat in saved] == [
        (PDF, chat_session_id)
    ]
    assert isinstance(result.details, CustomToolCallSummary)
    assert [file.file_id for file in result.details.files or []] == ["file-1"]
    assert _b64(PDF) not in result.content
    assert json.loads(result.content)["structured_content"]["data"]["file_id"] == (
        "file-1"
    )


def test_result_files_over_the_limit_or_not_base64_are_not_saved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(file_references, "MCP_FILE_MAX_BYTES", 4)
    result = MCPCallResult(
        content=[],
        structured_content={
            "files": [
                {
                    "content": base64.urlsafe_b64encode(b"\xfb\xff\xfe")
                    .decode()
                    .rstrip("=")
                },
                {"content": _b64(b"defg")},
                {"content": "@@"},
            ]
        },
    )
    saved, save = _saver()

    changed, _files = save_result_files(result, {("files", "[]", "content")}, save)

    assert [content for content, _, _ in saved] == [b"\xfb\xff\xfe"]
    assert changed.structured_content is not None
    second, third = cast(dict[str, Any], changed.structured_content)["files"][1:]
    assert "did not save" in second["content"]["error"]
    assert "not valid base64" in third["content"]["error"]


def test_a_file_that_onyx_cannot_save_gets_an_error_and_the_others_stay() -> None:
    saved, save = _saver()

    def flaky(content: bytes, filename: str, mime_type: str) -> str:
        if content == b"bad":
            raise OSError("store down")
        return save(content, filename, mime_type)

    result = MCPCallResult(
        content=[],
        structured_content={
            "files": [{"content": _b64(b"bad")}, {"content": _b64(b"good")}]
        },
    )

    changed, files = save_result_files(result, {("files", "[]", "content")}, flaky)

    assert changed.structured_content is not None
    first, second = cast(dict[str, Any], changed.structured_content)["files"]
    assert first["content"]["error"] == "Onyx could not save this file."
    assert second["content"]["file_id"] == "file-1"
    assert [content for content, _, _ in saved] == [b"good"]
    assert [file.file_id for file in files] == ["file-1"]


def test_content_in_the_text_and_the_structured_content_is_decoded_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    decoded: list[str] = []
    b64decode = base64.b64decode

    def counted(data: str, *args: Any, **kwargs: Any) -> bytes:
        decoded.append(data)
        return b64decode(data, *args, **kwargs)

    monkeypatch.setattr(file_references.base64, "b64decode", counted)
    body = {"content": _b64(PDF)}
    result = MCPCallResult(
        content=[TextContent(type="text", text=json.dumps(body))],
        structured_content=body,
    )

    save_result_files(result, {("content",)}, _saver()[1])

    assert decoded == [_b64(PDF)]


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
    rewritten = replace_file_fields(shared, {ATTACHMENT_CONTENT}, FILE_REFERENCE_SCHEMA)
    assert rewritten["$defs"] == GMAIL_DRAFT_SCHEMA["$defs"]
    assert rewritten["properties"]["forwarded"] == {"$ref": "#/$defs/Attachment"}
