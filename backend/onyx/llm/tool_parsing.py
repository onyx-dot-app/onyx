"""Shared argument decoding and optional text-call compatibility parsing."""

import json
import re
import uuid
from collections.abc import Collection, Iterator, Sequence
from html import unescape
from typing import Any

from pydantic import ValidationError

from onyx.llm.models import ToolCall, ToolDefinition
from onyx.utils.logger import setup_logger
from onyx.utils.postgres_sanitization import sanitize_string
from onyx.utils.text_processing import iter_json_objects_with_spans

logger = setup_logger()

_XML_INVOKE_OPEN_RE = re.compile(r"<invoke\b", re.IGNORECASE)
_XML_INVOKE_CLOSE_RE = re.compile(r"</invoke>", re.IGNORECASE)
_XML_PARAMETER_OPEN_RE = re.compile(r"<parameter\b", re.IGNORECASE)
_XML_PARAMETER_CLOSE_RE = re.compile(r"</parameter>", re.IGNORECASE)


_FUNCTION_CALLS_OPEN_MARKER = "<function_calls"
_FUNCTION_CALLS_OPEN_RE = re.compile(
    r"<function_calls(?=[> \t\n\r]|\Z)", re.IGNORECASE | re.ASCII
)
_FUNCTION_CALLS_CLOSE_RE = re.compile(r"</function_calls>", re.IGNORECASE | re.ASCII)
_SPACES = " \t"

_CODE_FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})(.*)$", re.MULTILINE)
_NAMED_TOOL_CALL_RE = re.compile(
    r"^[ \t]*\[Tool Call\][ \t]+name=(?P<name>\S+)(?:[ \t]+id=\S+)?[ \t]+args=\s*",
    re.IGNORECASE | re.MULTILINE,
)


class XmlToolCallContentFilter:
    """Streaming filter that strips XML-style tool call payload blocks from text.

    Text that could be the start of a split "<function_calls" marker is held
    back until the next chunk (or flush) decides it. Text from the first block
    on is held until flush, because only the caller knows if a block holds a
    call.
    """

    def __init__(self) -> None:
        self._pending = ""
        # Raw text from the first block on; None until a block opens.
        self._held_raw: list[str] | None = None
        self._held_visible: list[str] = []
        self._inside_block = False
        # Empty until text is emitted.
        self._last_emitted_char = ""
        # Set after a removed block so spaces after it do not double up with
        # spaces emitted before it. Line breaks are always kept.
        self._drop_spaces = False

    def process(self, content: str) -> str:
        if self._held_raw is not None:
            self._held_raw.append(content)
        self._pending += content
        output_parts: list[str] = []
        emitted = ""
        while True:
            if self._inside_block:
                close = _FUNCTION_CALLS_CLOSE_RE.search(self._pending)
                if close is None:
                    break
                self._pending = self._pending[close.end() :]
                self._inside_block = False
                self._drop_spaces = self._last_emitted_char in ("", *_SPACES)

            if self._drop_spaces:
                self._pending = self._pending.lstrip(_SPACES)
                if not self._pending:
                    break
                self._drop_spaces = False

            open_match = _FUNCTION_CALLS_OPEN_RE.search(self._pending)
            if open_match is not None:
                cut = open_match.start()
            else:
                # A possible marker prefix can only start at the last "<".
                cut = self._pending.rfind("<")
                if cut == -1 or not _FUNCTION_CALLS_OPEN_MARKER.startswith(
                    self._pending[cut:].lower()
                ):
                    cut = len(self._pending)

            if cut > 0:
                output_parts.append(self._pending[:cut])
                self._last_emitted_char = self._pending[cut - 1]

            if open_match is None:
                self._pending = self._pending[cut:]
                break
            if self._held_raw is None:
                self._held_raw = [self._pending[cut:]]
                emitted = "".join(output_parts)
                output_parts = []
            self._pending = self._pending[open_match.end() :]
            self._inside_block = True

        if self._held_raw is None:
            return "".join(output_parts)
        self._held_visible.extend(output_parts)
        return emitted

    def flush(self, keep_blocks: bool = False) -> str:
        """Return the held text, with blocks removed unless `keep_blocks`."""
        if keep_blocks and self._held_raw is not None:
            remaining = "".join(self._held_raw)
        else:
            # An incomplete block at stream end is dropped.
            remaining = "".join(self._held_visible) + (
                "" if self._inside_block else self._pending
            )
        self._pending = ""
        self._held_raw = None
        self._held_visible = []
        self._inside_block = False
        self._drop_spaces = False
        return remaining


def looks_like_xml_tool_call_payload(text: str | None) -> bool:
    """Detect XML-style marshaled tool calls emitted as plain text.

    Intentionally does NOT require a <parameter> tag: zero-argument invocations
    (e.g. <function_calls><invoke name="get_time"></invoke></function_calls>) are
    valid tool calls that _extract_xml_tool_calls_from_response_text can parse, so
    requiring <parameter> would both miss them in fallback extraction and let the
    empty-answer recovery leak the raw markup as an answer.
    """
    if not text:
        return False
    lowered = text.lower()
    return "<function_calls" in lowered and "<invoke" in lowered


def _without_fenced_named_calls(text: str) -> str:
    """Keep examples out of both named recovery and argument inference."""
    if "```" not in text and "~~~" not in text:
        return text

    parts: list[str] = []
    pos = 0
    fences = _CODE_FENCE_RE.finditer(text)
    for opening in fences:
        marker = opening.group(1)
        end = len(text)
        for closing in fences:
            if closing.group(1).startswith(marker) and not closing.group(2).strip():
                end = closing.end()
                break
        if _NAMED_TOOL_CALL_RE.search(text, opening.start(), end):
            parts.append(text[pos : opening.start()])
            pos = end
    parts.append(text[pos:])
    return "\n".join(parts)


def looks_like_named_tool_call_payload(text: str | None) -> bool:
    """Detect a textual tool call in the format Onyx writes into prompts."""
    return bool(text and _NAMED_TOOL_CALL_RE.search(_without_fenced_named_calls(text)))


def extract_tool_calls_from_response_text(
    response_text: str | None,
    tool_definitions: Sequence[ToolDefinition],
    *,
    implicit_tool_names: Collection[str] | None = None,
) -> list[ToolCall]:
    """Extract tool calls from LLM response text by matching JSON against tool definitions.

    This is a fallback mechanism for when the LLM was expected to return tool calls
    but didn't use the proper tool call format. It searches for tool calls embedded
    in response text (named ``[Tool Call]`` lines first, then JSON, then XML-like
    invoke blocks) that match available tool definitions.

    Args:
        response_text: The LLM's text response to search for tool calls
        tool_definitions: List of tool definitions to match against
        implicit_tool_names: Candidates for unnamed arguments; explicit names stay intact.

    Returns:
        List of canonical ToolCall objects for matched tools
    """
    if not response_text or not tool_definitions:
        return []

    tool_name_to_def = {tool.name: tool for tool in tool_definitions}

    calls: list[ToolCall] = []
    pos = 0
    decoder = json.JSONDecoder()
    response_text = _without_fenced_named_calls(response_text)
    matches = list(_NAMED_TOOL_CALL_RE.finditer(response_text))
    for index, match in enumerate(matches):
        if match.start() > pos:
            calls.extend(
                _extract_json_or_xml_calls(
                    response_text[pos : match.start()], tool_name_to_def, ()
                )
            )
        end = (
            matches[index + 1].start()
            if index + 1 < len(matches)
            else len(response_text)
        )
        try:
            arguments, consumed = decoder.raw_decode(response_text[match.end() : end])
            pos = match.end() + consumed
        except (ValueError, RecursionError):
            newline = response_text.find("\n", match.start())
            pos = len(response_text) if newline == -1 else newline + 1
            continue
        name = match.group("name")
        if name in tool_name_to_def and isinstance(arguments, dict):
            try:
                calls.append(
                    ToolCall(
                        id=f"extracted_{uuid.uuid4().hex[:8]}",
                        name=name,
                        arguments=arguments,
                    )
                )
            except ValidationError:
                continue

    if pos < len(response_text):
        calls.extend(
            _extract_json_or_xml_calls(
                response_text[pos:],
                tool_name_to_def,
                () if pos else implicit_tool_names,
            )
        )
    return calls


def _extract_json_or_xml_calls(
    response_text: str,
    tool_name_to_def: dict[str, ToolDefinition],
    implicit_tool_names: Collection[str] | None,
) -> list[ToolCall]:
    matched_tool_calls: list[tuple[str, dict[str, Any]]] = []
    matched_end = -1
    for start, end, json_obj in iter_json_objects_with_spans(response_text):
        # The matched call owns its nested objects; separate calls retain identity.
        if start < matched_end:
            continue
        matched_tool_call = _try_match_json_to_tool(
            json_obj, tool_name_to_def, implicit_tool_names=implicit_tool_names
        )
        if not matched_tool_call:
            continue

        matched_tool_calls.append(matched_tool_call)
        matched_end = end

    # Some providers/models emit XML-style function calls instead of JSON objects.
    # Keep this as a fallback behind JSON extraction to preserve current behavior.
    if not matched_tool_calls:
        matched_tool_calls = _extract_xml_tool_calls_from_response_text(
            response_text=response_text,
            tool_name_to_def=tool_name_to_def,
        )

    return [
        ToolCall(id=f"extracted_{uuid.uuid4().hex[:8]}", name=name, arguments=args)
        for name, args in matched_tool_calls
    ]


def _extract_xml_tool_calls_from_response_text(
    response_text: str,
    tool_name_to_def: dict[str, ToolDefinition],
) -> list[tuple[str, dict[str, Any]]]:
    """Extract XML-style tool calls from response text.

    Supports formats such as:
    <function_calls>
      <invoke name="internal_search">
        <parameter name="queries" string="false">["foo"]</parameter>
      </invoke>
    </function_calls>
    """
    matched_tool_calls: list[tuple[str, dict[str, Any]]] = []

    for invoke_attrs, invoke_body in _iter_xml_blocks(
        response_text, _XML_INVOKE_OPEN_RE, _XML_INVOKE_CLOSE_RE
    ):
        tool_name = _extract_xml_attribute(invoke_attrs, "name")
        if not tool_name or tool_name not in tool_name_to_def:
            continue

        tool_args: dict[str, Any] = {}
        for parameter_attrs, parameter_value in _iter_xml_blocks(
            invoke_body, _XML_PARAMETER_OPEN_RE, _XML_PARAMETER_CLOSE_RE
        ):
            parameter_name = _extract_xml_attribute(parameter_attrs, "name")
            if not parameter_name:
                continue

            string_attr = _extract_xml_attribute(parameter_attrs, "string")
            tool_args[parameter_name] = _parse_xml_parameter_value(
                raw_value=parameter_value,
                string_attr=string_attr,
            )

        matched_tool_calls.append((tool_name, tool_args))

    return matched_tool_calls


def _iter_xml_blocks(
    text: str, open_re: re.Pattern[str], close_re: re.Pattern[str]
) -> Iterator[tuple[str, str]]:
    """Yield (attrs, body) for each `<tag attrs>body</tag>` in one linear pass.

    Matches `<tag\\b([^>]*)>(.*?)</tag>` with finditer semantics. The next '>'
    and close tag are cached, so unclosed tags do not rescan the text.
    """
    pos = 0
    next_gt = -1
    next_close: re.Match[str] | None = None
    while (open_match := open_re.search(text, pos)) is not None:
        if next_gt < open_match.end():
            next_gt = text.find(">", open_match.end())
            if next_gt == -1:
                return
        body_start = next_gt + 1
        if next_close is None or next_close.start() < body_start:
            next_close = close_re.search(text, body_start)
            if next_close is None:
                return
        yield text[open_match.end() : next_gt], text[body_start : next_close.start()]
        pos = next_close.end()


def _extract_xml_attribute(attrs: str, attr_name: str) -> str | None:
    """Extract a single XML-style attribute value from a tag attribute string."""
    attr_match = re.search(
        rf"""\b{re.escape(attr_name)}\s*=\s*(['"])(.*?)\1""",
        attrs,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if not attr_match:
        return None
    return sanitize_string(unescape(attr_match.group(2).strip()))


def _parse_xml_parameter_value(raw_value: str, string_attr: str | None) -> Any:
    """Parse a parameter value from XML-style tool call payloads."""
    value = sanitize_string(unescape(raw_value).strip())

    if string_attr and string_attr.lower() == "true":
        return value

    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def _resolve_tool_arguments(obj: dict[str, Any]) -> dict[str, Any] | None:
    """Extract and parse an arguments/parameters value from a tool-call-like object.

    Looks for "arguments" or "parameters" keys, handles JSON-string values,
    and returns a dict if successful, or None otherwise.
    """
    arguments = obj.get("arguments", obj.get("parameters", {}))
    if isinstance(arguments, str):
        arguments = sanitize_string(arguments)
        try:
            arguments = json.loads(arguments)
        except json.JSONDecodeError:
            arguments = {}
    if isinstance(arguments, dict):
        return arguments
    return None


def _try_match_json_to_tool(
    json_obj: dict[str, Any],
    tool_name_to_def: dict[str, ToolDefinition],
    *,
    implicit_tool_names: Collection[str] | None = None,
) -> tuple[str, dict[str, Any]] | None:
    """Try to match a JSON object to a tool definition.

    Supports several formats:
    1. Direct tool call format: {"name": "tool_name", "arguments": {...}}
    2. Function call format: {"function": {"name": "tool_name", "arguments": {...}}}
    3. Tool name as key: {"tool_name": {...arguments...}}
    4. Arguments matching a tool's parameter schema

    Args:
        json_obj: The JSON object to match
        tool_name_to_def: Map of tool names to their function definitions

    Returns:
        Tuple of (tool_name, tool_args) if matched, None otherwise
    """
    tool_name = json_obj.get("name")
    if isinstance(tool_name, str) and tool_name in tool_name_to_def:
        arguments = _resolve_tool_arguments(json_obj)
        if arguments is not None:
            return (tool_name, arguments)

    if "function" in json_obj and isinstance(json_obj["function"], dict):
        func_obj = json_obj["function"]
        tool_name = func_obj.get("name")
        if isinstance(tool_name, str) and tool_name in tool_name_to_def:
            arguments = _resolve_tool_arguments(func_obj)
            if arguments is not None:
                return (tool_name, arguments)

    for tool_name in tool_name_to_def:
        if tool_name in json_obj:
            arguments = json_obj[tool_name]
            if isinstance(arguments, dict):
                return (tool_name, arguments)

    # Format 4: Check if the JSON object matches a tool's parameter schema
    for tool_name, func_def in tool_name_to_def.items():
        if implicit_tool_names is not None and tool_name not in implicit_tool_names:
            continue
        params = func_def.parameters
        properties = params.get("properties", {})
        required = params.get("required", [])

        if not isinstance(properties, dict) or not isinstance(required, list):
            continue
        if not properties:
            continue

        # Check if all required parameters are present (empty required = all optional)
        if all(isinstance(req, str) and req in json_obj for req in required):
            matching_props = [prop for prop in properties if prop in json_obj]
            if matching_props:
                # Filter to only include known properties
                filtered_args = {k: v for k, v in json_obj.items() if k in properties}
                return (tool_name, filtered_args)

    return None
