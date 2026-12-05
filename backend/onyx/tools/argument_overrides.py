"""Tool argument overrides: arguments that an agent sets for a tool.

An override is a value template: literal text with ``{{header.<Name>}}``
placeholders, which take their values from headers of the chat request. The
model does not see an overridden argument, and its value replaces any value
that the model sends.
"""

import json
import re
from collections.abc import Mapping

from pydantic import JsonValue

# An HTTP header name is a token (RFC 9110).
_HEADER_PLACEHOLDER_RE = re.compile(
    r"\{\{\s*header\.([A-Za-z0-9!#$%&'*+.^_`|~-]+)\s*\}\}"
)
_ANY_PLACEHOLDER_RE = re.compile(r"\{\{.*?\}\}", re.DOTALL)
# JSON schema types whose value is JSON text, not the template's string.
_JSON_TYPES = frozenset({"integer", "number", "boolean", "array", "object"})
# How deep `$ref`, `anyOf`, `oneOf` and `allOf` are followed for the type.
_MAX_SCHEMA_DEPTH = 8


# Request headers that carry a credential of the user. No argument override
# and no tool hook reads them, so a tool never gets the user's session or key.
CREDENTIAL_HEADER_NAMES = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "x-onyx-authorization",
        "cookie",
        "set-cookie",
        "x-api-key",
        "x-captcha-token",
    }
)


def is_credential_header(name: str) -> bool:
    return name.strip().lower() in CREDENTIAL_HEADER_NAMES


def check_override_template(template: str) -> str:
    """Raise ValueError when the template has a placeholder that is not a
    header placeholder, or that reads a credential header."""
    for placeholder in _ANY_PLACEHOLDER_RE.findall(template):
        if not _HEADER_PLACEHOLDER_RE.fullmatch(placeholder):
            raise ValueError(
                f"Unsupported placeholder {placeholder!r}: use {{{{header.Name}}}}"
            )
    for name in sorted(template_header_names(template)):
        if is_credential_header(name):
            raise ValueError(f"The {name!r} header holds a credential: it is not read")
    return template


def template_header_names(template: str) -> set[str]:
    """The lowercase header names that the template reads."""
    return {name.lower() for name in _HEADER_PLACEHOLDER_RE.findall(template)}


def render_override_templates(
    templates: Mapping[str, str], headers: Mapping[str, str]
) -> tuple[dict[str, str], dict[str, str]]:
    """Render each template with ``headers``, keyed by lowercase name.
    Returns the rendered values, and for each argument whose header is
    missing, that header."""
    values: dict[str, str] = {}
    missing: dict[str, str] = {}
    for argument, template in templates.items():
        absent = sorted(
            name for name in template_header_names(template) if name not in headers
        )
        if absent:
            missing[argument] = absent[0]
            continue
        values[argument] = _HEADER_PLACEHOLDER_RE.sub(
            lambda match: headers[match.group(1).lower()], template
        )
    return values, missing


def inline_root_ref(parameters: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """The parameters schema with a root ``$ref`` to an object schema
    replaced by that schema's ``properties`` and ``required``, so that the
    top-level arguments are in the root ``properties``."""
    ref = parameters.get("$ref")
    if not isinstance(ref, str):
        return parameters
    target = _resolve_ref(ref, parameters)
    if not isinstance(target, dict):
        return parameters
    inlined = {key: value for key, value in parameters.items() if key != "$ref"}
    root_properties = parameters.get("properties")
    target_properties = target.get("properties")
    inlined["properties"] = {
        **(target_properties if isinstance(target_properties, dict) else {}),
        **(root_properties if isinstance(root_properties, dict) else {}),
    }
    required: list[JsonValue] = []
    for schema in (parameters, target):
        names = schema.get("required")
        if isinstance(names, list):
            required += [name for name in names if name not in required]
    if required:
        inlined["required"] = required
    return inlined


def strip_overridden_arguments(
    parameters: dict[str, JsonValue], names: set[str]
) -> dict[str, JsonValue]:
    """The parameters schema without the overridden top-level arguments."""
    if not names:
        return parameters
    parameters = inline_root_ref(parameters)
    properties = parameters.get("properties")
    if not isinstance(properties, dict):
        return parameters
    stripped = dict(parameters)
    stripped["properties"] = {
        name: schema for name, schema in properties.items() if name not in names
    }
    required = parameters.get("required")
    if isinstance(required, list):
        stripped["required"] = [name for name in required if name not in names]
    return stripped


def _resolve_ref(ref: str, root: JsonValue) -> JsonValue:
    """The schema that a local ``#/...`` reference names, or None."""
    if not ref.startswith("#/"):
        return None
    node = root
    for part in ref[2:].split("/"):
        key = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    return node


def _schema_types(schema: JsonValue, root: JsonValue, depth: int = 0) -> set[str]:
    """The JSON types that a schema allows, through local references and
    ``anyOf``, ``oneOf`` and ``allOf``."""
    if not isinstance(schema, dict) or depth > _MAX_SCHEMA_DEPTH:
        return set()
    types: set[str] = set()
    declared = schema.get("type")
    if isinstance(declared, str):
        types.add(declared)
    elif isinstance(declared, list):
        types.update(item for item in declared if isinstance(item, str))
    ref = schema.get("$ref")
    if isinstance(ref, str):
        types |= _schema_types(_resolve_ref(ref, root), root, depth + 1)
    for keyword in ("anyOf", "oneOf"):
        options = schema.get(keyword)
        if isinstance(options, list):
            for option in options:
                types |= _schema_types(option, root, depth + 1)
    # A value must match every allOf branch; a branch with no type allows any.
    branches = schema.get("allOf")
    if isinstance(branches, list):
        allowed: set[str] | None = None
        for branch in branches:
            branch_types = _schema_types(branch, root, depth + 1)
            if branch_types:
                allowed = branch_types if allowed is None else allowed & branch_types
        if allowed is not None:
            types = allowed if not types else types & allowed
    return types


def override_value(value: str, schema: JsonValue, root: JsonValue) -> JsonValue:
    """The argument value for a rendered template: the text when the schema
    allows a string or names no type, else JSON. ``root`` is the parameters
    schema that local references point into. Raise ValueError when JSON is
    needed and the text is not JSON."""
    types = _schema_types(schema, root)
    if "string" in types or not types & _JSON_TYPES:
        return value
    try:
        parsed: JsonValue = json.loads(value)
    except json.JSONDecodeError as error:
        raise ValueError(f"{value!r} is not valid JSON") from error
    return parsed
