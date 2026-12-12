"""The questions of an MCP server's form (form elicitation), and the values
that the user's answers give back to the server.

A form is a flat object schema. Each property is one question: an enum
gives options, an array of an enum gives options with several choices, a
boolean gives two options, and a string, number or integer gives a typed
field. The answers route checks the values against the schema before it
saves them.
"""

import json
import math
from datetime import datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError
from jsonschema.validators import extend
from pydantic import JsonValue
from referencing import Registry

from onyx.tools.tool_implementations.question.models import (
    MAX_QUESTION_HEADER_CHARS,
    MAX_QUESTION_OPTIONS,
    SavedElicitation,
    ToolQuestion,
    ToolQuestionAnswer,
    ToolQuestionInput,
    ToolQuestionOption,
)

MAX_ELICITATION_ROUNDS = 3
# A server's form is untrusted input. Real forms have a few flat fields and a
# short message, far below these limits.
MAX_ELICITATION_FIELDS = 20
MAX_ELICITATION_MESSAGE_BYTES = 8 * 1024
MAX_ELICITATION_SCHEMA_BYTES = 32 * 1024
# The objects and lists inside each other in a schema: a field whose items
# have `oneOf` options is 6 deep.
MAX_ELICITATION_SCHEMA_DEPTH = 8
# The server's opaque state, which the call sends back with the answer.
MAX_ELICITATION_STATE_BYTES = 64 * 1024
# Keywords that refer to other schemas. jsonschema can fetch a remote one.
_REFERENCE_KEYWORDS = ("$ref", "$dynamicRef")
# The answer validator checks the formats that the card shows. jsonschema
# checks date-time and uri only when optional packages are installed.
_FORMATS = FormatChecker(["date", "email"])


@_FORMATS.checks("date-time", raises=ValueError)
def _is_date_time(instance: object) -> bool:
    return (
        not isinstance(instance, str)
        or datetime.fromisoformat(instance).tzinfo is not None
    )


@_FORMATS.checks("uri", raises=ValueError)
def _is_uri(instance: object) -> bool:
    if not isinstance(instance, str):
        return True
    return bool(urlsplit(instance).scheme)


# The local check of an answer runs no regex from the server: a server can send
# a pattern that backtracks without end. The server checks its own patterns
# when it gets the answer.
_AnswerValidator = extend(
    Draft202012Validator, {"pattern": lambda *_args: None}, format_checker=_FORMATS
)
_YES = "Yes"
_NO = "No"
_FIELD_TYPES = ("string", "number", "integer")


def _choices(schema: dict[str, JsonValue]) -> list[tuple[str, JsonValue]] | None:
    """The (label, value) pairs of an enum schema, or None for a schema
    with no choices. Labels come from `enumNames`, the titles of `oneOf`
    or `anyOf`, or the values; a form whose labels repeat shows its
    values."""
    pairs: list[tuple[str, JsonValue]] | None = None
    values = schema.get("enum")
    if isinstance(values, list):
        names = schema.get("enumNames")
        labels = (
            names if isinstance(names, list) and len(names) == len(values) else values
        )
        pairs = [
            (str(label), value) for label, value in zip(labels, values, strict=True)
        ]
    for key in ("oneOf", "anyOf"):
        options = schema.get(key)
        if isinstance(options, list):
            pairs = [
                (str(option.get("title", option.get("const"))), option.get("const"))
                for option in options
                if isinstance(option, dict) and "const" in option
            ]
    if pairs is not None and len({label for label, _ in pairs}) < len(pairs):
        pairs = [(str(value), value) for _, value in pairs]
    return pairs


def _field_choices(
    schema: dict[str, JsonValue],
) -> tuple[list[tuple[str, JsonValue]] | None, bool]:
    """The choices of a form field, and whether the user can pick several."""
    if schema.get("type") == "boolean":
        return [(_YES, True), (_NO, False)], False
    items = schema.get("items")
    if schema.get("type") == "array" and isinstance(items, dict):
        return _choices(items), True
    return _choices(schema), False


def _fields(
    form: dict[str, JsonValue],
) -> list[tuple[str, dict[str, JsonValue], bool]]:
    """Each field of the form: its key, its schema and whether it is required."""
    pending: list[tuple[dict[str, JsonValue] | list[JsonValue], int]] = [(form, 1)]
    while pending:
        node, depth = pending.pop()
        if depth > MAX_ELICITATION_SCHEMA_DEPTH:
            raise ValueError(
                f"The form is nested more than {MAX_ELICITATION_SCHEMA_DEPTH} deep"
            )
        if isinstance(node, dict) and any(
            keyword in node for keyword in _REFERENCE_KEYWORDS
        ):
            raise ValueError("The form refers to other schemas")
        # jsonschema checks a subschema that names its own version with the
        # stock validator of that version, which runs the server's patterns.
        if isinstance(node, dict) and depth > 1 and "$schema" in node:
            raise ValueError("A part of the form names its own schema version")
        # additionalProperties and unevaluatedProperties also run these
        # regexes, and a flat form names each of its fields.
        if isinstance(node, dict) and "patternProperties" in node:
            raise ValueError("The form matches its fields with patterns")
        pending.extend(
            (child, depth + 1)
            for child in (node.values() if isinstance(node, dict) else node)
            if isinstance(child, (dict, list))
        )
    if len(json.dumps(form).encode()) > MAX_ELICITATION_SCHEMA_BYTES:
        raise ValueError(
            f"The form is larger than {MAX_ELICITATION_SCHEMA_BYTES // 1024} KB"
        )
    properties = form.get("properties")
    if form.get("type") != "object" or not isinstance(properties, dict):
        raise ValueError("The form is not an object schema")
    required = form.get("required")
    required_keys = set(required) if isinstance(required, list) else set()
    fields = [
        (key, schema, key in required_keys)
        for key, schema in properties.items()
        if isinstance(schema, dict)
    ]
    if len(fields) != len(properties):
        raise ValueError("A form field has no schema")
    if len(fields) > MAX_ELICITATION_FIELDS:
        raise ValueError(
            f"The form has {len(fields)} fields; the card shows at most "
            f"{MAX_ELICITATION_FIELDS}"
        )
    return fields


def elicitation_questions(form: SavedElicitation) -> list[ToolQuestion]:
    """One question for each field of the form, in the form's order. Raises
    ValueError for a form over a limit, a schema that is not valid JSON Schema
    or a field that the card cannot show."""
    if len(form.message.encode()) > MAX_ELICITATION_MESSAGE_BYTES:
        raise ValueError(
            f"The message is longer than {MAX_ELICITATION_MESSAGE_BYTES // 1024} KB"
        )
    if (
        form.request_state is not None
        and len(form.request_state.encode()) > MAX_ELICITATION_STATE_BYTES
    ):
        raise ValueError(
            f"The request state is larger than {MAX_ELICITATION_STATE_BYTES // 1024} KB"
        )
    fields = _fields(form.requested_schema)
    try:
        Draft202012Validator.check_schema(form.requested_schema)
    except SchemaError as error:
        raise ValueError(f"The form is not a valid schema: {error.message}") from error
    questions: list[ToolQuestion] = []
    for key, schema, required in fields:
        title = str(schema.get("title") or key)
        description = schema.get("description")
        choices, multi_select = _field_choices(schema)
        default = schema.get("default")
        defaults: list[str]
        input_field: ToolQuestionInput | None = None
        if choices is not None:
            if not choices or len(choices) > MAX_QUESTION_OPTIONS:
                raise ValueError(
                    f"The form field {key!r} has {len(choices)} choices; the "
                    f"card shows 1 to {MAX_QUESTION_OPTIONS}"
                )
            chosen = default if isinstance(default, list) else [default]
            defaults = [label for label, value in choices if value in chosen]
        elif schema.get("type") in _FIELD_TYPES:
            input_field = ToolQuestionInput.model_validate(
                {
                    "type": schema["type"],
                    "format": schema.get("format"),
                    "min_length": schema.get("minLength"),
                    "max_length": schema.get("maxLength"),
                    "minimum": schema.get("minimum"),
                    "maximum": schema.get("maximum"),
                }
            )
            # A JSON number such as 3.0 shows as 3, which an integer field takes.
            defaults = (
                []
                if default is None
                else [str(int(default))]
                if isinstance(default, float) and default.is_integer()
                else [str(default)]
            )
        else:
            raise ValueError(f"The form field {key!r} has a type the card cannot show")
        description_text = str(description).strip() if description else ""
        questions.append(
            ToolQuestion(
                id=key,
                header=title
                if len(title) <= MAX_QUESTION_HEADER_CHARS
                else title[: MAX_QUESTION_HEADER_CHARS - 1] + "…",
                question=title,
                description=description_text
                if description_text
                and description_text.casefold() != title.strip().casefold()
                else None,
                options=[
                    ToolQuestionOption(label=label, description="")
                    for label, _ in choices or []
                ],
                multi_select=multi_select,
                input=input_field,
                # A required list or text that can be empty takes an empty answer.
                optional=not required
                or (multi_select and not schema.get("minItems"))
                or (
                    input_field is not None
                    and input_field.type == "string"
                    and input_field.format is None
                    and not input_field.min_length
                ),
                defaults=defaults,
            )
        )
    if not questions:
        raise ValueError("The form has no fields")
    return questions


def elicitation_content(
    form: SavedElicitation, answers: list[ToolQuestionAnswer]
) -> dict[str, JsonValue]:
    """The values that the card's answers give the form, checked against its
    schema. Raises ValueError for values that the form does not allow."""
    given = {answer.question_id: answer for answer in answers}
    content: dict[str, JsonValue] = {}
    for key, schema, required in _fields(form.requested_schema):
        answer = given.get(key) or ToolQuestionAnswer(question_id=key)
        choices, multi_select = _field_choices(schema)
        value = answer.value or ""
        text = value.strip()
        if choices is not None:
            if text or answer.user_note:
                raise ValueError(f"Answer {key!r} with its options only")
            values = dict(choices)
            chosen = [
                values[label] for label in answer.option_labels if label in values
            ]
            if len(chosen) != len(answer.option_labels):
                raise ValueError(f"Answer {key!r} with its options")
            # An empty choice is left out, so an optional field stays unset. A
            # required list gets its empty choice, and the schema decides.
            if chosen or (multi_select and required):
                content[key] = chosen if multi_select else chosen[0]
            continue
        if answer.option_labels or answer.user_note:
            raise ValueError(f"Answer {key!r} with a value")
        kind = schema.get("type")
        if kind == "string" and schema.get("format") is None:
            # A text goes as typed. A required text gets its empty answer,
            # and the schema decides, as a required list does.
            if value or required:
                content[key] = value
            continue
        # No number, date, time, address or URI starts or ends with a space.
        if not text:
            continue
        if kind == "string":
            content[key] = text
            continue
        try:
            number = Decimal(text)
        except InvalidOperation as error:
            raise ValueError(f"Answer {key!r} with a {kind}") from error
        # Decimal reads "nan" and "inf", and float() turns a number too large
        # for JSON into inf.
        if not number.is_finite() or not math.isfinite(float(number)):
            raise ValueError(f"Answer {key!r} with a finite number")
        if kind != "integer":
            content[key] = float(number)
            continue
        # JSON Schema counts 3.0 as an integer. The exact decimal keeps a digit
        # that a float rounds away.
        if number != number.to_integral_value():
            raise ValueError(f"Answer {key!r} with an integer")
        content[key] = int(number)
    # An empty registry resolves no schema outside the form and fetches none.
    validator = _AnswerValidator(
        form.requested_schema,
        format_checker=_AnswerValidator.FORMAT_CHECKER,
        registry=Registry(),
    )
    error = next(iter(validator.iter_errors(content)), None)
    if error is not None:
        place = ".".join(str(part) for part in error.absolute_path)
        raise ValueError(f"{place + ': ' if place else ''}{error.message}")
    return content
