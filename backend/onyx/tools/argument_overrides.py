"""Tool argument overrides: arguments that an agent sets for a tool.

An override is a value template: literal text with ``{{header.<Name>}}``
placeholders, which take their values from headers of the chat request. The
model does not see an overridden argument, and its value replaces any value
that the model sends.
"""

import json
import re
from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict, JsonValue

# An HTTP header name is a token (RFC 9110).
_HEADER_PLACEHOLDER_RE = re.compile(
    r"\{\{\s*header\.([A-Za-z0-9!#$%&'*+.^_`|~-]+)\s*\}\}"
)
_ANY_PLACEHOLDER_RE = re.compile(r"\{\{.*?\}\}", re.DOTALL)
# JSON schema types whose value is JSON text, not the template's string.
_JSON_TYPES = frozenset({"integer", "number", "boolean", "array", "object"})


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


class ResolvedArgumentOverrides(BaseModel):
    """The overrides of one tool for one turn."""

    model_config = ConfigDict(frozen=True)

    # Argument name to its rendered value.
    values: dict[str, str] = {}
    # Argument name to a header that the request did not send. A call of the
    # tool fails, so the model never chooses the argument.
    missing_headers: dict[str, str] = {}

    @property
    def argument_names(self) -> set[str]:
        return set(self.values) | set(self.missing_headers)


def resolve_argument_overrides(
    templates: Mapping[str, str], headers: Mapping[str, str]
) -> ResolvedArgumentOverrides:
    """Render each template with ``headers``, keyed by lowercase name."""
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
    return ResolvedArgumentOverrides(values=values, missing_headers=missing)


def strip_overridden_arguments(
    parameters: dict[str, JsonValue], names: set[str]
) -> dict[str, JsonValue]:
    """The parameters schema without the overridden top-level arguments."""
    properties = parameters.get("properties")
    if not names or not isinstance(properties, dict):
        return parameters
    stripped = dict(parameters)
    stripped["properties"] = {
        name: schema for name, schema in properties.items() if name not in names
    }
    required = parameters.get("required")
    if isinstance(required, list):
        stripped["required"] = [name for name in required if name not in names]
    return stripped


def override_value(value: str, schema: JsonValue) -> JsonValue:
    """The argument value for a rendered template: JSON for a schema type
    that is not a string, else the text. Raise ValueError when JSON is
    needed and the text is not JSON."""
    declared = schema.get("type") if isinstance(schema, dict) else None
    types = set(declared) if isinstance(declared, list) else {declared}
    if "string" in types or not types & _JSON_TYPES:
        return value
    try:
        parsed: JsonValue = json.loads(value)
    except json.JSONDecodeError as error:
        raise ValueError(f"{value!r} is not valid JSON") from error
    return parsed
