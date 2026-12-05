"""MCP elicitation in chat: the questions that show a server's form or URL
request on the question card, the check of the card's answers, and the
results that continue the server's tool call.

A 2026-07-28 server asks for input in its tools/call result
(`InputRequiredResult`). The call waits as a question that the server wrote
(chat/tool_questions.py), and the answer continues the same call: it sends
the user's action and form values with the server's request state
(`MCPTool.resume_with_input`). Each elicitation is one question of the
request; its options are the three actions.
"""

import json
from typing import Literal
from urllib.parse import urlsplit

from jsonschema import FormatChecker
from mcp.types import ElicitResult
from pydantic import JsonValue, ValidationError

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.mcp.models import MCPElicitation, MCPInputRequired
from onyx.tools.tool_implementations.mcp.results import (
    SchemaUnchecked,
    checked_validator,
    schema_errors,
    uses_keywords,
    uses_regex,
    without_regex_keywords,
)
from onyx.tools.tool_implementations.question.models import (
    ElicitationTarget,
    ToolQuestion,
    ToolQuestionAnswer,
    ToolQuestionOption,
)

ElicitAction = Literal["accept", "decline", "cancel"]

# The card sends one of these labels. Mirrors web/src/lib/chat/toolQuestions.ts.
ACCEPT_LABEL = "Accept"
DECLINE_LABEL = "Decline"
CANCEL_LABEL = "Cancel"
_ACTIONS: dict[str, ElicitAction] = {
    ACCEPT_LABEL: "accept",
    DECLINE_LABEL: "decline",
    CANCEL_LABEL: "cancel",
}

# Bounds of what one server's request shows and saves: the requests in one
# result, the JSON size of all of them with the request state, the fields of
# one form, and the nesting of a form schema (object, properties, field,
# items, choices).
MAX_ELICITATIONS_PER_REQUEST = 10
MAX_ELICITATION_REQUEST_BYTES = 64 * 1024
MAX_FORM_FIELDS = 50
MAX_FORM_SCHEMA_DEPTH = 8
# The errors that the answers route reads; it reports the first of each
# field. A field fails few keywords, so this leaves room for every field.
MAX_FORM_ERRORS = 10 * MAX_FORM_FIELDS
# A form field may combine choices with oneOf or anyOf; these keywords could
# turn a skipped pattern into another result, so a form does not use them.
_UNCHECKED_COMBINATORS = frozenset({"not", "if", "then", "else", "allOf"})

# The primitive property types of the spec's restricted form schema.
_FORM_PROPERTY_TYPES = frozenset({"string", "number", "integer", "boolean", "array"})

# Characters that a browser refuses in a link's domain (the WHATWG URL
# standard's forbidden domain code points, besides controls and space).
_FORBIDDEN_HOST_CHARACTERS = frozenset("#%/:<>?@[\\]^|")


class ElicitationUnsupported(ValueError):
    """A server asked for input that the card cannot show."""


def _check_form_schema(schema: dict[str, JsonValue] | None) -> None:
    """A form is a flat object of primitive properties; a multi-select is an
    array of string choices."""
    if schema is None or schema.get("type") != "object":
        raise ElicitationUnsupported("The form schema is not an object")
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        raise ElicitationUnsupported("The form schema has no properties")
    required_names = schema.get("required", [])
    if not isinstance(required_names, list) or any(
        not isinstance(name, str) or name not in properties for name in required_names
    ):
        # The card shows only the properties, so it could not answer this.
        raise ElicitationUnsupported("The form requires a field it does not define")
    if len(properties) > MAX_FORM_FIELDS:
        raise ElicitationUnsupported(f"The form has more than {MAX_FORM_FIELDS} fields")
    if _depth(schema) > MAX_FORM_SCHEMA_DEPTH:
        raise ElicitationUnsupported("The form schema is nested too deeply")
    if uses_keywords(schema, _UNCHECKED_COMBINATORS):
        raise ElicitationUnsupported("The form schema combines conditions")
    for name, spec in properties.items():
        if name == "__proto__":
            # A browser object cannot hold a value under this name.
            raise ElicitationUnsupported("The form has a field named __proto__")
        field_type = spec.get("type") if isinstance(spec, dict) else None
        if not isinstance(field_type, str) or field_type not in _FORM_PROPERTY_TYPES:
            raise ElicitationUnsupported(f"The form field {name!r} is not a primitive")
        # Without its patterns, a oneOf of patterns matches every branch, so
        # no value could pass; an anyOf of patterns would pass every value.
        items = spec.get("items")
        if any(
            isinstance(part, dict)
            and (uses_regex(part.get("oneOf")) or uses_regex(part.get("anyOf")))
            for part in (spec, items)
        ):
            raise ElicitationUnsupported(
                f"The form field {name!r} chooses between patterns"
            )
        if field_type != "array" and not all(
            _const_choices(spec[keyword])
            for keyword in ("oneOf", "anyOf")
            if keyword in spec
        ):
            # The card shows these branches as a select of their consts.
            raise ElicitationUnsupported(
                f"The form field {name!r} has choices without a string const"
            )
        if spec.get("type") == "array" and not _string_choices(spec.get("items")):
            # An answer sends a list of strings only.
            raise ElicitationUnsupported(
                f"The form field {name!r} is not a list of string choices"
            )
    if _has_reference(schema):
        raise ElicitationUnsupported("The form schema uses a reference")
    try:
        checked_validator(without_regex_keywords(schema))
    except SchemaUnchecked as error:
        raise ElicitationUnsupported(
            f"Onyx cannot check the form schema: {error}"
        ) from error


def _const_choices(options: JsonValue) -> bool:
    """Whether every choice is a branch with a string ``const``."""
    return isinstance(options, list) and all(
        isinstance(option, dict) and isinstance(option.get("const"), str)
        for option in options
    )


def _string_choices(items: JsonValue) -> bool:
    """Whether a multi-select's items are choices that are all strings."""
    if not isinstance(items, dict):
        return False
    enum = items.get("enum")
    if isinstance(enum, list):
        return all(isinstance(value, str) for value in enum)
    options = items.get("anyOf")
    return isinstance(options, list) and _const_choices(options)


def _depth(value: JsonValue) -> int:
    if isinstance(value, dict):
        return 1 + max((_depth(item) for item in value.values()), default=0)
    if isinstance(value, list):
        return 1 + max((_depth(item) for item in value), default=0)
    return 0


def _has_reference(schema: JsonValue) -> bool:
    """Whether a string ``$ref`` or ``$dynamicRef`` is anywhere in the form
    schema. The spec's form schema is flat, so a form needs none, and a
    reference could reach a keyword that the form checks do not see. A
    field named ``$ref`` has an object value, so it is not a reference."""
    if isinstance(schema, dict):
        return any(
            isinstance(schema.get(keyword), str) for keyword in ("$ref", "$dynamicRef")
        ) or any(_has_reference(value) for value in schema.values())
    if isinstance(schema, list):
        return any(_has_reference(item) for item in schema)
    return False


def _check_url(url: str | None) -> None:
    try:
        parts = urlsplit(url or "")
        hostname = parts.hostname
        # Reading the port checks it; a browser refuses a link with a bad one.
        _ = parts.port
    except ValueError as error:
        raise ElicitationUnsupported(
            "The server asked to open a link that is not valid"
        ) from error
    if parts.scheme not in ("http", "https") or not hostname:
        raise ElicitationUnsupported("The server asked to open a link that is not web")
    bracketed = parts.netloc.rpartition("@")[2].startswith("[")
    if not bracketed and any(
        char <= " " or char == "\x7f" or char in _FORBIDDEN_HOST_CHARACTERS
        for char in hostname
    ):
        # The card could not open it, so the user could only decline.
        raise ElicitationUnsupported(
            "The server asked to open a link that is not valid"
        )


def elicitation_questions(
    integration_id: int, server_name: str, required: MCPInputRequired
) -> list[ToolQuestion]:
    """One question per elicitation of the server's request, in the server's
    order. Raises ElicitationUnsupported for a form or link that the card
    cannot show."""
    if len(required.elicitations) > MAX_ELICITATIONS_PER_REQUEST:
        raise ElicitationUnsupported(
            f"The server asked more than {MAX_ELICITATIONS_PER_REQUEST} "
            "questions at once"
        )
    # The keys count (each becomes a question id), and so does the request
    # state, which the parked call saves.
    size = len(json.dumps(required.model_dump(mode="json")))
    if size > MAX_ELICITATION_REQUEST_BYTES:
        raise ElicitationUnsupported(
            f"The request is larger than {MAX_ELICITATION_REQUEST_BYTES} bytes"
        )
    questions: list[ToolQuestion] = []
    for key, request in required.elicitations.items():
        if not key:
            # A question needs an id, and the key is the id.
            raise ElicitationUnsupported("The server sent a request without a key")
        if request.mode == "form":
            _check_form_schema(request.requested_schema)
        else:
            _check_url(request.url)
        questions.append(
            ToolQuestion(
                id=key,
                header="Form" if request.mode == "form" else "Link",
                # A client that does not know elicitation shows only this
                # text, so a link request names its destination here.
                question=(request.message or f"{server_name} asks for input.")
                if request.mode == "form"
                else f"{request.message}\n\n{request.url}",
                options=[
                    ToolQuestionOption(
                        label=ACCEPT_LABEL,
                        description=f"Send the form to {server_name}."
                        if request.mode == "form"
                        else f"Open the link that {server_name} gave.",
                    ),
                    ToolQuestionOption(
                        label=DECLINE_LABEL,
                        description=f"Tell {server_name} no.",
                    ),
                    ToolQuestionOption(
                        label=CANCEL_LABEL,
                        description="Dismiss the request without a choice.",
                    ),
                ],
                elicitation=ElicitationTarget(
                    integration_id=integration_id,
                    server_name=server_name,
                    key=key,
                    request=request,
                ),
            )
        )
    return questions


def _form_content(
    request: MCPElicitation, content: dict[str, JsonValue] | None
) -> dict[str, JsonValue]:
    """The form values, checked against the server's schema."""
    if content is None:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Fill in the form to accept")
    try:
        errors = sorted(
            schema_errors(
                # Onyx does not run the server's regular expressions; the
                # server checks them.
                checked_validator(
                    without_regex_keywords(request.requested_schema or {}),
                    format_checker=FormatChecker(),
                ),
                content,
                limit=MAX_FORM_ERRORS,
            ),
            key=lambda error: list(error.path),
        )
    except SchemaUnchecked as problem:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, f"Onyx cannot check this form: {problem}"
        ) from problem
    if errors:
        # Every bad field once, so the user fixes them in one pass.
        messages: list[str] = []
        reported: set[str] = set()
        for error in errors:
            field = ".".join(str(part) for part in error.path)
            if field and field in reported:
                continue
            reported.add(field)
            messages.append(f"{field}: {error.message}" if field else error.message)
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "; ".join(messages))
    try:
        ElicitResult.model_validate({"action": "accept", "content": content})
    except ValidationError as error:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "Form values must be primitives"
        ) from error
    return content


def elicitation_card_answer(
    question: ToolQuestion, answer: ToolQuestionAnswer
) -> ToolQuestionAnswer:
    """The card's answer to one elicitation: one action, and for an accepted
    form, values that the server's schema accepts."""
    target = question.elicitation
    if target is None:
        raise ValueError("Not an elicitation question")
    if len(answer.option_labels) != 1 or answer.option_labels[0] not in _ACTIONS:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"Answer {question.id!r} with {ACCEPT_LABEL}, {DECLINE_LABEL} or "
            f"{CANCEL_LABEL}",
        )
    accepted_form = (
        _ACTIONS[answer.option_labels[0]] == "accept" and target.request.mode == "form"
    )
    if not accepted_form and answer.content is not None:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Only an accepted form sends values",
        )
    return answer.model_copy(
        update={
            "user_note": None,
            "content": _form_content(target.request, answer.content)
            if accepted_form
            else None,
        }
    )


def elicit_results(
    questions: list[ToolQuestion], answers: list[ToolQuestionAnswer] | None
) -> dict[str, ElicitResult]:
    """The server's results by request key. A question without a card
    answer, such as one that a typed message answered, is cancelled."""
    given = {answer.question_id: answer for answer in answers or []}
    results: dict[str, ElicitResult] = {}
    for question in questions:
        target = question.elicitation
        if target is None:
            raise ValueError("Not an elicitation question")
        answer = given.get(question.id)
        action: ElicitAction = (
            _ACTIONS[answer.option_labels[0]]
            if answer is not None and answer.option_labels
            else "cancel"
        )
        results[target.key] = ElicitResult.model_validate(
            {
                "action": action,
                "content": answer.content
                if answer is not None and action == "accept"
                else None,
            }
        )
    return results
