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
_JSON_TYPES = frozenset({"integer", "number", "boolean", "array", "object", "null"})
# How deep `$ref`, `anyOf`, `oneOf` and `allOf` are followed for the type.
_MAX_SCHEMA_DEPTH = 8


def check_override_template(template: str) -> str:
    """Raise ValueError when the template has a placeholder that is not a
    header placeholder."""
    for placeholder in _ANY_PLACEHOLDER_RE.findall(template):
        if not _HEADER_PLACEHOLDER_RE.fullmatch(placeholder):
            raise ValueError(
                f"Unsupported placeholder {placeholder!r}: use {{{{header.Name}}}}"
            )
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


# The keywords of a branch that flattening moves into the root.
_ARGUMENT_KEYWORDS = frozenset(
    {"type", "properties", "required", "additionalProperties", "title", "$ref", "allOf"}
)


def flatten_root_schema(parameters: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """The parameters schema with the arguments of a root ``$ref`` and of
    root ``allOf`` branches moved into the root ``properties`` and
    ``required``, so that every top-level argument is there. Other keywords
    of those branches stay in ``allOf``. An argument that several schemas
    name gets an ``allOf`` of them, and a branch with
    ``additionalProperties: false`` keeps the root closed."""
    if not isinstance(parameters.get("$ref"), str) and not isinstance(
        parameters.get("allOf"), list
    ):
        return parameters
    # The distinct schemas that name each argument, in order.
    properties: dict[str, list[JsonValue]] = {}
    required: list[JsonValue] = []
    # The shallowest depth at which each reference was expanded. A reference
    # is expanded again only from a shallower depth, which reaches further,
    # so each costs at most one expansion per depth.
    ref_depths: dict[str, int] = {}
    # References that reached the depth limit before any path expanded them.
    deferred: list[str] = []
    closed = False

    def move(schema: dict[str, JsonValue], depth: int) -> list[JsonValue]:
        """Add the arguments of ``schema``, its ``$ref`` and its ``allOf``
        branches. Returns the ``allOf`` branches that keep the other
        keywords and unresolved references."""
        nonlocal closed
        kept: list[JsonValue] = []
        branches: list[JsonValue] = []
        ref = schema.get("$ref")
        if isinstance(ref, str) and depth < ref_depths.get(ref, _MAX_SCHEMA_DEPTH):
            ref_depths[ref] = depth
            target = _resolve_ref(ref, parameters)
            branches.append(target if isinstance(target, dict) else {"$ref": ref})
        elif isinstance(ref, str) and ref not in ref_depths:
            deferred.append(ref)
        all_of = schema.get("allOf")
        if isinstance(all_of, list):
            branches += all_of
        for branch in branches:
            if not isinstance(branch, dict) or depth >= _MAX_SCHEMA_DEPTH:
                kept.append(branch)
                continue
            branch_ref = branch.get("$ref")
            if isinstance(branch_ref, str) and not isinstance(
                _resolve_ref(branch_ref, parameters), dict
            ):
                kept.append(branch)
                continue
            if branch.get("additionalProperties") is False:
                closed = True
            kept += move(branch, depth + 1)
            other = {
                key: value
                for key, value in branch.items()
                if key not in _ARGUMENT_KEYWORDS
            }
            if other:
                kept.append(other)
        own = schema.get("properties")
        if isinstance(own, dict):
            for name, argument in own.items():
                schemas = properties.setdefault(name, [])
                if argument not in schemas:
                    schemas.append(argument)
        names = schema.get("required")
        if isinstance(names, list):
            required.extend(name for name in names if name not in required)
        return kept

    kept: list[JsonValue] = []
    # A deferred reference stays only when no later, shorter path expanded it.
    for branch in [
        *move(parameters, 0),
        *({"$ref": ref} for ref in deferred if ref not in ref_depths),
    ]:
        if branch not in kept:
            kept.append(branch)
    flat = {
        key: value for key, value in parameters.items() if key not in ("$ref", "allOf")
    }
    flat["properties"] = {
        name: schemas[0] if len(schemas) == 1 else {"allOf": schemas}
        for name, schemas in properties.items()
    }
    if required:
        flat["required"] = required
    if closed and "additionalProperties" not in flat:
        flat["additionalProperties"] = False
    if kept:
        flat["allOf"] = kept
    return flat


def top_level_argument_schemas(
    parameters: Mapping[str, JsonValue] | None,
) -> dict[str, JsonValue]:
    """The schema of each top-level argument, by name."""
    properties = flatten_root_schema(dict(parameters or {})).get("properties")
    return properties if isinstance(properties, dict) else {}


def strip_overridden_arguments(
    parameters: dict[str, JsonValue], names: set[str]
) -> dict[str, JsonValue]:
    """The parameters schema without the overridden top-level arguments."""
    if not names:
        return parameters
    parameters = flatten_root_schema(parameters)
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
    if names & properties.keys():
        # The model sends fewer arguments than the tool takes, so a lower
        # bound on their count could reject every call.
        stripped.pop("minProperties", None)
        branches = stripped.get("allOf")
        if isinstance(branches, list):
            loosened = [_without_min_properties(branch) for branch in branches]
            stripped["allOf"] = [branch for branch in loosened if branch != {}]
            if not stripped["allOf"]:
                del stripped["allOf"]
    return stripped


def _without_min_properties(branch: JsonValue) -> JsonValue:
    if not isinstance(branch, dict):
        return branch
    return {key: value for key, value in branch.items() if key != "minProperties"}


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


def _schema_types(
    schema: JsonValue,
    root: JsonValue,
    depth: int = 0,
    ref_types: dict[tuple[str, int], set[str]] | None = None,
) -> set[str]:
    """The JSON types that a schema allows, through local references and
    ``anyOf``, ``oneOf`` and ``allOf``. Each reference is read once per
    depth, since a deeper read can stop at the depth limit, so shared
    references cost no more than the schema's size times the limit."""
    if not isinstance(schema, dict) or depth > _MAX_SCHEMA_DEPTH:
        return set()
    if ref_types is None:
        ref_types = {}
    types: set[str] = set()
    declared = schema.get("type")
    if isinstance(declared, str):
        types.add(declared)
    elif isinstance(declared, list):
        types.update(item for item in declared if isinstance(item, str))
    ref = schema.get("$ref")
    if isinstance(ref, str):
        key = (ref, depth)
        if key not in ref_types:
            # A reference back to itself allows any type.
            ref_types[key] = set()
            ref_types[key] = _schema_types(
                _resolve_ref(ref, root), root, depth + 1, ref_types
            )
        types |= ref_types[key]
    for keyword in ("anyOf", "oneOf"):
        options = schema.get(keyword)
        if isinstance(options, list):
            for option in options:
                types |= _schema_types(option, root, depth + 1, ref_types)
    # A value must match every allOf branch; a branch with no type allows any.
    branches = schema.get("allOf")
    if isinstance(branches, list):
        allowed: set[str] | None = None
        for branch in branches:
            branch_types = _schema_types(branch, root, depth + 1, ref_types)
            if branch_types:
                allowed = (
                    branch_types
                    if allowed is None
                    else _shared_types(allowed, branch_types)
                )
        if allowed is not None:
            types = allowed if not types else _shared_types(types, allowed)
    return types


def _shared_types(first: set[str], second: set[str]) -> set[str]:
    """The types that both type sets allow: every integer is a number."""
    shared = first & second
    if ("number" in first and "integer" in second) or (
        "integer" in first and "number" in second
    ):
        shared.add("integer")
    return shared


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
