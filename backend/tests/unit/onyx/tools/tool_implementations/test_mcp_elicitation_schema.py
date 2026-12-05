"""The form schema of an MCP elicitation is checked without network access
and within a size bound (tools/tool_implementations/mcp/elicitation.py)."""

from typing import Any
from unittest.mock import patch

import pytest

from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.mcp.models import MCPElicitation, MCPInputRequired
from onyx.tools.tool_implementations.mcp.elicitation import (
    MAX_ELICITATION_REQUEST_BYTES,
    MAX_FORM_FIELDS,
    ElicitationUnsupported,
    elicitation_card_answer,
    elicitation_questions,
)
from onyx.tools.tool_implementations.mcp.results import (
    MAX_VALIDATED_SCHEMA_CHARS,
    checked_validator,
    schema_errors,
)
from onyx.tools.tool_implementations.question.models import (
    ElicitationTarget,
    ToolQuestion,
    ToolQuestionAnswer,
    ToolQuestionOption,
)

REMOTE_REF_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "$ref": "https://schemas.example.com/name.json"}
    },
    "required": ["name"],
}


def _form(schema: dict[str, Any]) -> MCPInputRequired:
    return MCPInputRequired(
        elicitations={
            "form": MCPElicitation(
                mode="form", message="Who are you?", requested_schema=schema
            )
        }
    )


def _saved_question(schema: dict[str, Any]) -> ToolQuestion:
    """A question as a row saves it, without the checks of a new request."""
    return ToolQuestion(
        id="form",
        header="Form",
        question="Who are you?",
        options=[
            ToolQuestionOption(label=label, description=label)
            for label in ("Accept", "Decline", "Cancel")
        ],
        elicitation=ElicitationTarget(
            integration_id=1,
            server_name="Server",
            key="form",
            request=MCPElicitation(
                mode="form", message="Who are you?", requested_schema=schema
            ),
        ),
    )


def test_a_form_that_refers_to_another_document_is_not_shown() -> None:
    with pytest.raises(ElicitationUnsupported):
        elicitation_questions(1, "Server", _form(REMOTE_REF_SCHEMA))


def test_a_form_above_the_size_bound_is_not_shown() -> None:
    schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "x" * MAX_VALIDATED_SCHEMA_CHARS}
        },
    }
    with pytest.raises(ElicitationUnsupported):
        elicitation_questions(1, "Server", _form(schema))


def test_checking_an_answer_fetches_nothing() -> None:
    """A saved schema with a remote $ref is refused, not fetched."""
    with (
        patch(
            "urllib.request.urlopen", side_effect=AssertionError("fetched a $ref")
        ) as urlopen,
        pytest.raises(OnyxError),
    ):
        elicitation_card_answer(
            _saved_question(REMOTE_REF_SCHEMA),
            ToolQuestionAnswer(
                question_id="form", option_labels=["Accept"], content={"name": "Ada"}
            ),
        )
    urlopen.assert_not_called()


def test_onyx_does_not_run_the_servers_regular_expressions() -> None:
    """A pattern is left to the server: the form shows, a value that would
    take a backtracking regex a very long time is checked at once, and
    the types are still checked."""
    schema = {
        "type": "object",
        "properties": {"code": {"type": "string", "pattern": "^(a+)+$"}},
        "required": ["code"],
    }
    elicitation_questions(1, "Server", _form(schema))
    answer = elicitation_card_answer(
        _saved_question(schema),
        ToolQuestionAnswer(
            question_id="form",
            option_labels=["Accept"],
            content={"code": "a" * 40 + "!"},
        ),
    )
    assert answer.content == {"code": "a" * 40 + "!"}
    with pytest.raises(OnyxError):
        elicitation_card_answer(
            _saved_question(schema),
            ToolQuestionAnswer(
                question_id="form", option_labels=["Accept"], content={"code": 7}
            ),
        )


@pytest.mark.parametrize(
    "schema",
    [
        {
            "type": "object",
            "properties": {f"q{index}": {"type": "string"} for index in range(51)},
        },
        {
            "type": "object",
            "properties": {
                "deep": {
                    "type": "array",
                    "items": {"enum": ["a"], "x": {"y": {"z": {"w": {"v": {}}}}}},
                }
            },
        },
        {
            "type": "object",
            "properties": {"name": {"type": "string", "description": "x" * 70_000}},
        },
    ],
    ids=["too-many-fields", "too-deep", "too-large"],
)
def test_a_form_beyond_the_bounds_is_not_shown(schema: dict[str, Any]) -> None:
    with pytest.raises(ElicitationUnsupported):
        elicitation_questions(1, "Server", _form(schema))


def test_schema_errors_stop_at_the_limit() -> None:
    """A schema whose errors multiply is checked only up to the limit."""
    schema = {
        "$defs": {"x": {"allOf": [{"$ref": "#/$defs/y"}, {"$ref": "#/$defs/y"}]}},
        "allOf": [{"$ref": "#/$defs/x"}] * 2,
    }
    schema["$defs"]["y"] = {"allOf": [{"type": "string"}] * 2}
    errors = schema_errors(checked_validator(schema), 7, limit=3)
    assert len(errors) == 3


@pytest.mark.parametrize("name", ["pattern", "if", "not", "allOf", "$ref"])
def test_a_field_named_like_a_keyword_is_shown_and_checked(name: str) -> None:
    """A field name is not a keyword: the form shows, the field is kept,
    and its value is checked."""
    schema = {
        "type": "object",
        "properties": {name: {"type": "integer"}},
        "required": [name],
    }
    [question] = elicitation_questions(1, "Server", _form(schema))
    assert question.elicitation is not None
    answer = elicitation_card_answer(
        _saved_question(schema),
        ToolQuestionAnswer(
            question_id="form", option_labels=["Accept"], content={name: 7}
        ),
    )
    assert answer.content == {name: 7}
    with pytest.raises(OnyxError):
        elicitation_card_answer(
            _saved_question(schema),
            ToolQuestionAnswer(
                question_id="form", option_labels=["Accept"], content={name: "seven"}
            ),
        )


def test_a_real_combinator_still_declines_the_form() -> None:
    schema = {
        "type": "object",
        "properties": {"code": {"type": "string", "not": {"const": "x"}}},
    }
    with pytest.raises(ElicitationUnsupported):
        elicitation_questions(1, "Server", _form(schema))


def test_a_form_with_a_local_reference_is_not_shown() -> None:
    schema = {
        "type": "object",
        "$defs": {"code": {"type": "string", "pattern": "^(a+)+$"}},
        "properties": {"code": {"type": "string", "$ref": "#/$defs/code"}},
    }
    with pytest.raises(ElicitationUnsupported):
        elicitation_questions(1, "Server", _form(schema))


def test_a_refused_answer_names_every_bad_field() -> None:
    schema = {
        "type": "object",
        "properties": {
            "party_size": {"type": "integer", "maximum": 12},
            "date": {"type": "string", "format": "date"},
            "name": {"type": "string"},
        },
        "required": ["party_size", "date", "name"],
    }
    with pytest.raises(OnyxError) as error:
        elicitation_card_answer(
            _saved_question(schema),
            ToolQuestionAnswer(
                question_id="form",
                option_labels=["Accept"],
                content={"party_size": 20, "date": "tomorrow"},
            ),
        )
    assert error.value.detail == (
        "'name' is a required property; "
        "date: 'tomorrow' is not a 'date'; "
        "party_size: 20 is greater than the maximum of 12"
    )


@pytest.mark.parametrize(
    "schema",
    [
        pytest.param(
            {
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "oneOf": [{"pattern": "^a$"}, {"pattern": "^b$"}],
                    }
                },
            },
            id="oneOf-of-patterns",
        ),
        pytest.param(
            {
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "anyOf": [{"pattern": "^a$"}, {"pattern": "^b$"}],
                    }
                },
            },
            id="anyOf-of-patterns",
        ),
        pytest.param(
            {
                "type": "object",
                "properties": {
                    "tags": {
                        "type": "array",
                        "items": {
                            "enum": ["a", "b"],
                            "oneOf": [{"pattern": "^a$"}, {"pattern": "^b$"}],
                        },
                    }
                },
            },
            id="items-oneOf-of-patterns",
        ),
        pytest.param(
            {
                "type": "object",
                "properties": {
                    "sizes": {"type": "array", "items": {"enum": [1, 2, 3]}}
                },
            },
            id="number-choices",
        ),
        pytest.param(
            {"type": "object", "properties": {"note": {"type": ["string", "null"]}}},
            id="type-list",
        ),
        pytest.param(
            {"type": "object", "properties": {"__proto__": {"type": "string"}}},
            id="proto-field",
        ),
        pytest.param(
            {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["age"],
            },
            id="required-without-property",
        ),
    ],
)
def test_a_form_the_card_cannot_answer_is_declined(schema: dict[str, Any]) -> None:
    with pytest.raises(ElicitationUnsupported):
        elicitation_questions(1, "Server", _form(schema))


def test_titled_choices_still_show() -> None:
    schema = {
        "type": "object",
        "properties": {
            "size": {
                "type": "string",
                "oneOf": [
                    {"const": "s", "title": "Small"},
                    {"const": "l", "title": "Large"},
                ],
            }
        },
    }
    assert len(elicitation_questions(1, "Server", _form(schema))) == 1


def test_a_link_that_does_not_parse_is_declined() -> None:
    required = MCPInputRequired(
        elicitations={
            "pay": MCPElicitation(mode="url", message="Pay.", url="https://[")
        }
    )
    with pytest.raises(ElicitationUnsupported):
        elicitation_questions(1, "Server", required)


def test_the_request_keys_count_toward_the_size_bound() -> None:
    schema = {"type": "object", "properties": {"name": {"type": "string"}}}
    required = MCPInputRequired(
        elicitations={
            "k" * MAX_ELICITATION_REQUEST_BYTES: MCPElicitation(
                mode="form", message="Who?", requested_schema=schema
            )
        }
    )
    with pytest.raises(ElicitationUnsupported):
        elicitation_questions(1, "Server", required)


def test_every_bad_field_is_named_once() -> None:
    names = [f"f{index:02d}" for index in range(MAX_FORM_FIELDS)]
    schema = {
        "type": "object",
        "properties": {
            # This field fails two keywords.
            names[0]: {"type": "string", "minLength": 5, "enum": ["allowed"]},
            **{name: {"type": "integer"} for name in names[1:]},
        },
    }
    content: dict[str, Any] = {names[0]: "x", **dict.fromkeys(names[1:], "no")}
    with pytest.raises(OnyxError) as error:
        elicitation_card_answer(
            _saved_question(schema),
            ToolQuestionAnswer(
                question_id="form", option_labels=["Accept"], content=content
            ),
        )
    named = [part.split(":")[0] for part in error.value.detail.split("; ")]
    assert named == names


def test_string_multi_select_still_shows() -> None:
    schema = {
        "type": "object",
        "properties": {
            "channels": {
                "type": "array",
                "items": {"type": "string", "enum": ["email", "sms"]},
            }
        },
    }
    assert len(elicitation_questions(1, "Server", _form(schema))) == 1


def test_the_request_state_counts_toward_the_size_bound() -> None:
    schema = {"type": "object", "properties": {"name": {"type": "string"}}}
    required = MCPInputRequired(
        elicitations={
            "name": MCPElicitation(mode="form", message="Who?", requested_schema=schema)
        },
        request_state="s" * MAX_ELICITATION_REQUEST_BYTES,
    )
    with pytest.raises(ElicitationUnsupported):
        elicitation_questions(1, "Server", required)


@pytest.mark.parametrize(
    "spec",
    [
        {"type": "string", "oneOf": [{"enum": ["a"]}, {"enum": ["b"]}]},
        {"type": "string", "anyOf": [{"const": "a"}, {"enum": ["b"]}]},
    ],
)
def test_choices_without_a_string_const_are_declined(spec: dict[str, Any]) -> None:
    schema = {"type": "object", "properties": {"size": spec}, "required": ["size"]}
    with pytest.raises(ElicitationUnsupported):
        elicitation_questions(1, "Server", _form(schema))


def test_a_link_with_a_bad_port_is_declined() -> None:
    required = MCPInputRequired(
        elicitations={
            "pay": MCPElicitation(
                mode="url",
                message="Pay.",
                url="https://billing.example.com:bad/confirm",
            )
        }
    )
    with pytest.raises(ElicitationUnsupported):
        elicitation_questions(1, "Server", required)


@pytest.mark.parametrize(
    "url",
    [
        "https://exa mple.com/confirm",
        "https://exa%20mple.com/confirm",
        "https://exa|mple.com/confirm",
        "https://exa^mple.com/confirm",
    ],
)
def test_a_link_whose_host_a_browser_refuses_is_declined(url: str) -> None:
    required = MCPInputRequired(
        elicitations={"pay": MCPElicitation(mode="url", message="Pay.", url=url)}
    )
    with pytest.raises(ElicitationUnsupported):
        elicitation_questions(1, "Server", required)


@pytest.mark.parametrize(
    "url", ["https://user@billing.example.com/", "http://[::1]:8443/confirm"]
)
def test_a_link_with_user_info_or_an_ipv6_host_is_shown(url: str) -> None:
    required = MCPInputRequired(
        elicitations={"pay": MCPElicitation(mode="url", message="Pay.", url=url)}
    )
    assert len(elicitation_questions(1, "Server", required)) == 1


def test_a_request_without_a_key_is_declined() -> None:
    schema = {"type": "object", "properties": {"name": {"type": "string"}}}
    required = MCPInputRequired(
        elicitations={
            "": MCPElicitation(mode="form", message="Who?", requested_schema=schema)
        }
    )
    with pytest.raises(ElicitationUnsupported):
        elicitation_questions(1, "Server", required)


def test_a_link_with_a_custom_port_is_shown() -> None:
    required = MCPInputRequired(
        elicitations={
            "pay": MCPElicitation(
                mode="url", message="Pay.", url="https://billing.example.com:8443/"
            )
        }
    )
    assert len(elicitation_questions(1, "Server", required)) == 1
