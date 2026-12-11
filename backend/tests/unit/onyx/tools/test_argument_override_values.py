import pytest
from pydantic import JsonValue

from onyx.tools.argument_overrides import (
    flatten_root_schema,
    override_value,
    strip_overridden_arguments,
    top_level_argument_schemas,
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
        # Every integer is a number.
        ({"allOf": [{"type": "integer"}, {"type": "number"}]}, "42", 42),
        ({"allOf": [{"type": "number"}, {"type": "integer"}]}, "42", 42),
        ({"type": "number", "allOf": [{"type": "integer"}]}, "42", 42),
        ({"type": "null"}, "null", None),
        ({"type": ["string", "null"]}, "null", "null"),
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


_ROOT_ALL_OF: dict[str, JsonValue] = {
    "type": "object",
    "properties": {},
    "allOf": [
        {"$ref": "#/$defs/Visitor"},
        {
            "type": "object",
            "properties": {"count": {"type": "integer"}},
            "required": ["count"],
            "minProperties": 1,
        },
    ],
    "$defs": {
        "Visitor": {
            "type": "object",
            "properties": {"visitorId": {"type": "string"}},
            "required": ["visitorId"],
        }
    },
}


def test_arguments_in_root_all_of_are_top_level_arguments() -> None:
    schemas = top_level_argument_schemas(_ROOT_ALL_OF)
    assert sorted(schemas) == ["count", "visitorId"]
    flat = flatten_root_schema(_ROOT_ALL_OF)
    assert override_value("42", schemas["count"], flat) == 42


def test_arguments_in_root_all_of_are_stripped() -> None:
    stripped = strip_overridden_arguments(_ROOT_ALL_OF, {"count"})
    assert stripped["properties"] == {"visitorId": {"type": "string"}}
    assert stripped["required"] == ["visitorId"]


def test_arguments_behind_a_root_ref_are_listed() -> None:
    parameters: dict[str, JsonValue] = {
        "$ref": "#/$defs/Input",
        "$defs": {"Input": {"type": "object", "properties": {"visitor": {}}}},
    }
    assert list(top_level_argument_schemas(parameters)) == ["visitor"]
    assert top_level_argument_schemas({"type": "object"}) == {}
    assert top_level_argument_schemas(None) == {}


def test_an_argument_that_two_branches_name_keeps_both_schemas() -> None:
    parameters: dict[str, JsonValue] = {
        "type": "object",
        "properties": {"count": {"minimum": 1}},
        "allOf": [
            {"properties": {"count": {"type": "integer"}}},
            {"properties": {"count": {"description": "How many"}}},
        ],
    }
    flat = flatten_root_schema(parameters)
    schemas = top_level_argument_schemas(parameters)
    assert schemas["count"] == {
        "allOf": [{"type": "integer"}, {"description": "How many"}, {"minimum": 1}]
    }
    assert override_value("42", schemas["count"], flat) == 42


def test_a_closed_branch_keeps_the_arguments_closed() -> None:
    parameters: dict[str, JsonValue] = {
        "type": "object",
        "allOf": [
            {
                "properties": {"visitorId": {"type": "string"}, "q": {}},
                "additionalProperties": False,
            }
        ],
    }
    stripped = strip_overridden_arguments(parameters, {"visitorId"})
    assert stripped["properties"] == {"q": {}}
    assert stripped["additionalProperties"] is False


def test_shared_references_are_read_once() -> None:
    # Each level names the next one 100 times: reading every path would
    # take 100**4 steps.
    defs: dict[str, JsonValue] = {
        "L4": {"type": "object", "properties": {"leaf": {"type": "integer"}}}
    }
    for level in range(3, 0, -1):
        defs[f"L{level}"] = {
            "allOf": [{"$ref": f"#/$defs/L{level + 1}"}] * 100,
            "anyOf": [{"$ref": f"#/$defs/L{level + 1}"}] * 100,
        }
    parameters: dict[str, JsonValue] = {
        "type": "object",
        "allOf": [{"$ref": "#/$defs/L1"}] * 100,
        "properties": {"deep": {"anyOf": [{"$ref": "#/$defs/L1"}] * 100}},
        "$defs": defs,
    }
    flat = flatten_root_schema(parameters)
    properties = flat["properties"]
    assert isinstance(properties, dict)
    assert sorted(properties) == ["deep", "leaf"]
    assert override_value('{"leaf": 1}', properties["deep"], flat) == {"leaf": 1}


def _wrapped(schema: JsonValue, levels: int) -> JsonValue:
    for _ in range(levels):
        schema = {"allOf": [schema]}
    return schema


_NESTED_DEFS: dict[str, JsonValue] = {
    "Visitor": {"properties": {"v": {}}, "allOf": [{"$ref": "#/$defs/Inner"}]},
    "Inner": {"properties": {"count": {"type": "integer"}}},
    "Int": {"type": "integer"},
}


@pytest.mark.parametrize("levels", [5, 6, 7])
def test_a_reference_first_reached_deep_is_read_again_from_a_shorter_path(
    levels: int,
) -> None:
    """A deep path can stop at the depth limit; a shorter path to the same
    reference must still reach all of it."""
    parameters: dict[str, JsonValue] = {
        "type": "object",
        "allOf": [
            _wrapped({"$ref": "#/$defs/Visitor"}, levels),
            {"$ref": "#/$defs/Visitor"},
        ],
        "$defs": _NESTED_DEFS,
    }
    assert sorted(top_level_argument_schemas(parameters)) == ["count", "v"]
    argument = {
        "anyOf": [_wrapped({"$ref": "#/$defs/Int"}, levels), {"$ref": "#/$defs/Int"}]
    }
    assert override_value("42", argument, {"$defs": _NESTED_DEFS}) == 42


def test_a_reference_past_the_depth_limit_stays() -> None:
    parameters: dict[str, JsonValue] = {
        "type": "object",
        "properties": {"q": {}},
        "allOf": [_wrapped({"$ref": "#/$defs/Inner"}, 7)],
        "$defs": _NESTED_DEFS,
    }
    stripped = strip_overridden_arguments(parameters, {"q"})
    assert stripped["allOf"] == [{"$ref": "#/$defs/Inner"}]


def test_a_deferred_reference_that_a_shorter_path_expands_goes() -> None:
    """Stripping an argument of the reference must not leave the reference,
    which still requires that argument."""
    defs: dict[str, JsonValue] = {
        "Inner": {"properties": {"count": {"type": "integer"}}, "required": ["count"]}
    }
    parameters: dict[str, JsonValue] = {
        "type": "object",
        "allOf": [_wrapped({"$ref": "#/$defs/Inner"}, 7), {"$ref": "#/$defs/Inner"}],
        "$defs": defs,
    }
    stripped = strip_overridden_arguments(parameters, {"count"})
    assert stripped["properties"] == {}
    assert stripped["required"] == []
    assert "allOf" not in stripped


def test_stripping_keeps_other_branch_keywords_and_drops_min_properties() -> None:
    """With an argument removed, a minimum argument count could reject every
    call that the model can make."""
    parameters: dict[str, JsonValue] = {
        "type": "object",
        "minProperties": 1,
        "allOf": [
            {
                "properties": {"count": {"type": "integer"}, "q": {}},
                "required": ["count"],
                "additionalProperties": False,
                "minProperties": 1,
                "not": {"required": ["x"]},
            }
        ],
    }
    stripped = strip_overridden_arguments(parameters, {"count"})
    assert "minProperties" not in stripped
    assert stripped["allOf"] == [{"not": {"required": ["x"]}}]
    assert stripped["additionalProperties"] is False
    # A name that is not an argument changes nothing.
    unchanged = strip_overridden_arguments(parameters, {"other"})
    assert unchanged["minProperties"] == 1
