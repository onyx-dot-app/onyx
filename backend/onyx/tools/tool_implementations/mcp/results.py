"""One typed contract for an MCP ``tools/call`` result: what the model reads,
what a code mode program gets, what the chat saves and what it renders."""

import base64
import binascii
import json
import math
import posixpath
from collections.abc import Collection, Iterator, Mapping
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

from mcp.types import (
    AudioContent,
    BlobResourceContents,
    ContentBlock,
    EmbeddedResource,
    ImageContent,
    ResourceLink,
    TextContent,
    TextResourceContents,
)
from pydantic import BaseModel, JsonValue

from onyx.file_store.serving import ensure_filename_extension
from onyx.file_store.utils import save_chat_output_file
from onyx.server.features.mcp.models import MCPCallResult
from onyx.server.query_and_chat.chat_utils import is_text_mime_type
from onyx.tools.constants import FILE_READER_TOOL_NAME
from onyx.tools.models import ToolResultFile
from onyx.tools.tool_implementations.mcp.file_references import (
    MCP_FILE_MAX_BYTES,
    FieldPath,
    map_field,
    parse_field_path,
)
from onyx.tools.tool_implementations.mcp.models import MCPResultView, SavedFile
from onyx.utils.logger import setup_logger

logger = setup_logger()

# A result file (a media block or a file field) over MCP_FILE_MAX_BYTES, or
# past the total or the count of its result, is not saved; the model reads
# why.
MAX_MCP_RESULT_FILE_BYTES = 50 * 1024 * 1024
MAX_MCP_RESULT_FILES = 20
# The text of the text files of one result that the model reads in the
# result. It stays below the result size that a sandbox moves to a VM file
# (sandbox/spill.py:RESULT_MAX_CHARS) and far below the history limit of an
# incognito chat; read_file reads the rest.
MAX_MCP_INLINE_TEXT_CHARS = 20_000
# A tool image over this size goes to the model as a marker, without a decode.
MAX_MCP_IMAGE_BYTES = 10 * 1024 * 1024
# A tool image is shrunk to this size per side before it goes to the model.
# Anthropic shrinks larger images itself, and rejects sides over 8000 px.
MAX_MCP_IMAGE_SIDE_PX = 1568
# The most tool images that go into one model request; older ones go as
# markers. Bedrock takes at most 20 images per request, attachments included.
MAX_MCP_IMAGES_PER_REQUEST = 10
# Above the cap, the oldest images become markers in groups of this size, so
# that the start of the request, which the provider caches, changes only once
# per group of new images. Not more than MAX_MCP_IMAGES_PER_REQUEST.
MCP_IMAGE_EVICTION_STEP = 5
FASTMCP_WRAP_RESULT_KEY = "x-fastmcp-wrap-result"
_NAME_KEYS = ("filename", "fileName", "file_name", "name", "title")
_MIME_KEYS = ("mimeType", "mime_type", "contentType", "content_type")
# What the model reads about a saved image. It is saved and replayed to any
# later model, so it does not say whether that model sees the image.
IMAGE_NOTE = (
    "The tool returned this image. Onyx saved it as a chat file, which the user "
    "can open. After the tool results comes the image, or a line that says why "
    "it is not shown."
)


def _reject_non_finite_number(constant: str) -> float:
    raise ValueError(f"Non-finite JSON number: {constant}")


def _parse_finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("JSON number exceeds finite floating-point range")
    return number


class _RawFloatToken(BaseModel):
    # A JSON float token retained verbatim during the overflow-only file-field
    # rewrite. It never enters the typed result payload.
    text: str


def _container_tokens(
    value: dict[str, Any] | list[Any],
) -> Iterator[tuple[bool, Any]]:
    """JSON punctuation (True) and child values (False), in wire order."""
    if isinstance(value, dict):
        yield True, "{"
        for index, (key, item) in enumerate(value.items()):
            if index:
                yield True, ", "
            yield True, f"{json.dumps(key)}: "
            yield False, item
        yield True, "}"
    else:
        yield True, "["
        for index, item in enumerate(value):
            if index:
                yield True, ", "
            yield False, item
        yield True, "]"


def _dump_file_field_text(value: Any) -> str:
    """Serialize a file-field rewrite without changing raw float tokens.

    Only the overflow fallback needs this encoder; normal JSON keeps the
    usual json.dumps path. An explicit iterator stack avoids imposing a
    smaller recursion limit than json.loads on the rewritten text.
    """
    parts: list[str] = []
    stack: list[Iterator[tuple[bool, Any]]] = [iter(((False, value),))]
    while stack:
        try:
            literal, item = next(stack[-1])
        except StopIteration:
            stack.pop()
            continue
        if literal:
            parts.append(item)
        elif isinstance(item, _RawFloatToken):
            parts.append(item.text)
        elif isinstance(item, dict | list):
            stack.append(_container_tokens(item))
        else:
            parts.append(json.dumps(item, allow_nan=False))
    return "".join(parts)


def text_value(text: str) -> JsonValue:
    """The server's text, parsed when it is a JSON object or array, so the
    result is JSON-encoded once rather than as an escaped string inside JSON.
    Any other text, including a JSON scalar, stays a string."""
    try:
        parsed = json.loads(
            text,
            parse_constant=_reject_non_finite_number,
            parse_float=_parse_finite_float,
        )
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
        parsed = json.loads(
            text,
            parse_constant=_reject_non_finite_number,
            parse_float=_parse_finite_float,
        )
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


class _Budget(BaseModel):
    """What is left for the files of one result."""

    file_bytes: int
    text_chars: int
    saved: int = 0


def is_image_file(file: ToolResultFile) -> bool:
    """Whether a tool file goes to the model as an image."""
    return file.mime_type.strip().lower().startswith("image/")


def _saved_entry(
    file: ToolResultFile,
    *,
    kind: str,
    content: bytes,
    inline: bool,
    budget: _Budget,
) -> dict[str, JsonValue]:
    """What the model reads about a saved file: its name, type and ID, and
    the text of a text file up to the inline limit."""
    entry: dict[str, JsonValue] = {
        "file_id": file.file_id,
        "name": file.name,
        "mime_type": file.mime_type,
    }
    if is_image_file(file):
        entry["note"] = IMAGE_NOTE
        return entry
    if not inline or not is_text_mime_type(file.mime_type):
        entry["note"] = (
            f"The tool returned this {kind}. Onyx saved it as a chat file, "
            "which the user can open. Its content is not shown to you."
        )
        return entry
    text = content.decode("utf-8", errors="replace")
    shown = text[: budget.text_chars]
    budget.text_chars -= len(shown)
    note = (
        "The tool returned this text file. Onyx saved it as a chat file, "
        "which the user can open."
    )
    if len(shown) < len(text):
        note += (
            f" The text below is cut after {len(shown):,} of {len(text):,} "
            f"characters. To read the rest, call {FILE_READER_TOOL_NAME} with "
            f"this file_id and start_char={len(shown)}."
        )
    entry["note"] = note
    entry["text"] = shown
    return entry


def _save_file(
    data: str,
    *,
    name: str,
    mime_type: str,
    chat_session_id: UUID,
    budget: _Budget,
) -> tuple[ToolResultFile, bytes] | str:
    """Saves base64 ``data`` as a chat file. Returns the file and its
    content, or why Onyx did not save it. A file that cannot be saved does
    not fail the call: the tool already ran."""
    if budget.saved >= MAX_MCP_RESULT_FILES:
        return "more files than the limit"
    # Some encoders wrap base64 lines.
    data = "".join(data.split())
    size = len(data) * 3 // 4 - (len(data) - len(data.rstrip("=")))
    if size > min(MCP_FILE_MAX_BYTES, budget.file_bytes):
        return "larger than the file limit"
    try:
        # Proto JSON writes bytes in the standard alphabet; some servers use
        # the URL-safe one, or leave out the padding.
        content = base64.b64decode(
            data + "=" * (-len(data) % 4),
            altchars=b"-_" if "-" in data or "_" in data else None,
            validate=True,
        )
    except (binascii.Error, ValueError):
        return "the server sent invalid base64"
    try:
        file_id = save_chat_output_file(
            content,
            display_name=name,
            file_type=mime_type,
            chat_session_id=chat_session_id,
        )
    except Exception:
        logger.exception("Could not save an MCP result file")
        return "Onyx could not save it"
    budget.file_bytes -= len(content)
    budget.saved += 1
    return ToolResultFile(file_id=file_id, name=name, mime_type=mime_type), content


def _save_media(
    data: str,
    *,
    kind: str,
    name: str,
    mime_type: str,
    chat_session_id: UUID | None,
    budget: _Budget,
    inline: bool,
) -> tuple[ToolResultFile | None, JsonValue]:
    """Saves the base64 ``data`` of a media block. Returns the file, or
    None, and what the model reads in its place. ``inline``: a text file's
    text goes to the model."""
    if chat_session_id is None:
        return None, f"{kind} {mime_type} omitted: this chat cannot keep files"
    saved = _save_file(
        data,
        name=name,
        mime_type=mime_type,
        chat_session_id=chat_session_id,
        budget=budget,
    )
    if isinstance(saved, str):
        return None, f"{kind} {mime_type} omitted: {saved}"
    file, content = saved
    entry = _saved_entry(file, kind=kind, content=content, inline=inline, budget=budget)
    return file, entry


def _save_file_fields(
    result: MCPCallResult,
    paths: Collection[FieldPath],
    *,
    chat_session_id: UUID,
    wrapped: bool,
    budget: _Budget,
) -> tuple[MCPCallResult, list[ToolResultFile]]:
    """The result with a file reference (`SavedFile`) in place of the content
    of each file field (file_references.py), in its JSON text and its
    structured content, and the saved files. The same file (content, name and
    MIME type) is saved once.
    `wrapped`: FastMCP sends the value as {"result": value} in the
    structured content, and the value alone in the text."""
    kept: dict[tuple[str, str, str], JsonValue] = {}
    files: list[ToolResultFile] = []

    def field(value: Any, parent: dict[str, Any] | None) -> Any:
        if not isinstance(value, str):
            return value
        mime_type = _first_text(parent, _MIME_KEYS) or "application/octet-stream"
        name = ensure_filename_extension(
            (_first_text(parent, _NAME_KEYS) or "file").strip(), mime_type
        )
        key = (value, name, mime_type)
        if key not in kept:
            saved = _save_file(
                value,
                name=name,
                mime_type=mime_type,
                chat_session_id=chat_session_id,
                budget=budget,
            )
            if isinstance(saved, str):
                kept[key] = SavedFile(
                    error=f"Onyx did not save this file: {saved}."
                ).model_dump()
            else:
                file, content = saved
                files.append(file)
                kept[key] = SavedFile(
                    file_id=file.file_id,
                    filename=file.name,
                    mime_type=file.mime_type,
                    size_bytes=len(content),
                ).model_dump()
        return kept[key]

    def fields(value: Any) -> Any:
        for path in paths:
            value = map_field(value, path, field)
        return value

    # The Python SDKs send each item of a wrapped list as its own text block,
    # one block for each item, in order.
    prefix = parse_field_path("result[]")
    item_paths = [
        path[len(prefix) :] for path in paths if path[: len(prefix)] == prefix
    ]
    listed = (
        result.structured_content.get("result")
        if wrapped and isinstance(result.structured_content, dict)
        else None
    )
    texts = [block for block in result.content if isinstance(block, TextContent)]
    items: list[Any] = (
        listed
        if isinstance(listed, list) and item_paths and len(listed) == len(texts)
        else []
    )
    content: list[ContentBlock] = []
    text_index = 0
    for block in result.content:
        if isinstance(block, TextContent):
            value: Any = text_value(block.text)
            preserve_numbers = False
            if isinstance(value, str) and value.lstrip().startswith(("{", "[")):
                # A finite-float parse may have rejected a valid JSON object
                # solely because an unrelated number overflows. Keep its raw
                # token and its finite float siblings for this text rewrite;
                # file paths still see the object.
                try:
                    value = json.loads(
                        value,
                        parse_constant=_reject_non_finite_number,
                        parse_float=lambda token: _RawFloatToken(text=token),
                    )
                except (ValueError, RecursionError):
                    pass
                else:
                    preserve_numbers = True
            # A text that is the file itself matches the root path.
            changed = fields({"result": value})["result"] if wrapped else fields(value)
            # An item that is null, a number or a boolean is no file.
            item = items[text_index] if items else None
            text_index += 1
            if isinstance(item, str | list | dict):
                for path in item_paths:
                    changed = map_field(changed, path, field)
            if changed != value:
                rewritten = (
                    _dump_file_field_text(changed)
                    if preserve_numbers
                    else json.dumps(changed)
                )
                block = block.model_copy(update={"text": rewritten})
        content.append(block)
    update: dict[str, Any] = {"content": content}
    if result.has_structured_content:
        update["structured_content"] = fields(result.structured_content)
    return result.model_copy(update=update), files


def _first_text(values: dict[str, Any] | None, keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = (values or {}).get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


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
    file_fields: Collection[FieldPath] = (),
) -> MCPResultView:
    """The text blocks in their order as one text, and each media block and
    each file field (`file_fields`, file_references.py) as a saved file. The
    files of a result share one limit."""
    budget = _Budget(
        file_bytes=MAX_MCP_RESULT_FILE_BYTES, text_chars=MAX_MCP_INLINE_TEXT_CHARS
    )
    files: list[ToolResultFile] = []
    if chat_session_id is not None and file_fields and not result.is_error:
        result, files = _save_file_fields(
            result,
            file_fields,
            chat_session_id=chat_session_id,
            wrapped=_unwrapped(result.structured_content, output_schema)
            is not result.structured_content,
            budget=budget,
        )
    structured = (
        _unwrapped(result.structured_content, output_schema)
        if result.has_structured_content
        else None
    )
    parts: list[str] = []
    media: list[JsonValue] = []
    block_file_ids: dict[int, str] = {}
    block_notes: dict[int, str] = {}
    for index, block in enumerate(result.content):
        file: ToolResultFile | None = None
        if isinstance(block, TextContent):
            if not (result.has_structured_content and _repeats(block.text, structured)):
                parts.append(block.text)
        elif isinstance(block, ImageContent | AudioContent):
            file, entry = _save_media(
                block.data,
                kind=block.type,
                name=_file_name(tool_name, index, None, block.mime_type),
                mime_type=block.mime_type,
                chat_session_id=chat_session_id,
                budget=budget,
                inline=False,
            )
            media.append(entry)
            if isinstance(entry, str):
                block_notes[index] = entry
        elif isinstance(block, EmbeddedResource):
            resource = block.resource
            uri = str(resource.uri)
            if isinstance(resource, TextResourceContents):
                parts.append(f"[resource {uri}]\n{resource.text}")
            elif isinstance(resource, BlobResourceContents):
                mime_type = resource.mime_type or "application/octet-stream"
                file, entry = _save_media(
                    resource.blob,
                    kind="resource",
                    name=_file_name(tool_name, index, uri, mime_type),
                    mime_type=mime_type,
                    chat_session_id=chat_session_id,
                    budget=budget,
                    inline=True,
                )
                media.append(
                    {"uri": uri, **entry}
                    if isinstance(entry, dict)
                    else f"{entry} from {uri}"
                )
                if isinstance(entry, str):
                    block_notes[index] = entry
        elif isinstance(block, ResourceLink):
            parts.append(
                f"link: {block.uri} title: {block.title or block.name} "
                f"description: {block.description}"
            )
        if file is not None:
            files.append(file)
            block_file_ids[index] = file.file_id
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
        call_result=program_call_result(result, block_file_ids, block_notes),
    )


def program_call_result(
    result: MCPCallResult,
    block_file_ids: Mapping[int, str],
    block_notes: Mapping[int, str] | None = None,
) -> dict[str, JsonValue]:
    """The CallToolResult that code mode programs get, without media bytes
    (a program shows a saved image to the model with image(fileId)) and
    without `_meta`, which is for clients, not for the model. A media block that Onyx saved has the
    saved file's ID in ``fileId``, by its index in ``block_file_ids``. A media
    block that Onyx did not save has the reason in ``note``, by its index in
    ``block_notes``. A null
    ``structuredContent`` stays, and one that the server did not send stays
    out."""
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
        if index in block_file_ids:
            dumped["fileId"] = block_file_ids[index]
        elif block_notes and index in block_notes:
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
