"""The questions of an MCP server's form (form elicitation), and the values
that the user's answers give back to the server.

A form is a flat object schema. Each property is one question: an enum
gives options, an array of an enum gives options with several choices, a
boolean gives two options, and a string, number or integer gives a typed
field. The answers route checks the values against the schema before it
saves them.
"""

import math

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import JsonValue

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
) -> list[tuple[str, dict[str, JsonValue]]]:
    properties = form.get("properties")
    if form.get("type") != "object" or not isinstance(properties, dict):
        raise ValueError("The form is not an object schema")
    fields = [
        (key, schema) for key, schema in properties.items() if isinstance(schema, dict)
    ]
    if len(fields) != len(properties):
        raise ValueError("A form field has no schema")
    return fields


def elicitation_questions(form: dict[str, JsonValue]) -> list[ToolQuestion]:
    """One question for each field of the form, in the form's order. Raises
    ValueError for a schema that is not valid JSON Schema or a field that the
    card cannot show."""
    try:
        Draft202012Validator.check_schema(form)
    except SchemaError as error:
        raise ValueError(f"The form is not a valid schema: {error.message}") from error
    required = form.get("required")
    required_keys = set(required) if isinstance(required, list) else set()
    questions: list[ToolQuestion] = []
    for key, schema in _fields(form):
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
            defaults = [] if default is None else [str(default)]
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
                optional=key not in required_keys,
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
    for key, schema in _fields(form.requested_schema):
        answer = given.get(key)
        if answer is None:
            continue
        choices, multi_select = _field_choices(schema)
        text = (answer.value or "").strip()
        if choices is not None:
            if text or answer.user_note:
                raise ValueError(f"Answer {key!r} with its options only")
            values = dict(choices)
            chosen = [
                values[label] for label in answer.option_labels if label in values
            ]
            if len(chosen) != len(answer.option_labels):
                raise ValueError(f"Answer {key!r} with its options")
            # An empty choice is left out, so an optional field stays unset.
            if chosen:
                content[key] = chosen if multi_select else chosen[0]
            continue
        if answer.option_labels or answer.user_note:
            raise ValueError(f"Answer {key!r} with a value")
        if not text:
            continue
        kind = schema.get("type")
        try:
            value = (
                int(text)
                if kind == "integer"
                else float(text)
                if kind == "number"
                else text
            )
        except ValueError as error:
            raise ValueError(f"Answer {key!r} with a {kind}") from error
        # float() reads "nan" and "inf", which JSON cannot carry.
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"Answer {key!r} with a finite number")
        content[key] = value
    validator = Draft202012Validator(
        form.requested_schema, format_checker=Draft202012Validator.FORMAT_CHECKER
    )
    error = next(iter(validator.iter_errors(content)), None)
    if error is not None:
        place = ".".join(str(part) for part in error.absolute_path)
        raise ValueError(f"{place + ': ' if place else ''}{error.message}")
    return content
