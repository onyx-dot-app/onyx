"""Unit tests for Agent Skills metadata handling."""

from __future__ import annotations

import pytest

from onyx.error_handling.exceptions import OnyxError
from onyx.skills.metadata import (
    frontmatter_for_jsonb,
    parse_skill_document,
    parse_skill_md_frontmatter,
    serialize_skill_md,
    with_skill_md_name,
)


def _skill_md(frontmatter: str, body: str = "Do the work.") -> bytes:
    return f"---\n{frontmatter}\n---\n\n{body}\n".encode()


@pytest.mark.parametrize("name", ["a", "1-report", "pdf-processing", "a" * 64])
def test_parse_skill_document_accepts_valid_names(name: str) -> None:
    document = parse_skill_document(
        _skill_md(f"name: {name}\ndescription: Use this skill for reports.")
    )
    assert document.metadata.name == name


@pytest.mark.parametrize(
    "name",
    [
        "",
        "PDF-processing",
        "has_underscore",
        "-leading",
        "trailing-",
        "two--hyphens",
        "a" * 65,
    ],
)
def test_parse_skill_document_rejects_invalid_names(name: str) -> None:
    with pytest.raises(OnyxError, match="field 'name'"):
        parse_skill_document(
            _skill_md(f"name: '{name}'\ndescription: Use this skill for reports.")
        )


def test_parse_skill_document_accepts_a_long_description() -> None:
    document = parse_skill_document(
        _skill_md(f"name: reports\ndescription: {'x' * 5000}")
    )
    assert document.metadata.description == "x" * 5000


def test_parse_skill_document_accepts_a_long_compatibility() -> None:
    document = parse_skill_document(
        _skill_md(
            f"name: reports\ndescription: Use this skill.\ncompatibility: {'x' * 900}"
        )
    )
    assert document.metadata.compatibility == "x" * 900


@pytest.mark.parametrize("description", ["", " "])
def test_parse_skill_document_rejects_empty_description(
    description: str,
) -> None:
    with pytest.raises(OnyxError, match="field 'description'.*empty"):
        parse_skill_document(_skill_md(f"name: reports\ndescription: '{description}'"))


@pytest.mark.parametrize(
    ("field", "value", "stored"),
    [
        ("compatibility", "''", ""),
        ("compatibility", "' '", " "),
        ("license", "123", 123),
        ("license", "[MIT]", ["MIT"]),
        ("allowed-tools", "[Read, 'Bash(ls *)']", ["Read", "Bash(ls *)"]),
        ("allowed-tools", "{a: b}", {"a": "b"}),
        ("metadata", "{version: 1, tags: [a]}", {"version": 1, "tags": ["a"]}),
        ("metadata", "text", "text"),
    ],
)
def test_parse_skill_document_keeps_unused_fields_it_cannot_read(
    field: str,
    value: str,
    stored: object,
) -> None:
    document = parse_skill_document(
        _skill_md(
            f"name: reports\ndescription: Use this skill for reports.\n{field}: {value}"
        )
    )
    assert document.metadata.name == "reports"
    assert document.frontmatter[field] == stored


def test_parse_skill_document_names_a_bad_field_in_plain_words() -> None:
    with pytest.raises(OnyxError) as exc_info:
        parse_skill_document(_skill_md("name: reports\ndescription: [a]"))
    assert exc_info.value.detail == (
        "SKILL.md frontmatter field 'description' must be text"
    )


def test_parse_skill_document_rejects_non_string_frontmatter_key() -> None:
    with pytest.raises(OnyxError, match="keys must be strings"):
        parse_skill_document(
            _skill_md(
                "name: reports\ndescription: Use this skill for reports.\n1: invalid"
            )
        )


def test_parse_skill_document_rejects_duplicate_frontmatter_key() -> None:
    with pytest.raises(OnyxError, match="duplicate key 'name'"):
        parse_skill_document(
            _skill_md(
                "name: reports\nname: other\ndescription: Use this skill for reports."
            )
        )


@pytest.mark.parametrize("frontmatter", ["false", "[]", "skill"])
def test_parse_skill_document_requires_frontmatter_mapping(
    frontmatter: str,
) -> None:
    with pytest.raises(OnyxError, match="must be a mapping"):
        parse_skill_document(_skill_md(frontmatter))


def test_skill_document_round_trip_preserves_optional_and_unknown_fields() -> None:
    raw = _skill_md(
        "name: reports\n"
        "description: Use this skill for reports.\n"
        "license: Apache-2.0\n"
        "compatibility: Requires git\n"
        "metadata:\n"
        "  author: onyx\n"
        "  version: '1.0'\n"
        "allowed-tools: Bash(git:*) Read\n"
        "x-onyx-setting:\n"
        "  enabled: true",
        "# Instructions\n\nDo the work.",
    )

    document = parse_skill_document(raw)
    serialized = serialize_skill_md(
        document.metadata.model_dump(
            by_alias=True,
            exclude_none=True,
            mode="python",
        ),
        document.instructions_markdown,
    ).encode()
    reparsed = parse_skill_document(serialized)

    assert reparsed == document
    assert reparsed.metadata.model_extra == {"x-onyx-setting": {"enabled": True}}


def test_parse_skill_document_requires_directory_name_match() -> None:
    raw = _skill_md("name: reports\ndescription: Use this skill for reports.")

    document = parse_skill_document(raw, directory_name="reports")
    assert document.metadata.name == "reports"
    with pytest.raises(OnyxError, match="must match its parent directory"):
        parse_skill_document(
            raw,
            directory_name="other",
        )


def test_deep_yaml_is_invalid_input() -> None:
    raw = _skill_md("metadata: " + "[" * 5000 + "]" * 5000)
    with pytest.raises(OnyxError, match="not valid YAML"):
        parse_skill_document(raw)


def test_frontmatter_for_jsonb_drops_only_an_integer_json_cannot_write() -> None:
    # Hex parsing skips Python's int digit limit; decimal output does not.
    document = parse_skill_document(
        _skill_md(
            "name: deploy\ndescription: Deploy it.\nlicense: MIT\n"
            f"huge: 0x{'f' * 4000}\nsmall: 7"
        )
    )
    assert frontmatter_for_jsonb(document) == {
        "name": "deploy",
        "description": "Deploy it.",
        "license": "MIT",
        "small": 7,
    }


def test_with_skill_md_name_keeps_the_body_as_is() -> None:
    body = "\n    indented code\n\nText.  \n\n"
    skill_md = f"---\nname: zeta\ndescription: Desc\n---{body}"

    renamed = with_skill_md_name(skill_md, "zeta-2")

    assert renamed == f"---\nname: zeta-2\ndescription: Desc\n---{body}"


def test_with_skill_md_name_keeps_a_large_hex_integer() -> None:
    big = "0x" + "f" * 4000
    skill_md = f"---\nname: zeta\ndescription: Desc\nbig: {big}\n---\n\nBody.\n"

    renamed = with_skill_md_name(skill_md, "zeta-2")

    frontmatter, body = parse_skill_md_frontmatter(renamed.encode())
    assert frontmatter["name"] == "zeta-2"
    assert frontmatter["big"] == int(big, 16)
    assert body == "\nBody.\n"
