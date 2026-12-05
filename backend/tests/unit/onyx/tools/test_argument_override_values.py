import pytest
from pydantic import JsonValue

from onyx.tools.argument_overrides import (
    check_override_template,
    override_value,
    strip_overridden_arguments,
)

_DEFS: dict[str, JsonValue] = {
    "$defs": {"Account": {"type": "object", "properties": {"id": {"type": "integer"}}}}
}


@pytest.mark.parametrize(
    "schema, value, expected",
    [
        ({"type": "string"}, "42", "42"),
        ({}, "42", "42"),
        ({"type": "integer"}, "42", 42),
        ({"type": ["integer", "null"]}, "42", 42),
        # A nullable argument written as anyOf has no top-level type.
        ({"anyOf": [{"type": "integer"}, {"type": "null"}]}, "42", 42),
        ({"oneOf": [{"type": "string"}, {"type": "integer"}]}, "42", "42"),
        ({"$ref": "#/$defs/Account"}, '{"id": 7}', {"id": 7}),
        ({"anyOf": [{"$ref": "#/$defs/Account"}, {"type": "null"}]}, "null", None),
        # allOf needs every branch, so only the shared type applies.
        (
            {"allOf": [{"type": ["string", "integer"]}, {"type": "integer"}]},
            "42",
            42,
        ),
        ({"allOf": [{"description": "Any"}, {"type": "integer"}]}, "42", 42),
    ],
)
def test_the_value_takes_the_type_that_the_schema_allows(
    schema: JsonValue, value: str, expected: JsonValue
) -> None:
    assert override_value(value, schema, {**_DEFS, "properties": {}}) == expected


def test_text_for_a_json_type_is_an_error() -> None:
    with pytest.raises(ValueError):
        override_value("abc", {"anyOf": [{"type": "integer"}]}, {})


def test_arguments_behind_a_root_ref_are_stripped() -> None:
    parameters: dict[str, JsonValue] = {
        "type": "object",
        "$ref": "#/$defs/Input",
        "$defs": {
            "Input": {
                "type": "object",
                "properties": {"visitorId": {"type": "string"}, "q": {}},
                "required": ["visitorId", "q"],
            }
        },
    }
    stripped = strip_overridden_arguments(parameters, {"visitorId"})
    assert "$ref" not in stripped
    assert stripped["properties"] == {"q": {}}
    assert stripped["required"] == ["q"]


@pytest.mark.parametrize("header", ["Cookie", "authorization", "X-Onyx-Authorization"])
def test_a_template_cannot_read_a_credential_header(header: str) -> None:
    with pytest.raises(ValueError, match="holds a credential"):
        check_override_template(f"{{{{header.{header}}}}}")


def test_a_template_can_read_another_header() -> None:
    assert (
        check_override_template("{{header.X-Visitor-Id}}") == "{{header.X-Visitor-Id}}"
    )
