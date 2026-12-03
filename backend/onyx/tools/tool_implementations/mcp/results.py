"""One typed contract for an MCP ``tools/call`` result: what the model reads,
what a code mode program gets, what the chat saves and what it renders."""

import base64
import binascii
import json
import posixpath
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

from jsonschema.exceptions import SchemaError
from jsonschema.validators import validator_for
from mcp.types import (
    AudioContent,
    BlobResourceContents,
    EmbeddedResource,
    ImageContent,
    ResourceLink,
    TextContent,
    TextResourceContents,
)
from pydantic import BaseModel, JsonValue
from referencing import Registry
from referencing.exceptions import Unresolvable

from onyx.file_store.serving import ensure_filename_extension
from onyx.file_store.utils import save_chat_output_file
from onyx.server.features.mcp.client import MCPCallResult
from onyx.tools.models import ToolResultFile
from onyx.utils.logger import setup_logger

logger = setup_logger()

# A larger media block is not saved; the model reads that it was left out.
MAX_MCP_FILE_BYTES = 20 * 1024 * 1024
# Validation work is bounded by the size of the schema and of the value.
MAX_VALIDATED_SCHEMA_CHARS = 200_000
MAX_VALIDATED_VALUE_CHARS = 2_000_000
_MAX_SCHEMA_ERROR_CHARS = 500


class MCPResultView(BaseModel):
    """What the model reads and the chat shows, and the files of the media."""

    # Without structured content: {"tool_result": text}. With it:
    # {"structured_content": value}, plus "text" when the text says more
    # than the value's own JSON. "media" lists the media blocks in order:
    # the file each one became, or why it has none.
    payload: dict[str, JsonValue]
    files: list[ToolResultFile]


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
    if isinstance(structured, dict) and structured.keys() == {"result"}:
        wrapped = structured["result"]
        if text == (wrapped if isinstance(wrapped, str) else json.dumps(wrapped)):
            return True
    try:
        return json.loads(text, parse_constant=_reject_non_finite_number) == structured
    except (ValueError, RecursionError):
        return False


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
) -> tuple[ToolResultFile | None, str]:
    """Saves base64 ``data`` as a chat file. Returns the file, or None, and
    the line the model reads in its place."""
    if chat_session_id is None:
        return None, f"{kind} {mime_type} omitted: this chat cannot keep files"
    if len(data) * 3 // 4 > MAX_MCP_FILE_BYTES:
        return None, f"{kind} {mime_type} omitted: larger than the file limit"
    try:
        content = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        return None, f"{kind} {mime_type} omitted: the server sent invalid base64"
    file_id = save_chat_output_file(
        content,
        display_name=name,
        file_type=mime_type,
        chat_session_id=chat_session_id,
    )
    note = f"{kind} {mime_type} saved as the file {name!r}, which the user can open"
    return ToolResultFile(file_id=file_id, name=name, mime_type=mime_type), note


def result_view(
    result: MCPCallResult, *, tool_name: str, chat_session_id: UUID | None
) -> MCPResultView:
    """The text blocks in their order as one text, and each media block as a
    saved file."""
    structured = result.structuredContent if result.has_structured_content else None
    parts: list[str] = []
    media: list[JsonValue] = []
    files: list[ToolResultFile] = []
    for index, block in enumerate(result.content):
        if isinstance(block, TextContent):
            if not (result.has_structured_content and _repeats(block.text, structured)):
                parts.append(block.text)
        elif isinstance(block, ImageContent | AudioContent):
            file, note = _save_media(
                block.data,
                kind=block.type,
                name=_file_name(tool_name, index, None, block.mimeType),
                mime_type=block.mimeType,
                chat_session_id=chat_session_id,
            )
            files.extend([file] if file else [])
            media.append(note)
        elif isinstance(block, EmbeddedResource):
            resource = block.resource
            uri = str(resource.uri)
            if isinstance(resource, TextResourceContents):
                parts.append(f"[resource {uri}]\n{resource.text}")
            elif isinstance(resource, BlobResourceContents):
                mime_type = resource.mimeType or "application/octet-stream"
                file, note = _save_media(
                    resource.blob,
                    kind="resource",
                    name=_file_name(tool_name, index, uri, mime_type),
                    mime_type=mime_type,
                    chat_session_id=chat_session_id,
                )
                files.extend([file] if file else [])
                media.append(f"{note} from {uri}")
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
    return MCPResultView(payload=payload, files=files)


def program_call_result(result: MCPCallResult) -> dict[str, JsonValue]:
    """The CallToolResult that code mode programs get, without media bytes:
    a program cannot show media to the model. A null ``structuredContent``
    stays, and one that the server did not send stays out."""
    content: list[JsonValue] = []
    for block in result.content:
        exclude: set[str] | dict[str, set[str]] | None = (
            {"data"}
            if isinstance(block, ImageContent | AudioContent)
            else {"resource": {"blob"}}
            if isinstance(block, EmbeddedResource)
            else None
        )
        content.append(
            block.model_dump(
                mode="json", by_alias=True, exclude_none=True, exclude=exclude
            )
        )
    program: dict[str, JsonValue] = {
        **result.model_dump(
            mode="json",
            by_alias=True,
            exclude_none=True,
            exclude={"content", "structuredContent"},
        ),
        "content": content,
    }
    if result.has_structured_content:
        program["structuredContent"] = result.structuredContent
    return program


def output_schema_error(
    result: MCPCallResult, output_schema: dict[str, Any] | None
) -> str | None:
    """Why the result does not match the tool's saved output schema, or None.
    A ``$ref`` resolves only inside the schema: no network fetch. A schema or
    value above the size bounds, or a schema that is itself invalid, is not
    checked."""
    if output_schema is None or result.isError:
        return None
    if not result.has_structured_content:
        return "The tool declares an output schema but returned no structured content."
    if (
        len(json.dumps(output_schema)) > MAX_VALIDATED_SCHEMA_CHARS
        or len(json.dumps(result.structuredContent)) > MAX_VALIDATED_VALUE_CHARS
    ):
        logger.info("MCP output schema check skipped: above the size bound")
        return None
    validator_class = validator_for(output_schema)
    try:
        validator_class.check_schema(output_schema)
        validator = validator_class(output_schema, registry=Registry())
        error = next(iter(validator.iter_errors(result.structuredContent)), None)
    except (SchemaError, Unresolvable) as problem:
        logger.info("MCP output schema check skipped: %s", problem)
        return None
    if error is None:
        return None
    location = "/".join(str(part) for part in error.absolute_path) or "(root)"
    return (
        "The structured content does not match the tool's output schema at "
        f"{location}: {error.message}"
    )[:_MAX_SCHEMA_ERROR_CHARS]
