"""One typed contract for an MCP ``tools/call`` result: what the model reads,
what a code mode program gets, what the chat saves and what it renders."""

import base64
import binascii
import json
import posixpath
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

from mcp.types import (
    AudioContent,
    BlobResourceContents,
    EmbeddedResource,
    ImageContent,
    ResourceLink,
    TextContent,
    TextResourceContents,
)
from pydantic import JsonValue

from onyx.file_store.serving import ensure_filename_extension
from onyx.file_store.utils import save_chat_output_file
from onyx.server.features.mcp.models import MCPCallResult
from onyx.tools.models import ToolResultFile
from onyx.tools.tool_implementations.mcp.models import MCPResultView
from onyx.utils.logger import setup_logger

logger = setup_logger()

# A larger media block, or one past the total of its result, is not saved;
# the model reads that it was left out.
MAX_MCP_FILE_BYTES = 20 * 1024 * 1024
MAX_MCP_RESULT_FILE_BYTES = 50 * 1024 * 1024
# Media blocks past this count in one result are not saved either.
MAX_MCP_RESULT_FILES = 20
FASTMCP_WRAP_RESULT_KEY = "x-fastmcp-wrap-result"


def _reject_non_finite_number(constant: str) -> float:
    raise ValueError(f"Non-finite JSON number: {constant}")


def text_value(text: str) -> JsonValue:
    """The server's text, parsed when it is a JSON object or array, so the
    result is JSON-encoded once rather than as an escaped string inside JSON.
    Any other text, including a JSON scalar, stays a string."""
    try:
        parsed = json.loads(text, parse_constant=_reject_non_finite_number)
    except (ValueError, RecursionError):
        return text
    return parsed if isinstance(parsed, dict | list) else text


def _repeats(text: str, structured: JsonValue) -> bool:
    """Whether a text block only repeats the structured content: its JSON,
    or the text of a value that the Python SDKs wrap as {"result": value}."""
    if isinstance(structured, str) and text == structured:
        return True
    wrapped = (
        structured["result"]
        if isinstance(structured, dict) and structured.keys() == {"result"}
        else None
    )
    if isinstance(wrapped, str) and text == wrapped:
        return True
    try:
        parsed = json.loads(text, parse_constant=_reject_non_finite_number)
    except (ValueError, RecursionError):
        return False
    return _same_json(parsed, structured) or (
        wrapped is not None and _same_json(parsed, wrapped)
    )


def _same_json(left: Any, right: Any) -> bool:
    """JSON equality: unlike Python's, ``true`` is not ``1``."""
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(
            _same_json(value, right[key]) for key, value in left.items()
        )
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            _same_json(a, b) for a, b in zip(left, right, strict=True)
        )
    if isinstance(left, dict | list) or isinstance(right, dict | list):
        return False
    return left == right


def _file_name(tool_name: str, index: int, uri: str | None, mime_type: str) -> str:
    base = posixpath.basename(urlparse(uri).path) if uri else ""
    return ensure_filename_extension(base or f"{tool_name}-{index + 1}", mime_type)


def _save_media(
    data: str,
    *,
    kind: str,
    name: str,
    mime_type: str,
    chat_session_id: UUID | None,
    budget: int,
    saved: int,
) -> tuple[ToolResultFile | None, str, int]:
    """Saves base64 ``data`` as a chat file. Returns the file, or None, the
    line the model reads in its place, and the bytes it used of ``budget``.
    A file that cannot be saved does not fail the call: the tool already
    ran."""
    if chat_session_id is None:
        return None, f"{kind} {mime_type} omitted: this chat cannot keep files", 0
    if saved >= MAX_MCP_RESULT_FILES:
        return None, f"{kind} {mime_type} omitted: more files than the limit", 0
    # Some encoders wrap base64 lines.
    data = "".join(data.split())
    size = len(data) * 3 // 4 - (len(data) - len(data.rstrip("=")))
    if size > min(MAX_MCP_FILE_BYTES, budget):
        return None, f"{kind} {mime_type} omitted: larger than the file limit", 0
    try:
        content = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        return None, f"{kind} {mime_type} omitted: the server sent invalid base64", 0
    try:
        file_id = save_chat_output_file(
            content,
            display_name=name,
            file_type=mime_type,
            chat_session_id=chat_session_id,
        )
    except Exception:
        logger.exception("Could not save an MCP result file")
        return None, f"{kind} {mime_type} omitted: Onyx could not save it", 0
    note = f"{kind} {mime_type} saved as the file {name!r}, which the user can open"
    file = ToolResultFile(file_id=file_id, name=name, mime_type=mime_type)
    return file, note, len(content)


def _unwrapped(
    structured: JsonValue, output_schema: dict[str, JsonValue] | None
) -> JsonValue:
    """FastMCP sends a tool's non-object return value as ``{"result": value}``
    and marks the schema; the model reads the value."""
    if (
        output_schema is not None
        and output_schema.get(FASTMCP_WRAP_RESULT_KEY) is True
        and isinstance(structured, dict)
        and structured.keys() == {"result"}
    ):
        return structured["result"]
    return structured


def result_view(
    result: MCPCallResult,
    *,
    tool_name: str,
    chat_session_id: UUID | None,
    output_schema: dict[str, JsonValue] | None = None,
) -> MCPResultView:
    """The text blocks in their order as one text, and each media block as a
    saved file."""
    structured = (
        _unwrapped(result.structured_content, output_schema)
        if result.has_structured_content
        else None
    )
    parts: list[str] = []
    media: list[JsonValue] = []
    files: list[ToolResultFile] = []
    block_notes: dict[int, str] = {}
    budget = MAX_MCP_RESULT_FILE_BYTES
    for index, block in enumerate(result.content):
        if isinstance(block, TextContent):
            if not (result.has_structured_content and _repeats(block.text, structured)):
                parts.append(block.text)
        elif isinstance(block, ImageContent | AudioContent):
            file, note, used = _save_media(
                block.data,
                kind=block.type,
                name=_file_name(tool_name, index, None, block.mime_type),
                mime_type=block.mime_type,
                chat_session_id=chat_session_id,
                budget=budget,
                saved=len(files),
            )
            budget -= used
            files.extend([file] if file else [])
            media.append(note)
            block_notes[index] = note
        elif isinstance(block, EmbeddedResource):
            resource = block.resource
            uri = str(resource.uri)
            if isinstance(resource, TextResourceContents):
                parts.append(f"[resource {uri}]\n{resource.text}")
            elif isinstance(resource, BlobResourceContents):
                mime_type = resource.mime_type or "application/octet-stream"
                file, note, used = _save_media(
                    resource.blob,
                    kind="resource",
                    name=_file_name(tool_name, index, uri, mime_type),
                    mime_type=mime_type,
                    chat_session_id=chat_session_id,
                    budget=budget,
                    saved=len(files),
                )
                budget -= used
                files.extend([file] if file else [])
                media.append(f"{note} from {uri}")
                block_notes[index] = note
        elif isinstance(block, ResourceLink):
            parts.append(
                f"link: {block.uri} title: {block.title or block.name} "
                f"description: {block.description}"
            )
    text = "\n\n".join(part for part in parts if part)
    payload: dict[str, JsonValue]
    if not result.has_structured_content:
        payload = {"tool_result": text_value(text)}
    else:
        payload = {"structured_content": structured}
        if text:
            payload["text"] = text
    if media:
        payload["media"] = media
    return MCPResultView(
        payload=payload,
        files=files,
        call_result=program_call_result(result, block_notes),
    )


def program_call_result(
    result: MCPCallResult, block_notes: Mapping[int, str]
) -> dict[str, JsonValue]:
    """The CallToolResult that code mode programs get, without media bytes
    (a program cannot show media to the model) and without `_meta`, which is
    for clients, not for the model. In place of its bytes, a media block has
    in ``note`` the file it became or why it has none, by its index in
    ``block_notes``. A null ``structuredContent`` stays, and one that the
    server did not send stays out."""
    content: list[JsonValue] = []
    for index, block in enumerate(result.content):
        exclude: set[str] | dict[str, bool | set[str]] = (
            {"data", "meta"}
            if isinstance(block, ImageContent | AudioContent)
            else {"meta": True, "resource": {"blob", "meta"}}
            if isinstance(block, EmbeddedResource)
            else {"meta"}
        )
        dumped = block.model_dump(
            mode="json", by_alias=True, exclude_none=True, exclude=exclude
        )
        if index in block_notes:
            dumped["note"] = block_notes[index]
        content.append(dumped)
    program: dict[str, JsonValue] = {
        **result.model_dump(
            mode="json",
            by_alias=True,
            exclude_none=True,
            # resultType only tells a 2026-07-28 client that the call completed.
            exclude={"content", "structured_content", "result_type", "meta"},
        ),
        "content": content,
    }
    if result.has_structured_content:
        program["structuredContent"] = result.structured_content
    return program
