"""One typed contract for an MCP ``tools/call`` result: what the model reads,
what a code mode program gets, what the chat saves and what it renders."""

import base64
import binascii
import json
import posixpath
from collections.abc import Iterator
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from functools import cache
from itertools import islice
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

from jsonschema import FormatChecker
from jsonschema.exceptions import SchemaError, ValidationError
from jsonschema.protocols import Validator
from jsonschema.validators import extend, validator_for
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
from referencing import Registry
from referencing.exceptions import Unresolvable

from onyx.file_store.serving import ATTACHMENT_MEDIA_TYPE, ensure_filename_extension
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
# Validation work is bounded by the size of the schema and of the value.
MAX_VALIDATED_SCHEMA_CHARS = 200_000
MAX_VALIDATED_VALUE_CHARS = 2_000_000
_MAX_SCHEMA_ERROR_CHARS = 500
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


def base64_size(data: str) -> int:
    """The decoded size of base64 ``data``; padding decodes to nothing.
    Valid base64 has at most two padding characters, so a string of "="
    does not count as small."""
    return len(data) * 3 // 4 - min(2, len(data) - len(data.rstrip("=")))


def mcp_file_name(uri: str | None, mime_type: str, fallback: str) -> str:
    """The last path segment of the URI, or ``fallback``, with an extension
    for the type. Untyped bytes get ``.bin``, so the file is not nameless."""
    parsed = urlparse(uri or "")
    base = posixpath.basename(parsed.path.rstrip("/")) or parsed.netloc
    name = ensure_filename_extension(base or fallback, mime_type)
    if mime_type == ATTACHMENT_MEDIA_TYPE and not posixpath.splitext(name)[1]:
        return f"{name}.bin"
    return name


def _file_name(tool_name: str, index: int, uri: str | None, mime_type: str) -> str:
    return mcp_file_name(uri, mime_type, f"{tool_name}-{index + 1}")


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
    size = base64_size(data)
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
    """The CallToolResult that code mode programs get, without media bytes
    (a program cannot show media to the model) and without `_meta`, which is
    for clients, not for the model. A null ``structuredContent`` stays, and
    one that the server did not send stays out."""
    content: list[JsonValue] = []
    for block in result.content:
        exclude: set[str] | dict[str, bool | set[str]] = (
            {"data", "meta"}
            if isinstance(block, ImageContent | AudioContent)
            else {"meta": True, "resource": {"blob", "meta"}}
            if isinstance(block, EmbeddedResource)
            else {"meta"}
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
            # resultType only tells a 2026-07-28 client that the call completed.
            exclude={"content", "structured_content", "result_type", "meta"},
        ),
        "content": content,
    }
    if result.has_structured_content:
        program["structuredContent"] = result.structured_content
    return program


def _multiple_of(
    validator: Validator, divisor: Any, instance: Any, _schema: Any
) -> Iterator[ValidationError]:
    """``multipleOf`` in decimal arithmetic: as floats, 0.29 is not a
    multiple of 0.01."""
    if not validator.is_type(instance, "number") or isinstance(instance, bool):
        return
    try:
        # Fractions are exact; a Decimal quotient rounds at 28 digits.
        multiple = (
            Fraction(Decimal(str(instance))) % Fraction(Decimal(str(divisor))) == 0
        )
    except (InvalidOperation, ValueError, ArithmeticError):
        multiple = False
    if not multiple:
        yield ValidationError(f"{instance!r} is not a multiple of {divisor}")


# JSON Schema keywords whose value is a subschema, a list of subschemas, or a
# map from names to subschemas. A walk that visits only these never reads a
# property name as a keyword.
_SUBSCHEMA_KEYWORDS = frozenset(
    {
        "additionalItems",
        "additionalProperties",
        "contains",
        "else",
        "if",
        "items",
        "not",
        "propertyNames",
        "then",
        "unevaluatedItems",
        "unevaluatedProperties",
    }
)
_SUBSCHEMA_LIST_KEYWORDS = frozenset({"allOf", "anyOf", "oneOf", "prefixItems"})
_SUBSCHEMA_MAP_KEYWORDS = frozenset(
    {
        "$defs",
        "definitions",
        "dependencies",
        "dependentSchemas",
        "patternProperties",
        "properties",
    }
)


def subschemas(schema: Any) -> Iterator[Any]:
    """The schema's direct subschemas, by keyword position."""
    if not isinstance(schema, dict):
        return
    for keyword, value in schema.items():
        if keyword in _SUBSCHEMA_KEYWORDS:
            # ``items`` can also be a list of subschemas in older drafts.
            yield from value if isinstance(value, list) else [value]
        elif keyword in _SUBSCHEMA_LIST_KEYWORDS and isinstance(value, list):
            yield from value
        elif keyword in _SUBSCHEMA_MAP_KEYWORDS and isinstance(value, dict):
            yield from value.values()


def uses_keywords(schema: Any, keywords: frozenset[str]) -> bool:
    """Whether the schema or one of its subschemas uses one of the keywords.
    A property named like a keyword is a name, not a use. Raises
    RecursionError for a schema nested too deeply."""
    return isinstance(schema, dict) and (
        any(keyword in schema for keyword in keywords)
        or any(uses_keywords(child, keywords) for child in subschemas(schema))
    )


REGEX_KEYWORDS = frozenset({"pattern", "patternProperties"})


def uses_regex(schema: Any) -> bool:
    """Whether any object anywhere in the schema document has a string
    ``pattern`` or an object ``patternProperties``. The scan covers every
    place, not only keyword positions, because a local ``$ref`` can point
    anywhere in the document. A property named ``pattern`` has an object
    value, so it is not a regex; one named ``patternProperties`` counts,
    which only skips a check. Raises RecursionError for a document nested
    too deeply."""
    if isinstance(schema, dict):
        return (
            isinstance(schema.get("pattern"), str)
            or isinstance(schema.get("patternProperties"), dict)
            or any(uses_regex(value) for value in schema.values())
        )
    if isinstance(schema, list):
        return any(uses_regex(item) for item in schema)
    return False


def without_keywords(schema: Any, keywords: frozenset[str]) -> Any:
    """The schema without the keywords, in the schema and its subschemas. A
    property named like a keyword stays."""
    if not isinstance(schema, dict):
        return schema
    stripped: dict[str, Any] = {}
    for keyword, value in schema.items():
        if keyword in keywords:
            continue
        if keyword in _SUBSCHEMA_KEYWORDS:
            stripped[keyword] = (
                [without_keywords(item, keywords) for item in value]
                if isinstance(value, list)
                else without_keywords(value, keywords)
            )
        elif keyword in _SUBSCHEMA_LIST_KEYWORDS and isinstance(value, list):
            stripped[keyword] = [without_keywords(item, keywords) for item in value]
        elif keyword in _SUBSCHEMA_MAP_KEYWORDS and isinstance(value, dict):
            stripped[keyword] = {
                name: without_keywords(item, keywords) for name, item in value.items()
            }
        else:
            stripped[keyword] = value
    return stripped


def without_regex_keywords(schema: Any) -> Any:
    """The schema without ``pattern`` and ``patternProperties``, for a check
    whose schema has no ``not``, ``if`` or ``allOf`` over them, so that a
    skipped keyword cannot change another result. Onyx does not run a
    server's regular expressions; the server checks them."""
    return without_keywords(schema, REGEX_KEYWORDS)


@cache
def _decimal_validator(base: type[Validator]) -> type[Validator]:
    """``base`` with ``multipleOf`` in decimal arithmetic. No format checker
    is passed, so ``format`` stays an annotation."""
    return extend(base, {"multipleOf": _multiple_of})


class SchemaUnchecked(ValueError):
    """Onyx does not check values against this schema: it is above the size
    bound, uses a regular expression, is invalid, or refers outside itself."""


def checked_validator(
    schema: dict[str, Any], *, format_checker: FormatChecker | None = None
) -> Validator:
    """A validator for a server's schema. A ``$ref`` resolves only inside
    the schema: there is no network fetch. Raises SchemaUnchecked for a
    schema above the size bound, one that uses a regular expression, or an
    invalid one."""
    if len(json.dumps(schema)) > MAX_VALIDATED_SCHEMA_CHARS:
        raise SchemaUnchecked("the schema is above the size bound")
    # Python's re has no time limit, so a pattern such as (a+)+$ could block
    # the call. Skipping only the pattern keywords would be wrong too: a
    # skipped pattern passes, which changes the result of oneOf, not and if.
    try:
        regex = uses_regex(schema)
    except RecursionError:
        regex = True
    if regex:
        raise SchemaUnchecked("the schema uses a regular expression")
    if not isinstance(schema.get("$schema", ""), str):
        raise SchemaUnchecked("$schema is not a string")
    try:
        validator_class = validator_for(schema)
        validator_class.check_schema(schema)
        return _decimal_validator(validator_class)(
            schema, registry=Registry(), format_checker=format_checker
        )
    # A self-referencing schema recurses; a bad "$schema" is a TypeError.
    except (SchemaError, RecursionError, TypeError) as problem:
        raise SchemaUnchecked(str(problem)) from problem


def schema_errors(
    validator: Validator, value: Any, *, limit: int
) -> list[ValidationError]:
    """The value's first ``limit`` errors against the validator's schema.
    The errors are made lazily, so a schema whose errors multiply stops at
    the limit. Raises SchemaUnchecked for a ``$ref`` that does not resolve
    inside the schema, or for a value above the size bound."""
    if len(json.dumps(value)) > MAX_VALIDATED_VALUE_CHARS:
        raise SchemaUnchecked("the value is above the size bound")
    try:
        return list(islice(validator.iter_errors(value), limit))
    except (Unresolvable, RecursionError, TypeError) as problem:
        raise SchemaUnchecked(str(problem)) from problem


def output_schema_error(
    result: MCPCallResult, output_schema: dict[str, Any] | None
) -> str | None:
    """Why the result does not match the tool's saved output schema, or None.
    A schema that Onyx does not check (``checked_validator``) gives None."""
    if output_schema is None or result.is_error:
        return None
    if not result.has_structured_content:
        return "The tool declares an output schema but returned no structured content."
    try:
        errors = schema_errors(
            checked_validator(output_schema), result.structured_content, limit=1
        )
    except SchemaUnchecked as problem:
        logger.info("MCP output schema check skipped: %s", problem)
        return None
    if not errors:
        return None
    error = errors[0]
    location = "/".join(str(part) for part in error.absolute_path) or "(root)"
    return (
        "The structured content does not match the tool's output schema at "
        f"{location}: {error.message}"
    )[:_MAX_SCHEMA_ERROR_CHARS]
