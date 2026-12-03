import pytest
from pydantic import JsonValue

from onyx.tools.argument_overrides import override_value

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
    ],
)
def test_the_value_takes_the_type_that_the_schema_allows(
    schema: JsonValue, value: str, expected: JsonValue
) -> None:
    assert override_value(value, schema, {**_DEFS, "properties": {}}) == expected


def test_text_for_a_json_type_is_an_error() -> None:
    with pytest.raises(ValueError):
        override_value("abc", {"anyOf": [{"type": "integer"}]}, {})
