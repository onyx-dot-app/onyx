"""File content in the arguments and results of MCP tools. The model gives
and gets file references, and the API server moves the bytes, so the model
never reads or writes base64.

A field carries file content when its JSON Schema node is a string with
`format: byte` or `contentEncoding: base64`, or when the integration catalog
names it (`McpToolFileFields`). The model sees such an argument as a file
reference: the ID of a file of the chat, or the path of a file in the chat's
VM. A call reads each reference and sends its content as base64. The file
content of a result becomes a tool output file of the chat in
`results.py:result_view`, like the image, audio and blob blocks: the model
gets a reference with the file ID, and the file joins the call's files, which
the chat keeps and copies into the VM's attachments/tools/."""

import base64
import copy
import posixpath
from collections import deque
from collections.abc import Callable, Iterable
from io import BytesIO
from typing import Any, NamedTuple
from uuid import UUID

from PIL import Image
from sqlalchemy.orm import Session

from onyx.chat.files import chat_session_stored_file_ids
from onyx.db.access import is_chat_output_file_of_session
from onyx.db.chat import get_chat_session_by_id
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.file_record import get_filerecord_by_file_id_optional
from onyx.db.models import FileRecord
from onyx.db.user_file import get_file_id_by_user_file_id
from onyx.file_store.file_store import get_default_file_store
from onyx.file_store.utils import save_chat_output_file
from onyx.llm.cancellation import CancellationSignal
from onyx.server.features.sandbox.harness_base import (
    HarnessSandboxError,
    SandboxFileNotFoundError,
    SandboxFileTooLargeError,
    SandboxPathError,
)
from onyx.tools.tool_implementations.mcp.models import SavedFile
from onyx.utils.json_pointer import ref_tokens, resolve_ref
from onyx.utils.logger import setup_logger

logger = setup_logger()

# For the files of one call's arguments together, and for each file of its
# result. Gmail allows 25 MB of attachments in one message.
MCP_FILE_MAX_BYTES = 25 << 20

FieldPath = tuple[str, ...]
# The path step into the items of an array.
_ITEMS = "[]"
_COMBINATORS = ("anyOf", "oneOf", "allOf")
_DEFINITION_KEYS = ("$defs", "definitions")
# A recursive schema ends here.
_MAX_SCHEMA_DEPTH = 32
# The search for file fields stops after this many schema nodes, as
# definitions that refer to each other can expand without end.
_MAX_SCHEMA_NODES = 10_000
# A longer reference is not a file ID: it is not looked up.
_MAX_FILE_ID_CHARS = 256
_SHOWN_REFERENCE_CHARS = 120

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


# The keywords that mark a string as file content.
_FILE_MARKERS = {"format": "byte", "contentEncoding": "base64"}


def _is_file_content(node: dict[str, Any]) -> bool:
    node_type = node.get("type", "string")
    return (
        node_type == "string" or (isinstance(node_type, list) and "string" in node_type)
    ) and any(node.get(key) == value for key, value in _FILE_MARKERS.items())


def file_field_paths(schema: dict[str, Any] | None) -> set[FieldPath]:
    """The paths of the fields that the schema marks as file content."""
    if not schema:
        return set()
    found: set[FieldPath] = set()
    # Breadth first, so that the node limit cuts only the deepest paths.
    pending: deque[tuple[Any, FieldPath, frozenset[str]]] = deque(
        [(schema, (), frozenset())]
    )
    visits = 0
    while pending:
        node, path, refs = pending.popleft()
        visits += 1
        if visits > _MAX_SCHEMA_NODES:
            logger.warning(
                "mcp_file_field_search_truncated nodes=%d", _MAX_SCHEMA_NODES
            )
            break
        if not isinstance(node, dict) or len(path) > _MAX_SCHEMA_DEPTH:
            continue
        ref = node.get("$ref")
        if isinstance(ref, str):
            target = resolve_ref(schema, node)
            if ref not in refs and isinstance(target, dict) and target is not node:
                # Keywords next to a $ref, such as contentEncoding, apply too.
                siblings = {k: v for k, v in node.items() if k != "$ref"}
                pending.append(({**target, **siblings}, path, refs | {ref}))
            continue
        if _is_file_content(node):
            found.add(path)
            continue
        for key in _COMBINATORS:
            for branch in node.get(key) or []:
                pending.append((branch, path, refs))
        properties = node.get("properties")
        if isinstance(properties, dict):
            for name, child in properties.items():
                pending.append((child, (*path, name), refs))
        if "items" in node:
            pending.append((node["items"], (*path, _ITEMS), refs))
    return found


def _resolved(schema: dict[str, Any], node: dict[str, Any]) -> dict[str, Any] | None:
    """The node with each `$ref` of a chain copied in, and the keywords next
    to it kept. None for a reference that does not resolve."""
    refs: set[str] = set()
    while isinstance(node.get("$ref"), str) and node["$ref"] not in refs:
        refs.add(node["$ref"])
        target = resolve_ref(schema, node)
        if target is node or not isinstance(target, dict):
            return None
        node = {**target, **{k: v for k, v in node.items() if k != "$ref"}}
    return node


def _file_reference_node(
    schema: dict[str, Any], node: dict[str, Any], replacement: dict[str, Any]
) -> dict[str, Any]:
    """The node of a file field with `replacement` in place of its content.
    In an `anyOf` or `oneOf`, the branches that take a string become one
    replacement branch, first, as `fill_file_arguments` reads every string
    as a file reference; the other branches, such as null, stay."""

    def other_types(branch: Any) -> list[Any] | None:
        """None for a branch that takes no string; else the branches of its
        other types, which stay."""
        found = _resolved(schema, branch) if isinstance(branch, dict) else None
        if found is None:
            return None
        branch_type = found.get("type")
        if isinstance(branch_type, list) and "string" in branch_type:
            return [{"type": other} for other in branch_type if other != "string"]
        return [] if _is_file_content(found) or branch_type == "string" else None

    node_type = node.get("type")
    # A field that cannot hold a string, such as the integer branch of a
    # union above it, keeps its schema.
    if (isinstance(node_type, str) and node_type != "string") or (
        isinstance(node_type, list) and "string" not in node_type
    ):
        return node
    # The field's description is about the content; the reference has its own.
    changed = {
        key: value
        for key, value in node.items()
        if key not in _FILE_MARKERS and key not in ("type", "description")
    }
    if isinstance(node_type, list) and len(node_type) > 1:
        return {
            **changed,
            "anyOf": [
                replacement,
                *({"type": other} for other in node_type if other != "string"),
            ],
        }
    replaced = False
    for key in ("anyOf", "oneOf"):
        if isinstance(node.get(key), list):
            kept: list[Any] = []
            here = False
            for branch in node[key]:
                others = other_types(branch)
                kept.extend([branch] if others is None else others)
                here = here or others is not None
            changed[key] = [replacement, *kept] if here else kept
            replaced = replaced or here
    return changed if replaced else replacement


class _SchemaTooLarge(Exception):
    pass


def replace_file_fields(
    schema: dict[str, Any], paths: Iterable[FieldPath], replacement: dict[str, Any]
) -> tuple[dict[str, Any], set[FieldPath]]:
    """A copy of the schema with `replacement` at each path, and the paths.
    A `$ref` on a path is copied in place, so the other users of its
    definition keep it; a node with nothing to replace stays as it is. A
    rewrite that needs more than `_MAX_SCHEMA_NODES` nodes, or goes deeper
    than `_MAX_SCHEMA_DEPTH`, gives the schema unchanged and no paths, so the
    schema and the file fields agree."""
    visits = 0

    def at(node: Any, path: FieldPath, depth: int) -> Any:
        nonlocal visits
        visits += 1
        if visits > _MAX_SCHEMA_NODES or depth > _MAX_SCHEMA_DEPTH:
            raise _SchemaTooLarge
        if not isinstance(node, dict):
            return node
        found = _resolved(schema, node)
        if found is None:
            return node
        if not path:
            return _file_reference_node(schema, found, replacement)
        changed = dict(found)
        for key in _COMBINATORS:
            if isinstance(found.get(key), list):
                changed[key] = [at(branch, path, depth + 1) for branch in found[key]]
        head, rest = path[0], path[1:]
        if head == _ITEMS and "items" in found:
            changed["items"] = at(found["items"], rest, depth + 1)
        elif isinstance(found.get("properties"), dict) and head in found["properties"]:
            changed["properties"] = {
                **found["properties"],
                head: at(found["properties"][head], rest, depth + 1),
            }
        # A child with nothing to replace is the same object, so an untouched
        # node keeps its $ref.
        return node if changed == found else changed

    paths = set(paths)
    if not paths:
        return schema, paths
    result = schema
    try:
        for path in paths:
            result = at(result, path, 0)
    except _SchemaTooLarge:
        logger.warning("mcp_file_field_rewrite_too_large nodes=%d", _MAX_SCHEMA_NODES)
        return schema, set()
    result = copy.deepcopy(result)
    # A definition that only the replaced nodes used would still show the
    # model the content field.
    for key in _DEFINITION_KEYS:
        definitions = result.get(key)
        if not isinstance(definitions, dict):
            continue
        used: set[str] = set()
        pending: list[Any] = [{k: v for k, v in result.items() if k != key}]
        while pending:
            node = pending.pop()
            if isinstance(node, list):
                pending.extend(node)
                continue
            if not isinstance(node, dict):
                continue
            pending.extend(node.values())
            ref = node.get("$ref")
            tokens = ref_tokens(ref) if isinstance(ref, str) else None
            if (
                tokens
                and len(tokens) > 1
                and tokens[0] == key
                and tokens[1] in definitions
                and tokens[1] not in used
            ):
                used.add(tokens[1])
                pending.append(definitions[tokens[1]])
        result[key] = {
            name: value for name, value in definitions.items() if name in used
        }
    return result, paths


def map_field(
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
            return [map_field(item, rest, change) for item in value]
        return value
    if isinstance(value, dict) and head in value:
        return {**value, head: map_field(value[head], rest, change, value)}
    return value


def _shown(reference: str) -> str:
    if len(reference) <= _SHOWN_REFERENCE_CHARS:
        return reference
    return reference[: _SHOWN_REFERENCE_CHARS - 1] + "…"


def chat_file_record(
    reference: str, chat_session_id: UUID, db_session: Session
) -> FileRecord | None:
    """The record of a file of the chat: a tool output file with the chat's
    session stamp, a file that the chat published, or a file of
    `chat_session_stored_file_ids`. None for any other reference."""
    try:
        chat_session = get_chat_session_by_id(
            chat_session_id, user_id=None, db_session=db_session
        )
    except ValueError as e:
        raise FileReferenceError(
            "This chat is deleted, so Onyx cannot read its files."
        ) from e
    if len(reference) > _MAX_FILE_ID_CHARS:
        return None
    stored_id = get_file_id_by_user_file_id(reference, db_session) or reference
    return (
        get_filerecord_by_file_id_optional(stored_id, db_session)
        if is_chat_output_file_of_session(db_session, stored_id, chat_session.id)
        or stored_id
        in chat_session_stored_file_ids(
            chat_session, db_session, attachments_only=False
        )
        else None
    )


def _read_stored_file(
    stored_id: str, size: int | None, max_bytes: int, over_limit: str
) -> bytes:
    """The content of a stored file. `size` is the size that its record
    gives, None when the record has none. A file over `max_bytes` raises
    with `over_limit`."""
    store = get_default_file_store()
    if size is None:
        size = store.get_file_size(stored_id)
    if size is not None and size > max_bytes:
        raise FileReferenceError(over_limit)
    # A file of unknown size goes to a temporary file, not to memory.
    with store.read_file(stored_id, mode="b", use_tempfile=size is None) as stream:
        content = stream.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise FileReferenceError(over_limit)
    return content


def _read_chat_file(
    reference: str, chat_session_id: UUID, max_bytes: int
) -> bytes | None:
    """The content of a file of the chat (`chat_file_record`), or None."""
    with get_session_with_current_tenant() as db_session:
        record = chat_file_record(reference, chat_session_id, db_session)
        if record is None:
            return None
        stored_id, size = record.file_id, record.file_size
    return _read_stored_file(stored_id, size, max_bytes, _OVER_LIMIT)


def _read_vm_file(
    reference: str,
    max_bytes: int,
    sandbox_read_file: Callable[[str, int], bytes],
    over_limit: str,
) -> bytes | None:
    """The content of a file in the chat's VM; None when no file is at the
    path. A file over `max_bytes` raises with `over_limit`."""
    try:
        return sandbox_read_file(reference, max_bytes)
    except SandboxFileTooLargeError as e:
        raise FileReferenceError(over_limit) from e
    except (SandboxFileNotFoundError, SandboxPathError):
        return None
    except HarnessSandboxError as e:
        raise FileReferenceError(
            f"Onyx could not read {_shown(reference)!r} in the VM: {e}"
        ) from e


def _no_file(reference: str, has_vm: bool) -> FileReferenceError:
    where = "this chat or the VM" if has_vm else "this chat"
    return FileReferenceError(
        f"No file of {where} has the reference {_shown(reference)!r}. Give the "
        "ID of a file of this chat, or the path of a file in the VM."
    )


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
    if content is None and sandbox_read_file is not None:
        content = _read_vm_file(reference, max_bytes, sandbox_read_file, _OVER_LIMIT)
    if content is None:
        raise _no_file(reference, sandbox_read_file is not None)
    return content


class ImageFile(NamedTuple):
    """An image that is a chat file."""

    file_id: str
    # Onyx saved it from the VM as a chat file.
    saved_from_vm: bool


# Reads the image that a reference names, for one chat and size limit: a
# partial of image_file. Takes the reference, the chat's VM reader (None
# without a VM) and the call's cancellation.
ImageResolver = Callable[
    [str, Callable[[str, int], bytes] | None, CancellationSignal], ImageFile
]


def image_file(
    chat_session_id: UUID,
    max_bytes: int,
    reference: str,
    sandbox_read_file: Callable[[str, int], bytes] | None,
    cancellation: CancellationSignal,
) -> ImageFile:
    """The image that `reference` names: a file of the chat, or an image file
    in the chat's VM, which Onyx saves as a chat file. A reference with a `/`
    is a VM path. Raises FileReferenceError for a missing file, a file that is
    not an image, and a file over `max_bytes`, which no model gets. Stops with
    `cancellation` before it saves."""
    over_limit = (
        f"{_shown(reference)!r} is larger than {max_bytes >> 20} MB, the largest "
        "image that Onyx shows."
    )
    chat_file_id: str | None = None
    chat_file_size: int | None = None
    if "/" not in reference:
        with get_session_with_current_tenant() as db_session:
            record = chat_file_record(reference, chat_session_id, db_session)
            if record is not None:
                if not record.file_type.startswith("image/"):
                    raise FileReferenceError(
                        f"{_shown(reference)!r} is a {record.file_type} file, "
                        "not an image."
                    )
                chat_file_id, chat_file_size = record.file_id, record.file_size
    if chat_file_id is not None:
        content: bytes | None = _read_stored_file(
            chat_file_id, chat_file_size, max_bytes, over_limit
        )
    elif sandbox_read_file is None:
        raise FileReferenceError(
            f"No file of this chat has the reference {_shown(reference)!r}, "
            "and this chat has no VM to read a path in."
        )
    else:
        content = _read_vm_file(reference, max_bytes, sandbox_read_file, over_limit)
        if content is None:
            raise _no_file(reference, has_vm=True)
    # PIL decodes the images that the model gets (chat/tool_images.py), also
    # formats that it converts, such as BMP and TIFF. A stored MIME type such
    # as image/svg+xml can name a format that PIL does not read.
    try:
        with Image.open(BytesIO(content)) as opened:
            opened.load()
            mime_type = Image.MIME.get(opened.format or "", "")
    except Exception:
        mime_type = ""
    if not mime_type.startswith("image/"):
        raise FileReferenceError(f"{_shown(reference)!r} is not an image file.")
    if chat_file_id is not None:
        return ImageFile(file_id=chat_file_id, saved_from_vm=False)
    cancellation.check()
    return ImageFile(
        file_id=save_chat_output_file(
            content,
            display_name=posixpath.basename(reference),
            file_type=mime_type,
            chat_session_id=chat_session_id,
        ),
        saved_from_vm=True,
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
        # A field can also allow null or another type than a file.
        if not isinstance(reference, str):
            return reference
        if not reference.strip():
            raise FileReferenceError(
                "A file field needs a file reference: the ID of a file of this "
                "chat, or the path of a file in the VM."
            )
        content = read(reference.strip(), left)
        left -= len(content)
        return base64.b64encode(content).decode("ascii")

    for path in paths:
        arguments = map_field(arguments, path, fill)
    return arguments
