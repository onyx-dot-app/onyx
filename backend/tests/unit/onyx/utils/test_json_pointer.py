from onyx.utils.json_pointer import ref_tokens, resolve_ref


def test_root_reference_resolves_to_whole_document() -> None:
    spec = {
        "type": "object",
        "properties": {"child": {"$ref": "#"}},
    }

    assert ref_tokens("#") == []
    assert resolve_ref(spec, spec["properties"]["child"]) is spec


def test_nested_reference_still_resolves() -> None:
    spec = {"$defs": {"A/B": {"type": "string"}}}

    assert ref_tokens("#/$defs/A~1B") == ["$defs", "A/B"]
    assert resolve_ref(spec, {"$ref": "#/$defs/A~1B"}) == {"type": "string"}


def test_non_local_reference_is_left_alone() -> None:
    value = {"$ref": "https://example.com/schema.json"}

    assert ref_tokens(value["$ref"]) is None
    assert resolve_ref({}, value) is value
