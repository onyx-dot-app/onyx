"""File content in the arguments and results of MCP tools. The model gives
and gets file references, and the API server moves the bytes, so the model
never reads or writes base64.

A field carries file content when its JSON Schema node is a string with
`format: byte` or `contentEncoding: base64`, or when the integration catalog
names it (`McpToolFileFields`). The model sees such an argument as a file
reference: the ID of a file of the chat, or the path of a file in the chat's
VM. A call reads each reference and sends its content as base64. The file
content of a result becomes a tool output file of the chat, like the image,
audio and blob blocks that `results.py:result_view` saves: the model gets a
reference with the file ID, and the file joins the call's files, which the
chat keeps and copies into the VM's attachments/tools/."""

import base64
import binascii
import copy
import json
import mimetypes
import os
import re
from collections.abc import Callable, Iterable
from typing import Any
from uuid import UUID

from mcp.types import ContentBlock, TextContent
from pydantic import JsonValue

from onyx.chat.files import chat_session_stored_file_ids
from onyx.db.access import is_chat_output_file_of_session
from onyx.db.chat import get_chat_session_by_id
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.file_record import get_filerecord_by_file_id_optional
from onyx.db.user_file import get_file_id_by_user_file_id
from onyx.file_store.file_store import get_default_file_store
from onyx.server.features.mcp.models import MCPCallResult
from onyx.server.features.sandbox.harness_base import (
    HarnessSandboxError,
    SandboxFileNotFoundError,
    SandboxFileTooLargeError,
    SandboxPathError,
)
from onyx.tools.models import ToolResultFile
from onyx.tools.tool_implementations.mcp.models import SavedFile
from onyx.utils.json_pointer import resolve_ref
from onyx.utils.logger import setup_logger

logger = setup_logger()

# For the files of one call's arguments, and again for its result. Gmail
# allows 25 MB of attachments in one message.
MCP_FILE_MAX_BYTES = 25 << 20

FieldPath = tuple[str, ...]
# The path step into the items of an array.
_ITEMS = "[]"
_COMBINATORS = ("anyOf", "oneOf", "allOf")
_DEFINITION_KEYS = ("$defs", "definitions")
# A recursive schema ends here.
_MAX_SCHEMA_DEPTH = 32
# A longer reference is not a file ID: it is not looked up.
_MAX_FILE_ID_CHARS = 256
_SHOWN_REFERENCE_CHARS = 120
_NAME_KEYS = ("filename", "fileName", "file_name", "name", "title")
_MIME_KEYS = ("mimeType", "mime_type", "contentType", "content_type")
_DEFAULT_MIME_TYPE = "application/octet-stream"
_WHITESPACE = re.compile(r"\s")

FILE_REFERENCE_SCHEMA: dict[str, Any] = {
    "type": "string",
    "description": "A file reference: the ID of a file of this chat, or the "
    "path of a file in your VM. Onyx sends the content of the file. Do not "
    "give the content.",
}
FILE_RESULT_SCHEMA: dict[str, Any] = {
    **SavedFile.model_json_schema(),
    "description": "A file that Onyx saved from the result. Give file_id as "
    "a file reference to another tool.",
}
_OVER_LIMIT = (
    f"The files of one call can have at most {MCP_FILE_MAX_BYTES >> 20} MB together."
)

# Saves the content of one file (content, name, MIME type) as a tool output
# file of the chat, and gives its file ID.
FileSaver = Callable[[bytes, str, str], str]


class FileReferenceError(Exception):
    """A file reference that a call cannot use. The message is for the model."""


def parse_field_path(text: str) -> FieldPath:
    """`attachments[].content` -> ("attachments", "[]", "content")."""
    path: list[str] = []
    for part in text.split("."):
        name = part.removesuffix(_ITEMS)
        if name:
            path.append(name)
        if part.endswith(_ITEMS):
            path.append(_ITEMS)
    return tuple(path)


def _is_file_content(node: dict[str, Any]) -> bool:
    node_type = node.get("type", "string")
    return (
        node_type == "string" or (isinstance(node_type, list) and "string" in node_type)
    ) and (node.get("format") == "byte" or node.get("contentEncoding") == "base64")


def file_field_paths(schema: dict[str, Any] | None) -> set[FieldPath]:
    """The paths of the fields that the schema marks as file content."""
    if not schema:
        return set()
    found: set[FieldPath] = set()

    def walk(node: Any, path: FieldPath, refs: frozenset[str]) -> None:
        if not isinstance(node, dict) or len(path) > _MAX_SCHEMA_DEPTH:
            return
        ref = node.get("$ref")
        if isinstance(ref, str):
            target = resolve_ref(schema, node)
            if ref not in refs and target is not node:
                walk(target, path, refs | {ref})
            return
        if _is_file_content(node):
            found.add(path)
            return
        for key in _COMBINATORS:
            for branch in node.get(key) or []:
                walk(branch, path, refs)
        properties = node.get("properties")
        if isinstance(properties, dict):
            for name, child in properties.items():
                walk(child, (*path, name), refs)
        walk(node.get("items"), (*path, _ITEMS), refs)

    walk(schema, (), frozenset())
    return found


def replace_file_fields(
    schema: dict[str, Any], paths: Iterable[FieldPath], replacement: dict[str, Any]
) -> dict[str, Any]:
    """A copy of the schema with `replacement` at each path. A `$ref` on a
    path is copied in place, so the other users of its definition keep it."""

    def at(node: Any, path: FieldPath, depth: int) -> Any:
        if not isinstance(node, dict) or depth > _MAX_SCHEMA_DEPTH:
            return node
        if isinstance(node.get("$ref"), str):
            target = resolve_ref(schema, node)
            if target is node or not isinstance(target, dict):
                return node
            node = {
                **copy.deepcopy(target),
                **{k: v for k, v in node.items() if k != "$ref"},
            }
        if not path:
            return replacement
        node = dict(node)
        for key in _COMBINATORS:
            if isinstance(node.get(key), list):
                node[key] = [at(branch, path, depth + 1) for branch in node[key]]
        head, rest = path[0], path[1:]
        if head == _ITEMS:
            if isinstance(node.get("items"), dict):
                node["items"] = at(node["items"], rest, depth + 1)
        elif isinstance(node.get("properties"), dict) and head in node["properties"]:
            node["properties"] = {
                **node["properties"],
                head: at(node["properties"][head], rest, depth + 1),
            }
        return node

    paths = list(paths)
    if not paths:
        return schema
    result = copy.deepcopy(schema)
    for path in paths:
        result = at(result, path, 0)
    # A definition that only the replaced nodes used would still show the
    # model the content field.
    for key in _DEFINITION_KEYS:
        definitions = result.get(key)
        if not isinstance(definitions, dict):
            continue
        used: set[str] = set()
        pending = [{k: v for k, v in result.items() if k != key}]
        while pending:
            text = json.dumps(pending.pop())
            for name in definitions:
                if name not in used and f'"#/{key}/{name}"' in text:
                    used.add(name)
                    pending.append(definitions[name])
        result[key] = {
            name: value for name, value in definitions.items() if name in used
        }
    return result


def _map_field(
    value: Any,
    path: FieldPath,
    change: Callable[[Any, dict[str, Any] | None], Any],
    parent: dict[str, Any] | None = None,
) -> Any:
    """The value with `change(field, the object that holds it)` applied to
    the field at `path`, in each item of each array on the way."""
    if not path:
        return change(value, parent)
    head, rest = path[0], path[1:]
    if head == _ITEMS:
        if isinstance(value, list):
            return [_map_field(item, rest, change) for item in value]
        return value
    if isinstance(value, dict) and head in value:
        return {**value, head: _map_field(value[head], rest, change, value)}
    return value


def _shown(reference: str) -> str:
    if len(reference) <= _SHOWN_REFERENCE_CHARS:
        return reference
    return reference[: _SHOWN_REFERENCE_CHARS - 1] + "…"


def _read_chat_file(
    reference: str, chat_session_id: UUID, max_bytes: int
) -> bytes | None:
    """A file of the chat: a tool output file with the chat's session stamp,
    or a file of `chat_session_stored_file_ids`. None for any other
    reference."""
    if len(reference) > _MAX_FILE_ID_CHARS:
        return None
    store = get_default_file_store()
    with get_session_with_current_tenant() as db_session:
        try:
            chat_session = get_chat_session_by_id(
                chat_session_id, user_id=None, db_session=db_session
            )
        except ValueError as e:
            raise FileReferenceError(
                "This chat is deleted, so Onyx cannot read its files."
            ) from e
        stored_id = get_file_id_by_user_file_id(reference, db_session) or reference
        record = (
            get_filerecord_by_file_id_optional(stored_id, db_session)
            if is_chat_output_file_of_session(db_session, stored_id, chat_session.id)
            or stored_id
            in chat_session_stored_file_ids(
                chat_session, db_session, attachments_only=False
            )
            else None
        )
        if record is None:
            return None
        stored_id = record.file_id
        size = (
            record.file_size
            if record.file_size is not None
            else store.get_file_size(stored_id, db_session)
        )
    if size is not None and size > max_bytes:
        raise FileReferenceError(_OVER_LIMIT)
    # A file of unknown size goes to a temporary file, not to memory.
    content = store.read_file(stored_id, use_tempfile=size is None).read(max_bytes + 1)
    if len(content) > max_bytes:
        raise FileReferenceError(_OVER_LIMIT)
    return content


def read_file_reference(
    reference: str,
    max_bytes: int,
    *,
    chat_session_id: UUID | None,
    sandbox_read_file: Callable[[str, int], bytes] | None,
) -> bytes:
    """The content of a file of the chat, else of a file in the chat's VM."""
    content = (
        None
        if chat_session_id is None
        else _read_chat_file(reference, chat_session_id, max_bytes)
    )
    if content is not None:
        return content
    if sandbox_read_file is not None:
        try:
            return sandbox_read_file(reference, max_bytes)
        except SandboxFileTooLargeError as e:
            raise FileReferenceError(_OVER_LIMIT) from e
        except (SandboxFileNotFoundError, SandboxPathError):
            pass
        except HarnessSandboxError as e:
            raise FileReferenceError(
                f"Onyx could not read {_shown(reference)!r} in the VM: {e}"
            ) from e
    where = "this chat or the VM" if sandbox_read_file is not None else "this chat"
    raise FileReferenceError(
        f"No file of {where} has the reference {_shown(reference)!r}. Give the "
        "ID of a file of this chat, or the path of a file in the VM."
    )


def fill_file_arguments(
    arguments: dict[str, Any],
    paths: Iterable[FieldPath],
    read: Callable[[str, int], bytes],
) -> dict[str, Any]:
    """The arguments with the content of each referenced file, as base64, in
    place of its reference. `read(reference, max_bytes)` gives the content
    or raises FileReferenceError. All files together get MCP_FILE_MAX_BYTES."""
    left = MCP_FILE_MAX_BYTES

    def fill(reference: Any, _parent: dict[str, Any] | None) -> Any:
        nonlocal left
        if reference is None:
            return None
        if not isinstance(reference, str) or not reference.strip():
            raise FileReferenceError(
                "A file field needs a file reference: the ID of a file of this "
                "chat, or the path of a file in the VM."
            )
        content = read(reference.strip(), left)
        left -= len(content)
        return base64.b64encode(content).decode("ascii")

    for path in paths:
        arguments = _map_field(arguments, path, fill)
    return arguments


def _first_text(values: dict[str, Any] | None, keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = (values or {}).get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


def save_result_files(
    result: MCPCallResult, paths: Iterable[FieldPath], save: FileSaver
) -> tuple[MCPCallResult, list[ToolResultFile]]:
    """The result with a file reference in place of the content of each file
    field, in its JSON text and its structured content, and the saved files.
    The same content is decoded and saved once; all files together get
    MCP_FILE_MAX_BYTES. A file that Onyx cannot save gets an error, as the
    server already ran the action. Image, audio and blob blocks stay for
    `results.py:result_view`."""
    paths = list(paths)
    left = MCP_FILE_MAX_BYTES
    kept: dict[str, JsonValue] = {}
    saved: list[ToolResultFile] = []

    def keep(data: str, name: str | None, mime_type: str | None) -> JsonValue:
        if data not in kept:
            kept[data] = save_one(data, name, mime_type)
        return kept[data]

    def save_one(data: str, name: str | None, mime_type: str | None) -> JsonValue:
        nonlocal left
        encoded = "".join(data.split()) if _WHITESPACE.search(data) else data
        try:
            # Proto JSON writes bytes in the standard alphabet; some servers
            # use the URL-safe one.
            content = base64.b64decode(
                encoded + "=" * (-len(encoded) % 4),
                altchars=b"-_" if "-" in encoded or "_" in encoded else None,
                validate=True,
            )
        except (binascii.Error, ValueError):
            return SavedFile(
                error="The server sent file content that is not valid base64."
            ).model_dump()
        if len(content) > left:
            return SavedFile(
                error=f"Onyx did not save this file. {_OVER_LIMIT}"
            ).model_dump()
        mime_type = mime_type or _DEFAULT_MIME_TYPE
        filename = (name or "").strip() or "file"
        extension = mimetypes.guess_extension(mime_type)
        if extension and not os.path.splitext(filename)[1]:
            filename += extension
        try:
            file_id = save(content, filename, mime_type)
        except Exception:
            logger.exception("mcp_result_file_save_failed filename=%s", filename)
            return SavedFile(error="Onyx could not save this file.").model_dump()
        left -= len(content)
        saved.append(
            ToolResultFile(file_id=file_id, name=filename, mime_type=mime_type)
        )
        return SavedFile(
            file_id=file_id,
            filename=filename,
            mime_type=mime_type,
            size_bytes=len(content),
        ).model_dump()

    def field(value: Any, parent: dict[str, Any] | None) -> Any:
        if not isinstance(value, str) or not value:
            return value
        return keep(
            value, _first_text(parent, _NAME_KEYS), _first_text(parent, _MIME_KEYS)
        )

    def fields(value: Any) -> Any:
        for path in paths:
            value = _map_field(value, path, field)
        return value

    if not paths:
        return result, saved
    content: list[ContentBlock] = []
    for block in result.content:
        if isinstance(block, TextContent):
            try:
                parsed = json.loads(block.text)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict | list):
                changed = fields(parsed)
                if changed != parsed:
                    block = block.model_copy(update={"text": json.dumps(changed)})
        content.append(block)
    update: dict[str, Any] = {"content": content}
    if result.has_structured_content:
        update["structured_content"] = fields(result.structured_content)
    return result.model_copy(update=update), saved
